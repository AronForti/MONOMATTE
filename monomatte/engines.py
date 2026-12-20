"""Motori di scontorno.
- MatAnyone-E / MatAnyone 2: maschera sul frame di riferimento + propagazione con memoria (alpha morbido).
- V-RMBG 3.0: automatico (nessuna maschera), autoregressivo frame per frame, lavora a 1024x1024.
Tutti restituiscono l'alpha come tensore CUDA float (H, W) in [0, 1] alla risoluzione piena del video."""
from __future__ import annotations

import gc
import importlib
from pathlib import Path
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np
import torch
import torch.nn.functional as F

from .config import CFG, checkpoint_available, checkpoint_path
from .models import resolve_model_path
from .segment import SHARED_SEG

DEVICE = torch.device("cuda" if torch.cuda.is_available() else "cpu")


class EngineError(RuntimeError):
    pass


def work_size(h: int, w: int, max_short: Optional[int]) -> tuple[int, int]:
    """Risoluzione di lavoro: lato corto limitato a max_short (None = nativa)."""
    if not max_short or min(h, w) <= max_short:
        return h, w
    s = max_short / min(h, w)
    return max(16, int(round(h * s))), max(16, int(round(w * s)))


class MatAnyoneEngine:
    needs_mask = True
    supports_keyframes = False

    def __init__(self, key: str, label: str, pkg: str, net_module: str, net_class: str, ckpt_key: str,
                 default_work: Optional[int]):
        self.key, self.label, self.pkg = key, label, pkg
        self.net_module, self.net_class, self.ckpt_key = net_module, net_class, ckpt_key
        self.default_work = default_work
        self.net = None
        self.cfg = None
        self.proc = None

    def available(self) -> tuple[bool, str]:
        if resolve_model_path(self.key) is not None:
            return True, ""
        return False, f"Modello {self.label} non scaricato: apri Impostazioni (⚙) in alto a destra e premi DOWNLOAD."

    def load(self):
        if self.net is not None:
            return
        from hydra import compose, initialize_config_dir
        from hydra.core.global_hydra import GlobalHydra
        from omegaconf import open_dict
        pkg = importlib.import_module(self.pkg)
        net_cls = getattr(importlib.import_module(self.net_module), self.net_class)
        ckpt = checkpoint_path(self.ckpt_key)
        GlobalHydra.instance().clear()
        with initialize_config_dir(version_base="1.3.2", config_dir=str(Path(pkg.__file__).parent / "config"),
                                   job_name="monomatte"):
            cfg = compose(config_name="eval_matanyone_config")
        with open_dict(cfg):
            cfg["weights"] = str(ckpt)
        net = net_cls(cfg, single_object=True).to(DEVICE).eval()
        net.load_state_dict(torch.load(str(ckpt), map_location=DEVICE), strict=True)
        self.net, self.cfg = net, cfg

    def begin(self, frame: np.ndarray, mask: np.ndarray, work_short: Optional[int] = None, warmup: int = 10,
              erode: int = 10, dilate: int = 10) -> torch.Tensor:
        """Inizia un passaggio (avanti o indietro) dal frame di riferimento con la sua maschera (uint8 0/255)."""
        self.load()
        core = importlib.import_module(f"{self.pkg}.inference.inference_core")
        utils = importlib.import_module(f"{self.pkg}.utils.inference_utils")
        self.proc = core.InferenceCore(self.net, cfg=self.cfg)
        H, W = frame.shape[:2]
        self.full = (H, W)
        self.work = work_size(H, W, work_short)
        m = mask
        if m.shape != self.work:
            m = cv2.resize(m, (self.work[1], self.work[0]), interpolation=cv2.INTER_NEAREST)
        if dilate > 0:
            m = utils.gen_dilate(m, int(dilate), int(dilate))
        if erode > 0:
            m = utils.gen_erosion(m, int(erode), int(erode))
        with torch.inference_mode(), torch.autocast(DEVICE.type, dtype=torch.float16):
            img = self._tensor(frame)
            mt = torch.from_numpy(np.ascontiguousarray(m, dtype=np.float32)).to(DEVICE)
            out = self.proc.step(img, mt, objects=[1])
            out = self.proc.step(img, first_frame_pred=True)
            for _ in range(max(0, int(warmup))):
                out = self.proc.step(img, first_frame_pred=True)
            return self._alpha(out)

    def step(self, frame: np.ndarray) -> torch.Tensor:
        with torch.inference_mode(), torch.autocast(DEVICE.type, dtype=torch.float16):
            return self._alpha(self.proc.step(self._tensor(frame)))

    def _tensor(self, frame: np.ndarray) -> torch.Tensor:
        t = torch.from_numpy(np.ascontiguousarray(frame)).to(DEVICE).permute(2, 0, 1).float().div_(255.0)
        if self.work != self.full:
            t = F.interpolate(t[None], size=self.work, mode="area")[0]
        return t

    def _alpha(self, out: torch.Tensor) -> torch.Tensor:
        a = self.proc.output_prob_to_mask(out).float()
        if tuple(a.shape[-2:]) != self.full:
            a = F.interpolate(a[None, None], size=self.full, mode="bilinear", align_corners=False)[0, 0]
        return a.clamp_(0.0, 1.0)

    def end(self):
        self.proc = None
        gc.collect()
        if DEVICE.type == "cuda":
            torch.cuda.empty_cache()


class VRMBGEngine:
    """V-RMBG 3.0 di Bria (pesi su richiesta su Hugging Face, licenza non commerciale)."""
    needs_mask = False
    supports_keyframes = False
    key, label, default_work = "vrmbg3", "V-RMBG 3.0", None
    REPO = "briaai/VRMBG-3.0"
    SIZE = 1024
    MEAN = (0.485, 0.456, 0.406)
    STD = (0.229, 0.224, 0.225)

    def __init__(self):
        self.model = None

    def _source(self) -> Optional[str]:
        p = resolve_model_path("vrmbg3")
        return str(p) if p is not None else None

    def available(self) -> tuple[bool, str]:
        if self._source():
            return True, ""
        return False, ("Pesi V-RMBG 3.0 non scaricati: apri Impostazioni (⚙), inserisci il token Hugging Face "
                       "(dopo aver chiesto accesso su huggingface.co/briaai/VRMBG-3.0) e premi DOWNLOAD.")

    def load(self):
        if self.model is not None:
            return
        src = self._source()
        if not src:
            raise EngineError(self.available()[1])
        from transformers import AutoModelForImageSegmentation
        self.model = AutoModelForImageSegmentation.from_pretrained(src, trust_remote_code=True).eval().half().to(DEVICE)
        self._mean = torch.tensor(self.MEAN, device=DEVICE).view(3, 1, 1)
        self._std = torch.tensor(self.STD, device=DEVICE).view(3, 1, 1)

    def begin(self, frame: np.ndarray, mask=None, **_) -> torch.Tensor:
        self.load()
        z = torch.zeros(3, self.SIZE, self.SIZE, device=DEVICE, dtype=torch.float16)
        self.prev_rgb, self.prev_alpha = z, torch.zeros(1, self.SIZE, self.SIZE, device=DEVICE, dtype=torch.float16)
        return self.step(frame)

    def step(self, frame: np.ndarray) -> torch.Tensor:
        H, W = frame.shape[:2]
        small = cv2.resize(frame, (self.SIZE, self.SIZE), interpolation=cv2.INTER_LINEAR)
        with torch.inference_mode():
            cur = torch.from_numpy(small).to(DEVICE).permute(2, 0, 1).float().div_(255.0)
            cur = ((cur - self._mean) / self._std).half()
            paired = torch.cat([cur, self.prev_rgb * self.prev_alpha], 0)[None]
            paired = paired.contiguous(memory_format=torch.channels_last)
            pred = self.model(paired)[-1].sigmoid().squeeze(0)          # (1, 1024, 1024)
            self.prev_rgb, self.prev_alpha = cur, pred
            a = F.interpolate(pred[None].float(), size=(H, W), mode="bilinear", align_corners=False)[0, 0]
            return a.clamp_(0.0, 1.0)

    def end(self):
        gc.collect()
        if DEVICE.type == "cuda":
            torch.cuda.empty_cache()


def _mask_bbox(mask: np.ndarray) -> Optional[tuple[int, int, int, int]]:
    ys, xs = np.nonzero(np.asarray(mask) > 127)
    if len(xs) == 0:
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())


def _clamp_square(cx: float, cy: float, side: int, W: int, H: int) -> tuple[int, int, int, int]:
    s = min(int(side), W, H)
    x0 = max(0, min(W - s, int(round(cx - s / 2.0))))
    y0 = max(0, min(H - s, int(round(cy - s / 2.0))))
    return x0, y0, x0 + s, y0 + s


class AutoROI:
    """Ritaglio dinamico quadrato ad alta risoluzione per SAM 3 quando l'oggetto è piccolo nel frame.
    Mantiene la finestra ferma finché l'oggetto resta nel nucleo centrale (zero jitter sulla memoria spaziale),
    poi insegue con pan smorzato e si riaggancia esattamente ai keyframe."""

    def __init__(self, H: int, W: int, enabled: bool, side: int,
                 kf_boxes: dict[int, tuple[int, int, int, int]],
                 kf_centers: dict[int, tuple[float, float]]):
        self.H, self.W = H, W
        self.enabled = enabled
        self.side = side
        self.kf_boxes = kf_boxes
        self.kf_centers = kf_centers
        self.sorted_kfs = sorted(kf_boxes)
        first = self.sorted_kfs[0]
        self.box = kf_boxes[first]

    @classmethod
    def from_masks(cls, H: int, W: int, masks: dict[int, np.ndarray]) -> "AutoROI":
        bboxes: dict[int, tuple[int, int, int, int]] = {}
        for k, m in masks.items():
            bb = _mask_bbox(m)
            if bb is not None:
                bboxes[int(k)] = bb
        if not bboxes:
            full = (0, 0, W, H)
            return cls(H, W, False, 0, {int(k): full for k in masks}, {int(k): (W / 2.0, H / 2.0) for k in masks})

        max_bw = max(b[2] - b[0] + 1 for b in bboxes.values())
        max_bh = max(b[3] - b[1] + 1 for b in bboxes.values())
        max_dim_frac = max(max_bw / W, max_bh / H)
        area_frac = (max_bw * max_bh) / float(W * H)

        enabled = False
        side = 0
        if min(W, H) >= 480 and max_dim_frac <= 0.45 and area_frac <= 0.25:
            min_side = min(max(384, int(round(min(W, H) * 0.28))), min(W, H))
            max_side = int(round(min(W, H) * 0.80))
            raw_side = int(round(max(max_bw, max_bh) * 3.2))
            cand = max(min_side, min(raw_side, max_side))
            cand = max(32, (cand // 2) * 2)
            if cand < int(min(W, H) * 0.85):
                enabled = True
                side = cand

        kf_boxes: dict[int, tuple[int, int, int, int]] = {}
        kf_centers: dict[int, tuple[float, float]] = {}
        for k in masks:
            ki = int(k)
            bb = bboxes.get(ki)
            cx = 0.5 * (bb[0] + bb[2]) if bb else W / 2.0
            cy = 0.5 * (bb[1] + bb[3]) if bb else H / 2.0
            kf_centers[ki] = (cx, cy)
            kf_boxes[ki] = _clamp_square(cx, cy, side, W, H) if enabled else (0, 0, W, H)
        return cls(H, W, enabled, side, kf_boxes, kf_centers)

    def snap_to_keyframe(self, kf_idx: int):
        if kf_idx in self.kf_boxes:
            self.box = self.kf_boxes[kf_idx]
            if self.enabled:
                self.side = self.box[2] - self.box[0]

    def summary(self) -> str:
        if not self.enabled:
            return "frame intero"
        zoom = max(self.W, self.H) / float(max(1, self.side))
        return f"ROI auto {self.side}×{self.side} ({zoom:.1f}×)"

    def update_from_crop_alpha(self, crop_alpha: torch.Tensor, frame_idx: int):
        if not self.enabled:
            return
        x0, y0, x1, y1 = self.box
        cur_s = x1 - x0
        fg = (crop_alpha > 0.5).nonzero(as_tuple=False)
        if fg.shape[0] >= 16:
            ly0, ly1 = int(fg[:, 0].min()), int(fg[:, 0].max())
            lx0, lx1 = int(fg[:, 1].min()), int(fg[:, 1].max())
            bw, bh = lx1 - lx0 + 1, ly1 - ly0 + 1
            new_s = cur_s
            if max(bw, bh) > 0.78 * cur_s and cur_s < min(self.W, self.H):
                new_s = min(min(self.W, self.H), (int(round(cur_s * 1.15)) // 2) * 2)
            ocx = x0 + 0.5 * (lx0 + lx1)
            ocy = y0 + 0.5 * (ly0 + ly1)
            ccx = x0 + 0.5 * cur_s
            ccy = y0 + 0.5 * cur_s
            min_margin = min(lx0, ly0, (cur_s - 1) - lx1, (cur_s - 1) - ly1)
            if (new_s == cur_s and abs(ocx - ccx) <= 0.14 * cur_s and abs(ocy - ccy) <= 0.14 * cur_s
                    and min_margin >= 0.15 * cur_s):
                return
            urg = min_margin < 0.08 * cur_s
            gain = 0.55 if urg else 0.35
            max_step = (0.16 if urg else 0.08) * new_s
            dx = float(np.clip((ocx - ccx) * gain, -max_step, max_step))
            dy = float(np.clip((ocy - ccy) * gain, -max_step, max_step))
            self.side = new_s
            self.box = _clamp_square(ccx + dx, ccy + dy, new_s, self.W, self.H)
            return

        # Oggetto temporaneamente occluso/assente: se siamo tra due keyframe, interpola la posizione
        prev_k = next((k for k in reversed(self.sorted_kfs) if k < frame_idx), None)
        next_k = next((k for k in self.sorted_kfs if k > frame_idx), None)
        if prev_k is not None and next_k is not None and next_k > prev_k:
            t = (frame_idx - prev_k) / float(next_k - prev_k)
            px, py = self.kf_centers[prev_k]
            nx, ny = self.kf_centers[next_k]
            tcx, tcy = px + t * (nx - px), py + t * (ny - py)
            ccx, ccy = x0 + 0.5 * cur_s, y0 + 0.5 * cur_s
            max_step = 0.06 * cur_s
            dx = float(np.clip((tcx - ccx) * 0.25, -max_step, max_step))
            dy = float(np.clip((tcy - ccy) * 0.25, -max_step, max_step))
            self.box = _clamp_square(ccx + dx, ccy + dy, cur_s, self.W, self.H)


class SAM3Engine:
    """Propagazione video nativa di SAM 3 (Sam3TrackerPredictor) riusando il checkpoint sam3.pt già caricato.
    Supporta ROI automatico ad alta risoluzione su oggetti piccoli e keyframe multipli di condizionamento."""
    needs_mask = True
    supports_keyframes = True
    key, label, default_work = "sam3", "SAM 3 (video)", None

    def __init__(self):
        self.model = None
        self.tracker = None
        self.state = None
        self.roi: Optional[AutoROI] = None
        self.full_hw: tuple[int, int] = (0, 0)
        self.idx = 0

    def available(self) -> tuple[bool, str]:
        if resolve_model_path("sam3") is not None:
            return True, ""
        return False, "Modello SAM 3 non scaricato: apri Impostazioni (⚙) in alto a destra e premi DOWNLOAD."

    def load(self):
        self.model = SHARED_SEG.ensure_gpu()
        pred = getattr(self.model, "inst_interactive_predictor", None)
        if pred is None or getattr(pred, "model", None) is None:
            raise EngineError("Tracker video SAM 3 non inizializzato nel modello.")
        self.tracker = pred.model

    def roi_summary(self) -> str:
        return self.roi.summary() if self.roi is not None else "frame intero"

    def _prep_frame(self, frame: np.ndarray) -> torch.Tensor:
        sz = int(getattr(self.tracker, "image_size", 1008))
        t = torch.from_numpy(np.ascontiguousarray(frame)).to(DEVICE).permute(2, 0, 1).float()
        if t.shape[1] != sz or t.shape[2] != sz:
            t = F.interpolate(t[None], size=(sz, sz), mode="bilinear", align_corners=False, antialias=True)[0]
        return t.mul_(1.0 / 255.0).sub_(0.5).div_(0.5)

    def _sync_state_size(self):
        x0, y0, x1, y1 = self.roi.box
        self.state["video_height"] = y1 - y0
        self.state["video_width"] = x1 - x0

    def begin_multi(self, kf_frames: dict[int, np.ndarray], kf_masks: dict[int, np.ndarray],
                    total_frames: int = 100000, **_) -> torch.Tensor:
        """Inizializza SAM 3 con uno o più keyframe `{frame_idx: rgb}` e `{frame_idx: mask_uint8}`."""
        self.load()
        sorted_kfs = sorted(int(k) for k in kf_masks)
        k0 = sorted_kfs[0]
        H, W = kf_frames[k0].shape[:2]
        self.full_hw = (H, W)
        self.tracker.backbone = self.model.backbone
        self.roi = AutoROI.from_masks(H, W, kf_masks)
        init_h, init_w = (self.roi.side, self.roi.side) if self.roi.enabled else (H, W)
        num_frames = max(int(total_frames), sorted_kfs[-1] + 1)

        with torch.inference_mode(), torch.autocast(DEVICE.type, dtype=torch.bfloat16):
            self.state = self.tracker.init_state(
                video_height=init_h, video_width=init_w, num_frames=num_frames, offload_state_to_cpu=True,
            )
            for kf_idx in sorted_kfs:
                x0, y0, x1, y1 = self.roi.kf_boxes[kf_idx]
                rgb_crop = kf_frames[kf_idx][y0:y1, x0:x1] if self.roi.enabled else kf_frames[kf_idx]
                m_crop = kf_masks[kf_idx][y0:y1, x0:x1] if self.roi.enabled else kf_masks[kf_idx]
                m_bool = torch.from_numpy(np.ascontiguousarray(np.asarray(m_crop) > 127))
                self.state["video_height"] = y1 - y0
                self.state["video_width"] = x1 - x0
                self.state["images"] = {kf_idx: self._prep_frame(rgb_crop)}
                self.tracker.add_new_mask(self.state, frame_idx=kf_idx, obj_id=1, mask=m_bool)
                self.tracker.propagate_in_video_preflight(self.state)
                self.state["images"] = {}
                self.state["cached_features"] = {}

        self.roi.snap_to_keyframe(k0)
        self._sync_state_size()
        self.idx = k0
        return torch.from_numpy(np.ascontiguousarray(np.asarray(kf_masks[k0]) > 127)).to(DEVICE, dtype=torch.float32)

    def begin(self, frame: np.ndarray, mask: np.ndarray, frame_idx: int = 0,
              total_frames: int = 100000, **kwargs) -> torch.Tensor:
        return self.begin_multi({int(frame_idx): frame}, {int(frame_idx): mask}, total_frames=total_frames, **kwargs)

    def step_keyframe(self, frame: np.ndarray, mask: np.ndarray, frame_idx: int) -> torch.Tensor:
        """Applica un keyframe successivo durante la propagazione: azzera la memoria non-cond (niente drift residuo)
        e riaggancia la finestra ROI sul keyframe."""
        self.state["output_dict"]["non_cond_frame_outputs"].clear()
        self.roi.snap_to_keyframe(int(frame_idx))
        self._sync_state_size()
        self.idx = int(frame_idx)
        return torch.from_numpy(np.ascontiguousarray(np.asarray(mask) > 127)).to(DEVICE, dtype=torch.float32)

    def start_reverse(self, ref_idx: int):
        """Prepara il passaggio indietro dal primo keyframe senza ricodificare i cond_frame_outputs."""
        self.state["output_dict"]["non_cond_frame_outputs"].clear()
        self.roi.snap_to_keyframe(int(ref_idx))
        self._sync_state_size()
        self.idx = int(ref_idx)

    def step(self, frame: np.ndarray, frame_idx: Optional[int] = None, reverse: bool = False) -> torch.Tensor:
        idx = (self.idx - 1 if reverse else self.idx + 1) if frame_idx is None else int(frame_idx)
        self.idx = idx
        x0, y0, x1, y1 = self.roi.box
        self._sync_state_size()
        rgb_crop = frame[y0:y1, x0:x1] if self.roi.enabled else frame
        self.state["images"] = {idx: self._prep_frame(rgb_crop)}
        with torch.inference_mode(), torch.autocast(DEVICE.type, dtype=torch.bfloat16):
            out, pred_masks = self.tracker._run_single_frame_inference(
                inference_state=self.state,
                output_dict=self.state["output_dict"],
                frame_idx=idx,
                batch_size=1,
                is_init_cond_frame=False,
                point_inputs=None,
                mask_inputs=None,
                reverse=reverse,
                run_mem_encoder=True,
            )
            nc = self.state["output_dict"]["non_cond_frame_outputs"]
            nc[idx] = out
            # Mantiene memoria costante anche su clip lunghe: 7 frame di maskmem + 16 di obj_ptr (avanti o indietro)
            for old_k in [k for k in nc if abs(k - idx) > 24]:
                del nc[old_k]
            for mid_k in [k for k in nc if abs(k - idx) > 10]:
                if nc[mid_k].get("maskmem_features") is not None:
                    nc[mid_k]["maskmem_features"] = None
                    nc[mid_k]["maskmem_pos_enc"] = None
            _, video_res = self.tracker._get_orig_video_res_output(self.state, pred_masks)
            self.state["images"] = {}
            self.state["cached_features"] = {}
            a = torch.sigmoid(video_res[0, 0].float())
            crop_alpha = ((a - 0.02) / 0.96).clamp_(0.0, 1.0)
        self.roi.update_from_crop_alpha(crop_alpha, idx)
        if not self.roi.enabled:
            return crop_alpha
        H, W = self.full_hw
        full = torch.zeros((H, W), device=DEVICE, dtype=torch.float32)
        full[y0:y1, x0:x1] = crop_alpha
        return full

    def end(self):
        self.state = None
        self.roi = None
        if self.tracker is not None:
            self.tracker.backbone = None
        gc.collect()
        if DEVICE.type == "cuda":
            torch.cuda.empty_cache()


class _ObjLiveState:
    """Stato SAM 3 isolato per un singolo oggetto (obj_id) nel tracking live sullo slider."""

    def __init__(self, obj_id: int):
        self.obj_id = int(obj_id)
        self.state = None
        self.cache_key = None
        self.cond_frames: list[int] = []
        self.frame_cache: dict[int, np.ndarray] = {}

    def clear(self):
        self.state = None
        self.cache_key = None
        self.cond_frames = []
        self.frame_cache.clear()


class LivePreviewTracker:
    """Tracking live leggero sullo slider Frame della UI usando Sam3TrackerPredictor già caricato in GPU.
    Mantiene uno stato indipendente per ciascun `obj_id` così:
    - aggiungere un secondo oggetto in un frame diverso non fonde mai le maschere né corrompe la memoria;
    - ogni oggetto propaga bidirezionalmente su tutta la clip (anche prima del keyframe 1 di un altro oggetto);
    - modificare un oggetto invalida solo la cache di quell'oggetto."""

    def __init__(self):
        self.model = None
        self.tracker = None
        self.clip_id: Optional[str] = None
        self.hw: tuple[int, int] = (0, 0)
        self.obj_states: dict[int, _ObjLiveState] = {}

    # Alias retrocompatibili (ultimo stato singolo se letto da test/debug legacy)
    @property
    def state(self):
        st = self.obj_states.get(1) or next(iter(self.obj_states.values()), None)
        return st.state if st is not None else None

    @property
    def frame_cache(self) -> dict[int, np.ndarray]:
        st = self.obj_states.get(1) or next(iter(self.obj_states.values()), None)
        return st.frame_cache if st is not None else {}

    def reset(self, obj_id: Optional[int] = None):
        if obj_id is None:
            for st in self.obj_states.values():
                st.clear()
            self.obj_states.clear()
            self.clip_id = None
            self.hw = (0, 0)
            return
        st = self.obj_states.pop(int(obj_id), None)
        if st is not None:
            st.clear()

    def _prep_frame(self, frame: np.ndarray) -> torch.Tensor:
        sz = int(getattr(self.tracker, "image_size", 1008))
        t = torch.from_numpy(np.ascontiguousarray(frame)).to(DEVICE).permute(2, 0, 1).float()
        if t.shape[1] != sz or t.shape[2] != sz:
            t = F.interpolate(t[None], size=(sz, sz), mode="bilinear", align_corners=False, antialias=True)[0]
        return t.mul_(1.0 / 255.0).sub_(0.5).div_(0.5)

    @staticmethod
    def _signature(clip_id: str, obj_id: int, kf_masks: dict[int, np.ndarray], hw: tuple[int, int]) -> tuple:
        import hashlib
        items = []
        for k in sorted(kf_masks):
            m = np.ascontiguousarray(np.asarray(kf_masks[k], dtype=np.uint8))
            h = hashlib.blake2b(m.tobytes(), digest_size=12).hexdigest()
            items.append((int(k), h))
        return (str(clip_id), int(obj_id), int(hw[0]), int(hw[1]), tuple(items))

    def _ensure_model(self):
        self.model = SHARED_SEG.ensure_gpu()
        pred = getattr(self.model, "inst_interactive_predictor", None)
        if pred is None or getattr(pred, "model", None) is None:
            raise EngineError("Tracker video SAM 3 non inizializzato nel modello.")
        self.tracker = pred.model
        self.tracker.backbone = self.model.backbone

    def _ensure_obj_state(self, clip_id: str, obj_id: int, proxy, kf_masks: dict[int, np.ndarray]) -> _ObjLiveState:
        hw = (int(proxy.height), int(proxy.width))
        if self.clip_id != str(clip_id) or self.hw != hw:
            self.reset()
            self.clip_id = str(clip_id)
            self.hw = hw
        self._ensure_model()
        oid = int(obj_id)
        st = self.obj_states.get(oid)
        if st is None:
            st = _ObjLiveState(oid)
            self.obj_states[oid] = st
        sig = self._signature(clip_id, oid, kf_masks, hw)
        if st.state is not None and st.cache_key == sig:
            return st
        st.clear()
        ph, pw = hw
        with torch.inference_mode(), torch.autocast(DEVICE.type, dtype=torch.bfloat16):
            st.state = self.tracker.init_state(
                video_height=ph, video_width=pw, num_frames=max(int(proxy.count), max(kf_masks) + 1),
                offload_state_to_cpu=True,
            )
            for kf_idx in sorted(kf_masks):
                rgb = np.array(proxy.frames[kf_idx])
                m_bool = torch.from_numpy(np.ascontiguousarray(np.asarray(kf_masks[kf_idx], dtype=bool)))
                st.state["images"] = {kf_idx: self._prep_frame(rgb)}
                self.tracker.add_new_mask(st.state, frame_idx=kf_idx, obj_id=1, mask=m_bool)
                self.tracker.propagate_in_video_preflight(st.state)
                st.state["images"] = {}
                st.state["cached_features"] = {}
        st.cache_key = sig
        st.cond_frames = sorted(int(k) for k in kf_masks)
        return st

    def _predict_single(self, clip_id: str, obj_id: int, proxy, kf_masks: dict[int, np.ndarray],
                        target_idx: int) -> np.ndarray:
        target_idx = int(np.clip(int(target_idx), 0, proxy.count - 1))
        if target_idx in kf_masks:
            return np.asarray(kf_masks[target_idx], dtype=bool).copy()
        st = self._ensure_obj_state(clip_id, obj_id, proxy, kf_masks)
        if target_idx in st.frame_cache:
            return st.frame_cache[target_idx].copy()

        nc = st.state["output_dict"]["non_cond_frame_outputs"]
        known = set(st.cond_frames) | set(nc.keys())
        nearest = min(known, key=lambda k: (abs(k - target_idx), k))
        dist = target_idx - nearest
        if 1 <= abs(dist) <= 4:
            reverse = dist < 0
            step_dir = -1 if reverse else 1
            seq = list(range(nearest + step_dir, target_idx + step_dir, step_dir))
        else:
            # Salto lungo: azzera la memoria temporanea così il risultato dipende solo dai keyframe fidati dell'oggetto
            nc.clear()
            nearest_kf = min(st.cond_frames, key=lambda k: (abs(k - target_idx), k))
            reverse = target_idx < nearest_kf
            seq = [target_idx]

        mask_bool = np.zeros(self.hw, dtype=bool)
        with torch.inference_mode(), torch.autocast(DEVICE.type, dtype=torch.bfloat16):
            for idx in seq:
                rgb = np.array(proxy.frames[idx])
                st.state["images"] = {idx: self._prep_frame(rgb)}
                out, pred_masks = self.tracker._run_single_frame_inference(
                    inference_state=st.state,
                    output_dict=st.state["output_dict"],
                    frame_idx=idx,
                    batch_size=1,
                    is_init_cond_frame=False,
                    point_inputs=None,
                    mask_inputs=None,
                    reverse=reverse,
                    run_mem_encoder=True,
                )
                nc[idx] = out
                if len(nc) > 16:
                    for old_k in sorted(nc, key=lambda k: abs(k - idx), reverse=True)[16:]:
                        del nc[old_k]
                _, video_res = self.tracker._get_orig_video_res_output(st.state, pred_masks)
                st.state["images"] = {}
                st.state["cached_features"] = {}
                mask_bool = (torch.sigmoid(video_res[0, 0].float()) >= 0.5).cpu().numpy()
                if len(st.frame_cache) >= 64:
                    st.frame_cache.pop(next(iter(st.frame_cache)))
                st.frame_cache[idx] = mask_bool
        return mask_bool.copy()

    def predict_objects(self, clip_id: str, proxy, obj_kf_masks: dict[int, dict[int, np.ndarray]],
                        target_idx: int) -> dict[int, np.ndarray]:
        """Predice indipendentemente ogni oggetto `{obj_id: mask_bool}` su `target_idx`."""
        target_idx = int(np.clip(int(target_idx), 0, proxy.count - 1))
        active_ids = {int(oid) for oid in obj_kf_masks if obj_kf_masks[oid]}
        for stale_oid in [oid for oid in list(self.obj_states) if oid not in active_ids]:
            self.reset(stale_oid)
        out: dict[int, np.ndarray] = {}
        for oid in sorted(active_ids):
            kfs = obj_kf_masks[oid]
            out[oid] = self._predict_single(clip_id, oid, proxy, kfs, target_idx)
        return out

    def predict(self, clip_id: str, proxy, kf_masks: dict[int, np.ndarray], target_idx: int) -> np.ndarray:
        """Predice la maschera bool (ph, pw) su `target_idx` (interfaccia legacy singolo oggetto)."""
        res = self.predict_objects(clip_id, proxy, {1: kf_masks}, target_idx)
        return res.get(1, np.zeros((int(proxy.height), int(proxy.width)), dtype=bool))


LIVE_TRACKER = LivePreviewTracker()


@dataclass(frozen=True)
class RefineParams:
    """Parametri dedicati del trimap (ViTMatte / SDMatte) e opzioni SDMatte.
    Erode/Dilate (px a piena risoluzione) restano i controlli principali di nucleo e banda; questi li completano."""
    adaptive_pct: float = 0.0   # banda extra in % del lato maggiore dell'oggetto (si somma a erode e dilate)
    min_band: int = 2           # px minimi della banda incerta verso l'esterno (anche con dilate = 0)
    core_max_pct: int = 45      # il nucleo certo non supera questa % dello spessore dell'oggetto (oggetti sottili)
    clamp: bool = True          # forza alpha = 1 nel nucleo e 0 fuori dalla banda incerta
    transparent: bool = False   # solo SDMatte: oggetto trasparente (vetro, lenti, veli)

    def sig(self) -> tuple:
        return (round(float(self.adaptive_pct), 2), int(self.min_band), int(self.core_max_pct),
                bool(self.clamp), bool(self.transparent))

    def describe(self, sdmatte: bool = False) -> str:
        parts = []
        if self.adaptive_pct > 0:
            parts.append(f"banda +{self.adaptive_pct:g}%")
        if self.min_band != 2:
            parts.append(f"min {self.min_band}px")
        if self.core_max_pct != 45:
            parts.append(f"nucleo≤{self.core_max_pct}%")
        if not self.clamp:
            parts.append("senza vincolo trimap")
        if sdmatte and self.transparent:
            parts.append("trasparente")
        return (", " + ", ".join(parts)) if parts else ""


DEFAULT_PARAMS = RefineParams()


def build_trimap(m_bin: np.ndarray, erode_px: float, dilate_px: float,
                 params: Optional[RefineParams] = None, scale: float = 1.0) -> np.ndarray:
    """Trimap uint8 (0 = sfondo, 128 = incerto, 255 = primo piano) dalla maschera binaria (uint8 >127 = oggetto).

    `erode_px` / `dilate_px` / `params.min_band` sono in px della risoluzione piena e vengono moltiplicati
    per `scale` (risoluzione della maschera passata / risoluzione piena). La banda adattiva è una % del lato
    maggiore dell'oggetto misurato direttamente sulla maschera, quindi non va scalata."""
    p = params or DEFAULT_PARAMS
    m = np.where(m_bin > 127, 255, 0).astype(np.uint8)
    trimap = np.zeros(m.shape, dtype=np.uint8)
    ys, xs = np.nonzero(m)
    if len(xs) == 0:
        return trimap
    obj = float(max(int(xs.max()) - int(xs.min()) + 1, int(ys.max()) - int(ys.min()) + 1))
    extra = max(0.0, float(p.adaptive_pct)) / 100.0 * obj

    dist_in = cv2.distanceTransform(m, cv2.DIST_L2, 5)
    max_in = float(dist_in.max())
    e_s = max(0.0, float(erode_px)) * scale + extra
    d_s = max(0.0, float(dilate_px)) * scale + extra
    core_frac = min(0.95, max(0.05, float(p.core_max_pct) / 100.0))
    # Garantisce sempre un nucleo interno foreground anche su oggetti sottili (es. montature/lenti)
    r_in = min(e_s, max(1.0, max_in * core_frac)) if e_s > 0 else min(2.0, max(1.0, max_in * 0.25))
    min_b = max(1, int(round(max(1, int(p.min_band)) * scale)))
    r_out = max(min_b, int(round(d_s)))
    k_out = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r_out + 1, 2 * r_out + 1))
    trimap[cv2.dilate(m, k_out) > 0] = 128
    trimap[dist_in > r_in] = 255
    return trimap


def _crop_box(m_u8: np.ndarray, dilate_px: int, params: RefineParams) -> Optional[tuple[int, int, int, int]]:
    """Ritaglio attorno all'oggetto con margine sufficiente per la banda esterna del trimap."""
    H, W = m_u8.shape
    ys, xs = np.nonzero(m_u8 > 127)
    if len(xs) < 8:
        return None
    bx0, by0, bx1, by1 = int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())
    bw, bh = bx1 - bx0 + 1, by1 - by0 + 1
    extra = max(0.0, float(params.adaptive_pct)) / 100.0 * max(bw, bh)
    r_out_full = max(2, int(params.min_band), int(round(dilate_px + extra)))
    pad = max(32, r_out_full + max(24, int(round(0.08 * max(bw, bh)))))
    return max(0, bx0 - pad), max(0, by0 - pad), min(W, bx1 + 1 + pad), min(H, by1 + 1 + pad)


class ViTMatteRefiner:
    """Caricatore e raffinatore condiviso per ViTMatte (Apache 2.0): lavora sul solo ritaglio dell'oggetto
    con trimap parametrico (distance transform) e si sposta in CPU a fine job."""
    name = "ViTMatte"

    def __init__(self):
        self.vit = None
        self._mean = None
        self._std = None
        self._div = 32

    def _ensure_weights(self) -> Path:
        p = resolve_model_path("vitmatte")
        if p is not None:
            return p
        raise EngineError(
            "Modello ViTMatte non scaricato: apri Impostazioni (⚙) in alto a destra e premi DOWNLOAD."
        )

    def load(self):
        if self.vit is None:
            from transformers import VitMatteForImageMatting, VitMatteImageProcessor
            src = str(self._ensure_weights())
            proc = VitMatteImageProcessor.from_pretrained(src)
            mean = proc.image_mean if proc.image_mean is not None else [0.5, 0.5, 0.5]
            std = proc.image_std if proc.image_std is not None else [0.5, 0.5, 0.5]
            self._div = int(getattr(proc, "size_divisor", 32) or 32)
            self._mean = torch.tensor(mean, device=DEVICE, dtype=torch.float32).view(3, 1, 1)
            self._std = torch.tensor(std, device=DEVICE, dtype=torch.float32).view(3, 1, 1)
            self.vit = VitMatteForImageMatting.from_pretrained(src, dtype=torch.float16).eval().to(DEVICE)
        else:
            self.vit.to(DEVICE)

    def offload(self):
        if self.vit is not None:
            self.vit.to("cpu")

    def refine_mask_u8(self, frame: np.ndarray, m_u8: np.ndarray, work_short: Optional[int],
                       erode_px: int, dilate_px: int, params: Optional[RefineParams] = None) -> torch.Tensor:
        p = params or DEFAULT_PARAMS
        H, W = frame.shape[:2]
        if m_u8.shape != (H, W):
            m_u8 = cv2.resize(m_u8, (W, H), interpolation=cv2.INTER_NEAREST)
        box = _crop_box(m_u8, dilate_px, p)
        if box is None:
            return torch.zeros((H, W), device=DEVICE, dtype=torch.float32)
        cx0, cy0, cx1, cy1 = box
        ch, cw = cy1 - cy0, cx1 - cx0

        if work_short and min(ch, cw) > work_short:
            scale = work_short / float(min(ch, cw))
        elif max(ch, cw) > 1536:
            scale = 1536.0 / float(max(ch, cw))
        else:
            scale = 1.0

        rgb_crop = frame[cy0:cy1, cx0:cx1]
        m_crop = np.where(m_u8[cy0:cy1, cx0:cx1] > 127, 255, 0).astype(np.uint8)
        if scale < 1.0:
            ph = max(32, int(round(ch * scale)))
            pw = max(32, int(round(cw * scale)))
            rgb_crop = cv2.resize(rgb_crop, (pw, ph), interpolation=cv2.INTER_AREA)
            m_crop = cv2.resize(m_crop, (pw, ph), interpolation=cv2.INTER_NEAREST)
        else:
            ph, pw = ch, cw

        trimap = build_trimap(m_crop, erode_px, dilate_px, p, scale)

        rgb_t = torch.from_numpy(np.ascontiguousarray(rgb_crop)).to(DEVICE).permute(2, 0, 1).float().div_(255.0)
        rgb_t = (rgb_t - self._mean) / self._std
        tri_gpu = torch.from_numpy(trimap).to(DEVICE)
        tri_t = tri_gpu.unsqueeze(0).float().div_(255.0)
        pv = torch.cat([rgb_t, tri_t], dim=0).unsqueeze(0)
        pad_h = (self._div - ph % self._div) % self._div
        pad_w = (self._div - pw % self._div) % self._div
        if pad_h or pad_w:
            pv = F.pad(pv, (0, pad_w, 0, pad_h), mode="constant", value=0.0)

        with torch.inference_mode(), torch.autocast(DEVICE.type, dtype=torch.float16):
            out = self.vit(pixel_values=pv.half()).alphas[0, 0, :ph, :pw].float().clamp_(0.0, 1.0)
        if p.clamp:
            out = torch.where(tri_gpu == 0, torch.zeros_like(out), out)
            out = torch.where(tri_gpu == 255, torch.ones_like(out), out)
        if (ph, pw) != (ch, cw):
            out = F.interpolate(out[None, None], size=(ch, cw), mode="bilinear", align_corners=False)[0, 0].clamp_(0.0, 1.0)

        full = torch.zeros((H, W), device=DEVICE, dtype=torch.float32)
        full[cy0:cy1, cx0:cx1] = out
        return full


SHARED_VITMATTE = ViTMatteRefiner()


SDMATTE_FP16 = "SDMatte_fp16.safetensors"
SDMATTE_PTH = "SDMatte.pth"


def _load_sdmatte_state(root: Path, log=print) -> dict:
    """Pesi SDMatte: usa la copia fp16 .safetensors (veloce, sicura) se c'è; altrimenti legge il checkpoint
    originale .pth (12 GB con stato dell'ottimizzatore) e, se la cartella è scrivibile, salva la copia fp16."""
    from safetensors.torch import load_file, save_file
    fp16 = root / SDMATTE_FP16
    if fp16.is_file():
        return load_file(str(fp16))
    pth = root / SDMATTE_PTH
    if not pth.is_file():
        raise EngineError(f"Pesi SDMatte mancanti in {root}: apri Impostazioni (⚙) e premi DOWNLOAD.")
    log(f"[sdmatte] prima apertura: leggo {pth.name} (12 GB) e preparo la copia fp16…")
    # Checkpoint pubblicato dagli autori (vivoCameraResearch, MIT) in formato detectron2: contiene oggetti
    # omegaconf, quindi weights_only=False. Viene letto una sola volta, poi si usa la copia .safetensors.
    ck = torch.load(str(pth), map_location="cpu", weights_only=False, mmap=True)
    sd = ck.get("model", ck) if isinstance(ck, dict) else ck
    out = {}
    for k, v in sd.items():
        if not torch.is_tensor(v):
            continue
        k2 = k[7:] if k.startswith("module.") else k
        out[k2] = v.to(torch.float16).contiguous() if v.is_floating_point() else v.contiguous()
    del ck, sd
    try:
        tmp = fp16.with_name(fp16.name + ".part")
        save_file(out, str(tmp))
        tmp.replace(fp16)
        log(f"[sdmatte] copia fp16 salvata: {fp16} ({fp16.stat().st_size / 2**30:.2f} GB)")
    except OSError as e:
        log(f"[sdmatte] copia fp16 non salvata ({e}); userò sempre il .pth")
    return out


class SDMatteRefiner:
    """SDMatte (vivo, ICCV 2025, MIT): matting interattivo basato su Stable Diffusion 2 a passo singolo.
    Riceve come prompt la maschera SAM del ritaglio (1024×1024) e restituisce l'alpha morbido; il trimap
    (stessi parametri di ViTMatte) vincola il risultato: nucleo = 1, fuori dalla banda = 0."""
    name = "SDMatte"
    INPUT = 1024

    def __init__(self):
        self.net = None
        self.dtype = torch.float16

    def _ensure_weights(self) -> Path:
        p = resolve_model_path("sdmatte")
        if p is not None:
            return p
        raise EngineError("Modello SDMatte non scaricato: apri Impostazioni (⚙) in alto a destra e premi DOWNLOAD.")

    def load(self):
        if self.net is not None:
            self.net.to(DEVICE)
            return
        if DEVICE.type != "cuda":
            raise EngineError("SDMatte richiede una GPU NVIDIA (CUDA).")
        from .sdmatte_net import sdmatte_class
        root = self._ensure_weights()
        cls = sdmatte_class()
        net = cls(
            pretrained_model_name_or_path=str(root), load_weight=False, conv_scale=3, num_inference_steps=1,
            aux_input="mask", add_noise=False, use_dis_loss=True, use_aux_input=True, use_coor_input=True,
            use_attention_mask=True, residual_connection=False, use_encoder_hidden_states=True,
            use_attention_mask_list=[True, True, True], use_encoder_hidden_states_list=[False, True, False],
        )
        sd = _load_sdmatte_state(root)
        missing, unexpected = net.load_state_dict(sd, strict=False)
        del sd
        missing = [k for k in missing if "position_ids" not in k]
        if missing:
            raise EngineError(f"Pesi SDMatte incompleti: {len(missing)} chiavi mancanti (es. {missing[:3]}).")
        self.net = net.to(dtype=self.dtype).eval().to(DEVICE)
        gc.collect()

    def offload(self):
        if self.net is not None:
            self.net.to("cpu")

    def _forward(self, img: torch.Tensor, msk: torch.Tensor, coords: torch.Tensor, trans: int) -> torch.Tensor:
        data = {
            "image": img.to(self.dtype),
            "mask": msk.to(self.dtype),
            "mask_coords": coords.to(self.dtype),
            "is_trans": torch.tensor([int(trans)], device=DEVICE, dtype=torch.long),
            "caption": [""],
        }
        with torch.inference_mode(), torch.autocast("cuda", dtype=self.dtype):
            return self.net(data)[0, 0].float()

    def refine_mask_u8(self, frame: np.ndarray, m_u8: np.ndarray, work_short: Optional[int],
                       erode_px: int, dilate_px: int, params: Optional[RefineParams] = None) -> torch.Tensor:
        p = params or DEFAULT_PARAMS
        H, W = frame.shape[:2]
        if m_u8.shape != (H, W):
            m_u8 = cv2.resize(m_u8, (W, H), interpolation=cv2.INTER_NEAREST)
        box = _crop_box(m_u8, dilate_px, p)
        if box is None:
            return torch.zeros((H, W), device=DEVICE, dtype=torch.float32)
        cx0, cy0, cx1, cy1 = box
        ch, cw = cy1 - cy0, cx1 - cx0
        rgb_crop = frame[cy0:cy1, cx0:cx1]
        m_crop = np.where(m_u8[cy0:cy1, cx0:cx1] > 127, 255, 0).astype(np.uint8)

        # trimap del ritaglio (limitato a 2048 px per lato per la distance transform)
        t_scale = min(1.0, 2048.0 / float(max(ch, cw)))
        if t_scale < 1.0:
            tm = cv2.resize(m_crop, (max(8, int(round(cw * t_scale))), max(8, int(round(ch * t_scale)))),
                            interpolation=cv2.INTER_NEAREST)
            trimap = cv2.resize(build_trimap(tm, erode_px, dilate_px, p, t_scale), (cw, ch),
                                interpolation=cv2.INTER_NEAREST)
        else:
            trimap = build_trimap(m_crop, erode_px, dilate_px, p, 1.0)

        S = self.INPUT
        rgb_s = cv2.resize(rgb_crop, (S, S), interpolation=cv2.INTER_AREA if min(ch, cw) > S else cv2.INTER_LINEAR)
        m_s = cv2.resize(m_crop, (S, S), interpolation=cv2.INTER_NEAREST)
        ys, xs = np.nonzero(m_s > 127)
        if len(xs) == 0:
            return torch.zeros((H, W), device=DEVICE, dtype=torch.float32)
        coords = torch.tensor([[xs.min() / S, ys.min() / S, xs.max() / S, ys.max() / S]], device=DEVICE,
                              dtype=torch.float32)
        img = torch.from_numpy(np.ascontiguousarray(rgb_s)).to(DEVICE).permute(2, 0, 1).float().div_(127.5).sub_(1.0)
        msk = torch.from_numpy(m_s).to(DEVICE).float().div_(127.5).sub_(1.0)
        out = self._forward(img[None], msk[None, None], coords, 1 if p.transparent else 0)
        if not torch.isfinite(out).all() and self.dtype == torch.float16:
            # alcune combinazioni VAE/fp16 vanno in overflow: si passa a bfloat16 per il resto della sessione
            self.dtype = torch.bfloat16
            self.net.to(dtype=self.dtype)
            out = self._forward(img[None], msk[None, None], coords, 1 if p.transparent else 0)
        out = torch.nan_to_num(out, nan=0.0).clamp_(0.0, 1.0)
        out = F.interpolate(out[None, None], size=(ch, cw), mode="bilinear", align_corners=False)[0, 0].clamp_(0.0, 1.0)
        if p.clamp:
            tri_gpu = torch.from_numpy(trimap).to(DEVICE)
            out = torch.where(tri_gpu == 0, torch.zeros_like(out), out)
            out = torch.where(tri_gpu == 255, torch.ones_like(out), out)

        full = torch.zeros((H, W), device=DEVICE, dtype=torch.float32)
        full[cy0:cy1, cx0:cx1] = out
        return full


SHARED_SDMATTE = SDMatteRefiner()


def _refiner_available(model_id: str, name: str) -> tuple[bool, str]:
    if model_id == "sdmatte":
        if DEVICE.type != "cuda":
            return False, "SDMatte richiede una GPU NVIDIA (CUDA)."
        from .sdmatte_net import SDMATTE_SRC
        if not (SDMATTE_SRC / "modeling" / "SDMatte" / "meta_arch.py").is_file():
            return False, f"Codice SDMatte mancante in {SDMATTE_SRC}: copia la cartella third_party\\SDMatte."
        try:
            import diffusers  # noqa: F401
        except ImportError:
            return False, "Pacchetto diffusers mancante: rilancia install.ps1 (requirements.txt)."
    if resolve_model_path(model_id) is not None:
        return True, ""
    return False, f"Modello {name} non scaricato: apri Impostazioni (⚙) in alto a destra e premi DOWNLOAD."


class ViTMatteEngine:
    """Rifinitura alpha partendo direttamente dalla Roto SAM (.mov) dello Step 1, senza ricalcolo SAM 3.
    Il raffinatore (ViTMatte o SDMatte) lavora sul ritaglio dell'oggetto con il trimap parametrico."""
    needs_mask = False
    needs_sam_video = True
    supports_keyframes = False
    key, label, default_work = "vitmatte", "ViTMatte (da Roto SAM)", None
    model_id = "vitmatte"

    def __init__(self, refiner=None):
        self.refiner = refiner or SHARED_VITMATTE
        self.work_short: Optional[int] = None
        self.erode_px: int = 3
        self.dilate_px: int = 3
        self.params: RefineParams = DEFAULT_PARAMS

    @property
    def model_name(self) -> str:
        return self.refiner.name

    @property
    def vit(self):
        return getattr(self.refiner, "vit", None) or getattr(self.refiner, "net", None)

    def available(self) -> tuple[bool, str]:
        return _refiner_available(self.model_id, self.model_name)

    def load(self):
        self.refiner.load()

    def begin_video(self, work_short: Optional[int] = None, erode: int = 3, dilate: int = 3,
                    params: Optional[RefineParams] = None, **_):
        self.load()
        self.work_short = work_short
        self.erode_px = max(0, int(erode))
        self.dilate_px = max(0, int(dilate))
        if params is not None:
            self.params = params

    def roi_summary(self) -> str:
        return (f"da Roto SAM + {self.model_name} (erode={self.erode_px}, dilate={self.dilate_px}"
                f"{self.params.describe(self.model_id == 'sdmatte')})")

    def step_with_mask(self, frame: np.ndarray, mask_u8: np.ndarray) -> torch.Tensor:
        return self.refiner.refine_mask_u8(frame, mask_u8, self.work_short, self.erode_px, self.dilate_px,
                                           params=self.params)

    def end(self):
        self.refiner.offload()
        gc.collect()
        if DEVICE.type == "cuda":
            torch.cuda.empty_cache()


class SDMatteEngine(ViTMatteEngine):
    """Rifinitura alpha con SDMatte (MIT) partendo dalla Roto SAM (.mov): più pesante ma più fine su capelli,
    bordi complessi e oggetti trasparenti."""
    key, label, default_work = "sdmatte", "SDMatte (da Roto SAM)", None
    model_id = "sdmatte"

    def __init__(self):
        super().__init__(SHARED_SDMATTE)


class SAM3ViTMatteEngine:
    """Pipeline a 2 stadi in un solo passaggio (CLI/batch): SAM 3 traccia (ROI auto + keyframe multipli),
    poi ViTMatte (Apache 2.0) raffina i bordi con trimap parametrico."""
    needs_mask = True
    supports_keyframes = True
    key, label, default_work = "sam3_vitmatte", "SAM 3 → ViTMatte", None
    model_id = "vitmatte"

    def __init__(self, refiner=None):
        self.sam = SAM3Engine()
        self.refiner = refiner or SHARED_VITMATTE
        self.work_short: Optional[int] = None
        self.erode_px: int = 10
        self.dilate_px: int = 10
        self.params: RefineParams = DEFAULT_PARAMS

    @property
    def model_name(self) -> str:
        return self.refiner.name

    @property
    def vit(self):
        return getattr(self.refiner, "vit", None) or getattr(self.refiner, "net", None)

    def available(self) -> tuple[bool, str]:
        ok_s, why_s = self.sam.available()
        if not ok_s:
            return False, why_s
        return _refiner_available(self.model_id, self.model_name)

    def load(self):
        self.sam.load()
        if not getattr(self, "two_pass", False):     # in 2 passaggi il raffinatore si carica dopo SAM 3
            self.refiner.load()

    def roi_summary(self) -> str:
        return (f"{self.sam.roi_summary()} + {self.model_name} (erode={self.erode_px}, dilate={self.dilate_px}"
                f"{self.params.describe(self.model_id == 'sdmatte')})")

    def _refine(self, frame: np.ndarray, sam_alpha: torch.Tensor) -> torch.Tensor:
        m_u8 = (sam_alpha > 0.5).to(torch.uint8).cpu().numpy() * 255
        return self.refiner.refine_mask_u8(frame, m_u8, self.work_short, self.erode_px, self.dilate_px,
                                           params=self.params)

    def begin_multi(self, kf_frames: dict[int, np.ndarray], kf_masks: dict[int, np.ndarray],
                    total_frames: int = 100000, work_short: Optional[int] = None,
                    erode: int = 10, dilate: int = 10, params: Optional[RefineParams] = None,
                    **kwargs) -> torch.Tensor:
        self.load()
        self.work_short = work_short
        self.erode_px = max(0, int(erode))
        self.dilate_px = max(0, int(dilate))
        if params is not None:
            self.params = params
        k0 = min(int(k) for k in kf_masks)
        sam_a0 = self.sam.begin_multi(kf_frames, kf_masks, total_frames=total_frames, **kwargs)
        return self._refine(kf_frames[k0], sam_a0)

    def begin(self, frame: np.ndarray, mask: np.ndarray, frame_idx: int = 0, total_frames: int = 100000,
              work_short: Optional[int] = None, erode: int = 10, dilate: int = 10,
              params: Optional[RefineParams] = None, **kwargs) -> torch.Tensor:
        return self.begin_multi({int(frame_idx): frame}, {int(frame_idx): mask}, total_frames=total_frames,
                                work_short=work_short, erode=erode, dilate=dilate, params=params, **kwargs)

    def step_keyframe(self, frame: np.ndarray, mask: np.ndarray, frame_idx: int) -> torch.Tensor:
        sam_a = self.sam.step_keyframe(frame, mask, frame_idx=frame_idx)
        return self._refine(frame, sam_a)

    def start_reverse(self, ref_idx: int):
        self.sam.start_reverse(ref_idx)

    def step(self, frame: np.ndarray, frame_idx: Optional[int] = None, reverse: bool = False) -> torch.Tensor:
        sam_a = self.sam.step(frame, frame_idx=frame_idx, reverse=reverse)
        return self._refine(frame, sam_a)

    def end(self):
        self.sam.end()
        self.refiner.offload()
        gc.collect()
        if DEVICE.type == "cuda":
            torch.cuda.empty_cache()


class SAM3SDMatteEngine(SAM3ViTMatteEngine):
    """Come SAM 3 → ViTMatte, ma con SDMatte (MIT) come raffinatore finale."""
    key, label, default_work = "sam3_sdmatte", "SAM 3 → SDMatte", None
    model_id = "sdmatte"
    two_pass = True     # SAM 3 e SDMatte insieme non stanno in 16 GB: la pipeline li esegue in sequenza

    def __init__(self):
        super().__init__(SHARED_SDMATTE)


ENGINES = {
    "matanyone_e": MatAnyoneEngine("matanyone_e", "MatAnyone-E", "matanyone_e", "matanyone_e.model.matanyone_e",
                                   "MatAnyoneE", "matanyone_e_checkpoint", default_work=None),
    "matanyone2": MatAnyoneEngine("matanyone2", "MatAnyone 2", "matanyone2", "matanyone2.model.matanyone2",
                                  "MatAnyone2", "matanyone2_checkpoint", default_work=720),
    "vrmbg3": VRMBGEngine(),
    "sam3": SAM3Engine(),
    "vitmatte": ViTMatteEngine(),
    "sam3_vitmatte": SAM3ViTMatteEngine(),
    "sdmatte": SDMatteEngine(),
    "sam3_sdmatte": SAM3SDMatteEngine(),
}

# nomi brevi e suffissi file in uscita
FILE_TAG = {"matanyone_e": "MAE", "matanyone2": "MA2", "vrmbg3": "VRMBG3", "sam3": "SAM",
            "vitmatte": "VITM", "sam3_vitmatte": "VITM", "sdmatte": "SDM", "sam3_sdmatte": "SDM"}
FILE_SUFFIX = {"matanyone_e": "_mask", "matanyone2": "_mask", "vrmbg3": "_mask", "sam3": "_sam",
               "vitmatte": "_mask", "sam3_vitmatte": "_mask", "sdmatte": "_mask", "sam3_sdmatte": "_mask"}


def get_engine(key: str):
    if key not in ENGINES:
        raise EngineError(f"Motore sconosciuto: {key}")
    return ENGINES[key]
