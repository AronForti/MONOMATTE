"""Collaudo del passaggio dalla v0.1.0 (avvio con Avvia_MONOMATTE.bat) alla versione con MONOMATTE.exe,
con l'app vera, headless, senza pubblicare nulla. È il percorso dei colleghi che hanno già installato la v0.1.0.

  1. installa la v0.1.0 presa dal tag git (con il suo .bat) in una cartella temporanea e la avvia dal .bat;
  2. prepara il pacchetto della versione attuale come v0.1.1 e lo serve da un finto GitHub locale;
  3. «Aggiorna e riavvia» nella finestra della v0.1.0: tools/apply_update.py (quello nuovo) installa;
  4. MONOMATTE si riapre da MONOMATTE.exe; il .bat e i file dei motori tolti spariscono; al primo avvio l'exe crea
     collegamenti e voce «App installate» (di prova: MONOMATTE_SHORTCUT_DIR, MONOMATTE_UNINSTALL_KEY).

install.ps1 e requirements.txt della v0.1.0 vengono sostituiti con quelli attuali per non rifare l'ambiente Python
da zero (circa 4 GB): la riesecuzione di install.ps1 la coprono tests/check_install_thirdparty.py e test_updater.py.
Usa le porte 7894/9234 come test_update_e2e.py (non lanciarli insieme). Chiude solo i processi avviati qui.
Uso: .venv\\Scripts\\python.exe tests\\test_update_migrazione.py
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import winreg
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import harness  # noqa: E402
import build_release  # noqa: E402
from mock_github import MockGitHub  # noqa: E402
from monomatte.updater import safe_extract  # noqa: E402

APP_PORT = 7894
CDP_PORT = 9234
OLD_TAG, OLD, NEW = "v0.1.0", "0.1.0", "0.1.1"
OUT = ROOT / "tests" / "out" / "update_migrazione"
NOTE_MARK = "Prova di passaggio a MONOMATTE.exe"
KEY_NAME = f"MONOMATTE-collaudo-migrazione-{os.getpid()}"
KEY_PATH = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{KEY_NAME}"
RESULTS: list = []


def check(name: str, cond, detail: str = "") -> None:
    RESULTS.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name}" + (f"  ({detail})" if detail else ""), flush=True)


def run_node(mode: str, shot: Path | None = None) -> int:
    args = ["node", str(ROOT / "tests" / "test_update_e2e.mjs"), str(CDP_PORT), f"http://127.0.0.1:{APP_PORT}/",
            mode, OLD, NEW, NOTE_MARK] + ([str(shot)] if shot else [])
    r = subprocess.run(args, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=180)
    for line in (r.stdout + r.stderr).splitlines():
        if line.strip():
            print("   " + line)
    return r.returncode


def export_tag(tag: str, dest: Path) -> None:
    data = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", tag], capture_output=True,
                          check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        tf.extractall(dest, filter="data")


def reg_values() -> dict | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY_PATH) as k:
            return {n: winreg.QueryValueEx(k, n)[0] for n in ("InstallLocation", "DisplayVersion")}
    except OSError:
        return None


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    if harness.port_open(APP_PORT) or harness.port_open(CDP_PORT):
        print(f"Porta {APP_PORT} o {CDP_PORT} già occupata")
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="mm_migra_"))
    inst = tmp / "MONOMATTE"
    links = tmp / "collegamenti"
    mock = bat_proc = edge = None
    relaunched: list = []
    try:
        # 1. v0.1.0 dal tag, con install.ps1 e requirements.txt attuali
        src_old = tmp / "src_v010"
        export_tag(OLD_TAG, src_old)
        for name in ("install.ps1", "requirements.txt"):
            shutil.copy2(ROOT / name, src_old / name)
        old_pkg = build_release.build_package(src_old, tmp / "dist_old", notes_required=False,
                                              include=build_release.INCLUDE + ["Avvia_MONOMATTE.bat", "scarica_vrmbg.ps1"])
        safe_extract(old_pkg["zip"], inst)
        cfg = {"models_dir": str(ROOT / "models")}
        rc = harness.real_config()
        if rc.get("models_dir"):
            cfg["models_dir"] = rc["models_dir"]
        (inst / "config.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        check(f"v{OLD} installata dal tag, con Avvia_MONOMATTE.bat e senza MONOMATTE.exe",
              (inst / "Avvia_MONOMATTE.bat").is_file() and not (inst / "MONOMATTE.exe").exists()
              and (inst / "monomatte" / "sdmatte_net.py").is_file())

        # 2. versione attuale come v0.1.1
        cur = tmp / "attuale"
        harness.stage_install(cur)
        notes = f"### Novità\n- {NOTE_MARK} (collaudo automatico)."
        pkg = harness.package_version(cur, NEW, tmp / "dist", notes)
        mock = MockGitHub(tmp / "dist").start()
        mock.add_release(NEW, notes, pkg["zip"].name)

        env = dict(os.environ, MONOMATTE_NO_BROWSER="1", MONOMATTE_PORT=str(APP_PORT), PYTHONUTF8="1",
                   MONOMATTE_PYTHON=str(harness.PY), MONOMATTE_UPDATE_API=mock.base_url, MONOMATTE_UPDATE_HIDDEN="1",
                   MONOMATTE_SILENZIOSO="1", MONOMATTE_UNINSTALL_KEY=KEY_NAME, MONOMATTE_SHORTCUT_DIR=str(links),
                   MONOMATTE_NO_MODEL_CLEANUP="1")
        env.pop("MONOMATTE_FAKE_VERSION", None)
        log = open(OUT / "app_before.log", "w", encoding="utf-8")
        bat_proc = subprocess.Popen(["cmd", "/c", str(inst / "Avvia_MONOMATTE.bat")], cwd=str(inst), env=env,
                                    stdout=log, stderr=subprocess.STDOUT,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        check(f"v{OLD} avviata da Avvia_MONOMATTE.bat e in ascolto", harness.wait_up(APP_PORT, bat_proc))
        old_pid = harness.listening_pid(APP_PORT)
        edge = harness.start_edge(CDP_PORT, tmp / "edge_profile", OUT / "edge.log")

        # 3. aggiornamento dalla finestra della v0.1.0
        rc_n = run_node("before", OUT / "finestra_aggiornamento.png")
        check("finestra di aggiornamento della v0.1.0 e avvio dell'installazione (CDP)", rc_n == 0)
        t0 = time.time()
        while time.time() - t0 < 90 and old_pid and harness.process_info(old_pid)[0]:
            time.sleep(0.5)
        check("la v0.1.0 si chiude da sola", not harness.process_info(old_pid or 0)[0])

        # 4. riapertura da MONOMATTE.exe
        t0 = time.time()
        up = False
        while time.time() - t0 < 180:
            pid = harness.listening_pid(APP_PORT)
            if pid and pid != old_pid:
                relaunched.append(pid)
                up = harness.wait_up(APP_PORT, None, 120)
                break
            time.sleep(0.5)
        exe_pid = harness.launcher_ancestor(relaunched[-1], inst) if relaunched else None
        if exe_pid:
            relaunched.append(exe_pid)
        check("MONOMATTE riaperto da MONOMATTE.exe dopo l'aggiornamento", up and exe_pid is not None,
              f"{time.time() - t0:.0f} s, exe={exe_pid}")
        init = (inst / "monomatte" / "__init__.py").read_text(encoding="utf-8")
        check(f"codice alla v{NEW}", f'"{NEW}"' in init)
        check("Avvia_MONOMATTE.bat, scarica_vrmbg.ps1 e sdmatte_net.py tolti; MONOMATTE.exe al loro posto",
              not (inst / "Avvia_MONOMATTE.bat").exists() and not (inst / "scarica_vrmbg.ps1").exists()
              and not (inst / "monomatte" / "sdmatte_net.py").exists() and (inst / "MONOMATTE.exe").is_file())
        backups = list((inst / "_backup").iterdir()) if (inst / "_backup").is_dir() else []
        check("il .bat resta nel backup della v0.1.0", len(backups) == 1 and (backups[0] / "Avvia_MONOMATTE.bat").is_file())
        time.sleep(1.0)
        desk, start = links / "Desktop" / "MONOMATTE.lnk", links / "Start" / "MONOMATTE.lnk"
        reg = reg_values() or {}
        check("primo avvio dall'exe: collegamenti e voce «App installate» per questa cartella",
              desk.is_file() and start.is_file() and Path(reg.get("InstallLocation", "")) == inst
              and reg.get("DisplayVersion") == NEW, str(reg))
        rc2 = run_node("after", None)
        check("app riaperta: versione nuova e avviso di aggiornamento (CDP)", rc2 == 0)
    finally:
        if edge is not None:
            harness.kill_tree(edge.pid)
        for pid in reversed(relaunched):
            cmd, cwd = harness.process_info(pid)
            if str(inst).lower() in cmd or cwd.startswith(str(inst).lower()):
                harness.kill_tree(pid)
        if bat_proc is not None and bat_proc.poll() is None:
            harness.kill_tree(bat_proc.pid)
        if mock is not None:
            mock.stop()
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, KEY_PATH)
        except OSError:
            pass
        for _ in range(20):
            if not harness.port_open(APP_PORT) and not harness.port_open(CDP_PORT):
                break
            time.sleep(0.5)
        for name in ("update_log.txt",):
            p = inst / "_update" / name
            if p.is_file():
                shutil.copy2(p, OUT / name)
        if (inst / "temp" / "avvio.log").is_file():
            shutil.copy2(inst / "temp" / "avvio.log", OUT / "avvio.log")
        time.sleep(1.0)
        shutil.rmtree(tmp, ignore_errors=True)
    free = not harness.port_open(APP_PORT) and not harness.port_open(CDP_PORT)
    check(f"porte {APP_PORT}/{CDP_PORT} libere a fine collaudo", free)
    ok = sum(RESULTS)
    print(f"\n{ok}/{len(RESULTS)} controlli superati")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
