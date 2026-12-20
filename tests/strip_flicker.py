"""Striscia di frame consecutivi su un ritaglio: sorgente sopra, matte sotto (per guardare il flicker da vicino).
Uso: .venv\\Scripts\\python.exe tests\\strip_flicker.py <matte.mov> <sorgente> <x> <y> <frame_iniziale> [n=8] [lato=288] [uscita.png]
"""
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from diag_flicker import frames  # noqa: E402
from monomatte.video_io import probe, write_png8  # noqa: E402


def main():
    matte, src = Path(sys.argv[1]), Path(sys.argv[2])
    x, y, t0 = int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5])
    n = int(sys.argv[6]) if len(sys.argv) > 6 else 8
    side = int(sys.argv[7]) if len(sys.argv) > 7 else 288
    out = Path(sys.argv[8]) if len(sys.argv) > 8 else ROOT / "tests" / "out" / "flicker" / f"strip_x{x}_y{y}_f{t0}.png"
    info = probe(matte)
    w, h = info.width, info.height
    x0, y0 = int(np.clip(x - side // 2, 0, w - side)), int(np.clip(y - side // 2, 0, h - side))
    top, bot = [], []
    for t, (a16, rgb) in enumerate(zip(frames(matte, w, h, "gray16le"), frames(src, w, h, "rgb24"))):
        if t < t0:
            continue
        if t >= t0 + n:
            break
        s = cv2.cvtColor(rgb[y0:y0 + side, x0:x0 + side], cv2.COLOR_RGB2BGR).copy()
        m = cv2.cvtColor((a16[y0:y0 + side, x0:x0 + side] >> 8).astype(np.uint8), cv2.COLOR_GRAY2BGR)
        cv2.putText(s, str(t), (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2, cv2.LINE_AA)
        top.append(s)
        bot.append(m)
    write_png8(out, np.vstack([np.hstack(top), np.hstack(bot)]))
    print("->", out)


if __name__ == "__main__":
    main()
