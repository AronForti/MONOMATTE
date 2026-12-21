"""I/O video con ffmpeg: probe, lettura frame esatta (per conteggio), proxy, export ProRes del matte."""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np

_LOCAL_FF = Path(__file__).resolve().parents[1] / ".tools" / "ffmpeg" / "bin"
# Cartella del ffmpeg già presente sul PC che install.ps1 ha controllato e scelto al posto di quello fissato
_EXT_FF_FILE = Path(__file__).resolve().parents[1] / ".tools" / "ffmpeg-esterno.txt"


def _external_ff_dir() -> Path | None:
    try:
        raw = _EXT_FF_FILE.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return None
    return Path(raw) if raw else None


def _ff_tool(name: str) -> str:
    """ffmpeg/ffprobe: la versione fissata in .tools\\ffmpeg, poi quella del PC scelta da install.ps1, poi il PATH."""
    local = _LOCAL_FF / f"{name}.exe"
    if local.is_file():
        return str(local)
    ext = _external_ff_dir()
    if ext is not None and (ext / f"{name}.exe").is_file():
        return str(ext / f"{name}.exe")
    return shutil.which(name) or name


FFMPEG = _ff_tool("ffmpeg")
FFPROBE = _ff_tool("ffprobe")
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_FF_MISSING = ("{tool} non trovato: chiudi MONOMATTE, tasto destro su install.ps1 nella cartella di MONOMATTE > "
               "«Esegui con PowerShell» (lo scarica in .tools\\ffmpeg), poi riapri MONOMATTE.")

# alpha 16 bit (0..65535) -> codice luma 10 bit in range video (64..940): niente conversioni di swscale,
# che porterebbe il bianco a 943 (alpha ~1.003 in compositing). Verificato in tests/test_prores_range.py.
_Y10_LUT = np.round(64 + np.arange(65536, dtype=np.float64) / 65535.0 * 876.0).astype(np.uint16)


class VideoError(RuntimeError):
    pass


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        r = subprocess.run(cmd, capture_output=True, creationflags=_NOWIN)
    except FileNotFoundError as e:
        raise VideoError(_FF_MISSING.format(tool=Path(cmd[0]).stem)) from e
    if r.returncode != 0:
        msg = r.stderr.decode("utf-8", "replace").strip()[-1200:]
        raise VideoError(f"{Path(cmd[0]).stem} ha restituito {r.returncode}: {msg}")
    return r


def _frac(x) -> Optional[Fraction]:
    try:
        f = Fraction(str(x))
        return f if f > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def _container_label(path: Path, fmt: dict) -> str:
    """Solo estensione del container in maiuscolo (es. MOV, MP4, MKV, MXF), senza dettagli tra parentesi."""
    ext = path.suffix.lower().lstrip(".")
    if ext:
        return ext.upper()
    fmt_name = str(fmt.get("format_name") or "").lower()
    if "matroska" in fmt_name:
        return "MKV"
    if "webm" in fmt_name:
        return "WEBM"
    if "mxf" in fmt_name:
        return "MXF"
    if "avi" in fmt_name:
        return "AVI"
    if "mpegts" in fmt_name:
        return "TS"
    raw = fmt_name.split(",")[0]
    return raw.upper() if raw else "?"


_PRORES_PROFILES = {
    "proxy": "ProRes 422 Proxy",
    "lt": "ProRes 422 LT",
    "standard": "ProRes 422",
    "422": "ProRes 422",
    "hq": "ProRes 422 HQ",
    "422 hq": "ProRes 422 HQ",
    "422 lt": "ProRes 422 LT",
    "422 proxy": "ProRes 422 Proxy",
    "4444": "ProRes 4444",
    "4444 xq": "ProRes 4444 XQ",
    "xq": "ProRes 4444 XQ",
    "raw": "ProRes RAW",
    "raw hq": "ProRes RAW HQ",
}

_PRORES_TAGS = {
    "apco": "ProRes 422 Proxy",
    "apcs": "ProRes 422 LT",
    "apcn": "ProRes 422",
    "apch": "ProRes 422 HQ",
    "ap4h": "ProRes 4444",
    "ap4x": "ProRes 4444 XQ",
    "aprn": "ProRes RAW",
    "aprh": "ProRes RAW HQ",
}


def _codec_label(codec: str, profile: str = "", codec_tag: str = "") -> str:
    """Nome compatto del codec per la UI (es. ProRes 422 HQ), senza pix_fmt."""
    c = (codec or "").strip()
    c_low = c.lower()
    if c_low.startswith("prores"):
        p_low = (profile or "").strip().lower()
        t_low = (codec_tag or "").strip().lower()
        if p_low in _PRORES_PROFILES:
            return _PRORES_PROFILES[p_low]
        if t_low in _PRORES_TAGS:
            return _PRORES_TAGS[t_low]
        if p_low and p_low != "unknown":
            return f"ProRes {profile.strip()}"
        return "ProRes"
    return c or "?"


def format_duration(seconds: float) -> str:
    """Formatta la durata in minuti e secondi senza duplicazione: es. 00:10.04 o 01:25.50."""
    sec = max(0.0, float(seconds))
    mins = int(sec // 60)
    rem = sec - mins * 60
    return f"{mins:02d}:{rem:05.2f}"


@dataclass
class VideoInfo:
    path: str
    width: int          # dimensioni di visualizzazione (rotazione applicata)
    height: int
    fps: Fraction
    frames_est: int     # stima da ffprobe; il conteggio esatto arriva dalla decodifica
    duration: float
    codec: str
    pix_fmt: str
    timecode: Optional[str]
    rotation: int
    container: str = ""
    profile: str = ""
    codec_tag: str = ""

    @property
    def codec_display(self) -> str:
        return _codec_label(self.codec, self.profile, self.codec_tag)

    @property
    def fps_str(self) -> str:
        return f"{self.fps.numerator}/{self.fps.denominator}"

    @property
    def fps_display(self) -> str:
        fps = float(self.fps)
        s = f"{fps:.3f}".rstrip("0").rstrip(".")
        return s

    def duration_str(self, frames: Optional[int] = None) -> str:
        n = frames if frames is not None else self.frames_est
        fps = float(self.fps)
        sec = (n / fps) if fps > 0 else self.duration
        return format_duration(sec)

    def describe(self, frames: Optional[int] = None) -> str:
        n = frames if frames is not None else self.frames_est
        fps = float(self.fps)
        parts = [f"{self.width}×{self.height}", f"{self.fps_display} fps", f"{n} frame",
                 f"{n / fps:.2f} s", f"{self.codec} {self.pix_fmt}"]
        if self.timecode:
            parts.append(f"TC {self.timecode}")
        if self.rotation:
            parts.append(f"ruotato {self.rotation}°")
        return " · ".join(parts)


def probe(path: str | Path) -> VideoInfo:
    p = Path(path)
    if not p.is_file():
        raise VideoError(f"File non trovato: {p}")
    data = json.loads(_run([FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(p)]).stdout)
    streams = data.get("streams") or []
    vids = [s for s in streams if s.get("codec_type") == "video"
            and not (s.get("disposition") or {}).get("attached_pic")]
    if not vids:
        raise VideoError("Nessuna traccia video nel file.")
    s, fmt = vids[0], data.get("format") or {}
    w, h = int(s["width"]), int(s["height"])
    tags = s.get("tags") or {}
    rot = 0
    for sd in s.get("side_data_list") or []:
        if "rotation" in sd:
            rot = int(round(float(sd["rotation"])))
    if "rotate" in tags:
        rot = int(tags["rotate"])
    if abs(rot) % 180 == 90:
        w, h = h, w
    r, avg = _frac(s.get("r_frame_rate")), _frac(s.get("avg_frame_rate"))
    fps = r or avg or Fraction(25)
    if r and avg and (r > 2 * avg or r < avg / 2):   # VFR (telefoni): r_frame_rate inaffidabile
        fps = avg.limit_denominator(1001)
    duration = float(s.get("duration") or fmt.get("duration") or 0.0)
    nb = str(s.get("nb_frames") or "")
    frames = int(nb) if nb.isdigit() and int(nb) > 0 else max(1, round(duration * float(fps)))
    tc = tags.get("timecode")
    if not tc:
        for st in streams:
            tc = (st.get("tags") or {}).get("timecode")
            if tc:
                break
    tc = tc or (fmt.get("tags") or {}).get("timecode")
    return VideoInfo(
        str(p), w, h, fps, frames, duration, s.get("codec_name", "?"), s.get("pix_fmt", "?"),
        tc, rot, _container_label(p, fmt),
        str(s.get("profile") or ""), str(s.get("codec_tag_string") or ""),
    )


class FrameReader:
    """Frame RGB uint8 in ordine, uno per frame del file (nessuna duplicazione o perdita: -fps_mode passthrough)."""

    def __init__(self, info: VideoInfo, size: Optional[tuple[int, int]] = None):
        self.w, self.h = size or (info.width, info.height)
        self.nbytes = self.w * self.h * 3
        cmd = [FFMPEG, "-v", "error", "-nostdin", "-i", info.path, "-map", "0:v:0", "-an", "-sn", "-dn",
               "-fps_mode", "passthrough"]
        if size and size != (info.width, info.height):
            cmd += ["-vf", f"scale={self.w}:{self.h}:flags=area"]
        cmd += ["-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     creationflags=_NOWIN, bufsize=self.nbytes)
        self._err: list[str] = []
        self._t = threading.Thread(target=self._drain, daemon=True)
        self._t.start()
        self.index = 0

    def _drain(self):
        for line in self.proc.stderr:
            self._err.append(line.decode("utf-8", "replace"))

    def read(self) -> Optional[np.ndarray]:
        buf = bytearray(self.nbytes)          # buffer nuovo e scrivibile a ogni frame
        view, got = memoryview(buf), 0
        while got < self.nbytes:
            k = self.proc.stdout.readinto(view[got:])
            if not k:
                return None
            got += k
        self.index += 1
        return np.frombuffer(buf, np.uint8).reshape(self.h, self.w, 3)

    def errors(self) -> str:
        return "".join(self._err[-20:]).strip()

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def read_frames_exact(info: VideoInfo, indices: list[int]) -> dict[int, np.ndarray]:
    """Legge i frame RGB uint8 a piena risoluzione agli indici esatti (stesso ordinamento di FrameReader)."""
    want = sorted({int(i) for i in indices if int(i) >= 0})
    if not want:
        return {}
    expr = "+".join(f"eq(n\\,{i})" for i in want)
    nbytes = info.width * info.height * 3
    cmd = [
        FFMPEG, "-v", "error", "-nostdin", "-i", info.path, "-map", "0:v:0", "-an", "-sn", "-dn",
        "-fps_mode", "passthrough", "-vf", f"select='{expr}'", "-frames:v", str(len(want)),
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_NOWIN, bufsize=nbytes)
    err: list[bytes] = []
    t = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)
    t.start()
    out: dict[int, np.ndarray] = {}
    try:
        for idx in want:
            buf = bytearray(nbytes)
            view, got = memoryview(buf), 0
            while got < nbytes:
                k = proc.stdout.readinto(view[got:])
                if not k:
                    break
                got += k
            if got < nbytes:
                msg = "".join(x.decode("utf-8", "replace") for x in err[-10:]).strip()
                raise VideoError(f"Impossibile leggere il frame {idx} da {info.path}. {msg}")
            out[idx] = np.frombuffer(buf, np.uint8).reshape(info.height, info.width, 3)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        t.join(timeout=5)
    return out


@dataclass
class Proxy:
    """Tutti i frame a bassa risoluzione (lato lungo <= proxy_max_side) su file memmap: scrub istantaneo,
    SAM 3 lavora comunque a 1008 px, preview."""
    frames: np.memmap   # (N, h, w, 3) uint8
    count: int
    width: int
    height: int
    path: Path

    def release(self):
        mm = getattr(self.frames, "_mmap", None)
        if mm is not None:
            mm.close()


def proxy_size(w: int, h: int, max_side: int) -> tuple[int, int]:
    s = min(1.0, max_side / max(w, h))
    return max(2, int(round(w * s / 2)) * 2), max(2, int(round(h * s / 2)) * 2)


def build_proxy(info: VideoInfo, max_side: int, raw_path: Path,
                progress: Optional[Callable[[int, int], None]] = None) -> Proxy:
    pw, ph = proxy_size(info.width, info.height, max_side)
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with FrameReader(info, (pw, ph)) as rd, open(raw_path, "wb") as f:
        while True:
            fr = rd.read()
            if fr is None:
                break
            f.write(fr.data)
            n += 1
            if progress and n % 5 == 0:
                progress(n, info.frames_est)
        rd.proc.wait()
        err = rd.errors()
    if n == 0:
        raise VideoError("Nessun frame decodificato. " + err)
    mm = np.memmap(raw_path, np.uint8, "r", shape=(n, ph, pw, 3))
    return Proxy(mm, n, pw, ph, raw_path)


@dataclass
class AlphaProxy:
    """Proxy leggero 1 canale uint8 (N, h, w) su memmap per confronto istantaneo SAM / Refine / Alpha nel viewer."""
    frames: np.memmap   # (N, h, w) uint8
    count: int
    width: int
    height: int
    path: Path
    source_path: str
    source_mtime: float

    def release(self):
        mm = getattr(self.frames, "_mmap", None)
        if mm is not None:
            mm.close()


def build_alpha_proxy(mov_path: str | Path, size: tuple[int, int], raw_path: Path) -> AlphaProxy:
    """Decodifica un matte .mov (SAM o Refine) in memmap 1 canale uint8 (N, ph, pw) per scrub/toggle istantanei."""
    p = Path(mov_path)
    if not p.is_file():
        raise VideoError(f"File matte non trovato: {p}")
    pw, ph = int(size[0]), int(size[1])
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    nbytes = pw * ph
    cmd = [
        FFMPEG, "-v", "error", "-nostdin", "-i", str(p), "-map", "0:v:0", "-an", "-sn", "-dn",
        "-fps_mode", "passthrough", "-vf", f"scale={pw}:{ph}:flags=area",
        "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_NOWIN, bufsize=nbytes)
    err: list[bytes] = []
    t = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)
    t.start()
    n = 0
    try:
        with open(raw_path, "wb") as f:
            buf = bytearray(nbytes)
            view = memoryview(buf)
            while True:
                got = 0
                while got < nbytes:
                    k = proc.stdout.readinto(view[got:])
                    if not k:
                        break
                    got += k
                if got < nbytes:
                    break
                f.write(buf)
                n += 1
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        t.join(timeout=5)
    if n == 0:
        msg = b"".join(err).decode("utf-8", "replace").strip()[-400:]
        raise VideoError(f"Impossibile leggere i frame di {p.name}. {msg}")
    mm = np.memmap(raw_path, np.uint8, "r", shape=(n, ph, pw))
    return AlphaProxy(mm, n, pw, ph, raw_path, str(p), p.stat().st_mtime)


# --- immagini con percorsi Unicode (cv2.imwrite/imread non li gestisce su Windows) ---
def write_png16(path: Path, a16: np.ndarray):
    ok, buf = cv2.imencode(".png", a16, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not ok:
        raise VideoError(f"Impossibile codificare {path}")
    buf.tofile(str(path))


def read_png16(path: Path) -> np.ndarray:
    a = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_UNCHANGED)
    if a is None:
        raise VideoError(f"Impossibile leggere {path}")
    return a


def write_png8(path: Path, img: np.ndarray):
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise VideoError(f"Impossibile codificare {path}")
    buf.tofile(str(path))


def write_jpg(path: Path, rgb: np.ndarray, quality: int = 88):
    ok, buf = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise VideoError(f"Impossibile codificare {path}")
    buf.tofile(str(path))


def read_image_any(path: Path) -> np.ndarray:
    img = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_UNCHANGED)
    if img is None:
        raise VideoError(f"Impossibile leggere {path}")
    return img


def encode_prores_matte(alpha_dir: Path, n: int, info: VideoInfo, out_path: Path,
                        progress: Optional[Callable[[int, int], None]] = None, use_timecode: bool = True):
    """Sequenza PNG 16 bit (alpha pieno 0..65535, nomi %06d.png) -> ProRes 422 HQ, luma = matte, range video."""
    W, H = info.width, info.height
    cmd = [FFMPEG, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "yuv422p10le", "-s", f"{W}x{H}",
           "-framerate", info.fps_str, "-color_range", "tv", "-i", "pipe:0",
           "-c:v", "prores_ks", "-profile:v", "3", "-vendor", "apl0", "-pix_fmt", "yuv422p10le",
           "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]
    if use_timecode and info.timecode:
        cmd += ["-timecode", info.timecode]
    cmd += ["-metadata", "comment=MONOMATTE alpha matte (bianco = soggetto)", str(out_path)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_NOWIN)
    err: list[bytes] = []
    t = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)
    t.start()
    chroma = np.full((H, (W + 1) // 2), 512, np.uint16).tobytes()
    try:
        for i in range(n):
            a16 = read_png16(alpha_dir / f"{i:06d}.png")
            if a16.shape != (H, W):
                raise VideoError(f"Frame {i}: dimensioni {a16.shape} diverse da {H}x{W}")
            proc.stdin.write(_Y10_LUT[a16].tobytes())
            proc.stdin.write(chroma)
            proc.stdin.write(chroma)
            if progress and (i % 10 == 0 or i == n - 1):
                progress(i + 1, n)
        proc.stdin.close()
    except (BrokenPipeError, OSError):
        pass
    rc = proc.wait()
    t.join(timeout=5)
    if rc != 0:
        msg = b"".join(err).decode("utf-8", "replace").strip()
        if use_timecode and info.timecode and "timecode" in msg.lower():
            return encode_prores_matte(alpha_dir, n, info, out_path, progress, use_timecode=False)
        raise VideoError(f"Export ProRes fallito ({rc}): {msg[-800:]}")


def encode_preview(prev_dir: Path, n: int, fps_str: str, out_path: Path):
    _run([FFMPEG, "-v", "error", "-y", "-framerate", fps_str, "-start_number", "0", "-i", str(prev_dir / "%06d.jpg"),
          "-frames:v", str(n), "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
          "-movflags", "+faststart", str(out_path)])


def count_frames(path: Path) -> int:
    r = _run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
              "stream=nb_read_packets", "-of", "csv=p=0", str(path)])
    return int(r.stdout.decode().strip().split(",")[0])
