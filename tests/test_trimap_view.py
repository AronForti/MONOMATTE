"""Collaudo headless della vista Trimap e dei parametri trimap dedicati (03 // REFINE), più SDMatte se scaricato.
Uso: .venv\\Scripts\\python.exe tests\\test_trimap_view.py [--sdmatte]
Scrive le immagini di confronto in tests/out/trimap/."""
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import gradio as gr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app  # noqa: E402
from monomatte.engines import DEFAULT_PARAMS  # noqa: E402

VIDEO = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
OUT = ROOT / "tests" / "out" / "trimap"
OUT.mkdir(parents=True, exist_ok=True)
P = lambda *a, **k: None  # noqa: E731
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(f"[{'OK ' if cond else 'KO '}] {name} {detail}", flush=True)


def unwrap(u):
    return u["value"] if isinstance(u, dict) else u


demo = app.build_ui() if hasattr(app, "build_ui") else None
labels = []
if demo is not None:
    for blk in demo.blocks.values():
        lb = getattr(blk, "label", None)
        if isinstance(lb, str):
            labels.append(lb)
    choices = []
    for blk in demo.blocks.values():
        if getattr(blk, "elem_id", None) == "hm-view-mode":
            choices = [c[1] if isinstance(c, (tuple, list)) else c for c in blk.choices]
    check("UI: toggle Trimap nella barra viste (gruppo REFINE: Trimap · Refine · Cutout)",
          choices[-3:] == ["trimap", "refine", "cutout"], str(choices))
    check("UI: controlli trimap dedicati in 03 // REFINE",
          all(x in labels for x in ("Banda adattiva (% oggetto)", "Banda minima (px)", "Nucleo max (% spessore)",
                                    "Vincola al trimap", "Trasparente (SDMatte)")), "")
    check("UI: SDMatte nel menu Motore", any(getattr(b, "label", None) == "Motore" and
                                            any((c[1] if isinstance(c, (tuple, list)) else c) == "sdmatte"
                                                for c in b.choices) for b in demo.blocks.values()), "")

res = app.ui_load(str(VIDEO), "person", 0.5, None, progress=P)
sid = res[0]
s = app.SESSIONS[sid]
app.ui_frame(40, "person", 0.5, sid)

img, _pv, ov = app.ui_view_mode("trimap", "person", 0.5, sid, "vitmatte", "native", 10, 3, 3)
view = unwrap(img)
raw = app._trimap_raw(s, "person", 0.5, 3, 3)
plate = app._frame_rgb(s)
vals = set(np.unique(raw).tolist())
check("trimap grezzo: solo 0/128/255 alla risoluzione proxy", vals <= {0, 128, 255} and len(vals) == 3 and
      raw.shape[:2] == (s.proxy.height, s.proxy.width), f"{raw.shape} {sorted(vals)}")
d = view.astype(int) - plate.astype(int)
bg, unk, fg = raw == 0, raw == 128, raw == 255
check("vista Trimap: sfondo = plate originale intatto", int(np.abs(d[bg]).max()) == 0, "")
check("vista Trimap: primo piano tinto di blu (B sale rispetto a R)",
      float((d[fg][:, 2] - d[fg][:, 0]).mean()) > 20, f"{(d[fg][:, 2] - d[fg][:, 0]).mean():.1f}")
check("vista Trimap: banda incerta tinta d'arancio (R sale rispetto a B)",
      float((d[unk][:, 0] - d[unk][:, 2]).mean()) > 20, f"{(d[unk][:, 0] - d[unk][:, 2]).mean():.1f}")
check("vista Trimap: semitrasparente (il plate resta leggibile)",
      float(np.corrcoef(view[fg].mean(1), plate[fg].mean(1))[0, 1]) > 0.5, "")
cv2.imwrite(str(OUT / "trimap_default.png"), raw)
cv2.imwrite(str(OUT / "trimap_overlay_default.png"), cv2.cvtColor(view, cv2.COLOR_RGB2BGR))
band0 = int(unk.sum())

img2, _ = app.ui_trimap_params(sid, "person", 0.5, "vitmatte", "native", 10, 3, 3, 4.0, 2, 45, True, False)
view2 = unwrap(img2)
tri2 = app._trimap_raw(s, "person", 0.5, 3, 3)
band2 = int((tri2 == 128).sum())
cv2.imwrite(str(OUT / "trimap_adattiva_4pct.png"), tri2)
cv2.imwrite(str(OUT / "trimap_overlay_adattiva_4pct.png"), cv2.cvtColor(view2, cv2.COLOR_RGB2BGR))
check("Banda adattiva 4%: la banda incerta si allarga e la vista si aggiorna subito",
      band2 > band0 * 2 and not np.array_equal(view2, view), f"{band0} -> {band2} px")

img3, _ = app.ui_refine_param_changed(sid, "person", 0.5, "vitmatte", "native", 10, 3, 20)
band3 = int((app._trimap_raw(s, "person", 0.5, 3, 20) == 128).sum())
check("Dilate 20 in vista Trimap: ridisegno immediato", band3 > band2 and not np.array_equal(unwrap(img3), view2),
      f"{band2} -> {band3}")

# click +/− ignorati in vista Trimap
before = int(s.editor.final_mask().sum())
app.ui_click("add", sid, gr.SelectData(None, {"index": [5, 5], "value": None, "selected": True}))
check("click ignorati in vista Trimap", int(s.editor.final_mask().sum()) == before, "")

# Refine ViTMatte con parametri custom vs default: risultato diverso, cache separata
app.ui_trimap_params(sid, "person", 0.5, "vitmatte", "native", 10, 3, 3, 0.0, 2, 45, True, False)
a_def = unwrap(app.ui_view_mode("refine", "person", 0.5, sid, "vitmatte", "native", 10, 3, 3)[0])[..., 0]
app.ui_trimap_params(sid, "person", 0.5, "vitmatte", "native", 10, 3, 3, 4.0, 2, 45, True, False)
a_ad = unwrap(app.ui_view_mode("refine", "person", 0.5, sid, "vitmatte", "native", 10, 3, 3)[0])[..., 0]
soft_def = int(((a_def > 5) & (a_def < 250)).sum())
soft_ad = int(((a_ad > 5) & (a_ad < 250)).sum())
cv2.imwrite(str(OUT / "vitmatte_default.png"), a_def)
cv2.imwrite(str(OUT / "vitmatte_adattiva_4pct.png"), a_ad)
check("ViTMatte: la banda adattiva cambia l'alpha (più pixel morbidi)", soft_ad > soft_def,
      f"morbidi {soft_def} -> {soft_ad}")

if "--sdmatte" in sys.argv:
    ok, why = app.ENGINES["sdmatte"].available()
    check("SDMatte disponibile", ok, why)
    if ok:
        app.ui_trimap_params(sid, "person", 0.5, "sdmatte", "native", 10, 3, 3, 2.0, 2, 45, True, False)
        t0 = time.time()
        a_sd = unwrap(app.ui_view_mode("refine", "person", 0.5, sid, "sdmatte", "native", 10, 3, 3)[0])[..., 0]
        t_first = time.time() - t0
        app.refine_cache_clear = None
        s.refine_cache.clear()
        t0 = time.time()
        a_sd2 = unwrap(app.ui_view_mode("refine", "person", 0.5, sid, "sdmatte", "native", 10, 3, 3)[0])[..., 0]
        t_second = time.time() - t0
        cv2.imwrite(str(OUT / "sdmatte_adattiva_2pct.png"), a_sd)
        soft = int(((a_sd > 5) & (a_sd < 250)).sum())
        cover = float((a_sd > 127).mean())
        check("SDMatte: alpha valido, morbido sui bordi, deterministico",
              a_sd.shape == a_def.shape and soft > 0 and 0.01 < cover < 0.9 and
              int(np.abs(a_sd.astype(int) - a_sd2.astype(int)).max()) <= 2,
              f"morbidi={soft} copertura={cover:.3f} 1°={t_first:.1f}s 2°={t_second:.2f}s "
              f"VRAM picco={__import__('torch').cuda.max_memory_allocated() / 2**30:.2f} GB")
        app.ENGINES["sdmatte"].end()

app.CUR_REFINE_PARAMS[0] = DEFAULT_PARAMS
ok_n = sum(1 for _, c in results if c)
print(f"\n{ok_n}/{len(results)} controlli superati")
sys.exit(0 if ok_n == len(results) else 1)
