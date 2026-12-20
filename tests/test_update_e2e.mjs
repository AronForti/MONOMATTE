// Collaudo CDP dell'aggiornamento con l'app vera (lanciato da tests/test_update_e2e.py).
// Modo "before": la finestra di aggiornamento compare da sola con versioni e note, poi clic su
//                «Aggiorna e riavvia» e attesa del messaggio di download verificato.
// Modo "after":  dopo il riavvio l'app mostra la versione nuova nel badge e l'avviso «aggiornato a».
const CDP_PORT = parseInt(process.argv[2] || "9234", 10);
const APP_URL = process.argv[3] || "http://127.0.0.1:7894/";
const MODE = process.argv[4] || "before";
const OLD_VER = process.argv[5] || "";
const NEW_VER = process.argv[6] || "";
const NOTE_MARK = process.argv[7] || "";
const SHOT = process.argv[8] || "";

const sleep = ms => new Promise(r => setTimeout(r, ms));
const results = [];
const check = (name, cond, detail = "") => {
  results.push(Boolean(cond));
  console.log(`[${cond ? "OK " : "KO "}] ${name}${detail ? "  (" + detail + ")" : ""}`);
};

async function getTargetWs() {
  for (let i = 0; i < 60; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`)).json();
      const page = list.find(t => t.type === "page" && t.webSocketDebuggerUrl);
      if (page) return page.webSocketDebuggerUrl;
    } catch {}
    await sleep(250);
  }
  throw new Error("CDP non raggiungibile");
}

function connectCdp(wsUrl) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl);
    let seq = 0;
    const pending = new Map();
    ws.addEventListener("open", () => resolve({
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
      }
    });
  });
}

const STATE = `(() => {
  const m = document.getElementById('hm-update-modal');
  const vis = !!(m && !m.classList.contains('hide') && !m.hidden && getComputedStyle(m).display !== 'none');
  const t = id => (document.getElementById(id) || {}).innerText || '';
  const b = document.querySelector('#hm-update-btn button, button#hm-update-btn');
  const go = document.querySelector('#hm-update-go button, button#hm-update-go');
  const toasts = Array.from(document.querySelectorAll('[data-testid="toast-body"], .toast-body, .toast-wrap'))
    .map(x => x.innerText).join(' | ');
  return { vis, info: t('hm-update-info'), notes: t('hm-update-notes'), msg: t('hm-update-msg'),
           badge: b ? b.textContent.trim() : '', badgeVisible: !!(b && b.offsetParent),
           goEnabled: !!(go && !go.disabled), version: (document.querySelector('.hm-badge') || {}).textContent || '',
           toasts };
})()`;

async function evalJs(cdp, expression) {
  const r = await cdp.send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  return r.result?.value;
}

async function main() {
  const cdp = await connectCdp(await getTargetWs());
  await cdp.send("Page.enable");
  await cdp.send("Runtime.enable");
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1600, height: 960, deviceScaleFactor: 1, mobile: false });
  await cdp.send("Page.navigate", { url: APP_URL });

  if (MODE === "before") {
    let st = null;
    for (let i = 0; i < 120; i++) {
      st = await evalJs(cdp, STATE).catch(() => null);
      if (st && st.vis && st.notes) break;
      await sleep(250);
    }
    check("la finestra di aggiornamento si apre da sola all'avvio", st && st.vis);
    check(`intestazione con v${OLD_VER} -> v${NEW_VER}`, st && st.info.includes(`v${OLD_VER}`) && st.info.includes(`v${NEW_VER}`), st && st.info);
    check("note di rilascio della versione nuova", st && st.notes.includes(NOTE_MARK) && st.notes.includes(`v${NEW_VER}`), st && st.notes.slice(0, 160));
    check("pulsante in alto con la versione disponibile", st && st.badge.includes(`v${NEW_VER}`), st && st.badge);
    check("«Aggiorna e riavvia» attivo", st && st.goEnabled, st && st.msg);
    if (SHOT) {
      const shot = await cdp.send("Page.captureScreenshot", { format: "png" });
      (await import("node:fs")).writeFileSync(SHOT, Buffer.from(shot.data, "base64"));
    }
    await evalJs(cdp, "document.querySelector('#hm-update-go button, button#hm-update-go').click()");
    let msg = "";
    for (let i = 0; i < 160; i++) {
      const s = await evalJs(cdp, STATE).catch(() => null);
      if (s) msg = s.msg;
      if (msg.includes("scaricata e verificata") || msg.includes("❌")) break;
      await sleep(250);
    }
    check("download verificato e chiusura per l'installazione", msg.includes("scaricata e verificata"), msg);
  } else {
    let st = null;
    for (let i = 0; i < 120; i++) {
      st = await evalJs(cdp, STATE).catch(() => null);
      if (st && st.version && st.toasts.includes("aggiornato")) break;
      await sleep(250);
    }
    check(`dopo il riavvio l'app è la v${NEW_VER}`, st && st.version.trim() === `v${NEW_VER}`, st && st.version);
    check("avviso «MONOMATTE aggiornato a …» al primo avvio", st && st.toasts.includes(`aggiornato a v${NEW_VER}`), st && st.toasts);
    check("nessuna nuova proposta di aggiornamento", st && !st.vis && !st.badgeVisible);
  }
  cdp.close();
  process.exit(results.every(Boolean) ? 0 : 1);
}

main().catch(e => { console.error("errore:", e); process.exit(1); });
