"""Verifica strutturale di app.build_ui() + verifica reale Edge CDP per 03 // REFINE -> Avanzate -> Anti-flicker."""
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import gradio as gr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PY = ROOT / ".venv" / "Scripts" / "python.exe"
OUT = ROOT / "tests" / "out" / "ui"
PORT = 7887
CDP_PORT = 9235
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


def check_build_ui() -> bool:
    import app  # noqa: E402

    demo = app.build_ui()
    refine_eng = next((b for b in demo.blocks.values() if getattr(b, "label", None) == "Motore"), None)
    refine_stab = next((b for b in demo.blocks.values() if getattr(b, "elem_id", None) == "hm-stab"), None)
    refine_work = next((b for b in demo.blocks.values() if getattr(b, "label", None) == "Risoluzione"), None)
    refine_acc = next((b for b in demo.blocks.values() if isinstance(b, gr.Accordion) and b.label == "Avanzate"), None)
    labels = [str(getattr(b, "label", "") or "") for b in demo.blocks.values()]
    refine_notes = [
        str(getattr(b, "value", "") or "")
        for b in demo.blocks.values()
        if isinstance(b, gr.Markdown) and "hm-note" in (getattr(b, "elem_classes", None) or [])
    ]

    def in_acc(block) -> bool:
        cur = getattr(block, "parent", None) if block is not None and refine_acc is not None else None
        while cur is not None:
            if cur is refine_acc:
                return True
            cur = getattr(cur, "parent", None)
        return False

    ok = (
        refine_eng is not None and refine_eng.value == "vitmatte"
        and all("★" not in str(c[0]) for c in refine_eng.choices)
        and refine_stab is not None and refine_stab.value == 2
        and all("★" not in str(c[0]) for c in refine_stab.choices)
        and refine_acc is not None and refine_acc.open is False
        and not any("Avanzate (Erode" in lb for lb in labels)
        and in_acc(refine_work) and in_acc(refine_stab)
        and all("Raffina direttamente" not in t for t in refine_notes)
    )
    print(f"[{'OK ' if ok else 'KO '}] app.build_ui(): 03 REFINE + Avanzate chiuso + Risoluzione e Anti-flicker dentro Avanzate",
          f"work_in_acc={in_acc(refine_work)} stab_in_acc={in_acc(refine_stab)} acc_open={getattr(refine_acc, 'open', None)}")
    return ok


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    if not check_build_ui():
        return 1
    if port_open(PORT) or port_open(CDP_PORT):
        print(f"Porta {PORT} o {CDP_PORT} già occupata")
        return 2
    browser = find_browser()
    env = dict(os.environ, MONOMATTE_NO_BROWSER="1", MONOMATTE_PORT=str(PORT), PYTHONUTF8="1")
    srv_log = open(OUT / "refine_check_server_log.txt", "w", encoding="utf-8")
    srv = subprocess.Popen([str(PY), str(ROOT / "app.py")], cwd=str(ROOT), env=env,
                           stdout=srv_log, stderr=subprocess.STDOUT)
    edge = None
    try:
        if not wait_up(PORT, srv):
            print("Server non avviato in tempo")
            return 1
        user_data = OUT / "edge_profile_refine_check"
        user_data.mkdir(parents=True, exist_ok=True)
        edge = subprocess.Popen(
            [
                str(browser), "--headless=new", "--disable-gpu", "--hide-scrollbars",
                "--force-device-scale-factor=1", "--window-size=1600,960",
                f"--remote-debugging-port={CDP_PORT}",
                f"--user-data-dir={user_data}",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        shot = OUT / "monomatte_refine_avanzate_open.png"
        if shot.exists():
            shot.unlink()
        r = subprocess.run(
            ["node", str(ROOT / "tests" / "check_refine_avanzate_cdp.mjs"),
             str(CDP_PORT), f"http://127.0.0.1:{PORT}/", str(shot)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
        )
        print(r.stdout.strip())
        if r.stderr.strip():
            print("STDERR:", r.stderr.strip())
        return r.returncode
    finally:
        if edge is not None:
            subprocess.run(["taskkill", "/PID", str(edge.pid), "/T", "/F"], capture_output=True)
            try:
                edge.wait(timeout=15)
            except subprocess.TimeoutExpired:
                pass
        subprocess.run(["taskkill", "/PID", str(srv.pid), "/T", "/F"], capture_output=True)
        try:
            srv.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pass
        srv_log.close()
        for _ in range(10):
            if not port_open(PORT):
                break
            time.sleep(0.5)
        print(f"porta {PORT} libera: {not port_open(PORT)}")


if __name__ == "__main__":
    sys.exit(main())
