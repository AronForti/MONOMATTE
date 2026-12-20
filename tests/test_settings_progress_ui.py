"""Verifica Edge headless CDP della barra di avanzamento download dentro #hm-settings-msg.

Avvia un server HTTP locale che serve un file finto lento (~3.5 s), isola la cartella modelli
in una directory temporanea (zero modifiche ai modelli reali, zero rete esterna), poi esegue
tests/test_settings_progress_cdp.mjs per verificare:
  - layout su 2 righe espanse (testo + timer in alto, barra a tutta larghezza sotto)
  - zero barra di scorrimento verticale
  - zero sovrapposizione con il messaggio precedente
  - ripristino pulito del messaggio finale a fine download

Uso: .venv\\Scripts\\python.exe tests\\test_settings_progress_ui.py
"""
from __future__ import annotations

import dataclasses
import http.server
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "out" / "ui"
PY = ROOT / ".venv" / "Scripts" / "python.exe"
APP_PORT = 7891
CDP_PORT = 9231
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
        time.sleep(0.4)
    return False


def _serve_app_main(srv_port: int, models_dir: str, cfg_path: str) -> None:
    sys.path.insert(0, str(ROOT))
    os.environ["MONOMATTE_NO_BROWSER"] = "1"
    os.environ["MONOMATTE_NO_COMFY_FALLBACK"] = "1"
    os.environ["MONOMATTE_NO_HF_CACHE_FALLBACK"] = "1"
    os.environ["MONOMATTE_MODELS_DIR"] = models_dir
    os.environ["MONOMATTE_PORT"] = str(APP_PORT)

    from monomatte import config as cfg_mod
    from monomatte import models as mod

    cfg_mod.CONFIG_PATH = Path(cfg_path)
    cfg_mod.reload_config()
    orig = mod.SPECS_BY_ID["matanyone_e"]
    mod.SPECS_BY_ID["matanyone_e"] = dataclasses.replace(
        orig,
        url=f"http://127.0.0.1:{srv_port}/matanyone_e.pth",
    )

    import app

    demo = app.build_ui()
    demo.queue(default_concurrency_limit=2).launch(
        server_name="127.0.0.1",
        server_port=APP_PORT,
        inbrowser=False,
        theme=app.build_theme(),
        css=app.CSS,
        head=app.DARK_HEAD,
        js=app.VIEWER_ZOOM_JS,
        show_error=True,
        footer_links=[],
        quiet=True,
    )


def main() -> int:
    if len(sys.argv) >= 5 and sys.argv[1] == "--serve":
        _serve_app_main(int(sys.argv[2]), sys.argv[3], sys.argv[4])
        return 0

    OUT.mkdir(parents=True, exist_ok=True)
    if port_open(APP_PORT) or port_open(CDP_PORT):
        print(f"[KO ] porte {APP_PORT}/{CDP_PORT} occupate", flush=True)
        return 1

    tmp = Path(tempfile.mkdtemp(prefix="mm_dl_prog_"))
    models_dir = tmp / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = tmp / "config.json"
    profile_dir = tmp / "edge"

    chunk = b"\xAB" * 262_144  # 256 KB
    chunks_total = 16  # 4 MB in ~3.2 s
    total_size = len(chunk) * chunks_total

    class _SlowHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/matanyone_e.pth":
                self.send_response(200)
                self.send_header("Content-Length", str(total_size))
                self.end_headers()
                try:
                    for _ in range(chunks_total):
                        self.wfile.write(chunk)
                        self.wfile.flush()
                        time.sleep(0.22)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler)
    srv_port = srv.server_address[1]
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()

    browser = find_browser()
    env = dict(os.environ, PYTHONUTF8="1")
    app_log = open(OUT / "settings_prog_app_log.txt", "w", encoding="utf-8")
    edge_log = open(OUT / "settings_prog_edge_log.txt", "w", encoding="utf-8")
    app_proc = subprocess.Popen(
        [str(PY), str(__file__), "--serve", str(srv_port), str(models_dir), str(cfg_path)],
        cwd=str(ROOT),
        env=env,
        stdout=app_log,
        stderr=subprocess.STDOUT,
    )
    edge_proc = None
    rc = 1
    try:
        if not wait_up(APP_PORT, app_proc):
            print("[KO ] server MONOMATTE non avviato", flush=True)
            return 1
        edge_proc = subprocess.Popen(
            [
                str(browser), "--headless=new", "--disable-gpu", "--no-first-run",
                "--no-default-browser-check", f"--user-data-dir={profile_dir}",
                f"--remote-debugging-port={CDP_PORT}", "--window-size=1600,960", "about:blank",
            ],
            stdout=edge_log,
            stderr=subprocess.STDOUT,
        )
        shot_full = OUT / "monomatte_settings_downloading_full.png"
        shot_crop = OUT / "monomatte_settings_downloading_bar.png"
        r = subprocess.run(
            [
                "node", str(ROOT / "tests" / "test_settings_progress_cdp.mjs"),
                str(CDP_PORT), f"http://127.0.0.1:{APP_PORT}/",
                str(shot_full), str(shot_crop),
            ],
            cwd=str(ROOT),
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
        )
        rc = r.returncode
    finally:
        if edge_proc is not None:
            subprocess.run(["taskkill", "/PID", str(edge_proc.pid), "/T", "/F"], capture_output=True)
            try:
                edge_proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                pass
        subprocess.run(["taskkill", "/PID", str(app_proc.pid), "/T", "/F"], capture_output=True)
        try:
            app_proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pass
        srv.shutdown()
        srv.server_close()
        app_log.close()
        edge_log.close()
        shutil.rmtree(tmp, ignore_errors=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
