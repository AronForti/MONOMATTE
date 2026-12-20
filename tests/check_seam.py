"""Continuita' del matte attorno al frame di riferimento (giunzione passaggio indietro / avanti).
Uso: .venv\\Scripts\\python.exe tests\\check_seam.py <matte.mov> <ref>
Stampa la differenza media |alpha(i) - alpha(i-1)| per i frame vicini al riferimento: alla giunzione non deve
esserci un salto molto piu' grande dei frame normali."""
import subprocess
import sys

import numpy as np


def main():
    mov, ref = sys.argv[1], int(sys.argv[2])
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                        "-of", "csv=p=0", mov], capture_output=True, text=True, check=True)
    w, h = map(int, r.stdout.strip().split(","))
    lo, hi = max(0, ref - 6), ref + 6
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", mov, "-vf", f"select=between(n\\,{lo}\\,{hi}),scale=960:-2",
                        "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, check=True)
    hh = int(round(h * 960 / w / 2) * 2)
    a = np.frombuffer(r.stdout, np.uint8).reshape(-1, hh, 960).astype(np.float32) / 255.0
    diffs = [float(np.abs(a[k] - a[k - 1]).mean()) for k in range(1, len(a))]
    for k, d in enumerate(diffs, start=lo + 1):
        tag = "  <- giunzione (ref-1 -> ref)" if k == ref else ""
        print(f"  frame {k - 1:4d} -> {k:4d}: diff media {d:.4f}{tag}")
    normal = np.median([d for k, d in enumerate(diffs, start=lo + 1) if k != ref])
    seam = diffs[ref - lo - 1]
    print(f"[giunzione] {seam:.4f} vs mediana {normal:.4f} -> rapporto {seam / max(normal, 1e-6):.2f}")


if __name__ == "__main__":
    main()
