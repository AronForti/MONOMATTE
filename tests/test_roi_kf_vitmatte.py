"""Collaudo headless mirato per:
- read_frames_exact (identità bit a bit con FrameReader)
- AutoROI (attivazione su dettagli piccoli, disattivazione su attore intero, pan/deadzone)
- SAM 3 (video) con ROI auto + keyframe multipli (bidirezionale + salto tra KF) su occhiali veri
- SAM 3 -> ViTMatte (alpha morbido continuo, VRAM, offload, contact sheet visivo)
- CLI --engine sam3_vitmatte --keyframe

Uso: .venv\\Scripts\\python.exe tests\\test_roi_kf_vitmatte.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from monomatte.engines import AutoROI, ENGINES  # noqa: E402
from monomatte.pipeline import JobSettings, run_job  # noqa: E402
from monomatte.segment import MaskEditor, SHARED_SEG, upscale_mask  # noqa: E402
from monomatte.video_io import (  # noqa: E402
    FFMPEG, FrameReader, build_proxy, count_frames, probe, read_frames_exact, write_png8,
)

from test_media import media_path  # noqa: E402

# Video reale con occhiali da sole (non incluso): se manca si usa il campione pubblico di MatAnyone-E
SUNGLASSES_SRC = media_path("sunglasses") or Path("__nessuno__")
ACTOR_SRC = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
OUT = ROOT / "tests" / "out" / "roi_vitmatte"
results: list[tuple[str, bool]] = []


def check(name: str, cond: bool, detail: str = ""):
    results.append((name, bool(cond)))
    print(f"[{'OK ' if cond else 'KO '}] {name} {detail}", flush=True)


def make_clip(src: Path, dst: Path, frames: int):
    dst.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([
        FFMPEG, "-v", "error", "-y", "-i", str(src), "-frames:v", str(frames),
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-pix_fmt", "yuv420p", str(dst),
    ], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg clip fallito: {r.stderr}")


def read_mov_frames(path: Path, indices: list[int]) -> dict[int, np.ndarray]:
    info = probe(path)
    raw = read_frames_exact(info, indices)
    return {k: v[..., 0] for k, v in raw.items()}


def main() -> int:
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)

    # 1. Unit test AutoROI
    small_m = np.zeros((1080, 1920), np.uint8)
    small_m[300:370, 860:1040] = 255  # 180x70 (lenti occhiali tipiche in 1080p)
    roi_small = AutoROI.from_masks(1080, 1920, {0: small_m})
    check("AutoROI attiva su dettaglio piccolo (180x70 in 1080p)",
          roi_small.enabled and roi_small.side < 800 and roi_small.side >= 480,
          f"{roi_small.summary()} box={roi_small.box}")

    big_m = np.zeros((1080, 1920), np.uint8)
    big_m[120:1060, 620:1320] = 255   # attore piano medio (700x940)
    roi_big = AutoROI.from_masks(1080, 1920, {0: big_m})
    check("AutoROI spento su attore intero", not roi_big.enabled and roi_big.box == (0, 0, 1920, 1080),
          f"{roi_big.summary()} box={roi_big.box}")

    # Deadzone & pan
    box0 = roi_small.box
    s = box0[2] - box0[0]
    crop_center = torch.zeros((s, s), dtype=torch.float32)
    crop_center[s // 2 - 20:s // 2 + 20, s // 2 - 40:s // 2 + 40] = 1.0
    roi_small.update_from_crop_alpha(crop_center, 1)
    check("AutoROI deadzone tiene fermo il crop al centro", roi_small.box == box0, f"{box0} -> {roi_small.box}")

    crop_shifted = torch.zeros((s, s), dtype=torch.float32)
    crop_shifted[s // 2 - 20:s // 2 + 20, int(s * 0.72):int(s * 0.96)] = 1.0
    roi_small.update_from_crop_alpha(crop_shifted, 2)
    check("AutoROI insegue quando l'oggetto si sposta verso il bordo",
          roi_small.box[0] > box0[0] and (roi_small.box[2] - roi_small.box[0]) == s,
          f"x0: {box0[0]} -> {roi_small.box[0]}")
    roi_small.snap_to_keyframe(0)
    check("AutoROI snap_to_keyframe ripristina il box esatto", roi_small.box == box0)

    # 2. Prepara clip breve dallo shot occhiali (o fallback attore)
    src_video = SUNGLASSES_SRC if SUNGLASSES_SRC.exists() else ACTOR_SRC
    n_frames = 36
    clip_glass = OUT / "glass_36f.mp4"
    make_clip(src_video, clip_glass, n_frames)
    info = probe(clip_glass)
    proxy = build_proxy(info, 1280, OUT / "glass_proxy.raw")

    # 3. read_frames_exact bit-identico a FrameReader
    want = [0, 8, 24, 35]
    exact = read_frames_exact(info, want)
    seq = {}
    with FrameReader(info) as rd:
        for i in range(n_frames):
            fr = rd.read()
            if i in want:
                seq[i] = fr
    same = all(np.array_equal(exact[k], seq[k]) for k in want)
    check("read_frames_exact bit-identico a FrameReader", same, f"indici={want}")

    # 4. Rileva occhiali/lenti su due keyframe (f8 e f24) con SAM 3
    prompt_used = "sunglasses lenses" if SUNGLASSES_SRC.exists() else "head"
    kf_masks: dict[int, np.ndarray] = {}
    for kf in (8, 24):
        rgb_p = np.array(proxy.frames[kf])
        inst = SHARED_SEG.detect(("test_kf", kf), rgb_p, prompt_used, 0.35)
        if not inst and prompt_used == "sunglasses lenses":
            prompt_used = "sunglasses"
            inst = SHARED_SEG.detect(("test_kf", kf), rgb_p, prompt_used, 0.35)
        ed = MaskEditor((proxy.height, proxy.width))
        ed.set_instances(inst)
        fm = ed.final_mask()
        kf_masks[kf] = upscale_mask(fm, info.width, info.height)
    check(f"SAM 3 rileva '{prompt_used}' su f8 e f24",
          all(m.any() for m in kf_masks.values()),
          f"px=({int((kf_masks[8] > 127).sum())}, {int((kf_masks[24] > 127).sum())})")

    # 5. Run SAM 3 (video) con ROI auto + 2 keyframe [8, 24]
    st_sam = JobSettings(engine="sam3", ref=8, stabilize=0)
    res_sam = run_job(info, proxy, kf_masks[8], st_sam, OUT / "sam_out", extra_keyframes=kf_masks)
    sam_mov = res_sam["output"]
    check("SAM 3 multi-KF + ROI auto completato",
          sam_mov.exists() and count_frames(sam_mov) == n_frames and "ROI auto" in res_sam.get("roi", "")
          and res_sam.get("keyframes") == [8, 24],
          f"{res_sam.get('roi')} | fps={res_sam['model_fps']:.1f} | VRAM={res_sam['vram_gb']:.2f} GB")

    # Verifica frame SAM su f0 (indietro), f8 (KF), f16 (medio), f24 (KF), f35 (avanti)
    sample_idx = [0, 8, 16, 24, 35]
    sam_f = read_mov_frames(sam_mov, sample_idx)
    iou_k8 = float(((sam_f[8] > 127) & (kf_masks[8] > 127)).sum()) / max(1, float(((sam_f[8] > 127) | (kf_masks[8] > 127)).sum()))
    iou_k24 = float(((sam_f[24] > 127) & (kf_masks[24] > 127)).sum()) / max(1, float(((sam_f[24] > 127) | (kf_masks[24] > 127)).sum()))
    all_nonempty = all((sam_f[k] > 127).sum() > 100 for k in sample_idx)
    check("SAM 3 rispetta f8/f24 e propaga bidirezionalmente f0..f35",
          iou_k8 > 0.99 and iou_k24 > 0.99 and all_nonempty,
          f"IoU(f8)={iou_k8:.4f} IoU(f24)={iou_k24:.4f} areas={[int((sam_f[k] > 127).sum()) for k in sample_idx]}")

    # 6. Run SAM 3 -> ViTMatte con ROI auto + 2 keyframe [8, 24]
    st_vit = JobSettings(engine="sam3_vitmatte", ref=8, erode=6, dilate=6, stabilize=1)
    res_vit = run_job(info, proxy, kf_masks[8], st_vit, OUT / "vit_out", extra_keyframes=kf_masks)
    vit_mov = res_vit["output"]
    vit_f = read_mov_frames(vit_mov, sample_idx)
    soft_counts = [int(((vit_f[k] > 12) & (vit_f[k] < 243)).sum()) for k in sample_idx]
    core_ok = all((vit_f[k] >= 250).sum() > 50 for k in sample_idx)
    vit_cpu = next(ENGINES["sam3_vitmatte"].vit.parameters()).device.type == "cpu"
    check("SAM 3 -> ViTMatte: matte morbido, 36 frame, VRAM < 10 GB, ViTMatte offloaded in CPU",
          vit_mov.exists() and count_frames(vit_mov) == n_frames and min(soft_counts) > 20 and core_ok
          and res_vit["vram_gb"] < 10.0 and vit_cpu,
          f"{res_vit.get('roi')} | fps={res_vit['model_fps']:.1f} | VRAM={res_vit['vram_gb']:.2f} GB | soft_px={soft_counts}")

    # Contact sheet visivo ritagliato attorno agli occhiali (RGB | SAM 3 ROI | SAM 3 -> ViTMatte)
    ys, xs = np.nonzero(kf_masks[8] > 127)
    pad = max(80, int(0.6 * max(xs.max() - xs.min(), ys.max() - ys.min())))
    cx0, cy0 = max(0, int(xs.min()) - pad), max(0, int(ys.min()) - pad)
    cx1, cy1 = min(info.width, int(xs.max()) + pad), min(info.height, int(ys.max()) + pad)
    rgb_samples = read_frames_exact(info, sample_idx)
    rows = []
    for k in sample_idx:
        r_crop = rgb_samples[k][cy0:cy1, cx0:cx1]
        s_crop = cv2.cvtColor(sam_f[k][cy0:cy1, cx0:cx1], cv2.COLOR_GRAY2RGB)
        v_crop = cv2.cvtColor(vit_f[k][cy0:cy1, cx0:cx1], cv2.COLOR_GRAY2RGB)
        # scala a larghezza uniforme 360px per pannello
        tw = 360
        th = max(64, int(round((cy1 - cy0) * tw / max(1, cx1 - cx0))))
        row = np.hstack([
            cv2.resize(r_crop, (tw, th), interpolation=cv2.INTER_AREA),
            cv2.resize(s_crop, (tw, th), interpolation=cv2.INTER_AREA),
            cv2.resize(v_crop, (tw, th), interpolation=cv2.INTER_AREA),
        ])
        lbl = f"f{k}" + (" [KF]" if k in (8, 24) else "")
        cv2.putText(row, f"{lbl} RGB", (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 220, 120), 2)
        cv2.putText(row, "SAM 3 (ROI auto)", (tw + 8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 220, 120), 2)
        cv2.putText(row, "SAM 3 -> ViTMatte", (2 * tw + 8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 220, 120), 2)
        rows.append(row)
    sheet = OUT / "compare_lenses.png"
    write_png8(sheet, cv2.cvtColor(np.vstack(rows), cv2.COLOR_RGB2BGR))
    print(f"[vis] contact sheet salvato in {sheet}", flush=True)

    proxy.release()

    # 7. Test attore intero (AutoROI deve restare spento) + CLI --engine sam3_vitmatte --keyframe
    clip_act = OUT / "actor_16f.mp4"
    make_clip(ACTOR_SRC, clip_act, 16)
    ainfo = probe(clip_act)
    aproxy = build_proxy(ainfo, 1280, OUT / "actor_proxy.raw")
    inst0 = SHARED_SEG.detect(("act", 0), np.array(aproxy.frames[0]), "person", 0.5)
    ed0 = MaskEditor((aproxy.height, aproxy.width))
    ed0.set_instances(inst0)
    m0 = upscale_mask(ed0.final_mask(), ainfo.width, ainfo.height)
    inst10 = SHARED_SEG.detect(("act", 10), np.array(aproxy.frames[10]), "person", 0.5)
    ed10 = MaskEditor((aproxy.height, aproxy.width))
    ed10.set_instances(inst10)
    m10 = upscale_mask(ed10.final_mask(), ainfo.width, ainfo.height)
    m0_path, m10_path = OUT / "act_f0.png", OUT / "act_f10.png"
    write_png8(m0_path, m0)
    write_png8(m10_path, m10)
    aproxy.release()

    cli_out = OUT / "cli_out"
    r = subprocess.run([
        sys.executable, str(ROOT / "cli.py"), str(clip_act),
        "--engine", "sam3_vitmatte", "--ref", "0", "--mask", str(m0_path),
        "--keyframe", f"10:{m10_path}", "--stabilize", "0", "--out", str(cli_out),
    ], capture_output=True, text=True)
    cli_mov = cli_out / "actor_16f_mask.mov"
    check("CLI sam3_vitmatte + --keyframe exit 0 e frame intero",
          r.returncode == 0 and cli_mov.exists() and count_frames(cli_mov) == 16 and "frame intero" in r.stdout,
          f"rc={r.returncode} mov={cli_mov.exists()} | {r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-200:]}")

    ok = sum(1 for _, c in results if c)
    print(f"\n{ok}/{len(results)} controlli superati", flush=True)
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
