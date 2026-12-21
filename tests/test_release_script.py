"""Collaudo di tools/release.py su un repository git finto (cartella temporanea + remoto «origin» locale):
primo rilascio alla versione attuale, rifiuti (tag già usato, note vuote, modifiche non salvate, versione
minore), rilascio successivo con --bump, tag e commit spinti sul remoto, trailer nel messaggio.
Non usa la rete né GitHub (--no-wait) e non tocca il repository vero.

Uso: .venv\\Scripts\\python.exe tests\\test_release_script.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS: list = []


def check(name: str, cond, detail: str = "") -> None:
    RESULTS.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name}" + (f"  ({detail})" if detail else ""), flush=True)


def rmtree_rw(path: Path) -> None:
    """Cancella anche i file in sola lettura (git segna così i suoi oggetti su Windows)."""
    import os
    import stat

    def _force(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    shutil.rmtree(path, onerror=_force)


def git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


def before(text: str, a: str, b: str) -> bool:
    """`a` compare prima di `b` nel testo (entrambi presenti)."""
    return a in text and b in text and text.index(a) < text.index(b)


def release(repo: Path, *args: str) -> tuple:
    import os
    r = subprocess.run([sys.executable, str(repo / "tools" / "release.py"), "--no-wait", "--skip-checks", *args],
                       cwd=str(repo), capture_output=True, text=True, encoding="utf-8", errors="replace", input="",
                       env=dict(os.environ, PYTHONUTF8="1"))
    return r.returncode, (r.stdout + r.stderr).strip()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="mm_rel_test_"))
    try:
        origin = tmp / "origin.git"
        repo = tmp / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        git(repo, "config", "user.name", "Collaudo")
        git(repo, "config", "user.email", "collaudo@example.invalid")
        git(repo, "config", "core.autocrlf", "false")
        (repo / "tools").mkdir()
        for name in ("release.py", "build_release.py", "build_launcher.py"):   # build_release importa build_launcher
            shutil.copy2(ROOT / "tools" / name, repo / "tools" / name)
        (repo / "monomatte").mkdir()
        (repo / "monomatte" / "__init__.py").write_text('"""MONOMATTE"""\n__version__ = "0.1.0"\n', encoding="utf-8")
        cl = repo / "CHANGELOG.md"
        cl.write_text("# Novità di MONOMATTE\n\n## [Non rilasciato]\n\n### Novità\n- Prima versione per i colleghi.\n",
                      encoding="utf-8")
        (repo / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")   # come nel repository vero
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "Inizio")
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "-u", "origin", "main")

        rc, out = release(repo, "--bump", "patch", "--dry-run")
        check("--dry-run mostra versione e note senza toccare nulla",
              rc == 0 and "0.1.0 -> 0.1.1" in out and "Prima versione" in out and not git(repo, "status", "--porcelain"),
              out.splitlines()[0] if out else "")

        rc, out = release(repo, "--version", "0.0.9", "--yes")
        check("rifiuta una versione minore dell'attuale", rc != 0 and "maggiore" in out)

        rc, out = release(repo, "--version", "0.1.0", "--yes", "--trailer", "Co-Authored-By: Collaudo <x@example.invalid>")
        text = cl.read_text(encoding="utf-8")
        msg = git(repo, "log", "-1", "--format=%B")
        check("primo rilascio alla versione attuale (v0.1.0 mai uscita)", rc == 0, out[-200:])
        check("CHANGELOG: note spostate sotto ## [0.1.0] e sezione Non rilasciato vuota",
              "## [0.1.0] - " in text and before(text, "## [Non rilasciato]", "## [0.1.0]")
              and "Prima versione" in text.split("## [0.1.0]")[-1])
        check("tag v0.1.0 e main spinti sul remoto",
              "refs/tags/v0.1.0" in git(repo, "ls-remote", "--tags", "origin")
              and git(repo, "rev-parse", "HEAD") == git(repo, "ls-remote", "origin", "refs/heads/main").split()[0])
        check("commit «Rilascio v0.1.0» con note (accenti intatti) e trailer",
              msg.startswith("Rilascio v0.1.0") and "### Novità" in msg and "Prima versione" in msg
              and msg.rstrip().endswith("<x@example.invalid>"))

        rc, out = release(repo, "--version", "0.1.0", "--yes")
        check("rifiuta un tag già usato", rc != 0 and "esiste già" in out)

        rc, out = release(repo, "--bump", "patch", "--yes")
        check("rifiuta il rilascio se le note sono vuote", rc != 0 and "vuota" in out)

        cl.write_text(cl.read_text(encoding="utf-8").replace(
            "## [Non rilasciato]\n", "## [Non rilasciato]\n\n### Correzioni\n- Stop interrompe subito il batch.\n", 1),
            encoding="utf-8")
        rc, out = release(repo, "--bump", "minor", "--yes")
        check("rifiuta con modifiche non salvate in git", rc != 0 and "non salvate" in out)

        git(repo, "commit", "-q", "-am", "Note")
        git(repo, "push", "-q", "origin", "main")
        rc, out = release(repo, "--bump", "minor", "--yes")
        init = (repo / "monomatte" / "__init__.py").read_text(encoding="utf-8")
        text = cl.read_text(encoding="utf-8")
        check("rilascio successivo con --bump minor -> v0.2.0", rc == 0 and '__version__ = "0.2.0"' in init, out[-200:])
        check("CHANGELOG: v0.2.0 sopra v0.1.0, ciascuna con le sue note",
              before(text, "## [0.2.0]", "## [0.1.0]")
              and "Stop interrompe" in text.split("## [0.2.0]")[-1].split("## [0.1.0]")[0])
        check("tag v0.2.0 sul remoto e albero pulito",
              "refs/tags/v0.2.0" in git(repo, "ls-remote", "--tags", "origin") and not git(repo, "status", "--porcelain"))
    finally:
        rmtree_rw(tmp)
    check("cartella temporanea rimossa", not tmp.exists())
    ok = sum(RESULTS)
    print(f"\n{ok}/{len(RESULTS)} controlli superati")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
