"""Margini di 01 // IMPORT e della lista Batch in 04 // EXPORT uguali a quelli di 02 // MASK, misurati nell'app vera (Edge headless, porte 7896/9237).
Uso: .venv\\Scripts\\python.exe tests\\test_margini_import.py
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import harness

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "out" / "ui"
APP_PORT, CDP_PORT = 7896, 9237


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    if harness.port_open(APP_PORT) or harness.port_open(CDP_PORT):
        print("Porte occupate")
        return 2
    profile = Path(tempfile.mkdtemp(prefix="hm_edge_margini_"))
    video = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
    app = edge = None
    try:
        app = harness.start_app(ROOT, APP_PORT, OUT / "margini_app_log.txt")
        if not harness.wait_up(APP_PORT, app):
            print("Server non avviato")
            return 1
        edge = harness.start_edge(CDP_PORT, profile, OUT / "margini_edge_log.txt")
        return subprocess.run(["node", str(ROOT / "tests" / "test_margini_import.mjs"), str(CDP_PORT),
                               f"http://127.0.0.1:{APP_PORT}/", str(video), str(OUT / "margini_import.png")],
                              timeout=150).returncode
    finally:
        for proc in (edge, app):
            if proc is not None:
                harness.kill_tree(proc.pid)
                proc.wait(timeout=20)
        shutil.rmtree(profile, ignore_errors=True)
        print("porte libere:", not harness.port_open(APP_PORT) and not harness.port_open(CDP_PORT))


if __name__ == "__main__":
    sys.exit(main())
