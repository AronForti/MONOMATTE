"""Collaudo di install.ps1 senza toccare l'ambiente vero:
  1. -ThirdPartyOnly scarica il codice dei 4 modelli (archivi GitHub a commit fissi) in una cartella temporanea;
     ogni file deve essere identico al blob git del commit fissato nei clone di third_party/ (stesso elenco,
     stesso SHA-1 di git) e deve esserci il marcatore .monomatte-commit;
  2. un secondo lancio non riscarica nulla (marcatori già presenti);
  3. -UvOnly -ForceLocalUv scarica uv nella cartella strumenti e `uv --version` risponde;
  4. -FFmpegOnly scarica ffmpeg/ffprobe fissati (SHA-256 verificato): versione giusta, encoder prores_ks e libx264,
     lettura della clip di esempio ed export ProRes 422 HQ 10 bit di prova; il secondo lancio non riscarica.
Uso: .venv\\Scripts\\python.exe tests\\check_install_thirdparty.py [--solo-ffmpeg]
"""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PS1 = ROOT / "install.ps1"
RESULTS: list = []


def check(name: str, cond, detail: str = "") -> None:
    RESULTS.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name}" + (f"  ({detail})" if detail else ""), flush=True)


def pinned_commits() -> dict:
    text = PS1.read_text(encoding="utf-8")
    return {m.group(1): (m.group(2), m.group(3))
            for m in re.finditer(r"Name = '([^']+)';\s*Repo = '([^']+)';\s*Commit = '([0-9a-f]{40})'", text)}


def blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def git_tree(repo: Path, commit: str) -> dict:
    out = subprocess.run(["git", "-C", str(repo), "ls-tree", "-r", "-z", commit], capture_output=True, check=True).stdout
    tree = {}
    for entry in out.decode("utf-8").split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)
        mode, typ, sha = meta.split()
        if typ == "blob" and mode != "120000":          # salta i link simbolici
            tree[path] = sha
    return tree


def run_ps(*args: str, timeout: int = 900) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PS1), *args],
                          capture_output=True, text=True, timeout=timeout)


def check_ffmpeg(tmp: Path) -> None:
    tools = tmp / "tools_ff"
    version = re.search(r"\$FFmpegVersion = '([^']+)'", PS1.read_text(encoding="utf-8")).group(1)
    t0 = time.time()
    r = run_ps("-FFmpegOnly", "-ToolsDir", str(tools), timeout=900)
    bin_dir = tools / "ffmpeg" / "bin"
    ff, fp = bin_dir / "ffmpeg.exe", bin_dir / "ffprobe.exe"
    check(f"ffmpeg {version} scaricato e verificato (SHA-256) nella cartella strumenti",
          r.returncode == 0 and ff.is_file() and fp.is_file() and f"ffmpeg version {version}" in r.stdout,
          f"{time.time() - t0:.0f} s" + ("" if r.returncode == 0 else f" | {r.stdout[-300:]} {r.stderr[-300:]}"))
    if not ff.is_file():
        return
    enc = subprocess.run([str(ff), "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    check("encoder prores_ks (matte) e libx264 (anteprima) presenti", "prores_ks" in enc and "libx264" in enc)
    sample = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
    probe = subprocess.run([str(fp), "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=codec_name,width,height", "-of", "csv=p=0", str(sample)],
                           capture_output=True, text=True)
    check("ffprobe legge la clip di esempio", probe.returncode == 0 and probe.stdout.strip().startswith("h264"),
          probe.stdout.strip() or probe.stderr[-200:])
    mov = tmp / "prova_prores.mov"
    enc_r = subprocess.run([str(ff), "-v", "error", "-y", "-i", str(sample), "-frames:v", "10", "-c:v", "prores_ks",
                            "-profile:v", "3", "-pix_fmt", "yuv422p10le", str(mov)], capture_output=True, text=True)
    chk = subprocess.run([str(fp), "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=codec_name,profile,pix_fmt", "-of", "csv=p=0", str(mov)], capture_output=True, text=True)
    check("export ProRes 422 HQ 10 bit di prova", enc_r.returncode == 0 and "prores" in chk.stdout
          and "yuv422p10le" in chk.stdout, chk.stdout.strip() or enc_r.stderr[-200:])
    t1 = time.time()
    r2 = run_ps("-FFmpegOnly", "-ToolsDir", str(tools), timeout=300)
    check("secondo lancio: ffmpeg non riscaricato", r2.returncode == 0 and "== Scarico ffmpeg" not in r2.stdout,
          f"{time.time() - t1:.1f} s")


def main() -> int:
    if "--solo-ffmpeg" in sys.argv:
        tmp = Path(tempfile.mkdtemp(prefix="mm_ff_check_"))
        try:
            check_ffmpeg(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        ok = sum(RESULTS)
        print(f"\n{ok}/{len(RESULTS)} controlli superati")
        return 0 if ok == len(RESULTS) else 1
    pins = pinned_commits()
    check("install.ps1 fissa 4 repository di terze parti", len(pins) == 4, ", ".join(pins))
    tmp = Path(tempfile.mkdtemp(prefix="mm_tp_check_"))
    try:
        tp = tmp / "third_party"
        t0 = time.time()
        r = run_ps("-ThirdPartyOnly", "-ThirdPartyDir", str(tp))
        check("download del codice dei modelli", r.returncode == 0,
              f"{time.time() - t0:.0f} s" + ("" if r.returncode == 0 else f" | {r.stdout[-400:]} {r.stderr[-400:]}"))
        for name, (repo, commit) in pins.items():
            clone = ROOT / "third_party" / name
            dest = tp / name
            marker = dest / ".monomatte-commit"
            if not (clone / ".git").exists():
                check(f"{name}: clone di riferimento presente", False, str(clone))
                continue
            head = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"], capture_output=True,
                                  text=True).stdout.strip()
            tree = git_tree(clone, commit)
            got = {p.relative_to(dest).as_posix(): blob_sha(p.read_bytes())
                   for p in dest.rglob("*") if p.is_file() and p.name != ".monomatte-commit"}
            missing = sorted(set(tree) - set(got))
            extra = sorted(set(got) - set(tree))
            diff = sorted(p for p in set(tree) & set(got) if tree[p] != got[p])
            check(f"{name}: {len(got)} file identici al commit {commit[:7]} (clone su {head[:7]})",
                  not missing and not extra and not diff and marker.is_file()
                  and marker.read_text(encoding="ascii").strip() == commit,
                  f"mancanti {missing[:3]} extra {extra[:3]} diversi {diff[:3]}" if (missing or extra or diff) else "")
        t1 = time.time()
        r2 = run_ps("-ThirdPartyOnly", "-ThirdPartyDir", str(tp))
        check("secondo lancio: niente da riscaricare", r2.returncode == 0 and "== Codice" not in r2.stdout,
              f"{time.time() - t1:.1f} s")
        tools = tmp / "tools"
        r3 = run_ps("-UvOnly", "-ForceLocalUv", "-ToolsDir", str(tools), timeout=300)
        check("uv scaricato nella cartella strumenti e funzionante",
              r3.returncode == 0 and (tools / "uv" / "uv.exe").is_file() and "uv 0.12.17" in r3.stdout,
              r3.stdout.strip().splitlines()[-1] if r3.stdout.strip() else r3.stderr[-300:])
        check_ffmpeg(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ok = sum(RESULTS)
    print(f"\n{ok}/{len(RESULTS)} controlli superati")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
