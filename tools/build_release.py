"""Costruisce il pacchetto di release di MONOMATTE: solo codice, niente pesi né ambienti Python.

Crea in --out (default dist/):
  MONOMATTE-vX.Y.Z.zip          cartella MONOMATTE/ con il codice, il launcher MONOMATTE.exe e MANIFEST.json
                                (SHA-256 di ogni file): lo usa l'aggiornamento dall'app
  MONOMATTE-vX.Y.Z.zip.sha256   impronta dello zip (la verifica l'aggiornamento automatico dell'app)
  MONOMATTE.exe                 installatore: lo stesso exe con lo zip incorporato (il file da scaricare)
  release_notes.md              sezione "## [X.Y.Z]" di CHANGELOG.md (diventa il testo della release GitHub)

Uso:
  python tools/build_release.py                     # versione letta da monomatte/__init__.py
  python tools/build_release.py --version 0.2.0     # fallisce se non coincide con monomatte/__init__.py
  python tools/build_release.py --check             # prova di costruzione in una cartella temporanea
  python tools/build_release.py --no-exe            # solo lo zip, senza MONOMATTE.exe (es. fuori da Windows)

Solo libreria standard. MONOMATTE.exe si compila con il csc.exe di .NET Framework (Windows, anche su GitHub Actions).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_launcher  # noqa: E402

TOP = "MONOMATTE"
# Cosa entra nel pacchetto (percorsi relativi, glob ammessi). I test, gli strumenti di sviluppo e le
# immagini della documentazione restano solo su GitHub.
INCLUDE = [
    "app.py", "cli.py", "stabilizza.py", "requirements.txt", "install.ps1", "MONOMATTE.exe",
    "README.md", "CHANGELOG.md", "LICENSE",
    "monomatte/*.py", "monomatte/MONOMATTE.ico", "tools/apply_update.py", "tools/pytorch_condiviso.py", "docs/*.md",
]
REQUIRED = [
    "app.py", "monomatte/__init__.py", "monomatte/updater.py", "tools/apply_update.py",
    "install.ps1", "requirements.txt", "CHANGELOG.md",
]
LAUNCHER = "MONOMATTE.exe"
_VERSION_RE = re.compile(r"^__version__\s*=\s*[\"']([^\"']+)[\"']", re.M)


class BuildError(RuntimeError):
    pass


def read_version(src: Path) -> str:
    m = _VERSION_RE.search((src / "monomatte" / "__init__.py").read_text(encoding="utf-8"))
    if not m:
        raise BuildError("__version__ non trovato in monomatte/__init__.py")
    return m.group(1)


def tracked_files(src: Path) -> set | None:
    """File versionati in git (None se non è un repository): evita di impacchettare file locali."""
    if not (src / ".git").exists():
        return None
    try:
        out = subprocess.run(["git", "-C", str(src), "ls-files", "-z"], capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return {p for p in out.decode("utf-8").split("\0") if p}


def collect_files(src: Path, include=INCLUDE) -> list:
    """File del pacchetto. In un repository git solo quelli versionati (MONOMATTE.exe si compila a parte)."""
    tracked = tracked_files(src)
    found: set = set()
    for pattern in include:
        for p in src.glob(pattern):
            if p.is_file():
                rel = p.relative_to(src).as_posix()
                if tracked is None or rel in tracked:
                    found.add(rel)
    missing = [r for r in REQUIRED if r not in found]
    if missing:
        raise BuildError(f"file obbligatori mancanti nel pacchetto: {missing}")
    return sorted(found)


def release_notes(changelog: str, version: str) -> str:
    """Testo della sezione '## [version]' di CHANGELOG.md (senza il titolo)."""
    lines = changelog.splitlines()
    start = None
    head = re.compile(r"^##\s+\[" + re.escape(version) + r"\]")
    for i, line in enumerate(lines):
        if head.match(line):
            start = i + 1
            break
    if start is None:
        return ""
    end = len(lines)
    for j in range(start, len(lines)):
        if re.match(r"^##\s+\[", lines[j]):
            end = j
            break
    return "\n".join(lines[start:end]).strip()


def _zip_time(src: Path) -> tuple:
    """Data fissa per uno zip riproducibile: quella dell'ultimo commit, se c'è."""
    ts = None
    try:
        out = subprocess.run(["git", "-C", str(src), "log", "-1", "--format=%ct"], capture_output=True, text=True)
        if out.returncode == 0 and out.stdout.strip():
            ts = int(out.stdout.strip())
    except OSError:
        pass
    t = time.gmtime(ts) if ts else time.gmtime()
    return (max(t.tm_year, 1980), t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec - t.tm_sec % 2)


def _commit(src: Path) -> str:
    try:
        out = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True, text=True)
        return out.stdout.strip() if out.returncode == 0 else ""
    except OSError:
        return ""


def build_package(src: Path, out: Path, version: str | None = None, notes_required: bool = True,
                  include=INCLUDE, extra: dict | None = None) -> dict:
    """Zip di release. `extra` = {percorso nel pacchetto: file da usare} (es. il launcher appena compilato)."""
    src = src.resolve()
    real = read_version(src)
    if version and version != real:
        raise BuildError(f"la versione richiesta ({version}) non coincide con monomatte/__init__.py ({real})")
    version = real
    files = collect_files(src, include)
    sources = {rel: src / rel for rel in files}
    for rel, path in (extra or {}).items():
        sources[rel] = Path(path)
    files = sorted(sources)
    notes = release_notes((src / "CHANGELOG.md").read_text(encoding="utf-8"), version)
    if notes_required and not notes:
        raise BuildError(f"CHANGELOG.md non ha la sezione '## [{version}]' con le note di rilascio")

    manifest = {"name": "MONOMATTE", "version": version, "commit": _commit(src), "files": {}}
    for rel in files:
        manifest["files"][rel] = hashlib.sha256(sources[rel].read_bytes()).hexdigest()

    out.mkdir(parents=True, exist_ok=True)
    zip_name = f"MONOMATTE-v{version}.zip"
    zip_path = out / zip_name
    stamp = _zip_time(src)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        entries = [(rel, sources[rel].read_bytes()) for rel in files]
        entries.append(("MANIFEST.json", (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")))
        for rel, data in sorted(entries):
            info = zipfile.ZipInfo(f"{TOP}/{rel}", date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)
    zip_bytes = buf.getvalue()
    zip_path.write_bytes(zip_bytes)
    digest = hashlib.sha256(zip_bytes).hexdigest()
    (out / f"{zip_name}.sha256").write_text(f"{digest}  {zip_name}\n", encoding="utf-8")
    (out / "release_notes.md").write_text((notes or f"MONOMATTE v{version}") + "\n", encoding="utf-8")
    _self_check(zip_path, manifest)
    return {"version": version, "zip": zip_path, "sha256": digest, "files": len(files), "notes": notes,
            "size": len(zip_bytes)}


def _self_check(zip_path: Path, manifest: dict) -> None:
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        for rel, sha in manifest["files"].items():
            n = f"{TOP}/{rel}"
            if n not in names or hashlib.sha256(zf.read(n)).hexdigest() != sha:
                raise BuildError(f"verifica fallita per {rel}")
        if f"{TOP}/MANIFEST.json" not in names:
            raise BuildError("MANIFEST.json mancante nello zip")


def build_all(src: Path, out: Path, version: str | None = None, notes_required: bool = True,
              exe: bool = True) -> dict:
    """Zip con il launcher MONOMATTE.exe e, accanto, l'installatore MONOMATTE.exe con lo zip incorporato."""
    if not exe:
        return build_package(src, out, version, notes_required)
    real = read_version(src)
    with tempfile.TemporaryDirectory(prefix="mm_launcher_") as tmp:
        try:
            launcher = build_launcher.build(Path(tmp) / LAUNCHER, real)
        except build_launcher.LauncherError as e:
            raise BuildError(str(e)) from e
        info = build_package(src, out, version, notes_required, extra={LAUNCHER: launcher})
    try:
        info["installer"] = build_launcher.build(Path(out) / LAUNCHER, info["version"], payload=info["zip"])
        info["installer_size"] = info["installer"].stat().st_size
    except build_launcher.LauncherError as e:
        raise BuildError(str(e)) from e
    return info


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Costruisce lo zip di release di MONOMATTE.")
    ap.add_argument("--version", help="versione attesa (es. 0.2.0, anche con la v davanti)")
    ap.add_argument("--out", default=str(ROOT / "dist"))
    ap.add_argument("--check", action="store_true", help="costruisce in una cartella temporanea e verifica")
    ap.add_argument("--allow-missing-notes", action="store_true")
    ap.add_argument("--no-exe", action="store_true", help="solo lo zip, senza compilare MONOMATTE.exe")
    args = ap.parse_args(argv)
    version = args.version[1:] if args.version and args.version[:1] in "vV" else args.version
    exe = not args.no_exe
    try:
        if args.check:
            with tempfile.TemporaryDirectory(prefix="mm_build_") as tmp:
                info = build_all(ROOT, Path(tmp), version, not args.allow_missing_notes, exe)
        else:
            info = build_all(ROOT, Path(args.out), version, not args.allow_missing_notes, exe)
    except BuildError as e:
        print(f"ERRORE: {e}", file=sys.stderr)
        return 1
    print(f"MONOMATTE v{info['version']}: {info['files']} file, zip {info['size'] / 1024:.0f} KB, "
          f"sha256 {info['sha256'][:16]}…" + ("" if args.check else f" -> {info['zip']}"))
    if info.get("installer") is not None:
        print(f"installatore MONOMATTE.exe: {info['installer_size'] / 1024:.0f} KB"
              + ("" if args.check else f" -> {info['installer']}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
