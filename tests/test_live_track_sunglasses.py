"""Collaudo headless dello scenario esatto segnalato da Aron:
1. Importa video reale con attore che indossa occhiali da sole (MONOMATTE_TEST_SUNGLASSES)
2. Spegne il pallino di default (1) su tutto l'attore (toggle_inst)
3. Clicca con il sinistro sugli occhiali (add) -> verifica auto-keyframe f0
4. Muove lo slider avanti (f1, f2, f15, f45, f90, f150, f200) -> verifica tracking live sugli occhiali
   senza mai tornare sull'attore, velocità per salto, cache istantanea e ripristino esatto di f0
5. Verifica Cancella tutto -> scrub resta pulito (non torna su person)
6. Salva contact sheet visivo in tests/out/live_track/sunglasses_live_track.png

Uso: .venv\\Scripts\\python.exe tests\\test_live_track_sunglasses.py
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app  # noqa: E402
from monomatte.segment import render_overlay  # noqa: E402

from test_media import media_path  # noqa: E402

# Video reale con attore e occhiali da sole (non incluso): MONOMATTE_TEST_SUNGLASSES o test_media.local.json
VIDEO = media_path("sunglasses") or Path("imposta MONOMATTE_TEST_SUNGLASSES")
OUT = ROOT / "tests" / "out" / "live_track"
P = lambda *a, **k: None  # noqa: E731
results: list[tuple[str, bool]] = []


def check(name: str, cond: bool, detail: str = ""):
    results.append((name, bool(cond)))
    print(f"[{'OK ' if cond else 'KO '}] {name} {detail}", flush=True)


def main() -> int:
    if not VIDEO.exists():
        print(f"Video di test non trovato: {VIDEO}")
        return 2
    OUT.mkdir(parents=True, exist_ok=True)

    # 1. Carica il video degli occhiali (241 frame, 1080x1920)
    res = app.ui_load(str(VIDEO), "person", 0.5, None, progress=P)
    sid = res[0]
    s = app.SESSIONS[sid]
    actor_area = int(s.editor.final_mask().sum())
    check("load video occhiali: attore rilevato su f0",
          s.proxy.count >= 200 and len(s.editor.instances) >= 1 and actor_area > 50_000,
          f"frames={s.proxy.count} proxy={s.proxy.width}x{s.proxy.height} actor_area={actor_area}")

    # Trova un punto reale sugli occhiali (solo per simulare il click del mouse sugli occhiali)
    f0_rgb = np.array(s.proxy.frames[0])
    gl_insts = app.SEG.detect(("probe_glasses", 0), f0_rgb, "sunglasses", 0.35)
    assert gl_insts, "Impossibile localizzare gli occhiali su f0 per il click simulato"
    ys_g, xs_g = np.nonzero(gl_insts[0].mask)
    gx, gy = int(np.median(xs_g)), int(np.median(ys_g))

    # 2. Spegne il pallino di default (1) sull'attore -> maschera vuota, nessun KF
    app.ui_viewer_action(json.dumps({"op": "toggle_inst", "inst": 0}), sid)
    check("spegne pallino 1 sull'attore: maschera vuota e nessun keyframe",
          int(s.editor.final_mask().sum()) == 0 and len(s.active.keyframes) == 0,
          f"area={int(s.editor.final_mask().sum())} kfs={list(s.active.keyframes)}")

    # 3. Click sinistro sugli occhiali (add) -> seleziona solo gli occhiali e auto-salva KF f0!
    _, ov0, kf0 = app.ui_viewer_action(json.dumps({"op": "add", "x": gx, "y": gy}), sid)
    glasses_area0 = int(s.editor.final_mask().sum())
    check("click sinistro sugli occhiali: maschera compatta (<20% attore) e auto-keyframe f0 salvato",
          0 < glasses_area0 < actor_area * 0.20 and sorted(s.active.keyframes) == [0],
          f"click=({gx},{gy}) glasses_area={glasses_area0} ({100.0 * glasses_area0 / actor_area:.1f}% attore) kfs={sorted(s.active.keyframes)}")

    panels: list[tuple[str, np.ndarray]] = [
        (f"f0 KF ({glasses_area0} px)", render_overlay(np.array(s.proxy.frames[0]), s.editor, draw_graphics=True))
    ]

    # 4. Muove lo slider avanti (passo-passo f1, f2 e salti f15, f45, f90, f150, f200)
    probe_frames = [1, 2, 15, 45, 90, 150, 200]
    areas: dict[int, int] = {}
    times_ms: dict[int, float] = {}
    for fidx in probe_frames:
        t0 = time.perf_counter()
        app.ui_frame(fidx, "person", 0.5, sid)
        dt = (time.perf_counter() - t0) * 1000.0
        a = int(s.editor.final_mask().sum())
        areas[fidx] = a
        times_ms[fidx] = dt
        if fidx in (15, 45, 90, 150, 200):
            panels.append((f"f{fidx} ({a} px, {dt:.0f} ms)",
                           render_overlay(np.array(s.proxy.frames[fidx]), s.editor, draw_graphics=True)))

    all_tracked_glasses = all(0 < areas[f] < actor_area * 0.25 for f in probe_frames)
    check("scrub avanti (f1..f200): resta sugli occhiali su tutti i frame senza mai tornare sull'attore",
          all_tracked_glasses,
          " ".join(f"f{f}:{areas[f]}px({times_ms[f]:.0f}ms)" for f in probe_frames))

    # 4b. Cache hit istantaneo tornando su f45 + ripristino esatto f0 (con il suo pin +)
    t_cache = time.perf_counter()
    app.ui_frame(45, "person", 0.5, sid)
    dt_cache = (time.perf_counter() - t_cache) * 1000.0
    a_f45_cached = int(s.editor.final_mask().sum())
    app.ui_frame(0, "person", 0.5, sid)
    a_f0_back = int(s.editor.final_mask().sum())
    pins_f0 = sum(len(i.points) for i in s.editor.instances)
    check("cache hit su f45 (<50 ms) e ritorno su f0 ripristina esattamente il KF e il suo pin +",
          dt_cache < 50.0 and a_f45_cached == areas[45] and a_f0_back == glasses_area0 and pins_f0 >= 1,
          f"f45_cache={dt_cache:.1f}ms f0_area={a_f0_back}=={glasses_area0} pins_f0={pins_f0}")

    # 5. Verifica auto-KF su f45: un remove no-op non sporca i KF; una modifica reale (toggle_inst) auto-salva KF f45 ([0, 45])
    app.ui_frame(45, "person", 0.5, sid)
    ys45, xs45 = np.nonzero(s.editor.final_mask())
    k45 = len(ys45) // 2
    area_before45 = int(s.editor.final_mask().sum())
    app.ui_viewer_action(json.dumps({"op": "remove", "x": int(xs45[k45]), "y": int(ys45[k45])}), sid)
    noop_clean = (int(s.editor.final_mask().sum()) != area_before45) or (sorted(s.active.keyframes) == [0])
    app.ui_viewer_action(json.dumps({"op": "toggle_inst", "inst": 0}), sid)
    check("modifica manuale su f45 auto-salva KF f45 ([0, 45]) senza sporcare con no-op",
          noop_clean and sorted(s.active.keyframes) == [0, 45], f"kfs={sorted(s.active.keyframes)} noop_clean={noop_clean}")

    # 6. Cancella tutto (togliendo anche KF 0) -> scrub su f30 resta pulito (non torna su person!)
    app.ui_kf_del(0, sid)
    app.ui_reset(sid)
    app.ui_frame(30, "person", 0.5, sid)
    check("dopo Cancella tutto senza KF, muovere lo slider su f30 lascia il frame pulito (no person)",
          int(s.editor.final_mask().sum()) == 0 and len(s.editor.instances) == 0,
          f"f30_area={int(s.editor.final_mask().sum())} inst={len(s.editor.instances)}")

    # Contact sheet visivo (6 pannelli 3x2, crop superiore sul volto/occhiali per leggibilità)
    thumbs = []
    for label, rgb in panels:
        h, w = rgb.shape[:2]
        crop = rgb[: int(h * 0.55), :]
        th = cv2.resize(crop, (360, int(round(360 * crop.shape[0] / crop.shape[1]))), interpolation=cv2.INTER_AREA)
        bgr = cv2.cvtColor(th, cv2.COLOR_RGB2BGR)
        cv2.rectangle(bgr, (0, 0), (bgr.shape[1], 28), (10, 12, 16), -1)
        cv2.putText(bgr, label, (8, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (240, 245, 255), 1, cv2.LINE_AA)
        thumbs.append(bgr)
    row1 = np.hstack(thumbs[:3])
    row2 = np.hstack(thumbs[3:6])
    sheet = np.vstack([row1, row2])
    sheet_path = OUT / "sunglasses_live_track.png"
    cv2.imwrite(str(sheet_path), sheet)
    check("contact sheet visivo salvato", sheet_path.exists() and sheet_path.stat().st_size > 20_000, str(sheet_path))

    app.ui_clear_queue(sid)
    ok = sum(r[1] for r in results)
    print(f"\n{ok}/{len(results)} controlli live tracking occhiali superati", flush=True)
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
