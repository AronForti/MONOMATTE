"""Collaudo: MONOMATTE trova ffmpeg/ffprobe come su un PC nuovo, senza ffmpeg nel PATH.

  1. installa il codice in una cartella temporanea (zip di release) e lancia `install.ps1 -FFmpegOnly` su di essa;
  2. con un PATH senza ffmpeg, `monomatte.video_io` usa la copia in .tools\\ffmpeg\\bin e legge la clip di esempio;
  3. tolta anche quella copia, la lettura fallisce con un messaggio chiaro (come rimediare), non con un errore generico.

Uso: .venv\\Scripts\\python.exe tests\\test_ffmpeg_lookup.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
SAMPLE = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
RESULTS: list = []


def check(name: str, cond, detail: str = "") -> None:
    RESULTS.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name}" + (f"  ({detail})" if detail else ""), flush=True)


def child(inst: str, sample: str) -> int:
    """Eseguito nel processo figlio: importa video_io dall'installazione e prova a leggere la clip."""
    sys.path.insert(0, inst)
    from monomatte import video_io as v
    out = {"ffmpeg": v.FFMPEG, "ffprobe": v.FFPROBE}
    try:
        info = v.probe(Path(sample))
        out.update(ok=True, size=f"{info.width}x{info.height}")
    except Exception as e:  # noqa: BLE001
        out.update(ok=False, error=f"{type(e).__name__}: {e}")
    print("RISULTATO " + json.dumps(out))
    return 0


def run_child(inst: Path, env: dict) -> dict:
    r = subprocess.run([sys.executable, str(Path(__file__)), "--child", str(inst), str(SAMPLE)],
                       capture_output=True, text=True, encoding="utf-8", env=env, cwd=str(inst))
    for line in r.stdout.splitlines():
        if line.startswith("RISULTATO "):
            return json.loads(line[len("RISULTATO "):])
    return {"ok": False, "error": (r.stdout + r.stderr)[-400:]}


def main() -> int:
    import harness
    tmp = Path(tempfile.mkdtemp(prefix="mm_ff_lookup_"))
    try:
        inst = tmp / "MONOMATTE"
        harness.stage_install(inst)
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                            str(inst / "install.ps1"), "-FFmpegOnly"], capture_output=True, text=True, timeout=900)
        local = inst / ".tools" / "ffmpeg" / "bin"
        check("install.ps1 -FFmpegOnly dell'installazione mette ffmpeg in .tools\\ffmpeg\\bin",
              r.returncode == 0 and (local / "ffmpeg.exe").is_file() and (local / "ffprobe.exe").is_file(),
              r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-300:])

        paths = os.environ.get("PATH", "").split(os.pathsep)
        clean = [p for p in paths if p and not any((Path(p) / n).exists() for n in ("ffmpeg.exe", "ffprobe.exe"))]
        env = dict(os.environ, PATH=os.pathsep.join(clean), PYTHONUTF8="1")
        removed = len(paths) - len(clean)
        res = run_child(inst, env)
        check(f"senza ffmpeg nel PATH ({removed} cartelle tolte) usa la copia dell'installazione e legge la clip",
              res.get("ok") and str(local).lower() in res.get("ffprobe", "").lower(),
              res.get("size") or res.get("error", ""))

        # ffmpeg già sul PC: install.ps1 lo riconosce nel PATH e l'app usa la cartella che ha scelto
        pc = tmp / "ffmpeg_del_pc"
        shutil.copytree(local, pc)
        bogus = tmp / "ffmpeg_finto"
        bogus.mkdir()
        for n in ("ffmpeg.exe", "ffprobe.exe"):
            shutil.copy2(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "whoami.exe", bogus / n)

        def system_ff(path_dirs: list) -> str:
            e = dict(os.environ, PATH=os.pathsep.join([*path_dirs, *clean]))
            rr = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                                 str(inst / "install.ps1"), "-FFmpegSystemOnly"], capture_output=True, text=True,
                                timeout=120, env=e)
            return next((ln.split("=", 1)[1].strip() for ln in rr.stdout.splitlines()
                         if ln.startswith("FFMPEG_DI_SISTEMA=")), "")

        found = system_ff([str(pc)])
        check("install.ps1 riconosce un ffmpeg adatto nel PATH (ffprobe, versione, encoder ProRes e H.264)",
              found.lower() == str(pc).lower(), found or "nessuno")
        check("install.ps1 scarta un ffmpeg nel PATH che non risponde come ffmpeg", system_ff([str(bogus)]) == "")
        check("senza ffmpeg nel PATH install.ps1 non ne sceglie nessuno", system_ff([]) == "")

        shutil.rmtree(inst / ".tools" / "ffmpeg")
        (inst / ".tools" / "ffmpeg-esterno.txt").write_text(str(pc), encoding="utf-8")
        res_ext = run_child(inst, env)
        check("con .tools\\ffmpeg-esterno.txt l'app usa il ffmpeg del PC scelto da install.ps1 e legge la clip",
              res_ext.get("ok") and str(pc).lower() in res_ext.get("ffprobe", "").lower(),
              res_ext.get("size") or res_ext.get("error", ""))
        (inst / ".tools" / "ffmpeg-esterno.txt").unlink()

        res2 = run_child(inst, env)
        err = res2.get("error", "")
        check("senza nessun ffmpeg: messaggio chiaro con il rimedio (install.ps1)",
              not res2.get("ok") and "VideoError" in err and "non trovato" in err and "install.ps1" in err, err[:160])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ok = sum(RESULTS)
    print(f"\n{ok}/{len(RESULTS)} controlli superati")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--child":
        sys.exit(child(sys.argv[2], sys.argv[3]))
    sys.exit(main())
