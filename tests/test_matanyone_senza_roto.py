"""Collaudo: con MatAnyone-E «Esporta Alpha rifinito» si sblocca con la sola maschera, senza Roto SAM; con ViTMatte no.
Funzioni dell'app con export veri, poi la pagina vera in Edge headless (CDP). Usa cartelle temporanee proprie:
si può lanciare anche con MONOMATTE aperto.
Uso: .venv\\Scripts\\python.exe tests\\test_matanyone_senza_roto.py
"""
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
OUT = ROOT / "tests" / "out" / "matanyone_senza_roto"
os.environ["MONOMATTE_NO_BROWSER"] = "1"
from monomatte.config import CFG  # noqa: E402

CFG["work_dir"] = str(OUT / "temp")        # mai la temp dell'app: start_server la svuota
CFG["output_dir"] = str(OUT / "output")

import gradio as gr  # noqa: E402
import numpy as np  # noqa: E402

import app  # noqa: E402
from check_refine_avanzate import find_browser  # noqa: E402
from monomatte.video_io import FrameReader, count_frames, probe  # noqa: E402
from test_app_flow import make_short_clip  # noqa: E402

VIDEO = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
P = lambda *a, **k: None  # noqa: E731
FRAMES = 16
# ponte stdin/stdout <-> WebSocket CDP: una riga JSON per messaggio
RELAY = """const ws = new WebSocket(process.argv[1]);
ws.onmessage = (e) => process.stdout.write(e.data + "\\n");
ws.onopen = () => require("readline").createInterface({ input: process.stdin }).on("line", (l) => ws.send(l))
  .on("close", () => process.exit(0));"""
results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name} {detail}", flush=True)


def run_all(gen):
    last = None
    for x in gen:
        last = x
    return last


def frames_of(path) -> np.ndarray:
    with FrameReader(probe(path)) as rd:
        return np.stack([rd.read()[..., 0].copy() for _ in range(FRAMES)])


def on(engine, sid) -> bool:
    return app.ui_refine_btn(engine, sid)["interactive"]


def refine(engine, sid, out):
    run_all(app.ui_run_refine(engine, "native", 10, 3, 3, sid, stabilize=2, out_dir=str(out), progress=P))
    return Path(app.SESSIONS[sid].active.refine_path)


def test_funzioni(clip: Path):
    check("nessuna clip: bloccato con entrambi i motori", not on("matanyone_e", None) and not on("vitmatte", None))
    sid = app.ui_load(str(clip), "person", 0.5, None, progress=P)[0]
    it = app.SESSIONS[sid].active
    check("maschera senza Roto SAM: MatAnyone-E sbloccato, ViTMatte bloccato",
          it.sam_path is None and on("matanyone_e", sid) and not on("vitmatte", sid))
    try:
        refine("vitmatte", sid, OUT / "vit")
        check("ViTMatte senza Roto SAM: errore chiaro", False)
    except gr.Error as e:
        check("ViTMatte senza Roto SAM: errore chiaro", "Roto SAM" in str(e), str(e))
    app.ui_reset(sid)
    empty = not on("matanyone_e", sid)
    app.ui_undo(sid)
    check("Cancella tutto blocca, Annulla sblocca", empty and on("matanyone_e", sid))

    a = refine("matanyone_e", sid, OUT / "senza")
    check("MatAnyone-E esporta senza Roto SAM", count_frames(a) == FRAMES and it.sam_path is None and
          not list(OUT.rglob("*_sam*.mov")), f"{a.name} | {it.detail}")
    run_all(app.ui_track_sam(sid, progress=P))
    check("dopo Traccia Roto SAM: sbloccato anche ViTMatte", on("vitmatte", sid) and on("matanyone_e", sid))
    b = refine("matanyone_e", sid, OUT / "con")
    d = np.abs(frames_of(a).astype(int) - frames_of(b).astype(int))
    check("MatAnyone-E: stesso matte con e senza Roto SAM", d.max() <= 2 and frames_of(a).max() > 200,
          f"diff max={d.max()} media={d.mean():.5f}")
    c = refine("vitmatte", sid, OUT / "vit")
    check("ViTMatte dalla Roto SAM: invariato", count_frames(c) == FRAMES and "da Roto SAM" in it.detail, it.detail)
    app.ui_clear_queue(sid)


class Page:
    def __init__(self, port):
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for _ in range(60):
            try:
                tabs = json.load(op.open(f"http://127.0.0.1:{port}/json/list", timeout=3))
                url = next(t["webSocketDebuggerUrl"] for t in tabs if t["type"] == "page")
                break
            except (OSError, StopIteration):
                time.sleep(0.5)
        self.n = 0
        self.node = subprocess.Popen(["node", "-e", RELAY, url], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True, encoding="utf-8")

    def send(self, method, **params):
        self.n += 1
        self.node.stdin.write(json.dumps({"id": self.n, "method": method, "params": params}) + "\n")
        self.node.stdin.flush()
        while True:
            m = json.loads(self.node.stdout.readline())
            if m.get("id") == self.n:
                return m.get("result", {})

    def js(self, body):
        r = self.send("Runtime.evaluate", expression=f"(() => {{ {body} }})()", returnByValue=True)
        if "exceptionDetails" in r:
            raise RuntimeError(r["exceptionDetails"])
        return r["result"].get("value")

    def wait(self, body, timeout=20.0) -> bool:
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.js(body):
                return True
            time.sleep(0.25)
        return False

    def button(self, enabled, timeout=20.0) -> bool:
        """Il pulsante arriva nello stato atteso e ci resta."""
        q = ("const e = document.getElementById('hm-run-btn'); const b = e.matches('button') ? e : "
             f"e.querySelector('button'); return b.disabled === {'false' if enabled else 'true'};")
        if not self.wait(q, timeout):
            return False
        time.sleep(1.5)
        return self.js(q)

    def click(self, eid):
        self.js(f"const e = document.getElementById('{eid}'); (e.matches('button') ? e : e.querySelector('button'))"
                ".click(); return true;")

    def engine(self, prefix):
        self.js("const i = document.querySelector(\"#hm-sec-refine input[aria-label='Motore']\");"
                "i.blur(); i.focus(); i.click(); return true;")
        opt = ("[...document.querySelectorAll(\"[role='option']\")].find(e => "
               f"e.textContent.replace('✓', '').trim().startsWith('{prefix}'))")
        if not self.wait(f"return !!{opt};", 5):
            raise RuntimeError(f"motore {prefix} non trovato")
        self.js(f"{opt}.dispatchEvent(new MouseEvent('mousedown', {{bubbles: true, cancelable: true}})); return true;")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_pagina(clip: Path):
    demo, url = app.start_server(free_port(), inbrowser=False, prevent_thread_lock=True)
    cdp = free_port()
    edge = subprocess.Popen([str(find_browser()), "--headless=new", "--disable-gpu", "--window-size=1600,960",
                             f"--remote-debugging-port={cdp}", f"--user-data-dir={OUT / 'edge'}", url],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        pg = Page(cdp)
        ok = pg.wait("return typeof window.__hmReceiveDrop === 'function' && !!document.getElementById('hm-run-btn');", 60)
        time.sleep(2)
        check("pagina: caricata, Alpha rifinito bloccato", ok and pg.button(False))
        pg.js(f"window.__hmReceiveDrop({json.dumps([str(clip)])}); return true;")
        ok = pg.wait("return !document.getElementById('hm-sec-refine').classList.contains('hm-locked');", 120)
        check("pagina: clip aperta con ViTMatte, bloccato", ok and pg.button(False))
        pg.engine("MatAnyone")
        check("pagina: scelgo MatAnyone-E, si sblocca", pg.button(True))
        pg.click("hm-reset-btn")
        check("pagina: Cancella tutto, si blocca", pg.button(False))
        pg.click("hm-undo-btn")
        check("pagina: Annulla, si sblocca", pg.button(True))
        pg.engine("ViTMatte")
        check("pagina: torno a ViTMatte, si blocca", pg.button(False))
        pg.engine("MatAnyone")
        check("pagina: di nuovo MatAnyone-E", pg.button(True))
        page_s = next(x for x in app.SESSIONS.values() if x.active)      # l'altra sessione è già vuota
        before = page_s.active_id
        pg.js(f"window.__hmReceiveDrop({json.dumps([str(clip)])}); return true;")
        t0 = time.time()
        while time.time() - t0 < 120 and (page_s.active_id in (before, None) or page_s.editor is None):
            time.sleep(0.25)
        time.sleep(3)
        check("pagina: apro una clip con MatAnyone-E già scelto, si sblocca",
              page_s.active_id not in (before, None) and pg.button(True, 60), f"{before} -> {page_s.active_id}")
        pg.click("hm-run-btn")
        dst = clip.with_name(clip.stem + "_mask.mov")
        t0 = time.time()
        while time.time() - t0 < 240 and not any(x.active and x.active.refine_path for x in app.SESSIONS.values()):
            time.sleep(0.5)
        check("pagina: export completo, nessun _sam.mov", dst.is_file() and count_frames(dst) == FRAMES and
              not list(clip.parent.glob("*_sam*")), dst.name)
        check("pagina: dopo l'export resta sbloccato", pg.button(True))
        shot = pg.send("Page.captureScreenshot", format="png")
        (OUT / "pagina.png").write_bytes(base64.b64decode(shot["data"]))
    finally:
        subprocess.run(["taskkill", "/PID", str(edge.pid), "/T", "/F"], capture_output=True)
        app.stop_server(demo)


def main() -> int:
    shutil.rmtree(OUT, ignore_errors=True)
    (OUT / "in").mkdir(parents=True)
    for k in ("work_dir", "output_dir"):
        Path(CFG[k]).mkdir(parents=True)
    clips = [OUT / "in" / n for n in ("funzioni.mp4", "pagina.mp4")]
    for c in clips:
        make_short_clip(VIDEO, c, frames=FRAMES)
    test_funzioni(clips[0])
    test_pagina(clips[1])
    print(f"\n{sum(results)}/{len(results)} controlli superati")
    return 0 if all(results) else 1


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
