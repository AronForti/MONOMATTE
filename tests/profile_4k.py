"""Profilo VRAM/velocita' di MatAnyone-E a 4K: dopo il caricamento, dopo il warmup e durante i frame.
Uso: .venv\\Scripts\\python.exe tests\\profile_4k.py [n_frame] [work_short|native]
"""
import sys
import time
from pathlib import Path

import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from monomatte.engines import get_engine  # noqa: E402
from monomatte.video_io import FrameReader, probe, read_image_any  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def gb(x):
    return f"{x / 2**30:.2f} GB"


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    work = None if len(sys.argv) < 3 or sys.argv[2] == "native" else int(sys.argv[2])
    info = probe(ROOT / "tests" / "out" / "sample4k_tc.mov")
    mask = read_image_any(ROOT / "tests" / "out" / "cli" / "sample4k_tc_matte_MAE_mask_f00150.png")
    free, total = torch.cuda.mem_get_info()
    print(f"VRAM libera all'avvio {gb(free)} su {gb(total)} | lavoro {work or 'nativa'}")
    eng = get_engine("matanyone_e")
    eng.load()
    print(f"dopo load: allocata {gb(torch.cuda.memory_allocated())}")
    with FrameReader(info) as rd:
        frames = [rd.read().copy() for _ in range(n)]
    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()
    eng.begin(frames[0], mask, work_short=work)
    torch.cuda.synchronize()
    print(f"warmup: {time.perf_counter() - t0:.1f} s, picco {gb(torch.cuda.max_memory_allocated())}, "
          f"riservata {gb(torch.cuda.memory_reserved())}")
    torch.cuda.reset_peak_memory_stats()
    times = []
    for fr in frames[1:]:
        t0 = time.perf_counter()
        a = eng.step(fr)
        torch.cuda.synchronize()
        times.append(time.perf_counter() - t0)
    print(f"{len(times)} frame: mediana {1000 * np.median(times):.0f} ms ({1 / np.median(times):.2f} fps), "
          f"picco {gb(torch.cuda.max_memory_allocated())}, riservata {gb(torch.cuda.memory_reserved())}")
    free, _ = torch.cuda.mem_get_info()
    print(f"VRAM libera alla fine {gb(free)}")
    eng.end()


if __name__ == "__main__":
    main()
