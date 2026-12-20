"""Collaudo reale della finestra desktop pywebview (WebView2 su Windows 11):
  1. avvia Gradio in thread locale (porta 7888) e apre la finestra pywebview
  2. verifica che DOMEventHandler su document.events.drop si agganci senza errori
  3. verifica che __hmReceiveDrop e il controller zoom siano montati dentro WebView2
  4. invoca __hmReceiveDrop con il percorso reale di test-sample2.mp4 e verifica che venga caricato
     dalla posizione originale (nessuna copia in Temp/gradio) e rilevato da SAM 3
  5. chiude la finestra (win.destroy()) e verifica che la porta 7888 torni libera

Uso: .venv\\Scripts\\python.exe tests\\test_desktop_smoke.py
"""
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app  # noqa: E402
import webview  # noqa: E402
from webview.dom import DOMEventHandler  # noqa: E402

VIDEO = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
PORT = 7888


def port_open(p: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", p)) == 0


def main() -> int:
    if port_open(PORT):
        print(f"Porta {PORT} già occupata")
        return 2

    demo = app.build_ui()
    demo.queue(default_concurrency_limit=1)
    demo.launch(server_name="127.0.0.1", server_port=PORT, inbrowser=False, prevent_thread_lock=True,
                theme=app.build_theme(), css=app.CSS, head=app.DARK_HEAD, js=app.VIEWER_ZOOM_JS,
                allowed_paths=[app.CFG["output_dir"], str(ROOT / "output")], show_error=True, footer_links=[])

    results = []

    def check(name, cond, detail=""):
        results.append(bool(cond))
        print(f"[{'OK ' if cond else 'KO '}] {name} {detail}", flush=True)

    win = webview.create_window(
        "MONOMATTE Test", url=f"http://127.0.0.1:{PORT}/",
        width=1360, height=840, background_color="#000000",
    )

    def run_checks():
        try:
            time.sleep(0.4)
            # 1. Binding DOMEventHandler su document.events.drop (identico ad _launch_desktop)
            bind_ok = True
            bind_err = ""
            try:
                doc = win.dom.document
                doc.events.dragenter += DOMEventHandler(lambda _e: None, True, False)
                doc.events.dragover += DOMEventHandler(lambda _e: None, True, False, debounce=150)
                doc.events.drop += DOMEventHandler(lambda _e: None, True, False)
            except Exception as e:  # noqa: BLE001
                bind_ok, bind_err = False, repr(e)
            check("WebView2 DOMEventHandler drop agganciato", bind_ok, bind_err)

            # 2. Attendi montaggio JS (zoom + __hmReceiveDrop)
            mounted = False
            for _ in range(40):
                st = win.evaluate_js(
                    "(() => { const f = document.getElementById('hm-frame'); "
                    "return !!(f && f.dataset.hmZoom === '1' && typeof window.__hmReceiveDrop === 'function'); })()"
                )
                if st:
                    mounted = True
                    break
                time.sleep(0.25)
            check("WebView2: zoom controller e __hmReceiveDrop montati", mounted)

            # 3. Simula ricezione drop con percorso reale -> verifica caricamento senza copie in Temp
            if mounted:
                win.evaluate_js(f"window.__hmReceiveDrop([{json.dumps(str(VIDEO))}])")
                loaded_path = None
                for _ in range(80):
                    for s in list(app.SESSIONS.values()):
                        if s.active and s.proxy is not None and s.editor is not None:
                            loaded_path = s.active.path
                            break
                    if loaded_path:
                        break
                    time.sleep(0.5)
                same = loaded_path is not None and Path(loaded_path).resolve() == VIDEO.resolve()
                no_temp = loaded_path is not None and "gradio" not in loaded_path.lower()
                check("drop percorso reale caricato in sessione senza copia Temp/gradio",
                      same and no_temp, str(loaded_path))
        finally:
            time.sleep(0.3)
            win.destroy()

    win.events.loaded += lambda: threading.Thread(target=run_checks, daemon=True).start()
    try:
        webview.start(gui="edgechromium")
    finally:
        for s in list(app.SESSIONS.values()):
            s.release()
        try:
            demo.close()
        except Exception:  # noqa: BLE001
            pass

    for _ in range(10):
        if not port_open(PORT):
            break
        time.sleep(0.5)
    check(f"porta {PORT} libera dopo chiusura finestra", not port_open(PORT))
    ok = sum(results)
    print(f"\n{ok}/{len(results)} controlli desktop WebView2 superati")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
