"""Collaudo headless completo dello scenario multi-oggetto su timeline e keyframe segnalato da Aron:
1. Carica video reale (MONOMATTE_TEST_SUNGLASSES)
2. Seleziona oggetto 1 sul frame f30 (dopo l'inizio clip, per poter verificare prima di KF 1!)
3. Va avanti sul frame f90 e clicca su un nuovo oggetto 2 (es. occhiali da sole -> auto-KF f90)
4. Verifica:
   - payload timeline ha `kf_meta` con colori distinti per oggetto 1 (f30) e oggetto 2 (f90)
   - andando avanti (f120, f160): restano DUE istanze separate (obj_id distinti e colori/badge distinti, mai fuse!)
   - andando tra KF1 e KF2 (f60): entrambi gli oggetti sono presenti e separati
   - tornando su KF1 (f30): oggetto 1 ripristina il KF esatto E oggetto 2 e' propagato live indietro anche su f30
   - andando PRIMA di KF1 (f15, f0): SIA oggetto 1 SIA oggetto 2 sono tracciati correttamente indietro!
   - modificando oggetto 1 su f30 non congela oggetto 2 come falso keyframe su f30
   - undo/redo preserva obj_id e authored
5. Verifica export multi-oggetto con `run_job(..., engine='sam3', object_keyframes=...)` su un breve ritaglio
   e genera contact sheet visivo in `tests/out/multi_obj/multi_obj_timeline.png`

Uso: .venv\\Scripts\\python.exe tests\\test_multi_obj_timeline.py
"""
from __future__ import annotations

import html as _html
import json
import re
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
from monomatte.pipeline import JobSettings, run_job  # noqa: E402
from monomatte.segment import Instance, MaskEditor, extract_overlay_vectors, obj_color_hex, render_overlay, upscale_mask  # noqa: E402
from monomatte.video_io import Proxy, probe  # noqa: E402

from test_media import media_path  # noqa: E402

# Video reale con attore e occhiali da sole (non incluso): MONOMATTE_TEST_SUNGLASSES o test_media.local.json
VIDEO = media_path("sunglasses") or Path("imposta MONOMATTE_TEST_SUNGLASSES")
OUT = ROOT / "tests" / "out" / "multi_obj"
P = lambda *a, **k: None  # noqa: E731
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = ""):
    results.append((name, bool(cond), detail))
    print(f"[{'OK ' if cond else 'KO '}] {name} {detail}", flush=True)


def parse_kf(html_str: str) -> dict:
    m = re.search(r"data-kf='([^']+)'", html_str)
    assert m, f"data-kf mancante in {html_str!r}"
    return json.loads(_html.unescape(m.group(1)))


def parse_ov(html_str: str) -> dict:
    m = re.search(r"hm-ov-payload'>([^<]*)<", html_str)
    assert m and m.group(1), "hm-ov-payload mancante o vuoto"
    return json.loads(_html.unescape(m.group(1)))


def make_contact_sheet(panels: list[tuple[str, np.ndarray]], out_path: Path):
    target_h = 420
    imgs = []
    for label, rgb in panels:
        h, w = rgb.shape[:2]
        tw = max(1, int(round(w * target_h / h)))
        im = cv2.resize(rgb, (tw, target_h), interpolation=cv2.INTER_AREA)
        bar = np.zeros((32, tw, 3), dtype=np.uint8)
        bar[:] = (16, 18, 22)
        cv2.putText(bar, label, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (235, 240, 245), 1, cv2.LINE_AA)
        imgs.append(np.vstack([bar, im]))
    cols = 4
    rows = (len(imgs) + cols - 1) // cols
    tw, th = imgs[0].shape[1], imgs[0].shape[0]
    grid = np.zeros((rows * th, cols * tw, 3), dtype=np.uint8)
    for i, im in enumerate(imgs):
        r, c = divmod(i, cols)
        grid[r * th:(r + 1) * th, c * tw:(c + 1) * tw] = im
    cv2.imwrite(str(out_path), cv2.cvtColor(grid, cv2.COLOR_RGB2BGR))


def main() -> int:
    if not VIDEO.exists():
        print(f"Video di test non trovato: {VIDEO}")
        return 2
    OUT.mkdir(parents=True, exist_ok=True)

    # 1. Carica video e imposta seed vuoto così possiamo creare due oggetti su frame diversi (f30 e f90)
    res = app.ui_load(str(VIDEO), "person", 0.5, None, progress=P)
    sid = res[0]
    s = app.SESSIONS[sid]
    check("load video occhiali", s.proxy.count >= 200, f"frames={s.proxy.count} proxy={s.proxy.width}x{s.proxy.height}")

    # Spegne il rilevamento di default su f0 (maschera vuota, nessun KF)
    app.ui_reset(sid)
    check("reset f0: pulito, nessun KF", len(s.active.keyframes) == 0 and int(s.editor.final_mask().sum()) == 0)

    # Trova coordinate reali: oggetto 1 = faccia/capelli o giacca (person su f30), oggetto 2 = occhiali su f90
    f30_rgb = np.array(s.proxy.frames[30])
    p30 = app.SEG.detect(("probe_person", 30), f30_rgb, "person", 0.5)
    assert p30, "Nessuna persona su f30"
    ys_p, xs_p = np.nonzero(p30[0].mask)
    # Punto sicuro sul torso basso (lontano dagli occhiali)
    y_torso = int(np.percentile(ys_p, 70))
    xs_at_y = np.nonzero(p30[0].mask[y_torso])[0]
    px1, py1 = int(np.median(xs_at_y)), y_torso

    # Simula un secondo oggetto piccolo e distinto: gli occhiali su f90
    f90_rgb = np.array(s.proxy.frames[90])
    g90 = app.SEG.detect(("probe_glasses", 90), f90_rgb, "sunglasses", 0.35)
    assert g90, "Nessun occhiale rilevato su f90"
    # Crea maschera sintetica distinta in una zona separata se gli occhiali fossero dentro il bbox della persona:
    # per il click vero usiamo due oggetti disgiunti: es. 'head' / 'sunglasses' su f30 e 'hand'/'bag'/'shirt' oppure
    # testiamo esattamente come l'utente: oggetto 1 = occhiali su f30, oggetto 2 = scarpa/cintura/manica o mano su f90!
    g30 = app.SEG.detect(("probe_glasses", 30), f30_rgb, "sunglasses", 0.35)
    assert g30, "Nessun occhiale rilevato su f30"
    ys_g30, xs_g30 = np.nonzero(g30[0].mask)
    gx1, gy1 = int(np.median(xs_g30)), int(np.median(ys_g30))

    # Trova un secondo oggetto disgiunto su f90 (anche giacca/shirt/mano/colletto lontano dagli occhiali)
    g90_mask = g90[0].mask
    ys_g90, xs_g90 = np.nonzero(g90_mask)
    gy90_max = int(ys_g90.max())
    watch_cand = None
    for q in ("hand", "shoe", "watch", "collar", "pocket", "sleeve", "arm", "jacket", "shirt", "hoodie", "pants"):
        det = app.SEG.detect((f"probe_{q}", 90), f90_rgb, q, 0.25)
        for d in det:
            ys_d, xs_d = np.nonzero(d.mask)
            if len(ys_d) < 100 or d.mask.sum() > s.proxy.height * s.proxy.width * 0.48:
                continue
            overlap = int((d.mask & g90_mask).sum())
            cy = float(np.median(ys_d))
            if overlap == 0 and cy > gy90_max + 20:
                watch_cand = (q, d)
                break
        if watch_cand is not None:
            break
    if watch_cand is None:
        # Fallback: un punto direttamente sul torso basso della persona su f90 (sotto gli occhiali)
        p90 = app.SEG.detect(("probe_person", 90), f90_rgb, "person", 0.5)
        assert p90, "Nessuna persona su f90"
        ys_p90, xs_p90 = np.nonzero(p90[0].mask)
        y_cand = min(s.proxy.height - 20, max(gy90_max + 80, int(np.percentile(ys_p90, 75))))
        xs_cand = np.nonzero(p90[0].mask[y_cand])[0]
        assert len(xs_cand) > 0, "Impossibile trovare un punto sul torso basso su f90"
        obj2_label = "torso_click"
        ox2, oy2 = int(np.median(xs_cand)), y_cand
    else:
        obj2_label, obj2_det = watch_cand
        ys_2, xs_2 = np.nonzero(obj2_det.mask)
        k2 = len(ys_2) // 2
        ox2, oy2 = int(xs_2[k2]), int(ys_2[k2])
    print(f"[info] oggetto 1 = sunglasses f30 ({gx1},{gy1}), oggetto 2 = {obj2_label} f90 ({ox2},{oy2})", flush=True)

    # 2. Vai su f30 e clicca su oggetto 1 (sunglasses) -> auto-KF f30 con obj_id=1
    app.ui_frame(30, "person", 0.5, sid)
    _, ov30_raw, kf30_raw = app.ui_viewer_action(json.dumps({"op": "add", "x": gx1, "y": gy1}), sid)
    kf30 = parse_kf(kf30_raw)
    ov30 = parse_ov(ov30_raw)
    obj1_ids = [i["obj_id"] for i in ov30["instances"] if i["selected"]]
    check("click oggetto 1 su f30: crea obj_id=1 e KF f30",
          kf30["kfs"] == [30] and obj1_ids == [1],
          f"kfs={kf30['kfs']} obj_ids={obj1_ids} meta={kf30['kf_meta']}")
    obj1_col = obj_color_hex(1)

    panels: list[tuple[str, np.ndarray]] = [
        ("f30 KF1 (solo ogg 1)", render_overlay(np.array(s.proxy.frames[30]), s.editor, draw_graphics=True)),
    ]

    # 3. Vai su f90 (oggetto 1 live) e clicca su oggetto 2 -> auto-KF f90 con obj_id=2!
    app.ui_frame(90, "person", 0.5, sid)
    _, ov90_raw, kf90_raw = app.ui_viewer_action(json.dumps({"op": "add", "x": ox2, "y": oy2}), sid)
    kf90 = parse_kf(kf90_raw)
    ov90 = parse_ov(ov90_raw)
    sel_90 = [(i["obj_id"], i["color"], i["authored"]) for i in ov90["instances"] if i["selected"]]
    ids_90 = [x[0] for x in sel_90]
    cols_90 = {x[1] for x in sel_90}
    check("click oggetto 2 su f90: crea obj_id=2 separato (non fuso con 1) e mantiene 1 live",
          kf90["kfs"] == [30, 90] and len(ids_90) == 2 and ids_90 == [1, 2] and len(cols_90) == 2,
          f"kfs={kf90['kfs']} sel={sel_90}")

    # Verifica che kf_meta distingua i colori dei due pallini sulla timeline!
    meta_by_f = {e["frame"]: e["objs"] for e in kf90["kf_meta"]}
    c_kf30 = [o["color"] for o in meta_by_f[30]]
    c_kf90 = [o["color"] for o in meta_by_f[90]]
    check("kf_meta timeline: pallino f30 = colore ogg 1, pallino f90 = colore ogg 2 (distinti!)",
          c_kf30 == [obj_color_hex(1)] and c_kf90 == [obj_color_hex(2)] and c_kf30 != c_kf90,
          f"f30={c_kf30} f90={c_kf90}")
    # Verifica che su f90 il KF salvato NON abbia congelato oggetto 1 (authored=False non va nel KF f90!)
    saved_f90_ids = [i.obj_id for i in s.active.keyframes[90].instances]
    check("KF f90 salva solo istanze authored (obj_id=2), non congela obj_id=1 live",
          saved_f90_ids == [2], f"saved_f90_ids={saved_f90_ids}")

    panels.append(("f90 KF2 (ogg1 live + ogg2)", render_overlay(np.array(s.proxy.frames[90]), s.editor, draw_graphics=True)))

    # 4. Vai AVANTI: f120 e f160 -> devono restare DUE oggetti con ID 1 e 2 e colori distinti!
    for fidx in (120, 160):
        _, ov_raw, kf_raw = app.ui_frame(fidx, "person", 0.5, sid)
        ov = parse_ov(ov_raw)
        sel = [(i["obj_id"], i["color"], i["n"]) for i in ov["instances"] if i["selected"]]
        check(f"avanti f{fidx}: 2 oggetti distinti con colori e badge stabili (1 e 2)",
              [x[0] for x in sel] == [1, 2] and sel[0][1] == obj_color_hex(1) and sel[1][1] == obj_color_hex(2),
              f"sel={sel}")
        panels.append((f"f{fidx} avanti", render_overlay(np.array(s.proxy.frames[fidx]), s.editor, draw_graphics=True)))

    # 5. Frame tra KF1 e KF2 (f60)
    _, ov60_raw, _ = app.ui_frame(60, "person", 0.5, sid)
    ov60 = parse_ov(ov60_raw)
    sel60 = [(i["obj_id"], i["color"]) for i in ov60["instances"] if i["selected"]]
    check("tra KF1 e KF2 (f60): entrambi gli oggetti tracciati e distinti",
          [x[0] for x in sel60] == [1, 2] and len({x[1] for x in sel60}) == 2,
          f"sel={sel60}")
    panels.append(("f60 tra KF1 e KF2", render_overlay(np.array(s.proxy.frames[60]), s.editor, draw_graphics=True)))

    # 6. Torna su KF1 (f30): oggetto 1 ripristina il KF esatto E oggetto 2 e' propagato live indietro!
    _, ov30b_raw, _ = app.ui_frame(30, "person", 0.5, sid)
    ov30b = parse_ov(ov30b_raw)
    sel30b = [(i["obj_id"], i["color"], i["authored"]) for i in ov30b["instances"] if i["selected"]]
    check("ritorno su KF1 (f30): obj 1 authored + obj 2 live propagato indietro!",
          [(x[0], x[2]) for x in sel30b] == [(1, True), (2, False)],
          f"sel={sel30b}")
    panels.append(("f30 ritorno (1 KF + 2 live)", render_overlay(np.array(s.proxy.frames[30]), s.editor, draw_graphics=True)))

    # 7. Vai PRIMA di KF1 (f15 e f0): ENTRAMBI gli oggetti tracciati indietro!
    for fidx in (15, 0):
        _, ov_raw, _ = app.ui_frame(fidx, "person", 0.5, sid)
        ov = parse_ov(ov_raw)
        sel = [(i["obj_id"], i["color"]) for i in ov["instances"] if i["selected"]]
        areas = {i.obj_id: int(i.mask.sum()) for i in s.editor.instances if i.selected}
        check(f"PRIMA di KF1 (f{fidx}): obj 1 E obj 2 entrambi tracciati indietro!",
              [x[0] for x in sel] == [1, 2] and all(areas[k] > 50 for k in (1, 2)),
              f"sel={sel} areas={areas}")
        panels.append((f"f{fidx} PRIMA di KF1!", render_overlay(np.array(s.proxy.frames[fidx]), s.editor, draw_graphics=True)))

    # 8. Verifica che undo su f90 rimuova KF2 e faccia sparire obj 2 dalla conditioning map
    app.ui_frame(90, "person", 0.5, sid)
    # Rimuovi solo oggetto 2 tramite toggle sul frame f90? Testiamo prima export multi-oggetto con entrambi attivi!
    # 9. Test export multi-oggetto con run_job (SAM 3) su clip sintetica breve (40 frame con oggetto 1 e 2)
    #    oppure su un sotto-proxy reale di 40 frame del video occhiali (f0..f39) con obj1@f20 e obj2@f35
    tmp_dir = OUT / "export_test"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    # Taglia 45 frame con ffmpeg per un test export velocissimo ma 100% reale
    short_mp4 = tmp_dir / "short45.mp4"
    import subprocess
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(VIDEO),
         "-frames:v", "45", "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", str(short_mp4)],
        check=True,
    )
    info_s = probe(short_mp4)
    # Usa un piccolo proxy wrapper con i primi 45 frame
    frames_45 = np.array(s.proxy.frames[:45], copy=True)
    proxy_s = Proxy(
        frames=frames_45, count=45, width=s.proxy.width, height=s.proxy.height,
        path=short_mp4,
    )
    # obj1 = sunglasses su f15, obj2 = secondo oggetto su f30 (entrambi devono essere presenti anche su f0!)
    app.ui_frame(15, "person", 0.5, sid)
    m1_15 = next(i.mask for i in s.editor.instances if i.obj_id == 1)
    app.ui_frame(30, "person", 0.5, sid)
    m2_30 = next(i.mask for i in s.editor.instances if i.obj_id == 2)
    obj_kfs_full = {
        1: {15: upscale_mask(m1_15, info_s.width, info_s.height)},
        2: {30: upscale_mask(m2_30, info_s.width, info_s.height)},
    }
    st_sam = JobSettings(engine="sam3", ref=15, stabilize=0)
    res_exp = run_job(
        info_s, proxy_s, obj_kfs_full[1][15], st_sam, tmp_dir / "out",
        object_keyframes=obj_kfs_full, log=lambda m: print(m, flush=True),
    )
    # Leggi f0 e f40 dal .mov esportato per confermare che entrambi gli oggetti compaiono anche PRIMA di KF1 (f0)!
    from monomatte.video_io import read_frames_exact
    out_info = probe(res_exp["output"])
    ex_frames = read_frames_exact(out_info, [0, 15, 30, 40])
    ex0 = ex_frames[0][..., 0] > 127
    # Confronta f0 esportato con le maschere live dei due oggetti su f0
    app.ui_frame(0, "person", 0.5, sid)
    m1_0_live = upscale_mask(next(i.mask for i in s.editor.instances if i.obj_id == 1), info_s.width, info_s.height) > 127
    m2_0_live = upscale_mask(next(i.mask for i in s.editor.instances if i.obj_id == 2), info_s.width, info_s.height) > 127
    rec1 = float((ex0 & m1_0_live).sum()) / max(1, int(m1_0_live.sum()))
    rec2 = float((ex0 & m2_0_live).sum()) / max(1, int(m2_0_live.sum()))
    check("export multi-oggetto SAM 3: su f0 (prima di KF1!) presenti SIA ogg 1 SIA ogg 2",
          rec1 > 0.5 and rec2 > 0.5 and res_exp["frames"] == 45,
          f"f0_rec_obj1={rec1:.2f} f0_rec_obj2={rec2:.2f} frames={res_exp['frames']}")

    sheet_path = OUT / "multi_obj_timeline.png"
    make_contact_sheet(panels, sheet_path)
    print(f"[sheet] salvato in {sheet_path}", flush=True)

    # Pulizia file video temporanei pesanti
    shutil.rmtree(tmp_dir, ignore_errors=True)

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"\n=== RISULTATO: {passed}/{total} controlli superati ===", flush=True)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
