"""Benchmark MatAnyone-E vs MatAnyone 2 sul video di esempio (stesso frame, stessa maschera).
Uso: .venv\\Scripts\\python.exe tests\\bench_engines.py [matanyone_e|matanyone2] [n_frame] [benchmark_cudnn 0/1]
"""
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
MASK = ROOT / "tests" / "out" / "sam3_union_mask.png"
CKPT = {
    "matanyone_e": ROOT / "models" / "matanyone_e.pth",
    "matanyone2": None,   # risolto da monomatte.models (models\, config.json o comfyui_dir)
}
if CKPT["matanyone2"] is None:
    sys.path.insert(0, str(ROOT))
    from monomatte.models import resolve_model_path  # noqa: E402
    CKPT["matanyone2"] = resolve_model_path("matanyone2") or ROOT / "models" / "matanyone2.pth"


def load(engine):
    from hydra import compose, initialize_config_dir
    from hydra.core.global_hydra import GlobalHydra
    from omegaconf import open_dict
    if engine == "matanyone_e":
        import matanyone_e as pkg
        from matanyone_e.model.matanyone_e import MatAnyoneE as Net
        from matanyone_e.inference.inference_core import InferenceCore
    else:
        import matanyone2 as pkg
        from matanyone2.model.matanyone2 import MatAnyone2 as Net
        from matanyone2.inference.inference_core import InferenceCore
    GlobalHydra.instance().clear()
    with initialize_config_dir(version_base="1.3.2", config_dir=str(Path(pkg.__file__).parent / "config")):
        cfg = compose(config_name="eval_matanyone_config")
    with open_dict(cfg):
        cfg["weights"] = str(CKPT[engine])
    net = Net(cfg, single_object=True).cuda().eval()
    net.load_state_dict(torch.load(cfg.weights, map_location="cuda"), strict=True)
    return InferenceCore(net, cfg=cfg)


def main():
    engine = sys.argv[1] if len(sys.argv) > 1 else "matanyone_e"
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 60
    if len(sys.argv) > 3 and sys.argv[3] == "1":
        torch.backends.cudnn.benchmark = True
    free, total = torch.cuda.mem_get_info()
    print(f"[{engine}] VRAM libera all'avvio {free / 1024**3:.2f} / {total / 1024**3:.2f} GB, cudnn.benchmark={torch.backends.cudnn.benchmark}")
    cap = cv2.VideoCapture(str(SAMPLE))
    frames = []
    while len(frames) < n:
        ok, bgr = cap.read()
        if not ok:
            break
        frames.append(torch.from_numpy(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)).permute(2, 0, 1).contiguous())
    max_short = int(sys.argv[4]) if len(sys.argv) > 4 else -1
    mask = torch.from_numpy(cv2.imread(str(MASK), cv2.IMREAD_GRAYSCALE)).float().cuda()

    def prep(fr):
        img = fr.cuda().float().unsqueeze(0) / 255.0
        h, w = img.shape[-2:]
        if max_short > 0 and min(h, w) > max_short:
            s = max_short / min(h, w)
            img = torch.nn.functional.interpolate(img, size=(round(h * s), round(w * s)), mode="area")
        return img[0]

    f0 = prep(frames[0])
    if f0.shape[-2:] != mask.shape:
        mask = torch.nn.functional.interpolate(mask[None, None], size=f0.shape[-2:], mode="nearest")[0, 0]
    proc = load(engine)
    torch.cuda.reset_peak_memory_stats()
    times = []
    with torch.inference_mode(), torch.autocast("cuda"):
        proc.step(f0, mask, objects=[1])
        out = proc.step(f0, first_frame_pred=True)
        for i, fr in enumerate(frames[1:]):
            img = prep(fr)
            torch.cuda.synchronize(); t0 = time.perf_counter()
            out = proc.step(img)
            a = proc.output_prob_to_mask(out)
            torch.cuda.synchronize(); times.append(time.perf_counter() - t0)
            if i < 3 or times[-1] > 5:
                print(f"  frame {i + 1}: {1000 * times[-1]:.0f} ms, VRAM picco {torch.cuda.max_memory_allocated() / 1024**3:.2f} GB", flush=True)
            if times[-1] > 5:
                print(f"[{engine}] INTERROTTO: frame oltre 5 s (VRAM insufficiente, spill in RAM)")
                return
    t = np.array(times[10:])
    print(f"[{engine}] {len(times)} frame {f0.shape[2]}x{f0.shape[1]}: mediana {1000 * np.median(t):.0f} ms "
          f"({1 / np.median(t):.1f} FPS), min {1000 * t.min():.0f} ms, max {1000 * t.max():.0f} ms, "
          f"VRAM picco {torch.cuda.max_memory_allocated() / 1024**3:.2f} GB")


if __name__ == "__main__":
    main()
