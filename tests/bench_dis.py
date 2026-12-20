"""Tempo del flusso ottico DIS (OpenCV, CPU) per coppia di frame, a diverse risoluzioni e preset.
Uso: .venv\\Scripts\\python.exe tests\\bench_dis.py <video>
"""
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from monomatte.video_io import FrameReader, probe, proxy_size  # noqa: E402


def main():
    info = probe(sys.argv[1])
    for side in (720, 960, 1280):
        w, h = proxy_size(info.width, info.height, side)
        with FrameReader(info, (w, h)) as rd:
            fr = [cv2.cvtColor(rd.read(), cv2.COLOR_RGB2GRAY) for _ in range(12)]
        for name, preset in (("FAST", cv2.DISOPTICAL_FLOW_PRESET_FAST), ("MEDIUM", cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)):
            dis = cv2.DISOpticalFlow_create(preset)
            dis.calc(fr[0], fr[1], None)
            t0 = time.perf_counter()
            for i in range(10):
                f = dis.calc(fr[i], fr[i + 1], None)
            dt = (time.perf_counter() - t0) / 10
            print(f"{w}x{h} {name:6s}: {dt * 1000:6.1f} ms per flusso, |flusso| medio {np.abs(f).mean():.3f} px")


if __name__ == "__main__":
    main()
