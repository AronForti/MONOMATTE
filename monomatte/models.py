"""Gestione centralizzata dei modelli di MONOMATTE: stato su disco, cartella condivisa/NAS,
autenticazione Hugging Face e download su richiesta con avanzamento."""
from __future__ import annotations

import os
import shutil
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .config import CFG, ROOT, get_models_dir, is_default_models_dir, legacy_fallbacks, save_user_config


@dataclass(frozen=True)
class ModelSpec:
    id: str
    name: str
    role: str
    size_hint: str
    license_note: str
    cfg_key: str
    gated: bool = False
    required: bool = False
    filename: str = ""            # per checkpoint a file singolo (es. sam3.pt)
    dirname: str = ""             # per modelli in cartella (es. vitmatte-base-distinctions-646)
    url: str = ""                 # URL HTTP diretto (GitHub Releases)
    repo_id: str = ""             # repository Hugging Face
    hf_file: str = ""             # singolo file su Hugging Face (altrimenti snapshot_download)
    ignore_patterns: tuple[str, ...] = ()
    access_url: str = ""
    min_bytes: int = 1_000_000    # soglia anti-file troncati/vuoti


MODEL_SPECS: list[ModelSpec] = [
    ModelSpec(
        id="sam3",
        name="SAM 3",
        role="Step 1 · Roto SAM (obbligatorio)",
        size_hint="~3,4 GB",
        license_note="SAM License",
        cfg_key="sam3_checkpoint",
        gated=True,
        required=True,
        filename="sam3.pt",
        repo_id="facebook/sam3",
        hf_file="sam3.pt",
        access_url="https://huggingface.co/facebook/sam3",
    ),
    ModelSpec(
        id="vitmatte",
        name="ViTMatte",
        role="Step 2 · Dettaglio / Oggetto",
        size_hint="~387 MB",
        license_note="Apache 2.0",
        cfg_key="vitmatte_model",
        gated=False,
        dirname="vitmatte-base-distinctions-646",
        repo_id="hustvl/vitmatte-base-distinctions-646",
        ignore_patterns=("pytorch_model.bin", "*.md"),
    ),
    ModelSpec(
        id="matanyone_e",
        name="MatAnyone-E",
        role="Step 2 · Attori / Capelli",
        size_hint="~140 MB",
        license_note="Non comm.",
        cfg_key="matanyone_e_checkpoint",
        gated=False,
        filename="matanyone_e.pth",
        url="https://github.com/Shuyun-Wang/MatAnyone-E/releases/download/v1.0.0/matanyone_e.pth",
    ),
]

SPECS_BY_ID: dict[str, ModelSpec] = {m.id: m for m in MODEL_SPECS}


@dataclass
class ModelStatus:
    spec: ModelSpec
    installed: bool
    path: Optional[Path]
    target_path: Path
    size_bytes: int
    source: str   # models_dir | config | comfyui | hf_cache | missing


def format_size(nbytes: int) -> str:
    if nbytes <= 0:
        return "0 B"
    if nbytes >= 1024 ** 3:
        return f"{nbytes / (1024 ** 3):.2f} GB"
    if nbytes >= 1024 ** 2:
        return f"{nbytes / (1024 ** 2):.0f} MB"
    return f"{nbytes / 1024:.0f} KB"


def _dir_size(d: Path) -> int:
    total = 0
    try:
        for p in d.rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _valid_model_path(spec: ModelSpec, p: Path) -> tuple[bool, int]:
    """Verifica che il file o la cartella del modello sia presente e non vuoto/troncato."""
    if spec.filename:
        if not p.is_file():
            return False, 0
        try:
            sz = p.stat().st_size
        except OSError:
            return False, 0
        return (sz >= spec.min_bytes), sz
    if not p.is_dir() or not (p / "config.json").is_file():
        return False, 0
    if spec.id == "vitmatte":
        has_w = (p / "model.safetensors").is_file() or (p / "pytorch_model.bin").is_file()
        return (has_w, _dir_size(p)) if has_w else (False, 0)
    # directory modello generica: richiede almeno un file pesi
    weights = [f for f in p.rglob("*") if f.is_file() and f.suffix.lower() in (".safetensors", ".bin", ".pth", ".pt")]
    if not weights:
        return False, 0
    return True, _dir_size(p)


def _target_for(spec: ModelSpec, models_dir: Optional[Path] = None) -> Path:
    base = models_dir if models_dir is not None else get_models_dir()
    return base / (spec.filename or spec.dirname)


def model_status(model_id: str) -> ModelStatus:
    spec = SPECS_BY_ID[model_id]
    models_dir = get_models_dir()
    target = _target_for(spec, models_dir)

    # 1. Cartella modelli configurata (default MONOMATTE/models oppure cartella condivisa/NAS)
    ok, sz = _valid_model_path(spec, target)
    if ok:
        return ModelStatus(spec, True, target, target, sz, "models_dir")

    # 2. Override esplicito per questo singolo modello in config.json
    cfg_raw = str(CFG.get(spec.cfg_key) or "").strip()
    if cfg_raw:
        cp = Path(cfg_raw)
        ok, sz = _valid_model_path(spec, cp)
        if ok:
            return ModelStatus(spec, True, cp, target, sz, "config")

    # 3. Fallback legacy ComfyUI locale (solo se models_dir e' il default e i file esistono davvero)
    if os.environ.get("MONOMATTE_NO_COMFY_FALLBACK") != "1" and is_default_models_dir():
        fb = legacy_fallbacks().get(spec.id)
        if fb is not None:
            ok, sz = _valid_model_path(spec, fb)
            if ok:
                return ModelStatus(spec, True, fb, target, sz, "comfyui")

    return ModelStatus(spec, False, None, target, 0, "missing")


def all_model_statuses() -> list[ModelStatus]:
    return [model_status(m.id) for m in MODEL_SPECS]


def resolve_model_path(model_id: str) -> Optional[Path]:
    st = model_status(model_id)
    return st.path if st.installed else None


def set_models_dir(path_str: str) -> tuple[bool, str, Path]:
    """Imposta la cartella modelli (locale o NAS) in config.json. Vuoto ripristina il default."""
    raw = (path_str or "").strip().strip('"').strip("'")
    default_dir = ROOT / "models"
    if not raw:
        save_user_config({"models_dir": str(default_dir)})
        return True, f"Cartella modelli ripristinata al default: {default_dir}", default_dir
    p = Path(raw)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return False, f"Impossibile accedere o creare la cartella `{p}`: {e}", get_models_dir()
    save_user_config({"models_dir": str(p)})
    return True, f"Cartella modelli aggiornata: {p}", p


# ---------------------------------------------------------------- Hugging Face token (mai loggato)
def _read_hf_token() -> Optional[str]:
    env_tok = (os.environ.get("HF_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    try:
        from huggingface_hub import get_token
        tok = get_token()
        return tok.strip() if tok else None
    except Exception:  # noqa: BLE001
        return None


def hf_token_active() -> bool:
    return bool(_read_hf_token())


def save_hf_token(token: str) -> tuple[bool, str]:
    tok = (token or "").strip()
    if not tok:
        return False, "Incolla un token Hugging Face di tipo Read (es. hf_...)."
    try:
        from huggingface_hub import HfApi, login
        info = HfApi().whoami(token=tok)
        user = info.get("name") or info.get("fullname") or "account verificato"
        login(token=tok, add_to_git_credential=False)
        return True, f"Token Hugging Face salvato sul PC (account: {user})."
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        if "401" in msg or "Invalid user token" in msg or "Unauthorized" in msg:
            return False, "Token Hugging Face non valido (401). Crea un token Read su huggingface.co/settings/tokens."
        # Se c'e' un problema di rete temporaneo salviamo comunque solo su richiesta chiara
        return False, f"Impossibile verificare il token su Hugging Face: {type(e).__name__}"


def clear_hf_token() -> tuple[bool, str]:
    try:
        from huggingface_hub import logout
        logout()
        return True, "Token Hugging Face rimosso da questo PC."
    except Exception as e:  # noqa: BLE001
        return False, f"Rimozione token non riuscita: {type(e).__name__}"


# ---------------------------------------------------------------- download modelli
def _download_http(url: str, dest: Path, label: str,
                   progress: Optional[Callable[[float, str], None]] = None) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "MONOMATTE/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as f:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            chunk_sz = 1 << 20
            if progress:
                progress(0.02, f"Scarico {label}…")
            while True:
                buf = resp.read(chunk_sz)
                if not buf:
                    break
                f.write(buf)
                done += len(buf)
                if progress:
                    if total > 0:
                        frac = min(0.99, done / total)
                        progress(frac, f"Scarico {label}: {format_size(done)} / {format_size(total)} ({100 * frac:.0f}%)")
                    else:
                        progress(0.5, f"Scarico {label}: {format_size(done)}…")
        if total > 0 and tmp.stat().st_size != total:
            raise RuntimeError(f"Download incompleto ({tmp.stat().st_size} / {total} byte).")
        if tmp.stat().st_size == 0:
            raise RuntimeError("File scaricato vuoto.")
        tmp.replace(dest)
        return dest
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _hf_error_message(spec: ModelSpec, exc: Exception) -> str:
    cls = type(exc).__name__
    txt = str(exc)
    if cls == "GatedRepoError" or "403" in txt or "gated" in txt.lower():
        url = spec.access_url or f"https://huggingface.co/{spec.repo_id}"
        return (
            f"Accesso negato a {spec.name} (403): apri {url} con il tuo account Hugging Face, "
            f"accetta la licenza/richiedi accesso, poi riprova DOWNLOAD."
        )
    if "401" in txt or "Unauthorized" in txt:
        return (
            f"Autenticazione Hugging Face rifiutata (401) per {spec.name}: verifica il token Read "
            f"creato su https://huggingface.co/settings/tokens."
        )
    return f"Download {spec.name} non riuscito ({cls}): {txt[:260]}"


def download_model(model_id: str, token: Optional[str] = None,
                   progress: Optional[Callable[[float, str], None]] = None) -> ModelStatus:
    """Scarica il modello `model_id` nella cartella modelli corrente (`models_dir`)."""
    if model_id not in SPECS_BY_ID:
        raise ValueError(f"Modello sconosciuto: {model_id}")
    spec = SPECS_BY_ID[model_id]
    models_dir = get_models_dir()
    try:
        models_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise RuntimeError(f"Cartella modelli non scrivibile ({models_dir}): {e}") from e

    target = _target_for(spec, models_dir)

    if spec.url:
        try:
            _download_http(spec.url, target, spec.name, progress=progress)
        except urllib.error.URLError as e:
            raise RuntimeError(f"Errore di rete durante il download di {spec.name}: {e.reason}") from e
        if progress:
            progress(1.0, f"{spec.name} scaricato.")
        return model_status(model_id)

    tok = (token or "").strip() or _read_hf_token()
    if spec.gated and not tok:
        url = spec.access_url or f"https://huggingface.co/{spec.repo_id}"
        raise RuntimeError(
            f"{spec.name} richiede un token Hugging Face: chiedi accesso su {url}, incolla un token Read "
            f"(huggingface.co/settings/tokens) nel campo sopra e premi DOWNLOAD."
        )

    from huggingface_hub import hf_hub_download, snapshot_download

    if progress:
        progress(0.05, f"Scarico {spec.name} ({spec.size_hint}) da Hugging Face…")
    try:
        if spec.hf_file:
            hf_hub_download(
                repo_id=spec.repo_id,
                filename=spec.hf_file,
                local_dir=str(models_dir),
                token=tok,
            )
            # Pulizia cache interna .cache/huggingface dentro local_dir per mantenere pulita la cartella modelli
            shutil.rmtree(models_dir / ".cache", ignore_errors=True)
        else:
            dest_dir = models_dir / spec.dirname
            dest_dir.mkdir(parents=True, exist_ok=True)
            snapshot_download(
                repo_id=spec.repo_id,
                local_dir=str(dest_dir),
                ignore_patterns=list(spec.ignore_patterns) if spec.ignore_patterns else None,
                token=tok,
            )
            shutil.rmtree(dest_dir / ".cache", ignore_errors=True)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(_hf_error_message(spec, e)) from e

    st = model_status(model_id)
    if not st.installed:
        raise RuntimeError(f"Download di {spec.name} terminato ma i file attesi non risultano completi in {target}.")
    if progress:
        progress(1.0, f"{spec.name} pronto ({format_size(st.size_bytes)}).")
    return st


# ---------------------------------------------------------------- pesi dei motori tolti
# SDMatte, MatAnyone 2 e V-RMBG 3.0 non fanno più parte di MONOMATTE: i loro pesi rimasti nella cartella
# modelli si cancellano da soli all'avvio (solo su un disco di questo PC, mai in una cartella di rete).
REMOVED_MODEL_ITEMS = ("SDMatte", "matanyone2.pth", "VRMBG-3.0")


def _is_local_dir(p: Path) -> bool:
    """True se la cartella sta su un disco di questo PC (non su una condivisione o un'unità di rete)."""
    try:
        real = p.resolve()
    except OSError:
        return False
    for s in (str(p), str(real)):
        if s.startswith("\\\\") or s.startswith("//"):
            return False
    if os.name != "nt":
        return True
    try:
        import ctypes
        drive = os.path.splitdrive(str(real))[0]
        if not drive:
            return False
        kind = ctypes.windll.kernel32.GetDriveTypeW(drive + "\\")
        return kind in (2, 3, 6)          # DRIVE_REMOVABLE, DRIVE_FIXED, DRIVE_RAMDISK
    except Exception:  # noqa: BLE001
        return False


def cleanup_removed_models(log: Callable[[str], None] = print, root: Path = ROOT,
                           models_dir: Optional[Path] = None) -> int:
    """Cancella dalla cartella modelli i pesi dei motori tolti. Non tocca mai una cartella di rete né la copia
    di sviluppo (clone git). Restituisce i byte liberati."""
    if os.environ.get("MONOMATTE_NO_MODEL_CLEANUP") == "1" or (root / ".git").exists():
        return 0
    base = models_dir if models_dir is not None else get_models_dir()
    if not base.is_dir() or not _is_local_dir(base):
        return 0
    freed = 0
    for name in REMOVED_MODEL_ITEMS:
        p = base / name
        if p.is_symlink() or not (p.is_dir() or p.is_file()):
            continue
        try:
            size = _dir_size(p) if p.is_dir() else p.stat().st_size
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()
            freed += size
            log(f"[modelli] eliminato {p} ({format_size(size)}): motore non più presente in MONOMATTE")
        except OSError as e:
            log(f"[modelli] non riesco a eliminare {p}: {e}")
    return freed
