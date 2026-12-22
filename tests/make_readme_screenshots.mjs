// Screenshot del README con l'app vera via CDP (lanciato da tests/make_readme_screenshots.py).
// Argomenti: <porta CDP> <URL app> <shots.json con out, out_private, actor, batch[], glasses, installed, offered,
// forbid[]>. Prima di ogni foto il testo visibile della pagina (e i campi visibili) non deve contenere nessuna
// delle espressioni di `forbid` (percorsi di questo PC, termini riservati): altrimenti la foto non viene salvata.
import fs from "node:fs";
import path from "node:path";

const CDP_PORT = parseInt(process.argv[2] || "9236", 10);
const APP_URL = process.argv[3] || "http://127.0.0.1:7895/";
const CFG = JSON.parse(fs.readFileSync(process.argv[4], "utf-8"));
const FORBID = (CFG.forbid || []).map(p => ({ label: p.label, rx: new RegExp(p.re, "i") }));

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
        errors.push(msg.params?.exceptionDetails?.exception?.description || msg.params?.exceptionDetails?.text || "eccezione JS");
      }
    });
  });
}

let cdp = null;

async function evalJs(expression) {
  const r = await cdp.send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  return r.result?.value;
}

// Funzioni comuni iniettate in ogni espressione
const H = `
  const q = s => document.querySelector(s);
  const btn = id => q('#' + id + ' button, button#' + id);
  const shown = el => {
    if (!el || el.classList.contains('hide') || el.hidden) return false;
    const st = getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden';
  };
  const busy = () => Array.from(document.querySelectorAll('[data-testid="status-tracker"]')).some(el => {
    if (el.classList.contains('hide')) return false;
    const st = getComputedStyle(el); const r = el.getBoundingClientRect();
    return st.display !== 'none' && st.visibility !== 'hidden' && parseFloat(st.opacity) >= 0.05 && r.width > 2 && r.height > 2;
  });
  const view = () => (q('#hm-view-mode input[type="radio"]:checked') || {}).value || '';
  const imgSrc = () => (q('#hm-frame img') || {}).src || '';
  const toasts = () => Array.from(document.querySelectorAll('[data-testid="toast-body"], .toast-body'))
    .map(x => x.innerText.trim()).filter(Boolean).join(' | ');
  const fileName = () => ((q('#hm-import-info .hm-mv-file') || {}).textContent || '').trim();
`;
const js = body => evalJs(`(() => { ${H} ${body} })()`);

async function waitFor(body, timeoutMs, label) {
  const t0 = Date.now();
  let last = null;
  while (Date.now() - t0 < timeoutMs) {
    last = await js(body).catch(() => null);
    if (last) return last;
    const t = await js("return toasts();").catch(() => "");
    if (t && /errore|error|❌/i.test(t)) throw new Error(`${label}: ${t}`);
    await sleep(300);
  }
  throw new Error(`${label}: tempo scaduto (${Math.round(timeoutMs / 1000)} s)`);
}

let privacyChecks = 0;

async function privacyCheck(name) {
  const text = await js(`
    const vis = el => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none'; };
    const fields = Array.from(document.querySelectorAll('input, textarea')).filter(vis).map(e => e.value || '');
    return [document.title, document.body.innerText, ...fields].join('\\n');`);
  for (const f of FORBID) {
    const m = f.rx.exec(text || "");
    if (m) throw new Error(`${name}: nella pagina c'è un dato privato (${f.label}: «${m[0].slice(0, 6)}…»), immagine non salvata`);
  }
  privacyChecks++;
}

async function shot(name, dir = CFG.out) {
  await sleep(700);
  await privacyCheck(name);
  const r = await cdp.send("Page.captureScreenshot", { format: "png" });
  const file = path.join(dir, name);
  fs.writeFileSync(file, Buffer.from(r.data, "base64"));
  return file;
}

async function clickView(label) {
  const before = await js("return imgSrc();");
  const ok = await js(`
    const lab = Array.from(document.querySelectorAll('#hm-view-mode label'))
      .find(l => l.textContent.trim().toLowerCase() === ${JSON.stringify(label.toLowerCase())});
    if (!lab) return false; lab.click(); return true;`);
  if (!ok) throw new Error(`vista ${label} non trovata`);
  await sleep(500);
  await waitFor(`return view() === ${JSON.stringify(label.toLowerCase())} && !busy() && imgSrc() !== ${JSON.stringify(before)};`,
                240000, `vista ${label}`);
}

async function toggleAdvanced() {
  const ok = await js(`const b = Array.from(document.querySelectorAll('#hm-sec-refine button'))
                         .find(x => x.textContent.trim().startsWith('Avanzate'));
                       if (b) b.click(); return !!b;`);
  if (!ok) throw new Error("riquadro Avanzate non trovato");
  await sleep(600);
}

async function setAdaptive(value) {
  const before = await js("return imgSrc();");
  await js(`const r = q('#hm-tri-adapt input[type="range"]');
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(r, '${value}');
            r.dispatchEvent(new Event('input', { bubbles: true }));
            r.dispatchEvent(new PointerEvent('pointerup', { bubbles: true })); return true;`);
  await waitFor(`return !busy() && imgSrc() !== ${JSON.stringify(before)};`, 60000, `banda adattiva ${value}`);
}

async function step(name, fn) {
  try {
    const detail = await fn();
    check(name, true, typeof detail === "string" ? detail : "");
  } catch (e) {
    check(name, false, String(e.message || e).slice(0, 300));
  }
}

async function loadClip(file) {
  const name = path.basename(file);
  await js(`return window.__hmReceiveDrop([${JSON.stringify(file)}]);`);
  await waitFor(`const img = q('#hm-frame img'); return fileName() === ${JSON.stringify(name)} && !!(img && img.naturalWidth > 0) && !busy();`,
                600000, `caricamento ${name}`);
  await sleep(1500);
}

async function main() {
  cdp = await connectCdp(await getTargetWs());
  await cdp.send("Page.enable");
  await cdp.send("Runtime.enable");
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1600, height: 960, deviceScaleFactor: 1, mobile: false });
  await cdp.send("Page.navigate", { url: APP_URL });

  await step("finestra di aggiornamento all'avvio -> aggiornamento.png", async () => {
    await waitFor(`const m = q('#hm-update-modal'); const n = (q('#hm-update-notes') || {}).innerText || '';
                   return shown(m) && n.length > 10;`, 60000, "finestra aggiornamento");
    await shot("aggiornamento.png");
    await js("btn('hm-update-later').click(); return true;");
    await waitFor("return !shown(q('#hm-update-modal'));", 15000, "chiusura finestra");
    return `v${CFG.installed} -> v${CFG.offered}`;
  });

  await step("schermata iniziale -> avvio.png", async () => {
    await waitFor("const f = q('#hm-frame'); return !!(f && typeof window.__hmReceiveDrop === 'function');", 30000, "UI pronta");
    await shot("avvio.png");
  });

  await step("clip caricata e soggetto rilevato (vista Mask) -> maschera.png", async () => {
    await loadClip(CFG.actor);
    const n = await js("const p = (q('#hm-overlay-data .hm-ov-payload') || {}).textContent || ''; try { return JSON.parse(p).instances.length; } catch (e) { return 0; }");
    if (!n) throw new Error("nessun soggetto rilevato");
    await shot("maschera.png");
    return `${n} oggetto/i`;
  });

  await step("vista Trimap con la banda adattiva in Avanzate -> trimap.png", async () => {
    await clickView("Trimap");
    await toggleAdvanced();
    await waitFor("return !!q('#hm-tri-adapt input[type=\"range\"]');", 10000, "apertura Avanzate");
    await setAdaptive(1);                       // la vista si ridisegna: il cursore è collegato davvero
    await js("q('#hm-tri-adapt').scrollIntoView({ block: 'nearest' }); return true;");
    await shot("trimap.png");
    await setAdaptive(0);
    await toggleAdvanced();
    await js("const s = q('#hm-sidebar'); if (s) s.scrollTop = 0; return true;");
    await clickView("Mask");
  });

  await step("Esporta Roto SAM completato (sblocca Alpha rifinito)", async () => {
    await js("btn('hm-sam-btn').click(); return true;");
    await waitFor("const b = btn('hm-run-btn'); return !!(b && !b.disabled) && !busy();", 1200000, "export Roto SAM");
  });

  await step("Esporta Alpha rifinito completato (vista Refine) -> refine.png", async () => {
    await js("btn('hm-run-btn').click(); return true;");
    await sleep(1500);
    await waitFor("return view() === 'refine' && !busy();", 1800000, "export Alpha rifinito");
    await sleep(800);
    await shot("refine.png");
  });

  await step("vista Cutout -> cutout.png", async () => {
    await clickView("Cutout");
    await shot("cutout.png");
  });

  await step("lista Batch in 04 // Export -> batch.png", async () => {
    await js(`return window.__hmReceiveDrop(${JSON.stringify(CFG.batch)}, 'export');`);
    await waitFor(`return document.querySelectorAll('#hm-batch-list .hm-bitem').length === ${CFG.batch.length};`, 60000, "lista batch");
    await js("const e = q('#hm-sec-export'); if (e) e.scrollIntoView({ block: 'end' }); return true;");
    await shot("batch.png");
    await js("btn('hm-batch-clear').click(); return true;");
    await waitFor("return !!q('#hm-batch-list .hm-batch-empty');", 15000, "svuota batch");
    await js("const s = q('#hm-sidebar'); if (s) s.scrollTop = 0; return true;");
    return `${CFG.batch.length} file`;
  });

  await step("impostazioni (modelli, token, aggiornamenti) -> impostazioni.png", async () => {
    await js("btn('hm-settings-btn').click(); return true;");
    await waitFor("return shown(q('#hm-settings-modal')) && document.querySelectorAll('.hm-model-row').length > 0;", 20000, "impostazioni");
    await sleep(800);
    await shot("impostazioni.png");
    const needScroll = await js(`const b = q('#hm-upd-block'); if (!b) return false;
                                 return b.getBoundingClientRect().bottom > window.innerHeight - 4;`);
    if (needScroll) {
      await js(`const b = q('#hm-upd-block'); b.scrollIntoView({ block: 'end' });
                for (const id of ['hm-settings-card', 'hm-settings-modal']) { const e = q('#' + id); if (e) e.scrollTop = e.scrollHeight; }
                return true;`);
      await shot("impostazioni_aggiornamenti.png");
    }
    await js("btn('hm-settings-close').click(); return true;");
    await waitFor("return !shown(q('#hm-settings-modal'));", 15000, "chiusura impostazioni");
    return needScroll ? "con seconda immagine (blocco aggiornamenti)" : "tutto in una schermata";
  });

  if (CFG.glasses) {
    await step("occhiali con prompt «sunglasses lenses» e soglia 0.35 -> occhiali.png, occhiali_zoom.png", async () => {
      const set = await js(`
        const put = (el, v) => {
          const d = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value');
          d.set.call(el, v);
          for (const ev of ['input', 'change']) el.dispatchEvent(new Event(ev, { bubbles: true }));
          el.dispatchEvent(new FocusEvent('blur'));
        };
        const p = q('#hm-prompt-row textarea, #hm-prompt-row input:not([type="number"])');
        const t = q('#hm-prompt-row input[type="number"]');
        if (!p || !t) return '';
        put(p, 'sunglasses lenses'); put(t, '0.35');
        return p.value + ' / ' + t.value;`);
      if (!set) throw new Error("campi prompt/soglia non trovati");
      await sleep(600);
      await loadClip(CFG.glasses);
      // Il caricamento rileva già con il prompt scritto; «Rileva» ripete il rilevamento come farebbe l'utente
      // (stessa immagine: si attende solo la fine della richiesta)
      await js("btn('hm-detect-btn').click(); return true;");
      await sleep(1500);
      await waitFor("return !busy();", 180000, "rilevamento occhiali");
      await sleep(1200);
      const box = await js(`
        const p = (q('#hm-overlay-data .hm-ov-payload') || {}).textContent || '';
        let v; try { v = JSON.parse(p); } catch (e) { return null; }
        let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
        for (const ins of v.instances) for (const c of ins.contours) for (const [x, y] of c) {
          x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y);
        }
        if (x1 < 0) return null;
        const img = q('#hm-frame img'); const r = img.getBoundingClientRect();
        const s = Math.min(r.width / v.w, r.height / v.h);
        const ox = r.left + (r.width - v.w * s) / 2, oy = r.top + (r.height - v.h * s) / 2;
        return { n: v.instances.length, cx: ox + (x0 + x1) / 2 * s, cy: oy + (y0 + y1) / 2 * s,
                 frac: (x1 - x0) / v.w };`);
      if (!box) throw new Error("nessuna lente rilevata");
      // le lenti occupano una piccola parte della larghezza: un'area larga vuol dire che ha preso la persona
      if (box.frac > 0.45) throw new Error(`area rilevata troppo larga per le lenti (${Math.round(box.frac * 100)}% della larghezza)`);
      // riprese di un cliente: in out_private, fuori da docs/img finché non vengono approvate
      await shot("occhiali.png", CFG.out_private);
      for (let i = 0; i < 5; i++) {
        await cdp.send("Input.dispatchMouseEvent", { type: "mouseWheel", x: box.cx, y: box.cy, deltaX: 0, deltaY: -150 });
        await sleep(60);
      }
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: 1590, y: 950 });
      await sleep(900);
      await shot("occhiali_zoom.png", CFG.out_private);
      return `prompt ${set}, ${box.n} oggetto/i, ${Math.round(box.frac * 100)}% della larghezza`;
    });
  }

  check("nessun dato privato nelle immagini salvate", FORBID.length > 0 && privacyChecks > 0,
        `${privacyChecks} immagini controllate con ${FORBID.length} espressioni`);
  check("nessuna eccezione JS nella pagina", cdp.errors.length === 0, cdp.errors.slice(0, 3).join(" | "));
  cdp.close();
  const ok = results.filter(Boolean).length;
  console.log(`\n${ok}/${results.length} passaggi riusciti`);
  process.exit(ok === results.length ? 0 : 1);
}

main().catch(e => { console.error("errore:", e); process.exit(1); });
