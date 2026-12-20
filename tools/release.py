"""Pubblica una nuova versione di MONOMATTE. Si lancia solo quando Aron dice «rilascia».

Passi:
  1. controlla che il repository sia pulito, su main e non indietro rispetto a GitHub;
  2. calcola la nuova versione (--bump patch|minor|major oppure --version X.Y.Z);
  3. sposta le voci di "## [Non rilasciato]" del CHANGELOG sotto "## [X.Y.Z] - data";
  4. aggiorna monomatte/__init__.py, lancia i collaudi dell'updater e prova a costruire il pacchetto;
  5. commit "Rilascio vX.Y.Z", tag vX.Y.Z, push di main e del tag;
  6. GitHub Actions (.github/workflows/release.yml) costruisce lo zip e pubblica la release con le note:
     le app dei colleghi la vedono al controllo successivo (all'avvio e ogni 6 ore).

Uso:
  python tools/release.py --bump minor --dry-run    # mostra versione e note senza toccare nulla
  python tools/release.py --bump minor --yes        # pubblica
  python tools/release.py --version 1.0.0 --yes
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_release  # noqa: E402

UNRELEASED_RE = re.compile(r"^##\s+\[Non rilasciato\][^\n]*$", re.M)
NEXT_SECTION_RE = re.compile(r"^##\s+\[", re.M)
VER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def git(*args: str, check: bool = True) -> str:
    r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} non riuscito:\n{r.stderr.strip()}")
    return (r.stdout or "").strip()


def bump(version: str, part: str) -> str:
    m = VER_RE.match(version)
    if not m:
        raise SystemExit(f"Versione attuale non valida: {version}")
    major, minor, patch = map(int, m.groups())
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def today_rome() -> str:
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo("Europe/Rome")).date().isoformat()
    except Exception:  # noqa: BLE001 - tzdata assente: data locale del PC
        return datetime.date.today().isoformat()


def split_unreleased(text: str) -> tuple:
    m = UNRELEASED_RE.search(text)
    if not m:
        raise SystemExit("CHANGELOG.md non ha la sezione '## [Non rilasciato]'.")
    nxt = NEXT_SECTION_RE.search(text, m.end())
    end = nxt.start() if nxt else len(text)
    return text[:m.end()], text[m.end():end], text[end:]


def has_entries(body: str) -> bool:
    clean = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    return any(line.strip().startswith(("-", "*")) for line in clean.splitlines())


def run_checks(version: str) -> None:
    py = sys.executable
    for cmd in ([py, str(ROOT / "tests" / "test_updater.py")],
                [py, str(ROOT / "tools" / "build_release.py"), "--check", "--version", version]):
        print("·", " ".join(Path(c).name if i < 2 else c for i, c in enumerate(cmd)), flush=True)
        r = subprocess.run(cmd, cwd=str(ROOT))
        if r.returncode != 0:
            raise RuntimeError(f"controllo non superato: {' '.join(cmd)}")


def wait_release(tag: str, timeout_s: int = 600) -> None:
    if not shutil.which("gh"):
        print("gh non installato: controlla la release su GitHub, scheda Actions.")
        return
    print(f"Aspetto che GitHub Actions pubblichi la release {tag}…", flush=True)
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        r = subprocess.run(["gh", "release", "view", tag, "--json", "url,assets"], cwd=str(ROOT),
                           capture_output=True, text=True)
        if r.returncode == 0:
            data = json.loads(r.stdout)
            names = [a.get("name") for a in data.get("assets", [])]
            if any(n and n.endswith(".zip") for n in names):
                print(f"Release pubblicata: {data.get('url')}")
                print("Allegati: " + ", ".join(names))
                return
        time.sleep(10)
    print("La release non è ancora comparsa: controlla la scheda Actions del repository.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Pubblica una nuova versione di MONOMATTE.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--bump", choices=["patch", "minor", "major"])
    g.add_argument("--version")
    ap.add_argument("--yes", action="store_true", help="non chiedere conferma")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--skip-checks", action="store_true")
    ap.add_argument("--no-wait", action="store_true", help="non aspettare la release su GitHub")
    ap.add_argument("--trailer", action="append", default=[], help="riga in coda al messaggio di commit")
    args = ap.parse_args(argv)

    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    if branch != "main":
        raise SystemExit(f"Sei sul branch {branch}: i rilasci partono da main.")
    if git("status", "--porcelain"):
        raise SystemExit("Ci sono modifiche non salvate in git: fai prima commit (o annullale).")
    git("remote", "get-url", "origin")
    git("fetch", "--quiet", "origin")
    behind = git("rev-list", "--count", "HEAD..origin/main", check=False) or "0"
    if behind != "0":
        raise SystemExit(f"main è indietro di {behind} commit rispetto a GitHub: fai prima git pull.")

    current = build_release.read_version(ROOT)
    new = (args.version[1:] if args.version and args.version[:1] in "vV" else args.version) or bump(current, args.bump)
    if not VER_RE.match(new):
        raise SystemExit(f"Versione non valida: {new}")
    new_t, cur_t = tuple(map(int, new.split("."))), tuple(map(int, current.split(".")))
    # --version uguale all'attuale è ammessa solo se quella versione non è mai uscita (primo rilascio): lo
    # garantisce il controllo sul tag qui sotto
    if new_t < cur_t or (new_t == cur_t and not args.version):
        raise SystemExit(f"La nuova versione ({new}) deve essere maggiore di quella attuale ({current}).")
    tag = f"v{new}"
    if git("tag", "-l", tag) or git("ls-remote", "--tags", "origin", tag, check=False):
        raise SystemExit(f"Il tag {tag} esiste già.")

    cl_path = ROOT / "CHANGELOG.md"
    text = cl_path.read_text(encoding="utf-8")
    head, body, tail = split_unreleased(text)
    if not has_entries(body):
        raise SystemExit("La sezione '## [Non rilasciato]' del CHANGELOG è vuota: scrivi prima le note.")
    notes = body.strip()
    new_text = f"{head}\n\n## [{new}] - {today_rome()}\n\n{notes}\n\n{tail.lstrip()}".rstrip() + "\n"

    print(f"MONOMATTE {current} -> {new} (tag {tag})\n\nNote di rilascio:\n{notes}\n")
    if args.dry_run:
        print("(prova: nessun file modificato)")
        return 0
    if not args.yes and input(f"Pubblico {tag}? [s/N] ").strip().lower() not in ("s", "si", "sì", "y", "yes"):
        print("Annullato.")
        return 1

    init_path = ROOT / "monomatte" / "__init__.py"
    init_old = init_path.read_text(encoding="utf-8")
    init_new = re.sub(r"^__version__\s*=\s*[\"'][^\"']+[\"']", f'__version__ = "{new}"', init_old, count=1, flags=re.M)
    cl_path.write_text(new_text, encoding="utf-8")
    init_path.write_text(init_new, encoding="utf-8")
    try:
        if not args.skip_checks:
            run_checks(new)
    except RuntimeError as e:
        cl_path.write_text(text, encoding="utf-8")
        init_path.write_text(init_old, encoding="utf-8")
        raise SystemExit(f"{e}\nNessun commit fatto: CHANGELOG e versione rimessi com'erano.")

    message = f"Rilascio v{new}\n\n{notes}\n"
    if args.trailer:
        message += "\n" + "\n".join(args.trailer) + "\n"
    git("add", "CHANGELOG.md", "monomatte/__init__.py")
    git("commit", "-q", "-m", message)
    git("tag", "-a", tag, "-m", f"MONOMATTE {tag}")
    git("push", "-q", "origin", "main")
    git("push", "-q", "origin", tag)
    print(f"Tag {tag} pubblicato su GitHub.")
    if not args.no_wait:
        wait_release(tag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
