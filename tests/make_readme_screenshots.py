"""Genera gli screenshot del README (docs/img/) con l'app vera, headless, senza pubblicare nulla.

  1. installa la versione attuale come farebbe un collega (zip di release) in una cartella neutra, di default
     D:\\MONOMATTE come nell'esempio del README: è il percorso che si vede nelle Impostazioni. Nella sua cartella
     models ci sono solo SAM 3 e ViTMatte, collegati ai pesi di questo PC (niente copie): gli altri modelli
     compaiono «da scaricare», come al primo avvio di un collega;
  2. serve da un finto GitHub locale una versione successiva con note di esempio (finestra di aggiornamento);
  3. copia le clip di prova con nomi neutri (attore_demo.mp4, occhiali_demo.mp4) in tests/out/readme_shots/clip;
  4. pilota l'interfaccia con Edge headless (tests/make_readme_screenshots.mjs) e salva i PNG in docs/img/.
     Prima di ogni foto controlla che nella pagina non ci siano percorsi di questo PC né i termini di
     tools/sensitive_terms.local.txt: se ci sono, quell'immagine non viene salvata.

Le immagini della clip degli occhiali (riprese di un cliente, da MONOMATTE_TEST_SUNGLASSES o
tests/test_media.local.json) vanno in tests/out/readme_shots/da_approvare e non in docs/img: si pubblicano solo
dopo l'OK di Aron. Senza clip configurata quel passaggio viene saltato.
Chiude solo i processi avviati qui (per PID). Alla fine toglie la cartella di prova: prima i collegamenti ai
modelli (i pesi veri restano dove sono), poi il resto; una cartella senza il segno di questo script non la tocca.

Uso: .venv\\Scripts\\python.exe tests\\make_readme_screenshots.py [--installed 1.0.0] [--offered 1.1.0]
                                                                  [--stage-dir E:\\MONOMATTE]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import harness  # noqa: E402  (mette in sys.path anche ROOT e tools/)
import check_sensitive  # noqa: E402
from mock_github import MockGitHub  # noqa: E402
from test_media import media_path  # noqa: E402

APP_PORT = 7895
CDP_PORT = 9236
WORK = ROOT / "tests" / "out" / "readme_shots"
PRIVATE = WORK / "da_approvare"          # immagini da riprese di clienti: fuori da docs/img finché Aron non approva
IMG = ROOT / "docs" / "img"
SAMPLE = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
READY_MODELS = ("sam3", "vitmatte")      # pronti nella copia di prova; gli altri restano con «Download»
STAGE_MARK = ".monomatte_readme_stage"
TRANSIENT = ("MONOMATTE", "MONOMATTE_dist", "dist", "clip", "edge_profile")

DEMO_NOTES = """### Novità
- Vista Cutout con sfondo a scacchi per controllare i bordi del matte.

### Miglioramenti
- Rilevamento SAM 3 più rapido sui video lunghi.

### Correzioni
- Il pulsante Stop interrompe subito anche il batch."""


def default_stage_dir() -> Path:
    for drive in ("D:\\", "C:\\"):
        if Path(drive).is_dir():
            return Path(drive) / "MONOMATTE"
    return WORK / "MONOMATTE"


def set_version(install: Path, version: str) -> None:
    init = install / "monomatte" / "__init__.py"
    init.write_text(re.sub(r'__version__\s*=\s*"[^"]+"', f'__version__ = "{version}"',
                           init.read_text(encoding="utf-8")), encoding="utf-8")


def bump_minor(version: str) -> str:
    major, minor, _patch = (int(x) for x in version.split(".")[:3])
    return f"{major}.{minor + 1}.0"


def optimize_png(path: Path) -> None:
    from PIL import Image
    with Image.open(path) as im:
        im.load()
        im.save(path, format="PNG", optimize=True)


def is_link(p: Path) -> bool:
    return p.is_symlink() or p.is_junction()


def walk_no_follow(root: Path):
    """Tutto il contenuto di `root` senza mai entrare nei collegamenti (restituiti come voci a sé)."""
    stack = [root]
    while stack:
        with os.scandir(stack.pop()) as it:
            for e in it:
                p = Path(e.path)
                yield p
                if not is_link(p) and e.is_dir(follow_symlinks=False):
                    stack.append(p)


def link_model(src: Path, dst: Path) -> str:
    """Collega un modello di questo PC nella copia di prova senza copiarlo (con la Modalità sviluppatore di
    Windows bastano i collegamenti simbolici; altrimenti giunzione per le cartelle e collegamento fisso o copia
    per i file)."""
    try:
        os.symlink(src, dst, target_is_directory=src.is_dir())
        return "collegamento simbolico"
    except OSError:
        pass
    if src.is_dir():
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(src)], capture_output=True)
        if r.returncode != 0:
            raise RuntimeError(f"impossibile collegare {dst.name} nella copia di prova")
        return "giunzione"
    try:
        os.link(src, dst)
        return "collegamento fisso"
    except OSError:
        shutil.copy2(src, dst)
        return "copia"


def remove_stage(stage: Path) -> None:
    """Toglie la copia di prova: prima i collegamenti (i pesi veri restano dove sono), poi il resto."""
    if not stage.exists():
        return
    if not (stage / STAGE_MARK).is_file():
        raise RuntimeError(f"{stage} esiste e non è una copia di prova di questo script: non la tocco "
                           "(scegline un'altra con --stage-dir)")
    for p in [p for p in walk_no_follow(stage) if is_link(p)]:
        os.unlink(p)                       # su una cartella collegata toglie solo il collegamento
    if any(is_link(p) for p in walk_no_follow(stage)):
        raise RuntimeError(f"in {stage} restano collegamenti: non cancello il resto")
    for attempt in range(10):              # i file appena chiusi dall'app possono restare bloccati per poco
        try:
            shutil.rmtree(stage)
            return
        except OSError:
            if attempt == 9:
                raise
            time.sleep(1.0)


def forbidden_patterns() -> list:
    """Cosa non deve comparire nelle immagini: la cartella di sviluppo, percorsi utente, termini riservati."""
    pats = [{"label": "cartella di sviluppo", "re": re.escape(str(ROOT))},
            {"label": "percorso utente", "re": r"[A-Z]:\\+Users\\+(?!Public\b)[A-Za-z0-9]"}]
    for t in check_sensitive.load_terms():
        pats.append({"label": "termine riservato", "re": check_sensitive.term_regex(t).pattern})
    return pats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--installed", help="versione mostrata come installata (default: quella del codice)")
    ap.add_argument("--offered", help="versione proposta dalla finestra di aggiornamento (default: minor +1)")
    ap.add_argument("--stage-dir", type=Path, default=default_stage_dir(),
                    help="cartella neutra per la copia di prova (default D:\\MONOMATTE, o C:\\MONOMATTE senza D:)")
    args = ap.parse_args()
    stage = Path(os.path.abspath(args.stage_dir))

    if harness.port_open(APP_PORT) or harness.port_open(CDP_PORT):
        print(f"Porta {APP_PORT} o {CDP_PORT} già occupata")
        return 2
    if not SAMPLE.is_file():
        print(f"Clip di esempio mancante: {SAMPLE}")
        return 2
    try:
        remove_stage(stage)                # resto di un giro interrotto (solo se ha il segno dello script)
    except RuntimeError as e:
        print(e)
        return 2

    from monomatte.models import SPECS_BY_ID, model_status
    sources = {}
    for mid in READY_MODELS:
        st = model_status(mid)
        if not st.installed:
            print(f"{st.spec.name} non è installato su questo PC: serve per gli screenshot")
            return 2
        sources[mid] = st.path

    WORK.mkdir(parents=True, exist_ok=True)
    for sub in TRANSIENT:
        shutil.rmtree(WORK / sub, ignore_errors=True)
    for d in WORK.glob("src_*"):
        shutil.rmtree(d, ignore_errors=True)
    IMG.mkdir(parents=True, exist_ok=True)
    PRIVATE.mkdir(parents=True, exist_ok=True)

    clips = WORK / "clip"
    clips.mkdir()
    mock = app = edge = None
    rc = 1
    try:
        info = harness.stage_install(stage, dist=WORK / "MONOMATTE_dist")
        (stage / STAGE_MARK).write_text("Copia di prova di tests/make_readme_screenshots.py: si può cancellare.\n",
                                        encoding="utf-8")
        # come al primo avvio di un collega: nessun config.json, modelli nella cartella models dell'installazione
        (stage / "config.json").unlink(missing_ok=True)
        models = stage / "models"
        models.mkdir(exist_ok=True)
        kinds = []
        for mid, src in sources.items():
            spec = SPECS_BY_ID[mid]
            kinds.append(f"{spec.name} ({link_model(src, models / (spec.filename or spec.dirname))})")
        print(f"Copia di prova in {stage}; modelli pronti: {', '.join(kinds)}")

        installed = args.installed or info["version"]
        if args.installed:
            set_version(stage, installed)
        offered = args.offered or bump_minor(installed)

        today = datetime.now(ZoneInfo("Europe/Rome")).replace(hour=10, minute=0, second=0, microsecond=0)
        published = today.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ")
        pkg = harness.package_version(stage, offered, WORK / "dist", DEMO_NOTES)
        mock = MockGitHub(WORK / "dist").start()
        mock.add_release(offered, DEMO_NOTES, pkg["zip"].name, published_at=published)

        actor = clips / "attore_demo.mp4"
        shutil.copy2(SAMPLE, actor)
        take2 = clips / "attore_demo_take2.mp4"
        shutil.copy2(SAMPLE, take2)
        glasses_src = media_path("sunglasses")
        glasses = clips / "occhiali_demo.mp4"
        if glasses_src and glasses_src.is_file():
            shutil.copy2(glasses_src, glasses)
        else:
            glasses = None
            print("Clip occhiali non configurata: salto occhiali.png")

        app = harness.start_app(stage, APP_PORT, WORK / "app.log", {
            "MONOMATTE_UPDATE_API": mock.base_url,
            # solo la cartella models della copia di prova: niente ComfyUI, cache HF o cartelle di questo PC
            "MONOMATTE_NO_COMFY_FALLBACK": "1", "MONOMATTE_NO_HF_CACHE_FALLBACK": "1",
            "MONOMATTE_COMFYUI_DIR": "", "MONOMATTE_MODELS_DIR": "",
        })
        if not harness.wait_up(APP_PORT, app):
            print("L'app non risponde: vedi tests/out/readme_shots/app.log")
            return 1
        edge = harness.start_edge(CDP_PORT, WORK / "edge_profile", WORK / "edge.log")

        cfg = {
            "out": str(IMG),
            "out_private": str(PRIVATE),
            "actor": str(actor),
            "batch": [str(p) for p in (actor, glasses, take2) if p],
            "glasses": str(glasses) if glasses else "",
            "installed": installed,
            "offered": offered,
            "forbid": forbidden_patterns(),
        }
        cfg_path = WORK / "shots.json"
        cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        r = subprocess.run(["node", str(ROOT / "tests" / "make_readme_screenshots.mjs"), str(CDP_PORT),
                            f"http://127.0.0.1:{APP_PORT}/", str(cfg_path)],
                           cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=1800)
        for line in (r.stdout + r.stderr).splitlines():
            if line.strip():
                print("   " + line, flush=True)
        rc = r.returncode
    finally:
        if edge is not None:
            harness.kill_tree(edge.pid)
        if app is not None and app.poll() is None:
            harness.kill_tree(app.pid)
        if mock is not None:
            mock.stop()
        for _ in range(20):
            if not harness.port_open(APP_PORT) and not harness.port_open(CDP_PORT):
                break
            time.sleep(0.5)
        time.sleep(1.0)
        for sub in TRANSIENT:
            shutil.rmtree(WORK / sub, ignore_errors=True)
        for d in WORK.glob("src_*"):
            shutil.rmtree(d, ignore_errors=True)
        try:
            remove_stage(stage)
        except (RuntimeError, OSError) as e:
            print(f"ATTENZIONE: copia di prova non tolta del tutto: {e}")
            rc = rc or 1

    shots = sorted(IMG.glob("*.png"))
    private = sorted(PRIVATE.glob("*.png"))
    for p in shots + private:
        optimize_png(p)
    free = not harness.port_open(APP_PORT) and not harness.port_open(CDP_PORT)
    intact = all(p.exists() for p in sources.values())    # i pesi collegati devono essere ancora al loro posto
    print(f"\n{len(shots)} immagini in docs/img: " + ", ".join(f"{p.name} ({p.stat().st_size // 1024} KB)" for p in shots))
    if private:
        print(f"{len(private)} immagini da approvare in {PRIVATE.relative_to(ROOT).as_posix()}: "
              + ", ".join(p.name for p in private))
    print(f"porte {APP_PORT}/{CDP_PORT} {'libere' if free else 'ANCORA OCCUPATE'}; "
          f"copia di prova {'tolta' if not stage.exists() else 'ANCORA PRESENTE'}; "
          f"modelli di questo PC {'intatti' if intact else 'NON TROVATI'}")
    return rc if (free and intact and not stage.exists()) else 1


if __name__ == "__main__":
    sys.exit(main())
