"""Cattura screenshot headless della UI reale di MONOMATTE (con Edge headless) e chiude il server per PID.
Uso: .venv\\Scripts\\python.exe tests\\ui_screenshot.py
"""
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv" / "Scripts" / "python.exe"
OUT = ROOT / "tests" / "out" / "ui"
PORT = 7886
EDGE_PATHS = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
]


def find_browser() -> Path:
    for p in EDGE_PATHS:
        if p.exists():
            return p
    raise FileNotFoundError("Browser Chromium/Edge non trovato")


def port_open(p: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", p)) == 0


def wait_up(port: int, proc: subprocess.Popen, timeout: float = 90.0) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    t0 = time.time()
    while time.time() - t0 < timeout and proc.poll() is None:
        try:
            with opener.open(f"http://127.0.0.1:{port}/", timeout=3) as r:
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
    return False


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    if port_open(PORT):
        print(f"Porta {PORT} già occupata")
        return 2
    browser = find_browser()
    env = dict(os.environ, MONOMATTE_NO_BROWSER="1", MONOMATTE_PORT=str(PORT), PYTHONUTF8="1")
    log = open(OUT / "server_log.txt", "w", encoding="utf-8")
    proc = subprocess.Popen([str(PY), str(ROOT / "app.py")], cwd=str(ROOT), env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    print(f"server avviato PID {proc.pid}", flush=True)
    try:
        if not wait_up(PORT, proc):
            print("Server non avviato in tempo")
            return 1
        url = f"http://127.0.0.1:{PORT}/"
        for name, size in (("monomatte_dark_1600.png", "1600,960"), ("monomatte_dark_1366.png", "1366,820")):
            dest = OUT / name
            if dest.exists():
                dest.unlink()
            cmd = [
                str(browser), "--headless=new", "--disable-gpu", "--hide-scrollbars",
                "--force-device-scale-factor=1", f"--window-size={size}",
                "--virtual-time-budget=8000", f"--screenshot={dest}", url,
            ]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            print(f"{name}: rc={r.returncode} exists={dest.exists()} size={dest.stat().st_size if dest.exists() else 0}")
            if not dest.exists():
                print(r.stderr[-400:])
                return 1
    finally:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pass
        log.close()
    for _ in range(10):
        if not port_open(PORT):
            break
        time.sleep(0.5)
    print(f"porta {PORT} libera: {not port_open(PORT)}")
    return 0 if not port_open(PORT) else 1


if __name__ == "__main__":
    sys.exit(main())
