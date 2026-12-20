"""Chiusura delle fessure sulla maschera del frame di riferimento: cosa viene riempito e quanto resta della
fessura del cordino. Lavora come l'app: maschera a risoluzione proxy, chiusura, poi ritorno alla piena.
Uso: .venv\\Scripts\\python.exe tests\\diag_chiusura.py <mask.png> <sorgente> <cartella_out> [gap_px ...]
gap_px: larghezze a piena risoluzione da provare (predefinito: 0 e il valore dell'app).
"""
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from diag_cordino import widths  # noqa: E402
from monomatte.config import CFG  # noqa: E402
from monomatte.segment import close_gaps, gap_to_proxy, suggested_gap, upscale_mask  # noqa: E402
from monomatte.video_io import probe, proxy_size, read_image_any  # noqa: E402

CORD = (780, 940, 1450, 1900)      # finestra del cordino nel test di Aron (piena risoluzione)


def frame0(src: Path, w: int, h: int) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w, 3)


def overlay(rgb, mask, added):
    img = rgb.astype(np.float32)
    img[~mask] *= 0.35
    img[mask] = img[mask] * 0.7 + np.array([255, 99, 71], np.float32) * 0.3
    img[added] = img[added] * 0.25 + np.array([0, 240, 255], np.float32) * 0.75
    return np.clip(img, 0, 255).astype(np.uint8)


def main():
    mask_full = read_image_any(Path(sys.argv[1]))
    mask_full = mask_full if mask_full.ndim == 2 else mask_full[..., 0]
    src = Path(sys.argv[2])
    out = Path(sys.argv[3])
    out.mkdir(parents=True, exist_ok=True)
    info = probe(src)
    W, H = info.width, info.height
    pw, ph = proxy_size(W, H, int(CFG["proxy_max_side"]))
    gaps_full = [int(v) for v in sys.argv[4:]] or [0, suggested_gap(W, H)]
    m_proxy = cv2.resize((mask_full > 127).astype(np.float32), (pw, ph), interpolation=cv2.INTER_AREA) >= 0.5
    rgb = frame0(src, W, H)
    x0, x1, y0, y1 = CORD
    ys = range(y0, y1, 10)
    print(f"video {W}x{H}, proxy {pw}x{ph}; finestra cordino x {x0}-{x1}, y {y0}-{y1}")
    for g in gaps_full:
        k = gap_to_proxy(g, (H, W), (ph, pw))
        closed = close_gaps(m_proxy, k)
        full = upscale_mask(closed, W, H) > 127
        added = full & ~(upscale_mask(m_proxy, W, H) > 127)
        n, med, mx = widths(full.astype(np.uint8) * 255, x0, x1, ys)
        print(f"\nchiusura {g} px pieni ({k} px proxy): righe con fessura {n}/{len(ys)}, mediana {med} px, "
              f"max {mx} px; pixel aggiunti {int(added.sum())}")
        cnt, lab, stats, cents = cv2.connectedComponentsWithStats(added.astype(np.uint8), connectivity=8)
        comps = sorted(range(1, cnt), key=lambda i: -stats[i, cv2.CC_STAT_AREA])
        for i in comps[:12]:
            ys_i, xs_i = np.nonzero(lab == i)
            (_, _), (rw, rh), _ = cv2.minAreaRect(np.column_stack([xs_i, ys_i]).astype(np.float32))
            print(f"   zona {i:3d}: {stats[i, cv2.CC_STAT_AREA]:6d} px, centro ({cents[i][0]:.0f},{cents[i][1]:.0f}), "
                  f"rettangolo {max(rw, rh):.0f}x{min(rw, rh):.0f}")
        ov = overlay(rgb, full, added)
        s = 960 / H
        small = cv2.resize(ov, (int(W * s), 960), interpolation=cv2.INTER_AREA)
        cv2.imwrite(str(out / f"chiusura_{g:02d}px_intero.png"), cv2.cvtColor(small, cv2.COLOR_RGB2BGR))
        crop = ov[y0 - 100:min(H, y1 + 100), x0 - 120:x1 + 120]
        crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
        cv2.imwrite(str(out / f"chiusura_{g:02d}px_cordino.png"), cv2.cvtColor(crop, cv2.COLOR_RGB2BGR))


if __name__ == "__main__":
    main()
