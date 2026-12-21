"""Pulizia automatica dei pesi dei motori tolti (SDMatte, MatAnyone 2, V-RMBG 3.0).
Uso: .venv\\Scripts\\python.exe tests\\test_cleanup_modelli.py"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.pop("MONOMATTE_NO_MODEL_CLEANUP", None)
from monomatte import models as mod  # noqa: E402

RESULTS: list = []


def check(name: str, cond, detail: str = "") -> None:
    RESULTS.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name}" + (f"  ({detail})" if detail else ""), flush=True)


def fill(base: Path) -> None:
    (base / "SDMatte" / "unet").mkdir(parents=True, exist_ok=True)
    (base / "SDMatte" / "SDMatte_fp16.safetensors").write_bytes(b"\0" * 300_000)
    (base / "SDMatte" / "unet" / "config.json").write_text("{}", encoding="utf-8")
    (base / "VRMBG-3.0").mkdir(exist_ok=True)
    (base / "VRMBG-3.0" / "model.safetensors").write_bytes(b"\0" * 100_000)
    (base / "matanyone2.pth").write_bytes(b"\0" * 50_000)
    (base / "sam3.pt").write_bytes(b"\0" * 10)
    (base / "matanyone_e.pth").write_bytes(b"\0" * 10)
    (base / "vitmatte-base-distinctions-646").mkdir(exist_ok=True)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="mm_pulizia_") as tmp:
        t = Path(tmp)
        inst, models = t / "MONOMATTE", t / "MONOMATTE" / "models"
        models.mkdir(parents=True)
        fill(models)
        logs: list = []
        freed = mod.cleanup_removed_models(log=logs.append, root=inst, models_dir=models)
        gone = [n for n in mod.REMOVED_MODEL_ITEMS if not (models / n).exists()]
        kept = all((models / n).exists() for n in ("sam3.pt", "matanyone_e.pth", "vitmatte-base-distinctions-646"))
        check("installazione: tolti SDMatte, matanyone2.pth e VRMBG-3.0", len(gone) == 3, str(gone))
        check("installazione: SAM 3, MatAnyone-E e ViTMatte restano", kept)
        check("byte liberati e una riga di log per motore", freed == 450_002 and len(logs) == 3, f"{freed} {logs}")
        check("seconda esecuzione: niente da fare", mod.cleanup_removed_models(log=logs.append, root=inst,
                                                                              models_dir=models) == 0)

        dev, dev_models = t / "dev", t / "dev" / "models"
        dev_models.mkdir(parents=True)
        (dev / ".git").mkdir()
        fill(dev_models)
        mod.cleanup_removed_models(log=logs.append, root=dev, models_dir=dev_models)
        check("copia di sviluppo (git): nessun file toccato", (dev_models / "SDMatte").is_dir()
              and (dev_models / "matanyone2.pth").is_file())

        os.environ["MONOMATTE_NO_MODEL_CLEANUP"] = "1"
        other = t / "altra" / "models"
        other.mkdir(parents=True)
        fill(other)
        mod.cleanup_removed_models(log=logs.append, root=t / "altra", models_dir=other)
        os.environ.pop("MONOMATTE_NO_MODEL_CLEANUP")
        check("MONOMATTE_NO_MODEL_CLEANUP=1: nessun file toccato", (other / "SDMatte").is_dir())

    check("cartella di rete UNC: mai locale", not mod._is_local_dir(Path(r"\\server\condivisa\models")))
    check("disco del progetto: locale", mod._is_local_dir(ROOT))
    ok = sum(RESULTS)
    print(f"\n{ok}/{len(RESULTS)} controlli superati")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
