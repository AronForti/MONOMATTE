"""Pipeline di scontorno: frame di riferimento -> passaggio avanti (fino alla fine) e, se il riferimento non e'
il primo frame, passaggio indietro (fino al frame 0). Ogni alpha va su PNG 16 bit temporaneo, poi ProRes 422 HQ."""
from __future__ import annotations

import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np
import torch
import torch.nn.functional as F

from .config import CFG
from .engines import DEFAULT_PARAMS, FILE_SUFFIX, FILE_TAG, RefineParams, get_engine
from .stabilize import stabilize_alpha_dir
from .video_io import (FrameReader, Proxy, VideoError, VideoInfo, count_frames, encode_preview,
                       encode_prores_matte, probe, read_frames_exact, write_jpg, write_png8, write_png16)

ProgressFn = Callable[[float, str], None]


class JobCancelled(RuntimeError):
    """Sollevata quando l'utente ferma uno scontorno o una coda in corso."""
    pass


@dataclass
class JobSettings:
    engine: str = "matanyone_e"
    ref: int = 0
    work_short: Optional[int] = None      # None = risoluzione nativa
    warmup: int = 10
    erode: int = 10
    dilate: int = 10
    keep_png: bool = False                # conserva anche la sequenza PNG 16 bit
    stabilize: int = 2                    # filtro nel tempo: raggio in frame (0 = spento)
    refine_params: Optional[RefineParams] = None   # trimap ViTMatte (None = default)
    export_unfiltered: bool = False       # se True esporta anche il matte senza filtro (disattivo di default)


class MatteSink:
    """Scrive in parallelo (thread) l'alpha a piena risoluzione in PNG 16 bit e un frame di anteprima affiancato
    (attore su grigio | matte) alla risoluzione proxy. tag distingue più sequenze nella stessa cartella di lavoro."""

    def __init__(self, work: Path, proxy: Proxy, preview_half_w: int = 640, tag: str = "", preview: bool = True):
        self.alpha_dir = work / f"alpha{tag}"
        self.prev_dir = work / f"preview{tag}"
        self.preview = preview
        self.alpha_dir.mkdir(parents=True, exist_ok=True)
        self.prev_dir.mkdir(parents=True, exist_ok=True)
        self.proxy = proxy
        s = min(1.0, preview_half_w / proxy.width)
        self.pw = max(2, int(round(proxy.width * s / 2)) * 2)
        self.ph = max(2, int(round(proxy.height * s / 2)) * 2)
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="matte-writer")
        self.futures = []
        self.written = set()
        self.closed = False

    def put(self, idx: int, alpha: torch.Tensor):
        alpha = alpha.float()
        a16 = (alpha * 65535.0 + 0.5).to(torch.int32).cpu().numpy().astype(np.uint16)
        a8 = None
        if self.preview:
            a_small = F.interpolate(alpha[None, None], size=(self.ph, self.pw), mode="area")[0, 0]
            a8 = (a_small * 255.0 + 0.5).to(torch.uint8).cpu().numpy()
        self.futures.append(self.pool.submit(self._write, idx, a16, a8))
        self.written.add(idx)
        while len(self.futures) > 24:          # evita code infinite se il disco e' lento
            self.futures.pop(0).result()

    def _write(self, idx: int, a16: np.ndarray, a8: Optional[np.ndarray]):
        write_png16(self.alpha_dir / f"{idx:06d}.png", a16)
        if a8 is None:
            return
        rgb = cv2.resize(np.asarray(self.proxy.frames[idx]), (self.pw, self.ph), interpolation=cv2.INTER_AREA)
        a = (a8.astype(np.float32) / 255.0)[..., None]
        comp = rgb.astype(np.float32) * a + 128.0 * (1.0 - a)
        matte = np.repeat(a8[..., None], 3, axis=2)
        write_jpg(self.prev_dir / f"{idx:06d}.jpg", np.hstack([comp.astype(np.uint8), matte]))

    def close(self):
        if self.closed:
            return
        try:
            for f in self.futures:
                f.result()
        finally:
            self.futures.clear()
            self.pool.shutdown(wait=True)
            self.closed = True


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for v in range(2, 1000):
        p = path.with_name(f"{path.stem}_v{v:03d}{path.suffix}")
        if not p.exists():
            return p
    raise VideoError(f"Troppe versioni di {path.name}")


def run_job(info: VideoInfo, proxy: Proxy, mask_full: Optional[np.ndarray], settings: JobSettings,
            out_dir: Optional[Path] = None, progress: Optional[ProgressFn] = None,
            log: Callable[[str], None] = print, cancel: Optional[Callable[[], bool]] = None,
            aux_dir: Optional[Path] = None,
            extra_keyframes: Optional[dict[int, np.ndarray]] = None,
            object_keyframes: Optional[dict[int, dict[int, np.ndarray]]] = None,
            sam_video: Optional[Path] = None) -> dict:
    """Esegue lo scontorno completo. mask_full: uint8 0/255 (H, W) del frame settings.ref (ignorata da V-RMBG/ViTMatte).
    extra_keyframes: opzionale `{frame_idx: mask_full}` usato dai motori con supports_keyframes (SAM 3 / SAM 3->ViTMatte).
    object_keyframes: opzionale `{obj_id: {frame_idx: mask_full}}`: ogni oggetto viene tracciato con memoria
    propria bidirezionale su tutta la clip e unito col massimo nel matte finale.
    sam_video: percorso di `<nome>_sam.mov` dello Step 1, letto frame per frame da ViTMatte senza rifare SAM 3.
    out_dir=None salva `<nome>_mask.mov` accanto al video originale; aux_dir separa anteprima e PNG di servizio."""
    t_start = time.time()
    prog = progress or (lambda f, d: None)

    def _check_cancel():
        if cancel and cancel():
            raise JobCancelled("Interrotto dall'utente.")

    eng = get_engine(settings.engine)
    n = proxy.count
    supports_kf = bool(getattr(eng, "supports_keyframes", False))
    needs_sam_vid = bool(getattr(eng, "needs_sam_video", False))
    sam_info = None
    keyframes: dict[int, np.ndarray] = {}
    clean_obj_kfs: dict[int, dict[int, np.ndarray]] = {}
    if needs_sam_vid:
        if sam_video is None or not Path(sam_video).is_file():
            raise VideoError("Roto SAM (.mov) non trovata: esegui prima Step 1 (Esporta Roto SAM).")
        sam_info = probe(sam_video)
        ref = 0
    elif eng.needs_mask:
        if supports_kf and object_keyframes:
            for oid, okfs in sorted(object_keyframes.items()):
                valid: dict[int, np.ndarray] = {}
                for k, m in sorted((okfs or {}).items()):
                    ki = int(k)
                    if not 0 <= ki < n:
                        raise VideoError(f"Keyframe {ki} (oggetto {oid}) fuori dal video (0..{n - 1}).")
                    if m is None or not np.asarray(m).any():
                        continue
                    if m.shape != (info.height, info.width):
                        raise VideoError(
                            f"Maschera keyframe {ki} (oggetto {oid}) {m.shape} diversa dal video {info.height}x{info.width}."
                        )
                    valid[ki] = m
                if valid:
                    clean_obj_kfs[int(oid)] = valid
            if len(clean_obj_kfs) == 1:
                only_kfs = next(iter(clean_obj_kfs.values()))
                keyframes.update(only_kfs)
                clean_obj_kfs.clear()
                ref = min(keyframes)
                mask_full = keyframes[ref]
            elif len(clean_obj_kfs) >= 2:
                all_kf_ids = sorted({ki for okfs in clean_obj_kfs.values() for ki in okfs})
                for ki in all_kf_ids:
                    merged = np.zeros((info.height, info.width), dtype=np.uint8)
                    for okfs in clean_obj_kfs.values():
                        if ki in okfs:
                            merged = np.maximum(merged, okfs[ki])
                    keyframes[ki] = merged
                ref = max(min(okfs) for okfs in clean_obj_kfs.values())
                mask_full = keyframes[all_kf_ids[0]]
        if not keyframes and not clean_obj_kfs:
            if supports_kf and extra_keyframes:
                for k, m in sorted(extra_keyframes.items()):
                    ki = int(k)
                    if not 0 <= ki < n:
                        raise VideoError(f"Keyframe {ki} fuori dal video (0..{n - 1}).")
                    if m is None or not np.asarray(m).any():
                        continue
                    if m.shape != (info.height, info.width):
                        raise VideoError(f"Maschera keyframe {ki} {m.shape} diversa dal video {info.height}x{info.width}.")
                    keyframes[ki] = m
                if not keyframes:
                    raise VideoError("Tutte le maschere dei keyframe sono vuote.")
                ref = min(keyframes)
                mask_full = keyframes[ref]
            else:
                ref = int(settings.ref)
                if not 0 <= ref < n:
                    raise VideoError(f"Frame di riferimento {ref} fuori dal video (0..{n - 1}).")
                if mask_full is None or not mask_full.any():
                    raise VideoError("La maschera del frame di riferimento è vuota: seleziona almeno una persona.")
                if mask_full.shape != (info.height, info.width):
                    raise VideoError(f"Maschera {mask_full.shape} diversa dal video {info.height}x{info.width}.")
                keyframes[ref] = mask_full
                if extra_keyframes and len(extra_keyframes) > 1 and not supports_kf:
                    log(f"[job] nota: {eng.label} usa solo il frame di riferimento {ref} "
                        f"(i {len(extra_keyframes)} keyframe multipli sono attivi su SAM 3 e SAM 3 → ViTMatte).")
    else:
        ref = 0

    out_dir = Path(out_dir) if out_dir else Path(info.path).parent
    out_dir.mkdir(parents=True, exist_ok=True)
    aux = Path(aux_dir) if aux_dir else out_dir
    aux.mkdir(parents=True, exist_ok=True)
    stem = Path(info.path).stem
    out_path = unique_path(out_dir / f"{stem}{FILE_SUFFIX[settings.engine]}.mov")
    work = Path(CFG["work_dir"]) / f"job_{time.strftime('%Y%m%d_%H%M%S')}_{out_path.stem}"
    work.mkdir(parents=True, exist_ok=True)

    frame_bytes = info.width * info.height * 3
    if ref > 0:
        need = (ref + 1) * frame_bytes + (2 << 30)
        free = shutil.disk_usage(work).free
        if free < need:
            raise VideoError(f"Spazio insufficiente in {work}: servono {need / 2**30:.1f} GB per il passaggio "
                             f"indietro, liberi {free / 2**30:.1f} GB. Usa un frame di riferimento più vicino all'inizio.")

    total = n + 2
    done = 0
    stab_on = int(settings.stabilize) > 0
    p_model = 0.80 if stab_on else 0.95        # quota della barra per il modello; il resto a filtro ed export
    sink = MatteSink(work, proxy, preview=not stab_on)   # col filtro l'anteprima si fa sul matte stabilizzato
    cache_path = work / "frames_0_to_ref.raw"
    cache_f = None
    kf_list = sorted(keyframes)
    multi_obj = supports_kf and len(clean_obj_kfs) >= 2
    two_pass = False
    if (not multi_obj and supports_kf and getattr(eng, "two_pass", False) and keyframes
            and not needs_sam_vid):
        # Catena con raffinatore pesante (motore con two_pass): prima SAM 3 su tutto il video, poi SAM esce dalla VRAM e
        # lavora solo il raffinatore. Con entrambi in GPU una scheda da 16 GB satura e va ~4 volte più lenta.
        clean_obj_kfs = {1: dict(keyframes)}
        multi_obj = two_pass = True
    if two_pass:
        kf_note = f" | 2 passaggi (SAM 3, poi {getattr(eng, 'model_name', 'raffinatore')}) | keyframe {kf_list}"
    elif multi_obj:
        obj_desc = ", ".join(f"#{oid}:{sorted(okfs)}" for oid, okfs in sorted(clean_obj_kfs.items()))
        kf_note = f" | multi-oggetto ({obj_desc})"
    else:
        kf_note = f" | keyframe {kf_list}" if len(kf_list) > 1 else f" | rif. {ref}"
    log(f"[job] {info.path} -> {out_path.name} | motore {eng.label}{kf_note} | lavoro "
        f"{'nativa' if not settings.work_short else str(settings.work_short) + 'p'} | stabilizzazione "
        f"{settings.stabilize if stab_on else 'spenta'}")
    times: list[float] = []
    preview = png_dir = mask_path = unfiltered = None
    stab_secs = 0.0
    roi_info = ""
    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()
    try:
        prog(0.0, f"Carico {eng.label}…")
        if hasattr(eng, "params"):
            eng.params = settings.refine_params or DEFAULT_PARAMS
        eng.load()
        if needs_sam_vid:
            eng.begin_video(work_short=settings.work_short, erode=settings.erode, dilate=settings.dilate)
            if hasattr(eng, "roi_summary"):
                roi_info = eng.roi_summary()
                log(f"[job] {eng.label}: {roi_info} ({Path(sam_video).name})")
            with FrameReader(info) as rd, FrameReader(sam_info) as srd:
                for i in range(n):
                    _check_cancel()
                    fr = rd.read()
                    sfr = srd.read()
                    if fr is None or sfr is None:
                        log(f"[job] attenzione: stream terminato al frame {i} invece di {n}")
                        n = i
                        break
                    t0 = time.perf_counter()
                    alpha = eng.step_with_mask(fr, sfr[..., 0])
                    sink.put(i, alpha)
                    times.append(time.perf_counter() - t0)
                    done += 1
                    if i % 5 == 0:
                        prog(p_model * done / total, f"Rifinitura {getattr(eng, 'model_name', 'ViTMatte')}: frame {i + 1}/{n}")
            eng.end()
        elif multi_obj:
            sam_eng = eng.sam if hasattr(eng, "sam") else eng
            use_vit_after = hasattr(eng, "refiner")
            if use_vit_after:                      # durante SAM 3 il raffinatore resta in RAM, non in VRAM
                eng.refiner.offload()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            merged_dir = work / "sam_merged"
            merged_dir.mkdir(parents=True, exist_ok=True)
            obj_items = sorted(clean_obj_kfs.items())
            n_obj = len(obj_items)
            prog(0.005, f"Leggo {len(kf_list)} keyframe per {n_obj} oggetti…")
            kf_frames = read_frames_exact(info, kf_list)
            _check_cancel()

            max_ref = ref
            if max_ref > 0:
                with FrameReader(info) as rd_cache:
                    cache_f = open(cache_path, "wb")
                    for i in range(max_ref + 1):
                        _check_cancel()
                        fr_c = rd_cache.read()
                        if fr_c is None:
                            raise VideoError(f"Video terminato al frame {i}. {rd_cache.errors()}")
                        cache_f.write(fr_c.data)
                    cache_f.close()
                cache_mm = np.memmap(cache_path, np.uint8, "r", shape=(max_ref + 1, info.height, info.width, 3))
            else:
                cache_mm = None

            def _save_merged(frame_idx: int, alpha_t: torch.Tensor, first: bool):
                a16 = (alpha_t.float() * 65535.0 + 0.5).to(torch.int32).cpu().numpy().astype(np.uint16)
                p_out = merged_dir / f"{frame_idx:06d}.png"
                if not first and p_out.is_file():
                    prev16 = cv2.imread(str(p_out), cv2.IMREAD_UNCHANGED)
                    if prev16 is not None and prev16.shape == a16.shape:
                        a16 = np.maximum(prev16, a16)
                write_png16(p_out, a16)

            sam_share = p_model * (0.65 if use_vit_after else 1.0)
            roi_parts: list[str] = []
            total_obj_frames = max(1, n_obj * n)
            done_obj = 0
            try:
                for oi, (oid, obj_kfs) in enumerate(obj_items):
                    _check_cancel()
                    ref_o = min(obj_kfs)
                    obj_kf_frames = {k: kf_frames[k] for k in obj_kfs}
                    is_first = (oi == 0)
                    prog(sam_share * done_obj / total_obj_frames,
                         f"Oggetto {oid} ({oi + 1}/{n_obj}): inizializzo KF {sorted(obj_kfs)}…")
                    a0 = sam_eng.begin_multi(obj_kf_frames, obj_kfs, total_frames=n,
                                             work_short=settings.work_short, warmup=settings.warmup,
                                             erode=settings.erode, dilate=settings.dilate)
                    if hasattr(sam_eng, "roi_summary"):
                        rs = sam_eng.roi_summary()
                        roi_parts.append(f"#{oid}:{rs}")
                        log(f"[job] {eng.label} oggetto {oid}: {rs}")
                    _save_merged(ref_o, a0, is_first)
                    done_obj += 1

                    # Passaggio avanti ref_o+1 .. n-1
                    with FrameReader(info) as rd_o:
                        for _ in range(ref_o + 1):
                            if rd_o.read() is None:
                                break
                        for i in range(ref_o + 1, n):
                            _check_cancel()
                            if i <= max_ref and cache_mm is not None:
                                fr = np.array(cache_mm[i])
                                _ = rd_o.read()
                            else:
                                fr = rd_o.read()
                                if fr is None:
                                    log(f"[job] attenzione: il video è finito al frame {i} invece di {n}")
                                    n = i
                                    break
                            t0 = time.perf_counter()
                            if i in obj_kfs:
                                alpha = sam_eng.step_keyframe(fr, obj_kfs[i], frame_idx=i)
                            else:
                                alpha = sam_eng.step(fr, frame_idx=i, reverse=False)
                            _save_merged(i, alpha, is_first)
                            times.append(time.perf_counter() - t0)
                            done_obj += 1
                            if i % 5 == 0:
                                prog(sam_share * done_obj / total_obj_frames,
                                     f"Oggetto {oid} ({oi + 1}/{n_obj}) avanti: frame {i + 1}/{n}")

                    # Passaggio indietro ref_o-1 .. 0 (usa la cache comune 0..max_ref)
                    if ref_o > 0 and cache_mm is not None:
                        sam_eng.start_reverse(ref_o)
                        for i in range(ref_o - 1, -1, -1):
                            _check_cancel()
                            t0 = time.perf_counter()
                            alpha = sam_eng.step(np.array(cache_mm[i]), frame_idx=i, reverse=True)
                            _save_merged(i, alpha, is_first)
                            times.append(time.perf_counter() - t0)
                            done_obj += 1
                            if i % 5 == 0:
                                prog(sam_share * done_obj / total_obj_frames,
                                     f"Oggetto {oid} ({oi + 1}/{n_obj}) indietro: frame {i + 1}")
                    sam_eng.end()
            finally:
                if cache_mm is not None:
                    try:
                        cache_mm._mmap.close()
                    except Exception:
                        pass
                    del cache_mm

            roi_info = " | ".join(roi_parts)
            if use_vit_after:
                if two_pass:                           # SAM 3 ha finito: libera la sua VRAM per il raffinatore
                    from .segment import SHARED_SEG
                    SHARED_SEG.offload()
                eng.refiner.load()
                eng.work_short = settings.work_short
                eng.erode_px = max(0, int(settings.erode))
                eng.dilate_px = max(0, int(settings.dilate))
                with FrameReader(info) as rd_v:
                    for i in range(n):
                        _check_cancel()
                        fr = rd_v.read()
                        if fr is None:
                            n = i
                            break
                        a16 = cv2.imread(str(merged_dir / f"{i:06d}.png"), cv2.IMREAD_UNCHANGED)
                        if a16 is None:
                            raise VideoError(f"Maschera unita mancante al frame {i}.")
                        m_u8 = (a16 > 32767).astype(np.uint8) * 255
                        t0 = time.perf_counter()
                        alpha = eng.refiner.refine_mask_u8(
                            fr, m_u8, eng.work_short, eng.erode_px, eng.dilate_px, params=eng.params
                        )
                        sink.put(i, alpha)
                        times.append(time.perf_counter() - t0)
                        done += 1
                        if i % 5 == 0:
                            prog(sam_share + (p_model - sam_share) * i / max(1, n),
                                 f"Rifinitura {eng.model_name}: frame {i + 1}/{n}")
                eng.end()
            else:
                for i in range(n):
                    _check_cancel()
                    a16 = cv2.imread(str(merged_dir / f"{i:06d}.png"), cv2.IMREAD_UNCHANGED)
                    if a16 is None:
                        raise VideoError(f"Maschera unita mancante al frame {i}.")
                    sink.put(i, torch.from_numpy(a16.astype(np.float32) / 65535.0))
                    done += 1
        else:
            multi_kf = supports_kf and len(kf_list) > 1
            kf_frames = None
            if multi_kf:
                prog(0.005, f"Leggo {len(kf_list)} keyframe a piena risoluzione…")
                kf_frames = read_frames_exact(info, kf_list)
                _check_cancel()

            with FrameReader(info) as rd:
                if ref > 0:
                    cache_f = open(cache_path, "wb")
                for i in range(ref):                       # frame prima del riferimento: in cache per il ritorno
                    fr = rd.read()
                    if fr is None:
                        raise VideoError(f"Video terminato al frame {i}. {rd.errors()}")
                    cache_f.write(fr.data)
                fr = rd.read()
                if fr is None:
                    raise VideoError(f"Impossibile leggere il frame {ref}. {rd.errors()}")
                if cache_f is not None:
                    cache_f.write(fr.data)
                    cache_f.close()
                prog(0.01, f"{eng.label}: inizializzo {'keyframe ' + str(kf_list) if multi_kf else f'frame {ref}'}…")
                if multi_kf:
                    a0 = eng.begin_multi(kf_frames, keyframes, total_frames=n, work_short=settings.work_short,
                                         warmup=settings.warmup, erode=settings.erode, dilate=settings.dilate)
                elif supports_kf:
                    a0 = eng.begin(fr, mask_full, frame_idx=ref, total_frames=n, work_short=settings.work_short,
                                   warmup=settings.warmup, erode=settings.erode, dilate=settings.dilate)
                else:
                    a0 = eng.begin(fr, mask_full, work_short=settings.work_short, warmup=settings.warmup,
                                   erode=settings.erode, dilate=settings.dilate)
                if hasattr(eng, "roi_summary"):
                    roi_info = eng.roi_summary()
                    log(f"[job] {eng.label}: {roi_info}")
                sink.put(ref, a0)
                done += 1
                for i in range(ref + 1, n):
                    _check_cancel()
                    fr = rd.read()
                    if fr is None:
                        log(f"[job] attenzione: il video è finito al frame {i} invece di {n}")
                        n = i
                        break
                    t0 = time.perf_counter()
                    if multi_kf and i in keyframes:
                        alpha = eng.step_keyframe(fr, keyframes[i], frame_idx=i)
                    elif supports_kf:
                        alpha = eng.step(fr, frame_idx=i, reverse=False)
                    else:
                        alpha = eng.step(fr)
                    sink.put(i, alpha)
                    times.append(time.perf_counter() - t0)
                    done += 1
                    if i % 5 == 0:
                        prog(p_model * done / total, f"Avanti: frame {i + 1}/{n}")
            if not (supports_kf and ref > 0):
                eng.end()

            if ref > 0:                                    # passaggio indietro dal riferimento al frame 0
                cache = np.memmap(cache_path, np.uint8, "r", shape=(ref + 1, info.height, info.width, 3))
                prog(p_model * done / total, f"Indietro: warmup sul frame {ref}…")
                if supports_kf:
                    eng.start_reverse(ref)
                else:
                    eng.begin(np.array(cache[ref]), mask_full, work_short=settings.work_short, warmup=settings.warmup,
                              erode=settings.erode, dilate=settings.dilate)
                for i in range(ref - 1, -1, -1):
                    _check_cancel()
                    t0 = time.perf_counter()
                    if supports_kf:
                        alpha = eng.step(np.array(cache[i]), frame_idx=i, reverse=True)
                    else:
                        alpha = eng.step(np.array(cache[i]))
                    sink.put(i, alpha)
                    times.append(time.perf_counter() - t0)
                    done += 1
                    if i % 5 == 0:
                        prog(p_model * done / total, f"Indietro: frame {i + 1}")
                eng.end()
                cache._mmap.close()
                del cache

        prog(p_model, "Completo la scrittura dei frame…")
        sink.close()
        missing = [i for i in range(n) if i not in sink.written]
        if missing:
            raise VideoError(f"Mancano {len(missing)} frame (es. {missing[:5]})")

        final_dir, prev_dir = sink.alpha_dir, sink.prev_dir
        if stab_on:                                    # filtro nel tempo guidato dal flusso ottico
            prog(p_model, f"Stabilizzo i bordi (raggio {settings.stabilize})…")
            t1 = time.perf_counter()
            ssink = MatteSink(work, proxy, tag="_stab")
            try:
                stabilize_alpha_dir(sink.alpha_dir, n, proxy.frames, (info.height, info.width),
                                    int(settings.stabilize), ssink,
                                    progress=lambda k, m: prog(0.80 + 0.12 * k / m, f"Stabilizzo i bordi {k}/{m}"),
                                    cancel=cancel)
            except InterruptedError as e:
                raise JobCancelled(str(e)) from e
            finally:
                ssink.close()
            _check_cancel()
            stab_secs = time.perf_counter() - t1
            log(f"[job] stabilizzazione (raggio {settings.stabilize}): {n} frame in {stab_secs:.1f} s")
            final_dir, prev_dir = ssink.alpha_dir, ssink.prev_dir

        both = stab_on and settings.export_unfiltered
        p_enc = 0.92 if stab_on else 0.95
        span = 0.04 if both else 0.99 - p_enc
        encode_prores_matte(final_dir, n, info, out_path,
                            progress=lambda k, m: prog(p_enc + span * k / m, f"Export ProRes {k}/{m}"))
        if both:                                       # stessa sequenza senza filtro, per il confronto
            unfiltered = out_path.with_name(out_path.stem + "_senza_filtro.mov")
            encode_prores_matte(sink.alpha_dir, n, info, unfiltered,
                                progress=lambda k, m: prog(0.96 + 0.03 * k / m, f"Export senza filtro {k}/{m}"))
        prog(0.99, "Anteprima…")
        preview = aux / f"{out_path.stem}_preview.mp4"
        encode_preview(prev_dir, n, info.fps_str, preview)
        for p in [out_path] + ([unfiltered] if unfiltered else []):
            got = count_frames(p)
            if got != n:
                raise VideoError(f"{p.name} ha {got} frame invece di {n}.")
        if mask_full is not None:
            mask_path = aux / f"{out_path.stem}_f{ref:05d}.png"
            write_png8(mask_path, mask_full)
        if settings.keep_png:
            png_dir = out_path.with_name(out_path.stem + "_png16")
            shutil.move(str(final_dir), str(png_dir))
    finally:
        if cache_f is not None and not cache_f.closed:
            cache_f.close()
        try:
            sink.close()
        except Exception:
            pass
        try:
            eng.end()
        except Exception:
            pass
        shutil.rmtree(work, ignore_errors=True)

    secs = time.time() - t_start
    fps_model = 1.0 / float(np.median(times)) if times else 0.0
    vram = torch.cuda.max_memory_allocated() / 2**30 if torch.cuda.is_available() else 0.0
    log(f"[job] fatto: {n} frame in {secs:.1f} s (modello {fps_model:.1f} fps, VRAM picco {vram:.2f} GB) -> {out_path}")
    prog(1.0, "Fatto")
    return {"output": out_path, "preview": preview, "frames": n, "seconds": secs, "model_fps": fps_model,
            "vram_gb": vram, "mask": mask_path, "png_dir": png_dir, "unfiltered": unfiltered,
            "stab_seconds": stab_secs, "roi": roi_info, "keyframes": kf_list}
