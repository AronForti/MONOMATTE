"""Prova dell'aggiornamento contro il GitHub vero, da lanciare dopo ogni release. Headless, non cambia nulla online.

  1. con il codice dell'app (monomatte.updater) legge le release pubbliche, scarica l'ultimo zip e lo verifica
     (SHA-256 pubblicato, MANIFEST); poi controlla che sia stato costruito dal tag giusto (stesso commit, stessi
     file, più il launcher MONOMATTE.exe compilato), che ci sia l'installatore MONOMATTE.exe e che i .ps1 abbiano
     fine riga CRLF e solo ASCII;
  2. ricava da quello zip una versione finta precedente (0.0.9) e la installa in una cartella temporanea;
  3. avvia l'app installata senza finto GitHub: la finestra di aggiornamento deve proporre la release vera;
  4. «Aggiorna e riavvia»: download dal GitHub vero, installazione, riavvio da MONOMATTE.exe;
  5. i file installati coincidono byte per byte con quelli pubblicati; config e file dell'utente intatti, backup.

Uso: .venv\\Scripts\\python.exe tests\\check_github_update.py
Usa le porte 7894/9234 come test_update_e2e.py (non lanciarli insieme). Chiude solo i processi avviati qui.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import harness  # noqa: E402  (mette in sys.path anche ROOT e tools/)
from monomatte import updater  # noqa: E402

APP_PORT = 7894
CDP_PORT = 9234
OLD = "0.0.9"
OUT = ROOT / "tests" / "out" / "github_update"
CRLF_ASCII = ("install.ps1",)
BUILT = ("MONOMATTE.exe",)          # nel pacchetto ma non nel repository: si compila nella Release
RESULTS: list = []


def check(name: str, cond, detail: str = "") -> None:
    RESULTS.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name}" + (f"  ({detail})" if detail else ""), flush=True)


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def git_out(*args: str) -> bytes:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True).stdout


def note_mark(notes: str) -> str:
    """Inizio della prima voce delle note, senza markdown: deve comparire nella finestra dell'app."""
    for line in notes.splitlines():
        if line.lstrip().startswith(("-", "*")):
            text = re.sub(r"[*`_]", "", line.lstrip()[1:]).strip()
            return text[:25].strip()
    return ""


def run_node(mode: str, new: str, mark: str, shot: Path | None = None) -> int:
    args = ["node", str(ROOT / "tests" / "test_update_e2e.mjs"), str(CDP_PORT), f"http://127.0.0.1:{APP_PORT}/",
            mode, OLD, new, mark] + ([str(shot)] if shot else [])
    r = subprocess.run(args, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=240)
    for line in (r.stdout + r.stderr).splitlines():
        if line.strip():
            print("   " + line)
    return r.returncode


def check_package(staging: Path, rel) -> dict:
    man = json.loads((staging / "MANIFEST.json").read_text(encoding="utf-8"))
    tag_commit = git_out("rev-parse", f"{rel.tag}^{{commit}}").decode().strip()
    check("pacchetto costruito dal commit del tag", man.get("commit") == tag_commit and bool(tag_commit),
          f"{man.get('commit', '')[:10]} / {tag_commit[:10]}")
    differ = []
    for name in man["files"]:
        if name in BUILT:
            continue
        published = (staging / name).read_bytes().replace(b"\r\n", b"\n")
        in_tag = git_out("show", f"{rel.tag}:{name}").replace(b"\r\n", b"\n")
        if published != in_tag:
            differ.append(name)
    check(f"i {len(man['files']) - len(BUILT)} file del pacchetto sono quelli del tag", not differ,
          ", ".join(differ[:5]))
    exe = staging / "MONOMATTE.exe"
    check("launcher MONOMATTE.exe nel pacchetto (eseguibile Windows)",
          exe.is_file() and exe.read_bytes()[:2] == b"MZ" and exe.stat().st_size > 20_000)
    for name in CRLF_ASCII:
        p = staging / name
        if not p.is_file():
            continue
        data = p.read_bytes()
        lf_alone = data.count(b"\n") - data.count(b"\r\n")
        check(f"{name}: fine riga CRLF e solo ASCII", lf_alone == 0 and data.count(b"\r\n") > 0
              and all(b < 128 for b in data), f"LF isolati {lf_alone}")
    return man


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    if harness.port_open(APP_PORT) or harness.port_open(CDP_PORT):
        print(f"Porta {APP_PORT} o {CDP_PORT} già occupata")
        return 2
    res = updater.check(current=OLD, include_prerelease=False)
    check("GitHub risponde con le release pubbliche", res.ok and res.latest is not None, res.error)
    if not res.ok or res.latest is None:
        return 1
    rel = res.latest
    new = rel.version
    mark = note_mark(rel.notes)
    check(f"ultima release v{new} installabile (zip + SHA-256) e con note", rel.installable and bool(mark),
          f"{rel.zip_name}, {rel.zip_size} B")
    r_gh = subprocess.run(["gh", "release", "view", rel.tag, "--repo", updater.REPO, "--json", "assets"],
                          capture_output=True, text=True)
    assets = [a["name"] for a in json.loads(r_gh.stdout or "{}").get("assets", [])] if r_gh.returncode == 0 else []
    check("installatore MONOMATTE.exe tra gli allegati della release", "MONOMATTE.exe" in assets, str(assets))

    tmp = Path(tempfile.mkdtemp(prefix="mm_ghupd_"))
    inst = tmp / "MONOMATTE"
    app = edge = None
    relaunched: list = []
    try:
        staging = updater.download_and_stage(rel, root=tmp / "verifica")
        check("download dal GitHub vero verificato dal codice dell'app (SHA-256 + manifest)", staging.is_dir())
        man = check_package(staging, rel)

        old_pkg = harness.package_version(staging, OLD, tmp / "dist_old", "### Correzioni\n- versione finta di partenza.")
        updater.safe_extract(old_pkg["zip"], inst)
        (inst / "config.json").write_text(json.dumps({"proxy_max_side": 1280}, indent=2) + "\n", encoding="utf-8")
        user_file = inst / "output" / "lavoro_utente.mov"
        user_file.parent.mkdir(parents=True, exist_ok=True)
        user_file.write_bytes(b"matte di prova")
        cfg_before = sha(inst / "config.json")
        check(f"installazione finta v{OLD} pronta", (inst / "MANIFEST.json").is_file())

        app = harness.start_app(inst, APP_PORT, OUT / "app_before.log",
                                {"MONOMATTE_UPDATE_API": "", "MONOMATTE_UPDATE_HIDDEN": "1",
                                 "MONOMATTE_SILENZIOSO": "1"})
        check("app installata in ascolto", harness.wait_up(APP_PORT, app))
        edge = harness.start_edge(CDP_PORT, tmp / "edge_profile", OUT / "edge.log")

        rc = run_node("before", new, mark, OUT / "finestra_aggiornamento.png")
        check(f"finestra con la release vera v{new} e avvio dell'installazione (CDP)", rc == 0)
        try:
            code = app.wait(120)
        except subprocess.TimeoutExpired:
            code = None
        check("la vecchia app si chiude da sola con codice 0", code == 0, f"exit={code}")

        t0 = time.time()
        up = False
        while time.time() - t0 < 240:
            pid = harness.listening_pid(APP_PORT)
            if pid:
                relaunched.append(pid)
                up = harness.wait_up(APP_PORT, None, 120)
                break
            time.sleep(0.5)
        exe_pid = harness.launcher_ancestor(relaunched[-1], inst) if relaunched else None
        check("MONOMATTE riaperto da MONOMATTE.exe dopo l'installazione", up and exe_pid is not None,
              f"{time.time() - t0:.0f} s, exe={exe_pid}")
        if exe_pid:
            relaunched.append(exe_pid)

        differ = [n for n, h in man["files"].items() if not (inst / n).is_file() or sha(inst / n) != h]
        inst_man = json.loads((inst / "MANIFEST.json").read_text(encoding="utf-8"))
        check(f"file installati identici a quelli pubblicati (v{new})", not differ and inst_man == man,
              ", ".join(differ[:5]))
        backups = list((inst / "_backup").iterdir()) if (inst / "_backup").is_dir() else []
        check(f"backup della v{OLD}", len(backups) == 1 and (backups[0] / "monomatte" / "__init__.py").is_file())
        check("file dell'utente e config.json intatti",
              user_file.read_bytes() == b"matte di prova" and sha(inst / "config.json") == cfg_before)
        log_txt = (inst / "_update" / "update_log.txt").read_text(encoding="utf-8", errors="replace")
        check("log dell'installazione completo", f"aggiornato a v{new}" in log_txt, log_txt[-200:])

        rc2 = run_node("after", new, mark)
        check("app riaperta: versione nuova e avviso di aggiornamento (CDP)", rc2 == 0)
    finally:
        if edge is not None:
            harness.kill_tree(edge.pid)
        for pid in reversed(relaunched):
            cmd, cwd = harness.process_info(pid)
            if str(inst).lower() in cmd or cwd.startswith(str(inst).lower()):
                harness.kill_tree(pid)
        if app is not None and app.poll() is None:
            harness.kill_tree(app.pid)
        for _ in range(20):
            if not harness.port_open(APP_PORT) and not harness.port_open(CDP_PORT):
                break
            time.sleep(0.5)
        if (inst / "_update" / "update_log.txt").is_file():
            shutil.copy2(inst / "_update" / "update_log.txt", OUT / "update_log.txt")
        time.sleep(1.0)
        shutil.rmtree(tmp, ignore_errors=True)
    free = not harness.port_open(APP_PORT) and not harness.port_open(CDP_PORT)
    check(f"porte {APP_PORT}/{CDP_PORT} libere e cartella temporanea tolta", free and not tmp.exists())
    ok = sum(RESULTS)
    print(f"\n{ok}/{len(RESULTS)} controlli superati")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
