"""Collaudo headless del gestore modelli + finestra Impostazioni (unit/integrazione + Edge CDP).

Verifica:
  1. Modalita' PC collega pulito (models_dir vuota, nessun fallback ComfyUI/HF cache):
     tutti e 5 i modelli risultano mancanti e tutti i motori danno avviso chiaro verso ⚙ Impostazioni
  2. Download HTTP reale (server HTTP locale) di un modello: streaming .part -> file finale,
     avanzamento progress, nessuna .part residua, stato passa subito a PRONTO
  3. Errore HTTP 404: errore pulito e pulizia immediata di .part
  4. Modelli gated (SAM 3, V-RMBG 3.0) senza token HF: messaggio chiaro con link di accesso
  5. Cambio cartella modelli condivisa/NAS (set_models_dir + config.json) e ripristino default
  6. Handler UI (ui_open_settings, ui_save_models_dir, ui_reset_models_dir, ui_close_settings)
  7. Collaudo browser Edge CDP reale: icona ⚙, apertura modale, 6 righe + DOWNLOAD, screenshot, Esc e ✕

Uso: .venv\\Scripts\\python.exe tests\\test_models_settings.py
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
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
from monomatte import config as cfg_mod  # noqa: E402
from monomatte import models as mod  # noqa: E402
from monomatte.engines import ENGINES  # noqa: E402

PY = ROOT / ".venv" / "Scripts" / "python.exe"
OUT = ROOT / "tests" / "out" / "ui"
APP_PORT = 7889
CDP_PORT = 9230
EDGE_PATHS = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
]

results: list[tuple[str, bool]] = []


def check(name: str, cond: bool, detail: str = ""):
    results.append((name, bool(cond)))
    print(f"[{'OK ' if cond else 'KO '}] {name} {detail}", flush=True)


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


def run_unit_tests():
    tmp = Path(tempfile.mkdtemp(prefix="monomatte_models_test_"))
    fake_cfg = tmp / "config.json"
    empty_dir = tmp / "models_empty"
    nas_dir = tmp / "nas_shared"
    empty_dir.mkdir(parents=True, exist_ok=True)
    nas_dir.mkdir(parents=True, exist_ok=True)

    orig_cfg_path = cfg_mod.CONFIG_PATH
    orig_env_models = os.environ.get("MONOMATTE_MODELS_DIR")
    orig_no_comfy = os.environ.get("MONOMATTE_NO_COMFY_FALLBACK")
    orig_no_hf = os.environ.get("MONOMATTE_NO_HF_CACHE_FALLBACK")
    orig_spec_mae = mod.SPECS_BY_ID["matanyone_e"]
    orig_read_tok = mod._read_hf_token

    # Piccolo server HTTP locale che serve un file finto da 1.5 MB per testare download reale + 404
    payload = b"\xAB" * 1_500_000

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/matanyone_e.pth":
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv_port = srv.server_address[1]
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()

    try:
        cfg_mod.CONFIG_PATH = fake_cfg
        os.environ["MONOMATTE_NO_COMFY_FALLBACK"] = "1"
        os.environ["MONOMATTE_NO_HF_CACHE_FALLBACK"] = "1"
        os.environ["MONOMATTE_MODELS_DIR"] = str(empty_dir)
        cfg_mod.reload_config()

        # 1. PC collega pulito: tutti mancanti
        sts = mod.all_model_statuses()
        check(f"PC collega pulito: tutti e {len(mod.MODEL_SPECS)} i modelli risultano mancanti",
              len(sts) == len(mod.MODEL_SPECS) and all((not s.installed and s.source == "missing") for s in sts),
              str([(s.spec.id, s.installed) for s in sts]))
        eng_msgs = {k: e.available() for k, e in ENGINES.items()}
        check("tutti i motori segnalano mancante rimandando a Impostazioni (⚙)",
              all((not ok and "Impostazioni" in msg) for ok, msg in eng_msgs.values()),
              str({k: ok for k, (ok, _) in eng_msgs.items()}))

        # 2. Download HTTP reale con progress e file atomico
        mod.SPECS_BY_ID["matanyone_e"] = dataclasses.replace(
            orig_spec_mae, url=f"http://127.0.0.1:{srv_port}/matanyone_e.pth"
        )
        prog_ticks: list[float] = []
        st_dl = mod.download_model("matanyone_e", progress=lambda f, _d: prog_ticks.append(f))
        dl_file = empty_dir / "matanyone_e.pth"
        part_file = empty_dir / "matanyone_e.pth.part"
        check("download HTTP reale salva file atomico senza .part e aggiorna stato a PRONTO",
              st_dl.installed and st_dl.source == "models_dir" and dl_file.is_file()
              and dl_file.stat().st_size == len(payload) and not part_file.exists() and len(prog_ticks) >= 2,
              f"size={st_dl.size_bytes} ticks={len(prog_ticks)}")

        # 3. Errore HTTP 404: errore pulito e nessuna .part residua
        mod.SPECS_BY_ID["matanyone_e"] = dataclasses.replace(
            orig_spec_mae, url=f"http://127.0.0.1:{srv_port}/missing.pth"
        )
        dl_file.unlink()
        err404 = ""
        try:
            mod.download_model("matanyone_e")
        except RuntimeError as e:
            err404 = str(e)
        check("errore HTTP 404 gestito con messaggio pulito e zero .part residue",
              bool(err404) and not part_file.exists() and not dl_file.exists(), err404[:100])

        # 4. Modelli gated (SAM 3 / V-RMBG 3.0) senza token HF -> istruzioni + link
        mod._read_hf_token = lambda: None
        err_sam = ""
        try:
            mod.download_model("sam3", token="")
        except RuntimeError as e:
            err_sam = str(e)
        check("SAM 3 senza token HF chiede token con link facebook/sam3",
              "facebook/sam3" in err_sam and "token" in err_sam.lower(), err_sam[:120])

        err_vr = ""
        try:
            mod.download_model("vrmbg3", token="")
        except RuntimeError as e:
            err_vr = str(e)
        check("V-RMBG 3.0 senza token HF chiede token con link briaai/VRMBG-3.0",
              "briaai/VRMBG-3.0" in err_vr and "token" in err_vr.lower(), err_vr[:120])

        # 5. Cartella modelli condivisa/NAS salvata in config.json e letta subito
        os.environ.pop("MONOMATTE_MODELS_DIR", None)
        (nas_dir / "sam3.pt").write_bytes(b"\x01" * 1_200_000)
        ok_nas, msg_nas, path_nas = mod.set_models_dir(str(nas_dir))
        st_sam_nas = mod.model_status("sam3")
        check("cartella NAS salvata in config.json e SAM 3 rilevato subito come PRONTO",
              ok_nas and path_nas == nas_dir and fake_cfg.exists()
              and st_sam_nas.installed and st_sam_nas.path == (nas_dir / "sam3.pt"),
              f"{msg_nas} | sam3={st_sam_nas.installed}")

        # 6. Handler UI: apertura, chiusura, reset default
        opened = app.ui_open_settings("vitmatte")
        check("ui_open_settings apre la modale e popola una riga + un bottone per modello",
              opened[0].get("visible") is True and str(nas_dir) in opened[1] and len(opened) == 5 + 2 * len(mod.MODEL_SPECS),
              f"len={len(opened)} dir={opened[1]}")
        reset_res = app.ui_reset_models_dir("vitmatte")
        check("ui_reset_models_dir ripristina MONOMATTE\\models e rimuove config.json vuoto",
              str(ROOT / "models") == reset_res[1] and not fake_cfg.exists(), reset_res[1])
        closed = app.ui_close_settings()
        check("ui_close_settings chiude la modale (visible='hidden')", closed.get("visible") in (False, "hidden"))
    finally:
        srv.shutdown()
        srv.server_close()
        mod.SPECS_BY_ID["matanyone_e"] = orig_spec_mae
        mod._read_hf_token = orig_read_tok
        cfg_mod.CONFIG_PATH = orig_cfg_path
        if orig_env_models is None:
            os.environ.pop("MONOMATTE_MODELS_DIR", None)
        else:
            os.environ["MONOMATTE_MODELS_DIR"] = orig_env_models
        if orig_no_comfy is None:
            os.environ.pop("MONOMATTE_NO_COMFY_FALLBACK", None)
        else:
            os.environ["MONOMATTE_NO_COMFY_FALLBACK"] = orig_no_comfy
        if orig_no_hf is None:
            os.environ.pop("MONOMATTE_NO_HF_CACHE_FALLBACK", None)
        else:
            os.environ["MONOMATTE_NO_HF_CACHE_FALLBACK"] = orig_no_hf
        cfg_mod.reload_config()
        shutil.rmtree(tmp, ignore_errors=True)


def run_cdp_test():
    OUT.mkdir(parents=True, exist_ok=True)
    if port_open(APP_PORT) or port_open(CDP_PORT):
        check(f"porte {APP_PORT}/{CDP_PORT} libere prima del test CDP", False)
        return
    browser = find_browser()
    profile_dir = Path(tempfile.mkdtemp(prefix="mm_settings_cdp_"))
    env = dict(os.environ, MONOMATTE_NO_BROWSER="1", MONOMATTE_PORT=str(APP_PORT), PYTHONUTF8="1")
    app_log = open(OUT / "settings_app_log.txt", "w", encoding="utf-8")
    edge_log = open(OUT / "settings_edge_log.txt", "w", encoding="utf-8")
    app_proc = subprocess.Popen([str(PY), str(ROOT / "app.py")], cwd=str(ROOT), env=env,
                                stdout=app_log, stderr=subprocess.STDOUT)
    edge_proc = None
    try:
        if not wait_up(APP_PORT, app_proc):
            check("server MONOMATTE avviato per CDP Impostazioni", False)
            return
        edge_proc = subprocess.Popen([
            str(browser), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            f"--user-data-dir={profile_dir}", f"--remote-debugging-port={CDP_PORT}",
            "--window-size=1600,960", "about:blank",
        ], stdout=edge_log, stderr=subprocess.STDOUT)
        shot = OUT / "monomatte_settings_modal.png"
        shot_closed = OUT / "monomatte_settings_closed.png"
        r = subprocess.run([
            "node", str(ROOT / "tests" / "test_settings_cdp.mjs"),
            str(CDP_PORT), f"http://127.0.0.1:{APP_PORT}/", str(shot), str(shot_closed),
        ], cwd=str(ROOT), text=True, encoding="utf-8", errors="replace", timeout=60)
        check("Edge CDP modale Impostazioni (apertura, 6 modelli, DOWNLOAD, Esc, ✕, backdrop, 0 errori JS)",
              r.returncode == 0 and shot.exists() and shot.stat().st_size > 10_000
              and shot_closed.exists() and shot_closed.stat().st_size > 10_000,
              f"rc={r.returncode} shot={shot.exists()} shot_closed={shot_closed.exists()}")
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
        app_log.close()
        edge_log.close()
        shutil.rmtree(profile_dir, ignore_errors=True)
    for _ in range(10):
        if not port_open(APP_PORT) and not port_open(CDP_PORT):
            break
        time.sleep(0.5)
    check(f"porte {APP_PORT}/{CDP_PORT} libere dopo test CDP",
          not port_open(APP_PORT) and not port_open(CDP_PORT))


def main() -> int:
    run_unit_tests()
    run_cdp_test()
    ok = sum(1 for _, c in results if c)
    print(f"\n{ok}/{len(results)} controlli Impostazioni/modelli superati", flush=True)
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
