"""Installa un aggiornamento di MONOMATTE già scaricato e verificato dall'app.

L'app lo avvia in una console separata e poi si chiude. Lo script:
  1. aspetta che MONOMATTE (e il launcher MONOMATTE.exe, o il vecchio Avvia_MONOMATTE.bat) siano chiusi;
  2. confronta il MANIFEST.json nuovo con i file presenti e con il manifest della versione installata;
  3. salva in _backup/v<vecchia>_<data>/ i file che sta per sostituire o togliere;
  4. copia i file nuovi (mai .venv, models, output, temp, third_party, config.json, monomatte.log);
  5. se cambiano requirements.txt o install.ps1, aggiorna l'ambiente Python con install.ps1;
  6. se qualcosa va storto rimette i file del backup;
  7. scrive _update/last_update.json (l'app lo mostra al riavvio) e riapre MONOMATTE con MONOMATTE.exe.

Protocollo 1 (argomenti stabili: li usano anche le versioni precedenti dell'app):
  python apply_update.py --protocol 1 --root DIR --staging DIR --from-version X --to-version Y
                         [--wait-pid PID ...] [--relaunch] [--no-pause] [--skip-install]
Usa solo la libreria standard: deve funzionare anche quando l'ambiente Python è da aggiornare.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path, PurePosixPath

PROTOCOL = 1
PROTECTED_TOP = frozenset({
    ".venv", "models", "output", "temp", "third_party", ".tools", "_update", "_backup", ".git",
    "config.json", "monomatte.log", "MANIFEST.json",
})
INSTALL_TRIGGERS = ("requirements.txt", "install.ps1")
APP_EXIT_TIMEOUT_S = 90
OTHER_EXIT_TIMEOUT_S = 20


class Log:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, msg: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        try:
            print(msg, flush=True)
        except (OSError, UnicodeError):
            pass
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def rel_path_ok(rel: str) -> bool:
    if not rel or "\\" in rel or ":" in rel or rel.startswith("/"):
        return False
    parts = PurePosixPath(rel).parts
    if not parts or any(p in ("", ".", "..") for p in parts):
        return False
    return parts[0] not in PROTECTED_TOP


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def wait_pid(pid: int, timeout_s: float) -> bool:
    """True se il processo è terminato (o non esiste più) entro timeout_s."""
    if pid <= 0 or pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        synchronize = 0x00100000
        h = k32.OpenProcess(synchronize, False, pid)
        if not h:
            return True
        try:
            return k32.WaitForSingleObject(h, int(timeout_s * 1000)) == 0      # WAIT_OBJECT_0
        finally:
            k32.CloseHandle(h)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        time.sleep(0.2)
    return False


def load_manifest(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    files = data.get("files")
    if not isinstance(files, dict):
        raise ValueError(f"{path.name}: elenco file mancante")
    return data


def make_plan(root: Path, staging: Path, new_files: dict, old_files: dict | None):
    """(da scrivere, da togliere, invariati). Si tolgono solo file elencati nel manifest della versione
    installata: i file dell'utente non sono mai nel manifest e restano dove sono."""
    writes, unchanged = [], 0
    for rel, sha in sorted(new_files.items()):
        dst = root / rel
        if dst.is_file() and sha256_file(dst) == str(sha).lower():
            unchanged += 1
            continue
        writes.append(rel)
    deletes = sorted(rel for rel in (old_files or {})
                     if rel not in new_files and rel_path_ok(rel) and (root / rel).is_file())
    return writes, deletes, unchanged


def _retry(fn, tries: int = 12, delay: float = 0.5):
    """Antivirus e indicizzatore di Windows a volte tengono aperto un file per un attimo."""
    for i in range(tries):
        try:
            return fn()
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(delay)


def _replace(tmp: Path, dst: Path) -> None:
    """Sostituisce dst con tmp. Un .exe ancora in esecuzione non si sovrascrive ma si può rinominare: lo sposto in
    <nome>.old-<data> (MONOMATTE.exe lo cancella al prossimo avvio) e metto quello nuovo al suo posto."""
    try:
        _retry(lambda: os.replace(tmp, dst))
    except PermissionError:
        if dst.suffix.lower() != ".exe" or not dst.exists():
            raise
        old = dst.with_name(f"{dst.name}.old-{time.strftime('%Y%m%d-%H%M%S')}")
        os.replace(dst, old)
        os.replace(tmp, dst)


def rollback(root: Path, backup: Path, saved: list, created: list, say) -> None:
    for rel in created:
        try:
            (root / rel).unlink()
        except OSError:
            pass
    for rel in saved:
        try:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            _retry(lambda rel=rel: shutil.copy2(backup / rel, root / rel))
        except OSError as e:
            say(f"  ATTENZIONE: non riesco a rimettere {rel}: {e}")
    bm = backup / "MANIFEST.json"
    try:
        if bm.is_file():
            shutil.copy2(bm, root / "MANIFEST.json")
        else:
            (root / "MANIFEST.json").unlink(missing_ok=True)
    except OSError:
        pass
    say("  File della versione precedente ripristinati.")


def apply_plan(root: Path, staging: Path, writes: list, deletes: list, backup: Path, say):
    backup.mkdir(parents=True, exist_ok=True)
    saved: list = []
    created: list = []
    try:
        for rel in writes + deletes:
            src = root / rel
            if src.is_file():
                (backup / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, backup / rel)
                saved.append(rel)
        if (root / "MANIFEST.json").is_file():
            shutil.copy2(root / "MANIFEST.json", backup / "MANIFEST.json")
        for rel in writes:
            dst = root / rel
            existed = dst.exists()
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".mmupd")
            shutil.copy2(staging / rel, tmp)
            _replace(tmp, dst)
            if not existed:
                created.append(rel)
        for rel in deletes:
            _retry(lambda rel=rel: (root / rel).unlink())
        shutil.copy2(staging / "MANIFEST.json", root / "MANIFEST.json")
    except Exception:
        say("Errore durante la copia: rimetto i file di prima…")
        rollback(root, backup, saved, created, say)
        raise
    return saved, created


def run_install(root: Path, say) -> bool:
    ps1 = root / "install.ps1"
    if os.name != "nt" or not ps1.is_file():
        return True
    say("Aggiorno l'ambiente Python con install.ps1 (può richiedere qualche minuto)…")
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
                       cwd=str(root))
    return r.returncode == 0


def write_record(root: Path, status: str, from_v: str, to_v: str, message: str, backup: Path | None) -> None:
    p = root / "_update" / "last_update.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        "status": status, "from": from_v, "to": to_v, "message": message,
        "backup": str(backup) if backup else "", "time": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def relaunch(root: Path, say) -> None:
    exe = root / "MONOMATTE.exe"
    bat = root / "Avvia_MONOMATTE.bat"                              # versioni fino alla 0.1.x
    if os.name == "nt" and exe.is_file():
        say("Riapro MONOMATTE…")
        if os.environ.get("MONOMATTE_UPDATE_HIDDEN") == "1":        # collaudi headless
            subprocess.Popen([str(exe)], cwd=str(root), close_fds=True,
                             creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            os.startfile(str(exe))                                  # come un doppio clic
        return
    if not bat.is_file():
        say("MONOMATTE.exe non trovato: riapri MONOMATTE a mano.")
        return
    say("Riapro MONOMATTE…")
    if os.name != "nt":
        subprocess.Popen(["sh", str(bat)], cwd=str(root))
    elif os.environ.get("MONOMATTE_UPDATE_HIDDEN") == "1":          # collaudi headless: niente finestre
        subprocess.Popen(["cmd", "/c", str(bat)], cwd=str(root), creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        os.startfile(str(bat))                                      # come un doppio clic


def _set_title(text: str) -> None:
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleTitleW(text)
        except Exception:  # noqa: BLE001
            pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Installa un aggiornamento di MONOMATTE già scaricato.")
    ap.add_argument("--protocol", type=int, default=PROTOCOL)
    ap.add_argument("--root", required=True)
    ap.add_argument("--staging", required=True)
    ap.add_argument("--from-version", default="?")
    ap.add_argument("--to-version", required=True)
    ap.add_argument("--wait-pid", type=int, action="append", default=[])
    ap.add_argument("--relaunch", action="store_true")
    ap.add_argument("--no-pause", action="store_true")
    ap.add_argument("--skip-install", action="store_true")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    staging = Path(args.staging).resolve()
    say = Log(root / "_update" / "update_log.txt")
    from_v, to_v = args.from_version, args.to_version
    _set_title(f"Aggiornamento MONOMATTE v{from_v} -> v{to_v}")
    say(f"== Aggiornamento MONOMATTE v{from_v} -> v{to_v}")
    if args.protocol > PROTOCOL:
        say(f"Protocollo {args.protocol} non supportato da questo script (massimo {PROTOCOL}).")

    status, message, backup = "failed", "", None
    pids = list(args.wait_pid)
    if pids:
        say("Aspetto che MONOMATTE si chiuda…")
        if not wait_pid(pids[0], APP_EXIT_TIMEOUT_S):
            msg = "MONOMATTE non si è chiuso: aggiornamento annullato, nessun file toccato."
            say(msg)
            write_record(root, "aborted", from_v, to_v, msg, None)
            if not args.no_pause:
                input("Premi Invio per chiudere…")
            return 2
        for pid in pids[1:]:
            if not wait_pid(pid, OTHER_EXIT_TIMEOUT_S):
                say(f"  (il processo {pid} è ancora aperto: proseguo)")

    lock = root / "_update" / "apply.lock"
    try:
        fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
    except FileExistsError:
        if time.time() - lock.stat().st_mtime < 900:
            say("Un altro aggiornamento è già in corso: esco.")
            return 3
        lock.write_text(str(os.getpid()), encoding="utf-8")

    try:
        new_man = load_manifest(staging / "MANIFEST.json")
        if str(new_man.get("version")) != to_v:
            raise ValueError(f"il pacchetto è la versione {new_man.get('version')}, non {to_v}")
        new_files = new_man["files"]
        bad = [rel for rel in new_files if not rel_path_ok(rel)]
        if bad:
            raise ValueError(f"percorsi non ammessi nel pacchetto: {bad[:3]}")
        for rel, sha in new_files.items():
            if sha256_file(staging / rel) != str(sha).lower():
                raise ValueError(f"{rel} non corrisponde al manifest")
        old_files = None
        if (root / "MANIFEST.json").is_file():
            try:
                old_files = load_manifest(root / "MANIFEST.json")["files"]
            except (OSError, ValueError):
                say("  (MANIFEST.json installato non leggibile: non tolgo file vecchi)")
        writes, deletes, unchanged = make_plan(root, staging, new_files, old_files)
        say(f"File da aggiornare: {len(writes)} · da togliere: {len(deletes)} · invariati: {unchanged}")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = root / "_backup" / f"v{from_v}_{stamp}"
        saved, created = apply_plan(root, staging, writes, deletes, backup, say)
        say(f"Backup dei file sostituiti: {backup}")
        if any(rel in INSTALL_TRIGGERS for rel in writes) and not args.skip_install:
            if not run_install(root, say):
                say("install.ps1 non è riuscito: rimetto la versione precedente.")
                rollback(root, backup, saved, created, say)
                raise RuntimeError("aggiornamento dell'ambiente Python non riuscito (connessione?)")
        status, message = "ok", f"MONOMATTE aggiornato a v{to_v}."
        say(message)
    except Exception as e:  # noqa: BLE001
        status = "failed"
        message = f"Aggiornamento a v{to_v} non riuscito: {e}. Resta la versione v{from_v}."
        say(message)
        say(traceback.format_exc())
    finally:
        try:
            lock.unlink()
        except OSError:
            pass

    write_record(root, status, from_v, to_v, message, backup)
    if args.relaunch:
        relaunch(root, say)
    if status != "ok" and not args.no_pause:
        input("Premi Invio per chiudere…")
    elif status == "ok":
        time.sleep(2.0)
    return 0 if status == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
