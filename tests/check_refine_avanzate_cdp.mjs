// Controllo Edge headless CDP su 03 // REFINE -> Avanzate -> Anti-flicker (#hm-stab)
import fs from "node:fs";

const CDP_PORT = parseInt(process.argv[2] || "9235", 10);
const APP_URL = process.argv[3] || "http://127.0.0.1:7887/";
const SHOT_OPEN = process.argv[4] || "";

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
    throw new Error(r.exceptionDetails.text || "eval error");
  }
  return r.result?.value;
}

const results = [];
function check(name, cond, detail = "") {
  results.push(Boolean(cond));
  console.log(`[${cond ? "OK " : "KO "}] ${name} ${detail}`);
}

const wsUrl = await getTargetWs();
const cdp = await connectCdp(wsUrl);
try {
  await cdp.send("Page.enable");
  await cdp.send("Runtime.enable");
  await cdp.send("Emulation.setFocusEmulationEnabled", { enabled: true });
  await cdp.send("Emulation.setDeviceMetricsOverride", {
    width: 1600,
    height: 960,
    deviceScaleFactor: 1,
    mobile: false,
  });
  await cdp.send("Page.navigate", { url: APP_URL });

  let ready = false;
  for (let i = 0; i < 60; i++) {
    ready = await evalJs(cdp, `Boolean(document.getElementById("hm-sec-refine"))`);
    if (ready) break;
    await sleep(300);
  }
  check("DOM: #hm-sec-refine presente", ready);
  if (!ready) process.exit(1);
  await sleep(600);

  const initial = await evalJs(cdp, `(() => {
    const refine = document.getElementById("hm-sec-refine");
    const stab = document.getElementById("hm-stab");
    const btn = [...refine.querySelectorAll("button")].find((b) => (b.textContent || "").trim().startsWith("Avanzate"));
    const acc = btn ? btn.closest(".accordion") || btn.parentElement : null;
    const stabRect = stab ? stab.getBoundingClientRect() : null;
    const inAcc = acc && stab ? acc.contains(stab) : false;
    return {
      foundBtn: Boolean(btn),
      foundAcc: Boolean(acc),
      stabExistsClosed: Boolean(stab),
      inAcc,
      stabH: stabRect ? Math.round(stabRect.height) : 0,
      locked: refine.classList.contains("hm-locked"),
      buttons: [...refine.querySelectorAll("button")].map((b) => (b.textContent || "").trim().slice(0, 30)),
    };
  })()`);
  check("Stato iniziale: Avanzate chiuso (#hm-stab non visibile)",
    initial.foundBtn && (!initial.stabExistsClosed || (initial.inAcc && initial.stabH === 0)),
    JSON.stringify(initial));

  // Apri l'accordion Avanzate (via click DOM per ispezionare il layout anche a video non caricato)
  await evalJs(cdp, `(() => {
    const refine = document.getElementById("hm-sec-refine");
    const btn = [...refine.querySelectorAll("button")].find((b) => (b.textContent || "").trim().startsWith("Avanzate"));
    btn.click();
    return true;
  })()`);
  let openedReady = false;
  for (let i = 0; i < 30; i++) {
    openedReady = await evalJs(cdp, `(() => {
      const stab = document.getElementById("hm-stab");
      return Boolean(stab && stab.getBoundingClientRect().height > 0);
    })()`);
    if (openedReady) break;
    await sleep(200);
  }
  await sleep(350);

  const accCheck = await evalJs(cdp, `(() => {
    const refine = document.getElementById("hm-sec-refine");
    const stab = document.getElementById("hm-stab");
    const btn = [...refine.querySelectorAll("button")].find((b) => (b.textContent || "").trim().startsWith("Avanzate"));
    const acc = btn ? btn.closest(".accordion") || btn.parentElement : null;
    return {
      stabExists: Boolean(stab),
      inAcc: Boolean(acc && stab && acc.contains(stab)),
      accClass: acc?.className || "",
    };
  })()`);
  check("Struttura DOM: #hm-stab visibile dentro l'accordion Avanzate",
    openedReady && accCheck.stabExists && accCheck.inAcc,
    JSON.stringify(accCheck));
  if (!accCheck.stabExists) {
    if (SHOT_OPEN) {
      const shot = await cdp.send("Page.captureScreenshot", { format: "png" });
      fs.writeFileSync(SHOT_OPEN, Buffer.from(shot.data, "base64"));
      console.log("screenshot salvato:", SHOT_OPEN);
    }
    process.exit(1);
  }

  const expanded = await evalJs(cdp, `(() => {
    const refine = document.getElementById("hm-sec-refine");
    const stab = document.getElementById("hm-stab");
    const sr = stab.getBoundingClientRect();
    const labels = [...stab.querySelectorAll("label")].map((l) => {
      const r = l.getBoundingClientRect();
      return {
        text: (l.textContent || "").trim(),
        w: Math.round(r.width),
        h: Math.round(r.height),
        left: Math.round(r.left),
        right: Math.round(r.right),
        top: Math.round(r.top),
      };
    });
    const findByText = (tag, txt) => [...refine.querySelectorAll(tag)].find((e) => (e.textContent || "").trim().startsWith(txt));
    const resLbl = findByText("span, label", "Risoluzione");
    const erodeLbl = findByText("span, label", "Erode");
    const stabTop = sr.top;
    const resTop = resLbl ? resLbl.getBoundingClientRect().top : -1;
    const erodeTop = erodeLbl ? erodeLbl.getBoundingClientRect().top : -1;
    const checked = stab.querySelector('input[type="radio"]:checked');
    const checkedLbl = checked ? (checked.closest("label")?.textContent || "").trim() : null;
    const refineRect = refine.getBoundingClientRect();
    const clippedRight = labels.some((l) => l.right > refineRect.right + 1);
    const sameRow = labels.length === 4 && labels.every((l) => Math.abs(l.top - labels[0].top) <= 2);
    return {
      stabW: Math.round(sr.width),
      stabH: Math.round(sr.height),
      labels,
      checkedLbl,
      resTop: Math.round(resTop),
      stabTop: Math.round(stabTop),
      erodeTop: Math.round(erodeTop),
      clippedRight,
      sameRow,
      refineRight: Math.round(refineRect.right),
    };
  })()`);
  const allVisible = expanded.labels.length === 4 && expanded.labels.every((l) => l.w >= 20 && l.h >= 16);
  check("Avanzate aperto: 4 opzioni #hm-stab visibili senza collasso", allVisible && expanded.sameRow && !expanded.clippedRight, JSON.stringify(expanded.labels));
  check("Default Anti-flicker = 2", expanded.checkedLbl === "2", `checked=${expanded.checkedLbl}`);
  check("Ordine verticale in Avanzate: Risoluzione < Anti-flicker < Erode",
    expanded.resTop > 0 && expanded.stabTop > expanded.resTop && expanded.erodeTop > expanded.stabTop,
    `res=${expanded.resTop} stab=${expanded.stabTop} erode=${expanded.erodeTop}`);
  // Banda adattiva: solo con ViTMatte; Erode e Dilate restano con ogni motore
  const bandState = () => evalJs(cdp, `(() => {
    const refine = document.getElementById("hm-sec-refine");
    const h = (el) => (el ? Math.round(el.getBoundingClientRect().height) : 0);
    const label = (t) => [...refine.querySelectorAll("span, label")].find((e) => (e.textContent || "").trim() === t);
    return { band: h(document.getElementById("hm-tri-adapt")), erode: h(label("Erode")), dilate: h(label("Dilate")),
             trimapPanel: [...refine.querySelectorAll("button")].some((b) => b.textContent.trim().startsWith("Trimap")) };
  })()`);
  const pickEngine = async (prefix) => {
    await evalJs(cdp, `(() => { const i = document.querySelector("#hm-sec-refine input[role='listbox'], #hm-sec-refine input[aria-label='Motore']");
      const s = document.getElementById("hm-sec-refine");
      // senza clip il riquadro è bloccato: lo sblocca solo per questa prova
      s.classList.remove("hm-locked"); s.inert = false; [...s.querySelectorAll("[inert]")].forEach((e) => { e.inert = false; });
      i.blur(); i.focus(); i.click(); return document.activeElement === i; })()`);
    await sleep(400);
    const ok = await evalJs(cdp, `(() => { const o = [...document.querySelectorAll("[role='option']")]
        .find((e) => e.textContent.replace("✓", "").trim().startsWith(${JSON.stringify(prefix)}));
      if (!o) return false;
      o.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true })); return true; })()`);
    await sleep(2000);
    return ok;
  };
  const b0 = await bandState();
  check("ViTMatte: banda adattiva in Avanzate, nessun riquadro Trimap", b0.band > 0 && b0.erode > 0 && !b0.trimapPanel, JSON.stringify(b0));
  const picked = await pickEngine("MatAnyone");
  const b1 = await bandState();
  check("MatAnyone-E: banda adattiva nascosta, Erode e Dilate visibili", picked && b1.band === 0 && b1.erode > 0 && b1.dilate > 0, JSON.stringify(b1));
  const back = await pickEngine("ViTMatte");
  const b2 = await bandState();
  check("Ritorno a ViTMatte: banda adattiva di nuovo visibile", back && b2.band > 0, JSON.stringify(b2));
  check("Nessun errore JS console/exception", cdp.errors.length === 0, JSON.stringify(cdp.errors));

  // Scrolla leggermente la sidebar se necessario in modo che Avanzate sia interamente in frame
  await evalJs(cdp, `document.getElementById("hm-sec-refine")?.scrollIntoView({ block: "end" })`);
  await sleep(250);

  if (SHOT_OPEN) {
    const shot = await cdp.send("Page.captureScreenshot", { format: "png" });
    fs.writeFileSync(SHOT_OPEN, Buffer.from(shot.data, "base64"));
    console.log("screenshot salvato:", SHOT_OPEN);
  }
} finally {
  cdp.close();
}

const ok = results.filter(Boolean).length;
console.log(`\n${ok}/${results.length} controlli CDP superati`);
process.exit(ok === results.length ? 0 : 1);
