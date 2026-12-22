"""Collaudo dell'avvio con la finestra desktop vera (WebView2): compare per qualche secondo sullo schermo.

  1. avvio normale con un video come argomento: la finestra compare prima che le librerie siano caricate, i passi
     avanzano, l'interfaccia è coperta finché il viewer non è montato, poi la schermata sparisce e il video si carica;
  2. finestra chiusa durante il caricamento: il processo termina subito con codice 0;
  3. errore durante il caricamento: la finestra si chiude, codice 1 e motivo nell'output (lo mostra MONOMATTE.exe).

Immagini in tests/out/avvio/. Porta 7893.
Uso: .venv\\Scripts\\python.exe tests\\test_avvio_finestra.py
Con --spia <scenario> lo script fa da app.py, osservando la finestra dall'interno (uso interno).
"""
from __future__ import annotations

import base64
import json
import os
import runpy
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "out" / "avvio"
VIDEO = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
PORT = 7893
RESULTS: list = []
for _stream in (sys.stdout, sys.stderr):          # su file la console è cp1252
    _stream.reconfigure(encoding="utf-8", errors="replace")

PROBE = """(() => {
  const h = document.getElementById('mm-avvio'), f = document.getElementById('hm-frame');
  const run = h && h.shadowRoot.querySelector('.s.run .t');
  const b = document.getElementById('hm-import-add-btn'), r = b && b.getBoundingClientRect();
  return JSON.stringify({ http: location.protocol === 'http:', overlay: !!h, step: run ? run.textContent : '',
    covered: document.elementFromPoint(innerWidth / 2, innerHeight / 2) === h,
    btn: r && r.width ? (document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === h ? 'coperto' : 'libero') : '',
    ready: !!(f && f.dataset.hmZoom === '1'), inert: !!(document.body && document.body.inert) });
})()"""


def window_icon(win) -> dict:
    """Icona vera della finestra (WM_GETICON) confrontata con quella del file, e identità nella barra."""
    import ctypes
    from System import Func, Type
    from System.Drawing import Icon
    from monomatte.avvio import ICON
    res: dict = {}

    def pixels(icon):
        b = icon.ToBitmap()
        return [b.GetPixel(x, y).ToArgb() for x in range(b.Width) for y in range(b.Height)]

    def read():
        from System import IntPtr
        send = ctypes.windll.user32.SendMessageW
        send.restype, send.argtypes = ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_size_t]
        h = send(win.native.Handle.ToInt64(), 0x7F, 1, 0)      # WM_GETICON, ICON_BIG: quella della barra
        got = Icon.FromHandle(IntPtr(h))
        got.ToBitmap().Save(str(OUT / "icona_finestra.png"))
        ref = Icon(str(ICON), got.Width, got.Height)
        res["uguale"] = pixels(got) == pixels(Icon.FromHandle(ref.Handle))
    win.native.Invoke(Func[Type](read))
    aumid = ctypes.c_wchar_p()
    ctypes.windll.shell32.GetCurrentProcessExplicitAppUserModelID(ctypes.byref(aumid))
    return {**res, "id": aumid.value}


def spy(scenario: str) -> None:
    """Esegue app.py come programma con un osservatore agganciato alla finestra."""
    t0 = time.perf_counter()
    trace = open(OUT / f"{scenario}.jsonl", "w", encoding="utf-8")

    def note(**kw):
        trace.write(json.dumps({"t": round(time.perf_counter() - t0, 2), **kw}, ensure_ascii=False) + "\n")
        trace.flush()

    import webview
    original = webview.create_window

    def shot(win, name: str):
        from System import Func, Type
        task: list = []
        win.native.Invoke(Func[Type](lambda: task.append(
            win.native.browser.webview.CoreWebView2.CallDevToolsProtocolMethodAsync("Page.captureScreenshot", "{}"))))
        for _ in range(300):
            if task[0].IsCompleted:
                (OUT / name).write_bytes(base64.b64decode(json.loads(str(task[0].Result))["data"]))
                return
            time.sleep(0.01)

    def watch(win):
        win.events.shown.wait(60)
        note(event="finestra", torch="torch" in sys.modules, gradio="gradio" in sys.modules)
        if scenario == "chiusura":
            time.sleep(1.0)
            note(event="chiudo", app="app" in sys.modules)
            win.destroy()
            return
        shots, clear_at, end = set(), 0.0, time.perf_counter() + 90
        while time.perf_counter() < end:
            try:
                st = json.loads(win.evaluate_js(PROBE) or "null")
            except Exception as e:  # noqa: BLE001 - pagina in transizione o finestra chiusa
                note(event="sonda", errore=repr(e)[:120])
                time.sleep(0.1)
                continue
            if not st:
                time.sleep(0.05)
                continue
            note(event="stato", **st)
            phase = "pronta" if st["ready"] and not st["overlay"] else "pagina" if st["http"] else "avvio"
            if phase not in shots and (phase != "avvio" or st["step"] != "Carico PyTorch"):
                shots.add(phase)
                shot(win, f"{phase}.png")
            if phase == "pronta":
                import app
                clear_at = clear_at or time.perf_counter()
                loaded = [s.active.path for s in list(app.SESSIONS.values()) if s.active and s.proxy is not None]
                if loaded or time.perf_counter() - clear_at > 40:
                    try:
                        note(event="icona", **window_icon(win))
                    except Exception as e:  # noqa: BLE001
                        note(event="icona", errore=repr(e)[:300])
                    from urllib.request import urlopen
                    from monomatte.avvio import ICON
                    with urlopen(f"http://127.0.0.1:{PORT}/favicon.ico") as r:
                        note(event="favicon", uguale=r.read() == ICON.read_bytes())
                    note(event="video", percorsi=loaded, dialoghi=app.WINDOW is win)
                    break
            time.sleep(0.05)
        win.destroy()

    def create(*args, **kwargs):
        win = original(*args, **kwargs)
        if scenario != "errore":
            threading.Thread(target=watch, args=(win,), daemon=True).start()
        return win

    webview.create_window = create
    if scenario == "errore":
        sys.modules["gradio"] = None            # «import gradio» fallisce
    sys.argv = [str(ROOT / "app.py")] + ([str(VIDEO)] if scenario == "normale" else [])
    sys.path[0] = str(ROOT)
    runpy.run_path(str(ROOT / "app.py"), run_name="__main__")


def check(name: str, cond, detail: str = "") -> None:
    RESULTS.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name}" + (f"  ({detail})" if detail else ""), flush=True)


def run(scenario: str) -> tuple:
    env = dict(os.environ, MONOMATTE_PORT=str(PORT), MONOMATTE_UPDATE_CHECK="0", MONOMATTE_NO_MODEL_CLEANUP="1",
               MONOMATTE_NO_WELCOME="1", PYTHONUTF8="1")
    for k in ("MONOMATTE_NO_BROWSER", "MONOMATTE_BROWSER"):
        env.pop(k, None)
    t0 = time.perf_counter()
    p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--spia", scenario], cwd=str(ROOT), env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                         errors="replace")
    try:
        out, _ = p.communicate(timeout=180)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
        out, _ = p.communicate()
    (OUT / f"{scenario}.log").write_text(out, encoding="utf-8")
    rows = [json.loads(ln) for ln in (OUT / f"{scenario}.jsonl").read_text(encoding="utf-8").splitlines()]
    return p.returncode, out, rows, time.perf_counter() - t0


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.png"):
        old.unlink()
    sys.path.insert(0, str(ROOT))
    from monomatte.avvio import STEPS, listening_ports
    if PORT in listening_ports():
        print(f"Porta {PORT} già occupata")
        return 2

    code, out, rows, _ = run("normale")
    win = next((r for r in rows if r["event"] == "finestra"), {})
    st = [r for r in rows if r["event"] == "stato"]
    clear = next((r for r in st if r["ready"] and not r["overlay"]), {})
    before = [r for r in st if clear and r["t"] < clear["t"]]
    names, seen = [t for _, t in STEPS], []
    for r in st:
        if r["step"] and r["step"] not in seen:
            seen.append(r["step"])
    video = next((r for r in rows if r["event"] == "video"), {})
    check("la finestra compare prima che le librerie siano caricate", win and not win["gradio"],
          f"finestra {win.get('t')} s, interfaccia utilizzabile {clear.get('t')} s")
    check("i passi avanzano in ordine", len(seen) >= 3 and seen == sorted(seen, key=names.index), " → ".join(seen))
    check("l'interfaccia è sempre coperta finché non è pronta, anche sulla pagina vera",
          before and all(r["overlay"] and r["covered"] and r["btn"] != "libero" for r in before)
          and any(r["http"] for r in before), f"{len(before)} rilevazioni, {sum(r['http'] for r in before)} sulla pagina")
    check("alla fine la schermata sparisce e i pulsanti rispondono",
          clear and clear["btn"] == "libero" and not clear["inert"])
    check("il video passato all'avvio si carica; finestre di scelta file collegate",
          [Path(p) for p in video.get("percorsi", [])] == [VIDEO] and video.get("dialoghi"), str(video))
    icon = next((r for r in rows if r["event"] == "icona"), {})
    check("la finestra ha l'icona di MONOMATTE e un'identità propria nella barra delle applicazioni",
          icon.get("uguale") and icon.get("id") == "AronForti.MONOMATTE", str(icon))
    check("la scheda del browser ha la stessa icona", any(r["event"] == "favicon" and r["uguale"] for r in rows))
    check("chiusura normale: codice 0, porta libera", code == 0 and PORT not in listening_ports(), f"exit={code}")

    code, out, rows, _ = run("chiusura")
    end = next((r for r in rows if r["event"] == "chiudo"), {})
    check("chiusa durante il caricamento: esce con codice 0, senza errori",
          code == 0 and end and not end["app"] and "Traceback" not in out and PORT not in listening_ports(),
          f"exit={code}")

    code, out, _, secs = run("errore")
    check("errore durante il caricamento: finestra chiusa, codice 1, motivo nelle ultime righe",
          code == 1 and secs < 60 and "gradio" in "\n".join(out.strip().splitlines()[-12:]), f"exit={code} in {secs:.1f} s")
    ok = sum(RESULTS)
    print(f"\n{ok}/{len(RESULTS)} controlli superati")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    if "--spia" in sys.argv:
        spy(sys.argv[sys.argv.index("--spia") + 1])
    else:
        sys.exit(main())
