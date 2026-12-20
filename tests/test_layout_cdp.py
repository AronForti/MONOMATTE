"""Collaudo headless del layout fisso (transport/slider visibili, sidebar costante, pannello Log) via Edge CDP.
Avvia app.py (porta 7888) ed Edge headless (CDP 9230), esegue tests/test_layout_cdp.mjs e chiude solo i propri PID.
Uso: .venv\\Scripts\\python.exe tests\\test_layout_cdp.py
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv" / "Scripts" / "python.exe"
OUT = ROOT / "tests" / "out" / "ui"
APP_PORT = 7888
CDP_PORT = 9230
EDGE_PATHS = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
]


def find_browser() -> Path:
    for p in EDGE_PATHS:
        if p.exists():
            return p
    raise FileNotFoundError("Edge/Chrome non trovato")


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


def kill_pid(pid: int):
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    if port_open(APP_PORT) or port_open(CDP_PORT):
        print(f"Porta {APP_PORT} o {CDP_PORT} già occupata")
        return 2
    browser = find_browser()
    profile_dir = Path(tempfile.mkdtemp(prefix="hm_edge_layout_"))
    env = dict(os.environ, MONOMATTE_NO_BROWSER="1", MONOMATTE_PORT=str(APP_PORT), PYTHONUTF8="1")
    app_log = open(OUT / "layout_app_log.txt", "w", encoding="utf-8")
    edge_log = open(OUT / "layout_edge_log.txt", "w", encoding="utf-8")
    app_proc = subprocess.Popen([str(PY), str(ROOT / "app.py")], cwd=str(ROOT), env=env,
                                stdout=app_log, stderr=subprocess.STDOUT)
    edge_proc = None
    rc = 1
    try:
        if not wait_up(APP_PORT, app_proc):
            print("Server MONOMATTE non avviato in tempo")
            return 1
        edge_proc = subprocess.Popen([
            str(browser), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            f"--user-data-dir={profile_dir}", f"--remote-debugging-port={CDP_PORT}",
            "--window-size=1600,960", "about:blank",
        ], stdout=edge_log, stderr=subprocess.STDOUT)
        shot = OUT / "monomatte_zoom_check.png"
        video = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
        node_log_path = OUT / "layout_node_log.txt"
        with open(node_log_path, "w", encoding="utf-8") as nlog:
            try:
                r = subprocess.run([
                    "node", str(ROOT / "tests" / "test_layout_cdp.mjs"),
                    str(CDP_PORT), f"http://127.0.0.1:{APP_PORT}/", str(OUT), str(video),
                ], cwd=str(ROOT), stdout=nlog, stderr=subprocess.STDOUT, timeout=120)
                rc = r.returncode
            except subprocess.TimeoutExpired:
                print(f"Timeout node dopo 120s; vedi {node_log_path}")
                rc = 1
        print(node_log_path.read_text(encoding="utf-8", errors="replace"), flush=True)
    finally:
        if edge_proc is not None:
            kill_pid(edge_proc.pid)
            try:
                edge_proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                pass
        kill_pid(app_proc.pid)
        try:
            app_proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pass
        app_log.close()
        edge_log.close()
        shutil.rmtree(profile_dir, ignore_errors=True)
    for _ in range(10):
        if not port_open(APP_PORT) and not port_open(CDP_PORT):
            break
        time.sleep(0.5)
    print(f"porte libere ({APP_PORT}/{CDP_PORT}): {not port_open(APP_PORT)}/{not port_open(CDP_PORT)}")
    return rc if (not port_open(APP_PORT) and not port_open(CDP_PORT)) else 1


if __name__ == "__main__":
    sys.exit(main())
