"""Compila MONOMATTE.exe (launcher/MONOMATTE.cs) con il csc.exe di .NET Framework 4, presente su ogni Windows.

  launcher:      solo avvio (va nel pacchetto zip, accanto ad app.py)
  installatore:  stesso exe con il pacchetto zip incorporato (--payload): è il file da scaricare dalla Release

Uso:
  python tools/build_launcher.py --out dist/MONOMATTE.exe                       # launcher
  python tools/build_launcher.py --out dist/MONOMATTE.exe --payload dist/MONOMATTE-v0.2.0.zip
  python tools/build_launcher.py --dev        # launcher in MONOMATTE.exe nella copia di sviluppo (escluso da git)

Solo libreria standard: lo usa anche tools/build_release.py su GitHub Actions (Windows).
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "launcher"
REFS = ("System.dll", "System.Core.dll", "System.Drawing.dll", "System.Windows.Forms.dll",
        "System.IO.Compression.dll", "System.IO.Compression.FileSystem.dll", "System.Web.Extensions.dll")


class LauncherError(RuntimeError):
    pass


def find_csc() -> Path:
    windir = Path(os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows")
    for fw in ("Framework64", "Framework"):
        p = windir / "Microsoft.NET" / fw / "v4.0.30319" / "csc.exe"
        if p.is_file():
            return p
    raise LauncherError("csc.exe di .NET Framework 4 non trovato: MONOMATTE.exe si compila solo su Windows")


def read_version(src: Path = ROOT) -> str:
    m = re.search(r"^__version__\s*=\s*[\"']([^\"']+)[\"']",
                  (src / "monomatte" / "__init__.py").read_text(encoding="utf-8"), re.M)
    if not m:
        raise LauncherError("__version__ non trovato in monomatte/__init__.py")
    return m.group(1)


def _numeric(version: str) -> str:
    nums = [int(x) for x in re.findall(r"\d+", version.split("-")[0])[:3]]
    return ".".join(str(n) for n in (nums + [0, 0, 0])[:3]) + ".0"


def build(out: Path, version: str, payload: Path | None = None) -> Path:
    csc = find_csc()
    out = Path(out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    num = _numeric(version)
    with tempfile.TemporaryDirectory(prefix="mm_exe_") as tmp:
        info = Path(tmp) / "AssemblyInfo.cs"
        info.write_text(
            "using System.Reflection;\n"
            '[assembly: AssemblyTitle("MONOMATTE")]\n'
            '[assembly: AssemblyProduct("MONOMATTE")]\n'
            f'[assembly: AssemblyDescription("{"Installa e avvia MONOMATTE" if payload else "Avvia MONOMATTE"}")]\n'
            '[assembly: AssemblyCopyright("MONOMATTE")]\n'
            f'[assembly: AssemblyVersion("{num}")]\n'
            f'[assembly: AssemblyFileVersion("{num}")]\n'
            f'[assembly: AssemblyInformationalVersion("{version}")]\n', encoding="utf-8")
        cmd = [str(csc), "/nologo", "/target:winexe", "/platform:anycpu", "/optimize+", "/codepage:65001",
               "/warnaserror-", f"/out:{out}", f"/win32icon:{ROOT / 'monomatte' / 'MONOMATTE.ico'}",
               f"/win32manifest:{SRC / 'app.manifest'}"] + [f"/r:{r}" for r in REFS]
        if payload is not None:
            payload = Path(payload).resolve()
            if not payload.is_file():
                raise LauncherError(f"pacchetto da incorporare non trovato: {payload}")
            cmd.append(f"/resource:{payload},payload.zip")
        cmd += [str(SRC / "MONOMATTE.cs"), str(info)]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0 or not out.is_file():
            raise LauncherError("compilazione di MONOMATTE.exe non riuscita:\n" + (r.stdout + r.stderr).strip())
        warn = [ln for ln in (r.stdout + r.stderr).splitlines() if "warning" in ln.lower()]
        for ln in warn:
            print("  " + ln.strip())
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Compila MONOMATTE.exe")
    ap.add_argument("--out", help="exe da creare (default dist/MONOMATTE.exe)")
    ap.add_argument("--payload", help="zip di release da incorporare (crea l'installatore)")
    ap.add_argument("--version", help="versione (default: monomatte/__init__.py)")
    ap.add_argument("--dev", action="store_true", help="launcher in MONOMATTE.exe nella copia di sviluppo")
    args = ap.parse_args(argv)
    out = ROOT / "MONOMATTE.exe" if args.dev else Path(args.out or ROOT / "dist" / "MONOMATTE.exe")
    try:
        exe = build(out, args.version or read_version(), Path(args.payload) if args.payload else None)
    except LauncherError as e:
        print(f"ERRORE: {e}", file=sys.stderr)
        return 1
    print(f"{exe} ({exe.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
