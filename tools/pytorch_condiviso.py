"""PyTorch già installata sul PC: MONOMATTE la usa invece di riscaricarla (3,5 GB da scaricare, 7 GB su disco).

Lo lancia install.ps1 con il Python del venv di MONOMATTE (solo libreria standard, output solo ASCII):

  collega   cerca sui dischi fissi di questo PC un ambiente Python con la stessa PyTorch (stessa versione, stessa
            CUDA, Python 3.12 a 64 bit: per esempio ComfyUI o un'altra copia di MONOMATTE) e la collega al venv
            senza copiarla:
              - .venv\\monomatte-pytorch\\  collegamenti (junction) alle cartelle del pacchetto dell'altro ambiente;
              - monomatte_pytorch_condiviso.pth in site-packages: aggiunge quella cartella al percorso di Python,
                dopo site-packages (una PyTorch installata davvero nel venv avrebbe sempre la precedenza), e manda
                le cache .pyc in .venv\\monomatte-pycache, così Python non scrive nella cartella dell'altro programma;
              - una copia della scheda del pacchetto (dist-info) in site-packages, perché uv la veda installata.
                Il suo RECORD elenca solo la scheda: se un giorno uv disinstallasse PyTorch dal venv, toglierebbe
                la scheda e mai i file dell'altro ambiente.
            Con --senza-prova (install.ps1) non prova l'import: lo fa `prova` dopo che uv ha installato le piccole
            librerie da cui PyTorch dipende; senza, prova subito `import torch` in un processo a parte.
  prova     `import torch` dal venv: versione, CUDA e provenienza dal collegamento; se non va, toglie tutto
            (codice 3) e install.ps1 la scarica.
  scollega  toglie collegamenti, file .pth, cache .pyc e schede copiate (mai i file dell'altro ambiente).
  cerca     solo la ricerca, risultato in JSON (collaudi).

Codici di uscita di collega: 0 collegata; 3 non collegata (già installata nel venv, nessuna adatta, prova non
riuscita): install.ps1 prosegue e uv la scarica; 2 argomenti sbagliati.

In .venv\\.monomatte-pytorch-condiviso restano l'ambiente usato (site=) e i percorsi da controllare (controlla=):
MONOMATTE.exe li verifica a ogni avvio e, se l'altro programma ha tolto o cambiato PyTorch, rifà l'installazione.
install.ps1 toglie gli stessi file all'inizio di ogni installazione (Remove-SharedTorch): i nomi vanno tenuti uguali.
"""
from __future__ import annotations

import argparse
import csv
import ctypes
import json
import os
import shutil
import subprocess
import sys
import time
from collections import deque
from pathlib import Path

SHIM_DIR = "monomatte-pytorch"                 # dentro .venv
PTH_NAME = "monomatte_pytorch_condiviso.pth"   # dentro site-packages
INFO_NAME = ".monomatte-pytorch-condiviso"     # dentro .venv
PYCACHE_DIR = "monomatte-pycache"              # dentro .venv: cache .pyc di tutto il venv quando PyTorch è condivisa
MARKER = "MONOMATTE-CONDIVISO"                 # file dentro ogni scheda dist-info copiata
WHEEL_TAG = "cp312-cp312-win_amd64"

# Cartelle in cui non si scende: sistema, cache, sorgenti, giochi. Il confronto è senza maiuscole.
SKIP_DIRS = {
    "windows", "winsxs", "$recycle.bin", "system volume information", "recovery", "perflogs", "msocache",
    "config.msi", "windowsapps", "packages", "node_modules", ".git", ".svn", ".hg", "__pycache__", ".cache",
    "cache", "caches", "temp", "tmp", "pkgs", "microsoft", "google", "mozilla", "nvidia", "nvidia corporation",
    "steamapps", "epic games", "crashdumps", "d3dscache", "npm-cache", "pip", "uv", "huggingface",
}
DEFAULT_DEPTH = 6        # cartelle di ambiente fino a 6 livelli sotto la radice (es. <cartella utente>\Documents\ComfyUI\.venv)
DEFAULT_SECONDS = 25.0
DEFAULT_MAX_DIRS = 400_000


def say(msg: str) -> None:
    print(msg.encode("ascii", "replace").decode("ascii"), flush=True)


def dist_name(pkg: str, version: str) -> str:
    return f"{pkg}-{version}.dist-info"


def is_link(p: Path) -> bool:
    try:
        return os.path.islink(p) or os.path.isjunction(p)
    except OSError:
        return False


def top_levels(dist: Path) -> list[str]:
    """Cartelle e file di primo livello installati dal pacchetto (dal RECORD), esclusi scheda e script."""
    tops: set[str] = set()
    with open(dist / "RECORD", encoding="utf-8", newline="") as f:
        for row in csv.reader(f):
            if not row or not row[0]:
                continue
            first = row[0].replace("\\", "/").split("/")[0]
            if first in ("", "..", ".") or first.endswith(".dist-info") or first.endswith(".data"):
                continue
            tops.add(first)
    return sorted(tops)


def _probes(pkg: str, version: str) -> list[str]:
    if pkg == "torch":
        p = ["torch/__init__.py", "torch/_C.cp312-win_amd64.pyd"]
        if "+cu" in version:
            p.append("torch/lib/torch_cuda.dll")
        return p
    return [f"{pkg}/__init__.py"]


def valid_package(site: Path, pkg: str, version: str) -> list[str] | None:
    """Primo livello del pacchetto se in `site` c'è proprio quella versione, installata davvero (non collegata)."""
    dist = site / dist_name(pkg, version)
    try:
        if not dist.is_dir() or is_link(dist) or (dist / MARKER).exists():
            return None
        wheel = (dist / "WHEEL").read_text(encoding="utf-8", errors="replace")
        if f"Tag: {WHEEL_TAG}" not in wheel:
            return None
        tops = top_levels(dist)
        if not tops:
            return None
        for t in tops:
            p = site / t
            if not p.exists() or is_link(p):
                return None
        for rel in _probes(pkg, version):
            if not (site / rel).is_file():
                return None
        return tops
    except OSError:
        return None


def fixed_drives() -> list[Path]:
    out: list[Path] = []
    try:
        k32 = ctypes.windll.kernel32
        mask = k32.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                root = f"{chr(65 + i)}:\\"
                if k32.GetDriveTypeW(ctypes.c_wchar_p(root)) == 3:    # DRIVE_FIXED
                    out.append(Path(root))
    except (AttributeError, OSError):
        pass
    return out


def _norm(p: Path) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def search(torch_ver: str, vision_ver: str, roots: list[Path], depth: int = DEFAULT_DEPTH,
           seconds: float = DEFAULT_SECONDS, max_dirs: int = DEFAULT_MAX_DIRS,
           exclude: list[Path] | None = None, first: list[Path] | None = None) -> dict:
    """Ricerca in ampiezza (prima le cartelle meno profonde). Si ferma alla prima PyTorch completa di torchvision."""
    t0 = time.monotonic()
    excl = {_norm(p) for p in (exclude or [])}
    found: list[dict] = []
    checked: set[str] = set()

    def consider(site: Path) -> bool:
        key = _norm(site)
        if key in checked or key in excl:
            return False
        checked.add(key)
        if not (site / dist_name("torch", torch_ver)).is_dir():
            return False
        tops = valid_package(site, "torch", torch_ver)
        if not tops:
            return False
        vis = valid_package(site, "torchvision", vision_ver) if vision_ver else None
        found.append({"site": str(site), "torch": tops, "torchvision": vis or []})
        return bool(vis)

    for s in first or []:
        if consider(Path(s)):
            return {"found": found, "dirs": 0, "seconds": round(time.monotonic() - t0, 2), "complete": True}

    q: deque = deque((Path(r), 0) for r in roots)
    n = 0
    complete = True
    while q:
        if time.monotonic() - t0 > seconds or n >= max_dirs:
            complete = False
            break
        d, lvl = q.popleft()
        n += 1
        try:
            it = os.scandir(d)
        except OSError:
            continue
        subs: list[Path] = []
        with it:
            for e in it:
                try:
                    if not e.is_dir(follow_symlinks=False) or e.is_junction():
                        continue
                except OSError:
                    continue
                name = e.name.lower()
                if name == "lib":
                    if consider(Path(e.path) / "site-packages"):
                        return {"found": found, "dirs": n, "seconds": round(time.monotonic() - t0, 2),
                                "complete": True}
                    continue
                if name == "site-packages":
                    if consider(Path(e.path)):
                        return {"found": found, "dirs": n, "seconds": round(time.monotonic() - t0, 2),
                                "complete": True}
                    continue
                if name in SKIP_DIRS or name.startswith("$"):
                    continue
                if lvl + 1 <= depth:
                    subs.append(Path(e.path))
        q.extend((s, lvl + 1) for s in subs)
    return {"found": found, "dirs": n, "seconds": round(time.monotonic() - t0, 2), "complete": complete}


def _create_junction(target: Path, link: Path) -> None:
    import _winapi
    _winapi.CreateJunction(str(target), str(link))


def unlink(venv: Path) -> list[str]:
    """Toglie collegamenti, .pth, schede copiate e file informativo. Restituisce cosa ha tolto."""
    removed: list[str] = []
    site = venv / "Lib" / "site-packages"
    shim = venv / SHIM_DIR
    if shim.exists() or is_link(shim):
        if is_link(shim):
            os.rmdir(shim)
        else:
            with os.scandir(shim) as it:
                entries = list(it)
            for e in entries:
                p = Path(e.path)
                if is_link(p):
                    os.rmdir(p) if (os.path.isjunction(p) or e.is_dir()) else os.unlink(p)
                elif e.is_dir(follow_symlinks=False):
                    shutil.rmtree(p)          # non dovrebbe esserci: da Python 3.8 rmtree non entra nelle junction
                else:
                    os.unlink(p)
                removed.append(e.name)
            os.rmdir(shim)
    pth = site / PTH_NAME
    if pth.exists():
        pth.unlink()
        removed.append(PTH_NAME)
    if site.is_dir():
        for d in site.glob("*.dist-info"):
            if (d / MARKER).is_file() and not is_link(d):
                shutil.rmtree(d)
                removed.append(d.name)
    cache = venv / PYCACHE_DIR
    if cache.is_dir() and not is_link(cache):
        shutil.rmtree(cache, ignore_errors=True)
    info = venv / INFO_NAME
    if info.exists():
        info.unlink()
    return removed


def _copy_dist(src: Path, dst: Path, source_site: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("RECORD", "INSTALLER", "REQUESTED", "direct_url.json"))
    (dst / "INSTALLER").write_text("monomatte\n", encoding="utf-8")
    (dst / MARKER).write_text(f"PyTorch condivisa da {source_site}\n", encoding="utf-8")
    rows = sorted(p.relative_to(dst.parent).as_posix() for p in dst.rglob("*") if p.is_file())
    rows.append(f"{dst.name}/RECORD")
    (dst / "RECORD").write_text("".join(f"{r},,\n" for r in rows), encoding="utf-8")


def _verify(py: str, torch_ver: str, with_vision: bool, shim: Path) -> tuple[bool, str]:
    code = ("import json, torch\n"
            + ("import torchvision\n" if with_vision else "")
            + "print('MMCHK ' + json.dumps([torch.__version__, torch.version.cuda, torch.__file__]))\n")
    try:
        r = subprocess.run([py, "-c", code], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"prova non avviata ({e})"
    line = next((ln for ln in r.stdout.splitlines() if ln.startswith("MMCHK ")), "")
    if r.returncode != 0 or not line:
        tail = (r.stderr or r.stdout).strip().splitlines()
        return False, tail[-1] if tail else f"codice {r.returncode}"
    ver, cuda, file = json.loads(line[6:])
    want_cuda = ""
    if "+cu" in torch_ver:
        digits = torch_ver.split("+cu", 1)[1]
        want_cuda = f"{digits[:-1]}.{digits[-1]}"
    if ver != torch_ver:
        return False, f"versione {ver} invece di {torch_ver}"
    if want_cuda and cuda != want_cuda:
        return False, f"CUDA {cuda} invece di {want_cuda}"
    if not _norm(Path(file)).startswith(_norm(shim)):
        return False, f"importata da {file} invece che dal collegamento"
    return True, f"torch {ver}, CUDA {cuda}"


def verify_link(venv: Path, torch_ver: str, py: str = "") -> int:
    """`import torch` dal venv collegato: 0 se va, altrimenti toglie il collegamento e restituisce 3."""
    shim = venv / SHIM_DIR
    if not (shim / "torch").exists():
        say("Nessuna PyTorch collegata da provare.")
        return 3
    vision = (venv / "Lib" / "site-packages").glob("torchvision-*.dist-info")
    with_vision = any((d / MARKER).is_file() for d in vision)
    ok, detail = _verify(py or str(venv / "Scripts" / "python.exe"), torch_ver, with_vision, shim)
    if not ok:
        say(f"La PyTorch collegata non funziona da MONOMATTE ({detail}): la scarico.")
        unlink(venv)
        return 3
    say(f"PyTorch collegata provata: {detail}.")
    return 0


def link(venv: Path, torch_ver: str, vision_ver: str, roots: list[Path] | None, depth: int, seconds: float,
         hint: str = "", py: str = "", verify: bool = True) -> int:
    site = venv / "Lib" / "site-packages"
    if not site.is_dir():
        say(f"site-packages non trovato in {venv}")
        return 3
    if valid_package(site, "torch", torch_ver):
        say(f"PyTorch {torch_ver} e' gia' installata nell'ambiente di MONOMATTE: non serve collegarla.")
        unlink(venv)
        return 3
    unlink(venv)
    exclude = [site]
    first = [Path(hint)] if hint else []
    res = search(torch_ver, vision_ver, roots if roots is not None else fixed_drives(), depth, seconds,
                 exclude=exclude, first=first)
    say(f"Ricerca: {res['dirs']} cartelle in {res['seconds']} s" + ("" if res["complete"] else " (interrotta)"))
    if not res["found"]:
        say(f"Nessuna PyTorch {torch_ver} per Python 3.12 su questo PC: la scarico.")
        return 3
    best = next((c for c in res["found"] if c["torchvision"]), res["found"][0])
    src = Path(best["site"])
    shim = venv / SHIM_DIR
    pkgs = [("torch", torch_ver, best["torch"])]
    if best["torchvision"]:
        pkgs.append(("torchvision", vision_ver, best["torchvision"]))
    try:
        shim.mkdir()
        check: list[str] = []
        for pkg, ver, tops in pkgs:
            for t in tops:
                s = src / t
                if s.is_dir():
                    _create_junction(s, shim / t)
                else:
                    shutil.copy2(s, shim / t)
                check.append(str(s))
            _copy_dist(src / dist_name(pkg, ver), site / dist_name(pkg, ver), src)
            check.insert(0, str(src / dist_name(pkg, ver)))
        check += [r.replace("/", "\\") for r in (str(src / p) for p in _probes("torch", torch_ver)[1:])]
        cache = str(venv / PYCACHE_DIR)
        (site / PTH_NAME).write_text(
            f"{shim}\nimport sys; sys.pycache_prefix = sys.pycache_prefix or {cache!r}\n", encoding="utf-8")
        (venv / INFO_NAME).write_text(
            f"site={src}\n" + "".join(f"controlla={c}\n" for c in check), encoding="utf-8")
    except OSError as e:
        say(f"Collegamento non riuscito ({e}): la scarico.")
        unlink(venv)
        return 3
    extra = "" if best["torchvision"] else " (torchvision la scarico: pochi MB)"
    if not verify:
        say(f"Collego la PyTorch gia' installata in {src}: non la riscarico{extra}.")
        return 0
    ok, detail = _verify(py or str(venv / "Scripts" / "python.exe"), torch_ver, bool(best["torchvision"]), shim)
    if not ok:
        say(f"PyTorch trovata in {src} ma non funziona da MONOMATTE ({detail}): la scarico.")
        unlink(venv)
        return 3
    say(f"Uso la PyTorch gia' installata in {src}: {detail}. Non la riscarico{extra}.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("collega", "cerca", "prova", "scollega"):
        p = sub.add_parser(name)
        p.add_argument("--venv", required=name != "cerca")
        if name == "collega":
            p.add_argument("--senza-prova", action="store_true", help="non provare l'import (lo fa `prova`)")
        if name == "prova":
            p.add_argument("--torch", required=True)
        if name in ("collega", "cerca"):
            p.add_argument("--torch", required=True, help="es. 2.8.0+cu128")
            p.add_argument("--torchvision", default="", help="es. 0.23.0+cu128")
            p.add_argument("--radici", nargs="*", default=None, help="cartelle da cui cercare (default: dischi fissi)")
            p.add_argument("--profondita", type=int, default=DEFAULT_DEPTH)
            p.add_argument("--secondi", type=float, default=DEFAULT_SECONDS)
            p.add_argument("--suggerito", default="", help="site-packages usata l'ultima volta (si prova per prima)")
    a = ap.parse_args(argv)
    if a.cmd == "scollega":
        removed = unlink(Path(a.venv))
        say("Collegamento a PyTorch tolto." if removed else "Nessun collegamento a PyTorch da togliere.")
        return 0
    if a.cmd == "prova":
        return verify_link(Path(a.venv), a.torch)
    roots = [Path(r) for r in a.radici] if a.radici is not None else None
    if a.cmd == "cerca":
        excl = [Path(a.venv) / "Lib" / "site-packages"] if a.venv else []
        res = search(a.torch, a.torchvision, roots if roots is not None else fixed_drives(), a.profondita,
                     a.secondi, exclude=excl, first=[Path(a.suggerito)] if a.suggerito else [])
        print(json.dumps(res))
        return 0
    return link(Path(a.venv), a.torch, a.torchvision, roots, a.profondita, a.secondi, a.suggerito,
                verify=not a.senza_prova)


if __name__ == "__main__":
    sys.exit(main())
