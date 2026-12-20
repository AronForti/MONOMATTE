"""Percorsi e impostazioni di MONOMATTE.

Default portabile: tutti i pesi vivono in `MONOMATTE/models/` (o nella cartella condivisa / NAS
impostata in `config.json` con la chiave `"models_dir"`, configurabile dalla finestra Impostazioni).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config.json"

DEFAULTS = {
    "models_dir": str(ROOT / "models"),
    # Override opzionali per singoli checkpoint (se vuoti, vengono risolti dentro models_dir)
    "sam3_checkpoint": "",
    "matanyone_e_checkpoint": "",
    "matanyone2_checkpoint": "",
    "vitmatte_model": "",
    "vrmbg_model": "",
    "sdmatte_model": "",
    "vitmatte_repo": "hustvl/vitmatte-base-distinctions-646",
    "output_dir": str(ROOT / "output"),
    "work_dir": str(ROOT / "temp"),
    "port": 7865,
    "proxy_max_side": 1280,
    # Cartella di un'installazione ComfyUI che ha gia' i pesi di SAM 3 / MatAnyone 2 (facoltativa, vuota = spento)
    "comfyui_dir": "",
    # Aggiornamenti dalle release GitHub (vedi monomatte/updater.py)
    "update_check": True,
    "update_skip": "",
    "update_prerelease": False,
}


def legacy_fallbacks() -> dict:
    """Fallback read-only opzionale ai pesi gia' presenti in ComfyUI (`comfyui_dir` in config.json o
    MONOMATTE_COMFYUI_DIR). Ignorato se la cartella non e' impostata o i file non esistono, se models_dir
    e' personalizzata o con MONOMATTE_NO_COMFY_FALLBACK=1."""
    raw = (os.environ.get("MONOMATTE_COMFYUI_DIR") or str(CFG.get("comfyui_dir") or "")).strip().strip('"')
    if not raw:
        return {}
    comfy = Path(raw)
    return {
        "sam3": comfy / "models" / "sam3" / "sam3.pt",
        "matanyone2": comfy / "custom_nodes" / "matanyone" / "checkpoint" / "matanyone2.pth",
    }

URLS = {
    "matanyone_e_checkpoint": "https://github.com/Shuyun-Wang/MatAnyone-E/releases/download/v1.0.0/matanyone_e.pth",
    "matanyone2_checkpoint": "https://github.com/pq-yang/MatAnyone2/releases/download/v1.0.0/matanyone2.pth",
}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update(data)
        except (OSError, ValueError):
            pass
    env_models = os.environ.get("MONOMATTE_MODELS_DIR", "").strip()
    if env_models:
        cfg["models_dir"] = env_models
    return cfg


CFG = load_config()


def reload_config() -> dict:
    CFG.clear()
    CFG.update(load_config())
    return CFG


def get_models_dir() -> Path:
    raw = str(CFG.get("models_dir") or "").strip().strip('"').strip("'")
    return Path(raw) if raw else (ROOT / "models")


def is_default_models_dir() -> bool:
    try:
        return get_models_dir().resolve() == (ROOT / "models").resolve()
    except OSError:
        return str(get_models_dir()) == str(ROOT / "models")


def save_user_config(updates: dict) -> Path:
    """Aggiorna `config.json` in modo pulito e ricarica `CFG` in memoria."""
    data: dict = {}
    if CONFIG_PATH.exists():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
    for k, v in updates.items():
        if v is None or (k in DEFAULTS and str(v) == str(DEFAULTS[k])):
            data.pop(k, None)
        else:
            data[k] = v
    if data:
        CONFIG_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    elif CONFIG_PATH.exists():
        CONFIG_PATH.unlink()
    reload_config()
    return CONFIG_PATH


_KEY_TO_MODEL = {
    "sam3_checkpoint": "sam3",
    "matanyone_e_checkpoint": "matanyone_e",
    "matanyone2_checkpoint": "matanyone2",
    "vitmatte_model": "vitmatte",
    "vrmbg_model": "vrmbg3",
    "sdmatte_model": "sdmatte",
}


def checkpoint_path(key: str) -> Path:
    """Restituisce il percorso su disco del checkpoint `key` (senza download silenziosi inattesi)."""
    from .models import resolve_model_path

    mid = _KEY_TO_MODEL.get(key)
    if mid:
        p = resolve_model_path(mid)
        if p is not None:
            return p
    raw = str(CFG.get(key) or "").strip()
    if raw:
        p = Path(raw)
        if p.exists():
            return p
    raise FileNotFoundError(
        f"Modello non scaricato ({key}). Apri Impostazioni (⚙ in alto a destra) e premi DOWNLOAD."
    )


def checkpoint_available(key: str) -> bool:
    from .models import resolve_model_path

    mid = _KEY_TO_MODEL.get(key)
    if mid:
        return resolve_model_path(mid) is not None
    raw = str(CFG.get(key) or "").strip()
    return bool(raw and Path(raw).exists())
