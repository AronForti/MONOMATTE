"""Strumenti comuni per i collaudi headless con l'app vera.

- stage_install(): installa MONOMATTE in una cartella come farebbe un collega (zip di release estratto, con il
  launcher MONOMATTE.exe), con config.json che punta ai modelli di questo PC; usa il Python di .venv tramite
  MONOMATTE_PYTHON.
- start_app() / start_edge(): avviano server ed Edge headless (CDP) e restituiscono i processi; si chiudono
  solo per PID con kill_tree().
- package_version(): crea il pacchetto di un'altra versione (es. 0.1.1) partendo da un'installazione.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

# Con l'output reindirizzato su file la console è cp1252: i testi dell'app (es. «→») non devono far cadere il collaudo.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv" / "Scripts" / "python.exe"
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))
import build_release  # noqa: E402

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
        s.settimeout(1.0)
        return s.connect_ex(("127.0.0.1", p)) == 0


def http_get(url: str, timeout: float = 5.0) -> tuple:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as r:
        return r.status, r.read()


def wait_up(port: int, proc: subprocess.Popen | None = None, timeout: float = 120.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout and (proc is None or proc.poll() is None):
        try:
            if http_get(f"http://127.0.0.1:{port}/", 3)[0] == 200:
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
    return False


def kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)


def real_config() -> dict:
    p = ROOT / "config.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except (OSError, ValueError):
        return {}


def stage_install(dest: Path, src: Path = ROOT, extra_config: dict | None = None,
                  dist: Path | None = None) -> dict:
    """Costruisce lo zip di release dal codice di `src` (con MONOMATTE.exe) e lo estrae in `dest` come
    un'installazione vera. Lo zip va in `dist` (default: accanto a `dest`, `<nome>_dist`)."""
    dist = dist or dest.parent / f"{dest.name}_dist"
    info = build_release.build_all(src, dist, notes_required=False)
    from monomatte.updater import safe_extract
    safe_extract(info["zip"], dest)
    cfg = {"models_dir": str(ROOT / "models")}
    rc = real_config()
    if rc.get("models_dir"):
        cfg["models_dir"] = rc["models_dir"]
    if rc.get("comfyui_dir"):
        cfg["comfyui_dir"] = rc["comfyui_dir"]
    # Con models_dir personalizzata l'app ignora il fallback ComfyUI: i pesi che su questo PC arrivano da
    # lì (o da un override) vengono indicati esplicitamente, come farebbe un collega con <modello>_checkpoint.
    try:
        from monomatte.models import all_model_statuses
        for st in all_model_statuses():
            if st.installed and st.source in ("comfyui", "config"):
                cfg.setdefault(st.spec.cfg_key, str(st.path))
    except Exception:  # noqa: BLE001
        pass
    cfg.update(extra_config or {})
    (dest / "config.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return info


def package_version(install: Path, version: str, out: Path, notes: str, tweak=None) -> dict:
    """Pacchetto di `version` ricavato dal codice di un'installazione (versione e CHANGELOG cambiati)."""
    src = out.parent / f"src_{version}"
    if src.exists():
        shutil.rmtree(src)
    man = json.loads((install / "MANIFEST.json").read_text(encoding="utf-8"))
    for rel in man["files"]:
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(install / rel, src / rel)
    init = src / "monomatte" / "__init__.py"
    init.write_text(re.sub(r'__version__\s*=\s*"[^"]+"', f'__version__ = "{version}"',
                           init.read_text(encoding="utf-8")), encoding="utf-8")
    cl = src / "CHANGELOG.md"
    text = cl.read_text(encoding="utf-8")
    text = re.sub(r"(## \[Non rilasciato\][^\n]*\n)", rf"\1\n## [{version}] - 2026-12-21\n\n{notes}\n\n", text, count=1)
    cl.write_text(text, encoding="utf-8")
    if tweak:
        tweak(src)
    return build_release.build_package(src, out, version)


def start_app(install: Path, port: int, log_path: Path, extra_env: dict | None = None) -> subprocess.Popen:
    # MONOMATTE_NO_MODEL_CLEANUP: la copia installata punta alla cartella modelli di questo PC (config.json di
    # stage_install) e non deve cancellarne nulla.
    env = dict(os.environ, MONOMATTE_NO_BROWSER="1", MONOMATTE_PORT=str(port), PYTHONUTF8="1",
               MONOMATTE_PYTHON=str(PY), MONOMATTE_NO_MODEL_CLEANUP="1")
    env.pop("MONOMATTE_FAKE_VERSION", None)
    env.update(extra_env or {})
    log = open(log_path, "w", encoding="utf-8")
    return subprocess.Popen([str(PY), str(install / "app.py")], cwd=str(install), env=env,
                            stdout=log, stderr=subprocess.STDOUT)


def start_edge(cdp_port: int, profile: Path, log_path: Path, size=(1600, 960)) -> subprocess.Popen:
    log = open(log_path, "w", encoding="utf-8")
    return subprocess.Popen([
        str(find_browser()), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
        f"--user-data-dir={profile}", f"--remote-debugging-port={cdp_port}",
        f"--window-size={size[0]},{size[1]}", "about:blank",
    ], stdout=log, stderr=subprocess.STDOUT)


def listening_pid(port: int) -> int | None:
    try:
        import psutil
        for c in psutil.net_connections(kind="tcp"):
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port:
                return c.pid
    except Exception:  # noqa: BLE001
        pass
    return None


def process_info(pid: int) -> tuple:
    """(cmdline in minuscolo, cartella di lavoro in minuscolo) del processo."""
    try:
        import psutil
        p = psutil.Process(pid)
        try:
            cwd = p.cwd().lower()
        except Exception:  # noqa: BLE001
            cwd = ""
        return (" ".join(p.cmdline()).lower(), cwd)
    except Exception:  # noqa: BLE001
        return ("", "")


def launcher_ancestor(pid: int, install: Path, levels: int = 4) -> int | None:
    """PID di <install>/MONOMATTE.exe risalendo dal processo `pid` (il .venv\\Scripts\\python.exe di uv avvia
    a sua volta l'interprete base come processo figlio)."""
    try:
        import psutil
        exe = (install / "MONOMATTE.exe").resolve()
        q = psutil.Process(pid)
        for _ in range(levels):
            q = q.parent()
            if q is None:
                return None
            try:
                if Path(q.exe()).resolve() == exe:
                    return q.pid
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    return None


def bat_ancestor(pid: int, install: Path, levels: int = 4) -> int | None:
    """PID del cmd.exe che esegue <install>/Avvia_MONOMATTE.bat risalendo dal processo `pid`
    (il .venv\\Scripts\\python.exe di uv avvia a sua volta l'interprete base come processo figlio)."""
    try:
        import psutil
        q = psutil.Process(pid)
        for _ in range(levels):
            q = q.parent()
            if q is None:
                return None
            cmd = " ".join(q.cmdline()).lower()
            if q.name().lower() == "cmd.exe" and "avvia_monomatte.bat" in cmd and str(install).lower() in cmd:
                return q.pid
    except Exception:  # noqa: BLE001
        pass
    return None
