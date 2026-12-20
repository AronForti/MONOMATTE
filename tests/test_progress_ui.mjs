// Test headless CDP su Edge: verifica che durante il caricamento video appaia UNA SOLA
// barra di caricamento centrata dentro #hm-frame (mai su pannelli laterali/slider/tab)
// e che la card iniziale .hm-empty-state scompaia durante il caricamento.
import fs from "node:fs";

const CDP_PORT = parseInt(process.argv[2] || "9230", 10);
const APP_URL = process.argv[3] || "http://127.0.0.1:7888/";
const SHOT_OUT = process.argv[4] || "";
const VIDEO_PATH = process.argv[5] || "";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function getTargetWs() {
  for (let i = 0; i < 40; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`);
      const list = await res.json();
      const page = list.find((t) => t.type === "page" && t.webSocketDebuggerUrl);
      if (page) return page.webSocketDebuggerUrl;
    } catch {}
    await sleep(250);
  }
  throw new Error("CDP target non raggiungibile");
}

function connectCdp(wsUrl) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl);
    let seq = 0;
    const pending = new Map();
    const errors = [];
    ws.addEventListener("open", () =>
      resolve({
        errors,
        close: () => ws.close(),
        send: (method, params = {}) =>
          new Promise((res, rej) => {
            const id = ++seq;
            pending.set(id, { res, rej });
            ws.send(JSON.stringify({ id, method, params }));
          }),
      })
    );
    ws.addEventListener("error", reject);
    ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(ev.data.toString());
      if (msg.id && pending.has(msg.id)) {
        const { res, rej } = pending.get(msg.id);
        pending.delete(msg.id);
        if (msg.error) rej(new Error(msg.error.message));
        else res(msg.result);
      } else if (msg.method === "Runtime.exceptionThrown") {
        errors.push(msg.params?.exceptionDetails?.text || "JS exception");
      }
    });
  });
}

async function evalJs(cdp, expression) {
  const r = await cdp.send("Runtime.evaluate", {
    expression,
    returnByValue: true,
    awaitPromise: true,
  });
  if (r.exceptionDetails) {
    throw new Error(r.exceptionDetails.text || "JS evaluate error");
  }
  return r.result?.value;
}

async function main() {
  const wsUrl = await getTargetWs();
  const cdp = await connectCdp(wsUrl);
  const results = [];
  const check = (name, cond, detail = "") => {
    results.push(Boolean(cond));
    console.log(`[${cond ? "OK " : "KO "}] ${name} ${detail}`);
  };

  try {
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 1600,
      height: 960,
      deviceScaleFactor: 1,
      mobile: false,
    });
    await cdp.send("Page.navigate", { url: APP_URL });

    // 1. Attendi montaggio UI e __hmReceiveDrop
    let ready = false;
    for (let i = 0; i < 80; i++) {
      ready = await evalJs(
        cdp,
        `(() => {
          const f = document.getElementById('hm-frame');
          return !!(f && f.dataset.hmZoom === '1' && typeof window.__hmReceiveDrop === 'function');
        })()`
      );
      if (ready) break;
      await sleep(200);
    }
    check("UI montata con __hmReceiveDrop pronto", ready);
    if (!ready) return 1;

    // 2. Avvia caricamento video reale via __hmReceiveDrop
    await evalJs(cdp, `window.__hmReceiveDrop([${JSON.stringify(VIDEO_PATH)}]); true;`);

    let sawActive = false;
    let sawProgressBar = false;
    let shotTaken = false;
    let maxVisibleTrackers = 0;
    let outsideViewerCount = 0;
    let emptyHiddenWhileLoading = true;
    let maxCenterDx = 0;
    let maxCenterDy = 0;
    let lastProgressText = "";
    let loaded = false;

    const probeExpr = `(() => {
      const frame = document.getElementById('hm-frame');
      const preview = document.getElementById('hm-preview');
      const fRect = frame ? frame.getBoundingClientRect() : null;
      const trackers = Array.from(document.querySelectorAll('[data-testid="status-tracker"]'));
      const visible = [];
      for (const el of trackers) {
        if (el.classList.contains('hide')) continue;
        const st = getComputedStyle(el);
        const r = el.getBoundingClientRect();
        if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) < 0.05) continue;
        if (r.width < 2 || r.height < 2) continue;
        const inFrame = !!(frame && frame.contains(el));
        const inPreview = !!(preview && preview.contains(el));
        const lvl = el.querySelector('.progress-level');
        const lRect = lvl ? lvl.getBoundingClientRect() : r;
        const txt = (el.querySelector('.progress-level-inner')?.textContent || el.textContent || '').trim();
        const hasBar = !!el.querySelector('.progress-bar');
        visible.push({
          inViewer: inFrame || inPreview,
          parentId: el.closest('[id]')?.id || '',
          dx: fRect ? Math.abs((lRect.left + lRect.width / 2) - (fRect.left + fRect.width / 2)) : 999,
          dy: fRect ? Math.abs((lRect.top + lRect.height / 2) - (fRect.top + fRect.height / 2)) : 999,
          txt,
          hasBar,
        });
      }
      const empty = frame?.querySelector('.hm-empty-state');
      const emptyOp = empty ? parseFloat(getComputedStyle(empty).opacity) : 0;
      const img = frame?.querySelector('img');
      const hasImg = !!(img && img.naturalWidth > 0 && getComputedStyle(img).display !== 'none');
      return { visible, emptyOp, hasImg };
    })()`;

    for (let i = 0; i < 400; i++) {
      const snap = await evalJs(cdp, probeExpr);
      const vis = snap.visible || [];
      if (vis.length > 0) {
        sawActive = true;
        if (vis.length > maxVisibleTrackers) maxVisibleTrackers = vis.length;
        for (const v of vis) {
          if (!v.inViewer) outsideViewerCount++;
          if (v.hasBar) sawProgressBar = true;
          if (v.txt) lastProgressText = v.txt;
          if (v.dx > maxCenterDx) maxCenterDx = v.dx;
          if (v.dy > maxCenterDy) maxCenterDy = v.dy;
        }
        if (snap.emptyOp > 0.05) emptyHiddenWhileLoading = false;
        if (!shotTaken && SHOT_OUT && (vis.some((v) => v.hasBar && v.txt && !v.txt.includes("0.0%")) || i > 20)) {
          const shot = await cdp.send("Page.captureScreenshot", { format: "png" });
          fs.writeFileSync(SHOT_OUT, Buffer.from(shot.data, "base64"));
          shotTaken = true;
        }
      }
      if (snap.hasImg && vis.length === 0 && sawActive) {
        loaded = true;
        break;
      }
      await sleep(60);
    }

    check("barra di caricamento comparsa durante il caricamento", sawActive, `ultimo testo="${lastProgressText}"`);
    check("barra di avanzamento .progress-bar renderizzata", sawProgressBar);
    check("al massimo 1 status-tracker visibile in tutta la pagina", maxVisibleTrackers === 1, `max=${maxVisibleTrackers}`);
    check("nessuna barra comparsa fuori dalla preview video", outsideViewerCount === 0, `fuori=${outsideViewerCount}`);
    check("barra centrata dentro #hm-frame", maxCenterDx <= 20 && maxCenterDy <= 25, `dx=${maxCenterDx.toFixed(1)} dy=${maxCenterDy.toFixed(1)}`);
    check("card iniziale .hm-empty-state nascosta durante il caricamento", emptyHiddenWhileLoading);
    check("screenshot durante caricamento salvato", shotTaken && fs.existsSync(SHOT_OUT), SHOT_OUT);
    check("caricamento completato e tracker nascosto a fine operazione", loaded);
    check("nessuna eccezione JS runtime", cdp.errors.length === 0, cdp.errors.join("; "));
  } finally {
    cdp.close();
  }

  const passed = results.filter(Boolean).length;
  console.log(`\nTOTALE CDP progress UI: ${passed}/${results.length}`);
  return passed === results.length ? 0 : 1;
}

main()
  .then((code) => process.exit(code))
  .catch((err) => {
    console.error("ERRORE:", err);
    process.exit(1);
  });
