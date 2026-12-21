"""Collaudo headless del server vero: avvia app.py come farebbe MONOMATTE.exe (senza browser) e lo interroga.

Controlli:
  1. il server va in ascolto e GET / risponde 200 con il titolo MONOMATTE
  2. /gradio_api/info elenca gli endpoint dell'interfaccia
  3. una chiamata reale via gradio_client: ui_engine("matanyone_e") -> risoluzione nativa
  4. un secondo avvio riconosce l'istanza aperta ed esce subito (niente doppioni)
  5. dopo la chiusura (taskkill /PID <pid> /T /F sul SOLO processo avviato qui) la porta è libera

Uso: .venv\\Scripts\\python.exe tests\\server_smoke.py   (log del server in tests/out/server/server_log.txt)
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv" / "Scripts" / "python.exe"
OUT = ROOT / "tests" / "out" / "server"
PORT = 7885
results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name} {detail}", flush=True)


def get(path, timeout=5):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{PORT}{path}", timeout=timeout) as r:
        return r.status, r.read()


def port_open(p):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", p)) == 0


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    if port_open(PORT):
        print(f"Porta {PORT} già occupata: chiudi chi la usa e riprova.")
        return 2
    env = dict(os.environ, MONOMATTE_NO_BROWSER="1", MONOMATTE_PORT=str(PORT), PYTHONUTF8="1")
    log = open(OUT / "server_log.txt", "w", encoding="utf-8")
    proc = subprocess.Popen([str(PY), str(ROOT / "app.py")], cwd=str(ROOT), env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    print("server avviato, PID", proc.pid, flush=True)
    try:
        t0, up = time.time(), False
        while time.time() - t0 < 180 and proc.poll() is None:
            try:
                up = get("/", 3)[0] == 200
            except Exception:  # noqa: BLE001
                up = False
            if up:
                break
            time.sleep(1)
        check("server in ascolto", up, f"dopo {time.time() - t0:.1f} s")
        if not up:
            return 1
        st, body = get("/")
        check("GET / = 200 con titolo MONOMATTE", st == 200 and b'property="og:title" content="MONOMATTE"' in body,
              f"{len(body)} byte")
        st, body = get("/gradio_api/info")
        names = sorted(json.loads(body).get("named_endpoints", {}).keys())
        need = ("/ui_pick_and_load", "/ui_receive_drop", "/ui_batch_pick_files", "/ui_batch_pick_dir",
                "/ui_batch_clear", "/ui_run_batch", "/ui_viewer_action", "/ui_track_sam", "/ui_run_sam", "/ui_run_refine",
                "/ui_engine", "/ui_undo", "/ui_reset")
        check("API: endpoint dell'interfaccia", st == 200 and all(n in names for n in need), " ".join(names))

        from gradio_client import Client
        c = Client(f"http://127.0.0.1:{PORT}/", verbose=False)
        res = c.predict("matanyone_e", api_name="/ui_engine")
        val = res[0].get("value") if isinstance(res[0], dict) else res[0]      # gr.update arriva come dict
        check("chiamata reale ui_engine('matanyone_e') -> nativa", str(val) == "native", repr(res)[:140])

        t1 = time.time()
        r2 = subprocess.run([str(PY), str(ROOT / "app.py")], cwd=str(ROOT), env=env, capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=180)
        txt = (r2.stdout + r2.stderr).strip().splitlines()
        check("secondo avvio: riconosce l'istanza aperta ed esce", r2.returncode == 0 and
              any("già aperto" in ln for ln in txt), f"exit {r2.returncode} in {time.time() - t1:.1f} s | "
              f"{txt[-1] if txt else ''}")
        check("primo server ancora vivo dopo il secondo avvio", proc.poll() is None and get("/")[0] == 200)
    finally:
        k = subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        print("taskkill:", (k.stdout or k.stderr).strip().replace("\n", " | "), flush=True)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
        log.close()
    for _ in range(10):
        if not port_open(PORT):
            break
        time.sleep(1)
    check(f"porta {PORT} libera dopo la chiusura", not port_open(PORT))
    ok = sum(results)
    print(f"\n{ok}/{len(results)} controlli superati")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
