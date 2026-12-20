"""Mappa del "va e torna" (flicker) nella zona dei capelli: originale | stabilizzato | sorgente, stessa scala.
Uso: .venv\\Scripts\\python.exe tests\\mappa_zigzag.py <matte.mov> <sorgente> <out.png> [raggio sigma tau]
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

ROI = (240, 200, 760, 560)


def zigzag_map(frames):
    acc, win = None, []
    for a in frames:
        win = (win + [a])[-3:]
        if len(win) < 3:
            continue
        d1, d2 = win[1] - win[0], win[2] - win[1]
        zz = np.where(np.sign(d1) * np.sign(d2) < 0, np.minimum(np.abs(d1), np.abs(d2)), 0.0)
        acc = zz if acc is None else acc + zz
    return acc


def main():
    matte, src, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    r = int(sys.argv[4]) if len(sys.argv) > 4 else 2
    sig = float(sys.argv[5]) if len(sys.argv) > 5 else 1.7
    tau = float(sys.argv[6]) if len(sys.argv) > 6 else 0.3
    mi, si = probe(matte), probe(src)
    pw, ph = proxy_size(si.width, si.height, int(CFG["proxy_max_side"]))
    x0, y0, x1, y1 = ROI
    alphas = list(matte_frames(matte, mi.width, mi.height, False))
    grays, last = [], None
    with FrameReader(si) as rd:
        while True:
            fr = rd.read()
            if fr is None:
                break
            last = fr
            grays.append(cv2.resize(cv2.cvtColor(fr, cv2.COLOR_RGB2GRAY), (pw, ph), interpolation=cv2.INTER_AREA))
    n = min(len(alphas), len(grays))
    orig = zigzag_map(a[y0:y1, x0:x1].astype(np.float32) / 65535.0 for a in alphas[:n])
    st = TemporalStabilizer(n, (mi.height, mi.width), (ph, pw), r, sigma_t=sig, tau=tau)
    stab = zigzag_map(a[y0:y1, x0:x1].float().cpu().numpy() for _, a in st.run(iter(alphas[:n]), iter(grays[:n])))
    scale = float(np.percentile(orig, 99.7)) or 1e-6

    def heat(m):
        return cv2.applyColorMap((np.clip(m / scale, 0, 1) * 255).astype(np.uint8), cv2.COLORMAP_INFERNO)
    sep = np.full((y1 - y0, 6, 3), 255, np.uint8)
    srcc = cv2.cvtColor(np.ascontiguousarray(last[y0:y1, x0:x1]), cv2.COLOR_RGB2BGR)
    write_png8(out, np.hstack([heat(orig), sep, heat(stab), sep, srcc]))
    print(f"zigzag totale: originale {orig.sum():.0f}, stabilizzato {stab.sum():.0f} "
          f"({100 * (1 - stab.sum() / orig.sum()):.0f}% in meno) -> {out}")


if __name__ == "__main__":
    main()
