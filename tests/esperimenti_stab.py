"""Varianti del filtro di stabilizzazione a confronto, tutto in memoria (niente export), sulla zona dei capelli.

Misure nella fascia di bordo (alpha 0.02..0.98 dilatata):
  zigzag   = energia dei "va e torna" frame su frame: min(|a(t)-a(t-1)|, |a(t+1)-a(t)|) quando i due salti hanno
             segno opposto. Un bordo che si muove davvero va in una direzione; il flicker va avanti e indietro.
  d2 fermo = |a(t) - (a(t-1)+a(t+1))/2| dove la sorgente è ferma.
  semi     = pixel semitrasparenti (0.1..0.9) nei frame in movimento, rispetto all'originale: se cresce molto
             il filtro sta ammorbidendo/strisciando i bordi in moto (scia).
Uso: .venv\\Scripts\\python.exe tests\\esperimenti_stab.py <matte.mov> <sorgente> <log.txt>
"""
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from monomatte.config import CFG  # noqa: E402
from monomatte.stabilize import TemporalStabilizer  # noqa: E402
from monomatte.video_io import FrameReader, probe, proxy_size  # noqa: E402
from stabilizza import matte_frames  # noqa: E402

ROI = (240, 200, 760, 560)
STILL = 3.0 / 255.0
VARIANTS = [
    ("r2 flusso 384", dict(radius=2, sigma_t=1.7, tau=0.3, flow_max_side=384)),
    ("r2 flusso 480", dict(radius=2, sigma_t=1.7, tau=0.3, flow_max_side=480)),
    ("r2 flusso 640", dict(radius=2, sigma_t=1.7, tau=0.3, flow_max_side=640)),
    ("r3 flusso 640", dict(radius=3, sigma_t=2.5, tau=0.3, flow_max_side=640)),
]


class Meter:
    def __init__(self, src_roi):
        self.src = src_roi
        self.win = []
        self.zig = self.d2s = self.semi_move = 0.0
        self.n_band = self.n_still = 0

    def add(self, t, a):
        self.win = (self.win + [(t, a)])[-3:]
        if len(self.win) < 3:
            return
        (t0, a0), (t1, a1), (t2, a2) = self.win
        band = cv2.dilate(((a1 > 0.02) & (a1 < 0.98)).astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)
        d1, d2 = a1 - a0, a2 - a1
        zz = np.where(np.sign(d1) * np.sign(d2) < 0, np.minimum(np.abs(d1), np.abs(d2)), 0.0)
        s0, s1, s2 = self.src[t0], self.src[t1], self.src[t2]
        still = (np.abs(s2 - s1) < STILL) & (np.abs(s1 - s0) < STILL)
        self.zig += float(zz[band].sum())
        self.d2s += float(np.abs(a1 - 0.5 * (a0 + a2))[band & still].sum())
        self.n_band += int(band.sum())
        self.n_still += int((band & still).sum())
        self.semi_move += float(((a1 > 0.1) & (a1 < 0.9) & ~still).sum())

    def result(self):
        return (1000 * self.zig / max(self.n_band, 1), 1000 * self.d2s / max(self.n_still, 1), self.semi_move)


def main():
    matte, src, log = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    mi, si = probe(matte), probe(src)
    pw, ph = proxy_size(si.width, si.height, int(CFG["proxy_max_side"]))
    x0, y0, x1, y1 = ROI
    t = time.time()
    alphas = list(matte_frames(matte, mi.width, mi.height, False))
    grays, src_roi = [], []
    with FrameReader(si) as rd:
        while True:
            fr = rd.read()
            if fr is None:
                break
            g = cv2.cvtColor(fr, cv2.COLOR_RGB2GRAY)
            src_roi.append(cv2.GaussianBlur(g[y0:y1, x0:x1].astype(np.float32) / 255.0, (5, 5), 0))
            grays.append(cv2.resize(g, (pw, ph), interpolation=cv2.INTER_AREA))
    n = min(len(alphas), len(grays))
    print(f"caricati {n} frame in {time.time() - t:.1f} s")
    lines = []
    base = Meter(src_roi)
    for i in range(n):
        base.add(i, alphas[i][y0:y1, x0:x1].astype(np.float32) / 65535.0)
    z0, d0, s0 = base.result()
    lines.append(f"{'originale':28s} zigzag {z0:6.2f}  d2 fermo {d0:6.2f}  semi in moto {s0:9.0f}")
    print(lines[-1], flush=True)
    for name, kw in VARIANTS:
        t = time.time()
        st = TemporalStabilizer(n, (mi.height, mi.width), (ph, pw), **kw)
        m = Meter(src_roi)
        for k, a in st.run(iter(alphas[:n]), iter(grays[:n])):
            m.add(k, a[y0:y1, x0:x1].float().cpu().numpy())
        z, d, s = m.result()
        lines.append(f"{name:28s} zigzag {z:6.2f} ({100 * (1 - z / z0):3.0f}% in meno)  d2 fermo {d:6.2f} "
                     f"({100 * (1 - d / d0):3.0f}% in meno)  semi in moto {s / s0:5.2f}x   [{time.time() - t:.0f} s]")
        print(lines[-1], flush=True)
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
