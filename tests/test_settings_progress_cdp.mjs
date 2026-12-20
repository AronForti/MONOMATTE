// Test headless CDP su Edge: verifica che durante il download di un modello in Impostazioni
// la barra di avanzamento dentro #hm-settings-msg sia disposta su 2 righe espanse,
// senza barra di scorrimento verticale e senza sovrapposizione con il testo precedente.
import fs from "node:fs";

const CDP_PORT = parseInt(process.argv[2] || "9231", 10);
const APP_URL = process.argv[3] || "http://127.0.0.1:7891/";
const SHOT_FULL = process.argv[4] || "";
const SHOT_CROP = process.argv[5] || "";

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
      } else if (msg.method === "Runtime.consoleAPICalled" && msg.params?.type === "error") {
        errors.push((msg.params.args || []).map((a) => a.value || a.description || "").join(" "));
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

async function clickAt(cdp, pos) {
  await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: pos.x, y: pos.y, button: "left", clickCount: 1 });
  await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: pos.x, y: pos.y, button: "left", clickCount: 1 });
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

    let btnPos = null;
    for (let i = 0; i < 60; i++) {
      btnPos = await evalJs(
        cdp,
        `(() => {
          const f = document.getElementById('hm-frame');
          const b = document.querySelector('#hm-settings-btn button, button#hm-settings-btn');
          if (!f || f.dataset.hmZoom !== '1' || !b) return null;
          const r = b.getBoundingClientRect();
          if (r.width < 10 || r.height < 10) return null;
          return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
        })()`
      );
      if (btnPos) break;
      await sleep(250);
    }
    check("pulsante Impostazioni pronto", !!btnPos);
    if (!btnPos) process.exit(1);

    await clickAt(cdp, btnPos);
    let dlPos = null;
    for (let i = 0; i < 30; i++) {
      await sleep(150);
      dlPos = await evalJs(
        cdp,
        `(() => {
          const m = document.getElementById('hm-settings-modal');
          const b = document.querySelector('#hm-dl-matanyone_e button, button#hm-dl-matanyone_e');
          if (!m || getComputedStyle(m).display === 'none' || !b || b.disabled) return null;
          const r = b.getBoundingClientRect();
          if (r.width < 10 || r.height < 10) return null;
          return { x: r.left + r.width / 2, y: r.top + r.height / 2, txt: (b.innerText || '').trim() };
        })()`
      );
      if (dlPos) break;
    }
    check("modale aperta e pulsante DOWNLOAD MatAnyone-E attivo", !!dlPos, JSON.stringify(dlPos));
    if (!dlPos) process.exit(1);

    // Avvia il download finto lento su localhost
    await clickAt(cdp, dlPos);

    let activeSample = null;
    let loadingSample = null;
    for (let i = 0; i < 80; i++) {
      await sleep(100);
      const snap = await evalJs(
        cdp,
        `(() => {
          const msg = document.getElementById('hm-settings-msg');
          if (!msg) return null;
          const tr = msg.querySelector('[data-testid="status-tracker"]');
          if (!tr) return { hasTr: false, msgText: (msg.innerText || '').trim() };
          const trCs = getComputedStyle(tr);
          const hidden = tr.classList.contains('hide') || trCs.display === 'none' || parseFloat(trCs.opacity || '1') === 0;
          if (hidden) return { hasTr: true, hidden: true, msgText: (msg.innerText || '').trim() };
          const msgR = msg.getBoundingClientRect();
          const trR = tr.getBoundingClientRect();
          const lvl = tr.querySelector('.progress-level-inner');
          const bar = tr.querySelector('.progress-bar-wrap');
          const meta = tr.querySelector('.meta-text, .meta-text-center, .progress-text');
          const loading = tr.querySelector('.loading');
          const proseEls = Array.from(msg.querySelectorAll('.prose, .md, p')).filter(el => !tr.contains(el));
          const proseVisible = proseEls.some(el => {
            const cs = getComputedStyle(el);
            const r = el.getBoundingClientRect();
            return cs.display !== 'none' && cs.visibility !== 'hidden' && r.height > 1 && r.width > 1 && (el.innerText || '').trim().length > 0;
          });
          const rectObj = (el) => {
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height), top: Math.round(r.top), bottom: Math.round(r.bottom), left: Math.round(r.left), right: Math.round(r.right) };
          };
          return {
            hasTr: true,
            hidden: false,
            html: tr.outerHTML.slice(0, 700),
            msgScrollH: msg.scrollHeight,
            msgClientH: msg.clientHeight,
            msgOverflowY: getComputedStyle(msg).overflowY,
            trScrollH: tr.scrollHeight,
            trClientH: tr.clientHeight,
            trOverflowY: trCs.overflowY,
            trPosition: trCs.position,
            msgRect: rectObj(msg),
            trRect: rectObj(tr),
            lvlText: lvl ? (lvl.innerText || '').trim() : '',
            lvlRect: rectObj(lvl),
            barRect: rectObj(bar),
            metaText: meta ? (meta.innerText || '').trim() : '',
            metaRect: rectObj(meta),
            loadingText: loading ? (loading.innerText || '').trim() : '',
            proseVisible,
          };
        })()`
      );
      if (snap && snap.hasTr && !snap.hidden) {
        if (snap.barRect && snap.barRect.w > 100 && snap.lvlText.length > 0) {
          activeSample = snap;
          if (snap.lvlText.includes("%")) break;
        } else if (!loadingSample) {
          loadingSample = snap;
        }
      }
    }

    if (loadingSample) {
      console.log("LOADING_STATE:", JSON.stringify({
        msgH: loadingSample.msgRect?.h,
        trScrollH: loadingSample.trScrollH,
        trClientH: loadingSample.trClientH,
        loadingText: loadingSample.loadingText,
        metaText: loadingSample.metaText,
        proseVisible: loadingSample.proseVisible,
      }));
    }

    check("barra di avanzamento rilevata durante download in #hm-settings-msg", !!activeSample,
      activeSample ? JSON.stringify({
        lvlText: activeSample.lvlText,
        metaText: activeSample.metaText,
        msgRect: activeSample.msgRect,
        lvlRect: activeSample.lvlRect,
        barRect: activeSample.barRect,
        metaRect: activeSample.metaRect,
        msgScrollH: activeSample.msgScrollH,
        msgClientH: activeSample.msgClientH,
        trScrollH: activeSample.trScrollH,
        trClientH: activeSample.trClientH,
        msgOverflowY: activeSample.msgOverflowY,
        trOverflowY: activeSample.trOverflowY,
        trPosition: activeSample.trPosition,
        proseVisible: activeSample.proseVisible,
      }) : "nessun campione progress catturato");

    if (activeSample) {
      const noScrollbar =
        activeSample.msgScrollH <= activeSample.msgClientH + 1 &&
        activeSample.trScrollH <= activeSample.trClientH + 1;
      check("nessuna barra di scorrimento verticale su #hm-settings-msg / status-tracker", noScrollbar,
        `msg=${activeSample.msgScrollH}/${activeSample.msgClientH} tr=${activeSample.trScrollH}/${activeSample.trClientH}`);

      check("testo precedente nascosto durante il caricamento (zero sovrapposizioni)", !activeSample.proseVisible);

      const barWide = activeSample.barRect && activeSample.msgRect &&
        activeSample.barRect.w >= activeSample.msgRect.w - 30;
      check("barra di avanzamento espansa su tutta la larghezza del box", barWide,
        `barW=${activeSample.barRect?.w} msgW=${activeSample.msgRect?.w}`);

      const rowAligned = activeSample.lvlRect && activeSample.barRect &&
        activeSample.barRect.top >= activeSample.lvlRect.bottom - 1 &&
        activeSample.lvlRect.h <= 22;
      check("testo su 1 riga pulita sopra la barra di avanzamento", rowAligned,
        `lvlH=${activeSample.lvlRect?.h} lvlBottom=${activeSample.lvlRect?.bottom} barTop=${activeSample.barRect?.top}`);

      const metaNoOverlap = activeSample.metaRect && activeSample.barRect &&
        activeSample.metaRect.bottom <= activeSample.barRect.top + 1;
      check("timer (meta-text) allineato in alto a destra senza coprire la barra", metaNoOverlap,
        `meta=${JSON.stringify(activeSample.metaRect)} barTop=${activeSample.barRect?.top}`);

      if (SHOT_FULL) {
        const shot = await cdp.send("Page.captureScreenshot", { format: "png" });
        fs.writeFileSync(SHOT_FULL, Buffer.from(shot.data, "base64"));
      }
      if (SHOT_CROP && activeSample.msgRect) {
        const pad = 16;
        const r = activeSample.msgRect;
        const clip = {
          x: Math.max(0, r.left - pad),
          y: Math.max(0, r.top - pad),
          width: r.w + pad * 2,
          height: r.h + pad * 2,
          scale: 1,
        };
        const crop = await cdp.send("Page.captureScreenshot", { format: "png", clip });
        fs.writeFileSync(SHOT_CROP, Buffer.from(crop.data, "base64"));
      }
    }

    // Attendi fine download e verifica che il testo finale torni visibile e status-tracker si nasconda
    let finalState = null;
    for (let i = 0; i < 80; i++) {
      await sleep(200);
      finalState = await evalJs(
        cdp,
        `(() => {
          const msg = document.getElementById('hm-settings-msg');
          if (!msg) return null;
          const tr = msg.querySelector('[data-testid="status-tracker"]');
          const trHidden = !tr || tr.classList.contains('hide') || getComputedStyle(tr).display === 'none';
          const txt = (msg.innerText || '').trim();
          if (trHidden && txt.includes('MatAnyone-E') && txt.includes('scaricato')) {
            return { trHidden, txt, msgScrollH: msg.scrollHeight, msgClientH: msg.clientHeight };
          }
          return null;
        })()`
      );
      if (finalState) break;
    }
    check("a fine download il messaggio finale riappare senza barra attiva", !!finalState,
      JSON.stringify(finalState));

    check("zero errori JS/console", cdp.errors.length === 0, cdp.errors.join(" | "));
  } finally {
    cdp.close();
  }
  const ok = results.filter(Boolean).length;
  console.log(`\n${ok}/${results.length} controlli progress modale Impostazioni superati`);
  process.exit(ok === results.length ? 0 : 1);
}

main().catch((e) => {
  console.error("ERRORE CDP SETTINGS PROGRESS:", e);
  process.exit(1);
});
