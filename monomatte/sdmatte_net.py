"""Caricamento della rete SDMatte (vivo, MIT) dal codice in third_party/SDMatte senza detectron2.

Il pacchetto `utils` originale importa detectron2 (solo per log/training): qui registriamo un pacchetto
`utils` minimale con i soli moduli che servono all'inferenza (`utils.utils`, `utils.replace`), poi
carichiamo `modeling/SDMatte/meta_arch.py` direttamente dal file. Nessun file di terze parti viene modificato.
"""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

from .config import ROOT

SDMATTE_SRC = ROOT / "third_party" / "SDMatte"
_ALIAS = "_monomatte_sdmatte"


def _load_file(mod_name: str, path: Path):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Impossibile caricare {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def sdmatte_class():
    """Restituisce la classe `SDMatte` (meta_arch) pronta da istanziare."""
    cached = sys.modules.get(f"{_ALIAS}.meta_arch")
    if cached is not None:
        return cached.SDMatte
    if not (SDMATTE_SRC / "modeling" / "SDMatte" / "meta_arch.py").is_file():
        raise ImportError(f"Codice SDMatte mancante in {SDMATTE_SRC} (esegui install.ps1).")

    prev_utils = sys.modules.get("utils")
    utils_pkg = types.ModuleType("utils")
    utils_pkg.__path__ = [str(SDMATTE_SRC / "utils")]
    sys.modules["utils"] = utils_pkg
    try:
        replace = _load_file("utils.replace", SDMATTE_SRC / "utils" / "replace.py")
        uu = _load_file("utils.utils", SDMATTE_SRC / "utils" / "utils.py")
        for name in ("replace_unet_conv_in", "replace_attention_mask_method", "add_aux_conv_in"):
            setattr(utils_pkg, name, getattr(uu, name))
        utils_pkg.replace = replace
        utils_pkg.utils = uu
        meta = _load_file(f"{_ALIAS}.meta_arch", SDMATTE_SRC / "modeling" / "SDMatte" / "meta_arch.py")
    finally:
        # Non lasciare un `utils` fittizio globale che potrebbe oscurare altri pacchetti
        for k in ("utils", "utils.replace", "utils.utils"):
            sys.modules.pop(k, None)
        if prev_utils is not None:
            sys.modules["utils"] = prev_utils
    return meta.SDMatte
