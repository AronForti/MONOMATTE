"""Disegna l'icona di MONOMATTE.exe (launcher/MONOMATTE.ico): quadrato nero, «M» bianca, punto verde come
nell'intestazione dell'app. Serve PIL (c'è nel .venv). Uso: .venv\\Scripts\\python.exe tools\\make_icon.py"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "launcher" / "MONOMATTE.ico"
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
GREEN = (117, 243, 72, 255)          # var(--mg-green) dell'interfaccia


def draw(size: int = 1024) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = size / 1024.0
    d.rounded_rectangle((24 * s, 24 * s, 1000 * s, 1000 * s), radius=150 * s, fill=(10, 11, 13, 255),
                        outline=(52, 56, 66, 255), width=max(1, int(14 * s)))
    # «M» geometrica in un solo poligono: aste verticali e V centrale con lo stesso spessore
    x0, x1, y0, y1 = 214 * s, 810 * s, 258 * s, 786 * s
    w = 132 * s
    mid = (x0 + x1) / 2
    v_top = y0 + (y1 - y0) * 0.40            # vertice superiore della V (lato esterno)
    k = w * 1.45                              # spessore verticale delle diagonali
    d.polygon([
        (x0, y1), (x0, y0), (x0 + w, y0), (mid, v_top), (x1 - w, y0), (x1, y0), (x1, y1), (x1 - w, y1),
        (x1 - w, y0 + k), (mid, v_top + k), (x0 + w, y0 + k), (x0 + w, y1),
    ], fill=(255, 255, 255, 255))
    # punto verde in alto a destra
    d.rounded_rectangle((838 * s, 96 * s, 930 * s, 188 * s), radius=14 * s, fill=GREEN)
    return img


def main() -> int:
    big = draw()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    frames = [big.resize((n, n), Image.LANCZOS) for n in SIZES]
    frames[-1].save(OUT, format="ICO", sizes=[(n, n) for n in SIZES], append_images=frames[:-1])
    big.resize((256, 256), Image.LANCZOS).save(OUT.with_suffix(".png"))
    print(f"{OUT} ({OUT.stat().st_size} byte, {len(SIZES)} formati)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
