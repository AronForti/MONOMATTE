"""Ritaglio ingrandito della sorgente (senza overlay) su alcuni frame, per capire cosa c'è in una zona.
Uso: .venv\\Scripts\\python.exe tests\\crop_sorgente.py <sorgente> <x0> <x1> <y0> <y1> <out.png> [frame ...]
"""
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from monomatte.video_io import probe  # noqa: E402


def grab(src: Path, idx: int, w: int, h: int, fps: float) -> np.ndarray:
    sel = f"select=eq(n\\,{idx})"
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-vf", sel, "-vsync", "0", "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w, 3)


def main():
    src = Path(sys.argv[1])
    x0, x1, y0, y1 = (int(v) for v in sys.argv[2:6])
    out = Path(sys.argv[6])
    frames = [int(v) for v in sys.argv[7:]] or [0]
    info = probe(src)
    tiles = []
    for f in frames:
        img = grab(src, f, info.width, info.height, 0)[y0:y1, x0:x1]
        img = cv2.resize(img, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
        cv2.putText(img, f"f{f}", (8, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 255), 2, cv2.LINE_AA)
        tiles.append(img)
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), np.hstack(tiles))
    print(f"scritto {out} ({len(tiles)} frame)")


if __name__ == "__main__":
    main()
