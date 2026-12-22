"""Avvio della finestra desktop: si apre subito, le librerie pesanti si caricano dopo.

app.py lanciato come programma passa di qui PRIMA di importare torch e gradio (diversi secondi, molti di più a disco
freddo). La finestra mostra l'interfaccia oscurata e non cliccabile con i passi in corso in sovraimpressione; intanto
un thread importa il modulo `app`, avvia il server e porta la finestra sulla pagina vera. La stessa schermata copre
anche la pagina vera finché non è pronta, così non si vede il passaggio.

Questo modulo importa solo libreria standard (pywebview e psutil dentro le funzioni): non aggiungere import pesanti.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

from . import __version__
from .config import CFG, ROOT

ICON = ROOT / "monomatte" / "MONOMATTE.ico"      # la stessa di MONOMATTE.exe (tools/make_icon.py)

STEPS = [
    ("torch", "Carico PyTorch"),
    ("gpu", "Controllo la scheda grafica"),
    ("ui", "Carico l'interfaccia"),
    ("models", "Controllo i modelli"),
    ("server", "Preparo l'area di lavoro"),
    ("page", "Apro MONOMATTE"),
]


# ------------------------------------------------------------------------------------------------ porte e istanze

def listening_ports() -> set[int]:
    """Porte TCP in ascolto. Elenco di sistema via psutil: istantaneo, mentre su Windows un connect
    verso una porta chiusa di localhost impiega ~2 s prima del rifiuto."""
    try:
        import psutil
        return {c.laddr.port for c in psutil.net_connections(kind="tcp") if c.status == psutil.CONN_LISTEN}
    except Exception:  # noqa: BLE001
        return set()


def free_port(start: int) -> int:
    busy = listening_ports()
    for p in range(start, start + 30):
        if p in busy:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError("Nessuna porta libera tra %d e %d" % (start, start + 29))


def running_instance(start: int) -> str | None:
    """URL di un MONOMATTE già aperto (secondo avvio dall'icona), altrimenti None."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # niente proxy di sistema su localhost
    for p in sorted(x for x in listening_ports() if start <= x < start + 30):
        try:
            with opener.open(f"http://127.0.0.1:{p}/", timeout=3) as r:
                body = r.read(400_000)
            if b'property="og:title" content="MONOMATTE"' in body:   # Gradio 6: il <title> lo mette il JS
                return f"http://127.0.0.1:{p}"
        except Exception:  # noqa: BLE001 - porta occupata da altro
            pass
    return None


def focus_existing_window() -> bool:
    """Porta in primo piano una finestra desktop MONOMATTE già aperta (Windows)."""
    try:
        import ctypes
        u32 = ctypes.windll.user32
        hwnd = u32.FindWindowW(None, "MONOMATTE")
        if hwnd:
            u32.ShowWindow(hwnd, 9)         # SW_RESTORE
            u32.SetForegroundWindow(hwnd)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


# ------------------------------------------------------------------------------------------------ opzioni di avvio

def _flag(name: str) -> bool:
    return (os.environ.get(f"MONOMATTE_{name}") or os.environ.get(f"HUMANMATTE_{name}")) == "1"


def no_browser() -> bool:
    return _flag("NO_BROWSER")


def force_browser() -> bool:
    return _flag("BROWSER")


def base_port() -> int:
    return int(os.environ.get("MONOMATTE_PORT") or os.environ.get("HUMANMATTE_PORT") or CFG["port"])


def log(msg: str) -> None:
    """Come app.log, per quando il modulo app non è ancora caricato."""
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    try:
        with open(ROOT / "monomatte.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def handle_running_instance(base: int) -> bool:
    """True se MONOMATTE è già aperto: lo mostra, e chi chiama deve uscire (un doppione ne pulirebbe la temp)."""
    url = running_instance(base)
    if not url:
        return False
    log(f"[app] MONOMATTE è già aperto su {url}: apro quello.")
    if not no_browser() and (force_browser() or not focus_existing_window()):
        webbrowser.open(url)
    return True


# ------------------------------------------------------------------------------------------------ schermata di avvio

# Copia statica dell'interfaccia (stesse misure del CSS di app.py), oscurata sotto il riquadro dei passi.
_OVERLAY_HTML = """
<style>
:host { all: initial; }
*, ::before { box-sizing: border-box; }
.wrap { position: fixed; inset: 0; background: #000; color: #f5f7fa; overflow: hidden; cursor: default;
  user-select: none; transition: opacity .22s; font-family: "Cascadia Mono","Cascadia Code",Consolas,monospace; }
.wrap.out { opacity: 0; }
.ui { position: absolute; inset: 24px 42px 16px; opacity: .6; }
.b { position: absolute; background: #0b0c0f; border: 1px solid #2e2f34; border-radius: 2px; }
.b > b { position: absolute; left: 8px; top: 6px; font-size: 10.5px; letter-spacing: .11em; color: #6b8eff; }
.side { left: 0; width: 356px; }
.main { left: 362px; right: 0; }
.f { position: absolute; left: 8px; right: 8px; height: 32px; background: #050608; border: 1px solid #1e2026;
  border-radius: 2px; }
.f.p { background: #1a1f2c; }
.f, .tabs span, .keys { display: flex; align-items: center; justify-content: center; font-size: 11px;
  letter-spacing: .06em; color: #8b90a0; }
.f.l { justify-content: flex-start; padding: 0 8px; }
.tabs { display: flex; gap: 4px; padding: 20px 7px 0; }
.tabs span { height: 26px; padding: 0 16px; border: 1px solid #1e2026; }
.keys { gap: 34px; }
.top { display: flex; align-items: center; gap: 9px; padding: 0 12px; }
.dot { width: 7px; height: 7px; border-radius: 1px; background: #75f348; }
.name { font-size: 13.5px; font-weight: 700; letter-spacing: .14em; color: #fff; }
.ver { background: #0d183f; color: #88a6ff; border: 1px solid #2454ff; border-radius: 2px; padding: 1px 6px;
  font-size: 10.5px; font-weight: 600; }
.stage { background: radial-gradient(circle at 50% 45%, #070b1c, #050608 60%); }
.card { position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%); width: 420px;
  background: #0b0c0f; border: 1px solid #3e3f45; border-radius: 2px; padding: 18px 20px 16px;
  box-shadow: 0 18px 60px rgba(0,0,0,.85); }
.head { display: flex; align-items: center; gap: 9px; margin-bottom: 14px; }
.bar { height: 2px; background: #1e2026; overflow: hidden; margin-bottom: 12px; }
.bar i { display: block; height: 100%; background: #2454ff; transition: width .25s; }
.s { display: flex; align-items: center; gap: 10px; height: 25px; font-size: 12px; color: #6d7180; }
.s .m { flex: 0 0 12px; height: 12px; display: grid; place-items: center; font-size: 11px; }
.s .m::before { content: ""; width: 5px; height: 5px; border-radius: 1px; background: #3e3f45; }
.s .d { margin-left: auto; font-size: 10.5px; color: #9a9eac; white-space: nowrap; overflow: hidden;
  text-overflow: ellipsis; max-width: 170px; }
.s.done { color: #b9bdca; }
.s.done .m::before { content: "\\2713"; width: auto; height: auto; background: none; color: #75f348; }
.s.run { color: #fff; font-weight: 700; }
.s.run .m::before { width: 12px; height: 12px; border-radius: 50%; background: none; border: 2px solid #2e2f34;
  border-top-color: #6b8eff; animation: r .8s linear infinite; }
.hint { margin-top: 10px; font-size: 10.5px; line-height: 1.45; color: #9a9eac; opacity: 0;
  animation: h .3s 8s forwards; }
@keyframes r { to { transform: rotate(360deg); } }
@keyframes h { to { opacity: 1; } }
</style>
<div class="wrap">
  <div class="ui" aria-hidden="true">
    <div class="b top" style="left:0;right:42px;top:0;height:36px"><span class="dot"></span>
      <span class="name">MONOMATTE</span><span class="ver">v__VERSION__</span></div>
    <div class="b keys" style="right:0;width:36px;top:0;height:36px">⚙</div>
    <div class="b side" style="top:44px;height:36px"><b style="top:11px">01 // IMPORT</b></div>
    <div class="b side" style="top:85px;height:205px"><b>02 // MASK</b>
      <div class="f l" style="top:33px;height:28px;right:78px">person</div>
      <div class="f" style="top:33px;height:28px;left:272px">Rileva</div>
      <div class="f" style="top:82px;height:26px;right:172px">Cancella tutto</div>
      <div class="f l" style="top:128px">Mask Filters</div><div class="f p" style="top:164px">TRACCIA ROTO SAM</div></div>
    <div class="b side" style="top:295px;height:143px"><b>03 // REFINE</b>
      <div class="f l" style="top:33px;height:66px">Motore</div><div class="f l" style="top:103px">Avanzate</div></div>
    <div class="b side" style="top:443px;height:233px"><b>04 // EXPORT</b>
      <div class="f p" style="top:33px">ESPORTA ROTO SAM</div><div class="f p" style="top:70px">ESPORTA ALPHA RIFINITO</div>
      <div class="f" style="top:106px;height:26px;right:172px">Stop</div>
      <div class="f" style="top:106px;height:26px;left:179px">Apri</div>
      <b style="top:148px">BATCH</b><div class="f" style="top:170px;height:26px">Nessun file</div>
      <div class="f p" style="top:200px;height:24px">AVVIA BATCH</div></div>
    <div class="b main tabs" style="top:44px;height:52px"><span>ORIGINAL</span><span>MASK</span><span>ALPHA</span>
      <span>OVERLAY</span><span>TRIMAP</span><span>REFINE</span><span>CUTOUT</span></div>
    <div class="b main stage" style="top:102px;bottom:68px"></div>
    <div class="b main" style="bottom:0;height:61px"><b>FRAME</b>
      <div class="keys" style="position:absolute;left:50%;top:6px;transform:translateX(-50%);height:24px;gap:14px"><span>|◀</span><span>◀</span><span>▶</span><span>▶|</span></div></div>
  </div>
  <div class="card" role="status" aria-live="polite">
    <div class="head"><span class="dot"></span><span class="name">AVVIO IN CORSO</span></div>
    <div class="bar"><i style="width:0"></i></div>
    <div class="steps"></div>
    <div class="hint">La prima apertura dopo l'accensione del PC può richiedere più tempo.</div>
  </div>
</div>
"""

# Vale sia per la pagina iniziale sia, con WAIT_UI, per quella di Gradio: lì parte alla creazione del documento e si
# toglie quando il viewer è montato (o comunque dopo 30 s, per non lasciare mai l'app bloccata).
_OVERLAY_JS = r"""
(() => {
  if (window.top !== window || window.__mmAvvio) return;
  const WAIT_UI = __WAIT_UI__, STEPS = __STEPS__, HTML = __HTML__;
  const host = document.createElement('div');
  host.id = 'mm-avvio';
  host.style.cssText = 'position:fixed;inset:0;z-index:2147483647';
  const root = host.attachShadow({ mode: 'open' });
  root.innerHTML = HTML;
  const list = root.querySelector('.steps');
  const rows = STEPS.map(([, text]) => {
    const r = document.createElement('div');
    r.className = 's';
    r.innerHTML = '<span class="m"></span><span class="t"></span><span class="d"></span>';
    r.querySelector('.t').textContent = text;
    list.appendChild(r);
    return r;
  });
  const set = (st) => {
    rows.forEach((r, i) => {
      r.className = 's' + (i < st.current ? ' done' : i === st.current ? ' run' : '');
      r.querySelector('.d').textContent = st.details[STEPS[i][0]] || '';
    });
    root.querySelector('.bar i').style.width = (100 * st.current / STEPS.length) + '%';
  };
  // Finché la schermata è su, niente file trascinati (la finestra aprirebbe il video) né tasti alla pagina sotto.
  const stop = (e) => { e.preventDefault(); e.stopImmediatePropagation(); };
  const EVENTS = ['dragenter', 'dragover', 'drop', 'keydown', 'contextmenu'];
  EVENTS.forEach((n) => window.addEventListener(n, stop, true));
  window.__mmAvvio = { set };
  set(__STATE__);
  const mount = () => {
    if (!document.documentElement) return false;
    if (!host.isConnected) document.documentElement.appendChild(host);
    return true;
  };
  if (!mount()) {
    const mo = new MutationObserver(() => { if (mount()) mo.disconnect(); });
    mo.observe(document, { childList: true });
  }
  if (!WAIT_UI) return;
  const t0 = Date.now();
  const timer = setInterval(() => {
    const frame = document.getElementById('hm-frame');
    const ready = frame && frame.dataset.hmZoom === '1' && typeof window.__hmReceiveDrop === 'function';
    if (document.body && !document.body.inert) document.body.inert = true;
    if (!ready && Date.now() - t0 < 30000) return;
    clearInterval(timer);
    document.body.inert = false;
    EVENTS.forEach((n) => window.removeEventListener(n, stop, true));
    root.querySelector('.wrap').classList.add('out');
    setTimeout(() => host.remove(), 250);
  }, 50);
})();
"""


def _js(value) -> str:
    """JSON incorporabile in uno <script> della pagina."""
    return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")


def overlay_js(state: dict, wait_ui: bool) -> str:
    return (_OVERLAY_JS.replace("__WAIT_UI__", _js(wait_ui)).replace("__STEPS__", _js(STEPS))
            .replace("__STATE__", _js(state)).replace("__HTML__", _js(_OVERLAY_HTML.replace("__VERSION__", __version__))))


def splash_html(state: dict) -> str:
    return ("<!doctype html><html lang='it'><head><meta charset='utf-8'><title>MONOMATTE</title>"
            "<style>html,body{margin:0;height:100%;background:#000}</style></head><body><script>"
            + overlay_js(state, wait_ui=False) + "</script></body></html>")


class _Progress:
    """Stato dei passi. Un thread lo porta nella finestra: chi carica non aspetta mai WebView2."""

    def __init__(self, win):
        self.win = win
        self.state = {"current": 0, "details": {}}
        self._changed = threading.Event()
        self._stop = False
        self._thread = threading.Thread(target=self._push, daemon=True, name="avvio-passi")

    def start(self):
        self._thread.start()

    def step(self, key: str):
        self.state = {**self.state, "current": [k for k, _ in STEPS].index(key)}
        self._changed.set()

    def detail(self, key: str, text: str):
        self.state = {**self.state, "details": {**self.state["details"], key: text}}
        self._changed.set()

    def stop(self):
        self._stop = True
        self._changed.set()
        self._thread.join(3)

    def _push(self):
        self.win.events.loaded.wait()
        while not self._stop:
            self._changed.wait()
            self._changed.clear()
            if self._stop:
                return
            try:
                self.win.evaluate_js(f"window.__mmAvvio && window.__mmAvvio.set({_js(self.state)})")
            except Exception:  # noqa: BLE001 - finestra chiusa durante l'avvio
                return


def _cover_next_page(win, state: dict) -> None:
    """Fa comparire la schermata di avvio anche sulla pagina di Gradio, dal primo istante del documento."""
    try:
        from System import Func, Type  # pythonnet, caricato da pywebview
        form, task = win.native, []
        script = overlay_js(state, wait_ui=True)
        form.Invoke(Func[Type](
            lambda: task.append(form.browser.webview.CoreWebView2.AddScriptToExecuteOnDocumentCreatedAsync(script))))
        t0 = time.monotonic()
        while not task[0].IsCompleted and time.monotonic() - t0 < 3:
            time.sleep(0.01)
    except Exception as e:  # noqa: BLE001 - solo estetica: senza, si vede la pagina che si compone
        log(f"[avvio] schermata di avvio non estesa alla pagina: {e}")


# ------------------------------------------------------------------------------------------------ avvio desktop

def _since_process_start() -> float:
    try:
        import psutil
        return time.time() - psutil.Process().create_time()
    except Exception:  # noqa: BLE001
        return 0.0


def _own_taskbar_identity() -> None:
    """Senza, la barra delle applicazioni tratta la finestra come una delle tante di python.exe."""
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AronForti.MONOMATTE")
    except Exception:  # noqa: BLE001 - solo estetica
        pass


def _run_desktop(webview, base: int, initial_paths: list[str]) -> int:
    _own_taskbar_identity()
    first = {"current": 0, "details": {}}
    win = webview.create_window(
        "MONOMATTE", html=splash_html(first), width=1560, height=920, min_size=(1100, 720),
        background_color="#000000",
    )
    progress = _Progress(win)
    result: dict = {}
    closed = threading.Event()
    opened: list[float] = []
    win.events.shown += lambda: opened.append(_since_process_start())
    win.events.closed += closed.set

    def _load():
        try:
            # Prima la finestra: a disco freddo gli import le ruberebbero disco e interprete e comparirebbe tardi.
            win.events.loaded.wait(15)
            progress.step("torch")
            import torch
            progress.step("gpu")
            progress.detail("gpu", torch.cuda.get_device_name(0).replace("NVIDIA ", "")
                            if torch.cuda.is_available() else "nessuna: uso la CPU")
            progress.step("ui")
            import gradio  # noqa: F401
            progress.step("models")
            import app
            missing = not app.all_model_statuses()[0].installed
            progress.detail("models", "SAM 3 da scaricare" if missing else "SAM 3 pronto")
            progress.step("server")
            demo, url = app.start_server(base, inbrowser=False, prevent_thread_lock=True)
            result["stop"] = lambda: app.stop_server(demo)
            if closed.is_set():
                return
            app.attach_window(win, url, initial_paths)
            win.events.loaded.wait(30)          # WebView2 pronto (di norma lo è da tempo)
            progress.step("page")
            progress.stop()
            _cover_next_page(win, progress.state)
            win.load_url(url)
            log(f"[avvio] finestra dopo {opened[0] if opened else 0:.1f} s, server pronto dopo "
                f"{_since_process_start():.1f} s")
        except BaseException:  # noqa: BLE001 - anche SystemExit da una libreria deve chiudere la finestra
            if closed.is_set():
                return
            result["error"] = traceback.format_exc()
            log(f"[avvio] errore durante l'avvio:\n{result['error']}")
            win.destroy()

    progress.start()
    threading.Thread(target=_load, daemon=True, name="avvio").start()
    webview.start(gui="edgechromium", icon=str(ICON))
    closed.set()

    if result.get("error"):
        code = 1                # MONOMATTE.exe mostra le ultime righe del registro
    elif "stop" in result:
        log("[app] finestra chiusa: arresto MONOMATTE.")
        result["stop"]()
        return 0
    else:
        log("[app] finestra chiusa durante l'avvio: arresto MONOMATTE.")
        code = 0
    # Il caricamento può essere a metà di un import: niente chiusura ordinata dell'interprete.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def main() -> int | None:
    """Avvio da app.py. Codice di uscita, oppure None se tocca ad app.main() (browser o solo server)."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    base = base_port()
    if handle_running_instance(base):
        return 0
    if no_browser() or force_browser():
        return None
    try:
        import webview
    except ImportError:
        log("[app] pywebview non installato: apro nel browser.")
        return None
    return _run_desktop(webview, base, [str(Path(a)) for a in sys.argv[1:] if a.strip()])
