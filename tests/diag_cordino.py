"""Misura la fessura del cordino: larghezza nella maschera SAM (frame 0), dopo la chiusura che MatAnyone applica
(dilate 10 + erode 10) e nel matte finale al frame 0.
Uso: .venv\\Scripts\\python.exe tests\\diag_cordino.py <mask.png> <matte.mov> [x_min x_max y_min y_max]
"""
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from monomatte.video_io import probe, read_image_any  # noqa: E402


def gaps(mask_row: np.ndarray, x0: int, x1: int):
    """Corse di sfondo (0) chiuse tra due tratti di primo piano nella finestra [x0, x1)."""
    seg = mask_row[x0:x1] > 127
    out, run = [], None
    for i, v in enumerate(seg):
        if not v and run is None:
            run = i
        elif v and run is not None:
            if run > 0:                  # sfondo con primo piano a sinistra e a destra
                out.append((x0 + run, i - run))
            run = None
    return out


def widths(m, x0, x1, ys):
    w = [g[1] for y in ys for g in gaps(m[y], x0, x1)]
    return (len(w), int(np.median(w)) if w else 0, int(max(w)) if w else 0)


def main():
    mask = read_image_any(Path(sys.argv[1]))
    mask = mask if mask.ndim == 2 else mask[..., 0]
    matte = Path(sys.argv[2])
    x0, x1, y0, y1 = (int(v) for v in sys.argv[3:7]) if len(sys.argv) > 6 else (780, 940, 1450, 1900)
    ys = range(y0, y1, 10)
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (10, 10))
    closed = cv2.erode(cv2.dilate((mask > 0).astype(np.uint8) * 255, k), k)
    info = probe(matte)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(matte), "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "gray", "-"], capture_output=True, check=True).stdout
    a0 = np.frombuffer(raw, np.uint8).reshape(info.height, info.width)
    for name, m in (("maschera SAM", mask), ("dopo chiusura 10 px (come MatAnyone)", closed), ("matte frame 0", a0)):
        n, med, mx = widths(m, x0, x1, ys)
        print(f"{name:38s}: righe con fessura {n:3d}/{len(ys)}, larghezza mediana {med} px, max {mx} px")


if __name__ == "__main__":
    main()
