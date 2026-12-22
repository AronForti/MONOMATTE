// Carica un video e confronta i margini di 01 // IMPORT con quelli di 02 // MASK (lanciato da test_margini_import.py).
import fs from "node:fs";
const [port, url, video, shot] = process.argv.slice(2);
const sleep = ms => new Promise(r => setTimeout(r, ms));
let page;
for (let i = 0; i < 40 && !page; i++) {
  try { page = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find(t => t.type === "page"); } catch {}
  if (!page) await sleep(250);
}
const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((ok, ko) => { ws.onopen = ok; ws.onerror = ko; });
let seq = 0;
const pending = new Map();
ws.onmessage = ev => { const m = JSON.parse(ev.data); pending.get(m.id)?.(m); pending.delete(m.id); };
const send = (method, params = {}) => new Promise(r => { pending.set(++seq, r); ws.send(JSON.stringify({ id: seq, method, params })); });
const evaluate = async expression => (await send("Runtime.evaluate", { expression, returnByValue: true })).result?.result?.value;
const waitFor = async (expr, n = 160) => { for (let i = 0; i < n; i++) { if (await evaluate(expr)) return true; await sleep(250); } return false; };

await send("Page.enable");
await send("Page.navigate", { url });
let ok = await waitFor("typeof window.__hmReceiveDrop === 'function' && !!document.getElementById('hm-sec-import')");
await sleep(2000);
await evaluate(`window.__hmReceiveDrop([${JSON.stringify(video)}])`);
ok = await waitFor("!!document.querySelector('#hm-import-info .hm-meta-grid')") && ok;
await sleep(1500);
const m = await evaluate(`(() => {
  const r = s => document.querySelector(s).getBoundingClientRect();
  const side = (card, first, last, head) => { const c = r(card), a = r(first), z = r(last);
    return { sx: a.left - c.left, dx: c.right - z.right, sotto: c.bottom - z.bottom, titolo: a.top - r(head).bottom }; };
  return { importa: side('#hm-sec-import', '.hm-meta-full', '.hm-meta-trio', '#hm-import-head'),
           mask: side('#hm-sec-mask', '#hm-prompt-row', '#hm-track-btn', '#hm-sec-mask .hm-sec') };
})()`);
console.log(JSON.stringify(m));
let fail = ok && m ? 0 : 1;
for (const k of m ? ["sx", "dx", "sotto", "titolo"] : []) {
  const same = Math.abs(m.importa[k] - m.mask[k]) <= 0.5;
  if (!same) fail++;
  console.log(`[${same ? "OK" : "KO"}] ${k}: import ${m.importa[k]} · mask ${m.mask[k]}`);
}
const png = await send("Page.captureScreenshot", { format: "png", clip: { x: 0, y: 40, width: 380, height: 780, scale: 2 } });
fs.writeFileSync(shot, Buffer.from(png.result.data, "base64"));
ws.close();
process.exit(fail ? 1 : 0);
