"""MONOMATTE - app desktop locale (Gradio + pywebview) per lo scontorno video in 2 step.
Avvio: MONOMATTE.exe (collegamento su Desktop e Start) oppure .venv\\Scripts\\python.exe app.py."""
from __future__ import annotations

if __name__ == "__main__":
    # La finestra si apre prima di importare torch e gradio: monomatte/avvio.py poi carica questo file come modulo.
    import sys as _sys
    from monomatte import avvio as _avvio
    _code = _avvio.main()
    if _code is not None:
        _sys.exit(_code)

import copy
from dataclasses import dataclass, field
import functools
import hashlib
import html as _html
import inspect
import json
import os
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path

import gradio as gr
import numpy as np
import torch

from monomatte import __version__
from monomatte.avvio import base_port, free_port, no_browser, running_instance  # noqa: F401
from monomatte.config import CFG, ROOT, get_models_dir, reload_config
from monomatte.engines import (
    DEFAULT_PARAMS, ENGINES, FILE_SUFFIX, FILE_TAG, LIVE_TRACKER, RefineParams, build_trimap,
)
from monomatte.models import (
    MODEL_SPECS,
    SPECS_BY_ID,
    ModelStatus,
    all_model_statuses,
    cleanup_removed_models,
    clear_hf_token,
    download_model,
    format_size,
    hf_token_active,
    model_status,
    save_hf_token,
    set_models_dir,
)
from monomatte.pipeline import JobCancelled, JobSettings, run_job, unique_path
from monomatte import updater as upd
from monomatte.updater import UPDATER
from monomatte.segment import (
    Instance, MaskEditor, SHARED_SEG, extract_overlay_vectors, gap_to_proxy, match_detections, separate_tracks,
    obj_color_hex, render_cutout, render_overlay, render_red_overlay, render_trimap_overlay, upscale_mask,
)
from monomatte.video_io import (
    AlphaProxy, Proxy, VideoError, VideoInfo, build_alpha_proxy, build_proxy, probe, read_frames_exact,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ENGINE_CHOICES = [
    ("ViTMatte (da SAM)", "vitmatte"),
    ("MatAnyone-E (attori)", "matanyone_e"),
]
WORK_CHOICES = [("Nativa", "native"), ("1440p", "1440"), ("1080p", "1080"), ("720p", "720")]
VIEW_CHOICES = [
    ("Original", "original"),
    ("Mask", "mask"),
    ("Alpha", "alpha"),
    ("Overlay", "overlay"),
    ("Trimap", "trimap"),
    ("Refine", "refine"),
    ("Cutout", "cutout"),
]
_REFINE_VIEWS = ("refine", "cutout")
_NOCLICK_VIEWS = ("trimap", "refine", "cutout")      # viste di sola lettura (niente click +/− sul viewer)
_PARAM_VIEWS = ("trimap", "refine", "cutout")        # viste da ricalcolare quando cambiano i parametri 03 // REFINE
_TRIMAP_ENGINES = ("vitmatte",)
_SAM_CHAIN = ("sam3", "sam3_vitmatte")
_BATCH_CHAIN = {"vitmatte": "sam3_vitmatte"}
# Parametri trimap correnti (app desktop mono-utente: un solo set, aggiornato dai controlli di 03 // REFINE)
CUR_REFINE_PARAMS: list[RefineParams] = [DEFAULT_PARAMS]
STAB_CHOICES = [("Off", 0), ("1", 1), ("2", 2), ("3", 3)]
WORK_DEFAULT = {
    "vitmatte": "native", "matanyone_e": "native", "sam3": "native", "sam3_vitmatte": "native",
}
VIDEO_EXTS = {".mov", ".mp4", ".mxf", ".avi", ".mkv", ".m4v", ".webm", ".mts", ".m2ts"}
_SKIP_STEM_TAGS = ("_matte_MAE", "_matte_MA2", "_matte_VRMBG3", "_senza_filtro", "_preview")
_MASK_RE = re.compile(r"_(?:mask|sam)(?:_v\d{3})?$", re.IGNORECASE)
STATUS_ICON = {
    "auto": "○",
    "pronta": "✎",
    "in_corso": "▶",
    "completata": "✅",
    "saltata": "⏭",
    "errore": "❌",
    "interrotta": "⏹",
}

SEG = SHARED_SEG
GPU_LOCK = threading.RLock()
SESSIONS: dict[str, "Session"] = {}
LOG_PATH = ROOT / "monomatte.log"
WINDOW = None              # finestra desktop pywebview quando attiva (None in headless/browser)
_JOBS_LOCK = threading.Lock()
_JOBS_ACTIVE = [0]         # export/batch in corso: blocca l'installazione di un aggiornamento


def _tracks_job(fn):
    """Conta gli export in corso; compatibile con i generatori che Gradio usa per l'avanzamento."""
    if inspect.isgeneratorfunction(fn):
        @functools.wraps(fn)
        def _gen(*args, **kwargs):
            with _JOBS_LOCK:
                _JOBS_ACTIVE[0] += 1
            try:
                yield from fn(*args, **kwargs)
            finally:
                with _JOBS_LOCK:
                    _JOBS_ACTIVE[0] -= 1
        return _gen

    @functools.wraps(fn)
    def _plain(*args, **kwargs):
        with _JOBS_LOCK:
            _JOBS_ACTIVE[0] += 1
        try:
            return fn(*args, **kwargs)
        finally:
            with _JOBS_LOCK:
                _JOBS_ACTIVE[0] -= 1
    return _plain


_LOG_BUF: list[tuple[str, str]] = []   # (ora, riga) per il pannello 05 // Log della UI
_LOG_SEQ = [0]
_LOG_MAX = 300


def _log_kind(text: str) -> str:
    t = text.lower()
    if "errore" in t or "error" in t or "fallit" in t or "traceback" in t:
        return "err"
    if "attenzione" in t or "interrott" in t or "warn" in t:
        return "warn"
    if "fatto:" in t or "completat" in t or "esportat" in t:
        return "ok"
    return ""


def log(msg: str):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    lines = [ln for ln in str(msg).splitlines() if ln.strip()]
    if lines:
        # Traceback: in UI solo la prima riga e l'eccezione finale (il dettaglio resta in monomatte.log)
        shown = lines if len(lines) <= 2 else [lines[0], lines[-1]]
        stamp = time.strftime('%H:%M:%S')
        for ln in shown:
            _LOG_BUF.append((stamp, ln))
        del _LOG_BUF[:-_LOG_MAX]
        _LOG_SEQ[0] += 1
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _norm_path(p: str | Path) -> str:
    try:
        return os.path.normcase(str(Path(p).resolve()))
    except OSError:
        return os.path.normcase(str(p))


def _is_generated_output(p: Path) -> bool:
    st = p.stem
    return bool(_MASK_RE.search(st)) or any(tag in st for tag in _SKIP_STEM_TAGS)


def parse_input_paths(path_text, upload) -> list[Path]:
    """Estrae l'elenco ordinato e senza duplicati di file video da testo (file o cartelle, separati da | o a capo) e upload."""
    raws: list[str] = []
    if upload:
        if isinstance(upload, (list, tuple)):
            raws.extend(str(x).strip() for x in upload if x)
        else:
            raws.append(str(upload).strip())
    if path_text:
        for chunk in str(path_text).replace("\r\n", "\n").replace("\n", "|").split("|"):
            s = chunk.strip().strip('"').strip("'")
            if s:
                raws.append(s)
    out: list[Path] = []
    seen: set[str] = set()
    for r in raws:
        p = Path(r)
        candidates: list[Path] = []
        if p.is_dir():
            for child in sorted(p.iterdir(), key=lambda c: c.name.lower()):
                if not child.is_file() or child.suffix.lower() not in VIDEO_EXTS:
                    continue
                if _is_generated_output(child):
                    continue
                candidates.append(child)
            if not candidates:
                raise VideoError(f"Nessun video trovato nella cartella: {p}")
        else:
            candidates.append(p)
        for c in candidates:
            k = _norm_path(c)
            if k not in seen:
                seen.add(k)
                out.append(c)
    return out


def existing_matte_path(video_path: str | Path, out_dir: Path, engine: str = "matanyone_e") -> Path:
    return Path(out_dir) / f"{Path(video_path).stem}{FILE_SUFFIX.get(engine, '_mask')}.mov"


def _find_existing_export(video_path: str | Path, tag: str, out_dir: Path | None = None) -> Path | None:
    """Cerca il matte `_sam.mov` o `_mask.mov` più recente già presente accanto al video (o in out_dir)."""
    vp = Path(video_path)
    stem = vp.stem
    dirs = [Path(out_dir), vp.parent] if out_dir else [vp.parent]
    best: Path | None = None
    best_ver = -1
    ver_re = re.compile(rf"^{re.escape(stem)}_{re.escape(tag)}(?:_v(\d{{3}}))?$", re.IGNORECASE)
    for d in dirs:
        if not d.is_dir():
            continue
        for c in d.glob(f"{stem}_{tag}*.mov"):
            if not c.is_file() or "_senza_filtro" in c.stem.lower():
                continue
            m = ver_re.match(c.stem)
            if not m:
                continue
            v = int(m.group(1)) if m.group(1) else 1
            if v > best_ver:
                best_ver = v
                best = c
        if best is not None:
            return best
    return None


def _find_existing_sam(video_path: str | Path, out_dir: Path | None = None) -> Path | None:
    return _find_existing_export(video_path, "sam", out_dir=out_dir)


def _find_existing_refine(video_path: str | Path, out_dir: Path | None = None) -> Path | None:
    return _find_existing_export(video_path, "mask", out_dir=out_dir)


@dataclass
class QueueItem:
    id: str
    path: str
    info: VideoInfo
    ref_frame: int = 0
    editor_frame: int | None = None
    prompt: str = "person"
    threshold: float = 0.5
    gap_px: int = 0
    mask_erode_px: int = 0
    mask_dilate_px: int = 0
    mask_smooth_px: int = 0
    editor: MaskEditor | None = None
    detected: list = field(default_factory=list)
    keyframes: dict[int, MaskEditor] = field(default_factory=dict)
    kf_detected: dict[int, list] = field(default_factory=dict)
    frame_undo: dict[int, list[dict]] = field(default_factory=dict)
    frame_redo: dict[int, list[dict]] = field(default_factory=dict)
    seed_frame: int | None = None
    seed_mask: np.ndarray | None = None
    user_cleared: bool = False
    frame_dirty: bool = False
    next_obj_id: int = 1
    point_target: int = 0
    edited: bool = False
    status: str = "auto"            # auto | pronta | in_corso | completata | saltata | errore | interrotta
    detail: str = ""
    sam_path: str | None = None     # Roto SAM (.mov) generata o trovata accanto al video
    refine_path: str | None = None  # Alpha rifinito (.mov) generato o trovato accanto al video
    output_path: str | None = None
    unfiltered_path: str | None = None
    mask_path: str | None = None
    png_dir: str | None = None
    preview_path: str | None = None
    sam_preview_path: str | None = None
    refine_preview_path: str | None = None
    proxy_raw: Path | None = None
    proxy_shape: tuple[int, int, int] | None = None  # (count, h, w) per riaprire il memmap istantaneamente
    sam_proxy_raw: Path | None = None
    sam_proxy_meta: tuple[str, float, int, int, int] | None = None
    refine_proxy_raw: Path | None = None
    refine_proxy_meta: tuple[str, float, int, int, int] | None = None
    refine_export_sig: tuple | None = None
    refine_dirty: bool = True
    sam_tracked: bool = False       # sam_path è un tracking in cache (work_dir/tracks), non ancora esportato
    sam_dirty: bool = True          # maschere/keyframe modificati dopo l'ultimo tracking/export Roto SAM
    sam_track_sig: tuple | None = None

    @property
    def name(self) -> str:
        return Path(self.path).name

    def drop_alpha_proxy(self, kind: str):
        attr_raw = f"{kind}_proxy_raw"
        attr_meta = f"{kind}_proxy_meta"
        p = getattr(self, attr_raw, None)
        if p is not None:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        setattr(self, attr_raw, None)
        setattr(self, attr_meta, None)

    def drop_proxy_file(self):
        if self.proxy_raw is not None:
            try:
                self.proxy_raw.unlink(missing_ok=True)
            except OSError:
                pass
        self.proxy_raw = None
        self.proxy_shape = None
        self.drop_alpha_proxy("sam")
        self.drop_alpha_proxy("refine")


class Session:
    def __init__(self, sid: str = ""):
        self.sid = sid or uuid.uuid4().hex
        self.queue: list[QueueItem] = []       # clip attiva nel viewer singolo (al massimo 1 elemento)
        self.batch: list[QueueItem] = []       # coda batch in 04 // EXPORT
        self.active_id: str | None = None
        self.proxy: Proxy | None = None
        self.sam_alpha: AlphaProxy | None = None
        self.refine_alpha: AlphaProxy | None = None
        self.refine_cache: dict[tuple, np.ndarray] = {}
        self.view_mode: str = "mask"
        self.cancel_event = threading.Event()
        self.gap_px_default: int = 0
        self.mask_erode_px_default: int = 0
        self.mask_dilate_px_default: int = 0
        self.mask_smooth_px_default: int = 0

    @property
    def active(self) -> QueueItem | None:
        for it in self.queue:
            if it.id == self.active_id:
                return it
        return self.queue[0] if self.queue else None

    @property
    def info(self) -> VideoInfo | None:
        return self.active.info if self.active else None

    @property
    def frame(self) -> int:
        return self.active.ref_frame if self.active else 0

    @frame.setter
    def frame(self, v: int):
        if self.active:
            self.active.ref_frame = int(v)

    @property
    def editor(self) -> MaskEditor | None:
        return self.active.editor if self.active else None

    @editor.setter
    def editor(self, ed: MaskEditor | None):
        if self.active:
            self.active.editor = ed

    @property
    def detected(self) -> list:
        return self.active.detected if self.active else []

    @detected.setter
    def detected(self, d: list):
        if self.active:
            self.active.detected = d

    @property
    def gap_px(self) -> int:
        return self.active.gap_px if self.active else self.gap_px_default

    @gap_px.setter
    def gap_px(self, v: int):
        self.gap_px_default = int(v)
        if self.active:
            self.active.gap_px = int(v)

    @property
    def mask_erode_px(self) -> int:
        return self.active.mask_erode_px if self.active else self.mask_erode_px_default

    @mask_erode_px.setter
    def mask_erode_px(self, v: int):
        self.mask_erode_px_default = int(v)
        if self.active:
            self.active.mask_erode_px = int(v)

    @property
    def mask_dilate_px(self) -> int:
        return self.active.mask_dilate_px if self.active else self.mask_dilate_px_default

    @mask_dilate_px.setter
    def mask_dilate_px(self, v: int):
        self.mask_dilate_px_default = int(v)
        if self.active:
            self.active.mask_dilate_px = int(v)

    @property
    def mask_smooth_px(self) -> int:
        return self.active.mask_smooth_px if self.active else self.mask_smooth_px_default

    @mask_smooth_px.setter
    def mask_smooth_px(self, v: int):
        self.mask_smooth_px_default = int(v)
        if self.active:
            self.active.mask_smooth_px = int(v)

    def release_alpha_proxies(self, kind: str | None = None):
        for k in ("sam", "refine") if kind is None else (kind,):
            attr = f"{k}_alpha"
            ap = getattr(self, attr, None)
            if ap is not None:
                ap.release()
                setattr(self, attr, None)

    def release_active_proxy(self, delete_file: bool = False):
        cur = self.active
        LIVE_TRACKER.reset()
        self.refine_cache.clear()
        self.release_alpha_proxies()
        if self.proxy is not None:
            self.proxy.release()
            self.proxy = None
        if delete_file and cur is not None:
            cur.drop_proxy_file()

    def release_viewer(self):
        """Rilascia la clip attiva nel viewer senza toccare la coda batch in 04 // EXPORT."""
        self.release_active_proxy(delete_file=False)
        for it in self.queue:
            it.drop_proxy_file()
        self.queue.clear()
        self.active_id = None

    def release_batch(self):
        for it in self.batch:
            it.drop_proxy_file()
        self.batch.clear()

    def release(self):
        self.release_viewer()
        self.release_batch()


def _open_proxy(s: Session, item: QueueItem, progress=None) -> Proxy:
    """Apre (o crea) il proxy di `item`. Se esiste già su disco lo riapre in <1 ms via memmap."""
    if item.proxy_raw and item.proxy_raw.exists() and item.proxy_shape:
        cnt, ph, pw = item.proxy_shape
        mm = np.memmap(item.proxy_raw, np.uint8, "r", shape=(cnt, ph, pw, 3))
        return Proxy(mm, cnt, pw, ph, item.proxy_raw)
    raw = Path(CFG["work_dir"]) / "proxies" / f"{s.sid}_{item.id}.raw"
    px = build_proxy(item.info, int(CFG["proxy_max_side"]), raw, progress=progress)
    item.proxy_raw = raw
    item.proxy_shape = (px.count, px.height, px.width)
    return px


def _activate_item(s: Session, item: QueueItem, prompt: str, thr: float, progress=None, force_detect: bool = False,
                   on_detect=None):
    """Imposta `item` come clip attiva, ne apre il proxy e (se mai rilevata) esegue SAM 3."""
    if s.active_id != item.id or s.proxy is None:
        s.release_active_proxy(delete_file=False)
        s.active_id = item.id
        s.proxy = _open_proxy(s, item, progress=progress)
    item.ref_frame = int(np.clip(item.ref_frame, 0, s.proxy.count - 1))
    if force_detect or item.editor is None:
        if on_detect is not None:
            on_detect()
        _detect(s, prompt or item.prompt, float(thr if thr is not None else item.threshold))
        if item.status == "auto":
            item.status = "pronta"
            item.detail = f"rif. f{item.ref_frame}"


def _sess(sid) -> Session:
    if not sid or sid not in SESSIONS:
        raise gr.Error("Carica prima un video.")
    s = SESSIONS[sid]
    if not s.queue or s.active is None or s.proxy is None:
        raise gr.Error("Carica prima un video.")
    return s


def _key(s: Session):
    return (s.info.path, s.frame)


def _frame_rgb(s: Session) -> np.ndarray:
    return np.array(s.proxy.frames[s.frame])


def _instances_text(s: Session) -> str:
    ed = s.editor
    kf_note = ""
    if s.active and s.active.keyframes:
        kfs = sorted(s.active.keyframes)
        tags = ", ".join(f"f{k}" + ("★" if k == s.frame else "") for k in kfs)
        kf_note = f"  \nKeyframe SAM ({len(kfs)}): {tags}"
    if not ed or not ed.instances:
        return ("Nessuna persona rilevata: prova un altro prompt, abbassa la soglia o aggiungi zone con il click (+)."
                + kf_note)
    parts = []
    for k, i in enumerate(ed.instances):
        oid = int(getattr(i, "obj_id", 0) or 0) or (k + 1)
        if i.manual:
            tag = "zona a mano"
        elif not getattr(i, "authored", True):
            tag = "live"
        else:
            tag = f"{i.score:.2f}"
        parts.append(f"**{oid}** {'✓' if i.selected else '✗'} ({tag})")
    return f"Persone e zone sul frame {s.frame}: " + " · ".join(parts) + kf_note


def _gap_proxy_for(gap_px: int, info: VideoInfo, proxy: Proxy) -> int:
    if not gap_px:
        return 0
    return gap_to_proxy(gap_px, (info.height, info.width), (proxy.height, proxy.width))


def _gap_proxy(s: Session) -> int:
    if not s.gap_px or s.info is None or s.proxy is None:
        return 0
    return _gap_proxy_for(s.gap_px, s.info, s.proxy)


def _mask_shape_proxy_for(
    gap_px: int, mask_erode_px: int, mask_dilate_px: int, mask_smooth_px: int,
    info: VideoInfo, proxy: Proxy,
) -> dict[str, int]:
    return {
        "gap": _gap_proxy_for(int(gap_px or 0), info, proxy),
        "erode": _gap_proxy_for(int(mask_erode_px or 0), info, proxy),
        "dilate": _gap_proxy_for(int(mask_dilate_px or 0), info, proxy),
        "smooth": _gap_proxy_for(int(mask_smooth_px or 0), info, proxy),
    }


def _mask_shape_proxy(s: Session) -> dict[str, int]:
    if s.info is None or s.proxy is None:
        return {"gap": 0, "erode": 0, "dilate": 0, "smooth": 0}
    return _mask_shape_proxy_for(
        s.gap_px, s.mask_erode_px, s.mask_dilate_px, s.mask_smooth_px,
        s.info, s.proxy,
    )


def _apply_mask_shape(ed: MaskEditor, shape_p: dict[str, int]):
    ed.gap = int(shape_p["gap"])
    ed.erode = int(shape_p["erode"])
    ed.dilate = int(shape_p["dilate"])
    ed.smooth = int(shape_p["smooth"])


def _mark_edited(s: Session):
    it = s.active
    if it is None:
        return
    it.edited = True
    it.refine_dirty = True
    it.sam_dirty = True
    if it.status != "in_corso":
        it.status = "pronta"
        it.detail = f"rif. f{it.ref_frame} (modificata)"


def _sync_next_obj_id(it: QueueItem | None, ed: MaskEditor | None = None):
    """Mantiene `it.next_obj_id` sempre superiore a ogni `obj_id` noto su clip ed editor corrente."""
    if it is None:
        return
    hi = int(getattr(it, "next_obj_id", 1) or 1)
    for kf_ed in it.keyframes.values():
        hi = max(hi, int(getattr(kf_ed, "next_obj_id", 1) or 1))
        for inst in kf_ed.instances:
            hi = max(hi, int(getattr(inst, "obj_id", 0) or 0) + 1)
    if ed is not None:
        hi = max(hi, int(getattr(ed, "next_obj_id", 1) or 1))
        for inst in ed.instances:
            hi = max(hi, int(getattr(inst, "obj_id", 0) or 0) + 1)
    it.next_obj_id = hi
    if ed is not None:
        ed.set_min_next_obj_id(hi)


def _redetect(s: Session, prompt: str, thr: float) -> bool:
    """Aggiorna solo le identità presenti, senza promuovere i candidati in più a nuovi oggetti."""
    it = s.active
    _ensure_editor_synced(s)
    refs = {i.obj_id: i.mask for i in s.editor.instances if i.selected and i.mask.any()}
    if not refs:
        gr.Info("Nessun oggetto attivo visibile su questo fotogramma.")
        return False
    for f in sorted(it.keyframes, key=lambda k: abs(k - s.frame)):
        if f == s.frame:
            continue
        previous = {i.obj_id: i.mask for i in it.keyframes[f].instances if i.selected}
        if refs.keys() <= previous.keys():
            refs = separate_tracks(refs, previous)
            break
    outside = {oid for oid, mask in refs.items() if not mask.any()}
    with GPU_LOCK:
        candidates = SEG.detect(_key(s), _frame_rgb(s), prompt, float(thr))
    # Anche i contorni spenti sul frame possono riconoscere e scartare il proprio candidato.
    visible = {i.obj_id: i.mask for i in s.editor.instances if not i.selected and i.mask.any()}
    visible.update({oid: m for oid, m in refs.items() if oid not in outside})
    matches = {oid: c for oid, c in match_detections(visible, candidates).items() if oid in refs}
    if not matches:
        gr.Info("Nessun contorno rilevato. Le maschere restano invariate.")
        return False
    _push_frame_undo(s)
    for oid, candidate in matches.items():
        candidate.obj_id = oid
    # Segnaposto vuoto nel keyframe: al ritorno sul frame non ricreare la traccia duplicata.
    for oid in outside:
        matches[oid] = Instance(refs[oid], np.zeros(4, np.float32), 0.0, selected=False, obj_id=oid)
    updated = [matches.get(i.obj_id, i) for i in s.editor.instances]
    s.editor.set_instances(updated)
    s.detected = copy.deepcopy(updated)
    it.threshold = float(thr)
    return True


def _detect(s: Session, prompt: str, thr: float):
    it = s.active
    if it is not None:
        it.point_target = 0
        it.prompt = (prompt or "person").strip() or "person"
        it.threshold = float(thr)
        if not it.keyframes:
            it.next_obj_id = 1
    with GPU_LOCK:
        inst = SEG.detect(_key(s), _frame_rgb(s), prompt or "person", float(thr))
    s.detected = inst
    start_id = int(it.next_obj_id) if (it is not None and it.keyframes) else 1
    s.editor = MaskEditor((s.proxy.height, s.proxy.width), next_obj_id=start_id, **_mask_shape_proxy(s))
    s.editor.set_instances(copy.deepcopy(inst))
    if it is not None:
        _sync_next_obj_id(it, s.editor)
        it.editor_frame = int(s.frame)
        it.user_cleared = False
        fm = s.editor.final_mask()
        if fm.any():
            it.seed_frame = int(s.frame)
            it.seed_mask = fm.copy()
        else:
            it.seed_frame = None
            it.seed_mask = None
    LIVE_TRACKER.reset()


def _conditioning_by_object(it: QueueItem) -> dict[int, dict[int, np.ndarray]]:
    """Maschere bool a risoluzione proxy separate per oggetto `{obj_id: {kf_idx: mask}}`."""
    by_obj: dict[int, dict[int, np.ndarray]] = {}
    authored_ids: set[int] = set()
    for k, ed in sorted(it.keyframes.items()):
        ki = int(k)
        ed.ensure_obj_ids(1)
        for idx_i, inst in enumerate(ed.instances):
            if not getattr(inst, "authored", True):
                continue
            oid = int(getattr(inst, "obj_id", 0) or 0) or (idx_i + 1)
            authored_ids.add(oid)
            if not inst.selected:
                continue
            m = ed.instance_mask(inst)
            if m.any():
                by_obj.setdefault(oid, {})[ki] = m
    if (1 not in authored_ids and not it.user_cleared
            and it.seed_frame is not None and it.seed_mask is not None and it.seed_mask.any()):
        by_obj.setdefault(1, {})[int(it.seed_frame)] = it.seed_mask
    return by_obj


def _conditioning_masks(it: QueueItem) -> dict[int, np.ndarray]:
    """Maschere bool unite per frame (compatibilità legacy)."""
    merged: dict[int, np.ndarray] = {}
    for okfs in _conditioning_by_object(it).values():
        for k, m in okfs.items():
            merged[k] = m if k not in merged else (merged[k] | m)
    return dict(sorted(merged.items()))


def _bbox_from_mask(mask: np.ndarray) -> np.ndarray:
    ys, xs = np.nonzero(mask)
    return np.array([xs.min(), ys.min(), xs.max(), ys.max()], np.float32)


def _sync_frame_editor(s: Session, prompt: str | None = None, thr: float | None = None):
    """Allinea `s.editor` al frame `s.frame`:
    1. se `s.frame` è un keyframe salvato, ripristina esattamente le istanze `authored` (con i loro pin)
       e aggiunge in live ogni altro oggetto attivo assente su questo frame (propagazione bidirezionale per oggetto);
    2. se esistono keyframe o una maschera iniziale valida, traccia in live ogni oggetto indipendentemente;
    3. se l'utente ha svuotato con Cancella tutto (senza keyframe), lascia il frame pulito pronto per cliccare;
    4. solo se non è mai stato trovato nulla sulla clip, esegue `_detect`."""
    it = s.active
    if it is None or s.proxy is None:
        return
    by_obj = _conditioning_by_object(it)
    if s.frame in it.keyframes:
        ed = copy.deepcopy(it.keyframes[s.frame])
        _apply_mask_shape(ed, _mask_shape_proxy(s))
        _sync_next_obj_id(it, ed)
        ed.ensure_obj_ids(1)
        present_ids = {int(i.obj_id) for i in ed.instances if getattr(i, "obj_id", 0)}
        missing_obj = {oid: kfs for oid, kfs in by_obj.items() if oid not in present_ids}
        if missing_obj:
            with GPU_LOCK:
                tracked_map = LIVE_TRACKER.predict_objects(it.id, s.proxy, missing_obj, int(s.frame))
            for oid, tracked in sorted(tracked_map.items()):
                if tracked.any():
                    ed.instances.append(
                        Instance(
                            tracked, _bbox_from_mask(tracked), 1.0,
                            selected=True, manual=False, obj_id=int(oid), authored=False,
                        )
                    )
            ed.instances.sort(key=lambda i: int(getattr(i, "obj_id", 0) or 0))
            _sync_next_obj_id(it, ed)
        s.editor = ed
        s.detected = copy.deepcopy(it.kf_detected.get(s.frame, []))
        it.editor_frame = int(s.frame)
        it.frame_dirty = False
        return
    if by_obj:
        with GPU_LOCK:
            tracked_map = LIVE_TRACKER.predict_objects(it.id, s.proxy, by_obj, int(s.frame))
        ed = MaskEditor((s.proxy.height, s.proxy.width), next_obj_id=it.next_obj_id, **_mask_shape_proxy(s))
        live_insts: list[Instance] = []
        for oid, tracked in sorted(tracked_map.items()):
            if tracked.any():
                live_insts.append(
                    Instance(
                        tracked, _bbox_from_mask(tracked), 1.0,
                        selected=True, manual=False, obj_id=int(oid), authored=False,
                    )
                )
        if live_insts:
            ed.set_instances(live_insts)
            s.detected = copy.deepcopy(ed.instances)
        else:
            s.detected = []
        _sync_next_obj_id(it, ed)
        s.editor = ed
        it.editor_frame = int(s.frame)
        it.frame_dirty = False
        return
    if it.user_cleared:
        s.editor = MaskEditor((s.proxy.height, s.proxy.width), next_obj_id=it.next_obj_id, **_mask_shape_proxy(s))
        s.detected = []
        it.editor_frame = int(s.frame)
        it.frame_dirty = False
        return
    _detect(s, prompt or it.prompt, float(thr if thr is not None else it.threshold))
    it.frame_dirty = False


def _get_alpha_frame(s: Session, kind: str) -> tuple[np.ndarray | None, str]:
    """Restituisce il canale alpha uint8 (ph, pw) del frame corrente per `sam` o `refine` (memmap lazy)."""
    it = s.active
    if it is None or s.proxy is None:
        return None, ""
    mov_str = it.sam_path if kind == "sam" else it.refine_path
    if not mov_str:
        return None, ""
    mov = Path(mov_str)
    if not mov.is_file():
        return None, ""
    try:
        mtime = mov.stat().st_mtime
    except OSError:
        return None, ""
    attr_ap = f"{kind}_alpha"
    attr_raw = f"{kind}_proxy_raw"
    attr_meta = f"{kind}_proxy_meta"
    ap: AlphaProxy | None = getattr(s, attr_ap, None)
    if (ap is not None and ap.source_path == str(mov) and ap.source_mtime == mtime
            and (ap.width, ap.height) == (s.proxy.width, s.proxy.height)):
        idx = int(np.clip(s.frame, 0, ap.count - 1))
        return np.array(ap.frames[idx]), mov.name
    s.release_alpha_proxies(kind)
    meta = getattr(it, attr_meta, None)
    raw = getattr(it, attr_raw, None)
    if (raw and raw.exists() and meta and meta[0] == str(mov) and meta[1] == mtime
            and (meta[4], meta[3]) == (s.proxy.width, s.proxy.height)):
        cnt, ph, pw = meta[2], meta[3], meta[4]
        mm = np.memmap(raw, np.uint8, "r", shape=(cnt, ph, pw))
        ap = AlphaProxy(mm, cnt, pw, ph, raw, str(mov), mtime)
    else:
        it.drop_alpha_proxy(kind)
        raw = Path(CFG["work_dir"]) / "proxies" / f"{s.sid}_{it.id}_{kind}_{uuid.uuid4().hex[:6]}.raw"
        ap = build_alpha_proxy(mov, (s.proxy.width, s.proxy.height), raw)
        setattr(it, attr_raw, raw)
        setattr(it, attr_meta, (str(mov), mtime, ap.count, ap.height, ap.width))
    setattr(s, attr_ap, ap)
    idx = int(np.clip(s.frame, 0, ap.count - 1))
    return np.array(ap.frames[idx]), mov.name


def _comp_on_gray(rgb: np.ndarray, a8: np.ndarray) -> np.ndarray:
    a = (a8.astype(np.float32) / 255.0)[..., None]
    return np.clip(rgb.astype(np.float32) * a + 128.0 * (1.0 - a), 0, 255).astype(np.uint8)


def _ensure_editor_synced(s: Session, prompt: str | None = None, thr: float | None = None):
    it = s.active
    if it is None or s.proxy is None:
        return
    if it.editor is not None and it.editor_frame == s.frame:
        return
    _sync_frame_editor(s, prompt=prompt, thr=thr)


def _overlay_html(editor: MaskEditor | None, point_target: int = 0) -> str:
    """Payload nascosto con i vettori SVG (contorni SAM, badge numerati, pin +/−) per l'overlay zoom-adattivo."""
    vec = extract_overlay_vectors(editor)
    if not vec:
        return "<div class='hm-ov-payload'></div>"
    vec["point_target"] = point_target
    raw = json.dumps(vec, separators=(",", ":"))
    return f"<div class='hm-ov-payload'>{_html.escape(raw)}</div>"


def _norm_view_mode(view_mode: str | None) -> str:
    vm = (view_mode or "mask").strip().lower()
    if vm in ("original", "mask", "alpha", "overlay", "trimap", "refine", "cutout"):
        return vm
    return "mask"


def _refine_alpha_frame(s: Session, prompt: str | None = None, thr: float | None = None,
                        engine: str = "vitmatte", work: str = "native", warmup: int = 10,
                        erode: int = 3, dilate: int = 3, progress=None) -> tuple[np.ndarray, str]:
    """Calcola (o legge da cache / export coincidente) il canale alpha uint8 (ph, pw) B/N
    sul frame corrente usando il modello impostato in 03 // REFINE."""
    it = s.active
    if it is None or s.proxy is None:
        return np.zeros((1, 1), np.uint8), ""
    eng_key = engine if engine in ENGINES else "vitmatte"
    work_val = work or WORK_DEFAULT.get(eng_key, "native")
    er = max(0, int(erode or 0))
    di = max(0, int(dilate or 0))
    wu = max(0, int(warmup or 0))

    params = CUR_REFINE_PARAMS[0]
    p_sig = params.sig() if eng_key in _TRIMAP_ENGINES else ()
    # 1. Riusa _mask.mov esportato solo se coincide con motore/parametri e la maschera non è cambiata
    if (it.refine_path and it.refine_export_sig == (eng_key, work_val, er, di, p_sig)
            and not it.refine_dirty and not it.frame_dirty):
        a8_exp, fname = _get_alpha_frame(s, "refine")
        if a8_exp is not None:
            return a8_exp, f"export {fname}"

    rgb = _frame_rgb(s)
    _ensure_editor_synced(s, prompt, thr)
    fm = s.editor.final_mask() if s.editor is not None else None
    if fm is None or not fm.any():
        return np.zeros(rgb.shape[:2], np.uint8), "maschera vuota"
    m_u8 = np.ascontiguousarray(fm.astype(np.uint8) * 255)
    mask_hash = hashlib.blake2b(m_u8.tobytes(), digest_size=8).hexdigest()

    # 2. Cache in RAM per frame + parametri + hash maschera
    wu_key = wu if eng_key == "matanyone_e" else 0
    cache_key = (it.id, int(s.frame), eng_key, work_val, er, di, wu_key, p_sig, mask_hash)
    cached = s.refine_cache.get(cache_key)
    if cached is not None:
        return cached, f"{eng_key} (cache)"

    # 3. Calcolo live sul singolo frame con il modello selezionato
    eng = ENGINES[eng_key]
    ok, why = eng.available()
    if not ok:
        raise gr.Error(why)
    scale = s.proxy.width / float(max(1, s.info.width)) if s.info else 1.0
    er_p = max(0, int(round(er * scale))) if er > 0 else 0
    di_p = max(0, int(round(di * scale))) if di > 0 else 0
    work_short = None if work_val == "native" else int(work_val)
    if progress is not None:
        progress(0.25, desc=f"Rifinisco frame {s.frame} ({eng_key})…")
    with GPU_LOCK:
        if eng_key in _TRIMAP_ENGINES:
            eng.load()
            try:
                a_t = eng.refiner.refine_mask_u8(rgb, m_u8, work_short, er_p, di_p, params=params)
                a8 = np.clip((a_t.float().cpu().numpy() * 255.0).round(), 0, 255).astype(np.uint8)
            finally:
                eng.end()
        elif eng_key == "matanyone_e":
            SEG.offload()
            try:
                a_t = eng.begin(rgb, m_u8, work_short=work_short, warmup=wu, erode=er_p, dilate=di_p)
                a8 = np.clip((a_t.float().cpu().numpy() * 255.0).round(), 0, 255).astype(np.uint8)
            finally:
                eng.end()
        else:
            raise gr.Error(f"Motore non disponibile per l'anteprima: {eng_key}")

    s.refine_cache[cache_key] = a8
    while len(s.refine_cache) > 24:
        s.refine_cache.pop(next(iter(s.refine_cache)))
    if progress is not None:
        progress(1.0, desc="Pronto")
    return a8, eng_key


def _trimap_raw(s: Session, prompt: str | None = None, thr: float | None = None,
                erode: int = 3, dilate: int = 3) -> np.ndarray | None:
    """Trimap uint8 0/128/255 (risoluzione proxy) del frame corrente, None se la maschera è vuota."""
    _ensure_editor_synced(s, prompt, thr)
    fm = s.editor.final_mask() if s.editor is not None else None
    if fm is None or not fm.any():
        return None
    scale = s.proxy.width / float(max(1, s.info.width)) if s.info else 1.0
    return build_trimap(np.ascontiguousarray(fm.astype(np.uint8) * 255), max(0, int(erode or 0)),
                        max(0, int(dilate or 0)), CUR_REFINE_PARAMS[0], scale)


def _render_view(s: Session, view_mode: str | None = None, prompt: str | None = None,
                 thr: float | None = None, engine: str = "vitmatte", work: str = "native",
                 warmup: int = 10, erode: int = 3, dilate: int = 3,
                 progress=None) -> tuple[np.ndarray, str, str]:
    """Renderizza il frame corrente alla risoluzione proxy nella vista scelta
    (Original / Mask / Alpha / Overlay / Refine / Cutout) e restituisce anche il payload HTML
    dell'overlay vettoriale (solo per la vista Mask)."""
    vm = _norm_view_mode(view_mode or s.view_mode)
    rgb = _frame_rgb(s)
    if vm == "original":
        return rgb, f"Vista **Original** (frame {s.frame}).", _overlay_html(None)
    if vm == "alpha":
        _ensure_editor_synced(s, prompt, thr)
        if s.editor is not None:
            fm = s.editor.final_mask()
            a8 = np.where(fm, 255, 0).astype(np.uint8)
        else:
            a8 = np.zeros(rgb.shape[:2], np.uint8)
        return np.repeat(a8[..., None], 3, axis=2), f"Vista **Alpha** SAM B/N (frame {s.frame}).", _overlay_html(None)
    if vm == "overlay":
        _ensure_editor_synced(s, prompt, thr)
        fm = s.editor.final_mask() if s.editor is not None else None
        return render_red_overlay(rgb, fm), f"Vista **Overlay** rosso (frame {s.frame}).", _overlay_html(None)
    if vm == "trimap":
        tri = _trimap_raw(s, prompt, thr, erode, dilate)
        if tri is None:
            return rgb, f"Vista **Trimap**: maschera vuota (frame {s.frame}).", _overlay_html(None)
        return (render_trimap_overlay(rgb, tri),
                f"Vista **Trimap** (frame {s.frame}) · blu = primo piano, arancio = banda incerta.",
                _overlay_html(None))
    if vm in _REFINE_VIEWS:
        a8, src_lbl = _refine_alpha_frame(
            s, prompt=prompt, thr=thr, engine=engine, work=work,
            warmup=warmup, erode=erode, dilate=dilate, progress=progress,
        )
        if vm == "cutout":
            return render_cutout(rgb, a8), f"Vista **Cutout** (frame {s.frame}) · {src_lbl}.", _overlay_html(None)
        return np.repeat(a8[..., None], 3, axis=2), f"Vista **Refine** B/N (frame {s.frame}) · {src_lbl}.", _overlay_html(None)
    # default: mask (overlay interattivo SAM: tint raster + contorni/badge/pin vettoriali SVG)
    _ensure_editor_synced(s, prompt, thr)
    return render_overlay(rgb, s.editor, draw_graphics=False), _instances_text(s), _overlay_html(s.editor, s.active.point_target)


def _kf_dropdown(s: Session | None):
    """Payload HTML JSON dei keyframe/storia/FPS/colori oggetto per la timeline e la barra trasporto."""
    if not s or not s.active or s.proxy is None:
        payload = {"count": 0, "frame": 0, "fps": 24.0, "kfs": [], "kf_meta": [], "can_undo": False, "can_redo": False}
    else:
        it = s.active
        f = int(s.frame)
        fps = float(it.info.fps) if it.info and float(it.info.fps) > 0 else 24.0
        kfs_sorted = sorted(int(k) for k in it.keyframes)
        kf_meta: list[dict] = []
        for k in kfs_sorted:
            ed = it.keyframes[k]
            objs: list[dict] = []
            seen: set[int] = set()
            for idx_i, inst in enumerate(ed.instances):
                if not getattr(inst, "authored", True) or not inst.selected:
                    continue
                oid = int(getattr(inst, "obj_id", 0) or 0) or (idx_i + 1)
                if oid not in seen:
                    seen.add(oid)
                    objs.append({"id": oid, "color": obj_color_hex(oid)})
            objs.sort(key=lambda o: o["id"])
            if not objs:
                objs = [{"id": 0, "color": "#38bdf8"}]
            kf_meta.append({"frame": k, "objs": objs})
        payload = {
            "count": int(s.proxy.count),
            "frame": f,
            "fps": round(fps, 3),
            "kfs": kfs_sorted,
            "kf_meta": kf_meta,
            "can_undo": bool(it.frame_undo.get(f)),
            "can_redo": bool(it.frame_redo.get(f)),
        }
    data_str = _html.escape(json.dumps(payload), quote=True)
    return f"<div class='hm-kf-payload' data-kf='{data_str}'></div>"


def _capture_frame_state(s: Session) -> dict:
    it = s.active
    f = int(s.frame)
    has_kf = bool(it is not None and f in it.keyframes)
    return {
        "frame": f,
        "prompt": it.prompt,
        "threshold": it.threshold,
        "instances": copy.deepcopy(s.editor.instances) if s.editor is not None else [],
        "detected": copy.deepcopy(s.detected),
        "has_kf": has_kf,
        "kf_instances": copy.deepcopy(it.keyframes[f].instances) if has_kf else None,
        "kf_detected": copy.deepcopy(it.kf_detected.get(f, [])) if has_kf else None,
        "user_cleared": bool(it.user_cleared) if it is not None else False,
        "seed_frame": it.seed_frame if it is not None else None,
        "seed_mask": it.seed_mask.copy() if (it is not None and it.seed_mask is not None) else None,
        "frame_dirty": bool(it.frame_dirty) if it is not None else False,
        "next_obj_id": int(getattr(it, "next_obj_id", 1) or 1) if it is not None else 1,
    }


def _apply_frame_state(s: Session, snap: dict):
    it = s.active
    f = int(s.frame)
    if s.editor is None and s.proxy is not None:
        s.editor = MaskEditor((s.proxy.height, s.proxy.width), **_mask_shape_proxy(s))
    if s.editor is not None:
        s.editor.set_instances(copy.deepcopy(snap.get("instances") or []))
    s.detected = copy.deepcopy(snap.get("detected") or [])
    if it is not None:
        it.editor_frame = f
        it.prompt = snap["prompt"]
        it.threshold = snap["threshold"]
        if snap.get("has_kf"):
            kf_ed = MaskEditor((s.proxy.height, s.proxy.width), **_mask_shape_proxy(s))
            kf_ed.set_instances(copy.deepcopy(snap.get("kf_instances") or []))
            it.keyframes[f] = kf_ed
            it.kf_detected[f] = copy.deepcopy(snap.get("kf_detected") or [])
        else:
            it.keyframes.pop(f, None)
            it.kf_detected.pop(f, None)
        it.user_cleared = bool(snap.get("user_cleared", False))
        it.seed_frame = snap.get("seed_frame")
        sm = snap.get("seed_mask")
        it.seed_mask = sm.copy() if sm is not None else None
        it.frame_dirty = bool(snap.get("frame_dirty", False))
        if snap.get("next_obj_id"):
            it.next_obj_id = max(int(it.next_obj_id), int(snap["next_obj_id"]))
        _sync_next_obj_id(it, s.editor)
    LIVE_TRACKER.reset()


def _push_frame_undo(s: Session):
    """Salva lo stato del frame corrente prima di una modifica (maschera o keyframe) e svuota redo."""
    it = s.active
    if it is None or s.proxy is None:
        return
    f = int(s.frame)
    stack = it.frame_undo.setdefault(f, [])
    stack.append(_capture_frame_state(s))
    if len(stack) > 30:
        del stack[:-30]
    it.frame_redo[f] = []


def _save_editor_as_kf(s: Session, f: int):
    """Salva nel keyframe `f` le sole istanze `authored` dell'editor corrente, così le istanze
    live-tracked di altri oggetti non vengono congelate come keyframe falsi."""
    it = s.active
    if it is None or s.editor is None:
        return
    authored_insts = [copy.deepcopy(i) for i in s.editor.instances if getattr(i, "authored", True)]
    kf_ed = MaskEditor(
        (s.editor.h, s.editor.w),
        gap=s.editor.gap,
        erode=s.editor.erode,
        dilate=s.editor.dilate,
        smooth=s.editor.smooth,
        next_obj_id=it.next_obj_id,
    )
    kf_ed.set_instances(authored_insts)
    _sync_next_obj_id(it, s.editor)
    _sync_next_obj_id(it, kf_ed)
    if authored_insts and kf_ed.final_mask().any():
        it.keyframes[int(f)] = kf_ed
        it.kf_detected[int(f)] = copy.deepcopy(s.detected)
        it.user_cleared = False
    elif authored_insts:
        # Solo istanze esplicitamente escluse: salva se non esistono altri oggetti attivi su questo frame
        it.keyframes[int(f)] = kf_ed
        it.kf_detected[int(f)] = copy.deepcopy(s.detected)
        if not any(i.selected and i.mask.any() for okf in it.keyframes.values() for i in okf.instances
                   if getattr(i, "authored", True)):
            it.keyframes.pop(int(f), None)
            it.kf_detected.pop(int(f), None)
    else:
        it.keyframes.pop(int(f), None)
        it.kf_detected.pop(int(f), None)


def _auto_save_keyframe(s: Session):
    """Auto-keyframe: ogni frame modificato a mano con maschera non vuota diventa subito un keyframe
    usato sia dal tracking live sullo slider sia da Esporta Roto SAM. Salva solo le istanze `authored`
    (preservando il tracking indipendente degli altri oggetti)."""
    it = s.active
    if it is None:
        return
    _sync_next_obj_id(it, s.editor)
    f = int(s.frame)
    if s.editor is not None and any(getattr(i, "authored", True) for i in s.editor.instances):
        for i in s.editor.instances:
            if getattr(i, "authored", True) and int(getattr(i, "obj_id", 0) or 0) == 1 and not i.selected:
                it.seed_frame = None
                it.seed_mask = None
        _save_editor_as_kf(s, f)
    else:
        it.keyframes.pop(f, None)
        it.kf_detected.pop(f, None)
    if not it.keyframes:
        if s.editor is None or not s.editor.final_mask().any():
            it.user_cleared = True
            it.seed_frame = None
            it.seed_mask = None
    it.frame_dirty = False
    # Non svuotiamo LIVE_TRACKER globalmente: ogni oggetto confronta la propria firma hash e invalida solo se modificato.


def _queue_dropdown(s: Session | None):
    if not s or not s.queue:
        return gr.Dropdown(choices=[], value=None, interactive=False)
    n = len(s.queue)
    choices = [(f"{i + 1}/{n} · {STATUS_ICON.get(it.status, '○')} {it.name}", it.id) for i, it in enumerate(s.queue)]
    val = s.active.id if s.active else s.queue[0].id
    return gr.Dropdown(choices=choices, value=val, interactive=True)


def _sam_btn_update(s: Session | None):
    n = len(s.queue) if s else 0
    return gr.update(value=f"Esporta Roto SAM ({n})" if n > 1 else "Esporta Roto SAM")


def _has_mask(item: QueueItem) -> bool:
    """True se c'è una maschera da cui MatAnyone-E può partire: frame corrente o un keyframe salvato."""
    return any(ed.final_mask().any() for ed in (item.editor, *item.keyframes.values()) if ed is not None)


def _step2_updates(s: Session | None, engine: str = "vitmatte"):
    """Stato visivo dell'export rifinito in 04 // EXPORT (badge e pulsante): con ViTMatte si sblocca appena esiste
    _sam.mov; MatAnyone-E propaga da un solo frame, quindi gli basta la maschera."""
    if not s or not s.queue:
        return (
            "🔒 **ALPHA RIFINITO BLOCCATO** — Importa un video ed esegui **Esporta Roto SAM**",
            gr.update(value="Esporta Alpha rifinito", interactive=False),
        )
    mask_only = engine != "sam3" and not getattr(ENGINES[engine], "needs_sam_video", False)
    ready = [it for it in s.queue if it.sam_path and Path(it.sam_path).is_file()]
    btn_txt = f"Esporta Alpha rifinito ({len(s.queue)})" if len(s.queue) > 1 else "Esporta Alpha rifinito"
    if mask_only and any(_has_mask(it) for it in s.queue):
        return "🟢 **MASCHERA PRONTA**", gr.update(value=btn_txt, interactive=True)
    if not ready:
        return (
            "🔒 **ALPHA RIFINITO BLOCCATO** — Genera prima **Roto SAM (`_sam.mov`)**",
            gr.update(value=btn_txt, interactive=False),
        )
    if len(s.queue) == 1:
        badge = f"🟢 **ROTO SAM PRONTA** — `{Path(ready[0].sam_path).name}`"
    else:
        badge = f"🟢 **ROTO SAM PRONTA** — **{len(ready)}/{len(s.queue)}** clip pronte per la rifinitura"
    return badge, gr.update(value=btn_txt, interactive=True)


def ui_refine_btn(engine, sid):
    """Riallinea *Esporta Alpha rifinito* al motore scelto e alla maschera corrente."""
    return _step2_updates(SESSIONS.get(sid) if sid else None, engine)[1]


def _info_text(s: Session | None) -> str:
    if not s or not s.active or s.proxy is None:
        return ""
    it = s.active
    return f"**{it.name}** — {it.info.describe(s.proxy.count)}"


def _import_info_html(s: Session | None) -> str:
    """Metadati compatti della clip attiva in 01 // IMPORT (vuoto finché nessun file è caricato)."""
    if not s or not s.active or s.proxy is None:
        return ""
    it = s.active
    info = it.info
    codec_val = info.codec_display
    cont_val = info.container or Path(it.path).suffix.lstrip(".").upper() or "?"
    frames_val = str(s.proxy.count)
    fps_val = info.fps_display
    dur_val = info.duration_str(s.proxy.count)
    return (
        "<div class='hm-meta-grid'>"
        f"  <div class='hm-meta-row hm-meta-full' title='{_html.escape(it.path, quote=True)}'>"
        f"    <span class='hm-mk'>File</span>"
        f"    <span class='hm-mv hm-mv-file'>{_html.escape(it.name)}</span>"
        f"  </div>"
        f"  <div class='hm-meta-pair'>"
        f"    <div class='hm-meta-row'>"
        f"      <span class='hm-mk'>Codec</span>"
        f"      <span class='hm-mv' title='{_html.escape(codec_val, quote=True)}'>{_html.escape(codec_val)}</span>"
        f"    </div>"
        f"    <div class='hm-meta-row'>"
        f"      <span class='hm-mk'>Container</span>"
        f"      <span class='hm-mv'>{_html.escape(cont_val)}</span>"
        f"    </div>"
        f"  </div>"
        f"  <div class='hm-meta-trio'>"
        f"    <div class='hm-meta-row'>"
        f"      <span class='hm-mk'>Frames</span>"
        f"      <span class='hm-mv'>{_html.escape(frames_val)}</span>"
        f"    </div>"
        f"    <div class='hm-meta-row'>"
        f"      <span class='hm-mk'>FPS</span>"
        f"      <span class='hm-mv'>{_html.escape(fps_val)}</span>"
        f"    </div>"
        f"    <div class='hm-meta-row'>"
        f"      <span class='hm-mk'>Durata</span>"
        f"      <span class='hm-mv' title='{_html.escape(dur_val, quote=True)}'>{_html.escape(dur_val)}</span>"
        f"    </div>"
        f"  </div>"
        "</div>"
    )


def _log_panel_html() -> str:
    """Righe recenti del log: ordine inverso + column-reverse così il contenitore resta ancorato in fondo."""
    if not _LOG_BUF:
        return "<div class='hm-log-list'><div class='hm-log-empty'>Nessuna attività</div></div>"
    rows = []
    for stamp, text in reversed(_LOG_BUF[-120:]):
        m = re.match(r"^\[(\w+)\]\s*(.*)$", text)
        tag, body = (m.group(1), m.group(2)) if m else ("", text)
        kind = _log_kind(text)
        rows.append(
            f"<div class='hm-log-row{(' hm-log-' + kind) if kind else ''}' title='{_html.escape(text, quote=True)}'>"
            f"<span class='hm-log-t'>{stamp}</span>"
            + (f"<span class='hm-log-tag'>{_html.escape(tag)}</span>" if tag else "")
            + f"<span class='hm-log-msg'>{_html.escape(body)}</span></div>"
        )
    return "<div class='hm-log-list'>" + "".join(rows) + "</div>"


def ui_log_tick(seen):
    seq = _LOG_SEQ[0]
    if seen == seq:
        return gr.update(), seen
    return gr.update(value=_log_panel_html()), seq


def _batch_list_html(s: Session | None) -> str:
    """Mini-lista visibile della coda Batch in 04 // EXPORT con conteggio e stato per clip."""
    if not s or not s.batch:
        return "<div class='hm-batch-empty'>Nessun file · + File, + Cartella o trascina qui</div>"
    n = len(s.batch)
    done = sum(1 for it in s.batch if it.status == "completata")
    err = sum(1 for it in s.batch if it.status == "errore")
    running = sum(1 for it in s.batch if it.status == "in_corso")
    stopped = sum(1 for it in s.batch if it.status == "interrotta")
    parts = [f"{n} {'file' if n == 1 else 'file'}"]
    if running:
        parts.append(f"▶ {running}")
    if done:
        parts.append(f"✅ {done}")
    if err:
        parts.append(f"❌ {err}")
    if stopped:
        parts.append(f"⏹ {stopped}")
    rows = []
    for it in s.batch:
        ico = STATUS_ICON.get(it.status, "○")
        sub = Path(it.output_path).name if (it.status == "completata" and it.output_path) else (it.detail or "in attesa")
        cls = f"hm-bitem hm-bitem-{it.status}"
        tip = f"{it.path} — {it.detail}" if it.detail else it.path
        rows.append(
            f"<div class='{cls}' title='{_html.escape(tip, quote=True)}'>"
            f"  <span class='hm-bico'>{ico}</span>"
            f"  <span class='hm-bname'>{_html.escape(it.name)}</span>"
            f"  <span class='hm-bsub'>{_html.escape(sub)}</span>"
            f"</div>"
        )
    return (
        "<div class='hm-batch-wrap'>"
        f"  <div class='hm-batch-summary'>{_html.escape(' · '.join(parts))}</div>"
        f"  <div class='hm-batch-items'>{''.join(rows)}</div>"
        "</div>"
    )


def _batch_btn_updates(s: Session | None):
    n = len(s.batch) if s else 0
    if n <= 0:
        return (
            gr.update(value="Avvia batch", variant="secondary", interactive=False),
            gr.update(interactive=False),
        )
    return (
        gr.update(value=f"Avvia batch ({n})", variant="primary", interactive=True),
        gr.update(interactive=True),
    )


def _slider_update(s: Session | None):
    if not s or not s.active or s.proxy is None:
        return gr.Slider(minimum=0, maximum=1, value=0, step=1, interactive=False, label="Frame di riferimento")
    cnt = s.proxy.count
    return gr.Slider(minimum=0, maximum=max(1, cnt - 1), value=int(s.frame), step=1, interactive=cnt > 1,
                     label=f"Frame di riferimento (0–{cnt - 1})")


def _active_preview(s: Session | None):
    if s and s.active and s.active.preview_path and Path(s.active.preview_path).exists():
        return s.active.preview_path
    return None


def _queue_summary_md(s: Session | None, note: str = "", warn: str = "") -> str:
    if not s or not s.queue:
        return "L'anteprima e i percorsi esportati compariranno qui."
    if len(s.queue) == 1:
        it = s.queue[0]
        if it.status == "completata" and it.output_path:
            md = f"✅ **Matte esportato:** `{it.output_path}`  \n{it.detail}"
            if it.unfiltered_path:
                md += f"  \nSenza filtro (confronto): `{it.unfiltered_path}`"
            if it.mask_path:
                md += f"  \nMaschera del frame {it.ref_frame}: `{it.mask_path}`"
            if it.png_dir:
                md += f"  \nSequenza PNG 16 bit: `{it.png_dir}`"
            if warn:
                md += f"  \n{warn}"
            return md
        if it.status == "saltata":
            return f"⏭ **Saltato:** `{it.name}` — {it.detail}"
        if it.status == "errore":
            return f"❌ **Errore su {it.name}:** {it.detail}"
        if it.status == "interrotta":
            return f"⏹ **Interrotto:** {it.name}"
        if it.status == "in_corso":
            return f"▶ **In corso:** `{it.name}` — {it.detail}"
        if it.sam_path and Path(it.sam_path).is_file():
            return (f"Pronto: **{it.name}** (rif. frame {it.ref_frame}). Roto SAM già presente (`{Path(it.sam_path).name}`): "
                    f"puoi rigenerarla o lanciare subito *Esporta Alpha rifinito* in **04 // EXPORT**.")
        return f"Pronto: **{it.name}** (rif. frame {it.ref_frame}). Esporta da **04 // EXPORT**."

    counts = {k: sum(1 for it in s.queue if it.status == k)
              for k in ("completata", "saltata", "errore", "in_corso", "interrotta")}
    pending = len(s.queue) - sum(counts.values())
    hdr = [f"**Coda: {len(s.queue)} video**"]
    if counts["completata"]:
        hdr.append(f"✅ {counts['completata']}")
    if counts["saltata"]:
        hdr.append(f"⏭ {counts['saltata']}")
    if counts["errore"]:
        hdr.append(f"❌ {counts['errore']}")
    if counts["in_corso"]:
        hdr.append(f"▶ {counts['in_corso']}")
    if counts["interrotta"]:
        hdr.append(f"⏹ {counts['interrotta']}")
    if pending:
        hdr.append(f"in attesa {pending}")
    lines = [" · ".join(hdr)]
    if note:
        lines.append(note)
    if warn:
        lines.append(warn)
    for i, it in enumerate(s.queue, 1):
        ico = STATUS_ICON.get(it.status, "○")
        cur = "▸ " if it.id == s.active_id else ""
        if it.status == "completata" and it.output_path:
            det = f"{it.detail} · `{Path(it.output_path).name}`"
        elif it.detail:
            det = it.detail
        else:
            det = "auto (f0)" if it.status == "auto" else f"rif. f{it.ref_frame}"
        lines.append(f"{cur}{i}. {ico} **{it.name}** — {det}")
    return "  \n".join(lines)


# ---------------------------------------------------------------- handler UI
def ui_browse_single():
    """Selettore nativo per un singolo file video (usato dal tasto '+' di 01 // IMPORT e dalla drop zone vuota)."""
    if WINDOW is not None:
        try:
            import webview
            res = WINDOW.create_file_dialog(
                webview.FileDialog.OPEN, allow_multiple=False,
                file_types=("Video (*.mov;*.mp4;*.mxf;*.avi;*.mkv;*.m4v;*.webm;*.mts;*.m2ts)", "Tutti i file (*.*)"),
            )
            if isinstance(res, (list, tuple)) and res:
                return str(res[0])
            return str(res) if isinstance(res, str) and res else gr.update()
        except Exception as e:  # noqa: BLE001
            log(f"[ui] dialogo pywebview file singolo fallito: {e}")
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(title="Scegli un video da aprire", filetypes=[
            ("Video", "*.mov *.mp4 *.mxf *.avi *.mkv *.m4v *.webm *.mts *.m2ts"), ("Tutti i file", "*.*")])
        root.destroy()
        return path if path else gr.update()
    except Exception as e:  # noqa: BLE001
        log(f"[ui] dialogo file singolo non disponibile: {e}")
        return gr.update()


def ui_browse():
    """Selettore nativo multi-file (usato da '+ File' del Batch in 04 // EXPORT)."""
    if WINDOW is not None:
        try:
            import webview
            res = WINDOW.create_file_dialog(
                webview.FileDialog.OPEN, allow_multiple=True,
                file_types=("Video (*.mov;*.mp4;*.mxf;*.avi;*.mkv;*.m4v;*.webm;*.mts;*.m2ts)", "Tutti i file (*.*)"),
            )
            return " | ".join(res) if res else gr.update()
        except Exception as e:  # noqa: BLE001
            log(f"[ui] dialogo pywebview file fallito: {e}")
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        paths = filedialog.askopenfilenames(title="Scegli uno o più video per il batch", filetypes=[
            ("Video", "*.mov *.mp4 *.mxf *.avi *.mkv *.m4v *.webm *.mts *.m2ts"), ("Tutti i file", "*.*")])
        root.destroy()
        return " | ".join(paths) if paths else gr.update()
    except Exception as e:  # noqa: BLE001
        log(f"[ui] dialogo file non disponibile: {e}")
        return gr.update()


def ui_browse_dir():
    if WINDOW is not None:
        try:
            import webview
            res = WINDOW.create_file_dialog(webview.FileDialog.FOLDER)
            folder = res[0] if isinstance(res, (list, tuple)) and res else (res if isinstance(res, str) else None)
            return folder if folder else gr.update()
        except Exception as e:  # noqa: BLE001
            log(f"[ui] dialogo pywebview cartella fallito: {e}")
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        folder = filedialog.askdirectory(title="Scegli una cartella di video per il batch")
        root.destroy()
        return folder if folder else gr.update()
    except Exception as e:  # noqa: BLE001
        log(f"[ui] dialogo cartella non disponibile: {e}")
        return gr.update()


def _get_or_create_session(sid: str | None) -> tuple[str, Session]:
    sid = sid or uuid.uuid4().hex
    s = SESSIONS.get(sid)
    if s is None:
        s = Session(sid)
        SESSIONS[sid] = s
    return sid, s


def ui_load(path_text, prompt, thr, sid, gap_px=0, mask_erode_px=0, mask_dilate_px=0, mask_smooth_px=0,
            progress=gr.Progress()):
    """Carica un singolo video nel viewer (sostituendo l'eventuale video aperto) e popola i metadati in 01 // IMPORT."""
    try:
        paths = parse_input_paths(path_text, None)
    except VideoError as e:
        raise gr.Error(str(e)) from e
    if not paths:
        raise gr.Error("Seleziona un video oppure trascinalo nella finestra.")

    sid, s = _get_or_create_session(sid)
    s.gap_px_default = int(gap_px or 0)
    s.mask_erode_px_default = int(mask_erode_px or 0)
    s.mask_dilate_px_default = int(mask_dilate_px or 0)
    s.mask_smooth_px_default = int(mask_smooth_px or 0)

    target: QueueItem | None = None
    last_err = ""
    progress(0.0, desc="Analizzo video…")
    for p in paths:
        try:
            info = probe(p)
        except VideoError as e:
            last_err = f"{p.name}: {e}"
            continue
        ex_sam = _find_existing_sam(info.path)
        ex_ref = _find_existing_refine(info.path)
        target = QueueItem(
            id=uuid.uuid4().hex[:10], path=info.path, info=info,
            prompt=(prompt or "person").strip() or "person",
            threshold=float(thr if thr is not None else 0.5),
            gap_px=int(gap_px or 0),
            mask_erode_px=int(mask_erode_px or 0),
            mask_dilate_px=int(mask_dilate_px or 0),
            mask_smooth_px=int(mask_smooth_px or 0),
            sam_path=str(ex_sam) if ex_sam else None,
            refine_path=str(ex_ref) if ex_ref else None,
        )
        break
    if target is None:
        raise gr.Error(last_err or "Nessun video valido trovato.")

    # Sostituisce la clip eventualmente aperta nel viewer, lasciando intatta la lista Batch di 04 // EXPORT
    s.release_viewer()
    s.queue.append(target)
    try:
        _activate_item(
            s, target, prompt, thr if thr is not None else 0.5,
            progress=lambda k, e: progress(min(0.88, 0.88 * k / max(e, 1)), desc=f"Leggo {target.name} ({k}/{e})"),
            on_detect=lambda: progress(0.92, desc="Rilevo soggetto (SAM 3)…"),
        )
    except (VideoError, FileNotFoundError) as e:
        s.release_viewer()
        raise gr.Error(str(e)) from e

    s.view_mode = "mask"
    progress(1.0, desc="Pronto")
    log(f"[ui] caricato video singolo: {target.path}")
    _, s2_btn = _step2_updates(s)
    return (
        sid, _import_info_html(s), _slider_update(s),
        gr.update(value=render_overlay(_frame_rgb(s), s.editor, draw_graphics=False), visible=True),
        gr.update(value=_active_preview(s), visible=False),
        _kf_dropdown(s), s2_btn, gr.update(value="mask"), _overlay_html(s.editor),
    )


def ui_pick_and_load(prompt, thr, sid, gap_px=0, mask_erode_px=0, mask_dilate_px=0, mask_smooth_px=0,
                     progress=gr.Progress()):
    """Apre il selettore file singolo nativo (+ di 01 // IMPORT o drop zone vuota) e carica subito il video."""
    picked = ui_browse_single()
    if not isinstance(picked, str) or not picked.strip():
        return (gr.update(),) * 9
    return ui_load(
        picked, prompt, thr, sid, gap_px,
        mask_erode_px=mask_erode_px, mask_dilate_px=mask_dilate_px, mask_smooth_px=mask_smooth_px,
        progress=progress,
    )


def ui_batch_add_paths(paths_in, sid):
    """Aggiunge uno o più file o una cartella alla lista Batch in 04 // EXPORT senza toccare il viewer."""
    try:
        if isinstance(paths_in, (list, tuple)):
            paths = parse_input_paths(None, paths_in)
        else:
            paths = parse_input_paths(paths_in, None)
    except VideoError as e:
        raise gr.Error(str(e)) from e
    if not paths:
        raise gr.Error("Nessun video trovato da aggiungere al batch.")

    sid, s = _get_or_create_session(sid)
    existing = {_norm_path(it.path): it for it in s.batch}
    added = 0
    skipped_bad: list[str] = []
    for p in paths:
        k = _norm_path(p)
        if k in existing:
            continue
        try:
            info = probe(p)
        except VideoError as e:
            skipped_bad.append(f"{p.name}: {e}")
            continue
        it = QueueItem(id=uuid.uuid4().hex[:10], path=info.path, info=info, status="auto")
        s.batch.append(it)
        existing[k] = it
        added += 1
    if added == 0 and not s.batch:
        raise gr.Error("; ".join(skipped_bad) if skipped_bad else "Nessun video valido trovato.")
    if added:
        log(f"[batch] aggiunti {added} video (totale batch: {len(s.batch)})")
    if skipped_bad:
        log("[batch] ignorati: " + "; ".join(skipped_bad[:3]))
    run_upd, clr_upd = _batch_btn_updates(s)
    return sid, _batch_list_html(s), run_upd, clr_upd


def ui_batch_pick_files(sid):
    """Apre il selettore multi-file e aggiunge le clip al Batch di 04 // EXPORT."""
    picked = ui_browse()
    if not isinstance(picked, str) or not picked.strip():
        return (gr.update(),) * 4
    return ui_batch_add_paths(picked, sid)


def ui_batch_pick_dir(sid):
    """Apre il selettore cartella e aggiunge tutti i video validi al Batch di 04 // EXPORT."""
    picked = ui_browse_dir()
    if not isinstance(picked, str) or not picked.strip():
        return (gr.update(),) * 4
    return ui_batch_add_paths(picked, sid)


def ui_batch_clear(sid):
    """Svuota la lista Batch in 04 // EXPORT senza toccare il video aperto nel viewer."""
    s = SESSIONS.get(sid) if sid else None
    if s is not None:
        s.release_batch()
    run_upd, clr_upd = _batch_btn_updates(s)
    return _batch_list_html(s), run_upd, clr_upd


def ui_receive_drop(drop_json, prompt, thr, sid, gap_px=0, mask_erode_px=0, mask_dilate_px=0, mask_smooth_px=0,
                    progress=gr.Progress()):
    """Smista il drag & drop desktop (pywebview):
    - rilasciato su 04 // EXPORT -> aggiunge sempre al Batch;
    - rilasciato altrove: 1 file -> apre nel viewer (sostituendo quello aperto);
      2+ file o una cartella -> aggiunge al Batch di 04 // EXPORT senza toccare il viewer."""
    if not drop_json or not str(drop_json).strip():
        return (gr.update(),) * 12 + ("",)
    raw_paths: list[str] = []
    target = "auto"
    txt = str(drop_json).strip()
    if txt.startswith("{"):
        try:
            payload = json.loads(txt)
            raw_paths = [str(p).strip() for p in (payload.get("paths") or []) if str(p).strip()]
            target = str(payload.get("target") or "auto")
        except Exception:  # noqa: BLE001
            raw_paths = []
    else:
        raw_paths = [c.strip().strip('"').strip("'") for c in txt.replace("\r\n", "\n").replace("\n", "|").split("|") if c.strip()]
    if not raw_paths:
        return (gr.update(),) * 12 + ("",)

    send_to_batch = (target == "export") or (len(raw_paths) > 1) or any(Path(r).is_dir() for r in raw_paths)
    if send_to_batch:
        sid_out, b_html, b_run, b_clr = ui_batch_add_paths(raw_paths, sid)
        return (sid_out, gr.update(), gr.update(), gr.update(), gr.update(),
                gr.update(), gr.update(), gr.update(), gr.update(),
                b_html, b_run, b_clr, "")
    load_res = ui_load(
        raw_paths[0], prompt, thr, sid, gap_px,
        mask_erode_px=mask_erode_px, mask_dilate_px=mask_dilate_px, mask_smooth_px=mask_smooth_px,
        progress=progress,
    )
    return (*load_res, gr.update(), gr.update(), gr.update(), "")


def ui_clear_queue(sid):
    """Pulisce l'intera sessione (viewer + batch; usato nei test e nel cleanup)."""
    if sid and sid in SESSIONS:
        SESSIONS[sid].release()
        SESSIONS[sid].view_mode = "mask"
    _, s2_btn = _step2_updates(None)
    b_run, b_clr = _batch_btn_updates(None)
    return ("", _slider_update(None), gr.update(value=None, visible=True),
            gr.update(value=None, visible=False), _kf_dropdown(None), s2_btn,
            gr.update(value="mask"), _overlay_html(None),
            _batch_list_html(None), b_run, b_clr)


def ui_view_mode(view_mode, prompt, thr, sid, engine="vitmatte", work="native",
                 warmup=10, erode=3, dilate=3, progress=gr.Progress()):
    vm = _norm_view_mode(view_mode)
    if not sid or sid not in SESSIONS or SESSIONS[sid].proxy is None:
        return gr.update(visible=True), gr.update(visible=False), _overlay_html(None)
    s = SESSIONS[sid]
    s.view_mode = vm
    img, _, ov = _render_view(
        s, vm, prompt=prompt, thr=thr, engine=engine, work=work,
        warmup=warmup, erode=erode, dilate=dilate, progress=progress if vm in _REFINE_VIEWS else None,
    )
    return gr.update(value=img, visible=True), gr.update(visible=False), ov


def ui_stop(sid):
    if sid and sid in SESSIONS:
        SESSIONS[sid].cancel_event.set()
        log("[ui] richiesta interruzione coda/scontorno")


def ui_frame(idx, prompt, thr, sid, engine="vitmatte", work="native",
             warmup=10, erode=3, dilate=3, progress=gr.Progress()):
    s = _sess(sid)
    s.frame = int(np.clip(int(idx), 0, s.proxy.count - 1))
    vm = _norm_view_mode(s.view_mode)
    s.view_mode = vm
    if vm not in _REFINE_VIEWS:
        _sync_frame_editor(s, prompt=prompt, thr=thr)
    img, _, ov = _render_view(
        s, vm, prompt=prompt, thr=thr, engine=engine, work=work,
        warmup=warmup, erode=erode, dilate=dilate, progress=progress if vm in _REFINE_VIEWS else None,
    )
    return img, ov, _kf_dropdown(s)


def ui_detect(prompt, thr, sid, engine="vitmatte", work="native",
              warmup=10, erode=3, dilate=3, progress=gr.Progress()):
    s = _sess(sid)
    lbl = (prompt or "person").strip() or "person"
    progress(0.25, desc=f"Rilevo '{lbl}' (SAM 3)…")
    it = s.active
    if it.keyframes and lbl.casefold().split() == it.prompt.casefold().split():
        changed = _redetect(s, lbl, thr)
    else:
        _push_frame_undo(s)
        _detect(s, lbl, thr)
        changed = True
    if changed:
        _auto_save_keyframe(s)
        _mark_edited(s)
    s.view_mode = _norm_view_mode(s.view_mode)
    img, _, ov = _render_view(
        s, s.view_mode, prompt=prompt, thr=thr, engine=engine, work=work,
        warmup=warmup, erode=erode, dilate=dilate, progress=progress if s.view_mode in _REFINE_VIEWS else None,
    )
    progress(1.0, desc="Pronto")
    return img, ov, _kf_dropdown(s)


def _commit_frame_undo(s: Session, snap: dict):
    it = s.active
    if it is None:
        return
    f = int(s.frame)
    stack = it.frame_undo.setdefault(f, [])
    stack.append(snap)
    if len(stack) > 30:
        del stack[:-30]
    it.frame_redo[f] = []


def ui_click(mode, sid, evt: gr.SelectData):
    s = _sess(sid)
    if _norm_view_mode(s.view_mode) in _NOCLICK_VIEWS:
        return gr.update(), gr.update(), _kf_dropdown(s)
    _ensure_editor_synced(s)
    if s.editor is None:
        s.editor = MaskEditor((s.proxy.height, s.proxy.width),
                              next_obj_id=s.active.next_obj_id if s.active else 1,
                              **_mask_shape_proxy(s))
    _sync_next_obj_id(s.active, s.editor)
    snap = _capture_frame_state(s)
    prev_h = len(s.editor._history)
    x, y = int(evt.index[0]), int(evt.index[1])
    with GPU_LOCK:
        s.editor.click(SEG, _key(s), _frame_rgb(s), x, y, mode, s.active.point_target)
    _sync_next_obj_id(s.active, s.editor)
    if len(s.editor._history) != prev_h:
        _commit_frame_undo(s, snap)
    _auto_save_keyframe(s)
    if (s.active is not None and not s.active.keyframes
            and (s.editor is None or not s.editor.instances)):
        s.active.next_obj_id = 1
        if s.editor is not None:
            s.editor.next_obj_id = 1
    _mark_edited(s)
    img, _, ov = _render_view(s, s.view_mode)
    return img, ov, _kf_dropdown(s)


def ui_viewer_action(action_json, sid):
    """Azioni mouse dirette sul viewer in vista Mask:
    - add (click SX), remove (click DX), del_pt (click SX/DX su un punto esistente),
      toggle_inst (clic SX sul numero), target (clic DX sul numero).
    Ogni modifica salva automaticamente il frame corrente come keyframe."""
    if not action_json or not sid or sid not in SESSIONS or SESSIONS[sid].proxy is None:
        return gr.update(), gr.update(), gr.update()
    try:
        act = json.loads(action_json) if isinstance(action_json, str) else dict(action_json)
    except Exception:  # noqa: BLE001
        return gr.update(), gr.update(), gr.update()
    s = SESSIONS[sid]
    if s.view_mode != "mask":
        return gr.update(), gr.update(), gr.update()
    _ensure_editor_synced(s)
    if s.editor is None:
        s.editor = MaskEditor((s.proxy.height, s.proxy.width),
                              next_obj_id=s.active.next_obj_id if s.active else 1,
                              **_mask_shape_proxy(s))
    _sync_next_obj_id(s.active, s.editor)
    op = act.get("op")
    target = s.active.point_target
    if op == "target":
        oid = int(act.get("oid", 0))
        if oid and not any(i.obj_id == oid and i.selected for i in s.editor.instances):
            gr.Info("Riattiva l'oggetto con il clic sinistro prima di selezionarlo.")
            return gr.update(), gr.update(), gr.update()
        s.active.point_target = 0 if oid == target else oid
        return gr.update(), _overlay_html(s.editor, s.active.point_target), gr.update()
    if target and op != "toggle_inst" and not any(i.obj_id == target and i.selected for i in s.editor.instances):
        gr.Info(f"Oggetto {target} assente. Sblocca i punti per modificare altri oggetti.")
        return gr.update(), gr.update(), gr.update()
    snap = _capture_frame_state(s)
    prev_h = len(s.editor._history)
    if op in ("add", "remove"):
        x, y = int(act.get("x", -1)), int(act.get("y", -1))
        if x < 0 or y < 0:
            return gr.update(), gr.update(), gr.update()
        with GPU_LOCK:
            s.editor.click(SEG, _key(s), _frame_rgb(s), x, y, op, target)
    elif op == "del_pt":
        with GPU_LOCK:
            s.editor.delete_point(SEG, _key(s), _frame_rgb(s), int(act.get("inst", -1)), int(act.get("pt", -1)), target)
    elif op == "toggle_inst":
        s.editor.toggle_instance(int(act.get("inst", -1)))
    else:
        return gr.update(), gr.update(), gr.update()
    _sync_next_obj_id(s.active, s.editor)
    if len(s.editor._history) != prev_h:
        _commit_frame_undo(s, snap)
    _auto_save_keyframe(s)
    if (s.active is not None and not s.active.keyframes
            and (s.editor is None or not s.editor.instances)):
        s.active.next_obj_id = 1
        if s.editor is not None:
            s.editor.next_obj_id = 1
    _mark_edited(s)
    img, _, ov = _render_view(s, s.view_mode)
    return img, ov, _kf_dropdown(s)


def ui_undo(sid):
    s = _sess(sid)
    _ensure_editor_synced(s)
    it = s.active
    f = int(s.frame)
    undo_stack = it.frame_undo.get(f) if it is not None else None
    if undo_stack:
        cur = _capture_frame_state(s)
        prev = undo_stack.pop()
        it.frame_redo.setdefault(f, []).append(cur)
        _apply_frame_state(s, prev)
        _mark_edited(s)
    elif s.editor and s.editor.undo():
        _auto_save_keyframe(s)
        _mark_edited(s)
    if s.view_mode in ("sam", "refine", "cutout", "video"):
        s.view_mode = "mask"
    img, _, ov = _render_view(s, s.view_mode)
    return img, ov, _kf_dropdown(s)


def ui_redo(sid):
    s = _sess(sid)
    _ensure_editor_synced(s)
    it = s.active
    f = int(s.frame)
    redo_stack = it.frame_redo.get(f) if it is not None else None
    if redo_stack:
        cur = _capture_frame_state(s)
        nxt = redo_stack.pop()
        it.frame_undo.setdefault(f, []).append(cur)
        _apply_frame_state(s, nxt)
        _mark_edited(s)
    if s.view_mode in ("sam", "refine", "cutout", "video"):
        s.view_mode = "mask"
    img, _, ov = _render_view(s, s.view_mode)
    return img, ov, _kf_dropdown(s)


def ui_reset(sid):
    """Cancella tutto: svuota completamente le istanze e i punti del frame corrente (annullabile con Ctrl+Z)."""
    s = _sess(sid)
    _ensure_editor_synced(s)
    if (s.editor is not None and s.editor.instances) or (s.active is not None and int(s.frame) in s.active.keyframes):
        _push_frame_undo(s)
    if s.editor is not None:
        s.editor.clear_all()
        s.active.point_target = 0
    if s.active is not None:
        s.active.editor_frame = int(s.frame)
    _auto_save_keyframe(s)
    if (s.active is not None and not s.active.keyframes
            and (s.editor is None or not s.editor.instances)):
        s.active.next_obj_id = 1
        if s.editor is not None:
            s.editor.next_obj_id = 1
    _mark_edited(s)
    if s.view_mode in ("sam", "refine", "cutout", "video"):
        s.view_mode = "mask"
    img, _, ov = _render_view(s, s.view_mode)
    return img, ov, _kf_dropdown(s)


def ui_kf_add(sid):
    s = _sess(sid)
    if s.editor is None or not s.editor.final_mask().any():
        raise gr.Error("La maschera del frame corrente è vuota: seleziona prima qualcosa da salvare come keyframe.")
    _push_frame_undo(s)
    it = s.active
    kf_ed = copy.deepcopy(s.editor)
    for inst in kf_ed.instances:
        inst.authored = True
    kf_ed.ensure_obj_ids(it.next_obj_id)
    _sync_next_obj_id(it, kf_ed)
    it.keyframes[int(s.frame)] = kf_ed
    it.kf_detected[int(s.frame)] = copy.deepcopy(s.detected)
    it.user_cleared = False
    it.frame_dirty = False
    LIVE_TRACKER.reset()
    _mark_edited(s)
    return _kf_dropdown(s)


def ui_kf_del(kf_val, sid=None):
    if sid is None:
        sid = kf_val
        kf_val = None
    s = _sess(sid)
    it = s.active
    if not it.keyframes:
        return _kf_dropdown(s)
    if kf_val is not None and int(kf_val) in it.keyframes:
        target = int(kf_val)
    elif int(s.frame) in it.keyframes:
        target = int(s.frame)
    else:
        return _kf_dropdown(s)
    if target == int(s.frame):
        _push_frame_undo(s)
    it.keyframes.pop(target, None)
    it.kf_detected.pop(target, None)
    if not it.keyframes:
        if s.editor is not None and s.editor.final_mask().any():
            it.seed_frame = int(s.frame)
            it.seed_mask = s.editor.final_mask().copy()
        else:
            it.user_cleared = True
            it.seed_frame = None
            it.seed_mask = None
    LIVE_TRACKER.reset()
    return _kf_dropdown(s)


def ui_kf_del_current(sid):
    """Elimina solo il keyframe sul frame corrente (pulsante ✕ in 02 // MASK)."""
    return ui_kf_del(None, sid)


def ui_jump_frame(jump_val, prompt, thr, sid, engine="vitmatte", work="native",
                  warmup=10, erode=3, dilate=3):
    """Bridge veloce senza spinner per trasporto (play/pausa, step, inizio/fine, prev/next KF) e click sui pallini KF."""
    if jump_val is None or str(jump_val).strip() == "" or not sid or sid not in SESSIONS or SESSIONS[sid].proxy is None:
        return gr.update(), gr.update(), gr.update(), gr.update()
    try:
        idx = int(float(str(jump_val).strip()))
    except (ValueError, TypeError):
        return gr.update(), gr.update(), gr.update(), gr.update()
    img, ov, kf_u = ui_frame(
        idx, prompt, thr, sid, engine=engine, work=work,
        warmup=warmup, erode=erode, dilate=dilate, progress=gr.Progress(),
    )
    s = SESSIONS[sid]
    return int(s.frame), img, ov, kf_u


def ui_kf_jump(kf_val, prompt, thr, sid, engine="vitmatte", work="native",
               warmup=10, erode=3, dilate=3, progress=gr.Progress()):
    s = _sess(sid)
    if kf_val is None or int(kf_val) < 0:
        return gr.update(), gr.update(), _kf_dropdown(s), gr.update()
    img, ov, kf_u = ui_frame(
        int(kf_val), prompt, thr, sid, engine=engine, work=work,
        warmup=warmup, erode=erode, dilate=dilate, progress=progress,
    )
    return _slider_update(s), img, kf_u, ov


def ui_mask_adv(gap_px, mask_erode_px, mask_dilate_px, mask_smooth_px, sid,
                prompt="person", thr=0.5, engine="vitmatte", work="native",
                warmup=10, erode=3, dilate=3, progress=gr.Progress()):
    """Aggiorna i parametri di Mask Filters (Despot -> Erode -> Dilate -> Smooth)."""
    if not sid or sid not in SESSIONS or SESSIONS[sid].proxy is None:
        return gr.update(), gr.update()
    s = SESSIONS[sid]
    s.gap_px = int(gap_px or 0)
    s.mask_erode_px = int(mask_erode_px or 0)
    s.mask_dilate_px = int(mask_dilate_px or 0)
    s.mask_smooth_px = int(mask_smooth_px or 0)
    shape_p = _mask_shape_proxy(s)
    if s.editor is not None:
        _apply_mask_shape(s.editor, shape_p)
    if s.active is not None:
        for ed in s.active.keyframes.values():
            _apply_mask_shape(ed, shape_p)
        if s.active.seed_frame == s.frame and s.editor is not None and s.editor.final_mask().any():
            s.active.seed_mask = s.editor.final_mask().copy()
    LIVE_TRACKER.reset()
    _mark_edited(s)
    s.view_mode = _norm_view_mode(s.view_mode)
    img, _, ov = _render_view(
        s, s.view_mode, prompt=prompt, thr=thr, engine=engine, work=work,
        warmup=warmup, erode=erode, dilate=dilate, progress=progress if s.view_mode in _REFINE_VIEWS else None,
    )
    return img, ov


def ui_gap(gap_px, sid, prompt="person", thr=0.5, engine="vitmatte", work="native",
           warmup=10, erode=3, dilate=3, mask_erode_px=None, mask_dilate_px=None, mask_smooth_px=None,
           progress=gr.Progress()):
    if not sid or sid not in SESSIONS or SESSIONS[sid].proxy is None:
        return gr.update(), gr.update()
    s = SESSIONS[sid]
    return ui_mask_adv(
        gap_px,
        s.mask_erode_px if mask_erode_px is None else mask_erode_px,
        s.mask_dilate_px if mask_dilate_px is None else mask_dilate_px,
        s.mask_smooth_px if mask_smooth_px is None else mask_smooth_px,
        sid, prompt=prompt, thr=thr, engine=engine, work=work,
        warmup=warmup, erode=erode, dilate=dilate, progress=progress,
    )


def ui_refine_param_changed(sid, prompt, thr, engine, work, warmup, erode, dilate, progress=gr.Progress()):
    """Se la vista Trimap, Refine o Cutout è attiva, ricalcola subito il frame corrente con i nuovi parametri."""
    if not sid or sid not in SESSIONS or SESSIONS[sid].proxy is None:
        return gr.update(), gr.update()
    s = SESSIONS[sid]
    vm = _norm_view_mode(s.view_mode)
    if vm not in _PARAM_VIEWS:
        return gr.update(), gr.update()
    img, _, ov = _render_view(
        s, vm, prompt=prompt, thr=thr, engine=engine, work=work,
        warmup=warmup, erode=erode, dilate=dilate, progress=progress,
    )
    return img, ov


def ui_trimap_params(sid, prompt, thr, engine, work, warmup, erode, dilate,
                     adaptive, progress=gr.Progress()):
    """Aggiorna la banda adattiva del trimap (ViTMatte) e ridisegna la vista se serve.
    Banda minima, nucleo massimo e vincolo restano ai default di RefineParams (regolabili solo dalla CLI)."""
    CUR_REFINE_PARAMS[0] = RefineParams(adaptive_pct=float(adaptive or 0.0))
    return ui_refine_param_changed(sid, prompt, thr, engine, work, warmup, erode, dilate, progress=progress)


def _view_choices(engine) -> list[tuple[str, str]]:
    """Viste disponibili per il motore: «Trimap» solo per i motori che ne usano uno (ViTMatte)."""
    if engine in _TRIMAP_ENGINES:
        return list(VIEW_CHOICES)
    return [c for c in VIEW_CHOICES if c[1] != "trimap"]


def ui_trimap_visibility(engine, sid=None):
    """Mostra/nasconde la banda adattiva e il pulsante vista «Trimap» in base al motore.
    Se la vista Trimap era attiva e il nuovo motore non la usa, torna alla vista Mask."""
    has_tri = engine in _TRIMAP_ENGINES
    s = SESSIONS.get(sid) if sid else None
    cur = _norm_view_mode(s.view_mode) if s is not None else None
    vm_upd = gr.update(choices=_view_choices(engine))
    if not has_tri and cur == "trimap":
        s.view_mode = "mask"
        vm_upd = gr.update(choices=_view_choices(engine), value="mask")
    return gr.update(visible=has_tri), vm_upd


def ui_engine(engine):
    eng = ENGINES[engine]
    ok, why = eng.available()
    note = "" if ok else f"⚠️ {why}"
    if engine == "sam3":
        note = (note + "  \n" if note else "") + "SAM 3 (video): ROI auto su dettagli piccoli + keyframe multipli → `<nome>_sam.mov`."
    elif engine == "sam3_vitmatte":
        note = (note + "  \n" if note else "") + "SAM 3 (ROI auto + keyframe) → ViTMatte (Apache 2.0): alpha morbido → `<nome>_mask.mov`."
    return gr.update(value=WORK_DEFAULT[engine]), note


def _vram_warning(info, engine, work) -> str:
    if not torch.cuda.is_available():
        return "⚠️ GPU CUDA non disponibile: sarà lentissimo."
    free, _ = torch.cuda.mem_get_info()
    h, w = info.height, info.width
    if work != "native" and min(h, w) > int(work):
        s = int(work) / min(h, w)
        h, w = h * s, w * s
    need = {"vitmatte": 1.8, "matanyone_e": 0.6 + 6.5 * (h * w) / (3840 * 2160),
            "sam3": 4.0, "sam3_vitmatte": 5.5}.get(engine, 4.0)
    if free / 2**30 < need:
        return (f"⚠️ VRAM libera {free / 2**30:.1f} GB, servono circa {need:.1f} GB: chiudi Nuke/altre app GPU "
                f"o riduci la risoluzione di lavoro, altrimenti sarà molto più lento.")
    return ""


@_tracks_job
def ui_run(engine, work, warmup, erode, dilate, keep_png, custom_mask, out_dir, sid,
           stabilize=2, export_unfiltered=False, skip_existing=False, prompt="person", thr=0.5, gap_px=0,
           mask_erode_px=None, mask_dilate_px=None, mask_smooth_px=None,
           track_only=False, progress=gr.Progress()):
    """track_only=True (solo Roto SAM): traccia la maschera su tutto il video in cache (work_dir/tracks)
    senza scrivere nulla accanto al sorgente; sblocca Alpha rifinito. L'export successivo copia il tracking
    se nulla è cambiato, senza ricalcolare SAM 3."""
    if not sid or sid not in SESSIONS or not SESSIONS[sid].queue:
        raise gr.Error("Carica prima un video.")
    s = SESSIONS[sid]
    eng = ENGINES[engine]
    ok, why = eng.available()
    if not ok:
        raise gr.Error(why)

    custom_out = (out_dir or "").strip().strip('"').strip("'")
    work_short = None if work == "native" else int(work)
    s.cancel_event.clear()
    n_total = len(s.queue)
    single = n_total == 1
    last_prev = _active_preview(s)
    prev_dir = Path(CFG["work_dir"]) / "previews"
    prev_dir.mkdir(parents=True, exist_ok=True)
    aux_default = Path(CFG["output_dir"])
    warn = ""
    is_step1 = engine == "sam3"
    track_only = bool(track_only) and is_step1
    track_dir = Path(CFG["work_dir"]) / "tracks"

    def _emit(show_result_view: bool = False):
        _, btn = _step2_updates(s, engine)
        if show_result_view and s.proxy is not None and s.active is not None:
            if is_step1 and s.active.sam_path:
                s.view_mode = "mask"
                img_v, _, ov_v = _render_view(s, "mask", prompt=prompt, thr=thr)
                return (gr.update(value=last_prev, visible=False), btn,
                        gr.update(value=img_v, visible=True), gr.update(value="mask"), ov_v)
            if (not is_step1) and s.active.refine_path:
                s.view_mode = "refine"
                img_v, _, ov_v = _render_view(
                    s, "refine", prompt=prompt, thr=thr, engine=engine, work=work,
                    warmup=warmup, erode=erode, dilate=dilate,
                )
                return (gr.update(value=last_prev, visible=False), btn,
                        gr.update(value=img_v, visible=True), gr.update(value="refine"), ov_v)
        return (gr.update(value=last_prev) if last_prev else gr.update(),
                btn, gr.update(), gr.update(), gr.update())

    for idx, item in enumerate(list(s.queue)):
        prefix = f"[{idx + 1}/{n_total}] {item.name}" if not single else item.name
        if s.cancel_event.is_set():
            if item.status in ("auto", "pronta", "in_corso"):
                item.status = "interrotta"
                item.detail = "non avviato (stop)"
            continue

        item_out_dir = Path(custom_out) if custom_out else Path(item.info.path).parent
        item_aux_dir = None if custom_out else aux_default
        sam_sig = None
        if is_step1:
            sam_sig = (
                str(prompt or item.prompt or "person"), float(thr if thr is not None else 0.5),
                int(gap_px or item.gap_px),
                int(item.mask_erode_px if mask_erode_px is None else mask_erode_px),
                int(item.mask_dilate_px if mask_dilate_px is None else mask_dilate_px),
                int(item.mask_smooth_px if mask_smooth_px is None else mask_smooth_px),
                int(stabilize), bool(keep_png),
            )
        if track_only:
            track_dir.mkdir(parents=True, exist_ok=True)
            item_out_dir = item_aux_dir = track_dir
        elif (is_step1 and custom_mask is None and item.sam_tracked and not item.sam_dirty
              and item.sam_track_sig == sam_sig and item.sam_path and Path(item.sam_path).is_file()):
            # Export Roto SAM da un tracking già pronto: copia il file, nessun ricalcolo SAM 3
            try:
                item_out_dir.mkdir(parents=True, exist_ok=True)
                src = Path(item.sam_path)
                dst = unique_path(existing_matte_path(item.path, item_out_dir, engine="sam3"))
                shutil.copy2(src, dst)
                if item.id == s.active_id:
                    s.release_alpha_proxies("sam")
                item.drop_alpha_proxy("sam")
                try:
                    src.unlink(missing_ok=True)
                except OSError:
                    pass
                item.sam_path = str(dst)
                item.output_path = str(dst)
                item.sam_tracked = False
                item.status = "completata"
                item.detail = f"Roto SAM esportata dal tracking ({dst.name}), senza ricalcolo"
                if item.sam_preview_path:
                    last_prev = item.preview_path = item.sam_preview_path
                log(f"[ui] {prefix} -> Roto SAM esportata dal tracking: {dst}")
            except OSError as e:
                item.status = "errore"
                item.detail = f"copia tracking fallita: {e}"
                if single:
                    raise gr.Error(item.detail) from e
            yield _emit(show_result_view=(item.id == s.active_id and item.status == "completata"))
            continue

        # Step 2: cerca la Roto SAM dello Step 1 (o accanto al video). È obbligatoria solo per ViTMatte; per gli
        # altri motori fa da ripiego per il frame di riferimento quando la clip non ha ancora una maschera.
        sam_vid: Path | None = None
        if not is_step1:
            if item.sam_path and Path(item.sam_path).is_file():
                sam_vid = Path(item.sam_path)
            else:
                found = _find_existing_sam(item.path, item_out_dir if custom_out else None)
                if found is not None:
                    item.sam_path = str(found)
                    sam_vid = found
            if sam_vid is None and getattr(eng, "needs_sam_video", False):
                msg = "Esporta prima la Roto SAM (_sam.mov) su questa clip."
                item.status = "errore"
                item.detail = msg
                if single:
                    raise gr.Error(msg)
                yield _emit()
                continue

        expected = existing_matte_path(item.path, item_out_dir, engine=engine)
        if skip_existing and expected.exists():
            item.status = "saltata"
            item.output_path = str(expected)
            if is_step1:
                item.sam_path = str(expected)
            item.detail = f"già esportato ({expected.name})"
            for ex_prev in (expected.with_name(expected.stem + "_preview.mp4"),
                            aux_default / f"{expected.stem}_preview.mp4"):
                if ex_prev.exists():
                    dst = prev_dir / ex_prev.name
                    shutil.copy2(ex_prev, dst)
                    item.preview_path = str(dst)
                    last_prev = str(dst)
                    break
            log(f"[ui] {prefix} -> saltato (già presente {expected})")
            yield _emit()
            continue

        item.status = "in_corso"
        item.detail = "preparazione…"
        yield _emit()

        is_active = item.id == s.active_id and s.proxy is not None
        proxy = s.proxy if is_active else None
        cleanup_proxy = False
        try:
            with GPU_LOCK:
                if proxy is None:
                    progress((idx + 0.02) / n_total, desc=f"{prefix} · preparo proxy…")
                    proxy = _open_proxy(s, item)
                    cleanup_proxy = n_total > 3
                mask_full = None
                extra_kfs: dict[int, np.ndarray] = {}
                obj_kfs_full: dict[int, dict[int, np.ndarray]] = {}
                ref_for_job = item.ref_frame if eng.needs_mask else 0
                if eng.needs_mask:
                    if custom_mask is not None and item.id == s.active_id:
                        m = np.asarray(custom_mask)
                        m = m if m.ndim == 2 else m[..., :3].max(axis=2)
                        mask_full = upscale_mask(m > (m.max() / 2 if m.max() > 0 else 1),
                                                 item.info.width, item.info.height)
                    else:
                        shape_p = _mask_shape_proxy_for(
                            int(gap_px or item.gap_px),
                            item.mask_erode_px if mask_erode_px is None else int(mask_erode_px),
                            item.mask_dilate_px if mask_dilate_px is None else int(mask_dilate_px),
                            item.mask_smooth_px if mask_smooth_px is None else int(mask_smooth_px),
                            item.info, proxy,
                        )
                        if item.keyframes and getattr(eng, "supports_keyframes", False):
                            for kf_idx, kf_ed in sorted(item.keyframes.items()):
                                _apply_mask_shape(kf_ed, shape_p)
                                kf_ed.ensure_obj_ids(1)
                                fm = kf_ed.final_mask()
                                if fm.any():
                                    extra_kfs[int(kf_idx)] = upscale_mask(fm, item.info.width, item.info.height)
                            by_obj_proxy = _conditioning_by_object(item)
                            for oid, okfs in sorted(by_obj_proxy.items()):
                                for kf_idx, im in sorted(okfs.items()):
                                    obj_kfs_full.setdefault(int(oid), {})[int(kf_idx)] = upscale_mask(
                                        im, item.info.width, item.info.height
                                    )
                            if (item.frame_dirty and item.editor is not None
                                    and item.ref_frame not in extra_kfs and item.editor.final_mask().any()):
                                extra_kfs[int(item.ref_frame)] = upscale_mask(
                                    item.editor.final_mask(), item.info.width, item.info.height
                                )
                        if obj_kfs_full:
                            all_kf = sorted({ki for okfs in obj_kfs_full.values() for ki in okfs})
                            ref_for_job = all_kf[0]
                            mask_full = extra_kfs.get(ref_for_job)
                            if mask_full is None:
                                mask_full = next(
                                    m for okfs in obj_kfs_full.values() for k, m in okfs.items() if k == ref_for_job
                                )
                        elif extra_kfs:
                            ref_for_job = min(extra_kfs)
                            mask_full = extra_kfs[ref_for_job]
                        else:
                            if item.editor is None:
                                ref_idx = int(np.clip(item.ref_frame, 0, proxy.count - 1))
                                if sam_vid is not None and sam_vid.is_file():
                                    # Riusa il frame di riferimento direttamente dalla Roto SAM dello Step 1
                                    sinfo = probe(sam_vid)
                                    sfr = read_frames_exact(sinfo, [ref_idx]).get(ref_idx)
                                    if sfr is not None and (sfr[..., 0] > 127).any():
                                        mask_full = upscale_mask(sfr[..., 0] > 127, item.info.width, item.info.height)
                                if mask_full is None:
                                    progress((idx + 0.05) / n_total, desc=f"{prefix} · rilevo soggetto (SAM 3)…")
                                    rgb = np.array(proxy.frames[ref_idx])
                                    inst = SEG.detect((item.info.path, ref_idx), rgb,
                                                      (prompt or item.prompt or "person"), float(thr if thr is not None else 0.5))
                                    if not inst:
                                        raise VideoError("SAM 3 non ha trovato soggetti sul frame di riferimento.")
                                    ed = MaskEditor((proxy.height, proxy.width), **shape_p)
                                    ed.set_instances(copy.deepcopy(inst))
                                    item.detected, item.editor, item.ref_frame = inst, ed, ref_idx
                            if mask_full is None:
                                if item.editor is not None:
                                    _apply_mask_shape(item.editor, shape_p)
                                if item.editor is not None and item.editor.final_mask().any():
                                    mask_full = upscale_mask(item.editor.final_mask(), item.info.width, item.info.height)
                                else:
                                    # Fallback sul primo keyframe salvato se il frame corrente è vuoto (es. soggetto occluso)
                                    for kf_idx, kf_ed in sorted(item.keyframes.items()):
                                        _apply_mask_shape(kf_ed, shape_p)
                                        fm = kf_ed.final_mask()
                                        if fm.any():
                                            ref_for_job = int(kf_idx)
                                            mask_full = upscale_mask(fm, item.info.width, item.info.height)
                                            break
                                if mask_full is None:
                                    raise VideoError("Nessun soggetto selezionato sul frame di riferimento.")

                LIVE_TRACKER.reset()
                if engine not in _SAM_CHAIN:
                    SEG.offload()                         # libera ~3.5 GB di VRAM per ViTMatte / MatAnyone-E
                warn = _vram_warning(item.info, engine, work)
                if warn:
                    log(f"[ui] {warn}")
                st = JobSettings(engine=engine, ref=ref_for_job, work_short=work_short,
                                 warmup=int(warmup), erode=int(erode), dilate=int(dilate), keep_png=bool(keep_png),
                                 stabilize=int(stabilize), export_unfiltered=bool(export_unfiltered),
                                 refine_params=CUR_REFINE_PARAMS[0])
                res = run_job(
                    item.info, proxy, mask_full, st, item_out_dir,
                    progress=lambda f, d, _i=idx, _p=prefix: progress((_i + f) / n_total, desc=f"{_p} · {d}"),
                    log=log, cancel=s.cancel_event.is_set, aux_dir=item_aux_dir,
                    extra_keyframes=extra_kfs or None,
                    object_keyframes=obj_kfs_full or None,
                    sam_video=sam_vid,
                )

            stab_txt = f" · filtro {res['stab_seconds']:.1f} s (r={st.stabilize})" if st.stabilize > 0 else ""
            roi_txt = f" · {res['roi']}" if res.get("roi") else ""
            obj_txt = f" · {len(obj_kfs_full)} ogg" if len(obj_kfs_full) >= 2 else ""
            kf_txt = f" · {len(res['keyframes'])} KF" if len(res.get("keyframes") or ()) > 1 else ""
            item.status = "completata"
            item.output_path = str(res["output"])
            prev = prev_dir / Path(res["preview"]).name
            shutil.copy2(res["preview"], prev)
            item.preview_path = str(prev)
            last_prev = str(prev)
            if is_step1:
                old_track = Path(item.sam_path) if (item.sam_tracked and item.sam_path) else None
                item.sam_path = str(res["output"])
                item.sam_preview_path = str(prev)
                item.sam_tracked = track_only
                item.sam_dirty = False
                item.sam_track_sig = sam_sig
                if old_track is not None and old_track != Path(item.sam_path):
                    try:
                        old_track.unlink(missing_ok=True)
                    except OSError:
                        pass
                if item.id == s.active_id:
                    s.release_alpha_proxies("sam")
                item.drop_alpha_proxy("sam")
            else:
                item.refine_path = str(res["output"])
                item.refine_preview_path = str(prev)
                item.refine_export_sig = (engine, work, int(erode), int(dilate),
                                          CUR_REFINE_PARAMS[0].sig() if engine in _TRIMAP_ENGINES else ())
                item.refine_dirty = False
                if item.id == s.active_id:
                    s.release_alpha_proxies("refine")
                    s.refine_cache.clear()
                item.drop_alpha_proxy("refine")
            item.unfiltered_path = str(res["unfiltered"]) if res.get("unfiltered") else None
            item.mask_path = str(res["mask"]) if res.get("mask") else None
            item.png_dir = str(res["png_dir"]) if res.get("png_dir") else None
            item.detail = (f"{res['frames']} frame in {res['seconds']:.0f} s · modello {res['model_fps']:.1f} fps"
                           f"{roi_txt}{obj_txt}{kf_txt}{stab_txt} · VRAM picco {res['vram_gb']:.1f} GB · ProRes 422 HQ, bianco = soggetto")
            if track_only:
                item.status = "pronta"
                item.output_path = None
                item.detail = "Roto SAM tracciata (non ancora esportata) · " + item.detail
        except JobCancelled:
            item.status = "interrotta"
            item.detail = "fermato dall'utente"
            log(f"[ui] {prefix} -> interrotto dall'utente")
            yield _emit()
            break
        except Exception as e:  # noqa: BLE001
            log(f"[ui] errore su {item.name}:\n" + traceback.format_exc())
            item.status = "errore"
            item.detail = f"{type(e).__name__}: {e}"
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            if single:
                raise gr.Error(str(e)) from e
        finally:
            if not is_active and proxy is not None:
                proxy.release()
                if cleanup_proxy:
                    item.drop_proxy_file()

        yield _emit(show_result_view=(item.id == s.active_id and item.status == "completata"))

    progress(1.0, desc="Fatto")
    yield _emit(show_result_view=True)


def ui_run_sam(sid, prompt="person", thr=0.5, gap_px=0,
               mask_erode_px=None, mask_dilate_px=None, mask_smooth_px=None,
               keep_png=False, stabilize=0, custom_mask=None, out_dir="",
               progress=gr.Progress()):
    """Export Roto SAM: genera <nome>_sam.mov accanto al video (ROI auto + keyframe multipli) e sblocca Alpha rifinito."""
    yield from ui_run(
        "sam3", "native", 0, 0, 0, keep_png, custom_mask, out_dir, sid,
        stabilize=stabilize, export_unfiltered=False, skip_existing=False,
        prompt=prompt, thr=thr, gap_px=gap_px,
        mask_erode_px=mask_erode_px, mask_dilate_px=mask_dilate_px, mask_smooth_px=mask_smooth_px,
        progress=progress,
    )


def ui_track_sam(sid, prompt="person", thr=0.5, gap_px=0,
                 mask_erode_px=None, mask_dilate_px=None, mask_smooth_px=None,
                 progress=gr.Progress()):
    """Traccia Roto SAM: propaga la maschera SAM 3 su tutto il video in cache e sblocca Alpha rifinito,
    senza scrivere `_sam.mov` accanto al sorgente."""
    yield from ui_run(
        "sam3", "native", 0, 0, 0, False, None, "", sid,
        stabilize=0, export_unfiltered=False, skip_existing=False,
        prompt=prompt, thr=thr, gap_px=gap_px,
        mask_erode_px=mask_erode_px, mask_dilate_px=mask_dilate_px, mask_smooth_px=mask_smooth_px,
        track_only=True, progress=progress,
    )


def ui_run_refine(engine, work, warmup, erode, dilate, sid,
                  stabilize=1, prompt="person", thr=0.5, gap_px=0,
                  mask_erode_px=None, mask_dilate_px=None, mask_smooth_px=None,
                  keep_png=False, custom_mask=None, out_dir="",
                  progress=gr.Progress()):
    """Export Alpha rifinito: genera <nome>_mask.mov accanto al video. ViTMatte parte dalla Roto SAM (_sam.mov),
    MatAnyone-E dalla maschera del frame corrente."""
    yield from ui_run(
        engine, work, warmup, erode, dilate, keep_png, custom_mask, out_dir, sid,
        stabilize=stabilize, export_unfiltered=False, skip_existing=False,
        prompt=prompt, thr=thr, gap_px=gap_px,
        mask_erode_px=mask_erode_px, mask_dilate_px=mask_dilate_px, mask_smooth_px=mask_smooth_px,
        progress=progress,
    )


@_tracks_job
def ui_run_batch(prompt, thr, gap_px, engine, work, warmup, erode, dilate, stabilize, sid,
                 mask_erode_px=None, mask_dilate_px=None, mask_smooth_px=None,
                 out_dir="", progress=gr.Progress()):
    """Processa in sequenza la lista Batch in 04 // EXPORT usando automaticamente i parametri
    correnti di 02 // MASK (prompt, soglia, fessure) e 03 // REFINE (motore, risoluzione, anti-flicker, erode/dilate/warmup).
    Ogni video produce <nome>_mask.mov accanto al file originale senza toccare la clip aperta nel viewer."""
    if not sid or sid not in SESSIONS or not SESSIONS[sid].batch:
        raise gr.Error("Aggiungi prima uno o più video (o una cartella) al Batch in 04 // EXPORT.")
    s = SESSIONS[sid]
    eff_engine = _BATCH_CHAIN.get(engine, engine)
    eng = ENGINES[eff_engine]
    ok, why = eng.available()
    if not ok:
        raise gr.Error(why)
    if eng.needs_mask:
        ok_s, why_s = ENGINES["sam3"].available()
        if not ok_s:
            raise gr.Error(why_s)

    custom_out = (out_dir or "").strip().strip('"').strip("'")
    work_short = None if work == "native" else int(work)
    prompt_clean = (prompt or "person").strip() or "person"
    thr_val = float(thr if thr is not None else 0.5)
    gap_val = int(gap_px or 0)
    aux_default = Path(CFG["output_dir"])
    s.cancel_event.clear()

    items = list(s.batch)
    n_total = len(items)
    for it in items:
        it.status = "auto"
        it.detail = "in attesa"

    def _emit_batch(running: bool = False):
        run_upd, clr_upd = _batch_btn_updates(s)
        if running:
            run_upd = gr.update(value=f"Batch in corso ({n_total})…", variant="secondary", interactive=False)
            clr_upd = gr.update(interactive=False)
        return _batch_list_html(s), run_upd, clr_upd

    yield _emit_batch(running=True)

    for idx, item in enumerate(items):
        prefix = f"[Batch {idx + 1}/{n_total}] {item.name}"
        if s.cancel_event.is_set():
            item.status = "interrotta"
            item.detail = "non avviato (stop)"
            continue

        item.status = "in_corso"
        item.detail = "preparazione…"
        yield _emit_batch(running=True)

        item_out_dir = Path(custom_out) if custom_out else Path(item.info.path).parent
        item_aux_dir = None if custom_out else aux_default
        proxy: Proxy | None = None
        try:
            with GPU_LOCK:
                progress((idx + 0.02) / n_total, desc=f"{prefix} · preparo proxy…")
                proxy = _open_proxy(s, item)
                mask_full = None
                if eng.needs_mask:
                    progress((idx + 0.06) / n_total, desc=f"{prefix} · rilevo '{prompt_clean}' (SAM 3)…")
                    rgb0 = np.array(proxy.frames[0])
                    inst = SEG.detect((item.info.path, 0), rgb0, prompt_clean, thr_val)
                    if not inst:
                        raise VideoError(f"SAM 3 non ha trovato '{prompt_clean}' sul frame 0.")
                    shape_p = _mask_shape_proxy_for(
                        gap_val,
                        s.mask_erode_px if mask_erode_px is None else int(mask_erode_px),
                        s.mask_dilate_px if mask_dilate_px is None else int(mask_dilate_px),
                        s.mask_smooth_px if mask_smooth_px is None else int(mask_smooth_px),
                        item.info, proxy,
                    )
                    ed = MaskEditor((proxy.height, proxy.width), **shape_p)
                    ed.set_instances(copy.deepcopy(inst))
                    mask_full = upscale_mask(ed.final_mask(), item.info.width, item.info.height)
                LIVE_TRACKER.reset()
                if eff_engine not in _SAM_CHAIN:
                    SEG.offload()
                warn = _vram_warning(item.info, eff_engine, work)
                if warn:
                    log(f"[batch] {warn}")
                st = JobSettings(
                    engine=eff_engine, ref=0, work_short=work_short,
                    warmup=int(warmup), erode=int(erode), dilate=int(dilate),
                    keep_png=False, stabilize=int(stabilize), export_unfiltered=False,
                    refine_params=CUR_REFINE_PARAMS[0],
                )
                res = run_job(
                    item.info, proxy, mask_full, st, item_out_dir,
                    progress=lambda f, d, _i=idx, _p=prefix: progress((_i + f) / n_total, desc=f"{_p} · {d}"),
                    log=log, cancel=s.cancel_event.is_set, aux_dir=item_aux_dir,
                )

            item.status = "completata"
            item.output_path = str(res["output"])
            item.detail = f"{res['frames']}f · {res['seconds']:.0f}s ({res['model_fps']:.1f} fps)"
            # Se la clip del batch coincide con quella aperta nel viewer, aggiorna il puntatore Refine
            if s.active is not None and _norm_path(s.active.path) == _norm_path(item.path):
                s.active.refine_path = str(res["output"])
                s.release_alpha_proxies("refine")
                s.active.drop_alpha_proxy("refine")
        except JobCancelled:
            item.status = "interrotta"
            item.detail = "fermato dall'utente"
            log(f"[batch] {prefix} -> interrotto dall'utente")
            yield _emit_batch(running=True)
            break
        except Exception as e:  # noqa: BLE001
            log(f"[batch] errore su {item.name}:\n" + traceback.format_exc())
            item.status = "errore"
            item.detail = f"{type(e).__name__}: {e}"
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        finally:
            if proxy is not None:
                proxy.release()
            item.drop_proxy_file()

        yield _emit_batch(running=True)

    progress(1.0, desc="Batch completato")
    yield _emit_batch(running=False)


def ui_open_folder(sid=None):
    if sid and sid in SESSIONS:
        s = SESSIONS[sid]
        if s.active is not None:
            it = s.active
            p = Path(it.output_path).parent if it.output_path else Path(it.path).parent
        elif s.batch:
            done = [it for it in s.batch if it.output_path]
            it = done[-1] if done else s.batch[0]
            p = Path(it.output_path).parent if it.output_path else Path(it.path).parent
        else:
            p = Path(CFG["output_dir"])
    else:
        p = Path(CFG["output_dir"])
    p.mkdir(parents=True, exist_ok=True)
    os.startfile(str(p))  # noqa: S606 - app locale su Windows


# ---------------------------------------------------------------- impostazioni modelli
_SOURCE_LABEL = {
    "models_dir": "models",
    "config": "config.json",
    "comfyui": "ComfyUI",
    "hf_cache": "cache HF",
}


def _hf_status_html() -> str:
    links = (
        "<a href='https://huggingface.co/facebook/sam3' target='_blank' rel='noopener noreferrer'>accesso SAM 3</a>"
        " · "
        "<a href='https://huggingface.co/settings/tokens' target='_blank' rel='noopener noreferrer'>crea token Read</a>"
    )
    if hf_token_active():
        return (
            "<div class='hm-hf-row'>"
            "  <span class='hm-st-ok'>● TOKEN HF ATTIVO SU QUESTO PC</span>"
            f"  <span class='hm-hf-links'>{links}</span>"
            "</div>"
        )
    return (
        "<div class='hm-hf-row'>"
        "  <span class='hm-st-miss'>○ NESSUN TOKEN HF SALVATO</span>"
        f"  <span class='hm-hf-links'>{links}</span>"
        "</div>"
    )


def _model_row_html(st: ModelStatus) -> str:
    sp = st.spec
    badges: list[str] = []
    if sp.required:
        badges.append("<span class='hm-tag hm-tag-req'>OBBLIGATORIO</span>")
    if sp.gated:
        badges.append("<span class='hm-tag hm-tag-hf'>HF GATED</span>")
    else:
        badges.append("<span class='hm-tag hm-tag-pub'>PUBBLICO</span>")
    badges.append(f"<span class='hm-tag'>{_html.escape(sp.license_note)}</span>")

    if st.installed:
        src = _SOURCE_LABEL.get(st.source, st.source)
        state_html = f"<span class='hm-st-ok'>● PRONTO · {_html.escape(format_size(st.size_bytes))} · {_html.escape(src)}</span>"
        path_txt = str(st.path)
    else:
        state_html = f"<span class='hm-st-miss'>○ MANCANTE · {_html.escape(sp.size_hint)}</span>"
        path_txt = f"→ {st.target_path}"

    return (
        "<div class='hm-mcard'>"
        "  <div class='hm-mcard-top'>"
        f"    <div class='hm-mcard-name'><strong>{_html.escape(sp.name)}</strong> {''.join(badges)}</div>"
        f"    <div class='hm-mcard-st'>{state_html}</div>"
        "  </div>"
        "  <div class='hm-mcard-sub'>"
        f"    <span>{_html.escape(sp.role)}</span>"
        f"    <code title='{_html.escape(path_txt)}'>{_html.escape(path_txt)}</code>"
        "  </div>"
        "</div>"
    )


def _model_btn_update(st: ModelStatus):
    if st.installed:
        return gr.update(value="✓ Pronto", variant="secondary", interactive=False)
    return gr.update(value="Download", variant="primary", interactive=True)


def _settings_payload(msg: str = "", open_modal: bool | None = None, cur_engine: str = "vitmatte"):
    statuses = all_model_statuses()
    htmls = [_model_row_html(st) for st in statuses]
    btns = [_model_btn_update(st) for st in statuses]
    _, eng_note = ui_engine(cur_engine or "vitmatte")
    modal_upd = gr.update() if open_modal is None else gr.update(visible=bool(open_modal))
    if not msg:
        ready = sum(1 for st in statuses if st.installed)
        sam_ok = statuses[0].installed
        if sam_ok:
            msg = f"Modelli pronti: **{ready}/{len(statuses)}** · Cartella attiva: `{get_models_dir()}`"
        else:
            msg = (f"⚠️ **SAM 3 mancante** (obbligatorio per Step 1). Inserisci un token Hugging Face Read "
                   f"e premi **Download** su SAM 3 · Cartella attiva: `{get_models_dir()}`")
    return (modal_upd, str(get_models_dir()), _hf_status_html(), *htmls, *btns, msg, eng_note)


def ui_open_settings(cur_engine="vitmatte"):
    reload_config()
    return _settings_payload(open_modal=True, cur_engine=cur_engine)


def ui_close_settings():
    return gr.update(visible=False)


def ui_refresh_settings(cur_engine="vitmatte"):
    reload_config()
    return _settings_payload(open_modal=True, cur_engine=cur_engine)


# --- Aggiornamenti (release GitHub): notifica con note di rilascio e installazione con un clic ---

def _job_running() -> bool:
    """True se c'è un export o un batch in corso (non si chiude l'app a metà lavoro)."""
    with _JOBS_LOCK:
        if _JOBS_ACTIVE[0] > 0:
            return True
    for s in list(SESSIONS.values()):
        if any(getattr(it, "status", "") == "in_corso" for it in getattr(s, "batch", []) or []):
            return True
    return False


def _update_btn_update(rel=None):
    if rel is None:
        return gr.update(visible=False)
    return gr.update(visible=True, value=f"● v{rel.version} disponibile")


def _update_badge():
    rel = UPDATER.latest()
    return _update_btn_update(rel if rel is not None and rel.version != upd.skipped_version() else None)


def _update_info_html(rel) -> str:
    when = f"pubblicata il {_html.escape(rel.date_it)}" if rel.date_it else ""
    link = (f"<a href='{_html.escape(rel.html_url, quote=True)}' target='_blank' rel='noopener noreferrer'>"
            "pagina su GitHub</a>") if rel.html_url else ""
    tail = " · ".join(x for x in (when, link) if x)
    return (
        "<div class='hm-upd-info'>"
        f"<span class='hm-upd-ver'>INSTALLATA <b>v{_html.escape(upd.installed_version())}</b></span>"
        "<span class='hm-upd-arrow'>→</span>"
        f"<span class='hm-upd-ver hm-upd-new'>NUOVA <b>v{_html.escape(rel.version)}</b></span>"
        f"<span class='hm-upd-when'>{tail}</span>"
        "</div>"
    )


def _update_block_reason(rel) -> str:
    block = upd.install_block_reason()
    if not block and not rel.installable:
        block = ("Questa release non ha il pacchetto per l'aggiornamento automatico: "
                 "scaricala dalla pagina GitHub.")
    return block


def _update_payload(open_modal: bool | None = None, msg: str = ""):
    """[modale, pulsante in alto, intestazione, note, messaggio, pulsante Aggiorna]."""
    rel = UPDATER.latest()
    if rel is None:
        modal = gr.update() if open_modal is None else gr.update(visible=False)
        return (modal, _update_btn_update(None), gr.update(), gr.update(), gr.update(value=msg), gr.update())
    block = _update_block_reason(rel)
    note = msg or (f"⚠️ {block}" if block else
                   "MONOMATTE si chiude, installa la nuova versione e si riapre da solo in pochi secondi. "
                   "Modelli, impostazioni e file esportati restano dove sono.")
    modal = gr.update() if open_modal is None else gr.update(visible=bool(open_modal))
    return (modal, _update_badge(), _update_info_html(rel), UPDATER.notes_markdown(), note,
            gr.update(interactive=not block))


def _update_quiet():
    """Solo il pulsante in alto: non tocca una finestra già aperta (es. download in corso)."""
    return (gr.update(), _update_badge(), gr.update(), gr.update(), gr.update(), gr.update())


def _update_status_html() -> str:
    res = UPDATER.result
    if upd.is_dev_checkout():
        state = "<span class='hm-st-miss'>○ COPIA DI SVILUPPO (GIT)</span>"
    elif res is None:
        state = ("<span class='hm-st-miss'>○ CONTROLLO AUTOMATICO SPENTO</span>" if not upd.auto_check_enabled()
                 else "<span class='hm-st-miss'>○ CONTROLLO IN CORSO…</span>")
    elif res.latest is not None:
        state = f"<span class='hm-st-warn'>● v{_html.escape(res.latest.version)} DISPONIBILE</span>"
    elif res.error:
        state = f"<span class='hm-st-miss'>○ {_html.escape(res.error.upper())}</span>"
    else:
        state = "<span class='hm-st-ok'>● AGGIORNATO</span>"
    when = time.strftime("%d/%m %H:%M", time.localtime(res.checked_at)) if res and res.checked_at else "—"
    link = (f"<a href='{upd.REPO_URL}/releases' target='_blank' rel='noopener noreferrer'>"
            "tutte le versioni su GitHub</a>")
    return (
        "<div class='hm-hf-row'>"
        f"  <span class='hm-upd-cur'>INSTALLATA <b>v{_html.escape(upd.installed_version())}</b> · CONTROLLO {when}</span>"
        f"  {state}"
        f"  <span class='hm-hf-links'>{link}</span>"
        "</div>"
    )


def ui_update_on_load():
    """All'apertura della pagina: esito dell'ultimo aggiornamento e proposta della nuova versione."""
    lu = UPDATER.last_update
    if lu:
        UPDATER.last_update = None
        if lu.get("status") == "ok":
            gr.Info(f"MONOMATTE aggiornato a v{lu.get('to')}.")
        else:
            gr.Warning(str(lu.get("message") or "Aggiornamento non riuscito: resta la versione precedente."))
    UPDATER.wait_first(6.0)
    rel = UPDATER.should_prompt()
    if rel is not None:
        UPDATER.mark_prompted(rel.version)
        log(f"[update] propongo MONOMATTE v{rel.version}")
        return _update_payload(open_modal=True)
    return _update_quiet()


def ui_update_tick():
    rel = UPDATER.should_prompt()
    if rel is not None:
        UPDATER.mark_prompted(rel.version)
        return _update_payload(open_modal=True)
    return _update_quiet()


def ui_update_open():
    return _update_payload(open_modal=True)


def ui_update_later():
    rel = UPDATER.latest()
    if rel is not None:
        UPDATER.dismiss(rel.version)
    return gr.update(visible=False)


def ui_update_skip():
    rel = UPDATER.latest()
    if rel is not None:
        upd.set_skipped_version(rel.version)
        log(f"[update] v{rel.version} saltata: non verrà più proposta")
    return gr.update(visible=False), gr.update(visible=False), _update_status_html()


def _shutdown_for_update(delay: float = 1.5) -> None:
    """Chiude MONOMATTE dopo aver mostrato l'ultimo messaggio; lo script di installazione aspetta la chiusura."""
    def _go():
        time.sleep(delay)
        UPDATER.stop()
        w = WINDOW
        if w is not None:
            try:
                w.destroy()
            except Exception as e:  # noqa: BLE001
                log(f"[update] chiusura finestra non riuscita: {e}")
            time.sleep(20)                       # rete di sicurezza se qualcosa tiene vivo il processo
        log("[update] chiudo il processo per completare l'aggiornamento")
        os._exit(0)
    threading.Thread(target=_go, name="monomatte-update-exit", daemon=True).start()


def ui_update_install():
    """Scarica e verifica la nuova versione, avvia l'installazione e chiude l'app (si riapre da sola)."""
    def out(msg: str, busy: bool):
        return (gr.update(value=msg), gr.update(interactive=not busy), gr.update(interactive=not busy),
                gr.update(interactive=not busy))

    rel = UPDATER.latest()
    if rel is None:
        yield out("Nessun aggiornamento disponibile.", False)
        return
    block = _update_block_reason(rel)
    if block:
        yield out(f"⚠️ {block}", False)
        return
    if _job_running():
        yield out("⏳ C'è un export in corso: aspetta che finisca (o premi **Stop**) e riprova.", False)
        return
    state = {"done": 0, "total": rel.zip_size, "staging": None, "error": ""}

    def _work():
        try:
            state["staging"] = upd.download_and_stage(
                rel, progress=lambda d, t: state.update(done=d, total=t or state["total"]))
        except upd.UpdateError as e:
            state["error"] = str(e)
        except Exception as e:  # noqa: BLE001
            state["error"] = f"errore inatteso ({e.__class__.__name__}: {e})"

    log(f"[update] scarico MONOMATTE v{rel.version}")
    th = threading.Thread(target=_work, name="monomatte-update-download", daemon=True)
    th.start()
    while th.is_alive():
        pct = int(100 * state["done"] / state["total"]) if state["total"] else 0
        yield out(f"⬇ Scarico v{rel.version}… {pct}%", True)
        th.join(0.3)
    if state["error"]:
        log(f"[update] aggiornamento annullato: {state['error']}")
        yield out(f"❌ {state['error']}", False)
        return
    if _job_running():
        yield out("⏳ È partito un export durante il download: riprova quando ha finito.", False)
        return
    try:
        upd.launch_apply(state["staging"], rel.version)
    except (upd.UpdateError, OSError) as e:
        log(f"[update] avvio installazione non riuscito: {e}")
        yield out(f"❌ Non riesco ad avviare l'installazione: {e}", False)
        return
    log(f"[update] v{rel.version} scaricata e verificata: chiudo MONOMATTE per installarla")
    yield out(f"✅ v{rel.version} scaricata e verificata. MONOMATTE si chiude, installa la nuova versione "
              "e si riapre da solo…", True)
    _shutdown_for_update()


def ui_update_check_now():
    """Pulsante «Controlla ora» in Impostazioni: se c'è una nuova versione apre la finestra dell'aggiornamento."""
    res = UPDATER.check_now()
    rel = UPDATER.latest()
    if rel is not None:
        UPDATER.mark_prompted(rel.version)
        return (_update_status_html(), gr.update(visible=False), *_update_payload(open_modal=True))
    if res.ok:
        gr.Info(f"MONOMATTE v{upd.installed_version()} è aggiornato.")
    else:
        gr.Warning(res.error)
    return (_update_status_html(), gr.update(), *_update_quiet())


def ui_update_auto(enabled):
    upd.set_auto_check(bool(enabled))
    log(f"[update] controllo automatico {'acceso' if enabled else 'spento'}")
    if enabled and UPDATER.result is None:
        threading.Thread(target=UPDATER.check_now, name="monomatte-update-check-once", daemon=True).start()
    return _update_status_html()


def ui_browse_models_dir():
    return ui_browse_dir()


def ui_save_models_dir(dir_text, cur_engine="vitmatte"):
    ok, msg, _ = set_models_dir(dir_text)
    prefix = "✅ " if ok else "❌ "
    log(f"[settings] models_dir: {msg}")
    return _settings_payload(msg=prefix + msg, open_modal=True, cur_engine=cur_engine)


def ui_reset_models_dir(cur_engine="vitmatte"):
    ok, msg, _ = set_models_dir("")
    prefix = "✅ " if ok else "❌ "
    log(f"[settings] models_dir reset: {msg}")
    return _settings_payload(msg=prefix + msg, open_modal=True, cur_engine=cur_engine)


def ui_save_hf_token(token, cur_engine="vitmatte"):
    ok, msg = save_hf_token(token)
    prefix = "✅ " if ok else "❌ "
    log(f"[settings] hf_token: {'ok' if ok else 'errore'}")
    return ("", *_settings_payload(msg=prefix + msg, open_modal=True, cur_engine=cur_engine))


def ui_clear_hf_token(cur_engine="vitmatte"):
    ok, msg = clear_hf_token()
    prefix = "✅ " if ok else "❌ "
    log("[settings] hf_token rimosso")
    return ("", *_settings_payload(msg=prefix + msg, open_modal=True, cur_engine=cur_engine))


def ui_download_model(model_id: str, token: str = "", cur_engine: str = "vitmatte", progress=gr.Progress()):
    spec_name = next((m.name for m in MODEL_SPECS if m.id == model_id), model_id)
    log(f"[settings] avvio download {model_id} in {get_models_dir()}")
    try:
        st = download_model(
            model_id,
            token=token,
            progress=lambda f, d: progress(f, desc=d),
        )
        msg = f"✅ **{spec_name}** scaricato ({format_size(st.size_bytes)}) in `{st.path}`."
        log(f"[settings] download {model_id} completato: {st.path}")
    except Exception as e:  # noqa: BLE001
        msg = f"❌ **{spec_name}:** {e}"
        log(f"[settings] download {model_id} fallito: {e}")
    return _settings_payload(msg=msg, open_modal=True, cur_engine=cur_engine)


# --- Prima apertura: scelta dei modelli da scaricare (l'installazione non ne scarica nessuno) ---

_WELCOME_DESC = {
    "sam3": "maschera e tracking · obbligatorio · serve il token Hugging Face",
    "vitmatte": "bordi di oggetti, prodotti e capelli corti · consigliato",
    "matanyone_e": "attori e capelli in movimento · licenza non commerciale",
}
_WELCOME_DEFAULT = ("sam3", "vitmatte")
_WELCOME_OUTS = 7


def _size_mb(hint: str) -> float:
    m = re.search(r"([\d,]+)\s*(GB|MB)", hint or "")
    if not m:
        return 0.0
    v = float(m.group(1).replace(",", "."))
    return v * 1024 if m.group(2) == "GB" else v


def _fmt_mb(mb: float) -> str:
    return f"{mb / 1024:.1f} GB".replace(".", ",") if mb >= 1024 else f"{int(round(mb))} MB"


def _free_bytes(p: Path):
    q = Path(p)
    while not q.exists():
        if q.parent == q:
            return None
        q = q.parent
    try:
        return shutil.disk_usage(q).free
    except OSError:
        return None


def _welcome_choices() -> list:
    return [(f"{st.spec.name} · {st.spec.size_hint} — {_WELCOME_DESC.get(st.spec.id, st.spec.role)}", st.spec.id)
            for st in all_model_statuses() if not st.installed]


def _welcome_info_html(selected=None) -> str:
    statuses = all_model_statuses()
    missing = {st.spec.id for st in statuses if not st.installed}
    total = sum(_size_mb(SPECS_BY_ID[s].size_hint) for s in (selected or []) if s in missing)
    free = _free_bytes(get_models_dir())
    have = [st.spec.name for st in statuses if st.installed]
    parts = [f"DA SCARICARE <b>~{_html.escape(_fmt_mb(total))}</b>"]
    if free is not None:
        low = free < total * 1024 * 1024 * 1.1
        cls = "hm-st-miss" if low else "hm-upd-cur"
        parts.append(f"<span class='{cls}'>LIBERI {_html.escape(format_size(free))}"
                     f"{' · SPAZIO INSUFFICIENTE' if low else ''}</span>")
    if have:
        parts.append("GIÀ PRESENTI: " + _html.escape(", ".join(have)))
    return "<div class='hm-hf-row hm-welcome-info'>" + "".join(f"<span>{x}</span>" for x in parts) + "</div>"


def _welcome_payload(open_modal, msg: str = "", selected=None):
    """[finestra, cartella, stato token, modelli, riepilogo, messaggio, pulsante ⚙]."""
    choices = _welcome_choices()
    ids = [c[1] for c in choices]
    value = [i for i in ids if i in _WELCOME_DEFAULT] if selected is None else [i for i in selected if i in ids]
    sam_ok = model_status("sam3").installed
    modal = gr.update() if open_modal is None else gr.update(visible=bool(open_modal))
    return (modal, str(get_models_dir()), _hf_status_html(), gr.update(choices=choices, value=value),
            _welcome_info_html(value), msg, gr.update(elem_classes=[] if sam_ok else ["hm-needs-sam"]))


def ui_welcome_on_load():
    """Alla prima apertura senza SAM 3 (e finché manca): finestra per scegliere i modelli da scaricare."""
    if os.environ.get("MONOMATTE_NO_WELCOME") == "1" or model_status("sam3").installed:
        return tuple(gr.update() for _ in range(_WELCOME_OUTS))
    log("[welcome] SAM 3 mancante: propongo la scelta dei modelli")
    return _welcome_payload(True)


def ui_welcome_select(selected):
    return _welcome_info_html(selected)


def ui_welcome_dir(dir_text, selected):
    ok, msg, _ = set_models_dir(dir_text)
    log(f"[welcome] models_dir: {msg}")
    if ok and model_status("sam3").installed:
        msg += " SAM 3 è già in questa cartella."
    return _welcome_payload(True, ("✅ " if ok else "❌ ") + msg, selected)


def ui_welcome_later():
    log("[welcome] scelta dei modelli rimandata")
    return gr.update(visible=False)


def ui_welcome_download(selected, token, progress=gr.Progress()):
    """Scarica i modelli spuntati, prima i più piccoli. Con SAM 3 pronto e nessun errore la finestra si chiude."""
    ids = [s for s in (selected or []) if s in SPECS_BY_ID and not model_status(s).installed]
    if not ids:
        return _welcome_payload(True, "Spunta almeno un modello da scaricare, oppure premi **Più tardi**.", selected)
    notes: list[str] = []
    tok = (token or "").strip()
    if tok:
        ok, m = save_hf_token(tok)
        log(f"[welcome] hf_token: {'ok' if ok else 'errore'}")
        if not ok:
            notes.append(f"❌ **Token:** {m}")
    order = sorted(ids, key=lambda i: _size_mb(SPECS_BY_ID[i].size_hint))
    n = len(order)
    for k, mid in enumerate(order):
        name = SPECS_BY_ID[mid].name
        log(f"[welcome] download {mid} in {get_models_dir()}")
        try:
            st = download_model(mid, token=tok,
                                progress=lambda f, d, k=k: progress((k + f) / n, desc=f"{k + 1}/{n} · {d}"))
            notes.append(f"✅ **{name}** pronto ({format_size(st.size_bytes)})")
            log(f"[welcome] download {mid} completato: {st.path}")
        except Exception as e:  # noqa: BLE001
            notes.append(f"❌ **{name}:** {e}")
            log(f"[welcome] download {mid} fallito: {e}")
    if model_status("sam3").installed and not any(x.startswith("❌") for x in notes):
        gr.Info("Modelli pronti: puoi iniziare.")
        return _welcome_payload(False, "", None)
    return _welcome_payload(True, "\n\n".join(notes), selected)


# ---------------------------------------------------------------- tema e layout
DARK_HEAD = "<style>:root{color-scheme:dark;}</style>"

VIEWER_ZOOM_JS = """
(() => {
    document.documentElement.classList.add('dark');
    if (document.body) document.body.classList.add('dark');
    if (window.__hmZoomInit) return;
    window.__hmZoomInit = true;

    // Layout fisso: il workspace occupa esattamente l'altezza residua della finestra,
    // il viewer prende ciò che resta dopo barra viste, transport e slider.
    (function fitLayout() {
        const rootStyle = document.documentElement.style;
        let raf = 0;
        function measure() {
            raf = 0;
            const ws = document.getElementById('hm-workspace');
            if (!ws) return;
            // spazio fisso sotto il workspace (padding/margini degli antenati Gradio + fratelli successivi in flusso)
            let trailing = 0;
            for (let el = ws; el && el !== document.documentElement; el = el.parentElement) {
                const cs = getComputedStyle(el);
                trailing += (parseFloat(cs.marginBottom) || 0);
                const par = el.parentElement;
                if (par) {
                    const ps = getComputedStyle(par);
                    trailing += (parseFloat(ps.paddingBottom) || 0) + (parseFloat(ps.borderBottomWidth) || 0);
                    const column = ps.display.indexOf('flex') >= 0 ? ps.flexDirection.indexOf('column') === 0 : true;
                    for (let sib = el.nextElementSibling; sib && column; sib = sib.nextElementSibling) {
                        const ss = getComputedStyle(sib);
                        if (ss.display === 'none' || ss.position === 'fixed' || ss.position === 'absolute') continue;
                        trailing += sib.getBoundingClientRect().height + (parseFloat(ss.marginTop) || 0) + (parseFloat(ss.marginBottom) || 0);
                        if (ps.display.indexOf('flex') >= 0) trailing += parseFloat(ps.rowGap) || 0;
                    }
                }
            }
            const r = ws.getBoundingClientRect();
            const h = Math.max(520, Math.floor(window.innerHeight - (r.top + window.scrollY) - trailing));
            if (Math.abs(h - r.height) >= 1) rootStyle.setProperty('--hm-ws-h', h + 'px');
            const stage = document.getElementById('hm-viewer-stage');
            if (stage && stage.clientHeight > 0) rootStyle.setProperty('--hm-view-h', stage.clientHeight + 'px');
        }
        function schedule() { if (!raf) raf = requestAnimationFrame(measure); }
        window.addEventListener('resize', schedule);
        function bind() {
            const ws = document.getElementById('hm-workspace');
            const stage = document.getElementById('hm-viewer-stage');
            if (!ws || !stage) { setTimeout(bind, 150); return; }
            if (typeof ResizeObserver !== 'undefined') {
                const ro = new ResizeObserver(schedule);
                ro.observe(stage);
                const top = document.getElementById('hm-topbar');
                if (top) ro.observe(top);
            }
            schedule();
        }
        bind();
    })();

    const zoomStates = (window.__hmZoomStates = window.__hmZoomStates || {});

    function attachViewer(rootId, mediaSel) {
        const root = document.getElementById(rootId);
        if (!root || root.dataset.hmZoom) return !!root;
        root.dataset.hmZoom = '1';

        const st = zoomStates[rootId] || (zoomStates[rootId] = {
            z: 1, tx: 0, ty: 0,
            panning: false, moved: false, justPanned: false,
            sx: 0, sy: 0, stx: 0, sty: 0,
            lastMid: 0, lastDim: '', hovered: false,
            winBound: false, root: null, apply: null, reset: null, getMedia: null, clampPan: null
        });
        st.root = root;
        st.panning = false;

        const hud = document.createElement('div');
        hud.className = 'hm-zoom-hud';
        hud.innerHTML = '<span class="hm-zoom-pct">100%</span>' +
            '<button type="button" class="hm-zoom-reset" title="Ripristina vista (F o doppio click centrale)">Reset</button>';
        root.appendChild(hud);
        const pctEl = hud.querySelector('.hm-zoom-pct');
        const resetBtn = hud.querySelector('.hm-zoom-reset');

        const SVG_NS = 'http://www.w3.org/2000/svg';
        let vecSvg = null, vecContours = null, vecMarkers = null, emptyEl = null;

        if (mediaSel === 'img') {
            vecSvg = document.createElementNS(SVG_NS, 'svg');
            vecSvg.setAttribute('class', 'hm-vec-overlay');
            vecSvg.setAttribute('aria-hidden', 'true');
            vecContours = document.createElementNS(SVG_NS, 'g');
            vecContours.setAttribute('class', 'hm-vec-contours');
            vecMarkers = document.createElementNS(SVG_NS, 'g');
            vecMarkers.setAttribute('class', 'hm-vec-markers');
            vecSvg.appendChild(vecContours);
            vecSvg.appendChild(vecMarkers);
            root.appendChild(vecSvg);

            emptyEl = document.createElement('div');
            emptyEl.className = 'hm-empty-state';
            emptyEl.innerHTML =
                '<div class="hm-empty-card" role="button" tabindex="0" aria-label="DRAG and DROP to START - clicca per scegliere un video">' +
                '  <span class="hm-ec hm-ec-tl"></span><span class="hm-ec hm-ec-tr"></span>' +
                '  <span class="hm-ec hm-ec-bl"></span><span class="hm-ec hm-ec-br"></span>' +
                '  <div class="hm-empty-title">DRAG and DROP to START</div>' +
                '  <div class="hm-empty-plus" aria-hidden="true">' +
                '    <svg viewBox="0 0 80 80" width="84" height="84" fill="none">' +
                '      <path d="M40 12V68M12 40H68" stroke="currentColor" stroke-width="4" stroke-linecap="square" />' +
                '    </svg>' +
                '  </div>' +
                '</div>';
            root.appendChild(emptyEl);

            const card = emptyEl.querySelector('.hm-empty-card');
            function triggerPick(btnId) {
                const b = document.querySelector('#' + btnId + ' button, button#' + btnId);
                if (b) b.click();
            }
            if (card) {
                card.addEventListener('click', function(e) {
                    e.preventDefault();
                    e.stopPropagation();
                    triggerPick('hm-empty-pick-btn');
                });
                card.addEventListener('keydown', function(e) {
                    if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        e.stopPropagation();
                        triggerPick('hm-empty-pick-btn');
                    }
                });
            }
        }

        function readOverlayData() {
            const host = document.getElementById('hm-overlay-data');
            if (!host) return { raw: '', data: null };
            const payload = host.querySelector('.hm-ov-payload');
            const raw = (payload ? payload.textContent : host.textContent || '').trim();
            if (!raw || raw[0] !== '{') return { raw: '', data: null };
            try {
                return { raw: raw, data: JSON.parse(raw) };
            } catch (_) {
                return { raw: '', data: null };
            }
        }

        function svgEl(tag, attrs) {
            const el = document.createElementNS(SVG_NS, tag);
            for (const k in attrs) el.setAttribute(k, String(attrs[k]));
            return el;
        }

        function rebuildOverlay(data, raw) {
            if (!vecSvg || !vecContours || !vecMarkers) return;
            vecSvg.dataset.hmBuiltRaw = raw;
            vecContours.textContent = '';
            vecMarkers.textContent = '';
            const insts = Array.isArray(data.instances) ? data.instances : [];
            for (let k = 0; k < insts.length; k++) {
                const inst = insts[k];
                const cnts = Array.isArray(inst.contours) ? inst.contours : [];
                let d = '';
                for (let c = 0; c < cnts.length; c++) {
                    const poly = cnts[c];
                    if (!poly || poly.length < 3) continue;
                    d += 'M' + poly[0][0] + ',' + poly[0][1];
                    for (let i = 1; i < poly.length; i++) {
                        d += 'L' + poly[i][0] + ',' + poly[i][1];
                    }
                    d += 'Z';
                }
                if (d) {
                    vecContours.appendChild(svgEl('path', {
                        'd': d,
                        'fill': 'none',
                        'stroke': 'rgba(0,0,0,0.72)',
                        'stroke-width': inst.selected ? '3.4' : '2.2',
                        'stroke-linejoin': 'round',
                        'stroke-linecap': 'round',
                        'vector-effect': 'non-scaling-stroke',
                        'class': 'hm-vec-halo'
                    }));
                    vecContours.appendChild(svgEl('path', {
                        'd': d,
                        'fill': 'none',
                        'stroke': inst.color || '#ff6347',
                        'stroke-opacity': inst.selected ? '0.98' : '0.82',
                        'stroke-width': inst.selected ? '1.8' : '1.25',
                        'stroke-linejoin': 'round',
                        'stroke-linecap': 'round',
                        'vector-effect': 'non-scaling-stroke',
                        'class': 'hm-vec-contour',
                        'data-inst': inst.n
                    }));
                }
                const bg = svgEl('g', {
                    'class': 'hm-vec-badge',
                    'data-bx': inst.bx,
                    'data-by': inst.by,
                    'data-idx': typeof inst.idx === 'number' ? inst.idx : k,
                    'data-inst': inst.n,
                    'data-selected': inst.selected ? '1' : '0'
                });
                if (inst.n === data.point_target) {
                    bg.appendChild(svgEl('circle', {
                        'r': '14', 'cx': '0', 'cy': '0', 'fill': 'none',
                        'stroke': '#fff', 'stroke-width': '2.5', 'class': 'hm-target-ring'
                    }));
                }
                bg.appendChild(svgEl('circle', {
                    'r': '10.5', 'cx': '0', 'cy': '0',
                    'fill': inst.selected ? (inst.color || '#ff6347') : '#252831',
                    'stroke': '#000000',
                    'stroke-width': '2'
                }));
                bg.appendChild(svgEl('circle', {
                    'r': '10.5', 'cx': '0', 'cy': '0',
                    'fill': 'none',
                    'stroke': inst.selected ? 'rgba(255,255,255,0.45)' : '#8d93a5',
                    'stroke-width': '1'
                }));
                const txt = svgEl('text', {
                    'x': '0', 'y': '0.5',
                    'text-anchor': 'middle',
                    'dominant-baseline': 'central',
                    'fill': inst.selected ? '#000000' : '#f0f3fa',
                    'font-family': 'Cascadia Mono, Consolas, ui-monospace, monospace',
                    'font-size': '11',
                    'font-weight': '800'
                });
                txt.textContent = String(inst.n);
                bg.appendChild(txt);
                vecMarkers.appendChild(bg);
            }
            const pts = Array.isArray(data.points) ? data.points : [];
            for (let p = 0; p < pts.length; p++) {
                const pt = pts[p];
                const isAdd = pt.lab === 1;
                const pg = svgEl('g', {
                    'class': 'hm-vec-pin',
                    'data-bx': pt.x,
                    'data-by': pt.y,
                    'data-lab': pt.lab,
                    'data-inst': typeof pt.inst === 'number' ? pt.inst : 0,
                    'data-pt': typeof pt.pt === 'number' ? pt.pt : p
                });
                pg.appendChild(svgEl('circle', {
                    'r': '6.5', 'cx': '0', 'cy': '0',
                    'fill': isAdd ? '#28dc46' : '#eb3232',
                    'stroke': '#ffffff',
                    'stroke-width': '1.8'
                }));
                pg.appendChild(svgEl('line', {
                    'x1': '-3.2', 'y1': '0', 'x2': '3.2', 'y2': '0',
                    'stroke': '#ffffff', 'stroke-width': '1.8', 'stroke-linecap': 'round'
                }));
                if (isAdd) {
                    pg.appendChild(svgEl('line', {
                        'x1': '0', 'y1': '-3.2', 'x2': '0', 'y2': '3.2',
                        'stroke': '#ffffff', 'stroke-width': '1.8', 'stroke-linecap': 'round'
                    }));
                }
                vecMarkers.appendChild(pg);
            }
        }

        function positionOverlay(media) {
            if (!vecSvg) return;
            const parsed = readOverlayData();
            const data = parsed.data;
            const lock = document.getElementById('hm-point-target');
            if (lock) {
                const oid = data && data.point_target;
                const text = oid ? 'Punti su ' + oid + ' ×' : 'Clic destro sul numero per fissare i punti';
                if (lock.textContent !== text) lock.textContent = text;
                if (lock.disabled !== !oid) lock.disabled = !oid;
                lock.onclick = oid ? () => dispatchViewerAction({op: 'target', oid: 0}) : null;
            }
            if (!media || !media.complete || media.naturalWidth < 2 || media.naturalHeight < 2 || !data || !data.w || !data.h) {
                vecSvg.style.display = 'none';
                return;
            }
            if (Math.abs(media.naturalWidth - data.w) > 2 || Math.abs(media.naturalHeight - data.h) > 2) {
                vecSvg.style.display = 'none';
                return;
            }
            if (vecSvg.dataset.hmBuiltRaw !== parsed.raw) {
                rebuildOverlay(data, parsed.raw);
            }
            const rootRect = root.getBoundingClientRect();
            const ox = rootRect.left + (root.clientLeft || 0);
            const oy = rootRect.top + (root.clientTop || 0);
            const ow = root.clientWidth || rootRect.width;
            const oh = root.clientHeight || rootRect.height;
            const r = media.getBoundingClientRect();
            if (ow < 2 || oh < 2 || r.width < 2 || r.height < 2) {
                vecSvg.style.display = 'none';
                return;
            }
            const nw = media.naturalWidth, nh = media.naturalHeight;
            const sx = nw / r.width, sy = nh / r.height;
            let imgLeft, imgTop, imgW, imgH;
            if (sx > sy) {
                imgW = r.width;
                imgH = nh / sx;
                imgLeft = r.left - ox;
                imgTop = (r.top - oy) + (r.height - imgH) / 2;
            } else {
                imgH = r.height;
                imgW = nw / sy;
                imgLeft = (r.left - ox) + (r.width - imgW) / 2;
                imgTop = r.top - oy;
            }
            const scaleX = imgW / data.w;
            const scaleY = imgH / data.h;
            vecSvg.setAttribute('viewBox', '0 0 ' + ow.toFixed(1) + ' ' + oh.toFixed(1));
            vecContours.setAttribute(
                'transform',
                'translate(' + imgLeft.toFixed(2) + ',' + imgTop.toFixed(2) + ') scale(' + scaleX.toFixed(5) + ',' + scaleY.toFixed(5) + ')'
            );
            const nodes = vecMarkers.children;
            for (let i = 0; i < nodes.length; i++) {
                const g = nodes[i];
                const bx = parseFloat(g.getAttribute('data-bx') || '0');
                const by = parseFloat(g.getAttribute('data-by') || '0');
                const vx = imgLeft + bx * scaleX;
                const vy = imgTop + by * scaleY;
                g.setAttribute('transform', 'translate(' + vx.toFixed(2) + ',' + vy.toFixed(2) + ')');
            }
            vecSvg.style.display = 'block';
        }

        function getMedia() { return st.root ? st.root.querySelector(mediaSel) : null; }

        function reset() {
            st.z = 1; st.tx = 0; st.ty = 0; st.panning = false;
            apply();
        }

        function clampPan(media) {
            if (!media || !st.root || st.z <= 1.005) { st.tx = 0; st.ty = 0; return; }
            const box = st.root.getBoundingClientRect();
            const cur = media.getBoundingClientRect();
            const margin = 72;
            const prevTx = parseFloat(media.dataset.hmTx || '0');
            const prevTy = parseFloat(media.dataset.hmTy || '0');
            const prevZ = parseFloat(media.dataset.hmZ || '1');
            const baseW = cur.width / prevZ;
            const baseH = cur.height / prevZ;
            const baseLeft = cur.left - prevTx;
            const baseTop = cur.top - prevTy;
            const left = baseLeft + st.tx;
            const top = baseTop + st.ty;
            const right = left + baseW * st.z;
            const bottom = top + baseH * st.z;
            if (right < box.left + margin) st.tx += (box.left + margin - right);
            if (left > box.right - margin) st.tx -= (left - (box.right - margin));
            if (bottom < box.top + margin) st.ty += (box.top + margin - bottom);
            if (top > box.bottom - margin) st.ty -= (top - (box.bottom - margin));
        }

        function apply() {
            const media = getMedia();
            const hasMedia = !!(media && (mediaSel !== 'img' || (media.getAttribute('src') || '').length > 0));
            if (emptyEl) emptyEl.style.display = hasMedia ? 'none' : 'flex';
            if (!hasMedia) {
                hud.style.display = 'none';
                if (vecSvg) vecSvg.style.display = 'none';
                root.classList.remove('hm-panning', 'hm-zoomed');
                return;
            }
            const dim = mediaSel === 'img'
                ? (media.naturalWidth + 'x' + media.naturalHeight)
                : (media.videoWidth + 'x' + media.videoHeight);
            if (dim !== '0x0') {
                if (st.lastDim && st.lastDim !== dim) { st.z = 1; st.tx = 0; st.ty = 0; }
                st.lastDim = dim;
            }
            media.style.transformOrigin = '0 0';
            if (st.z > 1.005) {
                media.style.transform = 'translate(' + st.tx.toFixed(2) + 'px,' + st.ty.toFixed(2) + 'px) scale(' + st.z.toFixed(4) + ')';
                media.dataset.hmTx = String(st.tx);
                media.dataset.hmTy = String(st.ty);
                media.dataset.hmZ = String(st.z);
                const txt = Math.round(st.z * 100) + '%';
                if (pctEl.textContent !== txt) pctEl.textContent = txt;
                if (hud.style.display !== 'flex') hud.style.display = 'flex';
                root.classList.add('hm-zoomed');
            } else {
                media.style.transform = '';
                media.dataset.hmTx = '0';
                media.dataset.hmTy = '0';
                media.dataset.hmZ = '1';
                if (hud.style.display !== 'none') hud.style.display = 'none';
                root.classList.remove('hm-zoomed');
            }
            root.classList.toggle('hm-panning', st.panning);
            positionOverlay(media);
        }

        st.apply = apply;
        st.reset = reset;
        st.getMedia = getMedia;
        st.clampPan = clampPan;

        resetBtn.addEventListener('mousedown', function(e) { e.stopPropagation(); e.preventDefault(); });
        resetBtn.addEventListener('click', function(e) { e.stopPropagation(); e.preventDefault(); reset(); });

        root.addEventListener('mouseenter', function() { st.hovered = true; });
        root.addEventListener('mouseleave', function() { st.hovered = false; });

        root.addEventListener('wheel', function(e) {
            if (e.target && e.target.closest('.controls, .hm-zoom-hud, .hm-empty-state')) return;
            const media = getMedia();
            if (!media) return;
            const rect = media.getBoundingClientRect();
            if (rect.width < 2 || rect.height < 2) return;
            e.preventDefault();
            const dy = Math.max(-180, Math.min(180, e.deltaY));
            const factor = Math.pow(1.002, -dy);
            const nz = Math.max(1, Math.min(12, st.z * factor));
            if (nz <= 1.02) { reset(); return; }
            const dx = e.clientX - rect.left;
            const offY = e.clientY - rect.top;
            st.tx = st.tx + dx * (1 - nz / st.z);
            st.ty = st.ty + offY * (1 - nz / st.z);
            st.z = nz;
            clampPan(media);
            apply();
        }, { passive: false });

        let clickDown = null;
        let hoveredMarker = null;
        let actionSeq = 0;

        function hitTestMarker(clientX, clientY) {
            if (!vecSvg || !vecMarkers || getComputedStyle(vecSvg).display === 'none') return null;
            const pins = vecMarkers.querySelectorAll('.hm-vec-pin');
            for (let i = pins.length - 1; i >= 0; i--) {
                const el = pins[i];
                const r = el.getBoundingClientRect();
                const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                if (Math.hypot(clientX - cx, clientY - cy) <= 11) {
                    return {
                        op: 'del_pt',
                        inst: parseInt(el.getAttribute('data-inst') || '0', 10),
                        pt: parseInt(el.getAttribute('data-pt') || '0', 10),
                        el: el
                    };
                }
            }
            const badges = vecMarkers.querySelectorAll('.hm-vec-badge');
            for (let i = badges.length - 1; i >= 0; i--) {
                const el = badges[i];
                const r = el.getBoundingClientRect();
                const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                if (Math.hypot(clientX - cx, clientY - cy) <= 13) {
                    return {
                        op: 'toggle_inst',
                        oid: Number(el.dataset.inst),
                        inst: parseInt(el.getAttribute('data-idx') || '0', 10),
                        el: el
                    };
                }
            }
            return null;
        }

        function setHoveredMarker(el) {
            if (hoveredMarker === el) return;
            if (hoveredMarker) hoveredMarker.classList.remove('hm-hovered');
            hoveredMarker = el;
            if (hoveredMarker) hoveredMarker.classList.add('hm-hovered');
            root.classList.toggle('hm-hover-marker', !!hoveredMarker);
        }

        function clientToImagePixel(media, clientX, clientY) {
            if (!media || !media.naturalWidth || !media.naturalHeight) return null;
            const r = media.getBoundingClientRect();
            if (r.width < 2 || r.height < 2) return null;
            const nw = media.naturalWidth, nh = media.naturalHeight;
            const sx = nw / r.width, sy = nh / r.height;
            let px, py;
            if (sx > sy) {
                const b = nh / sx, n = (r.height - b) / 2;
                px = Math.round((clientX - r.left) * sx);
                py = Math.round((clientY - r.top - n) * sx);
            } else {
                const b = nw / sy, n = (r.width - b) / 2;
                px = Math.round((clientX - r.left - n) * sy);
                py = Math.round((clientY - r.top) * sy);
            }
            if (px < 0 || py < 0 || px >= nw || py >= nh) return null;
            return { x: px, y: py };
        }

        function dispatchViewerAction(payload) {
            const box = document.getElementById('hm-action-box');
            const btn = document.querySelector('#hm-action-btn button, button#hm-action-btn');
            const inp = box && box.querySelector('input, textarea');
            if (!inp || !btn) return false;
            payload.seq = ++actionSeq;
            if (Array.isArray(window.__hmActionLog)) window.__hmActionLog.push(payload);
            const raw = JSON.stringify(payload);
            const proto = Object.getPrototypeOf(inp);
            const desc = Object.getOwnPropertyDescriptor(proto, 'value');
            if (desc && desc.set) desc.set.call(inp, raw);
            else inp.value = raw;
            inp.dispatchEvent(new Event('input', { bubbles: true }));
            setTimeout(function() { btn.click(); }, 15);
            return true;
        }

        if (mediaSel === 'img') {
            root.addEventListener('contextmenu', function(e) {
                if (e.target && e.target.closest('.controls, .hm-zoom-hud, .hm-empty-state')) return;
                if (getMedia()) { e.preventDefault(); e.stopPropagation(); }
            }, true);
            root.addEventListener('mousemove', function(e) {
                if (st.panning) { setHoveredMarker(null); return; }
                const h = hitTestMarker(e.clientX, e.clientY);
                setHoveredMarker(h ? h.el : null);
            });
            root.addEventListener('mouseleave', function() { setHoveredMarker(null); });
        }

        root.addEventListener('mousedown', function(e) {
            if (e.target && e.target.closest('.controls, .hm-zoom-hud, .hm-empty-state')) return;
            const isMid = e.button === 1;
            const isAltLeft = e.button === 0 && e.altKey;
            if (isMid || isAltLeft) {
                const media = getMedia();
                if (!media) return;
                e.preventDefault();
                e.stopPropagation();
                if (isMid) {
                    const now = Date.now();
                    if (now - st.lastMid < 360) { st.lastMid = 0; reset(); return; }
                    st.lastMid = now;
                }
                st.panning = true;
                st.moved = false;
                clickDown = null;
                st.sx = e.clientX; st.sy = e.clientY;
                st.stx = st.tx; st.sty = st.ty;
                apply();
                return;
            }
            if (mediaSel === 'img' && (e.button === 0 || e.button === 2) && !e.altKey && !e.ctrlKey && !e.metaKey) {
                if (!getMedia()) return;
                if (e.button === 2) e.preventDefault();
                clickDown = { btn: e.button, x: e.clientX, y: e.clientY };
            }
        }, true);

        if (mediaSel === 'img') {
            root.addEventListener('mouseup', function(e) {
                if (!clickDown || e.button !== clickDown.btn) return;
                const d = clickDown;
                clickDown = null;
                if (st.panning || st.justPanned) return;
                if (Math.hypot(e.clientX - d.x, e.clientY - d.y) > 5) return;
                if (e.target && e.target.closest('.controls, .hm-zoom-hud, .hm-empty-state')) return;
                const media = getMedia();
                if (!media) return;
                const hit = hitTestMarker(e.clientX, e.clientY);
                if (hit && hit.op === 'del_pt') {
                    e.preventDefault();
                    e.stopPropagation();
                    dispatchViewerAction({ op: 'del_pt', inst: hit.inst, pt: hit.pt });
                    return;
                }
                if (hit && hit.op === 'toggle_inst') {
                    e.preventDefault();
                    e.stopPropagation();
                    if (e.button === 0) dispatchViewerAction({ op: 'toggle_inst', inst: hit.inst });
                    else dispatchViewerAction({ op: 'target', oid: hit.oid });
                    return;
                }
                const pt = clientToImagePixel(media, e.clientX, e.clientY);
                if (!pt) return;
                e.preventDefault();
                e.stopPropagation();
                dispatchViewerAction({ op: e.button === 2 ? 'remove' : 'add', x: pt.x, y: pt.y });
            }, true);
        }

        root.addEventListener('click', function(e) {
            if (e.altKey || st.justPanned || e.button === 1) {
                e.stopPropagation();
                e.preventDefault();
            }
        }, true);

        root.addEventListener('auxclick', function(e) {
            if (e.button === 1) { e.preventDefault(); e.stopPropagation(); }
        }, true);

        if (!st.winBound) {
            st.winBound = true;
            window.addEventListener('mousemove', function(e) {
                if (!st.panning) return;
                const dx = e.clientX - st.sx;
                const dy = e.clientY - st.sy;
                if (Math.abs(dx) > 2 || Math.abs(dy) > 2) st.moved = true;
                if (st.z > 1.005) {
                    const media = st.getMedia && st.getMedia();
                    st.tx = st.stx + dx;
                    st.ty = st.sty + dy;
                    if (st.clampPan) st.clampPan(media);
                    if (st.apply) st.apply();
                }
            });
            window.addEventListener('mouseup', function() {
                if (!st.panning) return;
                st.panning = false;
                if (st.moved) {
                    st.justPanned = true;
                    setTimeout(function() { st.justPanned = false; }, 100);
                }
                if (st.apply) st.apply();
            });
            window.addEventListener('keydown', function(e) {
                if ((e.key === 'f' || e.key === 'F') && !e.ctrlKey && !e.metaKey && !e.altKey) {
                    const tag = (document.activeElement && document.activeElement.tagName || '').toLowerCase();
                    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
                    if (st.hovered && st.z > 1.005 && st.reset) { e.preventDefault(); st.reset(); }
                }
            });
        }

        function isOwnNode(node) {
            return hud.contains(node) || (vecSvg && vecSvg.contains(node)) || (emptyEl && emptyEl.contains(node));
        }

        function hookMedia(muts) {
            if (muts && muts.every(function(r) { return isOwnNode(r.target); })) return;
            const m = getMedia();
            if (m && !m.dataset.hmHooked) {
                m.dataset.hmHooked = '1';
                m.addEventListener(mediaSel === 'img' ? 'load' : 'loadedmetadata', apply);
            }
            apply();
        }
        new MutationObserver(hookMedia).observe(root, { childList: true, subtree: true, attributes: true, attributeFilter: ['src'] });
        if (mediaSel === 'img' && typeof ResizeObserver !== 'undefined') {
            new ResizeObserver(function() {
                if (st.root === root) positionOverlay(getMedia());
            }).observe(root);
        }
        hookMedia();
        return true;
    }

    function setLocked(el, locked) {
        if (!el) return;
        el.classList.toggle('hm-locked', locked);
        if (locked) {
            el.setAttribute('inert', '');
            el.setAttribute('aria-disabled', 'true');
        } else {
            el.removeAttribute('inert');
            el.removeAttribute('aria-disabled');
        }
    }

    function syncUiLocks() {
        const hasVideo = !!document.querySelector('#hm-import-info .hm-meta-grid');
        const hasBatch = !!document.querySelector('#hm-batch-list .hm-bitem');
        const hasAny = hasVideo || hasBatch;
        setLocked(document.getElementById('hm-view-bar'), !hasVideo);
        setLocked(document.getElementById('hm-transport-bar'), !hasVideo);
        setLocked(document.getElementById('hm-sec-refine'), !hasAny);
        setLocked(document.getElementById('hm-sec-mask'), !hasAny);
        const maskViewerOnlyLocked = hasAny && !hasVideo;
        setLocked(document.getElementById('hm-detect-btn'), maskViewerOnlyLocked);
        setLocked(document.getElementById('hm-tool-row'), maskViewerOnlyLocked);
        setLocked(document.getElementById('hm-track-btn'), !hasVideo);
        setLocked(document.getElementById('hm-single-export'), !hasVideo);
        setLocked(document.getElementById('hm-export-bar'), !hasAny);
        syncKfTimeline();
    }

    // --- Stato keyframe, marker colorati sulla timeline, barra trasporto e riproduzione ---
    const kfState = window.__hmKfState = { count: 0, frame: 0, fps: 24, kfs: [], kfMeta: {}, kfMetaSig: '', canUndo: false, canRedo: false, sig: '' };
    const playState = window.__hmPlay = {
        active: false,
        timer: null,
        inFlight: false,
        frameObs: null,
        cache: new Map(),
        cacheView: '',
        token: 0,
        fromCacheLast: false,
    };

    function getSliderEl() {
        const wrap = document.getElementById('hm-frame-slider');
        return wrap ? wrap.querySelector('input[type="range"]') : null;
    }

    function getViewMode() {
        const checked = document.querySelector('#hm-view-mode input[type="radio"]:checked');
        if (checked && checked.value) return checked.value.toLowerCase();
        const sel = document.querySelector('#hm-view-mode label.selected');
        return sel ? (sel.textContent || '').trim().toLowerCase() : 'mask';
    }

    function setNativeValue(el, val) {
        if (!el) return;
        const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const desc = Object.getOwnPropertyDescriptor(proto, 'value');
        if (desc && desc.set) desc.set.call(el, String(val));
        else el.value = String(val);
    }

    function invalidatePlayCache() {
        playState.cache.clear();
    }

    function syncPlayBtn() {
        const btn = document.querySelector('#hm-transport-bar .hm-tbtn[data-act="play"]');
        if (!btn) return;
        btn.classList.toggle('is-active', !!playState.active);
        btn.innerHTML = playState.active ? '&#10074;&#10074;' : '&#9654;';
        btn.setAttribute('aria-pressed', playState.active ? 'true' : 'false');
    }

    function stopPlay(syncBackend) {
        const wasFromCache = playState.fromCacheLast;
        playState.active = false;
        playState.token += 1;
        if (playState.timer) { clearTimeout(playState.timer); playState.timer = null; }
        if (playState.frameObs) { playState.frameObs.disconnect(); playState.frameObs = null; }
        playState.inFlight = false;
        playState.fromCacheLast = false;
        syncPlayBtn();
        if (syncBackend && wasFromCache) {
            const rng = getSliderEl();
            if (rng && !rng.disabled) triggerJump(parseInt(rng.value || '0', 10), false);
        }
    }

    function readKfPayload() {
        const el = document.querySelector('#hm-kf-data .hm-kf-payload');
        if (!el) return null;
        try {
            return JSON.parse(el.getAttribute('data-kf') || '{}');
        } catch (err) {
            return null;
        }
    }

    function getSliderFrame() {
        const rng = getSliderEl();
        if (!rng) return kfState.frame || 0;
        const v = parseInt(rng.value || '0', 10);
        return Number.isNaN(v) ? (kfState.frame || 0) : v;
    }

    function syncTransportButtons() {
        const bar = document.getElementById('hm-transport-bar');
        if (!bar) return;
        const hasVideo = !!document.querySelector('#hm-import-info .hm-meta-grid');
        const rng = getSliderEl();
        const max = rng ? parseInt(rng.max || '0', 10) : Math.max(0, (kfState.count || 1) - 1);
        const cur = getSliderFrame();
        const kfs = kfState.kfs || [];
        const hasPrevKf = kfs.some(k => k < cur);
        const hasNextKf = kfs.some(k => k > cur);
        const setDis = (act, dis) => {
            const b = bar.querySelector('.hm-tbtn[data-act="' + act + '"]');
            if (b) b.disabled = !hasVideo || !!dis;
        };
        setDis('start', cur <= 0);
        setDis('prev', cur <= 0);
        setDis('play', max <= 0);
        setDis('next', cur >= max);
        setDis('end', cur >= max);
        setDis('prev-kf', !hasPrevKf);
        setDis('next-kf', !hasNextKf);
        syncPlayBtn();
    }

    function renderKfMarkers() {
        const wrap = document.getElementById('hm-frame-slider');
        const rng = getSliderEl();
        if (!wrap || !rng) return;
        const host = rng.parentElement;
        if (!host) return;
        if (getComputedStyle(host).position === 'static') host.style.position = 'relative';
        let layer = host.querySelector('#hm-kf-markers');
        if (!layer) {
            layer = document.createElement('div');
            layer.id = 'hm-kf-markers';
            host.appendChild(layer);
        }
        const hostRect = host.getBoundingClientRect();
        const rngRect = rng.getBoundingClientRect();
        const min = parseInt(rng.min || '0', 10);
        const max = parseInt(rng.max || '0', 10);
        const span = Math.max(1, max - min);
        const pad = 7; // raggio del thumb dello slider
        const leftBase = rngRect.left - hostRect.left + pad;
        const trackW = Math.max(0, rngRect.width - pad * 2);
        const topPx = (rngRect.top - hostRect.top) + rngRect.height * 0.5;
        const cur = getSliderFrame();
        const kfs = kfState.kfs || [];
        const hasVideo = !!document.querySelector('#hm-import-info .hm-meta-grid');
        const geoKey = leftBase.toFixed(1) + '|' + trackW.toFixed(1) + '|' + topPx.toFixed(1);
        if (layer.dataset.hmGeoKey !== geoKey) {
            layer.style.left = leftBase + 'px';
            layer.style.width = trackW + 'px';
            layer.style.top = topPx + 'px';
            layer.dataset.hmGeoKey = geoKey;
        }
        const renderKey = min + '|' + max + '|' + cur + '|' + (hasVideo ? 1 : 0) + '|' + kfs.join(',') + '|' + (kfState.kfMetaSig || '');
        if (layer.dataset.hmRenderKey === renderKey) return;
        layer.dataset.hmRenderKey = renderKey;
        layer.innerHTML = '';
        if (max <= min || !kfs.length || !hasVideo) return;
        const metaMap = kfState.kfMeta || {};
        for (let i = 0; i < kfs.length; i++) {
            const k = kfs[i];
            if (k < min || k > max) continue;
            const pct = ((k - min) / span) * 100;
            const objs = Array.isArray(metaMap[k]) && metaMap[k].length ? metaMap[k] : [{ id: 0, color: '#38bdf8' }];
            const dot = document.createElement('button');
            dot.type = 'button';
            dot.className = 'hm-kf-dot' + (k === cur ? ' is-current' : '');
            dot.style.left = pct.toFixed(3) + '%';
            dot.dataset.frame = String(k);
            if (objs.length === 1) {
                const c = objs[0].color || '#38bdf8';
                dot.style.background = c;
                dot.style.setProperty('--hm-kf-glow', c);
            } else {
                const step = 360 / objs.length;
                const stops = objs.map((o, idx) => {
                    const c = o.color || '#38bdf8';
                    return c + ' ' + (idx * step).toFixed(1) + 'deg ' + ((idx + 1) * step).toFixed(1) + 'deg';
                });
                dot.style.background = 'conic-gradient(' + stops.join(', ') + ')';
                dot.style.setProperty('--hm-kf-glow', objs[0].color || '#38bdf8');
            }
            const realIds = objs.filter(o => o.id > 0).map(o => o.id);
            dot.dataset.objs = realIds.join(',');
            const objLabel = realIds.length === 1
                ? (' · Oggetto ' + realIds[0])
                : (realIds.length > 1 ? (' · Oggetti ' + realIds.join(', ')) : '');
            dot.title = 'Keyframe f' + k + objLabel + ' (clic per andare al frame)';
            dot.setAttribute('aria-label', 'Vai al keyframe ' + k + objLabel);
            layer.appendChild(dot);
        }
    }

    function syncKfTimeline() {
        const data = readKfPayload();
        if (data) {
            const newKfs = Array.isArray(data.kfs) ? data.kfs.slice().sort((a, b) => a - b) : [];
            const rawMeta = Array.isArray(data.kf_meta) ? data.kf_meta : [];
            const metaMap = {};
            for (let i = 0; i < rawMeta.length; i++) {
                const entry = rawMeta[i];
                if (entry && typeof entry.frame === 'number') {
                    metaMap[entry.frame] = Array.isArray(entry.objs) ? entry.objs : [];
                }
            }
            const newMetaSig = JSON.stringify(rawMeta);
            const newSig = JSON.stringify(newKfs) + '|' + newMetaSig;
            if (kfState.sig && kfState.sig !== newSig) invalidatePlayCache();
            kfState.sig = newSig;
            kfState.count = Number(data.count || 0);
            kfState.frame = Number(data.frame || 0);
            kfState.fps = Number(data.fps || 24) || 24;
            kfState.kfs = newKfs;
            kfState.kfMeta = metaMap;
            kfState.kfMetaSig = newMetaSig;
            kfState.canUndo = !!data.can_undo;
            kfState.canRedo = !!data.can_redo;
        }
        renderKfMarkers();
        syncTransportButtons();
    }

    function triggerJump(nxt, fromPlay, onDone) {
        const rng = getSliderEl();
        const box = document.querySelector('#hm-jump-box textarea, #hm-jump-box input');
        const btn = document.querySelector('#hm-jump-btn button, button#hm-jump-btn');
        if (!rng || !box || !btn) {
            if (onDone) onDone(false);
            return false;
        }
        const min = parseInt(rng.min || '0', 10);
        const max = parseInt(rng.max || '0', 10);
        const target = Math.max(min, Math.min(max, Math.round(nxt)));
        setNativeValue(rng, target);
        rng.dispatchEvent(new Event('input', { bubbles: true }));
        rng.dispatchEvent(new Event('change', { bubbles: true }));
        kfState.frame = target;
        renderKfMarkers();
        syncTransportButtons();

        const img = document.querySelector('#hm-frame img');
        const prevSrc = img ? (img.currentSrc || img.getAttribute('src') || '') : '';
        const myToken = playState.token;
        let finished = false;
        let obs = null;
        let toId = null;

        const finish = (ok) => {
            if (finished) return;
            finished = true;
            if (obs) { obs.disconnect(); obs = null; }
            if (toId) { clearTimeout(toId); toId = null; }
            if (playState.frameObs) { playState.frameObs = null; }
            playState.inFlight = false;
            if (ok && img) {
                const vm = getViewMode();
                if (vm !== playState.cacheView) {
                    playState.cache.clear();
                    playState.cacheView = vm;
                }
                const curSrc = img.currentSrc || img.getAttribute('src') || '';
                if (curSrc && curSrc !== prevSrc) {
                    if (playState.cache.size > 160) {
                        const firstK = playState.cache.keys().next().value;
                        if (firstK !== undefined) playState.cache.delete(firstK);
                    }
                    playState.cache.set(vm + ':' + target, curSrc);
                }
            }
            renderKfMarkers();
            syncTransportButtons();
            if (onDone && (!fromPlay || myToken === playState.token)) onDone(ok);
        };

        if (img && fromPlay) {
            obs = new MutationObserver(() => {
                const curSrc = img.currentSrc || img.getAttribute('src') || '';
                if (curSrc && curSrc !== prevSrc) finish(true);
            });
            obs.observe(img, { attributes: true, attributeFilter: ['src'] });
            playState.frameObs = obs;
            toId = setTimeout(() => finish(true), 1800);
        }

        playState.inFlight = !!fromPlay;
        setNativeValue(box, target);
        box.dispatchEvent(new Event('input', { bubbles: true }));
        box.dispatchEvent(new Event('change', { bubbles: true }));
        const fireJump = () => {
            if (fromPlay && myToken !== playState.token) return;
            btn.click();
        };
        setTimeout(fireJump, 15);
        if (!fromPlay) {
            setTimeout(() => finish(true), 110);
        }
        return true;
    }

    function jumpToFrame(nxt) {
        stopPlay(false);
        playState.fromCacheLast = false;
        triggerJump(nxt, false);
    }

    function stepPlay(myToken, adaptiveSkip) {
        if (!playState.active || myToken !== playState.token) return;
        const rng = getSliderEl();
        if (!rng || rng.disabled) { stopPlay(false); return; }
        const min = parseInt(rng.min || '0', 10);
        const max = parseInt(rng.max || '0', 10);
        if (max <= min) { stopPlay(false); return; }
        const cur = parseInt(rng.value || '0', 10);
        const skip = Math.max(1, adaptiveSkip || 1);
        let nxt = cur + skip;
        if (nxt > max) nxt = min;

        const vm = getViewMode();
        if (vm !== playState.cacheView) {
            playState.cache.clear();
            playState.cacheView = vm;
        }
        const targetMs = Math.max(16, 1000 / Math.max(1, kfState.fps || 24));
        const cacheKey = vm + ':' + nxt;
        const img = document.querySelector('#hm-frame img');
        const t0 = performance.now();

        if (playState.cache.has(cacheKey) && img && vm === 'original') {
            img.src = playState.cache.get(cacheKey);
            setNativeValue(rng, nxt);
            rng.dispatchEvent(new Event('input', { bubbles: true }));
            kfState.frame = nxt;
            playState.fromCacheLast = true;
            renderKfMarkers();
            syncTransportButtons();
            playState.timer = setTimeout(() => stepPlay(myToken, 1), targetMs);
            return;
        }

        playState.fromCacheLast = false;
        triggerJump(nxt, true, () => {
            if (!playState.active || myToken !== playState.token) return;
            const elapsed = performance.now() - t0;
            const nextSkip = elapsed > targetMs * 1.8 ? Math.min(3, Math.round(elapsed / targetMs)) : 1;
            const wait = Math.max(8, targetMs - elapsed);
            playState.timer = setTimeout(() => stepPlay(myToken, nextSkip), wait);
        });
    }

    function togglePlay() {
        if (!document.querySelector('#hm-import-info .hm-meta-grid')) return;
        if (playState.active) {
            stopPlay(true);
            return;
        }
        const rng = getSliderEl();
        if (!rng || rng.disabled) return;
        playState.active = true;
        playState.token += 1;
        syncPlayBtn();
        stepPlay(playState.token, 1);
    }

    function jumpRelativeKf(dir) {
        const cur = getSliderFrame();
        const kfs = kfState.kfs || [];
        if (!kfs.length) return;
        let target = null;
        if (dir < 0) {
            for (let i = kfs.length - 1; i >= 0; i--) {
                if (kfs[i] < cur) { target = kfs[i]; break; }
            }
        } else {
            for (let i = 0; i < kfs.length; i++) {
                if (kfs[i] > cur) { target = kfs[i]; break; }
            }
        }
        if (target !== null) jumpToFrame(target);
    }

    function ensureViewers() {
        const f = document.getElementById('hm-frame');
        if (f && !f.dataset.hmZoom) attachViewer('hm-frame', 'img');
        const p = document.getElementById('hm-preview');
        if (p && !p.dataset.hmZoom) attachViewer('hm-preview', 'video');
        const ovHost = document.getElementById('hm-overlay-data');
        if (ovHost && !ovHost.dataset.hmOvObs) {
            ovHost.dataset.hmOvObs = '1';
            new MutationObserver(function() {
                const fst = zoomStates['hm-frame'];
                if (fst && fst.apply) fst.apply();
            }).observe(ovHost, { childList: true, subtree: true, characterData: true });
            const fst = zoomStates['hm-frame'];
            if (fst && fst.apply) fst.apply();
        }
        const kfHost = document.getElementById('hm-kf-data');
        if (kfHost && !kfHost.dataset.hmKfObs) {
            kfHost.dataset.hmKfObs = '1';
            new MutationObserver(syncKfTimeline).observe(kfHost, { childList: true, subtree: true, characterData: true, attributes: true });
            syncKfTimeline();
        }
        const sliderWrap = document.getElementById('hm-frame-slider');
        if (sliderWrap && !sliderWrap.dataset.hmSliderObs) {
            sliderWrap.dataset.hmSliderObs = '1';
            sliderWrap.addEventListener('input', function() {
                renderKfMarkers();
                syncTransportButtons();
            });
            sliderWrap.addEventListener('pointerdown', function(ev) {
                if (ev.target && ev.target.closest && ev.target.closest('.hm-kf-dot')) return;
                if (playState.active) stopPlay(false);
            });
            if (typeof ResizeObserver !== 'undefined') {
                new ResizeObserver(renderKfMarkers).observe(sliderWrap);
            }
        }
        const vmBar = document.getElementById('hm-view-mode');
        if (vmBar && !vmBar.dataset.hmVmObs) {
            vmBar.dataset.hmVmObs = '1';
            vmBar.addEventListener('change', function() {
                stopPlay(false);
                invalidatePlayCache();
            });
        }
        const impInfo = document.getElementById('hm-import-info');
        if (impInfo && !impInfo.dataset.hmLockObs) {
            impInfo.dataset.hmLockObs = '1';
            new MutationObserver(function() {
                stopPlay(false);
                invalidatePlayCache();
                syncUiLocks();
            }).observe(impInfo, { childList: true, subtree: true });
        }
        const batchList = document.getElementById('hm-batch-list');
        if (batchList && !batchList.dataset.hmLockObs) {
            batchList.dataset.hmLockObs = '1';
            new MutationObserver(syncUiLocks).observe(batchList, { childList: true, subtree: true });
        }
        const transportBar = document.getElementById('hm-transport-bar');
        if (transportBar && !transportBar.dataset.hmInitLock) {
            transportBar.dataset.hmInitLock = '1';
            syncUiLocks();
        }
    }
    ensureViewers();
    new MutationObserver(function(muts) {
        for (let i = 0; i < muts.length; i++) {
            const t = muts[i].target;
            if (t && t.closest && (t.closest('#hm-kf-markers') || t.closest('.hm-zoom-hud') || t.closest('.hm-vec-overlay'))) continue;
            ensureViewers();
            return;
        }
    }).observe(document.body, { childList: true, subtree: true });

    // --- Ricezione percorsi reali dal drag & drop desktop (pywebview) e banner visivo ---
    window.__hmDropTarget = 'auto';
    window.__hmReceiveDrop = function(paths, explicitTarget) {
        if (!Array.isArray(paths) || !paths.length) return false;
        const target = explicitTarget || window.__hmDropTarget || 'auto';
        window.__hmDropTarget = 'auto';
        const expCard = document.getElementById('hm-sec-export');
        if (expCard) expCard.classList.remove('hm-drop-target');
        const payload = JSON.stringify({ paths: paths, target: target });
        let tries = 0;
        (function push() {
            const box = document.getElementById('hm-drop-box');
            const btn = document.querySelector('#hm-drop-btn button, button#hm-drop-btn');
            const inp = box && box.querySelector('input, textarea');
            if (!inp || !btn) {
                if (++tries < 45) setTimeout(push, 150);
                return;
            }
            const proto = Object.getPrototypeOf(inp);
            const desc = Object.getOwnPropertyDescriptor(proto, 'value');
            if (desc && desc.set) desc.set.call(inp, payload);
            else inp.value = payload;
            inp.dispatchEvent(new Event('input', { bubbles: true }));
            setTimeout(function() { btn.click(); }, 40);
        })();
        return true;
    };

    const dropOverlay = document.createElement('div');
    dropOverlay.id = 'hm-drop-overlay';
    dropOverlay.innerHTML = '<div class="hm-drop-box">' +
        '<strong class="hm-drop-title">Rilascia video o cartelle qui</strong>' +
        '<span class="hm-drop-sub">1 video apre nel viewer · più file o cartella vanno nel Batch di 04 // Export</span>' +
        '</div>';
    document.body.appendChild(dropOverlay);
    const dropTitle = dropOverlay.querySelector('.hm-drop-title');
    const dropSub = dropOverlay.querySelector('.hm-drop-sub');
    let dragDepth = 0;
    function setDropVisual(on, overExport) {
        dropOverlay.classList.toggle('active', on);
        const expCard = document.getElementById('hm-sec-export');
        if (expCard) expCard.classList.toggle('hm-drop-target', !!(on && overExport));
        if (on && overExport) {
            if (dropTitle) dropTitle.textContent = 'Rilascia su 04 // EXPORT → aggiungi al Batch';
            if (dropSub) dropSub.textContent = 'I file verranno accodati in Batch senza cambiare il video aperto nel viewer';
        } else if (on) {
            if (dropTitle) dropTitle.textContent = 'Rilascia video o cartelle qui';
            if (dropSub) dropSub.textContent = '1 video apre nel viewer · più file o cartella vanno nel Batch di 04 // Export';
        }
    }
    function isOverExport(e) {
        return !!(e && e.target && e.target.closest && e.target.closest('#hm-sec-export'));
    }
    window.addEventListener('dragenter', function(e) {
        if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files')) {
            dragDepth++;
            const overExp = isOverExport(e);
            window.__hmDropTarget = overExp ? 'export' : 'auto';
            setDropVisual(true, overExp);
        }
    }, true);
    window.addEventListener('dragleave', function() {
        dragDepth = Math.max(0, dragDepth - 1);
        if (dragDepth === 0) {
            window.__hmDropTarget = 'auto';
            setDropVisual(false, false);
        }
    }, true);
    window.addEventListener('dragover', function(e) {
        if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files')) {
            e.preventDefault();
            const overExp = isOverExport(e);
            window.__hmDropTarget = overExp ? 'export' : 'auto';
            setDropVisual(true, overExp);
        }
    }, true);
    window.addEventListener('drop', function(e) {
        window.__hmDropTarget = isOverExport(e) ? 'export' : 'auto';
        dragDepth = 0;
        setDropVisual(false, false);
    }, true);

    // --- Tooltip bottoni icona (Impostazioni, + Import, Batch) e chiusura modale con click su backdrop ---
    function tagIconButtons() {
        const tips = [
            ['#hm-settings-btn', 'Impostazioni modelli e download'],
            ['#hm-import-add-btn', 'Importa video nel viewer'],
            ['#hm-batch-add-files', 'Aggiungi uno o più file al Batch'],
            ['#hm-batch-add-dir', 'Aggiungi una cartella intera al Batch'],
            ['#hm-batch-clear', 'Svuota la lista Batch'],
        ];
        let allFound = true;
        for (let i = 0; i < tips.length; i++) {
            const sel = tips[i][0];
            const tip = tips[i][1];
            const b = document.querySelector(sel + ' button, button' + sel);
            if (!b) { allFound = false; continue; }
            if (!b.dataset.hmTip) {
                b.dataset.hmTip = '1';
                b.title = tip;
                b.setAttribute('aria-label', tip);
            }
        }
        return allFound;
    }
    if (!tagIconButtons()) {
        const sobs = new MutationObserver(function() { if (tagIconButtons()) sobs.disconnect(); });
        sobs.observe(document.body, { childList: true, subtree: true });
    }
    document.addEventListener('click', function(e) {
        if (e.target && e.target.id === 'hm-settings-modal') {
            const c = document.querySelector('#hm-settings-close button, button#hm-settings-close');
            if (c) c.click();
            return;
        }
        if (e.target && e.target.id === 'hm-update-modal') {
            const c = document.querySelector('#hm-update-later button, button#hm-update-later');
            if (c && !c.disabled) c.click();
            return;
        }
        if (e.target && e.target.id === 'hm-welcome-modal') {
            const c = document.querySelector('#hm-welcome-later button, button#hm-welcome-later');
            if (c && !c.disabled) c.click();
            return;
        }
        const dot = e.target && e.target.closest ? e.target.closest('#hm-kf-markers .hm-kf-dot') : null;
        if (dot) {
            e.preventDefault();
            e.stopPropagation();
            const f = parseInt(dot.dataset.frame || '0', 10);
            if (!Number.isNaN(f)) jumpToFrame(f);
            return;
        }
        const tbtn = e.target && e.target.closest ? e.target.closest('#hm-transport-bar .hm-tbtn') : null;
        if (tbtn && !tbtn.disabled) {
            e.preventDefault();
            const act = tbtn.dataset.act;
            const rng = getSliderEl();
            const min = rng ? parseInt(rng.min || '0', 10) : 0;
            const max = rng ? parseInt(rng.max || '0', 10) : 0;
            const cur = getSliderFrame();
            if (act === 'start') jumpToFrame(min);
            else if (act === 'end') jumpToFrame(max);
            else if (act === 'prev') jumpToFrame(cur - 1);
            else if (act === 'next') jumpToFrame(cur + 1);
            else if (act === 'prev-kf') jumpRelativeKf(-1);
            else if (act === 'next-kf') jumpRelativeKf(1);
            else if (act === 'play') togglePlay();
        }
    });

    // --- Scorciatoie tastiera workstation (ignorate nei campi di testo e a modale aperta) ---
    document.addEventListener('keydown', function(e) {
        const umodal = document.getElementById('hm-update-modal');
        if (umodal && !umodal.classList.contains('hide') && !umodal.hidden && getComputedStyle(umodal).display !== 'none') {
            if (e.key === 'Escape') {
                const c = document.querySelector('#hm-update-later button, button#hm-update-later');
                if (c && !c.disabled) { e.preventDefault(); c.click(); }
            }
            return;
        }
        const wmodal = document.getElementById('hm-welcome-modal');
        if (wmodal && !wmodal.classList.contains('hide') && !wmodal.hidden && getComputedStyle(wmodal).display !== 'none') {
            if (e.key === 'Escape') {
                const c = document.querySelector('#hm-welcome-later button, button#hm-welcome-later');
                if (c && !c.disabled) { e.preventDefault(); c.click(); }
            }
            return;
        }
        const modal = document.getElementById('hm-settings-modal');
        const modalOpen = !!(modal && !modal.classList.contains('hide') && !modal.hidden && getComputedStyle(modal).display !== 'none');
        if (e.key === 'Escape' && modalOpen) {
            const c = document.querySelector('#hm-settings-close button, button#hm-settings-close');
            if (c) { e.preventDefault(); c.click(); }
            return;
        }
        if (modalOpen) return;
        if (!document.querySelector('#hm-import-info .hm-meta-grid')) return;
        const t = e.target;
        const tag = (t && t.tagName || '').toLowerCase();
        if (tag === 'input' || tag === 'textarea' || tag === 'select' || (t && t.isContentEditable)) return;
        const k = e.key.toLowerCase();
        if ((e.ctrlKey || e.metaKey) && !e.altKey) {
            if (!e.shiftKey && k === 'z') {
                stopPlay(false);
                invalidatePlayCache();
                const b = document.querySelector('#hm-undo-btn button, button#hm-undo-btn');
                if (b && !b.disabled) { e.preventDefault(); b.click(); }
                return;
            }
            if (k === 'y' || (e.shiftKey && k === 'z')) {
                stopPlay(false);
                invalidatePlayCache();
                const b = document.querySelector('#hm-redo-btn button, button#hm-redo-btn');
                if (b && !b.disabled) { e.preventDefault(); b.click(); }
                return;
            }
            return;
        }
        if (e.altKey) return;
        if (e.code === 'Space' || e.key === ' ') {
            e.preventDefault();
            togglePlay();
        } else if (e.key === 'Home') {
            e.preventDefault();
            const rng = getSliderEl();
            jumpToFrame(rng ? parseInt(rng.min || '0', 10) : 0);
        } else if (e.key === 'End') {
            e.preventDefault();
            const rng = getSliderEl();
            jumpToFrame(rng ? parseInt(rng.max || '0', 10) : 0);
        } else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight' || k === ',' || k === '.') {
            const rng = getSliderEl();
            if (!rng || rng.disabled) return;
            e.preventDefault();
            const step = e.shiftKey ? 10 : 1;
            const dir = (e.key === 'ArrowRight' || k === '.') ? 1 : -1;
            const min = parseInt(rng.min || '0', 10), max = parseInt(rng.max || '0', 10);
            const cur = parseInt(rng.value || '0', 10);
            const nxt = Math.max(min, Math.min(max, cur + dir * step));
            if (nxt === cur) return;
            jumpToFrame(nxt);
        }
    });
})();
"""


def _both(**pairs: str) -> dict[str, str]:
    """Imposta ogni token sia per la modalità chiara sia per quella scura: l'app resta sempre scura."""
    out: dict[str, str] = {}
    for k, v in pairs.items():
        out[k] = v
        out[f"{k}_dark"] = v
    return out


def build_theme() -> gr.themes.Base:
    """Tema Dark MONOGRID: nero profondo #000/#0b0c0f, griglia hairline #2e2f34, spigoli netti 2px,
    tipografia tecnica mono/sans, blu elettrico calibrato #2454ff e verde stato #75f348."""
    return gr.themes.Default(
        primary_hue=gr.themes.colors.blue,
        secondary_hue=gr.themes.colors.slate,
        neutral_hue=gr.themes.colors.zinc,
        spacing_size=gr.themes.sizes.spacing_sm,
        radius_size=gr.themes.sizes.radius_none,
        text_size=gr.themes.sizes.text_sm,
        font=["Segoe UI Variable Text", "Segoe UI", "system-ui", "sans-serif"],
        font_mono=["Cascadia Mono", "Cascadia Code", "Consolas", "ui-monospace", "monospace"],
    ).set(
        **_both(
            body_background_fill="#000000",
            body_text_color="#f5f7fa",
            body_text_color_subdued="#9a9eac",
            background_fill_primary="#0b0c0f",
            background_fill_secondary="#060709",
            border_color_primary="#2e2f34",
            border_color_accent="#2454ff",
            border_color_accent_subdued="#19338f",
            block_background_fill="#0b0c0f",
            block_border_color="#2e2f34",
            block_border_width="1px",
            block_info_text_color="#9a9eac",
            block_label_background_fill="#0e1015",
            block_label_border_color="#2e2f34",
            block_label_border_width="1px",
            block_label_text_color="#d2d6e0",
            block_title_background_fill="transparent",
            block_title_text_color="#9a9eac",
            panel_background_fill="#0b0c0f",
            panel_border_color="#2e2f34",
            panel_border_width="1px",
            accordion_text_color="#d2d6e0",
            code_background_fill="#050608",
            input_background_fill="#050608",
            input_background_fill_hover="#0b0d12",
            input_background_fill_focus="#050608",
            input_border_color="#2e2f34",
            input_border_color_hover="#4b4d56",
            input_border_color_focus="#2454ff",
            input_border_width="1px",
            input_placeholder_color="#676a75",
            checkbox_background_color="#050608",
            checkbox_background_color_hover="#0e1015",
            checkbox_background_color_focus="#0e1015",
            checkbox_background_color_selected="#2454ff",
            checkbox_border_color="#3e3f45",
            checkbox_border_color_hover="#5a5d68",
            checkbox_border_color_focus="#2454ff",
            checkbox_border_color_selected="#2454ff",
            checkbox_label_background_fill="#0b0c0f",
            checkbox_label_background_fill_hover="#14161c",
            checkbox_label_background_fill_selected="#0d183f",
            checkbox_label_border_color="#2e2f34",
            checkbox_label_border_color_hover="#4b4d56",
            checkbox_label_border_color_selected="#2454ff",
            checkbox_label_text_color="#c6cad4",
            checkbox_label_text_color_selected="#ffffff",
            button_primary_background_fill="#2454ff",
            button_primary_background_fill_hover="#3b67ff",
            button_primary_border_color="#3b67ff",
            button_primary_border_color_hover="#5c82ff",
            button_primary_text_color="#ffffff",
            button_primary_text_color_hover="#ffffff",
            button_secondary_background_fill="#13151a",
            button_secondary_background_fill_hover="#1d2028",
            button_secondary_border_color="#2e2f34",
            button_secondary_border_color_hover="#4d505c",
            button_secondary_text_color="#eceff4",
            button_secondary_text_color_hover="#ffffff",
            slider_color="#2454ff",
            loader_color="#2454ff",
            link_text_color="#6b8eff",
            link_text_color_hover="#99b2ff",
            error_background_fill="#260b0f",
            error_border_color="#c92a38",
            error_text_color="#ffd6d9",
            error_icon_color="#ff4d5a",
            block_shadow="none",
            input_shadow="none",
            input_shadow_focus="0 0 0 1px #2454ff",
            checkbox_label_shadow="none",
            checkbox_label_shadow_hover="none",
            checkbox_label_shadow_active="none",
            button_primary_shadow="none",
            button_primary_shadow_hover="none",
            button_secondary_shadow="none",
            button_secondary_shadow_hover="none",
        ),
        color_accent="#2454ff",
        color_accent_soft="#0d183f",
        color_accent_soft_dark="#0d183f",
        block_padding="6px 8px",
        block_label_padding="3px 7px",
        block_label_text_size="11px",
        block_label_text_weight="600",
        block_title_text_size="11px",
        block_title_text_weight="600",
        block_radius="2px",
        container_radius="2px",
        input_padding="5px 8px",
        input_radius="2px",
        input_text_size="12.5px",
        body_text_size="12.5px",
        prose_text_size="12px",
        checkbox_label_padding="4px 6px",
        checkbox_label_gap="4px",
        checkbox_label_text_size="11.5px",
        checkbox_label_text_weight="600",
        button_large_padding="7px 12px",
        button_large_text_size="12.5px",
        button_large_text_weight="700",
        button_medium_padding="5px 10px",
        button_medium_text_size="12px",
        button_medium_text_weight="600",
        button_small_padding="4px 8px",
        button_small_text_size="11.5px",
        button_small_text_weight="600",
        layout_gap="6px",
        form_gap_width="1px",
    )


CSS = """
:root {
    --mg-black: #000000;
    --mg-surface: #0b0c0f;
    --mg-well: #050608;
    --mg-line: #2e2f34;
    --mg-line-hi: #3e3f45;
    --mg-muted: #9a9eac;
    --mg-ink: #f5f7fa;
    --mg-blue: #2454ff;
    --mg-blue-hi: #6b8eff;
    --mg-green: #75f348;
    --mg-red: #ff3344;
    --mg-mono: "Cascadia Mono", "Cascadia Code", "Consolas", ui-monospace, monospace;
}
html, body, .gradio-container {
    background: var(--mg-black) !important;
    color: var(--mg-ink) !important;
}
.gradio-container {
    max-width: 100% !important;
    padding: 8px 10px 0 !important;
}
#hm-topbar {
    gap: 6px !important;
    align-items: center !important;
    margin: 0 0 2px 0 !important;
    flex-wrap: nowrap !important;
}
#hm-header-wrap {
    flex: 1 1 auto !important;
    min-width: 0 !important;
    padding: 0 !important;
    margin: 0 !important;
    background: transparent !important;
    border: none !important;
}
#hm-header-wrap .html-container, #hm-header-wrap > div {
    padding: 0 !important;
    margin: 0 !important;
}
#hm-settings-btn {
    flex: 0 0 36px !important;
    min-width: 36px !important;
    max-width: 36px !important;
    height: 36px !important;
    padding: 0 !important;
    margin: 0 !important;
}
#hm-settings-btn button, button#hm-settings-btn {
    width: 100% !important;
    height: 36px !important;
    min-height: 36px !important;
    padding: 0 !important;
    background: var(--mg-surface) !important;
    border: 1px solid var(--mg-line) !important;
    border-radius: 2px !important;
    color: #d7dbe6 !important;
    font-size: 16px !important;
    line-height: 1 !important;
}
#hm-settings-btn button:hover, button#hm-settings-btn:hover {
    background: #0d183f !important;
    border-color: var(--mg-blue) !important;
    color: #ffffff !important;
}
#hm-settings-btn.hm-needs-sam button, button#hm-settings-btn.hm-needs-sam {
    border-color: #f5a623 !important;
    color: #ffd080 !important;
}
/* Finestra modale Impostazioni modelli: in Gradio 6 alla chiusura aggiunge .hide senza smontare il nodo */
#hm-settings-modal.hide,
#hm-settings-modal[hidden] {
    display: none !important;
    pointer-events: none !important;
    backdrop-filter: none !important;
}
#hm-settings-modal:not(.hide):not([hidden]) {
    position: fixed !important;
    inset: 0 !important;
    z-index: 9000 !important;
    background: rgba(0, 0, 0, 0.82) !important;
    backdrop-filter: blur(2px);
    display: flex !important;
    align-items: center !important;
    justify-content: center !important;
    padding: 18px !important;
    margin: 0 !important;
    width: 100vw !important;
    max-width: 100vw !important;
    height: 100vh !important;
    border: none !important;
}
#hm-settings-card {
    flex: 0 0 auto !important;
    width: min(780px, 95vw) !important;
    max-height: 88vh !important;
    overflow-y: auto !important;
    background: var(--mg-surface) !important;
    border: 1px solid var(--mg-line-hi) !important;
    border-radius: 2px !important;
    padding: 12px 14px !important;
    gap: 8px !important;
    box-shadow: 0 18px 60px rgba(0, 0, 0, 0.85) !important;
}
/* finestra più bassa del contenuto: scorre la card, i blocchi non si schiacciano uno sull'altro */
#hm-settings-card > *, #hm-update-card > *, #hm-welcome-card > * {
    flex-shrink: 0 !important;
}
#hm-settings-head {
    align-items: center !important;
    gap: 6px !important;
    border-bottom: 1px solid var(--mg-line) !important;
    padding-bottom: 8px !important;
}
.hm-modal-title {
    display: flex;
    align-items: center;
    gap: 8px;
    font-family: var(--mg-mono);
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: #ffffff;
}
.hm-modal-title .hm-dot {
    width: 7px;
    height: 7px;
    border-radius: 1px;
    background: var(--mg-blue);
    box-shadow: 0 0 8px rgba(36, 84, 255, 0.7);
}
.hm-modal-block {
    background: var(--mg-well) !important;
    border: 1px solid var(--mg-line) !important;
    border-radius: 2px !important;
    padding: 8px 10px !important;
    gap: 5px !important;
}
.hm-hf-status {
    padding: 0 !important;
    margin: 0 !important;
    background: transparent !important;
    border: none !important;
}
.hm-hf-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 8px;
    font-family: var(--mg-mono);
    font-size: 10.5px;
}
.hm-hf-links a {
    color: #88a6ff;
    text-decoration: none;
}
.hm-hf-links a:hover {
    color: #b7cbff;
    text-decoration: underline;
}
.hm-st-ok {
    color: var(--mg-green);
    font-family: var(--mg-mono);
    font-size: 10.5px;
    font-weight: 700;
    letter-spacing: 0.04em;
}
.hm-st-miss {
    color: #f5a623;
    font-family: var(--mg-mono);
    font-size: 10.5px;
    font-weight: 700;
    letter-spacing: 0.04em;
}
.hm-model-row {
    background: var(--mg-well) !important;
    border: 1px solid var(--mg-line) !important;
    border-radius: 2px !important;
    padding: 7px 9px !important;
    gap: 10px !important;
    align-items: center !important;
    flex-wrap: nowrap !important;
}
.hm-model-info {
    padding: 0 !important;
    margin: 0 !important;
    background: transparent !important;
    border: none !important;
    min-width: 0 !important;
}
.hm-mcard {
    display: flex;
    flex-direction: column;
    gap: 3px;
    min-width: 0;
}
.hm-mcard-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
}
.hm-mcard-name {
    display: flex;
    align-items: center;
    gap: 5px;
    flex-wrap: wrap;
    font-size: 12.5px;
    color: #ffffff;
}
.hm-tag {
    display: inline-block;
    font-family: var(--mg-mono);
    font-size: 9.5px;
    font-weight: 600;
    letter-spacing: 0.05em;
    padding: 0 5px;
    border-radius: 2px;
    border: 1px solid var(--mg-line-hi);
    color: #b4b9c7;
    background: #101218;
}
.hm-tag-req {
    border-color: #2454ff;
    color: #99b4ff;
    background: #0d183f;
}
.hm-tag-hf {
    border-color: #7c5821;
    color: #f5c26b;
    background: #1f1709;
}
.hm-tag-pub {
    border-color: #255a20;
    color: #8ff06a;
    background: #0b1b0a;
}
.hm-mcard-sub {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    font-size: 11px;
    color: var(--mg-muted);
    min-width: 0;
}
.hm-mcard-sub code {
    font-family: var(--mg-mono);
    font-size: 10px;
    color: #7d8394;
    background: transparent !important;
    border: none !important;
    padding: 0 !important;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    max-width: 340px;
}
.hm-dl-btn button, button.hm-dl-btn {
    font-family: var(--mg-mono) !important;
    font-size: 11px !important;
    text-transform: uppercase !important;
    letter-spacing: 0.05em !important;
    white-space: nowrap !important;
}
.hm-dl-btn button:disabled, button.hm-dl-btn:disabled {
    background: #0d1610 !important;
    border-color: #214424 !important;
    color: #75f348 !important;
    opacity: 0.85 !important;
    cursor: default !important;
}
#hm-settings-msg {
    position: relative !important;
    background: var(--mg-well) !important;
    border: 1px solid var(--mg-line) !important;
    border-radius: 2px !important;
    padding: 7px 10px !important;
    min-height: 32px !important;
    max-height: none !important;
    overflow: visible !important;
}
#hm-settings-msg:has([data-testid="status-tracker"]:not(.hide)) {
    display: flex !important;
    flex-direction: column !important;
    justify-content: center !important;
    min-height: 48px !important;
    padding: 8px 10px !important;
    border-color: var(--mg-line-hi) !important;
}
#hm-settings-msg:has([data-testid="status-tracker"]:not(.hide)) .prose,
#hm-settings-msg:has([data-testid="status-tracker"]:not(.hide)) .md,
#hm-settings-msg:has([data-testid="status-tracker"]:not(.hide)) > p {
    display: none !important;
}
#hm-settings-msg [data-testid="status-tracker"].hide {
    display: none !important;
    opacity: 0 !important;
    pointer-events: none !important;
}
#hm-settings-msg [data-testid="status-tracker"]:not(.hide) {
    position: relative !important;
    inset: auto !important;
    top: auto !important;
    right: auto !important;
    bottom: auto !important;
    left: auto !important;
    z-index: 2 !important;
    display: flex !important;
    flex-direction: column !important;
    align-items: stretch !important;
    justify-content: center !important;
    gap: 6px !important;
    width: 100% !important;
    height: auto !important;
    min-height: 0 !important;
    max-height: none !important;
    padding: 0 !important;
    margin: 0 !important;
    background: transparent !important;
    border: none !important;
    border-radius: 0 !important;
    box-shadow: none !important;
    overflow: visible !important;
    animation: none !important;
}
#hm-settings-msg [data-testid="status-tracker"].generating {
    border: none !important;
    animation: none !important;
}
#hm-settings-msg [data-testid="status-tracker"] .eta-bar {
    display: none !important;
}
#hm-settings-msg [data-testid="status-tracker"] .progress-level {
    width: 100% !important;
    margin: 0 !important;
    padding: 0 !important;
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    display: flex !important;
    flex-direction: column !important;
    align-items: stretch !important;
    gap: 6px !important;
}
#hm-settings-msg [data-testid="status-tracker"] .progress-level-inner {
    margin: 0 !important;
    padding: 0 72px 0 0 !important;
    font-family: var(--mg-mono) !important;
    font-size: 11.5px !important;
    font-weight: 500 !important;
    line-height: 1.35 !important;
    letter-spacing: 0.02em !important;
    color: var(--mg-ink) !important;
    text-align: left !important;
    white-space: nowrap !important;
    overflow: hidden !important;
    text-overflow: ellipsis !important;
}
#hm-settings-msg [data-testid="status-tracker"] .progress-bar-wrap {
    width: 100% !important;
    height: 8px !important;
    margin: 0 !important;
    background: #08090c !important;
    border: 1px solid #2e3240 !important;
    border-radius: 1px !important;
    overflow: hidden !important;
}
#hm-settings-msg [data-testid="status-tracker"] .progress-bar {
    background: linear-gradient(90deg, var(--mg-blue) 0%, var(--mg-blue-hi) 100%) !important;
    box-shadow: 0 0 8px rgba(36, 84, 255, 0.45) !important;
}
#hm-settings-msg [data-testid="status-tracker"] .meta-text,
#hm-settings-msg [data-testid="status-tracker"] .meta-text-center,
#hm-settings-msg [data-testid="status-tracker"] .progress-text {
    position: absolute !important;
    top: 0 !important;
    right: 0 !important;
    bottom: auto !important;
    left: auto !important;
    transform: none !important;
    margin: 0 !important;
    padding: 0 !important;
    background: transparent !important;
    font-family: var(--mg-mono) !important;
    font-size: 11px !important;
    line-height: 1.35 !important;
    font-variant-numeric: tabular-nums !important;
    letter-spacing: 0.04em !important;
    color: var(--mg-muted) !important;
    text-align: right !important;
    white-space: nowrap !important;
}
#hm-settings-msg [data-testid="status-tracker"] .loading {
    margin: 0 !important;
    padding: 0 72px 0 0 !important;
    font-family: var(--mg-mono) !important;
    font-size: 11.5px !important;
    line-height: 1.35 !important;
    color: var(--mg-ink) !important;
    text-align: left !important;
    white-space: nowrap !important;
    overflow: hidden !important;
    text-overflow: ellipsis !important;
}
#hm-settings-msg [data-testid="status-tracker"] svg {
    width: 14px !important;
    height: 14px !important;
}
#hm-settings-msg [data-testid="status-tracker"] svg path {
    fill: var(--mg-blue-hi) !important;
}
#hm-settings-msg p {
    margin: 0 !important;
    font-size: 11.5px !important;
    line-height: 1.4 !important;
    color: #d7dbe6 !important;
}
#hm-settings-msg code {
    font-family: var(--mg-mono) !important;
    font-size: 10.5px !important;
    color: #88a6ff !important;
    background: #0b0c0f !important;
    border: 1px solid var(--mg-line) !important;
    padding: 0 4px !important;
}
#hm-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    min-height: 36px;
    box-sizing: border-box;
    background: var(--mg-surface);
    border: 1px solid var(--mg-line);
    border-radius: 2px;
    padding: 5px 12px !important;
}
#hm-header .hm-brand {
    display: flex;
    align-items: center;
    gap: 9px;
    min-width: 0;
}
#hm-header .hm-dot {
    width: 7px;
    height: 7px;
    border-radius: 1px;
    background: var(--mg-green);
    box-shadow: 0 0 8px rgba(117, 243, 72, 0.55);
    flex: 0 0 auto;
}
#hm-header .hm-title {
    color: #ffffff;
    font-family: var(--mg-mono);
    font-size: 13.5px;
    font-weight: 700;
    letter-spacing: 0.14em;
    text-transform: uppercase;
}
#hm-header .hm-badge {
    display: inline-block;
    background: #0d183f;
    color: #88a6ff;
    border: 1px solid #2454ff;
    border-radius: 2px;
    padding: 1px 6px;
    font-family: var(--mg-mono);
    font-size: 10.5px;
    font-weight: 600;
    letter-spacing: 0.04em;
}
#hm-header .hm-meta {
    display: flex;
    align-items: center;
    gap: 10px;
    flex: 0 0 auto;
    font-family: var(--mg-mono);
    font-size: 10.5px;
    color: var(--mg-muted);
    letter-spacing: 0.04em;
}
#hm-header .hm-gpu {
    color: #d7dbe6;
    background: var(--mg-well);
    border: 1px solid var(--mg-line);
    padding: 2px 7px;
    border-radius: 2px;
}
/* --- Layout fisso a tutta finestra: sidebar a larghezza costante, cresce solo la preview --- */
html, body {
    overflow-y: hidden !important;
    overflow-x: auto !important;
}
.gradio-container {
    min-width: 1040px !important;
}
#hm-workspace {
    display: flex !important;
    flex-wrap: nowrap !important;
    align-items: stretch !important;
    height: var(--hm-ws-h, calc(100vh - 66px)) !important;
    min-height: 520px !important;
    overflow: hidden !important;
    gap: 6px !important;
}
#hm-sidebar {
    flex: 0 0 356px !important;
    width: 356px !important;
    min-width: 356px !important;
    max-width: 356px !important;
    height: 100% !important;
    min-height: 0 !important;
    overflow-y: auto !important;
    overflow-x: hidden !important;
    flex-wrap: nowrap !important;
    gap: 5px !important;
    scrollbar-width: thin;
    scrollbar-color: #2a2f3c transparent;
}
#hm-sidebar > .hm-card {
    flex: 0 0 auto !important;
}
.hm-card {
    background: var(--mg-surface) !important;
    border: 1px solid var(--mg-line) !important;
    border-radius: 2px !important;
    padding: 6px 8px !important;
    gap: 4px !important;
}
.hm-sec {
    padding: 0 0 4px 0 !important;
    margin: 0 !important;
    background: transparent !important;
    border: none !important;
    border-bottom: 1px solid #1e2026 !important;
    min-height: 0 !important;
}
.hm-sec p {
    margin: 0 !important;
    font-family: var(--mg-mono) !important;
    font-size: 10.5px !important;
    font-weight: 700 !important;
    text-transform: uppercase;
    letter-spacing: 0.11em;
    color: var(--mg-blue-hi) !important;
    line-height: 1.2 !important;
}
.hm-note {
    padding: 0 !important;
    margin: 0 !important;
    background: transparent !important;
    border: none !important;
    min-height: 0 !important;
}
.hm-note:not(:has(p, ul, ol, code, strong)) {
    display: none !important;
}
.hm-note p {
    margin: 0 !important;
    font-size: 11.5px !important;
    line-height: 1.38 !important;
    color: #b4b9c7 !important;
}
.hm-note strong { color: #ffffff !important; }
.hm-note code {
    background: var(--mg-well) !important;
    border: 1px solid var(--mg-line) !important;
    color: #88a6ff !important;
    padding: 0 4px !important;
    border-radius: 2px !important;
    font-family: var(--mg-mono) !important;
    font-size: 11px !important;
}
#hm-sidebar .accordion {
    background: var(--mg-well) !important;
    border: 1px solid var(--mg-line) !important;
    border-radius: 2px !important;
    padding: 0 !important;
}
#hm-sidebar .accordion > button {
    padding: 4px 8px !important;
    font-family: var(--mg-mono) !important;
    font-size: 11px !important;
    font-weight: 600 !important;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    color: #c5c9d6 !important;
}
#hm-main {
    flex: 1 1 0 !important;
    min-width: 0 !important;
    height: 100% !important;
    min-height: 0 !important;
    display: flex !important;
    flex-direction: column !important;
    flex-wrap: nowrap !important;
    gap: 6px !important;
    overflow: hidden !important;
}
#hm-main > * {
    flex: 0 0 auto !important;
}
#hm-main > #hm-viewer-stage {
    flex: 1 1 0 !important;
    min-height: 0 !important;
    overflow: hidden !important;
    display: flex !important;
    flex-direction: column !important;
}
#hm-view-bar {
    background: var(--mg-surface) !important;
    border: 1px solid var(--mg-line) !important;
    border-radius: 2px !important;
    padding: 4px 7px !important;
    gap: 10px !important;
    align-items: center !important;
    justify-content: flex-start !important;
    flex-wrap: nowrap !important;
}
#hm-view-mode-wrap {
    flex: 0 0 auto !important;
    min-width: 640px !important;
    width: auto !important;
    overflow: visible !important;
    padding: 0 !important;
    margin: 0 !important;
    background: transparent !important;
    border: none !important;
}
#hm-view-mode, #hm-view-mode .wrap {
    overflow: visible !important;
}
#hm-viewer-stage {
    gap: 0 !important;
    padding: 0 !important;
    background: transparent !important;
    border: none !important;
}
#hm-frame, #hm-preview {
    background: var(--mg-well) !important;
    border: 1px solid var(--mg-line) !important;
    border-radius: 2px !important;
    flex: 1 1 0 !important;
    height: 100% !important;
    min-height: 0 !important;
    max-height: 100% !important;
    position: relative !important;
    overflow: hidden !important;
}
#hm-frame > label, #hm-preview > label {
    z-index: 25 !important;
    font-family: var(--mg-mono) !important;
    font-size: 10.5px !important;
    letter-spacing: 0.07em !important;
    text-transform: uppercase !important;
    background: rgba(5, 6, 8, 0.90) !important;
    border-color: var(--mg-line) !important;
    color: #c7cbd8 !important;
}
#hm-frame .image-container, #hm-frame .image-frame {
    background: var(--mg-well) !important;
    overflow: visible !important;
    height: 100% !important;
    display: flex !important;
    align-items: center !important;
    justify-content: center !important;
}
#hm-frame .empty, #hm-frame .empty-container {
    display: none !important;
}
#hm-overlay-data, #hm-kf-data, #hm-empty-pick-btn, #hm-action-box, #hm-action-btn, #hm-drop-box, #hm-drop-btn,
#hm-undo-btn, #hm-redo-btn, #hm-jump-box, #hm-jump-btn {
    display: none !important;
}
/* --- Stato attenuato e non cliccabile finché non c'è un video (o file nel Batch) --- */
.hm-locked {
    opacity: 0.36 !important;
    filter: saturate(0.18) !important;
    pointer-events: none !important;
    user-select: none !important;
    transition: opacity 0.16s ease, filter 0.16s ease;
}
.hm-locked button, .hm-locked input, .hm-locked select, .hm-locked label {
    cursor: not-allowed !important;
}
#hm-single-export {
    gap: 4px !important;
    padding: 0 !important;
    margin: 0 !important;
    background: transparent !important;
    border: none !important;
}
/* --- 01 // IMPORT minimalista (titolo + '+' + griglia 6 metadati solo a file caricato) --- */
#hm-import-head {
    align-items: center !important;
    justify-content: space-between !important;
    flex-wrap: nowrap !important;
    gap: 6px !important;
    border-bottom: 1px solid #1e2026 !important;
    padding-bottom: 3px !important;
}
#hm-sec-import:not(:has(.hm-meta-grid)) #hm-import-head {
    border-bottom: none !important;
    padding-bottom: 0 !important;
}
#hm-import-head .hm-sec {
    border-bottom: none !important;
    padding-bottom: 0 !important;
}
#hm-import-add-btn {
    flex: 0 0 26px !important;
    min-width: 26px !important;
    max-width: 26px !important;
    height: 22px !important;
    padding: 0 !important;
    margin: 0 !important;
}
#hm-import-add-btn button, button#hm-import-add-btn {
    width: 100% !important;
    height: 22px !important;
    min-height: 22px !important;
    padding: 0 !important;
    background: #13151a !important;
    border: 1px solid var(--mg-line-hi) !important;
    border-radius: 2px !important;
    color: #99b4ff !important;
    font-family: var(--mg-mono) !important;
    font-size: 15px !important;
    font-weight: 700 !important;
    line-height: 1 !important;
}
#hm-import-add-btn button:hover, button#hm-import-add-btn:hover {
    background: var(--mg-blue) !important;
    border-color: #3b67ff !important;
    color: #ffffff !important;
}
#hm-import-info {
    padding: 0 !important;
    margin: 0 !important;
    background: transparent !important;
    border: none !important;
    min-height: 0 !important;
}
/* Gradio lascia il block_padding sul contenitore interno anche con padding=False */
#hm-import-info .html-container, #hm-batch-list .html-container {
    padding: 0 !important;
}
#hm-import-info:not(:has(.hm-meta-grid)) {
    display: none !important;
}
.hm-meta-grid {
    display: flex;
    flex-direction: column;
    gap: 3px;
}
.hm-meta-pair {
    display: grid;
    grid-template-columns: 1.4fr 0.6fr;
    gap: 3px 5px;
}
.hm-meta-trio {
    display: grid;
    grid-template-columns: 0.9fr 0.7fr 1.4fr;
    gap: 3px 5px;
}
.hm-meta-row {
    display: flex;
    flex-direction: column;
    gap: 0;
    background: var(--mg-well);
    border: 1px solid #1f2128;
    border-radius: 2px;
    padding: 2px 5px;
    min-width: 0;
}
.hm-mk {
    font-family: var(--mg-mono);
    font-size: 8.5px;
    font-weight: 700;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: #7c8191;
    line-height: 1.1;
}
.hm-mv {
    font-family: var(--mg-mono);
    font-size: 10.5px;
    font-weight: 600;
    color: #e8ecf4;
    line-height: 1.2;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}
.hm-mv-file {
    color: #ffffff;
    font-weight: 700;
}
/* --- Sezione Batch in 04 // EXPORT --- */
#hm-sec-export.hm-drop-target {
    border-color: var(--mg-blue) !important;
    box-shadow: 0 0 0 1px rgba(36, 84, 255, 0.55), inset 0 0 18px rgba(36, 84, 255, 0.14) !important;
}
#hm-batch-head {
    align-items: center !important;
    justify-content: space-between !important;
    flex-wrap: nowrap !important;
    gap: 4px !important;
    margin-top: 2px !important;
    padding-top: 4px !important;
    border-top: 1px solid #1e2026 !important;
}
.hm-batch-lbl {
    padding: 0 !important;
    margin: 0 !important;
    background: transparent !important;
    border: none !important;
    min-height: 0 !important;
}
.hm-batch-lbl p {
    margin: 0 !important;
    font-family: var(--mg-mono) !important;
    font-size: 10px !important;
    font-weight: 700 !important;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    color: #88a6ff !important;
}
#hm-batch-head button {
    padding: 2px 7px !important;
    min-height: 24px !important;
    font-family: var(--mg-mono) !important;
    font-size: 10.5px !important;
    white-space: nowrap !important;
}
#hm-batch-list {
    padding: 0 !important;
    margin: 0 !important;
    background: transparent !important;
    border: none !important;
    min-height: 0 !important;
}
.hm-batch-empty {
    background: var(--mg-well);
    border: 1px dashed #262932;
    border-radius: 2px;
    padding: 5px 7px;
    font-family: var(--mg-mono);
    font-size: 10px;
    color: #787d8c;
    text-align: center;
}
.hm-batch-wrap {
    background: var(--mg-well);
    border: 1px solid #24262e;
    border-radius: 2px;
    padding: 4px 6px;
    display: flex;
    flex-direction: column;
    gap: 3px;
}
.hm-batch-summary {
    font-family: var(--mg-mono);
    font-size: 10px;
    font-weight: 700;
    color: #9bb4ff;
    letter-spacing: 0.04em;
    border-bottom: 1px solid #1b1d24;
    padding-bottom: 2px;
}
.hm-batch-items {
    max-height: 68px;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 2px;
}
.hm-bitem {
    display: flex;
    align-items: center;
    gap: 5px;
    font-family: var(--mg-mono);
    font-size: 10.5px;
    color: #d7dbe6;
    line-height: 1.25;
    min-width: 0;
}
.hm-bico {
    flex: 0 0 auto;
    font-size: 10px;
}
.hm-bname {
    flex: 1 1 auto;
    min-width: 0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    color: #f0f3fa;
}
.hm-bsub {
    flex: 0 1 auto;
    max-width: 118px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 9.5px;
    color: #848998;
}
.hm-bitem-completata .hm-bsub { color: var(--mg-green); }
.hm-bitem-errore .hm-bsub { color: #ff6b78; }
.hm-bitem-in_corso .hm-bsub { color: #88a6ff; }
#hm-batch-run-btn button, button#hm-batch-run-btn {
    font-family: var(--mg-mono) !important;
    font-size: 11px !important;
    text-transform: uppercase !important;
    letter-spacing: 0.05em !important;
    white-space: nowrap !important;
}
#hm-batch-run-btn button:disabled, button#hm-batch-run-btn:disabled {
    background: #13151b !important;
    border-color: #262830 !important;
    color: #5f6370 !important;
    cursor: not-allowed !important;
    opacity: 1 !important;
}
.hm-vec-overlay {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    pointer-events: none;
    z-index: 15;
    overflow: hidden;
    display: none;
}
#hm-frame.hm-hover-marker, #hm-frame.hm-hover-marker img {
    cursor: pointer !important;
}
.hm-vec-pin.hm-hovered circle {
    stroke: #ffe082;
    stroke-width: 2.5;
}
.hm-vec-badge.hm-hovered circle:first-child {
    stroke: #ffffff;
    stroke-width: 2.4;
}
.hm-empty-state {
    position: absolute;
    inset: 0;
    z-index: 18;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 24px;
    background:
        radial-gradient(circle at 50% 42%, rgba(36, 84, 255, 0.08), transparent 58%),
        radial-gradient(rgba(255, 255, 255, 0.055) 1px, transparent 1px);
    background-size: 100% 100%, 24px 24px;
    background-position: 0 0, 12px 12px;
}
.hm-empty-card {
    position: relative;
    width: min(380px, 100%);
    min-height: 230px;
    padding: 34px 36px 38px;
    background: rgba(11, 12, 15, 0.94);
    border: 1px dashed #3a3d47;
    border-radius: 2px;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    text-align: center;
    gap: 22px;
    cursor: pointer;
    user-select: none;
    transition: border-color 0.16s ease, background-color 0.16s ease, box-shadow 0.16s ease;
    outline: none;
}
.hm-empty-card:hover, .hm-empty-card:focus-visible {
    border-color: var(--mg-blue);
    background: rgba(13, 20, 42, 0.92);
    box-shadow: 0 0 0 1px rgba(36, 84, 255, 0.35), 0 14px 40px rgba(0, 0, 0, 0.65);
}
.hm-empty-card .hm-ec {
    position: absolute;
    width: 10px;
    height: 10px;
    border-color: #4f5463;
    border-style: solid;
    border-width: 0;
    pointer-events: none;
    transition: border-color 0.16s ease;
}
.hm-empty-card:hover .hm-ec, .hm-empty-card:focus-visible .hm-ec {
    border-color: var(--mg-blue-hi);
}
.hm-empty-card .hm-ec-tl { top: -1px; left: -1px; border-top-width: 2px; border-left-width: 2px; }
.hm-empty-card .hm-ec-tr { top: -1px; right: -1px; border-top-width: 2px; border-right-width: 2px; }
.hm-empty-card .hm-ec-bl { bottom: -1px; left: -1px; border-bottom-width: 2px; border-left-width: 2px; }
.hm-empty-card .hm-ec-br { bottom: -1px; right: -1px; border-bottom-width: 2px; border-right-width: 2px; }
.hm-empty-title {
    font-family: var(--mg-mono);
    font-size: 13px;
    font-weight: 700;
    letter-spacing: 0.12em;
    color: #d7dbe6;
    line-height: 1.3;
    transition: color 0.16s ease;
}
.hm-empty-card:hover .hm-empty-title, .hm-empty-card:focus-visible .hm-empty-title {
    color: #ffffff;
}
.hm-empty-plus {
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--mg-blue-hi);
    transition: color 0.16s ease, transform 0.18s ease, filter 0.18s ease;
}
.hm-empty-card:hover .hm-empty-plus, .hm-empty-card:focus-visible .hm-empty-plus {
    color: #ffffff;
    transform: scale(1.06);
    filter: drop-shadow(0 0 12px rgba(107, 142, 255, 0.45));
}
/* --- Barra di caricamento unica centrata nella preview video (Stile MONOGRID) --- */
#hm-frame:has([data-testid="status-tracker"]:not(.hide)) .hm-empty-state {
    opacity: 0 !important;
    visibility: hidden !important;
    pointer-events: none !important;
    transition: none !important;
}
#hm-frame [data-testid="status-tracker"],
#hm-preview [data-testid="status-tracker"] {
    position: absolute !important;
    inset: 0 !important;
    z-index: 40 !important;
    display: flex !important;
    flex-direction: column !important;
    align-items: center !important;
    justify-content: center !important;
    gap: 10px !important;
    padding: 24px !important;
    background: rgba(5, 6, 8, 0.88) !important;
    backdrop-filter: blur(3px);
    border: none !important;
    border-radius: 0 !important;
    box-shadow: none !important;
}
#hm-frame [data-testid="status-tracker"].hide,
#hm-preview [data-testid="status-tracker"].hide {
    opacity: 0 !important;
    pointer-events: none !important;
}
#hm-frame [data-testid="status-tracker"].generating,
#hm-preview [data-testid="status-tracker"].generating {
    border: none !important;
    animation: none !important;
}
#hm-frame [data-testid="status-tracker"] .eta-bar,
#hm-preview [data-testid="status-tracker"] .eta-bar {
    display: none !important;
}
#hm-frame [data-testid="status-tracker"] .progress-level,
#hm-preview [data-testid="status-tracker"] .progress-level {
    width: min(400px, 84%) !important;
    padding: 18px 22px 16px !important;
    background: rgba(11, 12, 15, 0.96) !important;
    border: 1px solid var(--mg-line-hi) !important;
    border-radius: 2px !important;
    box-shadow: 0 12px 36px rgba(0, 0, 0, 0.65) !important;
    display: flex !important;
    flex-direction: column !important;
    align-items: stretch !important;
    gap: 10px !important;
}
#hm-frame [data-testid="status-tracker"] .progress-level-inner,
#hm-preview [data-testid="status-tracker"] .progress-level-inner {
    margin: 0 !important;
    font-family: var(--mg-mono) !important;
    font-size: 11.5px !important;
    font-weight: 600 !important;
    letter-spacing: 0.04em !important;
    color: var(--mg-ink) !important;
    text-align: center !important;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}
#hm-frame [data-testid="status-tracker"] .progress-bar-wrap,
#hm-preview [data-testid="status-tracker"] .progress-bar-wrap {
    width: 100% !important;
    height: 10px !important;
    background: var(--mg-well) !important;
    border: 1px solid #2e3240 !important;
    border-radius: 1px !important;
    overflow: hidden !important;
}
#hm-frame [data-testid="status-tracker"] .progress-bar,
#hm-preview [data-testid="status-tracker"] .progress-bar {
    background: linear-gradient(90deg, var(--mg-blue) 0%, var(--mg-blue-hi) 100%) !important;
    box-shadow: 0 0 10px rgba(36, 84, 255, 0.55) !important;
}
#hm-frame [data-testid="status-tracker"] .meta-text,
#hm-frame [data-testid="status-tracker"] .meta-text-center,
#hm-preview [data-testid="status-tracker"] .meta-text,
#hm-preview [data-testid="status-tracker"] .meta-text-center {
    position: static !important;
    inset: auto !important;
    transform: none !important;
    padding: 0 !important;
    background: transparent !important;
    font-family: var(--mg-mono) !important;
    font-size: 11px !important;
    letter-spacing: 0.05em !important;
    color: var(--mg-muted) !important;
    text-align: center !important;
}
#hm-frame [data-testid="status-tracker"] .loading,
#hm-preview [data-testid="status-tracker"] .loading {
    font-family: var(--mg-mono) !important;
    font-size: 11.5px !important;
    color: var(--mg-ink) !important;
}
#hm-frame [data-testid="status-tracker"] svg path,
#hm-preview [data-testid="status-tracker"] svg path {
    fill: var(--mg-blue-hi) !important;
}
#hm-preview .wrap:not([data-testid="status-tracker"]), #hm-preview .video-container {
    background: var(--mg-well) !important;
    overflow: hidden !important;
}
#hm-preview .controls {
    position: relative !important;
    z-index: 20 !important;
}
#hm-frame.hm-panning, #hm-frame.hm-panning img,
#hm-preview.hm-panning, #hm-preview.hm-panning video {
    cursor: grabbing !important;
}
.hm-zoom-hud {
    position: absolute;
    top: 6px;
    right: 6px;
    z-index: 30;
    display: none;
    align-items: center;
    gap: 6px;
    background: rgba(5, 6, 8, 0.92);
    border: 1px solid var(--mg-blue);
    border-radius: 2px;
    padding: 3px 7px;
    font-family: var(--mg-mono);
    font-size: 11px;
    font-weight: 700;
    color: #ffffff;
    user-select: none;
}
.hm-zoom-reset {
    background: #0d183f;
    border: 1px solid var(--mg-blue);
    border-radius: 2px;
    color: #99b4ff;
    font-family: var(--mg-mono);
    font-size: 10px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    padding: 1px 6px;
    cursor: pointer;
}
.hm-zoom-reset:hover {
    background: var(--mg-blue);
    color: #ffffff;
}
#hm-frame img {
    max-height: calc(var(--hm-view-h, 70vh) - 4px) !important;
    width: auto !important;
    height: auto !important;
    max-width: 100% !important;
    object-fit: contain !important;
    cursor: crosshair !important;
}
#hm-preview video {
    max-height: calc(var(--hm-view-h, 70vh) - 4px) !important;
    width: 100% !important;
    object-fit: contain !important;
    background: var(--mg-well) !important;
}
#hm-tool-row, #hm-kf-row, #hm-queue-row, #hm-prompt-row, #hm-export-bar {
    gap: 4px !important;
    align-items: center !important;
}
#hm-queue-row button, #hm-kf-row button, #hm-tool-row button, #hm-prompt-row button, #hm-export-bar button {
    padding: 4px 7px !important;
}
#hm-point-target {
    font: 11px/1.2 var(--mg-mono);
    color: #fff;
    background: var(--mg-blue);
    border-radius: 3px;
    cursor: pointer;
    width: 100%;
}
#hm-point-target:disabled {
    background: transparent;
    color: #acb6c8;
    cursor: default;
}
#hm-timeline-box {
    position: relative !important;
    background: var(--mg-surface) !important;
    border: 1px solid var(--mg-line) !important;
    border-radius: 2px !important;
    padding: 6px 8px 6px !important;
    gap: 0 !important;
}
#hm-timeline-box > *,
#hm-timeline-box .block,
#hm-frame-slider,
#hm-frame-slider > .wrap,
#hm-transport-host,
#hm-transport-host .html-container,
#hm-transport-host .prose {
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
}
#hm-frame-slider {
    padding: 0 !important;
    margin: 0 !important;
}
#hm-frame-slider .head {
    align-items: center !important;
    min-height: 24px !important;
}
#hm-transport-host {
    position: absolute !important;
    top: 6px !important;
    left: 50% !important;
    transform: translateX(-50%) !important;
    width: max-content !important;
    max-width: max-content !important;
    min-width: 0 !important;
    flex: 0 0 auto !important;
    padding: 0 !important;
    margin: 0 !important;
    min-height: 0 !important;
    z-index: 4 !important;
    pointer-events: none !important;
}
#hm-transport-host .html-container,
#hm-transport-host .prose {
    padding: 0 !important;
    margin: 0 !important;
    min-height: 0 !important;
    pointer-events: none !important;
}
#hm-transport-bar {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    background: transparent;
    border: none;
    border-radius: 0;
    padding: 0;
    pointer-events: auto;
}
#hm-transport-bar.hm-locked {
    opacity: 0.36;
    filter: saturate(0.2);
    pointer-events: none;
}
.hm-transport-group {
    display: inline-flex;
    align-items: center;
    gap: 4px;
}
.hm-tbtn {
    appearance: none;
    background: var(--mg-well);
    border: 1px solid var(--mg-line);
    border-radius: 2px;
    color: var(--mg-text);
    font-family: var(--mg-mono);
    font-size: 11px;
    font-weight: 600;
    line-height: 1;
    height: 24px;
    min-width: 32px;
    padding: 0 7px;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    transition: background 0.12s ease, border-color 0.12s ease, color 0.12s ease;
}
.hm-tbtn:hover:not(:disabled) {
    background: #1a1f2e;
    border-color: #4f5b78;
    color: #ffffff;
}
.hm-tbtn.is-active {
    background: var(--mg-blue);
    border-color: #3b67ff;
    color: #ffffff;
}
.hm-tbtn:disabled {
    opacity: 0.35;
    cursor: default;
}
.hm-tbtn-play {
    min-width: 40px;
}
.hm-tbtn-kf {
    gap: 3px;
    padding: 0 6px;
}
.hm-tbtn-icon {
    display: block;
    flex: 0 0 auto;
}
#hm-kf-markers {
    position: absolute;
    height: 0;
    pointer-events: none;
    z-index: 6;
}
.hm-kf-dot {
    position: absolute;
    top: 0;
    transform: translate(-50%, -50%);
    width: 11px;
    height: 11px;
    padding: 0;
    border-radius: 999px;
    background: #38bdf8;
    border: 1.5px solid #0b0c0f;
    box-shadow: 0 0 0 1px var(--hm-kf-glow, rgba(56, 189, 248, 0.55));
    cursor: pointer;
    pointer-events: auto;
    transition: transform 0.1s ease, box-shadow 0.1s ease;
}
.hm-kf-dot:hover {
    transform: translate(-50%, -50%) scale(1.32);
    box-shadow: 0 0 0 2px #ffffff;
}
.hm-kf-dot.is-current {
    border-color: #ffffff;
    box-shadow: 0 0 0 2px #f59e0b, 0 0 0 3.5px #0b0c0f;
    transform: translate(-50%, -50%) scale(1.22);
    z-index: 2;
}
#hm-frame-slider span, #hm-frame-slider label {
    font-family: var(--mg-mono) !important;
    font-size: 10.5px !important;
    letter-spacing: 0.06em !important;
    text-transform: uppercase !important;
    color: var(--mg-muted) !important;
}
/* segmented controls netti a singola riga (stile Swiss grid) */
#hm-stab .wrap {
    flex-wrap: nowrap !important;
    gap: 3px !important;
}
#hm-view-mode .wrap {
    display: grid !important;
    grid-template-columns: repeat(7, auto) !important;
    column-gap: 3px !important;
    row-gap: 2px !important;
    align-items: end !important;
    flex-wrap: nowrap !important;
    width: max-content !important;
}
#hm-view-mode .wrap::before,
#hm-view-mode .wrap::after {
    grid-row: 1 !important;
    font-family: var(--mg-mono) !important;
    font-size: 9px !important;
    font-weight: 700 !important;
    line-height: 1.1 !important;
    letter-spacing: 0.14em !important;
    text-transform: uppercase !important;
    text-align: center !important;
    padding: 0 4px 2px 4px !important;
    margin-bottom: 1px !important;
    pointer-events: none !important;
    user-select: none !important;
}
#hm-view-mode .wrap::before {
    content: "SAM";
    grid-column: 2 / 5 !important;
    margin-left: 12px !important;
    color: var(--mg-blue-hi) !important;
    border-bottom: 1px solid rgba(107, 142, 255, 0.45) !important;
}
#hm-view-mode .wrap::after {
    content: "REFINE";
    grid-column: 5 / 8 !important;
    margin-left: 12px !important;
    color: #d8b46e !important;
    border-bottom: 1px solid rgba(216, 180, 110, 0.45) !important;
}
#hm-stab label, #hm-view-mode label {
    flex: 1 1 0 !important;
    justify-content: center !important;
    white-space: nowrap !important;
    padding: 4px 6px !important;
    font-family: var(--mg-mono) !important;
    font-size: 11px !important;
    letter-spacing: 0.02em;
}
#hm-view-mode label {
    grid-row: 2 !important;
    flex: 0 0 auto !important;
    padding: 4px 10px !important;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    position: relative !important;
}
#hm-view-mode label:nth-of-type(1) { grid-column: 1 !important; }
#hm-view-mode label:nth-of-type(2) { grid-column: 2 !important; margin-left: 12px !important; }
#hm-view-mode label:nth-of-type(3) { grid-column: 3 !important; }
#hm-view-mode label:nth-of-type(4) { grid-column: 4 !important; }
#hm-view-mode label:nth-of-type(5) { grid-column: 5 !important; margin-left: 12px !important; }
#hm-view-mode label:nth-of-type(6) { grid-column: 6 !important; }
#hm-view-mode label:nth-of-type(7) { grid-column: 7 !important; }
#hm-view-mode label:nth-of-type(2)::before,
#hm-view-mode label:nth-of-type(5)::before {
    content: "";
    position: absolute;
    left: -7px;
    top: -12px;
    bottom: 0;
    width: 1px;
    background: var(--mg-line);
    pointer-events: none;
}
#hm-stab label input[type="radio"],
#hm-view-mode label input[type="radio"] {
    display: none !important;
}
#hm-reset-btn button, button#hm-reset-btn {
    background: #2b0f14 !important;
    border-color: #b82534 !important;
    color: #ffd6d9 !important;
    white-space: nowrap !important;
}
#hm-reset-btn button:hover, button#hm-reset-btn:hover {
    background: #c92a38 !important;
    border-color: var(--mg-red) !important;
    color: #ffffff !important;
}
#hm-run-btn button, button#hm-run-btn,
#hm-track-btn button, button#hm-track-btn,
#hm-sam-btn button, button#hm-sam-btn {
    font-family: var(--mg-mono) !important;
    text-transform: uppercase !important;
    letter-spacing: 0.05em !important;
    white-space: nowrap !important;
}
#hm-run-btn button:disabled, button#hm-run-btn:disabled {
    background: #13151b !important;
    border-color: #262830 !important;
    color: #5f6370 !important;
    cursor: not-allowed !important;
    opacity: 1 !important;
}
#hm-stop-btn button:hover, button#hm-stop-btn:hover {
    background: #2b0f14 !important;
    border-color: var(--mg-red) !important;
    color: #ffd6d9 !important;
}
/* menu a tendina sempre scuri e ad alto contrasto */
ul.options, .options, .dropdown-menu {
    background: #0b0c0f !important;
    border: 1px solid var(--mg-line-hi) !important;
    border-radius: 2px !important;
    color: #f5f7fa !important;
}
ul.options li:hover, ul.options li.selected {
    background: #0d183f !important;
    color: #ffffff !important;
}
#hm-drop-overlay {
    position: fixed;
    inset: 0;
    z-index: 9999;
    display: none;
    align-items: center;
    justify-content: center;
    background: rgba(0, 0, 0, 0.86);
    pointer-events: none;
}
#hm-drop-overlay.active {
    display: flex;
}
.hm-drop-box {
    border: 1px solid var(--mg-blue);
    background: rgba(11, 12, 15, 0.98);
    border-radius: 2px;
    padding: 28px 42px;
    text-align: center;
    color: #ffffff;
    display: flex;
    flex-direction: column;
    gap: 8px;
}
.hm-drop-box strong {
    font-family: var(--mg-mono);
    font-size: 16px;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: #88a6ff;
}
.hm-drop-box span {
    font-size: 12.5px;
    color: var(--mg-muted);
}
.hm-hint {
    padding: 0 !important;
    margin: 0 !important;
    background: transparent !important;
    border: none !important;
    min-height: 0 !important;
}
.hm-hint p {
    margin: 0 !important;
    font-family: var(--mg-mono) !important;
    font-size: 10.5px !important;
    color: #7c808e !important;
}
/* scrollbar minimale nera */
::-webkit-scrollbar { width: 7px; height: 7px; }
::-webkit-scrollbar-track { background: #000000; }
::-webkit-scrollbar-thumb { background: #2e2f34; border-radius: 1px; }
::-webkit-scrollbar-thumb:hover { background: #2454ff; }

/* --- Aggiornamenti: pulsante in alto, finestra modale con note di rilascio, blocco 04 in Impostazioni --- */
#hm-update-btn {
    flex: 0 0 auto !important;
    min-width: 150px !important;
    height: 36px !important;
    margin: 0 !important;
}
#hm-update-btn button, button#hm-update-btn {
    height: 36px !important;
    min-height: 36px !important;
    padding: 0 12px !important;
    background: #0f1a08 !important;
    border: 1px solid var(--mg-green) !important;
    border-radius: 2px !important;
    color: var(--mg-green) !important;
    font-family: var(--mg-mono) !important;
    font-size: 11px !important;
    font-weight: 700 !important;
    letter-spacing: 0.06em !important;
    text-transform: uppercase !important;
    white-space: nowrap !important;
}
#hm-update-btn button:hover, button#hm-update-btn:hover {
    background: #16260c !important;
    color: #ffffff !important;
}
#hm-welcome-modal.hide,
#hm-welcome-modal[hidden] {
    display: none !important;
    pointer-events: none !important;
    backdrop-filter: none !important;
}
#hm-welcome-modal:not(.hide):not([hidden]) {
    position: fixed !important;
    inset: 0 !important;
    z-index: 9050 !important;
    background: rgba(0, 0, 0, 0.82) !important;
    backdrop-filter: blur(2px);
    display: flex !important;
    align-items: center !important;
    justify-content: center !important;
    padding: 18px !important;
    margin: 0 !important;
    width: 100vw !important;
    max-width: 100vw !important;
    height: 100vh !important;
    border: none !important;
}
#hm-welcome-card {
    flex: 0 0 auto !important;
    width: min(720px, 95vw) !important;
    max-height: 90vh !important;
    overflow-y: auto !important;
    background: var(--mg-surface) !important;
    border: 1px solid var(--mg-line-hi) !important;
    border-radius: 2px !important;
    padding: 12px 14px !important;
    gap: 8px !important;
    box-shadow: 0 18px 60px rgba(0, 0, 0, 0.85) !important;
}
#hm-welcome-head {
    align-items: center !important;
    min-height: 34px !important;
    border-bottom: 1px solid var(--mg-line) !important;
    padding-bottom: 8px !important;
}
#hm-welcome-intro {
    font-size: 13px !important;
    line-height: 1.5 !important;
    color: #cfd4e0 !important;
}
#hm-welcome-models label {
    font-size: 12.5px !important;
}
.hm-welcome-info {
    justify-content: flex-start !important;
    gap: 6px 16px !important;
    color: #aab0bf;
}
.hm-welcome-info b {
    color: #ffffff;
}
#hm-welcome-msg {
    font-size: 12px !important;
    color: #aab0bf !important;
    min-height: 18px !important;
}
#hm-welcome-actions {
    justify-content: flex-end !important;
    gap: 8px !important;
}
#hm-update-modal.hide,
#hm-update-modal[hidden] {
    display: none !important;
    pointer-events: none !important;
    backdrop-filter: none !important;
}
#hm-update-modal:not(.hide):not([hidden]) {
    position: fixed !important;
    inset: 0 !important;
    z-index: 9100 !important;
    background: rgba(0, 0, 0, 0.82) !important;
    backdrop-filter: blur(2px);
    display: flex !important;
    align-items: center !important;
    justify-content: center !important;
    padding: 18px !important;
    margin: 0 !important;
    width: 100vw !important;
    max-width: 100vw !important;
    height: 100vh !important;
    border: none !important;
}
#hm-update-card {
    flex: 0 0 auto !important;
    width: min(660px, 95vw) !important;
    max-height: 88vh !important;
    overflow-y: auto !important;
    background: var(--mg-surface) !important;
    border: 1px solid var(--mg-line-hi) !important;
    border-radius: 2px !important;
    padding: 12px 14px !important;
    gap: 9px !important;
    box-shadow: 0 18px 60px rgba(0, 0, 0, 0.85) !important;
}
#hm-update-head {
    align-items: center !important;
    min-height: 34px !important;
    border-bottom: 1px solid var(--mg-line) !important;
    padding-bottom: 8px !important;
}
.hm-modal-title .hm-dot.hm-dot-upd {
    background: var(--mg-green);
    box-shadow: 0 0 8px rgba(117, 243, 72, 0.7);
}
.hm-upd-info {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px 10px;
    font-family: var(--mg-mono);
    font-size: 11px;
    letter-spacing: 0.04em;
    color: #aab0bf;
}
.hm-upd-ver b {
    color: #ffffff;
    font-size: 13px;
}
.hm-upd-new b {
    color: var(--mg-green);
}
.hm-upd-arrow {
    color: #6c7080;
}
.hm-upd-when {
    margin-left: auto;
    color: #7d8293;
}
.hm-upd-when a, .hm-upd-cur a {
    color: #88a6ff;
    text-decoration: none;
}
#hm-update-notes-wrap {
    max-height: 46vh !important;
    overflow-y: auto !important;
}
#hm-update-notes {
    font-size: 13px !important;
    line-height: 1.5 !important;
}
#hm-update-notes h2 {
    font-family: var(--mg-mono) !important;
    font-size: 12px !important;
    letter-spacing: 0.08em !important;
    color: var(--mg-green) !important;
    margin: 10px 0 4px !important;
    padding: 0 !important;
    border: none !important;
}
#hm-update-notes h2:first-child {
    margin-top: 2px !important;
}
#hm-update-notes h3 {
    font-family: var(--mg-mono) !important;
    font-size: 11px !important;
    letter-spacing: 0.08em !important;
    text-transform: uppercase !important;
    color: #cfd4e0 !important;
    margin: 8px 0 2px !important;
}
#hm-update-notes ul {
    margin: 2px 0 4px 18px !important;
}
#hm-update-msg {
    font-size: 12px !important;
    color: #aab0bf !important;
    min-height: 18px !important;
}
#hm-update-actions {
    justify-content: flex-end !important;
    gap: 8px !important;
}
.hm-st-warn {
    color: var(--mg-green);
    font-family: var(--mg-mono);
    font-size: 10.5px;
    font-weight: 700;
    letter-spacing: 0.04em;
}
.hm-upd-cur {
    font-family: var(--mg-mono);
    font-size: 10.5px;
    color: #aab0bf;
}
.hm-upd-cur b {
    color: #ffffff;
}
"""


def _gpu_badge_text() -> str:
    if not torch.cuda.is_available():
        return "CPU MODE"
    name = torch.cuda.get_device_name(0).replace("NVIDIA GeForce ", "").replace("NVIDIA ", "")
    try:
        total_gb = torch.cuda.get_device_properties(0).total_memory / (1024 ** 3)
        return f"GPU · {name.upper()} · {total_gb:.0f} GB"
    except Exception:  # noqa: BLE001
        return f"GPU · {name.upper()}"


def build_ui() -> gr.Blocks:
    gpu_badge = _gpu_badge_text()
    init_statuses = all_model_statuses()
    sam_ready = init_statuses[0].installed
    with gr.Blocks(title="MONOMATTE", fill_width=True) as demo:
        sid = gr.State(None)
        with gr.Row(elem_id="hm-topbar", equal_height=True):
            gr.HTML(
                f"<div id='hm-header'>"
                f"  <div class='hm-brand'>"
                f"    <span class='hm-dot'></span>"
                f"    <span class='hm-title'>MONOMATTE</span>"
                f"    <span class='hm-badge'>v{__version__}</span>"
                f"  </div>"
                f"  <div class='hm-meta'>"
                f"    <span class='hm-gpu'>{gpu_badge}</span>"
                f"  </div>"
                f"</div>",
                elem_id="hm-header-wrap",
                padding=False,
            )
            update_btn = gr.Button(
                "● aggiornamento",
                size="sm",
                elem_id="hm-update-btn",
                visible=False,
                scale=0,
                min_width=150,
            )
            settings_btn = gr.Button(
                "⚙",
                size="sm",
                elem_id="hm-settings-btn",
                elem_classes=[] if sam_ready else ["hm-needs-sam"],
                scale=0,
                min_width=36,
            )
        with gr.Row(equal_height=False, elem_id="hm-workspace"):
            with gr.Column(elem_id="hm-sidebar", scale=3, min_width=326):
                # --- 01 // IMPORT ---
                with gr.Column(elem_classes="hm-card", elem_id="hm-sec-import"):
                    with gr.Row(elem_id="hm-import-head", equal_height=True):
                        gr.Markdown("01 // Import", elem_classes="hm-sec")
                        import_add_btn = gr.Button("+", size="sm", elem_id="hm-import-add-btn",
                                                   scale=0, min_width=26)
                    import_info_html = gr.HTML("", elem_id="hm-import-info", padding=False)

                # --- 02 // MASK ---
                with gr.Column(elem_classes=["hm-card", "hm-locked"], elem_id="hm-sec-mask"):
                    gr.Markdown("02 // Mask", elem_classes="hm-sec")
                    with gr.Row(elem_id="hm-prompt-row"):
                        prompt = gr.Textbox(value="person", show_label=False, container=False,
                                            placeholder="Prompt SAM 3 (es. person, sunglasses lenses)", scale=4, max_lines=1)
                        thr = gr.Number(value=0.5, minimum=0.1, maximum=0.95, step=0.05, precision=2,
                                        show_label=False, container=False, scale=1, min_width=58)
                        detect_btn = gr.Button("Rileva", size="sm", elem_id="hm-detect-btn", scale=1, min_width=56)
                    with gr.Row(elem_id="hm-tool-row"):
                        reset_btn = gr.Button("Cancella tutto", size="sm", elem_id="hm-reset-btn", scale=1, min_width=112)
                        gr.HTML('<button type="button" id="hm-point-target" disabled>'
                                'Clic destro sul numero per fissare i punti</button>', padding=False, min_width=130)
                    with gr.Accordion("Mask Filters", open=False):
                        gap_px = gr.Slider(0, 40, value=0, step=1,
                                           label="Despot")
                        with gr.Row():
                            mask_erode_px = gr.Slider(0, 40, value=0, step=1, label="Erode (px)")
                            mask_dilate_px = gr.Slider(0, 40, value=0, step=1, label="Dilate (px)")
                        mask_smooth_px = gr.Slider(0, 20, value=0, step=1, label="Smooth bordo (px)")
                    track_btn = gr.Button("Traccia Roto SAM", variant="primary",
                                          elem_id="hm-track-btn")

                # --- 03 // REFINE ---
                with gr.Column(elem_classes=["hm-card", "hm-locked"], elem_id="hm-sec-refine"):
                    gr.Markdown("03 // Refine", elem_classes="hm-sec")
                    engine = gr.Dropdown(ENGINE_CHOICES, value="vitmatte", label="Motore")
                    engine_note = gr.Markdown("", elem_classes="hm-note")
                    with gr.Accordion("Avanzate", open=False):
                        work = gr.Dropdown(WORK_CHOICES, value="native", label="Risoluzione")
                        stabilize = gr.Radio(STAB_CHOICES, value=2, label="Anti-flicker bordi (raggio frame)",
                                             elem_id="hm-stab")
                        with gr.Row():
                            erode = gr.Slider(0, 40, value=3, step=1, label="Erode")
                            dilate = gr.Slider(0, 40, value=3, step=1, label="Dilate")
                        with gr.Column(elem_id="hm-trimap-box") as trimap_box:
                            tri_adapt = gr.Slider(0, 10, value=0, step=0.5, label="Banda adattiva (% oggetto)",
                                                  elem_id="hm-tri-adapt")
                            gr.Markdown(
                                "Allarga la zona che ViTMatte ricalcola attorno al bordo, in proporzione all'oggetto. "
                                "Si somma a Erode (interno) e Dilate (esterno): controllala nella vista **Trimap**.",
                                elem_classes="hm-note",
                            )
                        warmup = gr.Slider(0, 30, value=10, step=1, label="Warmup frame rif. (MatAnyone)")

                # --- 04 // EXPORT ---
                with gr.Column(elem_classes="hm-card", elem_id="hm-sec-export"):
                    gr.Markdown("04 // Export", elem_classes="hm-sec")
                    with gr.Column(elem_id="hm-single-export", elem_classes="hm-locked"):
                        sam_btn = gr.Button("Esporta Roto SAM", variant="primary", elem_id="hm-sam-btn")
                        refine_btn = gr.Button("Esporta Alpha rifinito", variant="primary",
                                               elem_id="hm-run-btn", interactive=False)
                    with gr.Row(elem_id="hm-export-bar", elem_classes="hm-locked"):
                        stop_btn = gr.Button("Stop", variant="secondary", size="sm", elem_id="hm-stop-btn",
                                             scale=1, min_width=48)
                        open_btn = gr.Button("Apri", variant="secondary", size="sm", scale=1, min_width=48)
                    with gr.Row(elem_id="hm-batch-head", equal_height=True):
                        gr.Markdown("Batch", elem_classes="hm-batch-lbl")
                        batch_add_files_btn = gr.Button("+ File", size="sm", elem_id="hm-batch-add-files",
                                                        scale=0, min_width=58)
                        batch_add_dir_btn = gr.Button("+ Cartella", size="sm", elem_id="hm-batch-add-dir",
                                                      scale=0, min_width=76)
                        batch_clear_btn = gr.Button("✕", size="sm", elem_id="hm-batch-clear",
                                                    interactive=False, scale=0, min_width=28)
                    batch_list_html = gr.HTML(_batch_list_html(None), elem_id="hm-batch-list", padding=False)
                    batch_run_btn = gr.Button("Avvia batch", variant="secondary", size="sm",
                                              elem_id="hm-batch-run-btn", interactive=False)

            with gr.Column(elem_id="hm-main", scale=8, min_width=440):
                with gr.Row(elem_id="hm-view-bar", elem_classes="hm-locked"):
                    with gr.Column(elem_id="hm-view-mode-wrap", scale=0, min_width=640):
                        view_mode = gr.Radio(
                            VIEW_CHOICES, value="mask", show_label=False, container=False,
                            elem_id="hm-view-mode",
                        )
                with gr.Column(elem_id="hm-viewer-stage"):
                    # Anche durante lo scorrimento evita la ricompressione WebP con perdita di Gradio.
                    frame_img = gr.Image(label="VIEWER", show_label=False, type="numpy", format="png",
                                         interactive=False, elem_id="hm-frame", buttons=[])
                    preview = gr.Video(label="VIDEO PREVIEW", show_label=False, interactive=False, loop=True,
                                       visible=False, elem_id="hm-preview")
                    overlay_html = gr.HTML("<div class='hm-ov-payload'></div>",
                                           elem_id="hm-overlay-data", padding=False)
                    kf_data_html = gr.HTML(_kf_dropdown(None),
                                           elem_id="hm-kf-data", padding=False)
                    empty_pick_btn = gr.Button("Scegli file", elem_id="hm-empty-pick-btn")
                    action_box = gr.Textbox(value="", show_label=False, container=False, elem_id="hm-action-box")
                    action_btn = gr.Button("act", elem_id="hm-action-btn")
                    drop_box = gr.Textbox(value="", show_label=False, container=False, elem_id="hm-drop-box")
                    drop_btn = gr.Button("drop", elem_id="hm-drop-btn")
                    undo_btn = gr.Button("undo", elem_id="hm-undo-btn")
                    redo_btn = gr.Button("redo", elem_id="hm-redo-btn")
                    jump_box = gr.Textbox(value="", show_label=False, container=False, elem_id="hm-jump-box")
                    jump_btn = gr.Button("jump", elem_id="hm-jump-btn")
                with gr.Column(elem_id="hm-timeline-box"):
                    frame_slider = gr.Slider(0, 1, value=0, step=1, label="Frame",
                                             interactive=False, elem_id="hm-frame-slider")
                    transport_html = gr.HTML(
                        "<div id='hm-transport-bar' class='hm-locked' inert aria-disabled='true'>"
                        "  <div class='hm-transport-group'>"
                        "    <button type='button' class='hm-tbtn' data-act='start' title='Inizio (Home)' aria-label='Inizio'>|&#9664;</button>"
                        "    <button type='button' class='hm-tbtn hm-tbtn-kf' data-act='prev-kf' title='Keyframe precedente' aria-label='Keyframe precedente'>"
                        "&#9664;<svg class='hm-tbtn-icon' viewBox='0 0 16 16' width='13' height='13' fill='none' stroke='currentColor' stroke-width='1.5' stroke-linecap='round' stroke-linejoin='round' aria-hidden='true'><circle cx='5.2' cy='8' r='2.7'/><path d='M7.9 8h6.4M11.6 8v2.3M13.8 8v1.7'/></svg>"
                        "</button>"
                        "    <button type='button' class='hm-tbtn' data-act='prev' title='Frame precedente (&#8592;)' aria-label='Frame precedente'>&#8249;</button>"
                        "    <button type='button' class='hm-tbtn hm-tbtn-play' data-act='play' title='Play / Pausa (Spazio)' aria-label='Play / Pausa'>&#9654;</button>"
                        "    <button type='button' class='hm-tbtn' data-act='next' title='Frame successivo (&#8594;)' aria-label='Frame successivo'>&#8250;</button>"
                        "    <button type='button' class='hm-tbtn hm-tbtn-kf' data-act='next-kf' title='Keyframe successivo' aria-label='Keyframe successivo'>"
                        "<svg class='hm-tbtn-icon' viewBox='0 0 16 16' width='13' height='13' fill='none' stroke='currentColor' stroke-width='1.5' stroke-linecap='round' stroke-linejoin='round' aria-hidden='true'><circle cx='5.2' cy='8' r='2.7'/><path d='M7.9 8h6.4M11.6 8v2.3M13.8 8v1.7'/></svg>&#9654;"
                        "</button>"
                        "    <button type='button' class='hm-tbtn' data-act='end' title='Fine (End)' aria-label='Fine'>&#9654;|</button>"
                        "  </div>"
                        "</div>",
                        elem_id="hm-transport-host", padding=False,
                    )

        # --- FINESTRA MODALE IMPOSTAZIONI MODELLI ---
        with gr.Column(visible=False, elem_id="hm-settings-modal") as settings_modal:
            with gr.Column(elem_id="hm-settings-card"):
                with gr.Row(elem_id="hm-settings-head"):
                    gr.HTML(
                        "<div class='hm-modal-title'><span class='hm-dot'></span>"
                        "<span>IMPOSTAZIONI // MODELLI E PERCORSI</span></div>",
                        padding=False,
                    )
                    settings_refresh_btn = gr.Button("↻", size="sm", elem_id="hm-settings-refresh", scale=0, min_width=34)
                    settings_close_btn = gr.Button("✕", size="sm", elem_id="hm-settings-close", scale=0, min_width=34)

                with gr.Column(elem_classes="hm-modal-block"):
                    gr.Markdown("01 // Cartella modelli (locale o NAS condiviso)", elem_classes="hm-sec")
                    with gr.Row():
                        models_dir_box = gr.Textbox(
                            value=str(get_models_dir()),
                            show_label=False,
                            container=False,
                            placeholder=r"Percorso locale o NAS condiviso (vuoto = MONOMATTE\models)",
                            elem_id="hm-models-dir",
                            scale=6,
                            max_lines=1,
                        )
                        models_browse_btn = gr.Button("Sfoglia…", size="sm", scale=0, min_width=68)
                        models_save_btn = gr.Button("Applica", size="sm", variant="secondary",
                                                    elem_id="hm-models-save", scale=0, min_width=64)
                        models_def_btn = gr.Button("Default", size="sm", elem_id="hm-models-def", scale=0, min_width=60)
                    gr.Markdown("DEFAULT: `MONOMATTE\\models` · PUNTA A UNA CARTELLA NAS PER CONDIVIDERE I MODELLI",
                                elem_classes="hm-hint")

                with gr.Column(elem_classes="hm-modal-block"):
                    gr.Markdown("02 // Token Hugging Face (per SAM 3)", elem_classes="hm-sec")
                    with gr.Row():
                        hf_token_box = gr.Textbox(
                            value="",
                            type="password",
                            show_label=False,
                            container=False,
                            placeholder="Incolla token Read (hf_...) — salvato sul PC locale, mai nella cartella app",
                            elem_id="hm-hf-token",
                            scale=6,
                            max_lines=1,
                        )
                        hf_save_btn = gr.Button("Salva", size="sm", elem_id="hm-hf-save", scale=0, min_width=56)
                        hf_clear_btn = gr.Button("Rimuovi", size="sm", elem_id="hm-hf-clear", scale=0, min_width=66)
                    hf_status_html = gr.HTML(_hf_status_html(), elem_classes="hm-hf-status", padding=False)

                gr.Markdown("03 // Modelli scaricabili", elem_classes="hm-sec")
                model_htmls = []
                model_btns = []
                for st in init_statuses:
                    with gr.Row(elem_classes="hm-model-row", elem_id=f"hm-mrow-{st.spec.id}"):
                        mh = gr.HTML(_model_row_html(st), elem_classes="hm-model-info", padding=False, scale=5)
                        mb = gr.Button(
                            "✓ Pronto" if st.installed else "Download",
                            size="sm",
                            variant="secondary" if st.installed else "primary",
                            interactive=not st.installed,
                            elem_id=f"hm-dl-{st.spec.id}",
                            elem_classes="hm-dl-btn",
                            scale=0,
                            min_width=94,
                        )
                        model_htmls.append(mh)
                        model_btns.append(mb)

                with gr.Column(elem_classes="hm-modal-block", elem_id="hm-upd-block"):
                    gr.Markdown("04 // Aggiornamenti", elem_classes="hm-sec")
                    with gr.Row(equal_height=True):
                        upd_status_html = gr.HTML(_update_status_html(), elem_classes="hm-hf-status",
                                                  padding=False, scale=6)
                        upd_check_btn = gr.Button("Controlla ora", size="sm", elem_id="hm-upd-check",
                                                  scale=0, min_width=104)
                    upd_auto_chk = gr.Checkbox(value=upd.auto_check_enabled(),
                                               label="Controlla gli aggiornamenti all'avvio (e ogni 6 ore)",
                                               elem_id="hm-upd-auto", container=False)

                settings_msg = gr.Markdown("", elem_id="hm-settings-msg")

        # --- FINESTRA MODALE AGGIORNAMENTO ---
        with gr.Column(visible=False, elem_id="hm-update-modal") as update_modal:
            with gr.Column(elem_id="hm-update-card"):
                with gr.Row(elem_id="hm-update-head"):
                    gr.HTML(
                        "<div class='hm-modal-title'><span class='hm-dot hm-dot-upd'></span>"
                        "<span>AGGIORNAMENTO // NUOVA VERSIONE DI MONOMATTE</span></div>",
                        padding=False,
                    )
                update_info_html = gr.HTML("", elem_id="hm-update-info", padding=False)
                with gr.Column(elem_classes="hm-modal-block", elem_id="hm-update-notes-wrap"):
                    gr.Markdown("Note di rilascio", elem_classes="hm-sec")
                    update_notes_md = gr.Markdown("", elem_id="hm-update-notes")
                update_msg = gr.Markdown("", elem_id="hm-update-msg")
                with gr.Row(elem_id="hm-update-actions"):
                    update_go_btn = gr.Button("Aggiorna e riavvia", variant="primary", size="sm",
                                              elem_id="hm-update-go", scale=0, min_width=170)
                    update_later_btn = gr.Button("Più tardi", size="sm", elem_id="hm-update-later",
                                                 scale=0, min_width=96)
                    update_skip_btn = gr.Button("Salta questa versione", size="sm", elem_id="hm-update-skip",
                                                scale=0, min_width=160)
        # --- FINESTRA MODALE PRIMA APERTURA: SCELTA DEI MODELLI ---
        with gr.Column(visible=False, elem_id="hm-welcome-modal") as welcome_modal:
            with gr.Column(elem_id="hm-welcome-card"):
                with gr.Row(elem_id="hm-welcome-head"):
                    gr.HTML(
                        "<div class='hm-modal-title'><span class='hm-dot hm-dot-upd'></span>"
                        "<span>BENVENUTO // SCEGLI I MODELLI</span></div>",
                        padding=False,
                    )
                gr.Markdown(
                    "MONOMATTE lavora con modelli che si scaricano una volta sola. **SAM 3** serve sempre "
                    "(maschera e tracking); **ViTMatte** e **MatAnyone-E** rifiniscono i bordi: scegli quelli che "
                    "ti servono. Potrai aggiungerli quando vuoi da ⚙ Impostazioni.",
                    elem_id="hm-welcome-intro",
                )
                with gr.Column(elem_classes="hm-modal-block"):
                    gr.Markdown("01 // Cartella dei modelli (locale o di rete)", elem_classes="hm-sec")
                    with gr.Row():
                        welcome_dir_box = gr.Textbox(
                            value=str(get_models_dir()),
                            show_label=False,
                            container=False,
                            placeholder=r"Percorso locale o di rete (vuoto = MONOMATTE\models)",
                            elem_id="hm-welcome-dir",
                            scale=6,
                            max_lines=1,
                        )
                        welcome_browse_btn = gr.Button("Sfoglia…", size="sm", scale=0, min_width=68)
                        welcome_dir_btn = gr.Button("Applica", size="sm", elem_id="hm-welcome-dir-apply",
                                                    scale=0, min_width=64)
                    gr.Markdown("SE IN UFFICIO C'È UNA CARTELLA CONDIVISA CON I MODELLI, INDICALA QUI: "
                                "QUELLI CHE CI SONO GIÀ NON SI SCARICANO", elem_classes="hm-hint")
                with gr.Column(elem_classes="hm-modal-block"):
                    gr.Markdown("02 // Token Hugging Face (solo per SAM 3)", elem_classes="hm-sec")
                    welcome_token_box = gr.Textbox(
                        value="",
                        type="password",
                        show_label=False,
                        container=False,
                        placeholder="Incolla un token Read (hf_...): resta salvato su questo PC",
                        elem_id="hm-welcome-token",
                        max_lines=1,
                    )
                    welcome_hf_html = gr.HTML(_hf_status_html(), elem_classes="hm-hf-status", padding=False)
                    gr.Markdown("PRIMA CHIEDI L'ACCESSO SULLA PAGINA DI SAM 3, POI CREA UN TOKEN DI TIPO READ "
                                "(LINK QUI SOPRA)", elem_classes="hm-hint")
                with gr.Column(elem_classes="hm-modal-block"):
                    gr.Markdown("03 // Modelli da scaricare", elem_classes="hm-sec")
                    welcome_models = gr.CheckboxGroup(choices=[], value=[], show_label=False, container=False,
                                                      elem_id="hm-welcome-models")
                    welcome_info_html = gr.HTML("", elem_classes="hm-hf-status", padding=False)
                welcome_msg = gr.Markdown("", elem_id="hm-welcome-msg")
                with gr.Row(elem_id="hm-welcome-actions"):
                    welcome_go_btn = gr.Button("Scarica i modelli scelti", variant="primary", size="sm",
                                               elem_id="hm-welcome-go", scale=0, min_width=190)
                    welcome_later_btn = gr.Button("Più tardi", size="sm", elem_id="hm-welcome-later",
                                                  scale=0, min_width=96)
        update_timer = gr.Timer(600)

        load_outs = [sid, import_info_html, frame_slider, frame_img,
                     preview, kf_data_html, refine_btn, view_mode, overlay_html]
        batch_outs = [sid, batch_list_html, batch_run_btn, batch_clear_btn]
        drop_outs = [*load_outs, batch_list_html, batch_run_btn, batch_clear_btn, drop_box]
        progress_targets = [frame_img, preview]
        mask_events = []   # eventi che cambiano clip, maschera o motore: poi si riallinea Esporta Alpha rifinito
        load_mask_in = [prompt, thr, sid, gap_px, mask_erode_px, mask_dilate_px, mask_smooth_px]
        mask_events.append(import_add_btn.click(ui_pick_and_load, load_mask_in, load_outs,
                             show_progress="full", show_progress_on=progress_targets))
        mask_events.append(empty_pick_btn.click(ui_pick_and_load, load_mask_in, load_outs,
                             show_progress="full", show_progress_on=progress_targets))
        mask_events.append(drop_btn.click(ui_receive_drop, [drop_box, *load_mask_in], drop_outs,
                       show_progress="full", show_progress_on=progress_targets))
        batch_add_files_btn.click(ui_batch_pick_files, sid, batch_outs, show_progress="hidden")
        batch_add_dir_btn.click(ui_batch_pick_dir, sid, batch_outs, show_progress="hidden")
        batch_clear_btn.click(ui_batch_clear, sid, [batch_list_html, batch_run_btn, batch_clear_btn],
                              show_progress="hidden")
        view_mode.input(
            ui_view_mode, [view_mode, prompt, thr, sid, engine, work, warmup, erode, dilate],
            [frame_img, preview, overlay_html],
            show_progress="full", show_progress_on=progress_targets,
        )
        mask_events.append(frame_slider.release(
            ui_frame, [frame_slider, prompt, thr, sid, engine, work, warmup, erode, dilate],
            [frame_img, overlay_html, kf_data_html],
            show_progress="full", show_progress_on=progress_targets,
        ))
        mask_events.append(jump_btn.click(
            ui_jump_frame, [jump_box, prompt, thr, sid, engine, work, warmup, erode, dilate],
            [frame_slider, frame_img, overlay_html, kf_data_html],
            show_progress="hidden",
        ))
        mask_events.append(detect_btn.click(
            ui_detect, [prompt, thr, sid, engine, work, warmup, erode, dilate],
            [frame_img, overlay_html, kf_data_html],
            show_progress="full", show_progress_on=progress_targets,
        ))
        mask_events.append(prompt.submit(
            ui_detect, [prompt, thr, sid, engine, work, warmup, erode, dilate],
            [frame_img, overlay_html, kf_data_html],
            show_progress="full", show_progress_on=progress_targets,
        ))
        mask_events.append(action_btn.click(ui_viewer_action, [action_box, sid], [frame_img, overlay_html, kf_data_html],
                         show_progress="hidden"))
        mask_events.append(undo_btn.click(ui_undo, sid, [frame_img, overlay_html, kf_data_html], show_progress="hidden"))
        mask_events.append(redo_btn.click(ui_redo, sid, [frame_img, overlay_html, kf_data_html], show_progress="hidden"))
        mask_events.append(reset_btn.click(ui_reset, sid, [frame_img, overlay_html, kf_data_html], show_progress="hidden"))
        mask_adv_in = [gap_px, mask_erode_px, mask_dilate_px, mask_smooth_px,
                       sid, prompt, thr, engine, work, warmup, erode, dilate]
        mask_events.append(gap_px.release(
            ui_mask_adv, mask_adv_in,
            [frame_img, overlay_html],
            show_progress="full", show_progress_on=progress_targets,
        ))
        mask_events.append(mask_erode_px.release(
            ui_mask_adv, mask_adv_in,
            [frame_img, overlay_html],
            show_progress="full", show_progress_on=progress_targets,
        ))
        mask_events.append(mask_dilate_px.release(
            ui_mask_adv, mask_adv_in,
            [frame_img, overlay_html],
            show_progress="full", show_progress_on=progress_targets,
        ))
        mask_events.append(mask_smooth_px.release(
            ui_mask_adv, mask_adv_in,
            [frame_img, overlay_html],
            show_progress="full", show_progress_on=progress_targets,
        ))
        refine_param_in = [sid, prompt, thr, engine, work, warmup, erode, dilate]
        tri_adapt.release(
            ui_trimap_params, refine_param_in + [tri_adapt], [frame_img, overlay_html],
            show_progress="full", show_progress_on=progress_targets,
        )
        # visibilità Trimap (banda adattiva + pulsante vista) PRIMA del ridisegno, così una vista Trimap
        # non più valida torna a Mask prima che ui_refine_param_changed renda il frame
        mask_events.append(engine.change(
            ui_trimap_visibility, [engine, sid], [trimap_box, view_mode], show_progress="hidden",
        ).then(
            ui_engine, engine, [work, engine_note],
            show_progress="hidden",
        ).then(
            ui_refine_param_changed, refine_param_in, [frame_img, overlay_html],
            show_progress="full", show_progress_on=progress_targets,
        ))
        work.input(
            ui_refine_param_changed, refine_param_in, [frame_img, overlay_html],
            show_progress="full", show_progress_on=progress_targets,
        )
        erode.release(
            ui_refine_param_changed, refine_param_in, [frame_img, overlay_html],
            show_progress="full", show_progress_on=progress_targets,
        )
        dilate.release(
            ui_refine_param_changed, refine_param_in, [frame_img, overlay_html],
            show_progress="full", show_progress_on=progress_targets,
        )
        warmup.release(
            ui_refine_param_changed, refine_param_in, [frame_img, overlay_html],
            show_progress="full", show_progress_on=progress_targets,
        )
        run_outs = [preview, refine_btn, frame_img, view_mode, overlay_html]
        mask_events.append(track_btn.click(
            ui_track_sam,
            [sid, prompt, thr, gap_px, mask_erode_px, mask_dilate_px, mask_smooth_px],
            run_outs, show_progress="full", show_progress_on=progress_targets,
        ))
        mask_events.append(sam_btn.click(
            ui_run_sam,
            [sid, prompt, thr, gap_px, mask_erode_px, mask_dilate_px, mask_smooth_px],
            run_outs, show_progress="full", show_progress_on=progress_targets,
        ))
        mask_events.append(refine_btn.click(
            ui_run_refine,
            [engine, work, warmup, erode, dilate, sid,
             stabilize, prompt, thr, gap_px, mask_erode_px, mask_dilate_px, mask_smooth_px],
            run_outs, show_progress="full", show_progress_on=progress_targets,
        ))
        for ev in mask_events:
            ev.then(ui_refine_btn, [engine, sid], refine_btn, concurrency_limit=None, show_progress="hidden")
        batch_run_btn.click(
            ui_run_batch,
            [prompt, thr, gap_px, engine, work, warmup, erode, dilate, stabilize, sid,
             mask_erode_px, mask_dilate_px, mask_smooth_px],
            [batch_list_html, batch_run_btn, batch_clear_btn],
            show_progress="full", show_progress_on=progress_targets,
        )
        stop_btn.click(ui_stop, sid, concurrency_limit=None, show_progress="hidden")
        open_btn.click(ui_open_folder, sid, concurrency_limit=None, show_progress="hidden")

        settings_outs = [settings_modal, models_dir_box, hf_status_html, *model_htmls, *model_btns,
                         settings_msg, engine_note]
        settings_btn.click(ui_open_settings, engine, settings_outs, concurrency_limit=None, show_progress="hidden")
        settings_close_btn.click(ui_close_settings, outputs=settings_modal, concurrency_limit=None,
                                 show_progress="hidden")
        settings_refresh_btn.click(ui_refresh_settings, engine, settings_outs, concurrency_limit=None,
                                   show_progress="hidden")
        models_browse_btn.click(ui_browse_models_dir, outputs=models_dir_box, concurrency_limit=None,
                                show_progress="hidden")
        models_save_btn.click(ui_save_models_dir, [models_dir_box, engine], settings_outs, concurrency_limit=None,
                              show_progress="hidden")
        models_dir_box.submit(ui_save_models_dir, [models_dir_box, engine], settings_outs, concurrency_limit=None,
                              show_progress="hidden")
        models_def_btn.click(ui_reset_models_dir, engine, settings_outs, concurrency_limit=None,
                             show_progress="hidden")
        hf_save_btn.click(ui_save_hf_token, [hf_token_box, engine], [hf_token_box, *settings_outs],
                          concurrency_limit=None, show_progress="hidden")
        hf_clear_btn.click(ui_clear_hf_token, engine, [hf_token_box, *settings_outs], concurrency_limit=None,
                           show_progress="hidden")
        for st, mb in zip(init_statuses, model_btns):
            def _make_dl(mid: str):
                def _fn(tok, cur_eng, progress=gr.Progress()):
                    return ui_download_model(mid, tok, cur_eng, progress=progress)
                _fn.__name__ = f"ui_download_{mid}"
                return _fn
            mb.click(_make_dl(st.spec.id), [hf_token_box, engine], settings_outs,
                     show_progress="full", show_progress_on=settings_msg)

        upd_outs = [update_modal, update_btn, update_info_html, update_notes_md, update_msg, update_go_btn]
        upd_quiet = dict(concurrency_limit=None, show_progress="hidden")
        demo.load(ui_update_on_load, outputs=upd_outs, **upd_quiet)
        update_timer.tick(ui_update_tick, outputs=upd_outs, **upd_quiet)
        update_btn.click(ui_update_open, outputs=upd_outs, **upd_quiet)
        update_later_btn.click(ui_update_later, outputs=update_modal, **upd_quiet)
        update_skip_btn.click(ui_update_skip, outputs=[update_modal, update_btn, upd_status_html], **upd_quiet)
        update_go_btn.click(ui_update_install, outputs=[update_msg, update_go_btn, update_later_btn, update_skip_btn],
                            **upd_quiet)
        settings_btn.click(_update_status_html, outputs=upd_status_html, **upd_quiet)
        upd_check_btn.click(ui_update_check_now, outputs=[upd_status_html, settings_modal, *upd_outs], **upd_quiet)
        upd_auto_chk.input(ui_update_auto, upd_auto_chk, upd_status_html, **upd_quiet)

        welcome_outs = [welcome_modal, welcome_dir_box, welcome_hf_html, welcome_models, welcome_info_html,
                        welcome_msg, settings_btn]
        demo.load(ui_welcome_on_load, outputs=welcome_outs, **upd_quiet)
        welcome_models.change(ui_welcome_select, welcome_models, welcome_info_html, **upd_quiet)
        welcome_browse_btn.click(ui_browse_models_dir, outputs=welcome_dir_box, **upd_quiet)
        welcome_dir_btn.click(ui_welcome_dir, [welcome_dir_box, welcome_models], welcome_outs, **upd_quiet)
        welcome_dir_box.submit(ui_welcome_dir, [welcome_dir_box, welcome_models], welcome_outs, **upd_quiet)
        welcome_later_btn.click(ui_welcome_later, outputs=welcome_modal, **upd_quiet)
        welcome_go_btn.click(ui_welcome_download, [welcome_models, welcome_token_box], welcome_outs,
                             show_progress="full", show_progress_on=welcome_msg)
    return demo


def clean_work_dir():
    wd = Path(CFG["work_dir"])
    for p in (list(wd.glob("job_*")) + list(wd.glob("stab_*")) +
              list((wd / "proxies").glob("*.raw")) + list((wd / "previews").glob("*.mp4")) +
              list((wd / "tracks").glob("*"))):
        try:
            shutil.rmtree(p) if p.is_dir() else p.unlink()
        except OSError:
            pass


def attach_window(win, url: str, initial_paths: list[str]):
    """Collega la finestra desktop (pywebview / WebView2) alla pagina `url`: drag & drop a percorsi reali, finestre di
    scelta file e i file passati all'avvio. Da chiamare prima di aprire la pagina."""
    global WINDOW
    from webview.dom import DOMEventHandler

    def _on_drag(_e):
        pass

    def _on_drop(e):
        files = (e.get("dataTransfer") or {}).get("files") or []
        paths = [f["pywebviewFullPath"] for f in files if f.get("pywebviewFullPath")]
        if not paths:
            return
        log(f"[drop] {len(paths)} percorsi reali: {paths}")
        win.evaluate_js(f"window.__hmReceiveDrop && window.__hmReceiveDrop({json.dumps(paths)})")

    sent_initial = [False]

    def _bind_page():
        time.sleep(0.15)
        try:
            if not str(win.get_current_url() or "").startswith(url):     # ancora la schermata di avvio
                return
            doc = win.dom.document
            doc.events.dragenter += DOMEventHandler(_on_drag, True, False)
            doc.events.dragover += DOMEventHandler(_on_drag, True, False, debounce=150)
            doc.events.drop += DOMEventHandler(_on_drop, True, False)
            if initial_paths and not sent_initial[0]:
                sent_initial[0] = True
                for _ in range(100):             # la pagina si monta poco dopo il caricamento
                    if win.evaluate_js("typeof window.__hmReceiveDrop === 'function'"):
                        break
                    time.sleep(0.2)
                win.evaluate_js(f"window.__hmReceiveDrop && window.__hmReceiveDrop({json.dumps(initial_paths)})")
        except Exception as e:  # noqa: BLE001
            log(f"[app] errore binding drop desktop: {e}")

    WINDOW = win
    win.events.loaded += lambda: threading.Thread(target=_bind_page, daemon=True).start()


def start_server(base: int, inbrowser: bool, prevent_thread_lock: bool) -> tuple[gr.Blocks, str]:
    """Prepara le cartelle, costruisce l'interfaccia e avvia il server locale. Con prevent_thread_lock=False resta qui
    fino alla chiusura."""
    clean_work_dir()
    Path(CFG["output_dir"]).mkdir(parents=True, exist_ok=True)
    port = free_port(base)
    url = f"http://127.0.0.1:{port}"
    log(f"[app] MONOMATTE {__version__} su {url}  (torch {torch.__version__}, "
        f"GPU {torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'nessuna'})")
    UPDATER.start(log=log)
    threading.Thread(target=cleanup_removed_models, kwargs={"log": log}, daemon=True,
                     name="pulizia-modelli").start()
    demo = build_ui()
    demo.queue(default_concurrency_limit=1)
    demo.launch(server_name="127.0.0.1", server_port=port, inbrowser=inbrowser,
                prevent_thread_lock=prevent_thread_lock,
                theme=build_theme(), css=CSS, head=DARK_HEAD, js=VIEWER_ZOOM_JS,
                favicon_path=str(ROOT / "monomatte" / "MONOMATTE.ico"),
                allowed_paths=[CFG["output_dir"], str(ROOT / "output")], show_error=True, footer_links=[])
    return demo, url + "/"


def stop_server(demo: gr.Blocks):
    global WINDOW
    WINDOW = None
    UPDATER.stop()
    for s in list(SESSIONS.values()):
        s.release()
    try:
        demo.close()
    except Exception:  # noqa: BLE001
        pass


def main():
    """Nel browser o solo server. La finestra desktop, e il controllo che MONOMATTE non sia già aperto, sono in
    monomatte/avvio.py."""
    start_server(base_port(), inbrowser=not no_browser(), prevent_thread_lock=False)


if __name__ == "__main__":
    main()
