"""Collaudo di MONOMATTE.exe (installatore e launcher) senza toccare il sistema vero.

Cartella di installazione, collegamenti e voce «App installate» sono di prova (MONOMATTE_INSTALL_DIR,
MONOMATTE_SHORTCUT_DIR, MONOMATTE_UNINSTALL_KEY); l'app usa il Python del .venv del progetto (MONOMATTE_PYTHON) e
l'installazione dell'ambiente è uno script finto (MONOMATTE_INSTALL_PS1). La finestra di avanzamento compare per
qualche secondo.

  1. costruisce zip, launcher e installatore come la Release (tools/build_release.build_all);
  2. installatore scaricato, prima volta, installazione dell'ambiente che fallisce: file estratti e verificati,
     collegamenti e voce creati, nessuna app avviata, registro di installazione scritto;
  3. MONOMATTE.exe installato: finestra di installazione riuscita, poi l'app parte senza console (figlia dell'exe);
  4. secondo avvio con l'app aperta: esce subito, niente doppione;
  5. chiusura dell'app: anche MONOMATTE.exe termina;
  5b. PyTorch o ffmpeg presi da un altro programma e poi spariti: l'avvio rifà l'installazione;
  6. installatore di nuovo: riconosce l'installazione e apre direttamente quella;
  7. disinstallazione: cartella, collegamenti e voce tolti, la copia temporanea dell'exe si cancella da sola;
     un collegamento (junction) a una PyTorch condivisa si toglie senza toccare la cartella dell'altro programma;
  8. rifiuti: disinstallare una copia di sviluppo (git), exe senza pacchetto fuori dalla cartella di MONOMATTE.

Chiude solo i processi avviati dal collaudo (per PID). Uso: .venv\\Scripts\\python.exe tests\\test_launcher.py
"""
from __future__ import annotations

import _winapi
import os
import shutil
import subprocess
import sys
import tempfile
import time
import winreg
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import harness  # noqa: E402
import build_release  # noqa: E402  (harness aggiunge tools/ a sys.path)

PORT = 7897
KEY_NAME = f"MONOMATTE-collaudo-{os.getpid()}"
KEY_PATH = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{KEY_NAME}"
OUT = ROOT / "tests" / "out" / "launcher"
RESULTS: list = []


def check(name: str, cond, detail: str = "") -> None:
    RESULTS.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name}" + (f"  ({detail})" if detail else ""), flush=True)


def reg_values() -> dict | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY_PATH) as k:
            out, i = {}, 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(k, i)
                except OSError:
                    return out
                out[name] = val
                i += 1
    except OSError:
        return None


def lnk_target(lnk: Path) -> str:
    ps = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    r = subprocess.run([ps, "-NoProfile", "-Command",
                        f"(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}').TargetPath"],
                       capture_output=True, text=True)
    return r.stdout.strip()


def procs_from(exe: Path) -> list:
    import psutil
    found = []
    for p in psutil.process_iter(["exe"]):
        try:
            if p.info["exe"] and Path(p.info["exe"]).resolve() == exe.resolve():
                found.append(p)
        except Exception:  # noqa: BLE001
            pass
    return found


def wait_gone(exe: Path, timeout: float) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not procs_from(exe):
            return True
        time.sleep(0.3)
    return False


def ancestors(pid: int, levels: int = 4) -> list:
    import psutil
    out = []
    try:
        q = psutil.Process(pid)
        for _ in range(levels):
            q = q.parent()
            if q is None:
                break
            out.append(q.pid)
    except Exception:  # noqa: BLE001
        pass
    return out


def write_ps1(path: Path, ok: bool) -> None:
    lines = ["Write-Host '== Scarico uv (finto)'", "Start-Sleep -Milliseconds 400",
             "Write-Host '== PyTorch 2.8.0 + CUDA 12.8 (finto)'", "Start-Sleep -Milliseconds 400"]
    if ok:
        lines += ["New-Item -ItemType Directory -Force -Path '.venv' | Out-Null",
                  "Set-Content -Path '.venv\\.monomatte-ok' -Value 'collaudo' -Encoding ASCII",
                  "Write-Host 'Installazione completata.'", "exit 0"]
    else:
        lines += ["Write-Host 'ERRORE finto: connessione assente'", "exit 1"]
    path.write_text("\r\n".join(lines) + "\r\n", encoding="ascii")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    if harness.port_open(PORT):
        print(f"Porta {PORT} già occupata")
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="mm_exe_"))
    inst = tmp / "Programs" / "MONOMATTE"
    links = tmp / "collegamenti"
    download = tmp / "Download" / "MONOMATTE.exe"
    started: list = []
    env = dict(os.environ, MONOMATTE_INSTALL_DIR=str(inst), MONOMATTE_SHORTCUT_DIR=str(links),
               MONOMATTE_UNINSTALL_KEY=KEY_NAME, MONOMATTE_PYTHON=str(harness.PY), MONOMATTE_NO_BROWSER="1",
               MONOMATTE_PORT=str(PORT), MONOMATTE_UPDATE_CHECK="0", MONOMATTE_NO_MODEL_CLEANUP="1",
               PYTHONUTF8="1")
    env.pop("MONOMATTE_SILENZIOSO", None)
    try:
        # 1. pacchetto come la Release
        info = build_release.build_all(ROOT, tmp / "dist", notes_required=False)
        version = info["version"]
        download.parent.mkdir(parents=True)
        shutil.copy2(info["installer"], download)
        with zipfile.ZipFile(info["zip"]) as zf:
            has_launcher = "MONOMATTE/MONOMATTE.exe" in zf.namelist()
            launcher_bytes = zf.read("MONOMATTE/MONOMATTE.exe") if has_launcher else b""
        check(f"zip v{version} con il launcher e installatore con lo zip incorporato",
              has_launcher and info["installer"].stat().st_size > info["zip"].stat().st_size,
              f"launcher {len(launcher_bytes) // 1024} KB, installatore {info['installer'].stat().st_size // 1024} KB")

        # 2. prima installazione, ambiente che non si installa
        fail_ps1, ok_ps1 = tmp / "finto_ko.ps1", tmp / "finto_ok.ps1"
        write_ps1(fail_ps1, ok=False)
        write_ps1(ok_ps1, ok=True)
        r = subprocess.run([str(download), "--silenzioso"], env=dict(env, MONOMATTE_INSTALL_PS1=str(fail_ps1)),
                           timeout=120)
        check("installatore: passa all'exe installato con codice 0", r.returncode == 0, f"exit={r.returncode}")
        inst_exe = inst / "MONOMATTE.exe"
        time.sleep(1.0)
        gone = wait_gone(inst_exe, 60)
        man = (inst / "MANIFEST.json").is_file()
        same = inst_exe.is_file() and inst_exe.read_bytes() == launcher_bytes
        check("file estratti nella cartella di installazione (manifest, launcher del pacchetto)",
              man and (inst / "app.py").is_file() and same and not list(inst.rglob("*.mmnew")))
        log_txt = (inst / "install_log.txt").read_text(encoding="utf-8", errors="replace") \
            if (inst / "install_log.txt").is_file() else ""
        check("installazione dell'ambiente fallita: exe chiuso, nessuna app, registro scritto",
              gone and not harness.port_open(PORT) and "ERRORE finto" in log_txt
              and not (inst / ".venv" / ".monomatte-ok").exists(), log_txt[-160:].replace("\n", " | "))
        desk, start = links / "Desktop" / "MONOMATTE.lnk", links / "Start" / "MONOMATTE.lnk"
        check("collegamenti su Desktop e Start verso l'exe installato",
              desk.is_file() and start.is_file() and Path(lnk_target(desk)) == inst_exe
              and Path(lnk_target(start)) == inst_exe, lnk_target(desk))
        reg = reg_values() or {}
        check("voce «App installate» con versione, cartella e disinstallazione",
              reg.get("DisplayName") == "MONOMATTE" and reg.get("DisplayVersion") == version
              and Path(reg.get("InstallLocation", "")) == inst and "--disinstalla" in reg.get("UninstallString", ""),
              str({k: reg.get(k) for k in ("DisplayVersion", "InstallLocation", "UninstallString")}))

        # 3. exe installato: installazione riuscita e avvio dell'app senza console
        env_ok = dict(env, MONOMATTE_INSTALL_PS1=str(ok_ps1))
        launcher = subprocess.Popen([str(inst_exe), "--silenzioso"], env=env_ok)
        started.append(launcher.pid)
        up = harness.wait_up(PORT, launcher, 180)
        app_pid = harness.listening_pid(PORT)
        check("installazione riuscita (.monomatte-ok) e app in ascolto", up and (inst / ".venv" / ".monomatte-ok").is_file())
        check("l'app è figlia di MONOMATTE.exe installato e lavora nella sua cartella",
              bool(app_pid) and launcher.pid in ancestors(app_pid)
              and harness.process_info(app_pid)[1] == str(inst).lower(), f"app={app_pid} antenati={ancestors(app_pid or 0)}")
        avvio = inst / "temp" / "avvio.log"
        time.sleep(1.0)
        avvio_txt = avvio.read_text(encoding="utf-8", errors="replace") if avvio.is_file() else ""
        check("output dell'app nel registro di avvio (temp\\avvio.log)", "[app] MONOMATTE" in avvio_txt,
              avvio_txt[-200:].replace("\n", " | "))

        # 4. secondo avvio con l'app aperta
        t0 = time.time()
        r2 = subprocess.run([str(inst_exe), "--silenzioso"], env=env_ok, timeout=60)
        listeners = [c for c in __import__("psutil").net_connections(kind="tcp")
                     if c.status == "LISTEN" and c.laddr and PORT <= c.laddr.port < PORT + 5]
        check("secondo avvio: esce subito senza aprire un doppione", r2.returncode == 0 and time.time() - t0 < 10
              and len(listeners) == 1, f"{time.time() - t0:.1f} s, server={len(listeners)}")

        # 5. chiusura dell'app (per PID: il figlio diretto dell'exe)
        import psutil
        kids = psutil.Process(launcher.pid).children()
        for k in kids:
            harness.kill_tree(k.pid)
        try:
            code = launcher.wait(30)
        except subprocess.TimeoutExpired:
            code = None
        check("app chiusa: anche MONOMATTE.exe termina", code is not None and not harness.port_open(PORT), f"exit={code}")

        # 5b. PyTorch o ffmpeg di un altro programma spariti: l'avvio rifà l'installazione
        other = tmp / "altro_programma" / "Lib" / "site-packages"
        (other / "torch").mkdir(parents=True)
        (other / "torch" / "__init__.py").write_text("# PyTorch di un altro programma\n", encoding="utf-8")
        shim = inst / ".venv" / "monomatte-pytorch"
        shim.mkdir(parents=True)
        _winapi.CreateJunction(str(other / "torch"), str(shim / "torch"))     # come tools/pytorch_condiviso.py
        info = inst / ".venv" / ".monomatte-pytorch-condiviso"
        ff_ext = inst / ".tools" / "ffmpeg-esterno.txt"
        ff_ext.parent.mkdir(parents=True, exist_ok=True)

        def reinstall_run(label: str, expect: str) -> None:
            before = (inst / "install_log.txt").read_text(encoding="utf-8", errors="replace").count(
                "MONOMATTE.exe: installazione")
            lp = subprocess.Popen([str(inst_exe), "--silenzioso"], env=env_ok)
            started.append(lp.pid)
            ok_up = harness.wait_up(PORT, lp, 180)
            log_txt2 = (inst / "install_log.txt").read_text(encoding="utf-8", errors="replace")
            avvio_txt2 = avvio.read_text(encoding="utf-8", errors="replace") if avvio.is_file() else ""
            check(label, ok_up and log_txt2.count("MONOMATTE.exe: installazione") == before + 1
                  and expect in avvio_txt2 and (inst / ".venv" / ".monomatte-ok").is_file(),
                  next((ln for ln in avvio_txt2.splitlines() if expect in ln), avvio_txt2[-160:]))
            for k in psutil.Process(lp.pid).children():
                harness.kill_tree(k.pid)
            try:
                lp.wait(30)
            except subprocess.TimeoutExpired:
                pass

        info.write_text(f"site={other}\ncontrolla={other / 'torch-2.8.0+cu128.dist-info'}\n"
                        f"controlla={other / 'torch'}\n", encoding="utf-8")
        reinstall_run("PyTorch condivisa sparita: l'avvio rifà l'installazione, poi apre l'app",
                      "La PyTorch che MONOMATTE usava")
        info.write_text(f"site={other}\ncontrolla={other / 'torch'}\n", encoding="utf-8")   # c'è: va bene
        ff_ext.write_text(str(tmp / "ffmpeg_tolto"), encoding="utf-8")
        reinstall_run("ffmpeg del PC sparito: l'avvio rifà l'installazione, poi apre l'app",
                      "Il ffmpeg del PC che MONOMATTE usava")
        ff_ext.unlink()               # install.ps1 vero li riscrive o li toglie; quello finto no
        info.unlink()
        check("app chiusa dopo le reinstallazioni", wait_gone(inst_exe, 30) and not harness.port_open(PORT))

        # 6. installatore di nuovo: apre l'installazione esistente
        r3 = subprocess.run([str(download), "--silenzioso"], env=env_ok, timeout=60)
        up2 = harness.wait_up(PORT, None, 120)
        launchers = procs_from(inst_exe)
        started += [p.pid for p in launchers]
        check("installatore con MONOMATTE già installato: apre quello (nessuna nuova estrazione)",
              r3.returncode == 0 and up2 and len(launchers) == 1, f"exit={r3.returncode} launcher={len(launchers)}")
        for p in launchers:
            for k in p.children():
                harness.kill_tree(k.pid)
        check("app chiusa di nuovo", wait_gone(inst_exe, 30) and not harness.port_open(PORT))

        # 7. disinstallazione
        r4 = subprocess.run([str(inst_exe), "--disinstalla", "--silenzioso"], env=env, timeout=60)
        t0 = time.time()
        while time.time() - t0 < 90 and inst.exists():
            time.sleep(0.5)
        check("disinstallazione: cartella tolta del tutto", r4.returncode == 0 and not inst.exists(),
              f"exit={r4.returncode} resto={[p.name for p in inst.iterdir()] if inst.exists() else []}")
        check("disinstallazione: collegamenti e voce «App installate» tolti",
              not desk.exists() and not start.exists() and reg_values() is None)
        check("disinstallazione: la PyTorch dell'altro programma collegata con una junction resta intatta",
              (other / "torch" / "__init__.py").is_file())
        t0 = time.time()
        temp_copies: list = []
        while time.time() - t0 < 20:
            temp_copies = list(Path(tempfile.gettempdir()).glob("MONOMATTE-disinstalla-*.exe"))
            if not temp_copies:
                break
            time.sleep(0.5)
        check("la copia temporanea dell'exe si cancella da sola", not temp_copies, str(temp_copies))

        # 8. rifiuti
        dev = tmp / "sviluppo"
        (dev / "monomatte").mkdir(parents=True)
        (dev / ".git").mkdir()
        (dev / "app.py").write_text("# prova\n", encoding="utf-8")
        (dev / "monomatte" / "__init__.py").write_text('__version__ = "0.0.1"\n', encoding="utf-8")
        (dev / "MONOMATTE.exe").write_bytes(launcher_bytes)
        r5 = subprocess.run([str(dev / "MONOMATTE.exe"), "--disinstalla", "--silenzioso"], env=env, timeout=60)
        check("copia di sviluppo (git): disinstallazione rifiutata, file intatti",
              r5.returncode == 2 and (dev / "app.py").is_file() and (dev / "MONOMATTE.exe").is_file(),
              f"exit={r5.returncode}")
        alone = tmp / "altrove" / "MONOMATTE.exe"
        alone.parent.mkdir()
        alone.write_bytes(launcher_bytes)
        r6 = subprocess.run([str(alone), "--silenzioso"], env=env, timeout=60)
        check("launcher senza pacchetto fuori dalla cartella di MONOMATTE: esce con errore", r6.returncode == 2,
              f"exit={r6.returncode}")
    finally:
        for exe in (tmp / "Programs" / "MONOMATTE" / "MONOMATTE.exe", download):
            for p in procs_from(exe):
                harness.kill_tree(p.pid)
        for pid in started:
            cmd, cwd = harness.process_info(pid)
            if str(tmp).lower() in cmd or cwd.startswith(str(tmp).lower()):
                harness.kill_tree(pid)
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, KEY_PATH)
        except OSError:
            pass
        for _ in range(20):
            if not harness.port_open(PORT):
                break
            time.sleep(0.5)
        if (tmp / "Programs" / "MONOMATTE" / "temp" / "avvio.log").is_file():
            shutil.copy2(tmp / "Programs" / "MONOMATTE" / "temp" / "avvio.log", OUT / "avvio.log")
        shutil.rmtree(tmp, ignore_errors=True)
    ok = sum(RESULTS)
    print(f"\n{ok}/{len(RESULTS)} controlli superati")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
