"""Tempi per fase del filtro di stabilizzazione su N frame del matte (flusso DIS, filtro GPU, scrittura PNG).
Uso: .venv\\Scripts\\python.exe tests\\profile_stab.py <matte.mov> <sorgente> [N]
"""
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from monomatte.config import CFG  # noqa: E402
from monomatte.stabilize import TemporalStabilizer  # noqa: E402
from monomatte.video_io import FrameReader, probe, proxy_size, write_png16  # noqa: E402
from stabilizza import matte_frames  # noqa: E402


def sync():
    if torch.cuda.is_available():
        torch.cuda.synchronize()


def main():
    matte, src = Path(sys.argv[1]), Path(sys.argv[2])
    n = int(sys.argv[3]) if len(sys.argv) > 3 else 30
    mi, si = probe(matte), probe(src)
    pw, ph = proxy_size(si.width, si.height, int(CFG["proxy_max_side"]))
    print(f"GPU: {torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'NESSUNA'}; "
          f"cv2 threads {cv2.getNumThreads()}; proxy {pw}x{ph}; matte {mi.width}x{mi.height}")
    if torch.cuda.is_available():
        free, tot = torch.cuda.mem_get_info()
        print(f"VRAM libera {free / 2**30:.1f} / {tot / 2**30:.1f} GB")
    t = time.perf_counter()
    grays = []
    with FrameReader(si, (pw, ph)) as rd:
        for _ in range(n):
            grays.append(cv2.cvtColor(rd.read(), cv2.COLOR_RGB2GRAY))
    print(f"lettura sorgente proxy: {1000 * (time.perf_counter() - t) / n:.1f} ms/frame")
    t = time.perf_counter()
    alphas = []
    for i, a in enumerate(matte_frames(matte, mi.width, mi.height, False)):
        alphas.append(a)
        if i + 1 == n:
            break
    print(f"lettura matte: {1000 * (time.perf_counter() - t) / n:.1f} ms/frame")

    stab = TemporalStabilizer(n, (mi.height, mi.width), (ph, pw), 2)
    small = [stab._small(g) for g in grays]
    print(f"flusso calcolato a {stab.fw}x{stab.fh}")
    t = time.perf_counter()
    for i in range(10):
        stab._flow(small[i], small[i + 1])
    print(f"DIS medium (1 flusso): {100 * (time.perf_counter() - t):.1f} ms")

    t = time.perf_counter()
    outs = []
    for k, a in stab.run(iter(alphas), iter(grays)):
        outs.append(a)
    sync()
    tot = time.perf_counter() - t
    print(f"run completo (2 flussi + filtro): {1000 * tot / n:.1f} ms/frame")

    # solo il filtro, con flussi già pronti
    A, Gt, Ff, Fb = {}, {}, {}, {}
    with torch.inference_mode():
        for j in range(5):
            A[j] = stab._upload(alphas[j])
            Gt[j] = torch.from_numpy(small[j]).cuda().float().div_(255)[None]
        for j in range(4):
            Ff[j] = stab._flow(small[j], small[j + 1])
            Fb[j + 1] = stab._flow(small[j + 1], small[j])
        sync()
        t = time.perf_counter()
        for _ in range(10):
            r = stab._filter(2, A, Gt, Ff, Fb)
        sync()
        print(f"solo filtro GPU: {100 * (time.perf_counter() - t):.1f} ms/frame")
        t = time.perf_counter()
        for _ in range(10):
            a16 = (r.float() * 65535.0 + 0.5).to(torch.int32).cpu().numpy().astype(np.uint16)
        print(f"GPU->CPU + uint16: {100 * (time.perf_counter() - t):.1f} ms/frame")
    tmp = ROOT / "temp" / "profile_png"
    tmp.mkdir(parents=True, exist_ok=True)
    t = time.perf_counter()
    for i in range(10):
        write_png16(tmp / f"{i:06d}.png", a16)
    print(f"PNG16 (1 thread): {100 * (time.perf_counter() - t):.1f} ms/frame")
    for p in tmp.glob("*.png"):
        p.unlink()
    tmp.rmdir()


if __name__ == "__main__":
    main()
