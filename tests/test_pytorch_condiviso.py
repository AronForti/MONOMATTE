"""Collaudo di tools/pytorch_condiviso.py e della pulizia in install.ps1 (PyTorch già sul PC, non riscaricata).

Parte A, ambienti finti (pochi secondi):
  1. la ricerca trova solo l'ambiente giusto: scarta versione, tag Python, file mancanti, collegamenti di
     un'altra copia di MONOMATTE, ambienti troppo profondi; non entra nelle junction (niente giri infiniti);
  2. collega: junction, file .pth, schede dist-info copiate con RECORD ridotto, file per MONOMATTE.exe;
     `import torch` dal venv prende il pacchetto collegato;
  3. scollega (Python) e install.ps1 -PyTorchUnlinkOnly (PowerShell): via i collegamenti, file dell'altro
     ambiente intatti;
  4. una PyTorch che non si importa: collega rinuncia (codice 3) senza lasciare tracce;
  5. PyTorch già installata davvero nel venv: collega non fa nulla.
Parte B, PyTorch vera della copia di sviluppo (.venv del progetto, circa un minuto):
  6. venv nuovo con uv, collega: torch con CUDA si importa, `uv pip install torch torchvision` non la riscarica;
  7. scollega: la PyTorch della copia di sviluppo è intatta (stessi file e stessa scheda).

Uso: .venv\\Scripts\\python.exe tests\\test_pytorch_condiviso.py [--solo-finti]
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import pytorch_condiviso as pc  # noqa: E402

PY = Path(sys.executable)
TORCH = "2.8.0+cu128"
VISION = "0.23.0+cu128"
DEV_SITE = ROOT / ".venv" / "Lib" / "site-packages"
RESULTS: list = []


def check(name: str, cond, detail: str = "") -> None:
    RESULTS.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name}" + (f"  ({detail})" if detail else ""), flush=True)


def fake_env(site: Path, torch_ver: str = TORCH, tag: str = pc.WHEEL_TAG, vision: bool = True,
             broken: bool = False, skip_cuda: bool = False, marker: bool = False) -> None:
    """site-packages finta con una "torch" importabile (versione e CUDA come la vera)."""
    files = {
        "torch/__init__.py": ("raise ImportError('DLL finta mancante')\n" if broken else
                              f"__version__ = '{torch_ver}'\nclass version:\n    cuda = '12.8'\n"),
        "torch/_C.cp312-win_amd64.pyd": "finto",
        "torch/lib/torch_cuda.dll": "finto",
        "torchgen/__init__.py": "",
        "functorch/__init__.py": "",
    }
    if skip_cuda:
        files.pop("torch/lib/torch_cuda.dll")
    for rel, txt in files.items():
        p = site / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(txt, encoding="utf-8")
    dist = site / pc.dist_name("torch", torch_ver)
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "WHEEL").write_text(f"Wheel-Version: 1.0\nTag: {tag}\n", encoding="utf-8")
    (dist / "METADATA").write_text(f"Metadata-Version: 2.1\nName: torch\nVersion: {torch_ver}\n", encoding="utf-8")
    rec = [f"{r.replace('/', chr(92)) if i % 2 else r},sha256=x,1" for i, r in enumerate(files)]
    rec += ["../../Scripts/torchrun.exe,sha256=x,1", f"{dist.name}/RECORD,,"]
    (dist / "RECORD").write_text("\n".join(rec) + "\n", encoding="utf-8")
    if marker:
        (dist / pc.MARKER).write_text("copia\n", encoding="utf-8")
    if vision:
        (site / "torchvision").mkdir(exist_ok=True)
        (site / "torchvision" / "__init__.py").write_text("__version__ = '0.23.0'\n", encoding="utf-8")
        vd = site / pc.dist_name("torchvision", VISION)
        vd.mkdir(exist_ok=True)
        (vd / "WHEEL").write_text(f"Wheel-Version: 1.0\nTag: {tag}\n", encoding="utf-8")
        (vd / "METADATA").write_text(f"Metadata-Version: 2.1\nName: torchvision\nVersion: {VISION}\n",
                                     encoding="utf-8")
        (vd / "RECORD").write_text(f"torchvision\\__init__.py,sha256=x,1\n{vd.name}/RECORD,,\n", encoding="utf-8")


def tree_digest(d: Path) -> str:
    h = hashlib.sha1()
    for p in sorted(d.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(d)).encode())
            h.update(p.read_bytes() if p.stat().st_size < 1_000_000 else str(p.stat().st_size).encode())
    return h.hexdigest()


def make_venv(dest: Path) -> Path:
    subprocess.run([str(PY), "-m", "venv", "--without-pip", str(dest)], check=True, capture_output=True)
    return dest / "Scripts" / "python.exe"


def import_torch(py: Path) -> dict:
    code = "import json, torch; print(json.dumps([torch.__version__, torch.__file__]))"
    r = subprocess.run([str(py), "-c", code], capture_output=True, text=True)
    if r.returncode != 0:
        return {"ok": False, "err": (r.stderr or r.stdout).strip()[-200:]}
    v, f = json.loads(r.stdout.strip().splitlines()[-1])
    return {"ok": True, "version": v, "file": f}


def unlink_ps(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                           str(root / "install.ps1"), "-PyTorchUnlinkOnly"], capture_output=True, text=True,
                          timeout=120)


def part_fake(tmp: Path) -> None:
    disk = tmp / "disco"
    good = disk / "ComfyUI" / "python_embeded" / "Lib" / "site-packages"
    fake_env(good)
    fake_env(disk / "vecchio" / "venv" / "Lib" / "site-packages", torch_ver="2.7.1+cu128")
    fake_env(disk / "py311" / "Lib" / "site-packages", tag="cp311-cp311-win_amd64")
    fake_env(disk / "rotto" / "env" / "Lib" / "site-packages", skip_cuda=True)
    fake_env(disk / "altra_copia" / ".venv" / "Lib" / "site-packages", marker=True)
    fake_env(disk / "a" / "b" / "c" / "d" / "e" / "f" / "g" / "env" / "Lib" / "site-packages")
    import _winapi
    _winapi.CreateJunction(str(disk), str(disk / "ComfyUI" / "giro"))      # junction che punta in su

    res = pc.search(TORCH, VISION, [disk], depth=6, seconds=20)
    sites = [Path(c["site"]) for c in res["found"]]
    check("ricerca: trova solo l'ambiente giusto (scarta versione, Python 3.11, file mancanti, copie collegate, "
          "troppo profondo) e non gira nelle junction", sites == [good] and res["complete"]
          and res["found"][0]["torchvision"] == ["torchvision"], f"{sites} in {res['dirs']} cartelle")
    only_torch = disk / "solo_torch" / "Lib" / "site-packages"
    fake_env(only_torch, vision=False)
    res2 = pc.search(TORCH, VISION, [disk / "solo_torch"], depth=3, seconds=10)
    check("ricerca: una PyTorch senza torchvision va bene lo stesso (torchvision si scarica a parte)",
          len(res2["found"]) == 1 and res2["found"][0]["torchvision"] == [])
    check("schede di primo livello dal RECORD (barre / e \\, senza script né scheda)",
          pc.top_levels(good / pc.dist_name("torch", TORCH)) == ["functorch", "torch", "torchgen"])

    root = tmp / "MONOMATTE"
    root.mkdir()
    shutil.copy2(ROOT / "install.ps1", root / "install.ps1")
    venv = root / ".venv"
    py = make_venv(venv)
    site = venv / "Lib" / "site-packages"
    before = tree_digest(good)
    code = pc.link(venv, TORCH, VISION, roots=[disk], depth=6, seconds=20)
    shim = venv / pc.SHIM_DIR
    junctions = sorted(p.name for p in shim.iterdir() if os.path.isjunction(p)) if shim.is_dir() else []
    copy = site / pc.dist_name("torch", TORCH)
    rec = (copy / "RECORD").read_text(encoding="utf-8") if copy.is_dir() else ""
    info = (venv / pc.INFO_NAME).read_text(encoding="utf-8") if (venv / pc.INFO_NAME).is_file() else ""
    check("collega: codice 0, junction per torch, torchgen, functorch e torchvision",
          code == 0 and junctions == ["functorch", "torch", "torchgen", "torchvision"], f"{code} {junctions}")
    check("collega: schede copiate con marcatore e RECORD che elenca solo la scheda",
          (copy / pc.MARKER).is_file() and rec and all(ln.startswith(copy.name + "/") for ln in rec.splitlines())
          and (site / pc.dist_name("torchvision", VISION) / pc.MARKER).is_file())
    check("collega: file .pth e file per MONOMATTE.exe (site= e percorsi da controllare)",
          (site / pc.PTH_NAME).read_text(encoding="utf-8").splitlines()[0] == str(shim)
          and f"site={good}" in info and f"controlla={good / pc.dist_name('torch', TORCH)}" in info)
    imp = import_torch(py)
    check("dal venv `import torch` prende la PyTorch collegata",
          imp.get("ok") and imp.get("version") == TORCH and str(shim).lower() in imp.get("file", "").lower(),
          imp.get("file") or imp.get("err", ""))
    check("cache .pyc nel venv di MONOMATTE, nessun file nuovo nella cartella dell'altro ambiente",
          not list(good.rglob("__pycache__")) and any((venv / pc.PYCACHE_DIR).rglob("*.pyc")))

    removed = pc.unlink(venv)
    check("scollega (Python): via junction, .pth e schede; file dell'altro ambiente intatti",
          removed and not shim.exists() and not (site / pc.PTH_NAME).exists() and not copy.exists()
          and not (venv / pc.INFO_NAME).exists() and tree_digest(good) == before, str(removed))

    pc.link(venv, TORCH, VISION, roots=[disk], depth=6, seconds=20)
    r = unlink_ps(root)
    check("install.ps1 -PyTorchUnlinkOnly: via i collegamenti, file dell'altro ambiente intatti",
          r.returncode == 0 and not shim.exists() and not copy.exists() and not (site / pc.PTH_NAME).exists()
          and tree_digest(good) == before and (good / "torch" / "__init__.py").is_file(),
          (r.stdout + r.stderr).strip()[-200:])

    broken = tmp / "disco_rotto"
    fake_env(broken / "env" / "Lib" / "site-packages", broken=True)
    code_b = pc.link(venv, TORCH, VISION, roots=[broken], depth=3, seconds=10)
    check("PyTorch che non si importa: collega rinuncia (3) e non lascia tracce",
          code_b == 3 and not shim.exists() and not copy.exists() and not (site / pc.PTH_NAME).exists())

    fake_env(site)          # PyTorch "installata davvero" nel venv
    code_r = pc.link(venv, TORCH, VISION, roots=[disk], depth=6, seconds=20)
    check("PyTorch già nel venv: collega non fa nulla (3)", code_r == 3 and not shim.exists())


def part_real(tmp: Path) -> None:
    dev_dist = DEV_SITE / pc.dist_name("torch", TORCH)
    if not pc.valid_package(DEV_SITE, "torch", TORCH):
        check(f"PyTorch {TORCH} nella copia di sviluppo", False, str(dev_dist))
        return
    before = tree_digest(dev_dist)
    n_before = sum(1 for _ in (DEV_SITE / "torch").rglob("*"))
    uv = shutil.which("uv")
    venv = tmp / "venv_vero"
    if uv:
        subprocess.run([uv, "venv", "--python", "3.12", str(venv)], check=True, capture_output=True)
    else:
        make_venv(venv)
    py = venv / "Scripts" / "python.exe"
    # come install.ps1: collega senza prova, uv installa le dipendenze piccole, poi la prova
    code = pc.link(venv, TORCH, VISION, roots=[], depth=0, seconds=5, hint=str(DEV_SITE), verify=False)
    check("collega senza prova (install.ps1) alla PyTorch della copia di sviluppo", code == 0, f"codice {code}")
    if uv:
        r2 = subprocess.run([uv, "pip", "install", "--python", str(py), f"torch=={TORCH}", f"torchvision=={VISION}",
                             "--index-url", "https://download.pytorch.org/whl/cu128"],
                            capture_output=True, text=True, timeout=900)
        out = r2.stdout + r2.stderr
        touched = [ln.strip() for ln in out.splitlines() if ln.strip().startswith(("+ torch", "- torch", "~ torch"))]
        added = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("+ ")]
        check("uv pip install torch torchvision: PyTorch già soddisfatta, installa solo le dipendenze piccole",
              r2.returncode == 0 and not touched and (venv / pc.SHIM_DIR / "torch").exists(),
              f"{len(added)} pacchetti: {' '.join(a[2:].split('==')[0] for a in added)[:150]}")
    code_v = pc.verify_link(venv, TORCH)
    r = subprocess.run([str(py), "-c", "import torch, torchvision; print('CUDA', torch.cuda.is_available(), "
                        "torch.__version__, torch.__file__)"], capture_output=True, text=True)
    check("prova: torch e torchvision si importano dal collegamento, CUDA attiva",
          code_v == 0 and r.returncode == 0 and f"CUDA True {TORCH}" in r.stdout and pc.SHIM_DIR in r.stdout,
          (r.stdout or r.stderr).strip()[-200:])
    check("nessuna cache .pyc nuova nella PyTorch della copia di sviluppo (vanno nel venv nuovo)",
          tree_digest(dev_dist) == before and any((venv / pc.PYCACHE_DIR).rglob("*.pyc")))
    pc.unlink(venv)
    n_after = sum(1 for _ in (DEV_SITE / "torch").rglob("*"))
    check("scollega: PyTorch della copia di sviluppo intatta (stessa scheda, stessi file)",
          tree_digest(dev_dist) == before and n_after == n_before and not (venv / pc.SHIM_DIR).exists(),
          f"{n_before} -> {n_after} voci")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="mm_pytorch_cond_"))
    try:
        part_fake(tmp)
        if "--solo-finti" not in sys.argv:
            part_real(tmp)
    finally:
        # prima via le junction (collegamenti dei venv e il giro di prova), poi il resto
        for v in (tmp / "MONOMATTE" / ".venv", tmp / "venv_vero"):
            try:
                if v.is_dir():
                    pc.unlink(v)
            except OSError as e:
                print(f"pulizia {v}: {e}")
        loop = tmp / "disco" / "ComfyUI" / "giro"
        if os.path.isjunction(loop):
            os.rmdir(loop)
        shutil.rmtree(tmp, ignore_errors=True)
    ok = sum(RESULTS)
    print(f"\n{ok}/{len(RESULTS)} controlli superati")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
