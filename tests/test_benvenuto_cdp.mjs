// Edge headless (CDP): finestra della prima apertura «Scegli i modelli» con la cartella modelli vuota.
// Uso: node tests/test_benvenuto_cdp.mjs <porta CDP> <url app> <screenshot.png>
import { writeFileSync } from "node:fs";

const CDP_PORT = parseInt(process.argv[2] || "9238", 10);
const APP_URL = process.argv[3] || "http://127.0.0.1:7898/";
const SHOT = process.argv[4] || "";

const sleep = ms => new Promise(r => setTimeout(r, ms));

async function targetWs() {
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

function connect(url) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(url);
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
        msg.error ? rej(new Error(msg.error.message)) : res(msg.result);
      } else if (msg.method === "Runtime.exceptionThrown") {
        errors.push(msg.params?.exceptionDetails?.exception?.description || msg.params?.exceptionDetails?.text || "eccezione JS");
      } else if (msg.method === "Runtime.consoleAPICalled" && msg.params?.type === "error") {
        errors.push((msg.params.args || []).map(a => a.value || a.description || "").join(" "));
      }
    });
  });
}

async function evaluate(cdp, expr) {
  const r = await cdp.send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true });
  return r.result?.value;
}

const STATE = `(() => {
  const m = document.getElementById('hm-welcome-modal');
  if (!m) return { exists: false, visible: false };
  const cs = getComputedStyle(m);
  const card = document.getElementById('hm-welcome-card');
  const r = card ? card.getBoundingClientRect() : { left: 0, top: 0, width: 0, height: 0 };
  const boxes = [...document.querySelectorAll('#hm-welcome-models input[type=checkbox]')];
  const labels = boxes.map(b => (b.closest('label')?.innerText || '').trim());
  const info = document.querySelector('.hm-welcome-info')?.innerText || '';
  const msg = document.getElementById('hm-welcome-msg')?.innerText || '';
  return {
    exists: true,
    visible: cs.display !== 'none' && !m.classList.contains('hide') && !m.hidden && r.width > 200,
    centered: Math.abs((r.left + r.width / 2) - innerWidth / 2) < 40,
    fits: r.top >= 0 && r.top + r.height <= innerHeight + 1,
    labels, checked: boxes.map(b => b.checked), info, msg,
    gear: document.querySelector('#hm-settings-btn')?.className || '',
  };
})()`;

async function waitFor(cdp, pred, ms = 30000) {
  const t0 = Date.now();
  let st = null;
  while (Date.now() - t0 < ms) {
    st = await evaluate(cdp, STATE);
    if (st && pred(st)) return st;
    await sleep(200);
  }
  return st;
}

async function clickSel(cdp, sel) {
  return evaluate(cdp, `(() => { const b = document.querySelector(${JSON.stringify(sel)}); if (!b) return false; b.click(); return true; })()`);
}

async function main() {
  const cdp = await connect(await targetWs());
  let ok = 0, ko = 0;
  const check = (name, cond, detail = "") => {
    cond ? ok++ : ko++;
    console.log(`[${cond ? "OK " : "KO "}] ${name}${detail ? "  (" + detail + ")" : ""}`);
  };
  try {
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1600, height: 960, deviceScaleFactor: 1, mobile: false });
    await cdp.send("Page.navigate", { url: APP_URL });

    let st = await waitFor(cdp, s => s.visible && s.labels.length === 3 && s.info.includes("DA SCARICARE"), 60000);
    check("all'apertura compare «Scegli i modelli», centrata e intera nella finestra",
          st?.visible && st.centered && st.fits, JSON.stringify({ centered: st?.centered, fits: st?.fits }));
    check("3 modelli, SAM 3 e ViTMatte spuntati, MatAnyone-E no",
          st?.labels.length === 3 && st.labels[0].startsWith("SAM 3") && st.labels[1].startsWith("ViTMatte")
          && st.labels[2].startsWith("MatAnyone-E") && JSON.stringify(st.checked) === "[true,true,false]",
          (st?.labels || []).map(l => l.slice(0, 40)).join(" | "));
    check("⚙ evidenziato finché manca SAM 3", (st?.gear || "").includes("hm-needs-sam"));
    const info0 = st?.info || "";
    if (SHOT) {
      await sleep(400);
      const png = await cdp.send("Page.captureScreenshot", { format: "png" });
      writeFileSync(SHOT, Buffer.from(png.data, "base64"));
    }

    // spunta MatAnyone-E: il totale cambia
    await clickSel(cdp, "#hm-welcome-models label:nth-of-type(3) input");
    st = await waitFor(cdp, s => s.checked[2] === true && s.info !== info0, 8000);
    check("spuntando MatAnyone-E il totale da scaricare si aggiorna", st?.checked[2] === true && st.info !== info0,
          `${info0.split("\n")[0]} -> ${(st?.info || "").split("\n")[0]}`);

    // tutto tolto: «Scarica» avvisa senza scaricare
    for (let i = 0; i < 3; i++) {
      const cur = await evaluate(cdp, STATE);
      if (cur.checked[i]) await clickSel(cdp, `#hm-welcome-models label:nth-of-type(${i + 1}) input`);
      await sleep(250);
    }
    await clickSel(cdp, "#hm-welcome-go button, button#hm-welcome-go");
    st = await waitFor(cdp, s => s.msg.includes("Spunta almeno"), 10000);
    check("«Scarica» senza modelli scelti: avviso, finestra aperta", st?.visible && st.msg.includes("Spunta almeno"), st?.msg);

    // Esc chiude
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
    st = await waitFor(cdp, s => !s.visible, 8000);
    check("Esc chiude la finestra (Più tardi)", st && !st.visible);

    // ricaricata la pagina torna (SAM 3 manca ancora); clic sullo sfondo la chiude
    await cdp.send("Page.reload", {});
    st = await waitFor(cdp, s => s.visible && s.labels.length === 3, 60000);
    check("ricaricando la pagina la finestra torna finché manca SAM 3", st?.visible);
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: 20, y: 20, button: "left", clickCount: 1 });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: 20, y: 20, button: "left", clickCount: 1 });
    st = await waitFor(cdp, s => !s.visible, 8000);
    check("clic sullo sfondo chiude la finestra", st && !st.visible);
    await sleep(500);
    const errs = cdp.errors.filter(e => e && !/favicon/i.test(e));
    check("nessun errore JavaScript", errs.length === 0, errs.slice(0, 3).join(" | "));
  } finally {
    cdp.close();
  }
  console.log(`${ok}/${ok + ko} controlli pagina`);
  process.exit(ko === 0 ? 0 : 1);
}

main().catch(e => { console.error(e); process.exit(2); });
