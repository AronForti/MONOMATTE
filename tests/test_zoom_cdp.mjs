// Test headless CDP su Edge: carica davvero test-sample2.mp4 nella UI reale e verifica
// zoom con rotella, pan stile Nuke (tasto centrale e Alt+sinistro), click SAM 3 esatti da zoomato,
// persistenza zoom dopo risposta SAM 3, e reset (HUD Reset, doppio click centrale, tasto F).
const CDP_PORT = parseInt(process.argv[2] || "9229", 10);
const APP_URL = process.argv[3] || "http://127.0.0.1:7887/";
const SHOT_OUT = process.argv[4] || "";
const VIDEO_PATH = process.argv[5] || "";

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
        if (msg.error) rej(new Error(msg.error.message));
        else res(msg.result);
      } else if (msg.method === "Runtime.exceptionThrown") {
        errors.push(msg.params?.exceptionDetails?.text || "JS exception");
      }
    });
  });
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
      width: 1600, height: 960, deviceScaleFactor: 1, mobile: false,
    });
    await cdp.send("Page.navigate", { url: APP_URL });

    // 1. Attendi montaggio controller zoom sul viewer unificato (#hm-frame) e barra toggle viste
    let ready = false;
    for (let i = 0; i < 60; i++) {
      const ev = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          const a = document.getElementById('hm-frame');
          const vm = Array.from(document.querySelectorAll('#hm-view-mode label'));
          if (!a || a.dataset.hmZoom !== '1' || vm.length !== 6) return false;
          return vm.every(l => { const r = l.getBoundingClientRect(); return r.width >= 36 && r.height >= 18; });
        })()`,
      });
      if (ev.result?.value) { ready = true; break; }
      await sleep(250);
    }
    check("controller zoom agganciato al viewer unificato #hm-frame e 6 toggle vista presenti", ready);
    if (!ready) process.exit(1);

    // 1b. Branding MONOMATTE, 01 IMPORT minimalista (+ e metadati vuoti prima del carico), Batch in 04 EXPORT
    const brandCheck = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const title = (document.querySelector('#hm-header .hm-title')?.textContent || '').trim();
        const body = document.body.innerText || '';
        const secImport = document.getElementById('hm-sec-import');
        const secMask = document.getElementById('hm-sec-mask');
        const secExport = document.getElementById('hm-sec-export');
        const has4 = ['hm-sec-import', 'hm-sec-mask', 'hm-sec-refine', 'hm-sec-export']
          .every(id => !!document.getElementById(id));
        const importBtns = secImport ? Array.from(secImport.querySelectorAll('button')).map(b => (b.textContent || '').trim()) : [];
        const importEmpty = !document.querySelector('#hm-import-info .hm-meta-grid');
        const toolsInMask = !!(secMask && !secMask.querySelector('#hm-mode') &&
          !secMask.querySelector('#hm-kf-row') && !secMask.querySelector('#hm-undo-btn') &&
          secMask.querySelector('#hm-reset-btn') && !secMask.querySelector('#hm-kf-add-btn') &&
          !secMask.querySelector('#hm-kf-del-btn'));
        const transportBtns = Array.from(document.querySelectorAll('#hm-transport-bar .hm-tbtn')).map(b => b.dataset.act);
        const batchInExport = !!(secExport && secExport.querySelector('#hm-batch-add-files') &&
          secExport.querySelector('#hm-batch-add-dir') && secExport.querySelector('#hm-batch-clear') &&
          secExport.querySelector('#hm-batch-list') && secExport.querySelector('#hm-batch-run-btn'));
        const batchRunDisabled = !!document.querySelector('#hm-batch-run-btn button, button#hm-batch-run-btn')?.disabled;
        const resetTxt = (document.querySelector('#hm-reset-btn button, button#hm-reset-btn')?.textContent || '').trim();
        const frameH = Math.round(document.getElementById('hm-frame')?.getBoundingClientRect().height || 0);
        const removedOk = !document.querySelector('#hm-header .hm-sub') &&
          !document.querySelector('#hm-header .hm-keys') &&
          !document.getElementById('hm-view-hint') &&
          !document.getElementById('hm-step2-badge') &&
          !document.getElementById('hm-png16') &&
          !document.getElementById('hm-bottom-bar') &&
          !document.getElementById('hm-status') &&
          !document.getElementById('hm-result') &&
          !document.getElementById('hm-mode') &&
          !document.getElementById('hm-path-box') &&
          !document.getElementById('hm-load-btn') &&
          !document.getElementById('hm-queue-row') &&
          !document.getElementById('hm-kf-add-btn') &&
          !document.getElementById('hm-kf-del-btn');
        return {
          title,
          docTitle: document.title,
          has4,
          importBtns,
          importEmpty,
          toolsInMask,
          batchInExport,
          batchRunDisabled,
          resetTxt,
          removedOk,
          frameH,
          transportBtns,
          hasMaskPng: body.includes('Maschera PNG'),
          hasOutDir: body.includes('Cartella di uscita'),
          hasUnfiltered: body.includes('Esporta anche copia senza filtro'),
          hasSkip: body.includes('Salta se già esportato'),
        };
      })()`,
    });
    const bc = brandCheck.result?.value || {};
    check("branding MONOMATTE, 01 IMPORT minimalista (+ e vuoto), 02 MASK senza Annulla/dropdown/+KF/X, trasporto 7 tasti, viewer espanso (>=660 px)",
          bc.title === "MONOMATTE" && bc.docTitle === "MONOMATTE" && bc.has4 &&
          Array.isArray(bc.importBtns) && bc.importBtns.length === 1 && bc.importBtns[0] === "+" &&
          bc.importEmpty && bc.toolsInMask && bc.batchInExport && bc.batchRunDisabled &&
          bc.resetTxt === "Cancella tutto" && bc.removedOk && bc.frameH >= 660 &&
          Array.isArray(bc.transportBtns) && bc.transportBtns.length === 7 &&
          !bc.hasMaskPng && !bc.hasOutDir && !bc.hasUnfiltered && !bc.hasSkip,
          JSON.stringify(bc));

    // 1c. Grafica iniziale Drag & Drop visibile nel viewer vuoto con CTA Scegli file…
    const emptyCheck = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const em = document.querySelector('#hm-frame .hm-empty-state');
        const card = em && em.querySelector('.hm-empty-card');
        const r = card ? card.getBoundingClientRect() : null;
        return {
          vis: !!(em && getComputedStyle(em).display !== 'none'),
          w: r ? Math.round(r.width) : 0,
          h: r ? Math.round(r.height) : 0,
          text: (card?.innerText || '').replace(/\\s+/g, ' ').trim(),
          hasPickBtn: !!document.querySelector('#hm-empty-pick-btn button, button#hm-empty-pick-btn'),
          hasDropBtn: !!document.querySelector('#hm-drop-btn button, button#hm-drop-btn'),
        };
      })()`,
    });
    const ec = emptyCheck.result?.value || {};
    check("grafica iniziale Drag & Drop visibile nel viewer vuoto con CTA cliccabile",
          ec.vis && ec.w >= 300 && ec.h >= 180 && ec.text.includes("DRAG and DROP to START") &&
          ec.hasPickBtn && ec.hasDropBtn,
          JSON.stringify({ vis: ec.vis, w: ec.w, h: ec.h, hasPickBtn: ec.hasPickBtn, hasDropBtn: ec.hasDropBtn }));

    // 1d. Stato bloccato e attenuato finché non c'è un video (o Batch): 02 MASK, 03 REFINE, Export singolo e toggle viewer bloccati; + Import e Batch attivi
    const lockEmpty = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const info = id => {
          const el = document.getElementById(id);
          if (!el) return null;
          const cs = getComputedStyle(el);
          return {
            locked: el.classList.contains('hm-locked'),
            inert: el.hasAttribute('inert'),
            op: Number(parseFloat(cs.opacity).toFixed(2)),
            pe: cs.pointerEvents,
          };
        };
        return {
          imp: info('hm-sec-import'),
          mask: info('hm-sec-mask'),
          refine: info('hm-sec-refine'),
          singleExp: info('hm-single-export'),
          expBar: info('hm-export-bar'),
          batchAdd: info('hm-batch-add-files'),
          viewBar: info('hm-view-bar'),
        };
      })()`,
    });
    const le = lockEmpty.result?.value || {};
    const isLocked = o => !!(o && o.locked && o.inert && o.op <= 0.45 && o.pe === "none");
    const isOpen = o => !!(o && !o.locked && !o.inert && o.op >= 0.95 && o.pe !== "none");
    check("a vuoto: 02 MASK, 03 REFINE, Export singolo e toggle viewer bloccati/attenuati; + Import e Batch attivi",
          isOpen(le.imp) && isOpen(le.batchAdd) && isLocked(le.mask) && isLocked(le.refine) &&
          isLocked(le.singleExp) && isLocked(le.expBar) && isLocked(le.viewBar),
          JSON.stringify(le));

    // 1e. Aggiungendo 1 clip al solo Batch (senza video nel viewer): sblocca 03 REFINE, prompt/soglia 02 MASK e Stop/Apri; lascia bloccati tool viewer e toggle viewer; svuotando il Batch riblocca tutto
    await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `window.__hmReceiveDrop([${JSON.stringify(VIDEO_PATH)}], 'export')`,
    });
    let lockBatch = null;
    for (let i = 0; i < 25; i++) {
      await sleep(150);
      const st = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          if (!document.querySelector('#hm-batch-list .hm-bitem')) return null;
          const lk = id => {
            const el = document.getElementById(id);
            return el ? (el.classList.contains('hm-locked') && el.hasAttribute('inert')) : null;
          };
          return {
            mask: lk('hm-sec-mask'),
            detect: lk('hm-detect-btn'),
            toolRow: lk('hm-tool-row'),
            transportBar: lk('hm-transport-bar'),
            refine: lk('hm-sec-refine'),
            singleExp: lk('hm-single-export'),
            expBar: lk('hm-export-bar'),
            viewBar: lk('hm-view-bar'),
          };
        })()`,
      });
      if (st.result?.value && st.result.value.refine === false) { lockBatch = st.result.value; break; }
    }
    if (SHOT_OUT && lockBatch) {
      const path = await import("node:path");
      const fs = await import("node:fs");
      const batchShot = path.join(path.dirname(SHOT_OUT), "monomatte_batch_only.png");
      const shotB = await cdp.send("Page.captureScreenshot", { format: "png" });
      fs.writeFileSync(batchShot, Buffer.from(shotB.data, "base64"));
    }
    await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "document.querySelector('#hm-batch-clear button, button#hm-batch-clear')?.click()",
    });
    let relocked = false;
    for (let i = 0; i < 20; i++) {
      await sleep(150);
      const st = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: "!!(document.getElementById('hm-sec-refine')?.classList.contains('hm-locked') && document.getElementById('hm-sec-mask')?.classList.contains('hm-locked'))",
      });
      if (st.result?.value) { relocked = true; break; }
    }
    check("solo Batch popolato: sblocca 03 REFINE + prompt/soglia 02 MASK, lascia bloccati tool/toggle viewer; svuotando riblocca tutto",
          !!(lockBatch && lockBatch.mask === false && lockBatch.refine === false && lockBatch.expBar === false &&
             lockBatch.detect === true && lockBatch.toolRow === true && lockBatch.transportBar === true &&
             lockBatch.singleExp === true && lockBatch.viewBar === true && relocked),
          JSON.stringify({ lockBatch, relocked }));

    // 2. Carica davvero il video di test tramite window.__hmReceiveDrop (stesso giro del drag & drop desktop)
    const dropped = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `typeof window.__hmReceiveDrop === 'function' && window.__hmReceiveDrop([${JSON.stringify(VIDEO_PATH)}])`,
    });
    check("window.__hmReceiveDrop accetta il percorso reale e avvia il caricamento", !!dropped.result?.value);

    // Attendi che SAM 3 restituisca il frame reale in #hm-frame img
    let base = null;
    for (let i = 0; i < 120; i++) {
      const ev = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          const img = document.querySelector('#hm-frame img');
          if (!img || !img.complete || img.naturalWidth < 100) return null;
          const r = img.getBoundingClientRect();
          return { left: r.left, top: r.top, width: r.width, height: r.height, nw: img.naturalWidth, nh: img.naturalHeight };
        })()`,
      });
      if (ev.result?.value) { base = ev.result.value; break; }
      await sleep(500);
    }
    check("video reale caricato in #hm-frame", !!base, base ? `${base.nw}x${base.nh}` : "timeout");
    if (!base) process.exit(1);

    // 2b. Grafica empty-state scomparsa e overlay vettoriale SVG (contorno + badge) montato a 1x
    await sleep(250);
    const vec1x = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const em = document.querySelector('#hm-frame .hm-empty-state');
        const svg = document.querySelector('#hm-frame .hm-vec-overlay');
        const cnt = svg && svg.querySelector('.hm-vec-contour');
        const badge = svg && svg.querySelector('.hm-vec-badge circle');
        const br = badge ? badge.getBoundingClientRect() : null;
        return {
          emptyHidden: !em || getComputedStyle(em).display === 'none',
          svgVis: !!(svg && getComputedStyle(svg).display !== 'none'),
          contours: svg ? svg.querySelectorAll('.hm-vec-contour').length : 0,
          badges: svg ? svg.querySelectorAll('.hm-vec-badge').length : 0,
          nonScaling: cnt ? cnt.getAttribute('vector-effect') === 'non-scaling-stroke' : false,
          badgeW: br ? Number(br.width.toFixed(1)) : 0,
          badgeH: br ? Number(br.height.toFixed(1)) : 0,
        };
      })()`,
    });
    const v1 = vec1x.result?.value || {};
    check("empty-state nascosto e overlay vettoriale SVG (contorno + badge 1) attivo a 1x",
          v1.emptyHidden && v1.svgVis && v1.contours >= 1 && v1.badges >= 1 && v1.nonScaling &&
          v1.badgeW >= 18 && v1.badgeW <= 26,
          JSON.stringify(v1));

    // 2c. 01 // IMPORT popolato con tutti e 6 i metadati richiesti (file, codec, container, frames, fps, durata)
    const metaCheck = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const rows = Array.from(document.querySelectorAll('#hm-import-info .hm-meta-row')).map(r => [
          (r.querySelector('.hm-mk')?.textContent || '').trim(),
          (r.querySelector('.hm-mv')?.textContent || '').trim(),
        ]);
        return Object.fromEntries(rows);
      })()`,
    });
    const mc = metaCheck.result?.value || {};
    check("01 // IMPORT mostra tutti e 6 i metadati del video caricato",
          mc.File === "test-sample2.mp4" && mc.Codec === "h264" &&
          mc.Container === "MP4" && mc.Frames === "96" && mc.FPS === "24" &&
          mc.Durata === "00:04.00",
          JSON.stringify(mc));

    // 2d. Dopo il caricamento del video: 02 MASK, 03 REFINE, Export singolo e toggle viewer tutti sbloccati e a pieno contrasto
    const lockLoaded = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const ids = ['hm-sec-mask', 'hm-detect-btn', 'hm-tool-row', 'hm-transport-bar',
                     'hm-sec-refine', 'hm-single-export', 'hm-export-bar', 'hm-view-bar'];
        const out = {};
        for (const id of ids) {
          const el = document.getElementById(id);
          const cs = el ? getComputedStyle(el) : null;
          out[id] = !!(el && !el.classList.contains('hm-locked') && !el.hasAttribute('inert') &&
                       parseFloat(cs.opacity) >= 0.95 && cs.pointerEvents !== 'none');
        }
        return out;
      })()`,
    });
    const ll = lockLoaded.result?.value || {};
    check("dopo caricamento video: tutti i controlli sinistra e i 3 toggle viewer sbloccati a pieno contrasto",
          Object.keys(ll).length === 8 && Object.values(ll).every(Boolean),
          JSON.stringify(ll));

    // Registra tutte le azioni mouse inviate dal viewer (add / remove / del_pt / toggle_inst)
    await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "window.__hmActionLog = [];",
    });

    // Punto centrale sul busto dell'attore
    const cx = base.left + base.width * 0.50;
    const cy = base.top + base.height * 0.50;

    // 3. Click sinistro a 1x (default = add) -> registra pixel originale e attende il pin + da SAM 3
    console.log("STEP 3 click 1x at", cx.toFixed(1), cy.toFixed(1));
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: cx, y: cy, button: "left", clickCount: 1 });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: cx, y: cy, button: "left", clickCount: 1 });
    for (let i = 0; i < 20; i++) {
      await sleep(150);
      const pc = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: "document.querySelectorAll('#hm-frame .hm-vec-pin').length",
      });
      if ((pc.result?.value || 0) >= 1) break;
    }

    // 4. Zoom con rotella (4 tacche) centrato su (cx, cy)
    console.log("STEP 4 wheel zoom");
    for (let i = 0; i < 4; i++) {
      await cdp.send("Input.dispatchMouseEvent", {
        type: "mouseWheel", x: cx, y: cy, deltaX: 0, deltaY: -150,
      });
      await sleep(30);
    }
    console.log("STEP 4b eval zoom");
    const zInfo = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const root = document.getElementById('hm-frame');
        const img = root.querySelector('img');
        const hud = root.querySelector('.hm-zoom-hud');
        return {
          z: parseFloat(img.dataset.hmZ || '1'),
          pct: hud.querySelector('.hm-zoom-pct').textContent,
          hudVis: getComputedStyle(hud).display !== 'none',
        };
      })()`,
    });
    const zi = zInfo.result.value;
    check("zoom rotella: ingrandimento > 2.5x e HUD visibile",
          zi.z > 2.5 && zi.hudVis, `z=${zi.z.toFixed(2)} hud=${zi.pct}`);

    // 4b. A zoom elevato il contorno SVG e il badge mantengono dimensione costante su schermo (stile Nuke)
    const vecZoom = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const svg = document.querySelector('#hm-frame .hm-vec-overlay');
        const cg = svg && svg.querySelector('.hm-vec-contours');
        const cnt = svg && svg.querySelector('.hm-vec-contour');
        const badge = svg && svg.querySelector('.hm-vec-badge circle');
        const br = badge ? badge.getBoundingClientRect() : null;
        return {
          svgVis: !!(svg && getComputedStyle(svg).display !== 'none'),
          tf: cg ? cg.getAttribute('transform') : '',
          nonScaling: cnt ? cnt.getAttribute('vector-effect') === 'non-scaling-stroke' : false,
          badgeW: br ? Number(br.width.toFixed(1)) : 0,
          badgeH: br ? Number(br.height.toFixed(1)) : 0,
        };
      })()`,
    });
    const vz = vecZoom.result?.value || {};
    check("allo zoom > 2.5x il contorno SVG resta non-scaling-stroke e il badge mantiene dimensione costante (~21 px)",
          vz.svgVis && vz.nonScaling && vz.badgeW >= 18 && vz.badgeW <= 26 && Math.abs(vz.badgeW - v1.badgeW) <= 1.5,
          JSON.stringify({ v1_badgeW: v1.badgeW, vz_badgeW: vz.badgeW, tf: vz.tf }));

    // 5. Click sinistro a zoom elevato su (cx, cy) (ri-include persona 1) -> stesso pixel (±2 px) E zoom conservato!
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: cx, y: cy, button: "left", clickCount: 1 });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: cx, y: cy, button: "left", clickCount: 1 });
    await sleep(700);
    const zAfterClick = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "parseFloat(document.querySelector('#hm-frame img').dataset.hmZ || '1')",
    });
    check("zoom conservato anche dopo aggiornamento immagine da click SAM 3",
          Math.abs(zAfterClick.result.value - zi.z) < 0.05,
          `prima=${zi.z.toFixed(2)} dopo=${zAfterClick.result.value.toFixed(2)}`);

    // 5b. Switch toggle Original -> Refine (B/N live) -> Mask da zoomato: lo zoom deve restare identico!
    async function clickViewToggle(idx, waitMs = 450) {
      await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => { const l = document.querySelectorAll('#hm-view-mode label')[${idx}]; if (l) l.click(); })()`,
      });
      await sleep(waitMs);
    }
    async function waitTrackerHidden(timeoutMs = 15000) {
      const t0 = Date.now();
      while (Date.now() - t0 < timeoutMs) {
        const busy = await cdp.send("Runtime.evaluate", {
          returnByValue: true,
          expression: `Array.from(document.querySelectorAll('#hm-frame [data-testid="status-tracker"]')).some(el => !el.classList.contains('hide'))`,
        });
        if (!busy.result?.value) break;
        await sleep(150);
      }
      await sleep(200);
    }
    await clickViewToggle(0); // Original
    await waitTrackerHidden();
    const zOrig = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "({z: parseFloat(document.querySelector('#hm-frame img')?.dataset.hmZ || '1'), idx: Array.from(document.querySelectorAll('#hm-view-mode input[type=\"radio\"]')).findIndex(x => x.checked), svgVis: getComputedStyle(document.querySelector('#hm-frame .hm-vec-overlay')).display !== 'none'})",
    });
    await clickViewToggle(2, 450); // Alpha (maschera SAM B/N con modifiche di Mask Filters)
    await waitTrackerHidden();
    const zAlpha = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "({z: parseFloat(document.querySelector('#hm-frame img')?.dataset.hmZ || '1'), idx: Array.from(document.querySelectorAll('#hm-view-mode input[type=\"radio\"]')).findIndex(x => x.checked), svgVis: getComputedStyle(document.querySelector('#hm-frame .hm-vec-overlay')).display !== 'none'})",
    });
    await clickViewToggle(3, 450); // Overlay (rosso semitrasparente sopra il plate)
    await waitTrackerHidden();
    const zOv = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "({z: parseFloat(document.querySelector('#hm-frame img')?.dataset.hmZ || '1'), idx: Array.from(document.querySelectorAll('#hm-view-mode input[type=\"radio\"]')).findIndex(x => x.checked), svgVis: getComputedStyle(document.querySelector('#hm-frame .hm-vec-overlay')).display !== 'none'})",
    });
    await clickViewToggle(4, 600); // Refine (live B/N alpha col modello in 03 // REFINE)
    await waitTrackerHidden(20000);
    const zRef = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "({z: parseFloat(document.querySelector('#hm-frame img')?.dataset.hmZ || '1'), idx: Array.from(document.querySelectorAll('#hm-view-mode input[type=\"radio\"]')).findIndex(x => x.checked), svgVis: getComputedStyle(document.querySelector('#hm-frame .hm-vec-overlay')).display !== 'none'})",
    });
    // Verifica che l'immagine di Refine sia effettivamente alpha B/N (R==G==B)
    const refBw = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const img = document.querySelector('#hm-frame img');
        if (!img || !img.naturalWidth) return {ok: false, reason: 'no img'};
        const c = document.createElement('canvas');
        c.width = 64; c.height = 64;
        const ctx = c.getContext('2d');
        ctx.drawImage(img, 0, 0, 64, 64);
        const d = ctx.getImageData(0, 0, 64, 64).data;
        let maxDiff = 0, soft = 0, white = 0, black = 0;
        for (let i = 0; i < d.length; i += 4) {
          const r = d[i], g = d[i+1], b = d[i+2];
          maxDiff = Math.max(maxDiff, Math.abs(r-g), Math.abs(r-b), Math.abs(g-b));
          if (r > 240) white++; else if (r < 15) black++; else soft++;
        }
        return {ok: maxDiff <= 2 && white > 0 && black > 0, maxDiff, white, black, soft};
      })()`,
    });
    await clickViewToggle(5, 450); // Cutout (riuso cache Refine su scacchiera scura)
    await waitTrackerHidden(20000);
    const zCut = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "({z: parseFloat(document.querySelector('#hm-frame img')?.dataset.hmZ || '1'), idx: Array.from(document.querySelectorAll('#hm-view-mode input[type=\"radio\"]')).findIndex(x => x.checked), svgVis: getComputedStyle(document.querySelector('#hm-frame .hm-vec-overlay')).display !== 'none'})",
    });
    // Verifica geometrica barra viste con gruppi SAM / REFINE a 1600 e 1366
    async function measureViewBar(w, h) {
      await cdp.send("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: 1, mobile: false });
      await sleep(200);
      const r = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          const bar = document.getElementById('hm-view-bar');
          const wrap = document.querySelector('#hm-view-mode .wrap');
          const labels = Array.from(document.querySelectorAll('#hm-view-mode label'));
          if (!bar || !wrap || labels.length !== 6) return { ok: false, reason: 'missing' };
          const br = bar.getBoundingClientRect();
          const wr = wrap.getBoundingClientRect();
          const csBefore = getComputedStyle(wrap, '::before');
          const csAfter = getComputedStyle(wrap, '::after');
          const rs = labels.map(l => {
            const x = l.getBoundingClientRect();
            return { text: l.textContent.trim(), l: Math.round(x.left), r: Math.round(x.right), t: Math.round(x.top), b: Math.round(x.bottom), w: Math.round(x.width), h: Math.round(x.height) };
          });
          const sameRow = rs.every(x => Math.abs(x.t - rs[0].t) <= 2 && Math.abs(x.b - rs[0].b) <= 2);
          const noOverlap = rs.every((x, i) => i === 0 || x.l >= rs[i-1].r - 1);
          const noClip = rs.every(x => x.r <= br.right + 1 && x.l >= br.left - 1) && (bar.scrollWidth <= bar.clientWidth + 1);
          const gapSam = rs[1].l - rs[0].r;
          const gapRef = rs[4].l - rs[3].r;
          return {
            ok: sameRow && noOverlap && noClip && gapSam >= 10 && gapRef >= 10
              && csBefore.content.includes('SAM') && csAfter.content.includes('REFINE'),
            sameRow, noOverlap, noClip, gapSam, gapRef,
            barW: Math.round(br.width), barScrollW: bar.scrollWidth, wrapW: Math.round(wr.width),
            before: csBefore.content, after: csAfter.content, labels: rs,
          };
        })()`,
      });
      return r.result.value;
    }
    const vb1600 = await measureViewBar(1600, 960);
    const vb1366 = await measureViewBar(1366, 820);
    // Cattura screenshot close-up della barra e della vista Cutout
    if (SHOT_OUT) {
      const cutShot = SHOT_OUT.replace(/\.png$/i, '_cutout_1366.png');
      const shot1366 = await cdp.send("Page.captureScreenshot", { format: "png" });
      (await import('node:fs')).writeFileSync(cutShot, Buffer.from(shot1366.data, 'base64'));
      await measureViewBar(1600, 960);
      const cutShot1600 = SHOT_OUT.replace(/\.png$/i, '_cutout_1600.png');
      const shot1600 = await cdp.send("Page.captureScreenshot", { format: "png" });
      (await import('node:fs')).writeFileSync(cutShot1600, Buffer.from(shot1600.data, 'base64'));
    } else {
      await measureViewBar(1600, 960);
    }
    check("barra viste raggruppata SAM / REFINE senza clipping né wrap a 1600×960 e 1366×820",
          vb1600.ok && vb1366.ok,
          JSON.stringify({ vb1600, vb1366 }));

    await clickViewToggle(1); // ritorno a Mask
    await waitTrackerHidden();
    const zBack = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "({z: parseFloat(document.querySelector('#hm-frame img')?.dataset.hmZ || '1'), idx: Array.from(document.querySelectorAll('#hm-view-mode input[type=\"radio\"]')).findIndex(x => x.checked), svgVis: getComputedStyle(document.querySelector('#hm-frame .hm-vec-overlay')).display !== 'none', contours: document.querySelectorAll('#hm-frame .hm-vec-contour').length})",
    });
    check("cambio toggle Original -> Alpha -> Overlay -> Refine (B/N live) -> Cutout -> Mask preserva zoom e nasconde/ripristina overlay SVG",
          Math.abs(zOrig.result.value.z - zi.z) < 0.05 &&
          Math.abs(zAlpha.result.value.z - zi.z) < 0.05 &&
          Math.abs(zOv.result.value.z - zi.z) < 0.05 &&
          Math.abs(zRef.result.value.z - zi.z) < 0.05 &&
          Math.abs(zCut.result.value.z - zi.z) < 0.05 &&
          Math.abs(zBack.result.value.z - zi.z) < 0.05 &&
          zOrig.result.value.idx === 0 && zAlpha.result.value.idx === 2 && zOv.result.value.idx === 3 && zRef.result.value.idx === 4 && zCut.result.value.idx === 5 && zBack.result.value.idx === 1 &&
          !zOrig.result.value.svgVis && !zAlpha.result.value.svgVis && !zOv.result.value.svgVis && !zRef.result.value.svgVis && !zCut.result.value.svgVis && zBack.result.value.svgVis &&
          refBw.result.value.ok && zBack.result.value.contours >= 1,
          JSON.stringify({ z: Number(zi.z.toFixed(2)), orig: zOrig.result.value, alpha: zAlpha.result.value, overlay: zOv.result.value, ref: zRef.result.value, cut: zCut.result.value, bw: refBw.result.value, mask: zBack.result.value }));

    if (SHOT_OUT) {
      const shot = await cdp.send("Page.captureScreenshot", { format: "png" });
      const fs = await import("node:fs");
      fs.writeFileSync(SHOT_OUT, Buffer.from(shot.data, "base64"));
    }

    // 6. Pan con tasto centrale (+70, +45) poi click a (cx+70, cy+45) -> ancora lo stesso pixel (±2 px)!
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: cx, y: cy, button: "middle", clickCount: 1 });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: cx + 70, y: cy + 45, button: "middle" });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: cx + 70, y: cy + 45, button: "middle", clickCount: 1 });
    await sleep(160);
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: cx + 70, y: cy + 45, button: "left", clickCount: 1 });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: cx + 70, y: cy + 45, button: "left", clickCount: 1 });
    await sleep(600);

    // 7. Alt + trascinamento sinistro = pan, SENZA attivare click SAM 3!
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: cx + 40, y: cy + 40, button: "left", modifiers: 1, clickCount: 1 });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: cx + 10, y: cy + 20, button: "left", modifiers: 1 });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: cx + 10, y: cy + 20, button: "left", modifiers: 1 });
    await sleep(150);

    const clickEval = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "window.__hmActionLog.map(a => [a.op, a.x, a.y])",
    });
    const cl = clickEval.result.value;
    const sameZoom = cl.length >= 2 && cl[0][0] === "add" &&
      (cl[1][0] === "del_pt" || (cl[1][0] === "add" && Math.abs(cl[0][1] - cl[1][1]) <= 2 && Math.abs(cl[0][2] - cl[1][2]) <= 2));
    const samePan = cl.length >= 3 && cl[2][0] === "add" &&
      Math.abs(cl[0][1] - cl[2][1]) <= 2 && Math.abs(cl[0][2] - cl[2][2]) <= 2;
    check("click sinistro a 1x aggiunge pin + e click sinistro sullo stesso punto da zoomato lo elimina (del_pt)", sameZoom, JSON.stringify(cl.slice(0, 2)));
    check("click sinistro (add): coordinate identiche dopo pan tasto centrale", samePan, JSON.stringify([cl[0], cl[2]]));
    check("Alt + trascinamento sinistro fa pan senza attivare click SAM 3", cl.length === 3, `azioni totali=${cl.length}`);

    // 8. Reset con pulsante HUD Reset
    const resetPos = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const b = document.querySelector('#hm-frame .hm-zoom-reset').getBoundingClientRect();
        return { x: b.left + b.width / 2, y: b.top + b.height / 2 };
      })()`,
    });
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: resetPos.result.value.x, y: resetPos.result.value.y, button: "left", clickCount: 1 });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: resetPos.result.value.x, y: resetPos.result.value.y, button: "left", clickCount: 1 });
    await sleep(80);
    const afterReset = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const img = document.querySelector('#hm-frame img');
        const hud = document.querySelector('#hm-frame .hm-zoom-hud');
        return { z: parseFloat(img.dataset.hmZ || '1'), hudVis: getComputedStyle(hud).display !== 'none', clicks: window.__hmActionLog.length };
      })()`,
    });
    check("pulsante Reset riporta a 1x e non attiva click SAM 3",
          afterReset.result.value.z === 1 && !afterReset.result.value.hudVis && afterReset.result.value.clicks === 3,
          JSON.stringify(afterReset.result.value));

    // 9. Zoom + reset con doppio click centrale
    for (let i = 0; i < 3; i++) {
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseWheel", x: cx, y: cy, deltaX: 0, deltaY: -150 });
      await sleep(25);
    }
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: cx, y: cy, button: "middle", clickCount: 1 });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: cx, y: cy, button: "middle", clickCount: 1 });
    await sleep(60);
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: cx, y: cy, button: "middle", clickCount: 2 });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: cx, y: cy, button: "middle", clickCount: 2 });
    await sleep(60);
    const afterMid = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "parseFloat(document.querySelector('#hm-frame img').dataset.hmZ || '1')",
    });
    check("doppio click centrale ripristina vista 1x", afterMid.result.value === 1, `z=${afterMid.result.value}`);

    // 10. Zoom + reset con tasto F
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: cx, y: cy });
    for (let i = 0; i < 3; i++) {
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseWheel", x: cx, y: cy, deltaX: 0, deltaY: -150 });
      await sleep(25);
    }
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "f", code: "KeyF" });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "f", code: "KeyF" });
    await sleep(60);
    const afterF = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "parseFloat(document.querySelector('#hm-frame img').dataset.hmZ || '1')",
    });
    check("tasto F ripristina vista 1x", afterF.result.value === 1, `z=${afterF.result.value}`);

    // 11. Click sinistro sul pallino numerato 1 (toggle istanza ON/OFF), poi scorciatoie K e ArrowRight
    const b1Pos = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const c = document.querySelector('#hm-frame .hm-vec-badge circle');
        if (!c) return null;
        const r = c.getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
      })()`,
    });
    let badgeOff = false, badgeOn = false;
    if (b1Pos.result?.value) {
      const p1 = b1Pos.result.value;
      await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: p1.x, y: p1.y, button: "left", clickCount: 1 });
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: p1.x, y: p1.y, button: "left", clickCount: 1 });
      for (let i = 0; i < 20; i++) {
        await sleep(120);
        const s0 = await cdp.send("Runtime.evaluate", {
          returnByValue: true,
          expression: "document.querySelector('#hm-frame .hm-vec-badge')?.getAttribute('data-selected')",
        });
        if (s0.result?.value === "0") { badgeOff = true; break; }
      }
      await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: p1.x, y: p1.y, button: "left", clickCount: 1 });
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: p1.x, y: p1.y, button: "left", clickCount: 1 });
      for (let i = 0; i < 20; i++) {
        await sleep(120);
        const s1 = await cdp.send("Runtime.evaluate", {
          returnByValue: true,
          expression: "document.querySelector('#hm-frame .hm-vec-badge')?.getAttribute('data-selected')",
        });
        if (s1.result?.value === "1") { badgeOn = true; break; }
      }
    }
    check("click sinistro sul pallino numerato 1 esclude e ri-include l'istanza", badgeOff && badgeOn,
          `off=${badgeOff} on=${badgeOn}`);

    let kfSaved = false;
    for (let i = 0; i < 20; i++) {
      await sleep(150);
      const st = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: "Array.from(document.querySelectorAll('#hm-kf-markers .hm-kf-dot')).map(d => d.dataset.frame)",
      });
      if (Array.isArray(st.result?.value) && st.result.value.includes("0")) { kfSaved = true; break; }
    }
    check("auto-keyframe dalla modifica sul pallino 1 crea il marker f0 sulla timeline", kfSaved);

    const srcBeforeF1 = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "document.querySelector('#hm-frame img')?.getAttribute('src') || ''",
    });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "ArrowRight", code: "ArrowRight" });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "ArrowRight", code: "ArrowRight" });
    let movedF1 = false;
    let lastF1 = null;
    for (let i = 0; i < 30; i++) {
      await sleep(200);
      const st = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: "({v: document.querySelector('#hm-frame-slider input[type=\"range\"]')?.value, dis: !!document.querySelector('#hm-frame-slider input[type=\"range\"]')?.disabled, ae: document.activeElement?.tagName + '#' + (document.activeElement?.id || ''), srcSame: (document.querySelector('#hm-frame img')?.getAttribute('src') || '') === " + JSON.stringify(srcBeforeF1.result?.value || '') + "})",
      });
      lastF1 = st.result?.value;
      if (lastF1?.v === "1" && !lastF1?.srcSame) {
        movedF1 = true;
        break;
      }
    }
    check("scorciatoia ArrowRight avanza al frame 1 e aggiorna SAM 3", movedF1, JSON.stringify(lastF1));

    // 12. Zoom ravvicinato sul badge 1 + CLICK DESTRO diretto per togliere zona (-) + eliminazione del pin cliccandoci sopra!
    let bp = null;
    for (let i = 0; i < 20; i++) {
      const badgePos1x = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          const svg = document.querySelector('#hm-frame .hm-vec-overlay');
          const c = svg && getComputedStyle(svg).display !== 'none' ? svg.querySelector('.hm-vec-badge circle') : null;
          if (!c) return null;
          const r = c.getBoundingClientRect();
          if (r.width < 10 || r.height < 10) return null;
          return { x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width };
        })()`,
      });
      if (badgePos1x.result?.value) { bp = badgePos1x.result.value; break; }
      await sleep(100);
    }
    if (bp) {
      for (let i = 0; i < 4; i++) {
        await cdp.send("Input.dispatchMouseEvent", { type: "mouseWheel", x: bp.x, y: bp.y, deltaX: 0, deltaY: -150 });
        await sleep(30);
      }
      // Click DESTRO diretto sul lobo della mano visibile accanto al badge -> op='remove'
      const hitPt = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        // pixel immagine fisso (lobo della mano, 677,179) convertito in coordinate schermo:
        // indipendente da larghezza/altezza del viewer
        expression: `(() => {
          const img = document.querySelector('#hm-frame img');
          const r = img.getBoundingClientRect();
          return { x: r.left + (677.5 / img.naturalWidth) * r.width, y: r.top + (179.5 / img.naturalHeight) * r.height };
        })()`,
      });
      const hp = hitPt.result?.value;
      await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: hp.x, y: hp.y, button: "right", clickCount: 1 });
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: hp.x, y: hp.y, button: "right", clickCount: 1 });
      for (let i = 0; i < 20; i++) {
        await sleep(150);
        const pc = await cdp.send("Runtime.evaluate", {
          returnByValue: true,
          expression: "document.querySelectorAll('#hm-frame .hm-vec-pin').length",
        });
        if ((pc.result?.value || 0) >= 1) break;
      }
    }
    const badgePinZoom = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const b = document.querySelector('#hm-frame .hm-vec-badge circle');
        const p = document.querySelector('#hm-frame .hm-vec-pin circle');
        const br = b ? b.getBoundingClientRect() : null;
        const pr = p ? p.getBoundingClientRect() : null;
        return {
          z: parseFloat(document.querySelector('#hm-frame img')?.dataset.hmZ || '1'),
          badgeW: br ? Number(br.width.toFixed(1)) : 0,
          pinW: pr ? Number(pr.width.toFixed(1)) : 0,
          pinX: pr ? pr.left + pr.width / 2 : 0,
          pinY: pr ? pr.top + pr.height / 2 : 0,
          pins: document.querySelectorAll('#hm-frame .hm-vec-pin').length,
        };
      })()`,
    });
    const bpz = badgePinZoom.result?.value || {};
    check("click destro diretto allo zoom crea pin − (13 px) accanto al badge (21 px) entrambi nitidi",
          bpz.z > 2.5 && bpz.badgeW >= 18 && bpz.badgeW <= 26 && bpz.pins >= 1 && bpz.pinW >= 11 && bpz.pinW <= 17,
          JSON.stringify({ z: Number(bpz.z.toFixed(2)), badgeW: bpz.badgeW, pinW: bpz.pinW, pins: bpz.pins }));
    if (SHOT_OUT) {
      const path = await import("node:path");
      const fs = await import("node:fs");
      const badgeShot = path.join(path.dirname(SHOT_OUT), "monomatte_zoom_badge.png");
      const shot2 = await cdp.send("Page.captureScreenshot", { format: "png" });
      fs.writeFileSync(badgeShot, Buffer.from(shot2.data, "base64"));
    }

    // 12b. Click destro (o sinistro) sopra il pin esistente -> lo elimina!
    let pinDeleted = false;
    let pinsAfterDel = -1;
    if (bpz.pins >= 1 && bpz.pinX > 0) {
      await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: bpz.pinX, y: bpz.pinY, button: "right", clickCount: 1 });
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: bpz.pinX, y: bpz.pinY, button: "right", clickCount: 1 });
      for (let i = 0; i < 20; i++) {
        await sleep(150);
        const pc = await cdp.send("Runtime.evaluate", {
          returnByValue: true,
          expression: "document.querySelectorAll('#hm-frame .hm-vec-pin').length",
        });
        pinsAfterDel = pc.result?.value;
        if (pinsAfterDel < bpz.pins) { pinDeleted = true; break; }
      }
    }
    check("click destro sopra il pin esistente lo elimina e ripristina la maschera", pinDeleted,
          `before=${bpz.pins} after=${pinsAfterDel}`);

    // 12c. Tasto rosso Cancella tutto -> svuota tutte le istanze; Ctrl+Z -> ripristina!
    const rstInfo = await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const b = document.querySelector('#hm-reset-btn button, button#hm-reset-btn');
        const info = { found: !!b, dis: !!b?.disabled, locked: !!document.getElementById('hm-sec-mask')?.classList.contains('hm-locked'), toolLocked: !!document.getElementById('hm-tool-row')?.classList.contains('hm-locked') };
        if (b) b.click();
        return info;
      })()`,
    });
    let clearedAll = false;
    let badgesAfterClear = -1;
    for (let i = 0; i < 20; i++) {
      await sleep(150);
      const cnt = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: "document.querySelectorAll('#hm-frame .hm-vec-badge').length",
      });
      badgesAfterClear = cnt.result?.value;
      if (badgesAfterClear === 0) { clearedAll = true; break; }
    }
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "z", code: "KeyZ", modifiers: 2 });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "z", code: "KeyZ", modifiers: 2 });
    let undoRestored = false;
    for (let i = 0; i < 20; i++) {
      await sleep(150);
      const cnt = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: "document.querySelectorAll('#hm-frame .hm-vec-badge').length",
      });
      if ((cnt.result?.value || 0) >= 1) { undoRestored = true; break; }
    }
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "y", code: "KeyY", modifiers: 2 });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "y", code: "KeyY", modifiers: 2 });
    let redoCleared = false;
    for (let i = 0; i < 20; i++) {
      await sleep(150);
      const cnt = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: "document.querySelectorAll('#hm-frame .hm-vec-badge').length",
      });
      if (cnt.result?.value === 0) { redoCleared = true; break; }
    }
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "z", code: "KeyZ", modifiers: 2 });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "z", code: "KeyZ", modifiers: 2 });
    let undoAgain = false;
    for (let i = 0; i < 20; i++) {
      await sleep(150);
      const cnt = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: "document.querySelectorAll('#hm-frame .hm-vec-badge').length",
      });
      if ((cnt.result?.value || 0) >= 1) { undoAgain = true; break; }
    }
    check("Cancella tutto -> Ctrl+Z ripristina -> Ctrl+Y svuota -> Ctrl+Z ripristina", clearedAll && undoRestored && redoCleared && undoAgain,
          `cleared=${clearedAll}(badges=${badgesAfterClear}) undo=${undoRestored} redo=${redoCleared} undo2=${undoAgain} rst=${JSON.stringify(rstInfo.result?.value)}`);

    // 12d. Controlli trasporto (|◄, ◄KF, KF►, ►|), click sul pallino KF sulla timeline e Play/Pausa (Spazio)
    await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "document.querySelector('#hm-transport-bar .hm-tbtn[data-act=\"end\"]')?.click()",
    });
    let atEnd = false;
    for (let i = 0; i < 20; i++) {
      await sleep(120);
      const v = await cdp.send("Runtime.evaluate", { returnByValue: true, expression: "document.querySelector('#hm-frame-slider input[type=\"range\"]')?.value" });
      if (v.result?.value === "95") { atEnd = true; break; }
    }
    await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "document.querySelector('#hm-kf-markers .hm-kf-dot[data-frame=\"0\"]')?.click()",
    });
    let dotJumped = false;
    for (let i = 0; i < 20; i++) {
      await sleep(120);
      const st = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: "({v: document.querySelector('#hm-frame-slider input[type=\"range\"]')?.value, cur: document.querySelector('#hm-kf-markers .hm-kf-dot[data-frame=\"0\"]')?.classList.contains('is-current')})",
      });
      if (st.result?.value?.v === "0" && st.result?.value?.cur) { dotJumped = true; break; }
    }
    await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "document.querySelector('#hm-transport-bar .hm-tbtn[data-act=\"next-kf\"]')?.click()",
    });
    let jumpedNextKf = false;
    for (let i = 0; i < 20; i++) {
      await sleep(120);
      const v = await cdp.send("Runtime.evaluate", { returnByValue: true, expression: "document.querySelector('#hm-frame-slider input[type=\"range\"]')?.value" });
      if (v.result?.value === "1") { jumpedNextKf = true; break; }
    }
    await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "document.querySelector('#hm-transport-bar .hm-tbtn[data-act=\"prev-kf\"]')?.click()",
    });
    let jumpedPrevKf = false;
    for (let i = 0; i < 20; i++) {
      await sleep(120);
      const v = await cdp.send("Runtime.evaluate", { returnByValue: true, expression: "document.querySelector('#hm-frame-slider input[type=\"range\"]')?.value" });
      if (v.result?.value === "0") { jumpedPrevKf = true; break; }
    }
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: " ", code: "Space" });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: " ", code: "Space" });
    let playActive = false;
    let playAdvanced = false;
    for (let i = 0; i < 25; i++) {
      await sleep(180);
      const st = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: "({act: !!document.querySelector('#hm-transport-bar .hm-tbtn[data-act=\"play\"]')?.classList.contains('is-active'), v: parseInt(document.querySelector('#hm-frame-slider input[type=\"range\"]')?.value || '0', 10)})",
      });
      if (st.result?.value?.act) playActive = true;
      if (st.result?.value?.v >= 1) { playAdvanced = true; break; }
    }
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: " ", code: "Space" });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: " ", code: "Space" });
    await sleep(150);
    const playStopped = !(await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "!!document.querySelector('#hm-transport-bar .hm-tbtn[data-act=\"play\"]')?.classList.contains('is-active')",
    })).result?.value;
    check("trasporto timeline: ►|, click pallino KF f0, KF►/◄KF e Play/Pausa (Spazio)",
          atEnd && dotJumped && jumpedNextKf && jumpedPrevKf && playActive && playAdvanced && playStopped,
          `end=${atEnd} dot=${dotJumped} nextKf=${jumpedNextKf} prevKf=${jumpedPrevKf} play=${playActive}/${playAdvanced}/stop=${playStopped}`);

    if (SHOT_OUT) {
      const path = await import("node:path");
      const fs = await import("node:fs");
      const tlShot = path.join(path.dirname(SHOT_OUT), "monomatte_timeline_check.png");
      await cdp.send("Runtime.evaluate", { returnByValue: true, expression: "window.dispatchEvent(new KeyboardEvent('keydown', { key: 'f' }))" });
      await sleep(200);
      const shotT = await cdp.send("Page.captureScreenshot", { format: "png" });
      fs.writeFileSync(tlShot, Buffer.from(shotT.data, "base64"));
    }

    // 13. Drop su 04 // EXPORT (target='export') -> aggiunge al Batch senza chiudere il viewer; click ✕ -> svuota Batch
    await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `window.__hmReceiveDrop([${JSON.stringify(VIDEO_PATH)}], 'export')`,
    });
    let batchAdded = false;
    for (let i = 0; i < 25; i++) {
      await sleep(150);
      const st = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          const btn = document.querySelector('#hm-batch-run-btn button, button#hm-batch-run-btn');
          const txt = (btn?.textContent || '').trim();
          const hasItem = !!document.querySelector('#hm-batch-list .hm-bitem');
          const hasImg = !!document.querySelector('#hm-frame img');
          return { txt, dis: !!btn?.disabled, hasItem, hasImg };
        })()`,
      });
      const v = st.result?.value;
      if (v && v.hasItem && v.hasImg && !v.dis && v.txt.includes("(1)")) {
        batchAdded = true;
        break;
      }
    }
    if (SHOT_OUT) {
      const path = await import("node:path");
      const fs = await import("node:fs");
      const loadedShot = path.join(path.dirname(SHOT_OUT), "monomatte_loaded_batch.png");
      const shot3 = await cdp.send("Page.captureScreenshot", { format: "png" });
      fs.writeFileSync(loadedShot, Buffer.from(shot3.data, "base64"));
    }
    await cdp.send("Runtime.evaluate", {
      returnByValue: true,
      expression: "document.querySelector('#hm-batch-clear button, button#hm-batch-clear')?.click()",
    });
    let batchCleared = false;
    for (let i = 0; i < 20; i++) {
      await sleep(150);
      const st = await cdp.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          const btn = document.querySelector('#hm-batch-run-btn button, button#hm-batch-run-btn');
          const empty = !!document.querySelector('#hm-batch-list .hm-batch-empty');
          const hasImg = !!document.querySelector('#hm-frame img');
          return !!(btn?.disabled && empty && hasImg);
        })()`,
      });
      if (st.result?.value) { batchCleared = true; break; }
    }
    check("drop su 04 EXPORT popola il Batch (Avvia batch (1)) e ✕ lo svuota senza chiudere il viewer",
          batchAdded && batchCleared, `added=${batchAdded} cleared=${batchCleared}`);

    check("zero eccezioni JS in pagina", cdp.errors.length === 0, cdp.errors.join(" | "));
  } finally {
    cdp.close();
  }
  const ok = results.filter(Boolean).length;
  console.log(`\n${ok}/${results.length} controlli zoom/pan superati`);
  process.exit(ok === results.length ? 0 : 1);
}

main().catch(e => { console.error("ERRORE CDP:", e); process.exit(1); });
