"""Installazione vera con l'installatore, in una cartella temporanea, prendendo PyTorch e ffmpeg dal PC.

Cartella di installazione, collegamenti e voce «App installate» sono di prova (MONOMATTE_INSTALL_DIR,
MONOMATTE_SHORTCUT_DIR, MONOMATTE_UNINSTALL_KEY); install.ps1 è quello vero, come sul PC di un collega che ha già
PyTorch 2.8 (qui: il .venv della copia di sviluppo) e ffmpeg nel PATH. Qualche minuto: uv copia le dipendenze
dalla sua cache, il codice dei motori si scarica da GitHub.

  1. installatore come la Release, in silenzio: file estratti, install.ps1 completato, app in ascolto;
  2. PyTorch collegata (nessun download di torch nel registro), import provato, venv piccolo;
  3. ffmpeg del PC scelto (.tools\\ffmpeg-esterno.txt), nessuna copia scaricata;
  4. install.ps1 rilanciato come dopo un aggiornamento: toglie e rifà il collegamento, completato;
  5. disinstallazione: cartella tolta, PyTorch della copia di sviluppo intatta.

Chiude solo i processi avviati dal collaudo (per PID). Porta 7899.
Uso: .venv\\Scripts\\python.exe tests\\check_install_condivisa.py
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import winreg
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import harness  # noqa: E402
import build_release  # noqa: E402

PORT = 7899
KEY_NAME = f"MONOMATTE-collaudo-condivisa-{os.getpid()}"
KEY_PATH = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{KEY_NAME}"
OUT = ROOT / "tests" / "out" / "install_condivisa"
DEV_SITE = ROOT / ".venv" / "Lib" / "site-packages"
TORCH_DIST = DEV_SITE / "torch-2.8.0+cu128.dist-info"
RESULTS: list = []


def check(name: str, cond, detail: str = "") -> None:
    RESULTS.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name}" + (f"  ({detail})" if detail else ""), flush=True)


def size_no_links(d: Path) -> int:
    """Dimensione di una cartella senza entrare in junction e collegamenti."""
    total = 0
    stack = [d]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_junction() or e.is_symlink():
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append(Path(e.path))
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def digest(d: Path) -> str:
    h = hashlib.sha1()
    for p in sorted(d.rglob("*")):
        if p.is_file():
            h.update(p.name.encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def procs_under(folder: Path) -> list:
    import psutil
    out = []
    pref = str(folder).lower()
    for p in psutil.process_iter(["exe"]):
        try:
            if p.info["exe"] and str(p.info["exe"]).lower().startswith(pref):
                out.append(p)
        except Exception:  # noqa: BLE001
            pass
    return out


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    if harness.port_open(PORT):
        print(f"Porta {PORT} già occupata")
        return 2
    if not TORCH_DIST.is_dir() or not shutil.which("ffmpeg"):
        print("Servono PyTorch 2.8.0+cu128 nel .venv del progetto e ffmpeg nel PATH")
        return 2
    dev_torch_count = sum(1 for _ in (DEV_SITE / "torch").rglob("*"))
    dev_dist_digest = digest(TORCH_DIST)
    tmp = Path(tempfile.mkdtemp(prefix="mm_inst_cond_"))
    inst = tmp / "Programs" / "MONOMATTE"
    links = tmp / "collegamenti"
    env = dict(os.environ, MONOMATTE_INSTALL_DIR=str(inst), MONOMATTE_SHORTCUT_DIR=str(links),
               MONOMATTE_UNINSTALL_KEY=KEY_NAME, MONOMATTE_NO_BROWSER="1", MONOMATTE_PORT=str(PORT),
               MONOMATTE_UPDATE_CHECK="0", MONOMATTE_NO_MODEL_CLEANUP="1", PYTHONUTF8="1")
    for k in ("MONOMATTE_PYTHON", "MONOMATTE_INSTALL_PS1", "MONOMATTE_SILENZIOSO", "MONOMATTE_NO_PYTORCH_CONDIVISA",
              "MONOMATTE_NO_FFMPEG_ESTERNO"):
        env.pop(k, None)
    log_txt = ""
    try:
        # 1. installatore come la Release
        info = build_release.build_all(ROOT, tmp / "dist", notes_required=False)
        t0 = time.time()
        r = subprocess.run([str(info["installer"]), "--silenzioso"], env=env, timeout=300)
        log_path = inst / "install_log.txt"
        up = False
        while time.time() - t0 < 1800:            # app in ascolto, oppure install.ps1 finito con un errore
            if harness.port_open(PORT):
                up = harness.wait_up(PORT, None, 120)
                break
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-400:] if log_path.is_file() else ""
            if "=== codice di uscita" in tail and "=== codice di uscita 0 ===" not in tail:
                break
            time.sleep(2)
        minutes = (time.time() - t0) / 60
        log_txt = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
        shutil.copy2(log_path, OUT / "install_log.txt") if log_path.is_file() else None
        check("installatore vero: install.ps1 completato e app in ascolto",
              r.returncode == 0 and up and (inst / ".venv" / ".monomatte-ok").is_file()
              and "Installazione completata." in log_txt, f"{minutes:.1f} min")
        avvio = inst / "temp" / "avvio.log"
        time.sleep(1.0)
        avvio_txt = avvio.read_text(encoding="utf-8", errors="replace") if avvio.is_file() else ""
        check("l'app installata parte con torch 2.8.0+cu128 sulla GPU",
              "torch 2.8.0+cu128, GPU" in avvio_txt,
              next((ln for ln in avvio_txt.splitlines() if "torch 2.8.0" in ln), avvio_txt[-160:])[:160])

        # 2. PyTorch collegata, niente download
        venv = inst / ".venv"
        shim_torch = venv / "monomatte-pytorch" / "torch"
        dl_torch = [ln.strip() for ln in log_txt.splitlines() if ln.strip().startswith(("+ torch==", "+ torchvision=="))]
        check("PyTorch presa dal PC: collegata e provata, nessun download di torch o torchvision",
              os.path.isjunction(shim_torch) and "PyTorch collegata provata" in log_txt and not dl_torch
              and (venv / ".monomatte-pytorch-condiviso").is_file(),
              next((ln for ln in log_txt.splitlines() if "Collego la PyTorch" in ln), str(dl_torch))[:200])
        venv_gb = size_no_links(venv) / 1024 ** 3
        check("venv piccolo (senza la copia di PyTorch)", venv_gb < 2.5, f"{venv_gb:.2f} GB")

        # 3. ffmpeg del PC
        ff_ext = inst / ".tools" / "ffmpeg-esterno.txt"
        ff_dir = ff_ext.read_text(encoding="utf-8").strip() if ff_ext.is_file() else ""
        check("ffmpeg del PC scelto, nessuna copia scaricata",
              "== ffmpeg gia' sul PC" in log_txt and ff_dir and (Path(ff_dir) / "ffprobe.exe").exists()
              and not (inst / ".tools" / "ffmpeg").exists(), ff_dir)

        # chiusura dell'app (processi della cartella di prova)
        for p in procs_under(inst):
            harness.kill_tree(p.pid)
        t1 = time.time()
        while time.time() - t1 < 30 and (procs_under(inst) or harness.port_open(PORT)):
            time.sleep(0.5)
        check("app chiusa", not procs_under(inst) and not harness.port_open(PORT))

        # 4. install.ps1 di nuovo, come dopo un aggiornamento
        t2 = time.time()
        r2 = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                             str(inst / "install.ps1")], cwd=str(inst), env=env, capture_output=True, text=True,
                            encoding="oem", errors="replace", timeout=1800)
        out2 = r2.stdout + r2.stderr
        (OUT / "install_rilancio.txt").write_text(out2, encoding="utf-8")
        check("install.ps1 rilanciato: toglie e rifà il collegamento (riprova prima lo stesso ambiente)",
              r2.returncode == 0 and "Installazione completata." in out2 and "PyTorch collegata provata" in out2
              and "Ricerca: 0 cartelle" in out2 and os.path.isjunction(shim_torch)
              and (venv / ".monomatte-ok").is_file(), f"{(time.time() - t2) / 60:.1f} min")

        # 5. disinstallazione
        r3 = subprocess.run([str(inst / "MONOMATTE.exe"), "--disinstalla", "--silenzioso"], env=env, timeout=120)
        t3 = time.time()
        while time.time() - t3 < 120 and inst.exists():
            time.sleep(0.5)
        check("disinstallazione: cartella tolta del tutto", r3.returncode == 0 and not inst.exists(),
              f"exit={r3.returncode}")
        check("PyTorch della copia di sviluppo intatta (stessi file, stessa scheda)",
              sum(1 for _ in (DEV_SITE / "torch").rglob("*")) == dev_torch_count
              and digest(TORCH_DIST) == dev_dist_digest, f"{dev_torch_count} voci")
    finally:
        for p in procs_under(tmp):
            harness.kill_tree(p.pid)
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, KEY_PATH)
        except OSError:
            pass
        shim = inst / ".venv" / "monomatte-pytorch"
        if shim.is_dir():                       # disinstallazione non riuscita: prima via le junction
            for e in shim.iterdir():
                if os.path.isjunction(e):
                    os.rmdir(e)
        shutil.rmtree(tmp, ignore_errors=True)
    ok = sum(RESULTS)
    print(f"\n{ok}/{len(RESULTS)} controlli superati")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
