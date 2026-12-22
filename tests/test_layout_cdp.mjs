// Test headless CDP del layout fisso: carica un video, poi a 3 dimensioni finestra verifica che
// transport + slider siano interamente visibili, che non ci sia scroll di pagina, che la sidebar
// abbia larghezza costante e arrivi in fondo (pannello 05 // Log) e che cresca solo il viewer.
const CDP_PORT = parseInt(process.argv[2] || "9230", 10);
const APP_URL = process.argv[3] || "http://127.0.0.1:7888/";
const SHOT_DIR = process.argv[4] || "";
const VIDEO_PATH = process.argv[5] || "";

const sleep = ms => new Promise(r => setTimeout(r, ms));

async function getTargetWs() {
  for (let i = 0; i < 40; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`)).json();
      const page = list.find(t => t.type === "page" && t.webSocketDebuggerUrl);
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
    ws.addEventListener("open", () => resolve({
      errors,
      close: () => ws.close(),
      send: (method, params = {}) => new Promise((res, rej) => {
        const id = ++seq;
        pending.set(id, { res, rej });
        ws.send(JSON.stringify({ id, method, params }));
      }),
    }));
    ws.addEventListener("error", reject);
    ws.addEventListener("message", ev => {
      const msg = JSON.parse(ev.data.toString());
      if (msg.id && pending.has(msg.id)) {
        const { res, rej } = pending.get(msg.id);
        pending.delete(msg.id);
        if (msg.error) rej(new Error(msg.error.message)); else res(msg.result);
      } else if (msg.method === "Runtime.exceptionThrown") {
        errors.push(msg.params?.exceptionDetails?.exception?.description || msg.params?.exceptionDetails?.text || "JS exception");
      }
    });
  });
}

const MEASURE = `(() => {
  const r = id => { const el = document.getElementById(id); if (!el) return null;
    const b = el.getBoundingClientRect(); return { t: Math.round(b.top), b: Math.round(b.bottom), l: Math.round(b.left), r: Math.round(b.right), w: Math.round(b.width), h: Math.round(b.height) }; };
  const img = document.querySelector('#hm-frame img');
  const ib = img ? img.getBoundingClientRect() : null;
  const logRows = document.querySelectorAll('#hm-log .hm-log-row').length;
  return {
    vw: window.innerWidth, vh: window.innerHeight,
    docH: document.documentElement.scrollHeight, docW: document.documentElement.scrollWidth,
    ws: r('hm-workspace'), side: r('hm-sidebar'), main: r('hm-main'), stage: r('hm-viewer-stage'),
    frame: r('hm-frame'), timeline: r('hm-timeline-box'), transport: r('hm-transport-bar'), slider: r('hm-frame-slider'), log: r('hm-sec-log'),
    kfIcons: ['prev-kf', 'next-kf'].map(a => {
      const b = document.querySelector('#hm-transport-bar .hm-tbtn[data-act="' + a + '"]');
      return { act: a, hasSvg: !!(b && b.querySelector('svg')), text: b ? (b.textContent || '').trim() : '' };
    }),
    exportCard: r('hm-sec-export'),
    img: ib ? { t: Math.round(ib.top), b: Math.round(ib.bottom), h: Math.round(ib.height) } : null,
    logRows,
    over: Array.from(document.querySelectorAll('body *')).filter(el => {
      const b = el.getBoundingClientRect(); const cs = getComputedStyle(el);
      return b.height > 0 && b.bottom > window.innerHeight + 0.5 && cs.position !== 'fixed' && !el.closest('#hm-sidebar, #hm-viewer-stage, .hm-log-list');
    }).slice(0, 6).map(el => (el.tagName + '#' + el.id + '.' + String(el.className).slice(0, 40) + '@' + Math.round(el.getBoundingClientRect().bottom))),
    sideScroll: (() => { const s = document.getElementById('hm-sidebar'); return s ? s.scrollHeight - s.clientHeight : -1; })(),
  };
})()`;

async function main() {
  const cdp = await connectCdp(await getTargetWs());
  const results = [];
  const check = (name, cond, detail = "") => {
    results.push(Boolean(cond));
    console.log(`[${cond ? "OK " : "KO "}] ${name} ${detail}`);
  };
  const fs = await import("node:fs");
  const path = await import("node:path");
  try {
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1600, height: 960, deviceScaleFactor: 1, mobile: false });
    await cdp.send("Page.navigate", { url: APP_URL });
    let ready = false;
    for (let i = 0; i < 80; i++) {
      const ev = await cdp.send("Runtime.evaluate", { returnByValue: true,
        expression: "typeof window.__hmReceiveDrop === 'function' && !!document.getElementById('hm-sec-log')" });
      if (ev.result?.value) { ready = true; break; }
      await sleep(250);
    }
    check("UI montata con pannello 05 // Log", ready);
    if (!ready) process.exit(1);

    await sleep(2000);
    let loaded = false;
    for (let i = 0; i < 120; i++) {
      if (i % 30 === 0) await cdp.send("Runtime.evaluate", { returnByValue: true,
        expression: `window.__hmReceiveDrop([${JSON.stringify(VIDEO_PATH)}])` });
      await sleep(500);
      const ev = await cdp.send("Runtime.evaluate", { returnByValue: true,
        expression: "(() => { const img = document.querySelector('#hm-frame img'); return !!(img && img.complete && img.naturalWidth >= 100); })()" });
      if (ev.result?.value) { loaded = true; break; }
    }
    check("video caricato nel viewer", loaded);
    // attesa tick del timer log (1 s)
    await sleep(2500);

    const sizes = [[1946, 1061], [1600, 960], [1280, 720]];
    let sideW = null, prevStageH = null, prevStageW = null;
    for (const [w, h] of sizes) {
      await cdp.send("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: 1, mobile: false });
      await sleep(900);
      const m = (await cdp.send("Runtime.evaluate", { returnByValue: true, expression: MEASURE })).result?.value || {};
      const tag = `${w}x${h}`;
      console.log(`    ${tag}: ${JSON.stringify(m)}`);
      check(`${tag} nessuno scroll verticale di pagina`, m.docH <= m.vh + 1, `docH=${m.docH} vh=${m.vh}`);
      check(`${tag} slider frame interamente visibile`, m.slider && m.slider.b <= m.vh && m.slider.t >= 0, JSON.stringify(m.slider));
      check(`${tag} transport centrato nella riga alta del riquadro timeline`,
        m.timeline && m.transport && m.slider &&
        m.transport.t >= m.timeline.t && m.transport.b <= m.slider.b &&
        m.transport.l >= m.timeline.l && m.transport.r <= m.timeline.r,
        `timeline=${JSON.stringify(m.timeline)} slider=${JSON.stringify(m.slider)} transport=${JSON.stringify(m.transport)}`);
      check(`${tag} tasti keyframe con icona chiave (senza testo KF)`,
        Array.isArray(m.kfIcons) && m.kfIcons.length === 2 && m.kfIcons.every(k => k.hasSvg && !/KF/i.test(k.text)),
        JSON.stringify(m.kfIcons));
      check(`${tag} viewer non sovrapposto alla timeline`, m.frame && m.timeline && m.frame.b <= m.timeline.t, `frame.b=${m.frame?.b} timeline.t=${m.timeline?.t}`);
      check(`${tag} immagine contenuta nel viewer`, !m.img || (m.img.b <= m.frame.b + 1 && m.img.t >= m.frame.t - 1), JSON.stringify(m.img));
      check(`${tag} sidebar alta quanto il workspace`, m.side && Math.abs(m.side.b - m.ws.b) <= 2 && Math.abs(m.side.t - m.ws.t) <= 2,
            `side=${JSON.stringify(m.side)} ws=${JSON.stringify(m.ws)}`);
      check(`${tag} pannello Log arriva in fondo alla sidebar`, m.log && m.log.b >= m.side.b - 3 && m.log.h >= 100, JSON.stringify(m.log));
      check(`${tag} log con righe`, m.logRows > 0, `righe=${m.logRows}`);
      if (sideW === null) sideW = m.side.w;
      check(`${tag} sidebar a larghezza costante`, m.side.w === sideW, `w=${m.side.w} ref=${sideW}`);
      if (prevStageH !== null) check(`${tag} il viewer si riduce con la finestra`, m.stage.h < prevStageH && m.stage.w < prevStageW,
        `h ${prevStageH}->${m.stage.h} w ${prevStageW}->${m.stage.w}`);
      prevStageH = m.stage.h; prevStageW = m.stage.w;
      if (SHOT_DIR) {
        const shot = await cdp.send("Page.captureScreenshot", { format: "png" });
        fs.writeFileSync(path.join(SHOT_DIR, `layout_${tag}.png`), Buffer.from(shot.data, "base64"));
      }
    }
    check("nessuna eccezione JS", cdp.errors.length === 0, cdp.errors.slice(0, 3).join(" | "));
  } finally {
    cdp.close();
  }
  const ok = results.filter(Boolean).length;
  console.log(`RISULTATO: ${ok}/${results.length} OK`);
  process.exit(ok === results.length ? 0 : 1);
}

main().catch(e => { console.error(e); process.exit(1); });
