"""Collaudo end-to-end dell'aggiornamento con l'app vera, headless, senza pubblicare nulla:

  1. installa la versione attuale in una cartella temporanea come farebbe un collega (zip di release);
  2. prepara il pacchetto di una versione successiva (patch +1) e lo serve da un finto GitHub locale;
  3. avvia l'app installata: la finestra di aggiornamento deve aprirsi da sola con versioni e note;
  4. clic su «Aggiorna e riavvia»: download verificato, l'app si chiude, tools/apply_update.py installa
     e riapre MONOMATTE tramite MONOMATTE.exe;
  5. l'app riaperta è la versione nuova, mostra «aggiornato a …», i file dell'utente sono intatti e c'è il backup.

Chiude solo i processi avviati dal collaudo (per PID, verificando la riga di comando).
Uso: .venv\\Scripts\\python.exe tests\\test_update_e2e.py
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import harness  # noqa: E402
from mock_github import MockGitHub  # noqa: E402

APP_PORT = 7894
CDP_PORT = 9234
OUT = ROOT / "tests" / "out" / "update_e2e"
NOTE_MARK = "Prova di aggiornamento end-to-end"
RESULTS: list = []


def check(name: str, cond, detail: str = "") -> None:
    RESULTS.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name}" + (f"  ({detail})" if detail else ""), flush=True)


def run_node(mode: str, old: str, new: str, shot: Path | None = None) -> int:
    args = ["node", str(ROOT / "tests" / "test_update_e2e.mjs"), str(CDP_PORT), f"http://127.0.0.1:{APP_PORT}/",
            mode, old, new, NOTE_MARK] + ([str(shot)] if shot else [])
    r = subprocess.run(args, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=180)
    for line in (r.stdout + r.stderr).splitlines():
        if line.strip():
            print("   " + line)
    return r.returncode


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    if harness.port_open(APP_PORT) or harness.port_open(CDP_PORT):
        print(f"Porta {APP_PORT} o {CDP_PORT} già occupata")
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="mm_e2e_"))
    inst = tmp / "MONOMATTE"
    mock = app = edge = None
    relaunched: list = []
    try:
        info = harness.stage_install(inst)
        old = info["version"]
        major, minor, patch = (int(x) for x in old.split("."))
        new = f"{major}.{minor}.{patch + 1}"
        user_file = inst / "output" / "lavoro_utente.mov"
        user_file.parent.mkdir(parents=True, exist_ok=True)
        user_file.write_bytes(b"matte di prova")
        cfg_before = sha(inst / "config.json")
        notes = f"### Correzioni\n- {NOTE_MARK} (collaudo automatico)."
        pkg = harness.package_version(inst, new, tmp / "dist", notes)
        check(f"installazione v{old} e pacchetto v{new} pronti", (inst / "MANIFEST.json").is_file() and pkg["zip"].is_file())

        mock = MockGitHub(tmp / "dist").start()
        mock.add_release(new, notes, pkg["zip"].name)
        app = harness.start_app(inst, APP_PORT, OUT / "app_before.log",
                                {"MONOMATTE_UPDATE_API": mock.base_url, "MONOMATTE_UPDATE_HIDDEN": "1",
                                 "MONOMATTE_SILENZIOSO": "1"})
        check("app installata in ascolto", harness.wait_up(APP_PORT, app))
        edge = harness.start_edge(CDP_PORT, tmp / "edge_profile", OUT / "edge.log")

        rc = run_node("before", old, new, OUT / "finestra_aggiornamento.png")
        check("finestra di aggiornamento e avvio dell'installazione (CDP)", rc == 0)

        try:
            code = app.wait(60)
        except subprocess.TimeoutExpired:
            code = None
        check("la vecchia app si chiude da sola con codice 0", code == 0, f"exit={code}")

        t0 = time.time()
        up = False
        while time.time() - t0 < 180:
            pid = harness.listening_pid(APP_PORT)
            if pid:
                relaunched.append(pid)
                up = harness.wait_up(APP_PORT, None, 120)
                break
            time.sleep(0.5)
        check("MONOMATTE riaperto da MONOMATTE.exe dopo l'installazione", up, f"{time.time() - t0:.0f} s")
        cmd, cwd = harness.process_info(relaunched[-1]) if relaunched else ("", "")
        exe = harness.launcher_ancestor(relaunched[-1], inst) if relaunched else None
        check("il processo riaperto è l'app installata, avviata dal suo MONOMATTE.exe",
              cwd == str(inst).lower() and "app.py" in cmd and exe is not None, f"cwd={cwd} exe={exe}")
        if exe:
            relaunched.append(exe)

        init = (inst / "monomatte" / "__init__.py").read_text(encoding="utf-8")
        man = json.loads((inst / "MANIFEST.json").read_text(encoding="utf-8"))
        backups = list((inst / "_backup").iterdir()) if (inst / "_backup").is_dir() else []
        log_txt = (inst / "_update" / "update_log.txt").read_text(encoding="utf-8", errors="replace")
        check(f"file del codice alla v{new} e manifest aggiornato", f'"{new}"' in init and man["version"] == new)
        check("backup della versione precedente", len(backups) == 1 and (backups[0] / "monomatte" / "__init__.py").is_file())
        check("file dell'utente e config.json intatti", user_file.read_bytes() == b"matte di prova"
              and sha(inst / "config.json") == cfg_before)
        check("log dell'installazione completo", "aggiornato a v" + new in log_txt, log_txt[-200:])

        rc2 = run_node("after", old, new, None)
        check("app riaperta: versione nuova e avviso di aggiornamento (CDP)", rc2 == 0)
        check("esito letto e archiviato dall'app riaperta",
              (inst / "_update" / "last_update.shown.json").is_file() and not (inst / "_update" / "last_update.json").exists())
    finally:
        if edge is not None:
            harness.kill_tree(edge.pid)
        for pid in reversed(relaunched):
            cmd, cwd = harness.process_info(pid)
            if str(inst).lower() in cmd or cwd.startswith(str(inst).lower()):
                harness.kill_tree(pid)
        if app is not None and app.poll() is None:
            harness.kill_tree(app.pid)
        if mock is not None:
            mock.stop()
        for _ in range(20):
            if not harness.port_open(APP_PORT) and not harness.port_open(CDP_PORT):
                break
            time.sleep(0.5)
        shutil.copy2(inst / "_update" / "update_log.txt", OUT / "update_log.txt") \
            if (inst / "_update" / "update_log.txt").is_file() else None
        time.sleep(1.0)
        shutil.rmtree(tmp, ignore_errors=True)
    free = not harness.port_open(APP_PORT) and not harness.port_open(CDP_PORT)
    check(f"porte {APP_PORT}/{CDP_PORT} libere a fine collaudo", free)
    ok = sum(RESULTS)
    print(f"\n{ok}/{len(RESULTS)} controlli superati")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
