// Test Edge headless CDP della finestra Impostazioni modelli di MONOMATTE:
// 1. Verifica pulsante ⚙ nell'header e modale chiusa all'avvio
// 2. Click su ⚙ -> apre modale centrata, verifica 5 modelli + campi NAS/HF + stato/pulsanti DOWNLOAD
// 3. Cattura screenshot reale della modale aperta
// 4. Chiude con Esc -> verifica chiusura
// 5. Riapre e chiude con ✕ -> verifica chiusura + zero errori JS
const CDP_PORT = parseInt(process.argv[2] || "9230", 10);
const APP_URL = process.argv[3] || "http://127.0.0.1:7889/";
const SHOT_OUT = process.argv[4] || "";
const SHOT_CLOSED_OUT = process.argv[5] || "";

async function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }

async function getTargetWs() {
  for (let i = 0; i < 40; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`);
      const list = await res.json();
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
    const netLog = [];
    ws.addEventListener("open", () => resolve({
      errors,
      netLog,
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
        if (msg.error) rej(new Error(msg.error.message));
        else res(msg.result);
      } else if (msg.method === "Runtime.exceptionThrown") {
        errors.push(msg.params?.exceptionDetails?.text || "JS exception");
      } else if (msg.method === "Runtime.consoleAPICalled" && msg.params?.type === "error") {
        errors.push((msg.params.args || []).map(a => a.value || a.description || "").join(" "));
      } else if (msg.method === "Network.responseReceived") {
        const u = msg.params?.response?.url || "";
        if (u.includes("gradio_api")) netLog.push(msg.params.response.status + " " + u);
      }
    });
  });
}

async function getModalState(cdp, btnPos = null) {
  const px = btnPos ? Math.round(btnPos.x) : 800;
  const py = btnPos ? Math.round(btnPos.y) : 480;
  const ev = await cdp.send("Runtime.evaluate", {
    returnByValue: true,
    expression: `(() => {
      const m = document.getElementById('hm-settings-modal');
      const elAtBtn = document.elementFromPoint(${px}, ${py});
      const elAtCenter = document.elementFromPoint(800, 480);
      const describe = (el) => el ? (el.tagName + (el.id ? '#' + el.id : '') + (typeof el.className === 'string' && el.className ? '.' + el.className.trim().split(/\\s+/).join('.') : '')) : null;
      if (!m) {
        return { exists: false, visible: false, blocking: false, elAtBtn: describe(elAtBtn), elAtCenter: describe(elAtCenter) };
      }
      const cs = getComputedStyle(m);
      const r = m.getBoundingClientRect();
      const painted = cs.display !== 'none' && cs.visibility !== 'hidden' && parseFloat(cs.opacity || '1') > 0 && r.width > 0 && r.height > 0;
      const blocking = painted && cs.pointerEvents !== 'none' && (m.contains(elAtCenter) || m.contains(elAtBtn));
      return {
        exists: true,
        className: m.className,
        hiddenAttr: m.hidden,
        inlineStyle: m.getAttribute('style'),
        display: cs.display,
        visibility: cs.visibility,
        opacity: cs.opacity,
        pointerEvents: cs.pointerEvents,
        backdropFilter: cs.backdropFilter,
        width: Math.round(r.width),
        height: Math.round(r.height),
        childCount: m.children.length,
        visible: painted,
        blocking,
        elAtBtn: describe(elAtBtn),
        elAtCenter: describe(elAtCenter),
        btnHitOk: !!document.querySelector('#hm-settings-btn')?.contains(elAtBtn),
      };
    })()`,
  });
  return ev.result?.value || { exists: false, visible: false, blocking: false };
}

async function isModalOpen(cdp) {
  const st = await getModalState(cdp);
  return !!st.visible && st.width > 200 && st.height > 200;
}

async function waitModalClosed(cdp, btnPos, timeoutMs = 2400) {
  const steps = Math.max(1, Math.ceil(timeoutMs / 120));
  let st = null;
  for (let i = 0; i < steps; i++) {
    await sleep(120);
    st = await getModalState(cdp, btnPos);
    if (!st.visible && !st.blocking && st.btnHitOk) return { closed: true, state: st };
  }
  return { closed: false, state: st };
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
    await cdp.send("Network.enable");
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 1600, height: 960, deviceScaleFactor: 1, mobile: false,
    });
    await cdp.send("Page.navigate", { url: APP_URL });

    // Attendi montaggio completo (JS idratato + header + pulsante ⚙)
    let btnPos = null;
    for (let i = 0; i < 60; i++) {
      const ev = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          const f = document.getElementById('hm-frame');
          const b = document.querySelector('#hm-settings-btn button, button#hm-settings-btn');
          if (!f || f.dataset.hmZoom !== '1' || !b) return null;
          const r = b.getBoundingClientRect();
          if (r.width < 10 || r.height < 10) return null;
          return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height, txt: (b.innerText || '').trim() };
        })()`,
      });
      if (ev.result?.value) { btnPos = ev.result.value; break; }
      await sleep(250);
    }
    await sleep(300);
    check("icona Impostazioni (⚙) presente e visibile nell'header",
          !!btnPos && btnPos.txt.includes("⚙"), JSON.stringify(btnPos));
    if (!btnPos) process.exit(1);

    const openInit = await isModalOpen(cdp);
    check("modale Impostazioni chiusa all'avvio", !openInit);

    // Click su ⚙ per aprire la modale
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: btnPos.x, y: btnPos.y, button: "left", clickCount: 1 });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: btnPos.x, y: btnPos.y, button: "left", clickCount: 1 });
    let opened = false;
    for (let i = 0; i < 30; i++) {
      await sleep(150);
      if (await isModalOpen(cdp)) { opened = true; break; }
    }
    if (!opened) {
      const dbg = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          const m = document.getElementById('hm-settings-modal');
          const elAt = document.elementFromPoint(${btnPos.x}, ${btnPos.y});
          return {
            modalExists: !!m,
            modalClass: m ? m.className : null,
            modalDisplay: m ? getComputedStyle(m).display : null,
            modalRect: m ? m.getBoundingClientRect().toJSON() : null,
            elAtBtn: elAt ? (elAt.tagName + '#' + elAt.id + '.' + elAt.className) : null,
          };
        })()`,
      });
      console.log("DEBUG_MODAL:", JSON.stringify(dbg.result?.value), "NET:", JSON.stringify(cdp.netLog), "JS_ERRS:", JSON.stringify(cdp.errors));
    }
    check("click su ⚙ apre la finestra modale Impostazioni", opened);
    if (!opened) process.exit(1);

    await sleep(250);
    const modalInfo = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const card = document.getElementById('hm-settings-card');
        const txt = card ? card.innerText : '';
        const ids = ['sam3', 'vitmatte', 'sdmatte', 'matanyone_e', 'matanyone2', 'vrmbg3'];
        const rows = ids.map(id => {
          const b = document.querySelector('#hm-dl-' + id + ' button, button#hm-dl-' + id);
          return { id, hasRow: !!document.getElementById('hm-mrow-' + id), btn: b ? (b.innerText || '').trim() : null, disabled: b ? !!b.disabled : null };
        });
        const hfInp = document.querySelector('#hm-hf-token input');
        const dirInp = document.querySelector('#hm-models-dir input, #hm-models-dir textarea');
        const r = card ? card.getBoundingClientRect() : { width: 0, height: 0 };
        return {
          cardW: Math.round(r.width), cardH: Math.round(r.height),
          hasTitle: txt.includes('IMPOSTAZIONI // MODELLI'),
          hfType: hfInp ? hfInp.type : null,
          dirVal: dirInp ? dirInp.value : '',
          rows,
        };
      })()`,
    });
    const mi = modalInfo.result?.value || {};
    const all5 = Array.isArray(mi.rows) && mi.rows.length === 6 && mi.rows.every(r => r.hasRow && r.btn);
    // un modello mancante qualsiasi (su questo PC possono essere tutti già scaricati)
    const vrmbgDl = mi.rows?.find(r => r.btn && r.btn.toUpperCase() !== "✓ PRONTO");
    check("modale mostra tutti e 6 i modelli, campo cartella NAS e campo password HF",
          mi.hasTitle && mi.hfType === "password" && !!mi.dirVal && all5 && mi.cardW >= 600,
          JSON.stringify({ cardW: mi.cardW, cardH: mi.cardH, hfType: mi.hfType, rows: mi.rows }));
    check("modello mancante espone pulsante DOWNLOAD attivo (se tutti pronti: nessun pulsante attivo)",
          vrmbgDl ? (vrmbgDl.btn.toUpperCase() === "DOWNLOAD" && vrmbgDl.disabled === false)
                  : mi.rows.every(r => r.disabled === true),
          JSON.stringify(vrmbgDl || "tutti pronti"));

    if (SHOT_OUT) {
      const shot = await cdp.send("Page.captureScreenshot", { format: "png" });
      const fs = await import("node:fs");
      fs.writeFileSync(SHOT_OUT, Buffer.from(shot.data, "base64"));
    }

    // Chiusura con Esc
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape" });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape" });
    const escRes = await waitModalClosed(cdp, btnPos);
    if (!escRes.closed) console.log("DEBUG_AFTER_ESC:", JSON.stringify(escRes.state));
    check("tasto Esc chiude la modale e rimuove overlay/blur", escRes.closed,
          escRes.closed ? "" : JSON.stringify(escRes.state));

    if (SHOT_CLOSED_OUT) {
      const shotClosed = await cdp.send("Page.captureScreenshot", { format: "png" });
      const fs = await import("node:fs");
      fs.writeFileSync(SHOT_CLOSED_OUT, Buffer.from(shotClosed.data, "base64"));
    }

    // Riapertura + chiusura con pulsante ✕ (solo se non bloccato)
    if (escRes.closed) {
      await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: btnPos.x, y: btnPos.y, button: "left", clickCount: 1 });
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: btnPos.x, y: btnPos.y, button: "left", clickCount: 1 });
      for (let i = 0; i < 20; i++) {
        await sleep(120);
        if (await isModalOpen(cdp)) break;
      }
      const closePos = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          const b = document.querySelector('#hm-settings-close button, button#hm-settings-close');
          if (!b) return null;
          const r = b.getBoundingClientRect();
          return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
        })()`,
      });
      if (closePos.result?.value) {
        const cp = closePos.result.value;
        await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: cp.x, y: cp.y, button: "left", clickCount: 1 });
        await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: cp.x, y: cp.y, button: "left", clickCount: 1 });
      }
      const btnRes = await waitModalClosed(cdp, btnPos);
      if (!btnRes.closed) console.log("DEBUG_AFTER_CLOSE_BTN:", JSON.stringify(btnRes.state));
      check("pulsante ✕ chiude la modale e rimuove overlay/blur", btnRes.closed,
            btnRes.closed ? "" : JSON.stringify(btnRes.state));

      // Riapertura + chiusura con click sul backdrop
      if (btnRes.closed) {
        await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: btnPos.x, y: btnPos.y, button: "left", clickCount: 1 });
        await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: btnPos.x, y: btnPos.y, button: "left", clickCount: 1 });
        let reopened = false;
        for (let i = 0; i < 20; i++) {
          await sleep(120);
          if (await isModalOpen(cdp)) { reopened = true; break; }
        }
        if (reopened) {
          await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: 16, y: 16, button: "left", clickCount: 1 });
          await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: 16, y: 16, button: "left", clickCount: 1 });
        }
        const bdRes = reopened ? await waitModalClosed(cdp, btnPos) : { closed: false, state: { reopened } };
        if (!bdRes.closed) console.log("DEBUG_AFTER_BACKDROP:", JSON.stringify(bdRes.state));
        check("click su backdrop chiude la modale e rimuove overlay/blur", bdRes.closed,
              bdRes.closed ? "" : JSON.stringify(bdRes.state));
      } else {
        check("click su backdrop chiude la modale e rimuove overlay/blur", false, "saltato perché modale bloccata dopo ✕");
      }
    } else {
      check("pulsante ✕ chiude la modale e rimuove overlay/blur", false, "saltato perché modale bloccata dopo Esc");
      check("click su backdrop chiude la modale e rimuove overlay/blur", false, "saltato perché modale bloccata dopo Esc");
    }
    check("zero eccezioni JS nella modale Impostazioni", cdp.errors.length === 0, cdp.errors.join(" | "));
  } finally {
    cdp.close();
  }
  const ok = results.filter(Boolean).length;
  console.log(`\n${ok}/${results.length} controlli modale CDP superati`);
  process.exit(ok === results.length ? 0 : 1);
}

main().catch(e => { console.error("ERRORE CDP SETTINGS:", e); process.exit(1); });
