"""Quanto contano i frame vicini nel filtro di stabilizzazione: confidenza fotometrica sulla fascia di bordo
dei capelli per i vicini t±1, t±2 (1 = vicino usato in pieno, 0 = scartato).
Uso: .venv\\Scripts\\python.exe tests\\diag_conf.py <matte.mov> <sorgente> <out> [frame ...]
"""
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from monomatte.config import CFG  # noqa: E402
from monomatte.stabilize import TemporalStabilizer  # noqa: E402
from monomatte.video_io import FrameReader, probe, proxy_size, write_png8  # noqa: E402
from stabilizza import matte_frames  # noqa: E402

ROI = (240, 200, 760, 560)      # x0 y0 x1 y1 a piena risoluzione (capelli della clip verticale di prova)


def main():
    matte, src, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    out.mkdir(parents=True, exist_ok=True)
    centers = [int(v) for v in sys.argv[4:]] or [46, 120]
    mi, si = probe(matte), probe(src)
    pw, ph = proxy_size(si.width, si.height, int(CFG["proxy_max_side"]))
    need = set(range(min(centers) - 2, max(centers) + 3))
    alphas, grays = {}, {}
    for i, a in enumerate(matte_frames(matte, mi.width, mi.height, False)):
        if i in need:
            alphas[i] = a
        if i > max(need):
            break
    with FrameReader(si, (pw, ph)) as rd:
        for i in range(max(need) + 1):
            fr = rd.read()
            if i in need:
                grays[i] = cv2.cvtColor(fr, cv2.COLOR_RGB2GRAY)
    rows = []
    for c in centers:
        st = TemporalStabilizer(5, (mi.height, mi.width), (ph, pw), 2)
        fw, fh = st.fw, st.fh                       # le confidenze sono alla risoluzione del flusso
        sx, sy = fw / mi.width, fh / mi.height
        x0, y0, x1, y1 = int(ROI[0] * sx), int(ROI[1] * sy), int(ROI[2] * sx), int(ROI[3] * sy)
        st.debug = {}
        idx = list(range(c - 2, c + 3))
        res = dict(st.run(iter([alphas[i] for i in idx]), iter([grays[i] for i in idx])))
        a = cv2.resize(alphas[c].astype(np.float32) / 65535.0, (fw, fh), interpolation=cv2.INTER_AREA)
        band = ((a > 0.02) & (a < 0.98)).astype(np.uint8)
        band = cv2.dilate(band, np.ones((5, 5), np.uint8)).astype(bool)[y0:y1, x0:x1]
        tiles = []
        line = f"frame {c}:"
        for k in (-2, -1, 1, 2):
            conf, diff = st.debug[(2, k)]
            cr, dr = conf[y0:y1, x0:x1], diff[y0:y1, x0:x1]
            line += (f"  vicino {k:+d}: conf media {cr[band].mean():.2f}, >0.5 nel {100 * (cr[band] > 0.5).mean():.0f}%"
                     f", diff mediana {255 * np.median(dr[band]):.1f}/255")
            tiles.append((np.clip(cr, 0, 1) * 255).astype(np.uint8))
        rows.append(line)
        sep = np.full((y1 - y0, 4), 128, np.uint8)
        img = np.hstack([x for t in tiles for x in (t, sep)][:-1])
        write_png8(out / f"conf_f{c}.png", img)
        r = res[2].float().cpu().numpy()
        print(f"  (controllo) frame {c}: |filtrato - originale| medio nella fascia "
              f"{1000 * np.abs(cv2.resize(r, (fw, fh), interpolation=cv2.INTER_AREA) - a)[y0:y1, x0:x1][band].mean():.2f} x1000")
    text = "\n".join(rows)
    print(text)
    (out / "conf.txt").write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
