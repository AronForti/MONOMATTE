"""Percorsi dei video di prova reali: sono materiale di lavoro e non stanno nel repository.

Ordine di ricerca per la chiave `k`:
  1. variabile d'ambiente MONOMATTE_TEST_<K> (es. MONOMATTE_TEST_SUNGLASSES)
  2. tests/test_media.local.json (escluso da git), es. {"sunglasses": "D:\\\\riprese\\\\attore_occhiali.mp4"}
Chiavi usate: sunglasses (attore con occhiali da sole, 1080x1920), prores (un matte ProRes 422 HQ .mov).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

_LOCAL = Path(__file__).with_name("test_media.local.json")


def media_path(key: str) -> Path | None:
    value = os.environ.get(f"MONOMATTE_TEST_{key.upper()}", "").strip()
    if not value and _LOCAL.is_file():
        try:
            value = str(json.loads(_LOCAL.read_text(encoding="utf-8")).get(key, "")).strip()
        except (OSError, ValueError):
            value = ""
    return Path(value) if value else None
