"""Smoke test: SAM 3 (testo 'person' + click) e MatAnyone-E sul video di esempio.
Uso: .venv\\Scripts\\python.exe tests\\smoke_models.py
"""
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from monomatte.models import resolve_model_path  # noqa: E402  (models\, config.json o comfyui_dir)
SAM3_CKPT = resolve_model_path("sam3") or ROOT / "models" / "sam3.pt"
SAMPLE = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
OUT = ROOT / "tests" / "out"
OUT.mkdir(parents=True, exist_ok=True)


def gb(x):
    return f"{x / 1024**3:.2f} GB"


def read_frames(path):
    cap = cv2.VideoCapture(str(path))
    frames = []
    while True:
        ok, bgr = cap.read()
        if not ok:
            break
        frames.append(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    cap.release()
    return frames


def test_sam3(frame_rgb):
    from PIL import Image
    from sam3.model_builder import build_sam3_image_model
    from sam3.model.sam3_image_processor import Sam3Processor

    t0 = time.time()
    model = build_sam3_image_model(checkpoint_path=str(SAM3_CKPT), load_from_HF=False,
                                   enable_inst_interactivity=True, device="cuda")
    print(f"[sam3] caricato in {time.time() - t0:.1f}s, VRAM {gb(torch.cuda.memory_allocated())}")
    proc = Sam3Processor(model, confidence_threshold=0.5)
    t0 = time.time()
    with torch.inference_mode(), torch.autocast("cuda", dtype=torch.bfloat16):
        state = proc.set_image(Image.fromarray(frame_rgb))
        out = proc.set_text_prompt(state=state, prompt="person")
    masks, boxes, scores = out["masks"], out["boxes"], out["scores"]
    print(f"[sam3] testo 'person': {len(scores)} istanze, score {scores.float().cpu().numpy().round(3)}, "
          f"masks {tuple(masks.shape)} {masks.dtype}, {time.time() - t0:.2f}s")
    union = masks.any(dim=0).squeeze().cpu().numpy() if len(scores) else np.zeros(frame_rgb.shape[:2], bool)

    # click positivo al centro della prima istanza -> predict_inst
    if len(scores):
        ys, xs = np.nonzero(masks[0].squeeze().cpu().numpy())
        pt = np.array([[xs.mean(), ys.mean()]], dtype=np.float32)
        with torch.inference_mode(), torch.autocast("cuda", dtype=torch.bfloat16):
            m, s, low = model.predict_inst(state, point_coords=pt, point_labels=np.array([1]),
                                           multimask_output=False)
        print(f"[sam3] predict_inst: masks {m.shape} {m.dtype}, score {np.round(s, 3)}")
        inter = np.logical_and(m[0] > 0, union).sum() / max(1, union.sum())
        print(f"[sam3] sovrapposizione click/testo: {inter:.3f}")
    cv2.imwrite(str(OUT / "sam3_union_mask.png"), (union * 255).astype(np.uint8))
    print(f"[sam3] VRAM picco {gb(torch.cuda.max_memory_allocated())}")
    del model, proc, state
    torch.cuda.empty_cache()
    return union


def test_matanyone_e(frames, mask_u8):
    from hydra import compose, initialize_config_dir
    from hydra.core.global_hydra import GlobalHydra
    from omegaconf import open_dict
    import matanyone_e
    from matanyone_e.model.matanyone_e import MatAnyoneE
    from matanyone_e.inference.inference_core import InferenceCore
    from matanyone_e.utils.inference_utils import gen_dilate, gen_erosion

    cfg_dir = str(Path(matanyone_e.__file__).parent / "config")
    GlobalHydra.instance().clear()
    with initialize_config_dir(version_base="1.3.2", config_dir=cfg_dir):
        cfg = compose(config_name="eval_matanyone_config")
    with open_dict(cfg):
        cfg["weights"] = str(ROOT / "models" / "matanyone_e.pth")
    net = MatAnyoneE(cfg, single_object=True).cuda().eval()
    net.load_state_dict(torch.load(cfg.weights, map_location="cuda"), strict=True)
    proc = InferenceCore(net, cfg=cfg)

    m = gen_erosion(gen_dilate(mask_u8, 10, 10), 10, 10)
    mask_t = torch.from_numpy(m).float().cuda()
    torch.cuda.reset_peak_memory_stats()
    alphas, times = [], []
    with torch.inference_mode(), torch.autocast("cuda"):
        f0 = torch.from_numpy(frames[0]).permute(2, 0, 1).float().cuda() / 255.0
        out = proc.step(f0, mask_t, objects=[1])
        out = proc.step(f0, first_frame_pred=True)
        for _ in range(10):
            out = proc.step(f0, first_frame_pred=True)
        alphas.append(proc.output_prob_to_mask(out).float().cpu().numpy())
        for fr in frames[1:]:
            img = torch.from_numpy(fr).permute(2, 0, 1).float().cuda() / 255.0
            torch.cuda.synchronize(); t0 = time.perf_counter()
            out = proc.step(img)
            a = proc.output_prob_to_mask(out)
            torch.cuda.synchronize(); times.append(time.perf_counter() - t0)
            alphas.append(a.float().cpu().numpy())
    h, w = frames[0].shape[:2]
    med = float(np.median(times[5:])) if len(times) > 6 else float(np.median(times))
    print(f"[matanyone-e] {len(alphas)} frame {w}x{h}: {1 / med:.1f} FPS, VRAM picco {gb(torch.cuda.max_memory_allocated())}")
    a = np.stack(alphas)
    soft = ((a > 0.02) & (a < 0.98)).mean()
    print(f"[matanyone-e] alpha min {a.min():.3f} max {a.max():.3f} media {a.mean():.3f}, pixel semitrasparenti {soft:.4f}")
    for i in (0, len(alphas) // 2, len(alphas) - 1):
        cv2.imwrite(str(OUT / f"mae_alpha_{i:04d}.png"), np.clip(a[i] * 255, 0, 255).astype(np.uint8))
    return a


def main():
    print("python", sys.version.split()[0], "torch", torch.__version__, torch.cuda.get_device_name(0))
    frames = read_frames(SAMPLE)
    print(f"[video] {SAMPLE.name}: {len(frames)} frame {frames[0].shape[1]}x{frames[0].shape[0]}")
    union = test_sam3(frames[0])
    test_matanyone_e(frames, (union * 255).astype(np.uint8))
    print("SMOKE OK")


if __name__ == "__main__":
    main()
