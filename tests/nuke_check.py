"""Controllo headless in Nuke 13.2 dei matte ProRes prodotti da HumanMatte.

Lancio (parametri via variabili d'ambiente):
  HM_PATTERN = .mov di prova 256x64 a 3 frame: meta' destra 0 / 0.5 / 1.0 (tests/out/prores_range/pipe_yuv.mov)
  HM_MATTE   = un matte vero (es. tests/out/cli/sample4k_tc_matte_MAE.mov)
  HM_OUT     = cartella per il PNG di controllo
  "C:\\Program Files\\Nuke13.2v3\\Nuke13.2.exe" -i -t tests\\nuke_check.py
Stampa i valori letti da Nuke con colorspace di default e con raw, formato, frame, timecode.
"""
import os

import nuke

PATTERN = os.environ["HM_PATTERN"].replace("\\", "/")
MATTE = os.environ["HM_MATTE"].replace("\\", "/")
OUT = os.environ["HM_OUT"].replace("\\", "/")


def show_knobs(r):
    keys = [k for k in r.knobs() if any(s in k.lower() for s in ("range", "ycbcr", "matrix", "colorspace", "raw", "decoder"))]
    for k in sorted(keys):
        try:
            print("    knob %s = %r" % (k, r[k].value()))
        except Exception:
            pass


def sample(r, x, y, frame):
    return r.sample("rgba.red", x, y, 1, 1, frame)


def make_read(path):
    """Come il file browser: fromUserText fa rilevare a Nuke anche la durata del .mov."""
    r = nuke.nodes.Read()
    r["file"].fromUserText(path)
    return r


print("== PATTERN", PATTERN)
r = make_read(PATTERN)
print("  formato %dx%d, frame %d-%d" % (r.format().width(), r.format().height(), r["first"].value(), r["last"].value()))
show_knobs(r)
for raw in (False, True):
    r["raw"].setValue(raw)
    vals = [sample(r, 192.5, 32.5, f) for f in (1, 2, 3)]
    ramp = [sample(r, x, 32.5, 3) for x in (0.5, 32.5, 64.5, 96.5, 127.5)]
    print("  raw=%s colorspace=%s -> piatti 0/50%%/100%%: %s | rampa: %s" % (
        raw, r["colorspace"].value(), ", ".join("%.5f" % v for v in vals), ", ".join("%.4f" % v for v in ramp)))

print("== MATTE", MATTE)
m = make_read(MATTE)
m["raw"].setValue(True)
w, h = m.format().width(), m.format().height()
first, last = m["first"].value(), m["last"].value()
print("  formato %dx%d, frame %d-%d (%d frame)" % (w, h, first, last, last - first + 1))
md = m.metadata()
for k in sorted(md):
    if any(s in k.lower() for s in ("timecode", "fps", "codec", "frame_rate", "colour", "color", "range")):
        print("    meta %s = %r" % (k, md[k]))
frame = (first + last) // 2
vals = [sample(m, (i + 0.5) * w / 48.0, (j + 0.5) * h / 27.0, frame) for i in range(48) for j in range(27)]
print("  frame %d, griglia 48x27: min %.5f  max %.5f  pixel a 1.0: %d  a 0.0: %d  intermedi: %d" % (
    frame, min(vals), max(vals), sum(v >= 0.99999 for v in vals), sum(v <= 0.00001 for v in vals),
    sum(0.00001 < v < 0.99999 for v in vals)))
wr = nuke.nodes.Write(inputs=[m], file=OUT + "/nuke_matte_f%04d.png" % frame, file_type="png", raw=True)
nuke.execute(wr, frame, frame)
print("  PNG ->", OUT + "/nuke_matte_f%04d.png" % frame)
print("NUKE_CHECK_DONE")
