"""Collaudo della finestra della prima apertura «Scegli i modelli» (l'installazione non scarica modelli).

Parte A, funzioni dell'app nello stesso processo (cartella modelli vuota, download finti):
  1. senza SAM 3 la finestra si apre: 3 modelli, SAM 3 e ViTMatte già spuntati, ⚙ evidenziato;
     con SAM 3 presente (o MONOMATTE_NO_WELCOME=1) non si apre;
  2. riepilogo: totale da scaricare in base alla scelta e spazio libero;
  3. «Scarica» senza scelta: messaggio; scarica prima i modelli piccoli, con un errore resta aperta col motivo;
  4. con SAM 3 scaricato e nessun errore si chiude e il ⚙ torna normale; il token si salva prima dei download;
  5. cartella condivisa con SAM 3 già dentro: la scelta propone solo quello che manca.
Parte B, pagina vera in Edge headless (porte 7898/9238, cartella modelli vuota):
  6. la finestra compare all'apertura, centrata, con 3 caselle e 2 spuntate; il riepilogo cambia con le caselle;
     «Scarica» senza scelta avvisa; Esc e clic sullo sfondo la chiudono; nessun errore JS. Screenshot in
     tests\\out\\ui\\monomatte_benvenuto_modelli.png.

Uso: .venv\\Scripts\\python.exe tests\\test_benvenuto_modelli.py
"""
from __future__ import annotations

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
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
from monomatte import config as cfg_mod  # noqa: E402
from monomatte import models as mod  # noqa: E402

PY = ROOT / ".venv" / "Scripts" / "python.exe"
OUT = ROOT / "tests" / "out" / "ui"
APP_PORT = 7898
CDP_PORT = 9238
EDGE_PATHS = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
]
RESULTS: list = []


def check(name: str, cond, detail: str = "") -> None:
    RESULTS.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name}" + (f"  ({detail})" if detail else ""), flush=True)


def port_open(p: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", p)) == 0


def wait_up(port: int, proc: subprocess.Popen, timeout: float = 120.0) -> bool:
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


def upd(x) -> dict:
    return x if isinstance(x, dict) else {}


def fake_download(fail: set, calls: list):
    def _dl(model_id, token=None, progress=None):
        calls.append((model_id, token))
        if progress:
            progress(0.5, f"scarico {model_id} (finto)")
        if model_id in fail:
            raise RuntimeError(f"{model_id} non raggiungibile (finto)")
        spec = mod.SPECS_BY_ID[model_id]
        target = mod._target_for(spec)
        if spec.filename:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"\0" * (spec.min_bytes + 10))
        else:
            target.mkdir(parents=True, exist_ok=True)
            (target / "config.json").write_text("{}", encoding="utf-8")
            (target / "model.safetensors").write_bytes(b"\0" * 2048)
        return mod.model_status(model_id)
    return _dl


def part_unit() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="mm_benvenuto_"))
    saved = {k: os.environ.get(k) for k in ("MONOMATTE_MODELS_DIR", "MONOMATTE_NO_COMFY_FALLBACK",
                                            "MONOMATTE_NO_HF_CACHE_FALLBACK", "MONOMATTE_NO_WELCOME")}
    orig_cfg = cfg_mod.CONFIG_PATH
    orig_dl, orig_tok = app.download_model, app.save_hf_token
    try:
        cfg_mod.CONFIG_PATH = tmp / "config.json"
        empty = tmp / "modelli"
        empty.mkdir()
        os.environ.update(MONOMATTE_MODELS_DIR=str(empty), MONOMATTE_NO_COMFY_FALLBACK="1",
                          MONOMATTE_NO_HF_CACHE_FALLBACK="1")
        os.environ.pop("MONOMATTE_NO_WELCOME", None)
        cfg_mod.reload_config()

        r = app.ui_welcome_on_load()
        ch = upd(r[3]).get("choices") or []
        check("senza SAM 3 la finestra si apre con 3 modelli, SAM 3 e ViTMatte spuntati, ⚙ evidenziato",
              upd(r[0]).get("visible") is True and [c[1] for c in ch] == ["sam3", "vitmatte", "matanyone_e"]
              and upd(r[3]).get("value") == ["sam3", "vitmatte"]
              and upd(r[6]).get("elem_classes") == ["hm-needs-sam"], str([c[0] for c in ch])[:200])
        os.environ["MONOMATTE_NO_WELCOME"] = "1"
        r_off = app.ui_welcome_on_load()
        os.environ.pop("MONOMATTE_NO_WELCOME")
        check("MONOMATTE_NO_WELCOME=1: la finestra non si apre", "visible" not in upd(r_off[0]))

        info = app.ui_welcome_select(["sam3", "matanyone_e"])
        info0 = app.ui_welcome_select([])
        check("riepilogo: totale della scelta (SAM 3 + MatAnyone-E ~3,5 GB) e spazio libero",
              "~3,5 GB" in info and "LIBERI" in info and "~0 MB" in info0, info[-160:])

        r_none = app.ui_welcome_download([], "")
        check("«Scarica» senza scelta: messaggio, finestra aperta",
              "Spunta almeno" in r_none[5] and upd(r_none[0]).get("visible") is True)

        calls: list = []
        app.download_model = fake_download({"sam3"}, calls)
        tokens: list = []
        app.save_hf_token = lambda t: (tokens.append(t), (True, "salvato (finto)"))[1]
        r2 = app.ui_welcome_download(["sam3", "vitmatte", "matanyone_e"], "  hf_finto  ")
        order = [c[0] for c in calls]
        check("scarica prima i piccoli (MatAnyone-E, ViTMatte, poi SAM 3) col token incollato, salvato prima",
              order == ["matanyone_e", "vitmatte", "sam3"] and tokens == ["hf_finto"]
              and all(c[1] == "hf_finto" for c in calls), str(order))
        ch2 = upd(r2[3]).get("choices") or []
        check("con un errore resta aperta col motivo e propone solo quello che manca (SAM 3)",
              upd(r2[0]).get("visible") is True and "❌ **SAM 3:**" in r2[5] and "✅ **ViTMatte**" in r2[5]
              and [c[1] for c in ch2] == ["sam3"] and upd(r2[3]).get("value") == ["sam3"], r2[5][:160])

        calls.clear()
        app.download_model = fake_download(set(), calls)
        r3 = app.ui_welcome_download(["sam3"], "")
        check("SAM 3 scaricato senza errori: la finestra si chiude e il ⚙ torna normale",
              upd(r3[0]).get("visible") is False and upd(r3[6]).get("elem_classes") == []
              and [c[0] for c in calls] == ["sam3"])
        check("con SAM 3 presente all'avvio la finestra non si apre", "visible" not in upd(app.ui_welcome_on_load()[0]))

        nas = tmp / "nas"
        nas.mkdir()
        (nas / "sam3.pt").write_bytes(b"\0" * (mod.SPECS_BY_ID["sam3"].min_bytes + 10))
        os.environ.pop("MONOMATTE_MODELS_DIR")
        r4 = app.ui_welcome_dir(str(nas), ["sam3", "vitmatte"])
        ch4 = [c[1] for c in (upd(r4[3]).get("choices") or [])]
        check("cartella condivisa con SAM 3 dentro: lo trova e propone solo ViTMatte e MatAnyone-E",
              "SAM 3 è già in questa cartella" in r4[5] and ch4 == ["vitmatte", "matanyone_e"]
              and upd(r4[3]).get("value") == ["vitmatte"] and r4[1] == str(nas), r4[5][:120])
    finally:
        app.download_model, app.save_hf_token = orig_dl, orig_tok
        cfg_mod.CONFIG_PATH = orig_cfg
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        cfg_mod.reload_config()
        shutil.rmtree(tmp, ignore_errors=True)


def part_cdp() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    if port_open(APP_PORT) or port_open(CDP_PORT):
        check(f"porte {APP_PORT}/{CDP_PORT} libere", False)
        return
    browser = next((p for p in EDGE_PATHS if p.exists()), None)
    if browser is None:
        check("Edge o Chrome installato", False)
        return
    tmp = Path(tempfile.mkdtemp(prefix="mm_benvenuto_cdp_"))
    empty = tmp / "modelli"
    empty.mkdir()
    env = dict(os.environ, MONOMATTE_NO_BROWSER="1", MONOMATTE_PORT=str(APP_PORT), PYTHONUTF8="1",
               MONOMATTE_MODELS_DIR=str(empty), MONOMATTE_NO_COMFY_FALLBACK="1",
               MONOMATTE_NO_HF_CACHE_FALLBACK="1", MONOMATTE_UPDATE_CHECK="0", MONOMATTE_NO_MODEL_CLEANUP="1")
    env.pop("MONOMATTE_NO_WELCOME", None)
    app_log = open(OUT / "benvenuto_app_log.txt", "w", encoding="utf-8")
    edge_log = open(OUT / "benvenuto_edge_log.txt", "w", encoding="utf-8")
    app_proc = subprocess.Popen([str(PY), str(ROOT / "app.py")], cwd=str(ROOT), env=env,
                                stdout=app_log, stderr=subprocess.STDOUT)
    edge_proc = None
    shot = OUT / "monomatte_benvenuto_modelli.png"
    try:
        if not wait_up(APP_PORT, app_proc):
            check("server MONOMATTE avviato", False)
            return
        edge_proc = subprocess.Popen([
            str(browser), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            f"--user-data-dir={tmp / 'edge'}", f"--remote-debugging-port={CDP_PORT}",
            "--window-size=1600,960", "about:blank",
        ], stdout=edge_log, stderr=subprocess.STDOUT)
        r = subprocess.run(["node", str(ROOT / "tests" / "test_benvenuto_cdp.mjs"), str(CDP_PORT),
                            f"http://127.0.0.1:{APP_PORT}/", str(shot)],
                           cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=180)
        for line in r.stdout.splitlines():
            if line.startswith(("[OK ]", "[KO ]")):
                check("pagina: " + line[6:].strip(), line.startswith("[OK ]"))
            else:
                print("   " + line)
        if r.returncode != 0 and r.stderr.strip():
            print(r.stderr[-800:])
        check("pagina: screenshot della finestra", shot.is_file() and shot.stat().st_size > 10_000, str(shot))
    finally:
        if edge_proc is not None:
            subprocess.run(["taskkill", "/PID", str(edge_proc.pid), "/T", "/F"], capture_output=True)
        subprocess.run(["taskkill", "/PID", str(app_proc.pid), "/T", "/F"], capture_output=True)
        for p in (edge_proc, app_proc):
            if p is not None:
                try:
                    p.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    pass
        app_log.close()
        edge_log.close()
        for _ in range(20):
            if not port_open(APP_PORT) and not port_open(CDP_PORT):
                break
            time.sleep(0.5)
        check(f"porte {APP_PORT}/{CDP_PORT} libere dopo il collaudo", not port_open(APP_PORT) and not port_open(CDP_PORT))
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    part_unit()
    part_cdp()
    ok = sum(RESULTS)
    print(f"\n{ok}/{len(RESULTS)} controlli superati")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
