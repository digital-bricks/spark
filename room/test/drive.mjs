#!/usr/bin/env node
/**
 * The lesson room, driven end to end in two real Chromes (headless, each its own profile: the trainer, the learner),
 * against a scratch engine and the relay it starts. Real mouse and keyboard input through CDP, never a page's own JS
 * for what a person would do. It measures as it goes and writes what it saw to <out>/drive.json, screenshots beside it.
 *
 *   node room/test/drive.mjs [--out <dir>] [--delay <ms>] [--relay https://…] [--phone] [--samples 30] [--keep]
 *
 * --phone makes the learner's Chrome an iPhone on 4G: 390×844 at 3×, mobile, touch, Safari's user agent, 150 ms and
 * 4 Mbit/s down (Network.emulateNetworkConditions), and every learner action a touch (Input.dispatchTouchEvent), not
 * a mouse. What it cannot prove: iOS Safari itself (WebKit, its keyboard, its gestures) and a real radio.
 *
 * --relay uses that relay (the Worker on Cloudflare) instead of the one the engine starts on this Mac: it is written
 * into the scratch engine's settings as room_relay, so the learner's page comes from there too.
 *
 * --delay holds every relay frame back that long each way (an internet's latency on one machine). --keep leaves the
 * engine and the Chromes running at the end, for a look by hand. Exit 0 when every check held, 1 otherwise.
 *
 * What it does: makes a room with four tabs (a latency probe, an interactive activity (room/fixtures) with
 * the room contract, a word list, and a page of things known to break mirrors); the learner joins from the link;
 * click-to-learner latency, 30 samples; control handed over and the learner's click-to-own-screen latency; the learner
 * works through the whole activity (choices, typing, ordering, dragging); ink both ways; notes both ways; tab switches;
 * the end; the pack; the replay page opened from disk.
 */
import { execFileSync, spawn } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { browser } from './cdp.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(HERE, '..', '..');
const arg = (n, d) => { const i = process.argv.indexOf(n); return i > 0 ? process.argv[i + 1] : d; };
const OUT = path.resolve(arg('--out', path.join(tmpdir(), 'spark-room-drive')));
const DELAY = Number(arg('--delay', 0));
const SAMPLES = Number(arg('--samples', 30));
const IDLE = Number(arg('--idle', 10));
const PACE = Number(arg('--pace', 60)); // seconds of a lesson at a person's pace, counting what reaches the relay
const RELAY = arg('--relay', '');
const PHONE = process.argv.includes('--phone');
const PORTS = Number(arg('--ports', 9411)); // the three Chromes' debugging ports start here (two drives at once: 9421)
// the waits below allow for the relay's one-way lag: --delay's when it is simulated here, --lag (120 ms by default) for
// a relay on the internet
const LAG = (RELAY ? Number(arg('--lag', 120)) : DELAY) + (PHONE ? 150 : 0);
mkdirSync(OUT, { recursive: true });
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const checks = [];
const ok = (name, cond, detail = '') => { checks.push({ name, ok: !!cond, detail }); console.log(`${cond ? 'PASS' : 'FAIL'} ${name}${detail ? ' — ' + detail : ''}`); };
const report = { delay: DELAY, relay: RELAY || 'this Mac', when: new Date().toISOString() };
const stats = (xs) => { const s = [...xs].sort((a, b) => a - b); const q = (p) => s[Math.min(s.length - 1, Math.floor(p * s.length))]; return { n: s.length, median: q(0.5), p90: q(0.9), min: s[0], max: s[s.length - 1] }; };

/* files a person would add: a PDF of `pages` pages (byte offsets and all), a sine tone as a WAV */
function minimalPdf(pages) {
  const objs = ['<< /Type /Catalog /Pages 2 0 R >>', `<< /Type /Pages /Kids [${Array.from({ length: pages }, (_, i) => `${3 + 2 * i} 0 R`).join(' ')}] /Count ${pages} >>`];
  for (let i = 0; i < pages; i++) {
    const stream = `BT /F1 48 Tf 72 700 Td (Page ${i + 1}) Tj ET`;
    objs.push(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents ${4 + 2 * i} 0 R /Resources << /Font << /F1 ${3 + 2 * pages} 0 R >> >> >>`);
    objs.push(`<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`);
  }
  objs.push('<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>');
  let out = '%PDF-1.4\n'; const offsets = [];
  objs.forEach((o, i) => { offsets.push(out.length); out += `${i + 1} 0 obj\n${o}\nendobj\n`; });
  const xref = out.length;
  out += `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n` + offsets.map((o) => `${String(o).padStart(10, '0')} 00000 n \n`).join('');
  out += `trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(out, 'latin1');
}
function sineWav(secs, rate = 8000) {
  const n = secs * rate, b = Buffer.alloc(44 + n * 2);
  b.write('RIFF', 0); b.writeUInt32LE(36 + n * 2, 4); b.write('WAVE', 8); b.write('fmt ', 12); b.writeUInt32LE(16, 16); b.writeUInt16LE(1, 20);
  b.writeUInt16LE(1, 22); b.writeUInt32LE(rate, 24); b.writeUInt32LE(rate * 2, 28); b.writeUInt16LE(2, 32); b.writeUInt16LE(16, 34); b.write('data', 36); b.writeUInt32LE(n * 2, 40);
  for (let i = 0; i < n; i++) b.writeInt16LE(Math.round(6000 * Math.sin(2 * Math.PI * 440 * i / rate)), 44 + i * 2);
  return b;
}

/* ---------- a scratch engine ---------- */
const work = mkdtempSync(path.join(tmpdir(), 'spark-room-work-'));
const exportDir = path.join(work, 'export');
if (RELAY) writeFileSync(path.join(work, '_settings.json'), JSON.stringify({ room_relay: RELAY }));
const engine = spawn('python3', ['-m', 'engine', 'serve', '--port', '0'], {
  cwd: REPO, env: { ...process.env, SPARK_WORK: work, SPARK_EXPORT: exportDir, PYTHONUNBUFFERED: '1', ...(DELAY ? { SPARK_ROOM_RELAY_ARGS: `--delay ${DELAY}` } : {}) },
  stdio: ['ignore', 'pipe', 'inherit'],
});
const { port, token } = await new Promise((res, rej) => { engine.stdout.once('data', (d) => { try { res(JSON.parse(String(d).split('\n')[0])); } catch (e) { rej(e); } }); engine.once('exit', () => rej(new Error('the engine did not start'))); });
const E = `http://127.0.0.1:${port}`;
const api = async (method, p, body) => { const r = await fetch(E + p, { method, headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined }); const j = await r.json(); if (!r.ok) throw new Error(`${method} ${p}: ${j.error}`); return j; };

const PROBE = `<!doctype html><html><head><title>Probe</title><style>body{font:20px system-ui;margin:40px} button{font-size:28px;padding:20px 40px}</style></head>
<body><h1>Latency probe</h1><button id="b" onclick="document.getElementById('n').textContent = +document.getElementById('n').textContent + 1">+1</button> <span id="n">0</span></body></html>`;
const WORDS = `<!doctype html><html><head><title>Words</title><style>body{font:18px system-ui;margin:32px} td{padding:6px 14px;border-bottom:1px solid #ddd}</style></head>
<body><h1>Words to keep</h1><table><tr><td><b>since</b> 2020</td><td>depuis (un point de départ)</td></tr><tr><td><b>for</b> three years</td><td>depuis, pendant (une durée)</td></tr><tr><td>How long have you…?</td><td>Depuis combien de temps… ?</td></tr></table></body></html>`;

const room = await api('POST', '/rooms', { title: 'For or since (drive)', learner: 'Test learner' });
const slug = room.slug;
await api('POST', `/rooms/${slug}/tabs`, { title: 'Probe', html: PROBE });
const act = await api('POST', `/rooms/${slug}/tabs`, { title: 'For or since?', path: path.join(REPO, 'room/fixtures/for-since-contract.html'), show: false });
await api('POST', `/rooms/${slug}/tabs`, { title: 'Words', html: WORDS, show: false });
const brk = existsSync(path.join(REPO, 'room/fixtures/breakers/index.html')) ? await api('POST', `/rooms/${slug}/tabs`, { title: 'Breakers', path: path.join(REPO, 'room/fixtures/breakers/index.html'), show: false }) : null;
ok('a room with its tabs', room.learner_link.includes('#k=') && room.e2e, room.learner_link.replace(/#.*/, '#…'));

/* ---------- two Chromes ---------- */
const T = await browser({ port: PORTS, width: 1280, height: 820 });
const L = await browser({ port: PORTS + 1, width: PHONE ? 390 : 1100, height: PHONE ? 844 : 760 });
/* what crosses the relay, as each browser sent and received it: every data frame must be sealed (flag 1), or a part
   (flag 4) of a frame whose own flags, carried in its first part, say sealed; and no page text may be readable in it */
const wire = { frames: 0, text: 0, clear: [], readable: [], hosts: new Set(), kinds: {}, sent: { trainer: {}, learner: {} } };
const PLAIN = ['Harbourside', 'present perfect', 'Words to keep', 'Latency probe'];
for (const b of [T, L]) {
  await b.send('Network.enable');
  b.on((m) => {
    if (m.method === 'Network.webSocketCreated') wire.hosts.add(new URL(m.params.url).host);
    if (m.method !== 'Network.webSocketFrameSent' && m.method !== 'Network.webSocketFrameReceived') return;
    const r = m.params.response;
    if (m.method === 'Network.webSocketFrameSent') { const who = b === T ? 'trainer' : 'learner'; const k = r.opcode === 2 ? String.fromCharCode(Buffer.from(r.payloadData.slice(0, 4), 'base64')[0]) : 'text'; wire.sent[who][k] = (wire.sent[who][k] || 0) + 1; }
    if (r.opcode === 1) {
      wire.text++;
      const t = JSON.parse(r.payloadData).t;
      wire.kinds['text:' + t] = (wire.kinds['text:' + t] || 0) + 1;
      if (PLAIN.some((w) => r.payloadData.includes(w))) wire.readable.push(r.payloadData.slice(0, 120));
      return;
    }
    if (r.opcode !== 2) return;
    const u = Buffer.from(r.payloadData, 'base64');
    wire.frames++;
    const k = String.fromCharCode(u[0]);
    wire.kinds[k] = (wire.kinds[k] || 0) + 1;
    const part = u[2] & 4, first = part && new DataView(u.buffer, u.byteOffset).getUint16(7) === 0;
    const sealed = part ? (!first || (u[11] & 1)) : (u[2] & 1);
    if (!sealed) wire.clear.push(`${k} flags=${u[2]}`);
    if (PLAIN.some((w) => u.includes(Buffer.from(w)))) wire.readable.push(`${k} frame`);
  });
}
/* ---------- --phone: the learner's Chrome as an iPhone on 4G, touched, not clicked ---------- */
if (PHONE) {
  report.phone = { width: 390, height: 844, dpr: 3, latency_ms: 150, down_kbit_s: 4000, up_kbit_s: 3000 };
  await L.send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 3, mobile: true, screenWidth: 390, screenHeight: 844 });
  await L.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
  await L.send('Emulation.setEmitTouchEventsForMouse', { enabled: true, configuration: 'mobile' });
  await L.send('Emulation.setUserAgentOverride', { userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1', platform: 'iPhone' });
  await L.send('Network.emulateNetworkConditions', { offline: false, latency: 150, downloadThroughput: 4e6 / 8, uploadThroughput: 3e6 / 8, connectionType: 'cellular4g' });
  const finger = (type, at) => L.send('Input.dispatchTouchEvent', { type, touchPoints: at ? [{ x: Math.round(at.x), y: Math.round(at.y), id: 1, radiusX: 6, radiusY: 6, force: 1 }] : [] });
  L.click = async (x, y) => { await finger('touchStart', { x, y }); await wait(60); await finger('touchEnd'); };
  L.drag = async (from, to, steps = 12) => {
    await finger('touchStart', from); await wait(40);
    for (let i = 1; i <= steps; i++) { await finger('touchMove', { x: from.x + (to.x - from.x) * i / steps, y: from.y + (to.y - from.y) * i / steps }); await wait(25); }
    await finger('touchEnd');
  };
}
// the buttons on screen smaller than a finger (44 px: Apple's minimum; Google's is 48 dp)
const SMALL = (sel) => `[...document.querySelectorAll(${JSON.stringify(sel)})].filter((b) => b.offsetParent).map((b) => { const r = b.getBoundingClientRect(); return [b.textContent.trim() || b.getAttribute('aria-label'), Math.round(r.width), Math.round(r.height)]; }).filter(([, w, h]) => w < 44 || h < 44)`;
const sideways = () => L.evaluate('document.documentElement.scrollWidth - innerWidth');
const shot = async (b, name) => b.screenshot(path.join(OUT, name + '.png'));
let failed = false;
try {
  // Inside a Spark call the guest is shown the lesson as the host opens it, often before the host's page has reached
  // the relay: opened first here, it must wait and join by itself, with no form, once the trainer is there.
  const link = new URL(room.learner_link);
  await L.goto(`${link.origin}${link.pathname}?embed=1&name=Sam${link.hash}`);
  const early = await L.until(`window.__learner && document.getElementById('status').textContent === 'opening the lesson…' && document.getElementById('join').hidden`, 10000);
  await T.goto(`${room.trainer_url}?token=${token}`);
  const inCall = await L.until('__learner.conn && __learner.conn.id > 1 && document.body.classList.contains("embedded")', 15000) && await T.until('document.getElementById("who").textContent.includes("Sam")', 5000);
  ok('inside a call, the guest\'s lesson opened before the trainer\'s waits, then joins by itself with no form', early && inCall, `waited: ${!!early}, joined: ${!!inCall}`);
  ok('the trainer page connects to the relay', await T.until('window.__room && __room.conn && __room.conn.id === 1', 10000));
  ok('the trainer page drops the token from its address', !(await T.evaluate('location.search')).includes('token'));
  // then the learner's page as a link opens it, outside a call: the form, a name, Join
  await L.goto(room.learner_link);
  // a person waits for Join to be ready (the page shows before its scripts have run: on a phone, seconds)
  ok('the learner\'s page is ready to join', await L.until('window.__learner && !document.getElementById("joinBtn").disabled', 20000));
  report.learner_page_load = await L.evaluate(`(() => { const n = performance.getEntriesByType('navigation')[0], fcp = performance.getEntriesByName('first-contentful-paint')[0], rr = performance.getEntriesByType('resource').find((r) => r.name.includes('rrweb.js')); return { first_paint_ms: fcp && Math.round(fcp.startTime), ready_ms: Math.round(n.domContentLoadedEventEnd), rrweb_js_ms: rr && Math.round(rr.duration), transferred_kb: Math.round((n.transferSize + performance.getEntriesByType('resource').reduce((a, r) => a + r.transferSize, 0)) / 1024) }; })()`);
  if (PHONE) ok('the join page fits a 390 px screen: no sideways scrolling', (await sideways()) <= 0, JSON.stringify(report.learner_page_load));
  // on a phone the learner's ink tools fold behind Draw: opened first when they are not on screen
  const Ltool = async (sel) => { if (!(await L.rectOf(sel)) && await L.rectOf('#inkBtn')) await L.clickSel('#inkBtn'); return L.clickSel(sel); };
  await L.clickSel('#name'); await L.type('Sam');
  await L.clickSel('#joinBtn');
  ok('the learner joins from the link', await L.until('window.__learner && __learner.conn && __learner.conn.id > 1 && document.getElementById("join").hidden', 10000));
  ok('the trainer sees the learner', await T.until('document.getElementById("who").textContent.includes("Sam")', 5000));
  const ctl = async () => [await L.evaluate('document.getElementById("ctl").textContent'), await T.evaluate('document.getElementById("ctl").textContent')];
  ok('who has control, said at the top of both pages: the trainer, to begin with', (await ctl()).join(' | ') === 'Your trainer has control | You have control', (await ctl()).join(' | '));
  const mirrorDoc = 'document.querySelector(".rep.on iframe") && document.querySelector(".rep.on iframe").contentDocument';
  const joinedAt = Date.now();
  ok('the learner sees the first tab, mirrored', await L.until(`${mirrorDoc} && ${mirrorDoc}.querySelector("#b")`, 10000));
  report.join_to_first_tab_ms = Date.now() - joinedAt;
  if (PHONE) {
    report.phone.mirror_scale = await L.evaluate('Math.round(__learner.scale * 100) / 100');
    ok('the lesson fits a 390 px screen: no sideways scrolling', (await sideways()) <= 0, `the trainer's page shown at ${report.phone.mirror_scale}×`);
    ok('the trainer\'s tab takes the phone\'s shape, so its page is laid out for it (shown at 0.8× or more, not shrunk)', await L.until('__learner.scale >= 0.8', 5000), `${await L.evaluate('Math.round(__learner.scale * 100) / 100')}×`);
    report.phone.mirror_scale_laid_out = await L.evaluate('Math.round(__learner.scale * 100) / 100');
    report.phone.top_bar_px = await L.evaluate('Math.round(document.querySelector(".top").getBoundingClientRect().height)');
    const small = await L.evaluate(SMALL('.top button'));
    ok('every button on the phone is a finger\'s size: 44 px or more each way', small.length === 0, small.length ? JSON.stringify(small) : `the top bar ${report.phone.top_bar_px} px high`);
  }
  await shot(T, '01-trainer-probe'); await shot(L, '01-learner-probe');

  // The call itself is Spark Calls' now (calls/drive-shell.mjs drives the lesson inside it). Here:
  // the relay drops both pages (a redeploy does that), the trainer's first: the learner is told, and both come back.
  await T.evaluate('__room.conn.wait = 2500; __room.conn.ws.close()');
  const toldLeft = await L.until(`document.getElementById('waiting').textContent.includes('left for a moment')`, 4000);
  await L.evaluate('__learner.conn.ws.close()');
  const back = await T.until(`__room.conn.ws.readyState === 1 && document.getElementById('who').textContent.includes('Sam')`, 15000) && await L.until('__learner.conn.ws.readyState === 1', 15000);
  ok('the relay drops both pages: the learner is told the trainer left, and both come back', toldLeft && back, `told: ${!!toldLeft}`);

  /* coordinates: an element's centre in the tab (from the mirror, the same DOM), on each screen */
  const inTab0 = (sel, text) => L.evaluate(`(() => { const d = ${mirrorDoc}; const els = [...d.querySelectorAll(${JSON.stringify(sel)})]; const el = ${text ? `els.find((e) => e.textContent.trim() === ${JSON.stringify(text)})` : 'els[0]'}; if (!el) return null; const r = el.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2, vw: d.defaultView.innerWidth, vh: d.defaultView.innerHeight }; })()`);
  // on a phone a page is narrow and long (or wider than the screen): what is out of view, the learner swipes to
  const outOfView = (p) => p && (p.y < 20 || p.y > p.vh - 20 || p.x < 20 || p.x > p.vw - 20);
  const inTab = async (sel, text) => {
    let p = await inTab0(sel, text);
    for (let i = 0; PHONE && outOfView(p) && i < 12 && (await L.evaluate('document.body.classList.contains("has-control")')); i++) {
      const h = await L.rectOf('#hands');
      const fx = p.x > p.vw - 20 ? -0.4 : p.x < 20 ? 0.4 : 0, fy = p.y > p.vh - 20 ? -0.4 : p.y < 20 ? 0.4 : 0; // the finger's way
      const from = { x: h.left + h.w * (0.5 - fx / 2), y: h.top + h.h * (0.5 - fy / 2) };
      await L.drag(from, { x: from.x + h.w * fx, y: from.y + h.h * fy }, 8);
      await wait(300 + LAG * 3);
      p = await inTab0(sel, text);
    }
    return p;
  };
  const onTrainer = async (p) => { const f = await T.rectOf('#frames iframe.on'); return { x: Math.round(f.left + p.x), y: Math.round(f.top + p.y) }; };
  const onLearner = async (p) => { const r = await L.evaluate('(() => { const r = document.getElementById("hands").getBoundingClientRect(); return { left: r.left, top: r.top, s: __learner.scale }; })()'); return { x: Math.round(r.left + p.x * r.s), y: Math.round(r.top + p.y * r.s) }; };
  const watch = () => L.evaluate(`(() => { const d = ${mirrorDoc}; window.__seen = []; let last = d.querySelector('#n').textContent; window.__mo && __mo.disconnect(); window.__mo = new MutationObserver(() => { const v = d.querySelector('#n') && d.querySelector('#n').textContent; if (v !== last) { last = v; __seen.push([+v, Date.now()]); } }); __mo.observe(d, { subtree: true, childList: true, characterData: true }); return +last; })()`);

  /* ---------- latency: the trainer clicks, the learner sees ---------- */
  const b = await inTab('#b');
  const tb = await onTrainer(b);
  let n0 = await watch(), sent = [];
  for (let i = 0; i < SAMPLES; i++) { sent.push(Date.now()); await T.click(tb.x, tb.y); await wait(250 + LAG * 2); }
  await wait(500 + LAG * 2);
  let seen = await L.evaluate('__seen');
  const lat1 = seen.filter(([v]) => v > n0 && v - n0 <= sent.length).map(([v, at]) => at - sent[v - n0 - 1]);
  report.trainer_click_to_learner_ms = stats(lat1);
  ok('the trainer\'s clicks reach the learner\'s screen', lat1.length === SAMPLES, JSON.stringify(report.trainer_click_to_learner_ms));
  const rtt = [];
  for (let i = 0; i < 20; i++) rtt.push(await L.evaluate('__learner.probe()'));
  report.relay_round_trip_ms = stats(rtt.map((x) => Math.round(x * 10) / 10));

  /* ---------- control: the learner clicks, and sees it on their own screen ---------- */
  await T.clickSel('#control');
  ok('control handed to the learner', await L.until('document.body.classList.contains("has-control")', 5000));
  ok('who has control, said at the top of both pages: then the learner', (await L.until('document.getElementById("ctl").textContent === "You have control"', 3000)) && (await T.until('document.getElementById("ctl").textContent === "Sam has control"', 3000)), (await ctl()).join(' | '));
  const lb = await onLearner(b);
  n0 = await watch(); sent = [];
  for (let i = 0; i < SAMPLES; i++) { sent.push(Date.now()); await L.click(lb.x, lb.y); await wait(250 + LAG * 4); }
  await wait(600 + LAG * 4);
  seen = await L.evaluate('__seen');
  const lat2 = seen.filter(([v]) => v > n0 && v - n0 <= sent.length).map(([v, at]) => at - sent[v - n0 - 1]);
  report.learner_click_round_trip_ms = stats(lat2);
  ok('the learner\'s clicks change the trainer\'s page and come back', lat2.length === SAMPLES, JSON.stringify(report.learner_click_round_trip_ms));
  await shot(L, '02-learner-has-control');

  /* ---------- the activity, worked through by the learner ---------- */
  const tabBtn = async (title) => T.evaluate(`(() => { const b = [...document.querySelectorAll('#tabs button')].find((x) => x.textContent === ${JSON.stringify(title)}); const r = b.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()`);
  let at = await tabBtn('For or since?'); await T.click(at.x, at.y);
  ok('the learner follows the trainer to the activity', await L.until(`${mirrorDoc} && ${mirrorDoc}.querySelector('#go')`, 8000));
  await wait(300);
  const tap = async (sel, text) => { await wait(250 + LAG * 3); let p = await inTab(sel, text); for (const end = Date.now() + 3000; !p && Date.now() < end; await wait(100)) p = await inTab(sel, text); if (!p) throw new Error(`not in the mirror: ${sel} ${text || ''}`); const q = await onLearner(p); await L.click(q.x, q.y); };
  const typeIn = async (text) => { await wait(100); await L.type(text); };
  const mirrorText = (sel) => L.evaluate(`(() => { const e = ${mirrorDoc}.querySelector(${JSON.stringify(sel)}); return e ? e.textContent.trim() : null; })()`);
  await tap('#go'); // Commencer
  await tap('.opt', 'I have worked at Harbourside since three years.'); await tap('#go'); // ✗
  await wait(400); await shot(L, '03-learner-choice-wrong');
  await tap('#go'); await tap('.opt', 'I have worked at Harbourside for three years.'); await tap('#go'); await tap('#go'); // ✓, next
  await tap('input.gap');
  if (PHONE) ok('a tap on a field in the page gives the typing field the focus, in the tap (what opens a phone\'s keyboard)', (await L.evaluate('document.activeElement && document.activeElement.id')) === 'keys', await L.evaluate('document.activeElement && (document.activeElement.id || document.activeElement.tagName)'));
  await typeIn('since');
  const gaps = await L.evaluate(`[...${mirrorDoc}.querySelectorAll('input.gap')].length`);
  const g2 = await L.evaluate(`(() => { const r = [...${mirrorDoc}.querySelectorAll('input.gap')][1].getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()`);
  let q = await onLearner(g2); await L.click(q.x, q.y); await typeIn('since'); // the second is "for": one wrong
  await wait(300 + LAG * 3);
  const gapValues = `[...${mirrorDoc}.querySelectorAll('input.gap')].map((i) => i.value).join(',')`;
  const t0Typed = Date.now();
  await L.until(`${gapValues} === 'since,since'`, 4000);
  report.typed_visible_after_ms = Date.now() - t0Typed;
  const typed = await L.evaluate(gapValues);
  await shot(L, '03b-learner-typed');
  ok('the learner types into the page (into the trainer\'s copy, not the mirror)', typed === 'since,since' && (await L.evaluate('__learner.stats.sent.text')) >= 2, `${gaps} gaps: ${typed} ${JSON.stringify(await L.evaluate('({ sent: __learner.stats.sent, focus: document.activeElement && (document.activeElement.id || document.activeElement.tagName) })'))}`);
  await tap('#go'); await wait(300); await shot(L, '04-learner-cloze-wrong');
  if (PHONE) ok('a tap on a button does not (a phone\'s keyboard stays closed)', (await L.evaluate('document.activeElement && document.activeElement.id')) !== 'keys', await L.evaluate('document.activeElement && (document.activeElement.id || document.activeElement.tagName)'));
  await tap('#go'); // Réessayer: the wrong one is emptied
  q = await onLearner(g2); await wait(300); await L.click(q.x, q.y); await typeIn('for');
  await tap('#go'); await tap('#go');
  if (!(await L.until(`${mirrorDoc}.querySelectorAll('.bank .chip').length === 5`, 5000))) throw new Error('the order step never showed on the learner\'s screen');
  for (const c of ['How long', 'have you', 'lived', 'in Lyon?']) await tap('.bank .chip', c);
  await tap('#go'); await tap('#go');
  // sort: dragged, the way a mouse does it (wait for the sort step: the order step has one .dropzone too)
  if (!(await L.until(`${mirrorDoc}.querySelectorAll('.dropzone').length === 2 && ${mirrorDoc}.querySelectorAll('.bank .chip').length === 4`, 5000))) throw new Error('the sort step never showed on the learner\'s screen');
  await wait(200);
  // each zone measured just before its drag: on a narrow screen the zones move down as the bank empties
  const zoneAt = (i) => L.evaluate(`(() => { const r = [...${mirrorDoc}.querySelectorAll('.dropzone')][${i}].getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()`);
  for (const [word, zone] of [['two weeks', 0], ['a long time', 0], ['last Monday', 1], ['2019', 1]]) {
    await wait(300 + LAG * 3);
    const from = await onLearner(await inTab('.chip', word)), to = await onLearner(await zoneAt(zone));
    await L.drag(from, to, 14);
  }
  await wait(400 + LAG * 3);
  const sorted = await L.evaluate(`[...${mirrorDoc}.querySelectorAll('.dropzone')].map((z) => [...z.querySelectorAll('.chip')].map((c) => c.textContent.trim()).join('|'))`);
  ok('the learner drags in the page (pointer capture across the relay)', sorted.join(' / ') === 'two weeks|a long time / last Monday|2019', sorted.join(' / '));
  await shot(L, '05-learner-sorted');
  await tap('#go'); await tap('#go');
  await tap('input.field'); await typeIn('I have known Oliver since 2020.');
  await wait(200); await L.key('Enter', 'Enter', 13); // the page's own Enter handler checks it
  await wait(500 + LAG * 3);
  ok('Enter reaches the page', (await mirrorText('#bar')) !== null && /Suivant|Next|Continuer/i.test(await mirrorText('#go')), await mirrorText('#go'));
  await tap('#go');
  await wait(400); await shot(T, '06-trainer-feed'); await shot(L, '06-learner-speak');
  const feed = await T.evaluate('[...document.querySelectorAll("#feed li")].map((l) => l.className + " " + l.textContent)');
  ok('the trainer sees each answer as it is checked', feed.filter((l) => /✓|✗/.test(l)).length >= 7, `${feed.filter((l) => /✓|✗/.test(l)).length} answers in the feed`);

  /* ---------- a tap without control: shown where, said what, and how to ask ---------- */
  await T.clickSel('#control'); // taken back
  ok('control taken back', await L.until('!document.body.classList.contains("has-control")', 5000));
  await wait(300);
  const sentBefore = JSON.stringify(await L.evaluate('__learner.stats.sent'));
  const hr = await L.rectOf('#hands');
  const tapAt = { x: Math.round(hr.left + hr.w * 0.5), y: Math.round(hr.top + hr.h * 0.45) };
  await L.click(tapAt.x, tapAt.y);
  const fb = await L.evaluate(`(() => { const r = document.querySelector('.ripple'), t = document.getElementById('toast'); const rr = r && r.getBoundingClientRect(); return { ripple: rr ? [Math.round(rr.left + rr.width / 2), Math.round(rr.top + rr.height / 2)] : null, toast: !t.hidden && t.textContent, pulse: document.getElementById('ask').classList.contains('pulse') }; })()`);
  await shot(L, '07a-learner-tap-without-control');
  ok('a tap on the page without control: a ripple where the finger was, a line saying who has control and how to ask, and Ask for control pulses', fb.ripple && Math.abs(fb.ripple[0] - tapAt.x) <= 12 && Math.abs(fb.ripple[1] - tapAt.y) <= 12 && /trainer has control/.test(fb.toast) && /Ask for control/.test(fb.toast) && fb.pulse, JSON.stringify({ tap: tapAt, ...fb }));
  ok('... and nothing reaches the page', JSON.stringify(await L.evaluate('__learner.stats.sent')) === sentBefore);
  ok('the trainer sees that the learner tried', await T.until('[...document.querySelectorAll("#feed li")].some((l) => l.textContent.includes("Sam tried to use the page"))', 3000 + LAG * 4));

  /* ---------- ink, both ways: colours, the highlighter's sizes, the eraser ---------- */
  const inkPixels = 'window.__inkCount = (() => { const c = document.getElementById("ink"); if (!c.width) return 0; const d = c.getContext("2d").getImageData(0, 0, c.width, c.height).data; let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i]) n++; return n; })()';
  const pixelAt = (fx, fy) => `(() => { const c = document.getElementById("ink"); return [...c.getContext("2d").getImageData(Math.round(c.width * ${fx}), Math.round(c.height * ${fy}), 1, 1).data]; })()`;
  const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const near = (px, hex, tol = 40) => !!px && px[3] > 0 && rgb(hex).every((v, i) => Math.abs(v - px[i]) <= tol);
  const colours = (b) => b.evaluate(`(${b === T ? '__room' : '__learner'}.ink().strokes()).map((s) => s.color)`);
  const GREEN = '#2f9e44', PINK = '#ffa8a8';
  await T.clickSel('[data-tool="pen"]');
  ok('the pen offers six colours', (await T.evaluate('document.querySelectorAll("#palette:not([hidden]) [data-for=pen]:not([hidden]) .swatch").length')) === 6);
  await T.clickSel(`#palette .swatch[data-color="${GREEN}"]`);
  const st = await T.rectOf('#ink'); // the tab's box: on a phone's shape, a column in the stage
  await T.drag({ x: st.left + st.w * 0.2, y: st.top + st.h * 0.3 }, { x: st.left + st.w * 0.8, y: st.top + st.h * 0.3 }, 10);
  await wait(400 + LAG * 2);
  ok('the trainer\'s ink appears on the learner\'s screen', (await L.evaluate(inkPixels)) > 50, `${await L.evaluate(inkPixels)} pixels`);
  const lpx = await L.evaluate(pixelAt(0.5, 0.3));
  ok('in the colour the trainer chose', near(lpx, GREEN), `${lpx} for ${GREEN}`);
  await T.clickSel('[data-tool=""]');
  await Ltool('[data-tool="highlight"]');
  ok('the highlighter offers five colours and three sizes', (await L.evaluate('document.querySelectorAll("#palette:not([hidden]) [data-for=highlight]:not([hidden]) .swatch").length')) === 5 && (await L.evaluate('document.querySelectorAll("#palette:not([hidden]) .size").length')) === 3);
  if (PHONE) { const small = await L.evaluate(SMALL('#palette button')); ok('the colours and sizes are a finger\'s size too', small.length === 0, JSON.stringify(small)); }
  await L.clickSel(`#palette .swatch[data-color="${PINK}"]`); await L.clickSel('#palette .size[data-size="l"]');
  const lr = await L.rectOf('#ink');
  const before = await T.evaluate(inkPixels);
  await L.drag({ x: lr.left + lr.w * 0.2, y: lr.top + lr.h * 0.6 }, { x: lr.left + lr.w * 0.8, y: lr.top + lr.h * 0.6 }, 10);
  await wait(400 + LAG * 2);
  ok('the learner\'s ink appears on the trainer\'s screen', (await T.evaluate(inkPixels)) > before + 50, `${before} → ${await T.evaluate(inkPixels)} pixels`);
  const band = await T.evaluate(`(() => { const c = document.getElementById("ink"), x = Math.round(c.width * 0.5); const d = c.getContext("2d").getImageData(x, 0, 1, c.height).data; let n = 0; for (let y = Math.round(c.height * 0.45); y < Math.round(c.height * 0.75); y++) if (d[y * 4 + 3]) n++; return { rows: n, thick: Math.round(c.width * 0.04) }; })()`);
  const tpx = await T.evaluate(pixelAt(0.5, 0.6));
  ok('in the colour and the thickness the learner chose', near(tpx, PINK) && band.rows >= band.thick * 0.75 && band.rows <= band.thick * 1.3, `${tpx} for ${PINK}; ${band.rows} px thick for ${band.thick}`);
  await shot(T, '07-trainer-ink'); await shot(L, '07-learner-ink');
  // the eraser: the learner erases the trainer's line (a short stroke down across it), the trainer the learner's (a click)
  await Ltool('[data-tool="erase"]');
  await L.drag({ x: lr.left + lr.w * 0.5, y: lr.top + lr.h * 0.25 }, { x: lr.left + lr.w * 0.5, y: lr.top + lr.h * 0.35 }, 6);
  await wait(400 + LAG * 2);
  const gone = async (fy, hex, keep) => { const r = []; for (const b of [L, T]) { const c = await colours(b), px = await b.evaluate(pixelAt(0.5, fy)); r.push(!c.includes(hex) && (!keep || c.includes(keep)) && px[3] === 0); } return r; };
  let g = await gone(0.3, GREEN, PINK);
  ok('the learner erases the trainer\'s stroke: gone from both screens, the other kept', g.every(Boolean), `learner, trainer: ${g}`);
  await T.clickSel('[data-tool="erase"]');
  await T.click(Math.round(st.left + st.w * 0.5), Math.round(st.top + st.h * 0.6));
  await wait(400 + LAG * 2);
  g = await gone(0.6, PINK);
  ok('the trainer erases the learner\'s stroke: gone from both screens', g.every(Boolean), `learner, trainer: ${g}`);
  await Ltool('[data-tool=""]');
  await T.clickSel('[data-tool="pen"]'); // and a line that stays
  await T.drag({ x: st.left + st.w * 0.2, y: st.top + st.h * 0.5 }, { x: st.left + st.w * 0.8, y: st.top + st.h * 0.55 }, 10);
  await T.clickSel('[data-tool=""]');
  await wait(400 + LAG * 2);
  await shot(T, '07b-trainer-erased'); await shot(L, '07b-learner-erased');

  /* ---------- the word list, the notes ---------- */
  at = await tabBtn('Words'); await T.click(at.x, at.y);
  ok('the learner follows to the word list', await L.until(`${mirrorDoc} && ${mirrorDoc}.body.textContent.includes('Words to keep')`, 8000));
  ok('the ink stays with its tab', (await L.evaluate(inkPixels)) === 0);
  at = await tabBtn('Notes'); await T.click(at.x, at.y);
  await T.clickSel('[data-field="homework"]'); await T.type('Write 5 sentences with for and since.');
  ok('the trainer\'s homework reaches the learner', await L.until('document.querySelector(\'#notes [data-field="homework"]\').value.includes("5 sentences")', 5000));
  await L.clickSel('#notes [data-field="learner"]'); await L.type('Ask about "since when" questions.');
  ok('the learner\'s own notes reach the trainer', await T.until('document.querySelector(\'[data-field="learner"]\').value.includes("since when")', 5000));
  await shot(T, '08-trainer-notes'); await shot(L, '08-learner-notes');
  if (brk) {
    at = await tabBtn('Breakers'); await T.click(at.x, at.y);
    await L.until(`${mirrorDoc} && ${mirrorDoc}.querySelector('#breakers')`, 8000);
    await wait(2500);
    report.breakers = await L.evaluate(`(() => { const d = ${mirrorDoc}; const out = {}; const c = d.querySelector('canvas'); if (c) { const x = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let n = 0; for (let i = 3; i < x.length; i += 4) if (x[i]) n++; out.canvas_pixels = n; } const f = d.querySelector('#same'); out.same_origin_iframe = !!(f && f.contentDocument && f.contentDocument.body && f.contentDocument.body.textContent.includes('inside')); const x2 = d.querySelector('#cross'); out.cross_origin_iframe = x2 ? (x2.contentDocument ? x2.contentDocument.body.innerHTML.length : 'no document') : 'missing'; out.video = !!d.querySelector('video'); out.audio = !!d.querySelector('audio'); out.font = getComputedStyle(d.querySelector('#font')).fontFamily; out.font_loaded = [...d.fonts].map((f) => f.family + ':' + f.status); return out; })()`);
    await shot(T, '09-trainer-breakers'); await shot(L, '09-learner-breakers');
    // a canvas paused while hidden must move again once shown: a still picture would be the join's snapshot alone
    const canvasPrint = () => L.evaluate(`(() => { const c = ${mirrorDoc}.querySelector('canvas'); if (!c) return 0; const x = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let h = 0; for (let i = 0; i < x.length; i += 4) h = (h * 31 + x[i] + 3 * x[i + 1] + 7 * x[i + 2]) % 1000000007; return h; })()`);
    const print1 = await canvasPrint(); await wait(1500 + LAG * 2); const print2 = await canvasPrint();
    ok('a canvas hidden since its tab was added animates on the learner\'s screen once the tab is shown', report.breakers.canvas_pixels > 100 && print1 !== print2, `${report.breakers.canvas_pixels} pixels; ${print1 === print2 ? 'the same picture 1.5 s apart' : 'moving'}`);
    // what the learner can do there, with control
    await T.clickSel('#control');
    await L.until('document.body.classList.contains("has-control")', 5000);
    let p = await onLearner(await inTab('#sel')); await L.click(p.x, p.y);
    ok('a <select>: the learner gets their own list', await L.until('document.getElementById("picker") && document.getElementById("picker").options.length === 2', 3000));
    const opt = await L.evaluate('(() => { const l = document.getElementById("picker"); const r = l.getBoundingClientRect(); const h = r.height / l.size; return { x: Math.round(r.left + 20), y: Math.round(r.top + h * 1.5) }; })()');
    await L.click(opt.x, opt.y);
    ok('a <select>: the choice reaches the trainer\'s copy', await L.until(`${mirrorDoc}.querySelector('#sel').value === 'since'`, 3000), await L.evaluate(`${mirrorDoc}.querySelector('#sel').value`));
    p = await onLearner(await inTab('.hover'));
    if (!PHONE) for (const dx of [-30, -10, 0]) { await L.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: p.x + dx, y: p.y, button: 'none' }); await wait(60); }
    report.breakers.learner_hover = await L.until(`${mirrorDoc}.querySelector('.hover').classList.contains(':hover')`, 2000);
    p = await onLearner(await inTab('#scroll'));
    if (PHONE) await L.drag({ x: p.x, y: p.y + 25 }, { x: p.x, y: p.y - 25 }, 8); // a swipe up, as a thumb does
    else await L.send('Input.dispatchMouseEvent', { type: 'mouseWheel', x: p.x, y: p.y, deltaX: 0, deltaY: 120 });
    ok(PHONE ? 'the learner swipes a box in the page to scroll it' : 'the learner scrolls a box in the page', await L.until(`${mirrorDoc}.querySelector('#scroll').scrollTop > 0`, 3000));
    await tap('#say'); await tap('#playB'); await tap('#playA');
    ok('sound the page makes reaches the learner (speech, new Audio)', await L.until('__learner.stats.sounds.say >= 1 && __learner.stats.sounds.src >= 1', 3000), JSON.stringify(await L.evaluate('__learner.stats.sounds')));
    report.breakers.audio_element_playing_in_mirror = await L.until(`(() => { const a = ${mirrorDoc}.querySelector('#a'); return !a.paused || a.currentTime > 0; })()`, 3000);
    report.breakers.learner_sounds = await L.evaluate('__learner.stats.sounds');
    await shot(L, '09b-learner-breakers-control');
    await T.clickSel('#control');
    await L.until('!document.body.classList.contains("has-control")', 5000);
  }

  /* ---------- Add a tab: a picture, a PDF a page at a time, a sound, a YouTube video ---------- */
  if (!process.argv.includes('--no-add')) {
    const files = path.join(OUT, 'files'); mkdirSync(files, { recursive: true });
    writeFileSync(path.join(files, 'Map of the town.png'), readFileSync(path.join(OUT, '01-trainer-probe.png')));
    writeFileSync(path.join(files, 'Reading.pdf'), minimalPdf(3));
    writeFileSync(path.join(files, 'Listen.wav'), sineWav(12));
    // the file is picked the way a person picks it: the menu, then the Mac's file dialog (caught here, answered with the file)
    await T.send('DOM.enable'); await T.send('Page.setInterceptFileChooserDialog', { enabled: true });
    const pick = async (item, file) => {
      const chosen = new Promise((res) => { const off = T.on((m) => { if (m.method === 'Page.fileChooserOpened') { off(); res(m.params); } }); setTimeout(() => res(null), 5000); });
      await T.clickSel('#add'); await T.clickSel(`[data-add="${item}"]`);
      const c = await chosen;
      if (!c) throw new Error(`no file dialog from the menu's ${item}`);
      await T.send('DOM.setFileInputFiles', { files: [path.join(files, file)], backendNodeId: c.backendNodeId });
    };
    const tabList = '[...__room.tabs.values()]';
    const tabCount = () => T.evaluate(`${tabList}.length`);
    const activeTitle = () => T.evaluate('(__room.tabs.get(__room.active) || {}).title');
    // a place in the trainer's own copy of the tab (another origin, on purpose): found in the learner's mirror, the same page
    const inTrainerTab = async (sel) => { const p = await L.evaluate(`(() => { const e = ${mirrorDoc} && ${mirrorDoc}.querySelector(${JSON.stringify(sel)}); if (!e) return null; const r = e.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2, left: r.left }; })()`); if (!p) return null; const f = await T.evaluate(`(() => { const f = document.querySelector('#frames iframe.on'), r = f.getBoundingClientRect(); return { left: r.left, top: r.top, k: r.width / (f.offsetWidth || r.width) }; })()`); return { x: Math.round(f.left + p.x * f.k), y: Math.round(f.top + p.y * f.k), left: Math.round(f.left + p.left * f.k), k: f.k }; }; // a phone's tab is zoomed up on the trainer's side

    await T.clickSel('#add');
    const items = await T.evaluate('[...document.querySelectorAll("#addMenu [data-add]")].filter((b) => b.offsetParent).map((b) => b.dataset.add).join(",")');
    ok('"+ Add a tab" opens a menu: an activity, a YouTube video, a PDF, a picture, a sound or a film', items === 'page,youtube,pdf,image,media', items);
    await shot(T, '12-trainer-add-menu');
    await T.key('Escape');
    ok('Escape closes it', await T.until('document.getElementById("addMenu").hidden', 2000));

    // a picture
    let n0 = await tabCount();
    await pick('image', 'Map of the town.png');
    ok('a picture becomes a tab of its own, shown to both', await T.until(`${tabList}.length === ${n0 + 1}`, 10000) && (await activeTitle()) === 'Map of the town', await activeTitle());
    const pic = await L.until(`(() => { const d = ${mirrorDoc}; const i = d && d.querySelector('img'); return i && i.complete && i.naturalWidth > 0 && i.getBoundingClientRect().width > 50 && d.querySelector('meta[name="spark-tab"]').content; })()`, 15000);
    ok('the learner sees the picture', pic === 'image', String(pic));
    await shot(L, '12-learner-picture');

    // a PDF, a page at a time, the ink on its page
    n0 = await tabCount();
    await pick('pdf', 'Reading.pdf');
    ok('a PDF becomes a tab', await T.until(`${tabList}.length === ${n0 + 1} && ${tabList}.pop().source === "pdf"`, 20000), await activeTitle());
    const pageSaid = () => L.evaluate(`(() => { const d = ${mirrorDoc}; const e = d && d.querySelector('#at'); return e && e.textContent; })()`);
    ok('the learner sees its first page', await L.until(`(() => { const d = ${mirrorDoc}; const e = d && d.querySelector('#at'); const i = d && d.querySelector('#pg img.on'); return e && e.textContent === 'Page 1 of 3' && i && i.complete && i.naturalWidth > 0; })()`, 15000), await pageSaid());
    await T.clickSel('[data-tool="pen"]');
    const pr = await T.rectOf('#ink');
    await T.drag({ x: pr.left + pr.w * 0.3, y: pr.top + pr.h * 0.4 }, { x: pr.left + pr.w * 0.7, y: pr.top + pr.h * 0.4 }, 10);
    await T.clickSel('[data-tool=""]');
    ok('ink on page 1 reaches the learner', await L.until(`(${inkPixels}) > 50`, 3000 + LAG * 4), `${await L.evaluate(inkPixels)} pixels`);
    let nx = await inTrainerTab('#next'); await T.click(nx.x, nx.y);
    const turned = await L.until(`(() => { const d = ${mirrorDoc}; const e = d && d.querySelector('#at'); return e && e.textContent === 'Page 2 of 3'; })()`, 5000 + LAG * 4);
    await wait(500 + LAG * 2);
    const offPage = [await L.evaluate(inkPixels), await T.evaluate(inkPixels)];
    ok('the trainer turns the page: the learner turns with them, and page 1\'s ink is not on page 2', turned && offPage[0] === 0 && offPage[1] === 0, `${await pageSaid()}; ink on page 2: learner ${offPage[0]}, trainer ${offPage[1]} pixels`);
    await shot(L, '13-learner-pdf-page-2');
    nx = await inTrainerTab('#prev'); await T.click(nx.x, nx.y);
    ok('and back on page 1, its ink is there again, on both', (await L.until(`(() => { const d = ${mirrorDoc}; return d.querySelector('#at').textContent === 'Page 1 of 3'; })()`, 5000)) && (await L.until(`(${inkPixels}) > 50`, 3000)) && (await T.until(`(${inkPixels}) > 50`, 3000)), `learner ${await L.evaluate(inkPixels)}, trainer ${await T.evaluate(inkPixels)} pixels`);
    if (PHONE) ok('the PDF fits the phone: no sideways scrolling', (await sideways()) <= 0);

    // a sound: sent once, inside the page; the trainer plays it, the learner hears it from their own speakers
    n0 = await tabCount();
    await pick('media', 'Listen.wav');
    ok('a sound becomes a tab', await T.until(`${tabList}.length === ${n0 + 1} && ${tabList}.pop().source === "audio"`, 10000), await activeTitle());
    await L.until(`(() => { const d = ${mirrorDoc}; const a = d && d.querySelector('audio'); return a && a.readyState >= 1; })()`, 10000);
    const au = await inTrainerTab('audio');
    await T.click(Math.round(au.left + 20 * au.k), au.y); // the play button, at the left of the player
    const lPlaying = await L.until(`(() => { const a = ${mirrorDoc}.querySelector('audio'); return a && !a.paused && a.currentTime > 0.3; })()`, 5000 + LAG * 4);
    ok('the trainer plays the sound: it plays on the learner\'s side', lPlaying, `learner: ${JSON.stringify(await L.evaluate(`(() => { const a = ${mirrorDoc}.querySelector('audio'); return a && { paused: a.paused, t: Math.round(a.currentTime * 10) / 10 }; })()`))}`);
    await T.click(au.left + 20, au.y);
    ok('and pauses with the trainer', await L.until(`${mirrorDoc}.querySelector('audio').paused`, 4000 + LAG * 4));

    // a YouTube video: each side plays it from YouTube, kept in step through the room's state
    if (!process.argv.includes('--no-youtube')) {
      n0 = await tabCount();
      await T.clickSel('#add'); await T.clickSel('[data-add="youtube"]');
      ok('the YouTube item asks for its link', await T.until('!document.getElementById("ytForm").hidden && document.activeElement.id === "ytUrl"', 2000));
      await T.type('https://www.youtube.com/watch?v=aqz-KE-bpKQ'); await T.clickSel('#ytForm button[type=submit]');
      ok('a YouTube link becomes a tab', await T.until(`${tabList}.length === ${n0 + 1} && ${tabList}.pop().kind === "youtube" && __room.active === ${tabList}.pop().n`, 10000));
      const ytRep = '([...__learner.reps.values()].find((r) => r.yt) || { yt: {}, el: { classList: { contains: () => false } } })';
      ok('the learner gets a YouTube player of their own, for that video', await L.until(`${ytRep} && ${ytRep}.yt.f.src.includes('youtube-nocookie.com/embed/aqz-KE-bpKQ') && ${ytRep}.el.classList.contains('on')`, 8000));
      const heard = await T.until('[...__room.tabs.values()].find((t) => t.yt).yt.heard', 20000) && await L.until(`${ytRep}.yt.heard`, 20000);
      ok('both players answer (YouTube reached)', heard, heard ? '' : 'no answer from YouTube: is there a network?');
      if (heard) {
        await wait(1500);
        const yr = await T.rectOf('#frames iframe.yt.on');
        await T.click(yr.x, yr.y); // YouTube's own play button, in the middle
        const tp = await T.until('[...__room.tabs.values()].find((t) => t.yt).yt.playing', 15000);
        const lp = await L.until(`${ytRep}.yt.state === 1`, 15000 + LAG * 4);
        ok('the trainer plays it: it plays on the learner\'s side', tp && lp, `trainer playing: ${!!tp}; learner's player state ${await L.evaluate(`${ytRep}.yt.state`)}; hint shown: ${await L.evaluate(`!${ytRep}.yt.tap.hidden`)}`);
        await shot(T, '14-trainer-youtube'); await shot(L, '14-learner-youtube');
        await wait(3000);
        const drift = await L.evaluate(`(() => { const y = ${ytRep}.yt; return y.t + (y.state === 1 ? (Date.now() - y.at) / 1000 * y.rate : 0); })()`) - await T.evaluate('(() => { const y = [...__room.tabs.values()].find((t) => t.yt).yt; return y.t + (y.playing ? (Date.now() - y.at) / 1000 * y.rate : 0); })()');
        ok('the two stay within 2 s of each other', Math.abs(drift) < 2, `${Math.round(drift * 100) / 100} s apart`);
        await T.click(yr.x, yr.y);
        ok('and pause with the trainer', await T.until('![...__room.tabs.values()].find((t) => t.yt).yt.playing', 8000) && await L.until(`${ytRep}.yt.state === 2`, 8000 + LAG * 4), `learner's player state ${await L.evaluate(`${ytRep}.yt.state`)}`);
        // and again: a paused player stays paused on a seek (YouTube starts only an unstarted one so), it must be told to play
        await wait(1000);
        await T.click(yr.x, yr.y);
        ok('and play on again with the trainer', await T.until('[...__room.tabs.values()].find((t) => t.yt).yt.playing', 8000) && await L.until(`${ytRep}.yt.state === 1`, 8000 + LAG * 4), `learner's player state ${await L.evaluate(`${ytRep}.yt.state`)}`);
        await T.click(yr.x, yr.y);
        await T.until('![...__room.tabs.values()].find((t) => t.yt).yt.playing', 8000);
      }
    }
    await T.send('Page.setInterceptFileChooserDialog', { enabled: false });
  }

  /* ---------- a lesson at a person's pace: what reaches the relay (each frame a request on Cloudflare's free plan) ---------- */
  if (PACE > 0) {
    at = await tabBtn('Probe'); await T.click(at.x, at.y);
    await L.until(`${mirrorDoc} && ${mirrorDoc}.querySelector('#b')`, 8000);
    await wait(1000);
    const count = () => JSON.parse(JSON.stringify(wire.sent));
    const c0 = count(), t0 = Date.now();
    const fr = await T.rectOf('#frames iframe.on'), lh = await L.rectOf('#hands');
    const pb = await onTrainer(await inTab('#b'));
    const sec = (n) => t0 + n * 1000 * PACE / 60; // the script below is a minute, stretched to --pace seconds
    const moveFor = async (b, box, until, every) => { let i = 0; while (Date.now() < until) { const a = i++ / 9; await b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: Math.round(box.left + box.w * (0.3 + 0.25 * Math.cos(a))), y: Math.round(box.top + box.h * (0.4 + 0.2 * Math.sin(a))), button: 'none' }); await wait(every); } };
    const at0 = async (n) => { const d = sec(n) - Date.now(); if (d > 0) await wait(d); };
    // 0-15 s: the trainer's mouse wanders over the page while they talk, and they click once
    await moveFor(T, { left: fr.left, top: fr.top, w: fr.w, h: fr.h }, sec(7), 40); await T.click(pb.x, pb.y);
    await moveFor(T, { left: fr.left, top: fr.top, w: fr.w, h: fr.h }, sec(15), 40);
    // 15-30 s: the learner points at something ("this one?"), on a computer; a phone has no pointer to show
    if (!PHONE) await moveFor(L, { left: lh.left, top: lh.top, w: lh.w, h: lh.h }, sec(30), 40); else await at0(30);
    // 30-40 s: the trainer clicks twice more, with a little movement
    await moveFor(T, { left: fr.left, top: fr.top, w: fr.w, h: fr.h }, sec(33), 40); await T.click(pb.x, pb.y);
    await at0(37); await T.click(pb.x, pb.y); await at0(40);
    // 40-55 s: the learner has control and clicks three times, moving between
    await T.clickSel('#control'); await L.until('document.body.classList.contains("has-control")', 5000);
    const lb2 = await onLearner(await inTab('#b'));
    for (const n of [43, 47, 51]) { if (!PHONE) await moveFor(L, { left: lb2.x - 60, top: lb2.y - 30, w: 120, h: 60 }, sec(n), 40); else await at0(n); await L.click(lb2.x, lb2.y); }
    await at0(55); await T.clickSel('#control');
    // 55-60 s: the learner writes a line in their notes, a key at a time
    at = await tabBtn('Notes'); await T.click(at.x, at.y);
    await L.until('!document.getElementById("notes").hidden', 5000);
    await L.clickSel('#notes [data-field="learner"]');
    for (const ch of ' Ask about how long.') { await L.type(ch); await wait(Math.max(20, (sec(60) - Date.now()) / 25)); }
    await at0(60);
    const c1 = count(), mins = (Date.now() - t0) / 60000;
    const diff = (who) => Object.fromEntries(Object.keys(c1[who]).map((k) => [k, (c1[who][k] || 0) - (c0[who][k] || 0)]).filter(([, v]) => v));
    const tr = diff('trainer'), le = diff('learner'), sum = (o) => Object.values(o).reduce((a, v) => a + v, 0);
    const perMin = (sum(tr) + sum(le)) / mins;
    report.paced = { seconds: Math.round(mins * 60), trainer_sent: tr, learner_sent: le, frames_per_minute: Math.round(perMin), frames_per_lesson_hour: Math.round(perMin * 60), free_plan_lesson_hours_a_day: Math.round(100000 / (perMin * 60) * 10) / 10 };
    console.log('paced:', JSON.stringify(report.paced));
    ok('a busy minute sends under 280 frames to the relay (6 or more lesson-hours a day on Cloudflare\'s free plan)', perMin < 280, `${Math.round(perMin)} frames/min: ${report.paced.free_plan_lesson_hours_a_day} h a day`);
  }

  /* ---------- volume, then the end ---------- */
  report.trainer_sent = await T.evaluate('({ bytes: __room.conn.bytesOut, frames: __room.conn.framesOut, seconds: Math.round((Date.now() - performance.timeOrigin) / 1000) })');
  at = await tabBtn('For or since?'); await T.click(at.x, at.y);
  await wait(500);
  // ten seconds of nobody doing anything: what the room costs at rest (the Breakers tab, hidden, keeps animating)
  const idle0 = await T.evaluate('({ b: __room.conn.bytesOut, f: __room.conn.framesOut, t: Date.now() })');
  await wait(IDLE * 1000);
  const idle1 = await T.evaluate('({ b: __room.conn.bytesOut, f: __room.conn.framesOut, t: Date.now() })');
  report.idle_per_minute = { bytes: Math.round((idle1.b - idle0.b) * 60000 / (idle1.t - idle0.t)), frames: Math.round((idle1.f - idle0.f) * 60000 / (idle1.t - idle0.t)), seconds: IDLE };
  if (brk) ok('an animated canvas in a hidden tab costs nothing at rest (under 20 KB a minute)', report.idle_per_minute.bytes < 20000, `${Math.round(report.idle_per_minute.bytes / 1024)} KB/min, ${report.idle_per_minute.frames} frames/min`);
  await T.clickSel('#end'); await T.clickSel('#end');
  ok('the lesson ends and the pack is written', await T.until('window.__roomPack && __roomPack.folder', 20000));
  const pack = await T.evaluate('__roomPack');
  report.pack = pack;
  ok('the learner is told the lesson ended', await L.until('document.body.classList.contains("over")', 5000));
  const R = JSON.parse(readFileSync(path.join(pack.folder, 'room.json'), 'utf8'));
  const actTab = R.tabs.find((t) => t.title === 'For or since?');
  const results = JSON.parse(readFileSync(path.join(pack.folder, actTab.folder, 'results.json'), 'utf8')).results;
  report.results = results.map((r) => `${r.id} ${r.type} ${r.ok ? '✓' : '✗'} given=${JSON.stringify(r.given)} expected=${JSON.stringify(r.expected)}`);
  ok('the pack has the answers, wrong ones with what was written', results.some((r) => !r.ok && JSON.stringify(r.given).includes('since') && JSON.stringify(r.expected).includes('for')), report.results.join(' | '));
  const fin = JSON.parse(readFileSync(path.join(pack.folder, actTab.folder, 'final.json'), 'utf8'));
  ok('the pack has each tab\'s final state', fin.state && fin.state.step >= 5, JSON.stringify(fin.state));
  const notes = readFileSync(path.join(pack.folder, 'notes.md'), 'utf8');
  ok('the pack has the notes, both sides', notes.includes('5 sentences') && notes.includes('since when'));
  const ink = JSON.parse(readFileSync(path.join(pack.folder, R.tabs.find((t) => t.title === 'For or since?').folder, 'annotations.json'), 'utf8')).ops;
  const begins = ink.filter((o) => o.op === 'begin'), erased = ink.filter((o) => o.op === 'erase');
  ok('the pack has the ink: each stroke whole, its colour, and what was erased', begins.length === 3 && erased.length === 2 && begins.every((o) => o.color && ink.some((p) => p.op === 'pts' && p.id === o.id)) && begins.some((o) => o.size === 'l'),
    `${ink.length} ops: ${Object.entries(ink.reduce((a, o) => ((a[o.op] = (a[o.op] || 0) + 1), a), {})).map(([k, v]) => k + ' ' + v).join(', ')}`);
  report.wire = { hosts: [...wire.hosts], data_frames: wire.frames, text_frames: wire.text, kinds: wire.kinds };
  ok('the relay carries only sealed frames: no data frame in clear, no page text readable on the wire', wire.frames > 50 && !wire.clear.length && !wire.readable.length, `${wire.frames} data frames, ${wire.text} text; clear: ${wire.clear.slice(0, 5).join(', ') || 'none'}; readable: ${wire.readable.slice(0, 3).join(' | ') || 'none'}`);
  if (RELAY) ok('both pages talk to that relay and nothing else', wire.hosts.size === 1 && wire.hosts.has(new URL(RELAY).host) && room.learner_link.startsWith(RELAY), [...wire.hosts].join(', '));
  report.pack_bytes = Number(execFileSync('du', ['-sk', pack.folder]).toString().split('\t')[0]) * 1024;
  report.events = R.tabs.map((t) => {
    const evs = JSON.parse(readFileSync(path.join(pack.folder, t.folder, 'events.json'), 'utf8'));
    const list = Array.isArray(evs) ? evs : evs.events;
    const size = (e) => Buffer.byteLength(JSON.stringify(e));
    const canvas = list.filter((e) => e.type === 3 && e.data && e.data.source === 9);
    const span = list.length > 1 ? (list[list.length - 1].timestamp - list[0].timestamp) / 60000 : 0;
    return { title: t.title, events: list.length, bytes: list.reduce((a, e) => a + size(e), 0), snapshot_bytes: list.filter((e) => e.type === 2).reduce((a, e) => a + size(e), 0), canvas_bytes: canvas.reduce((a, e) => a + size(e), 0), minutes: Math.round(span * 100) / 100 };
  });

  /* ---------- a relay that will not let the room in: the trainer is told, plainly ---------- */
  await api('POST', '/settings', { room_relay: 'https://127.0.0.1:9' }); // nothing listens there
  const dead = await api('POST', '/rooms', { title: 'Relay down (drive)' });
  await T.goto(`${dead.trainer_url}?token=${token}`);
  ok('a relay that refuses: the trainer\'s page says so, and what to do', await T.until('!document.getElementById("relayDown").hidden && document.getElementById("relayDown").textContent.includes("midnight UTC")', 20000), (await T.evaluate('document.getElementById("relayDown").textContent')).slice(0, 90));
  await shot(T, '11-trainer-relay-down');
  await api('POST', '/settings', { room_relay: RELAY || null });

  /* ---------- the replay, from disk ---------- */
  const V = await browser({ port: PORTS + 2, width: 1280, height: 820 });
  try {
    await V.goto('file://' + path.join(pack.folder, 'replay.html'));
    ok('the replay opens from the folder', await V.until('window.__replay && document.querySelectorAll(".answers li").length > 0', 10000));
    const first = results.find((r) => !r.ok);
    await V.evaluate(`__replay.seek(${first.at + 0.5}, false)`);
    await wait(800);
    // seen, not only there: the frame has a size on screen and the page's button is inside the visible stage
    const seen = `(() => { const f = document.querySelector(".rep.on iframe"); const go = f && f.contentDocument && f.contentDocument.querySelector("#go");
      if (!go || !(f.getBoundingClientRect().width > 100)) return false; const r = go.getBoundingClientRect(); return r.width > 0 && r.bottom <= +f.getAttribute("height") && go.textContent.trim(); })()`;
    const shownGo = await V.until(seen, 5000);
    ok('the replay shows the activity at a wrong answer', !!shownGo, String(shownGo));
    const zero = R.tabs.filter((t) => JSON.parse(readFileSync(path.join(pack.folder, t.folder, 'events.json'), 'utf8')).events.some((e) => e.type === 4 && !(e.data.width && e.data.height)));
    ok('no tab was recorded at 0×0 (a page loaded before its frame had a size)', zero.length === 0, zero.map((t) => t.title).join(', '));
    await V.screenshot(path.join(OUT, '10-replay.png'));
    // the replay's ink, just before the eraser and just after
    const replayInk = async (t) => { await V.evaluate(`__replay.seek(${t}, false)`); await wait(800); return V.evaluate(inkPixels); };
    const e1 = erased[0].at, e2 = erased[1].at, last = begins[2].at;
    const inkBefore = await replayInk(e1 - 0.2), inkAfter = await replayInk((e2 + last) / 2);
    ok('the replay draws the ink and takes away what was erased', inkBefore > 50 && inkAfter === 0, `${inkBefore} pixels before the eraser, ${inkAfter} after`);
    await V.evaluate('__replay.seek(1, false)'); await wait(800);
    await V.screenshot(path.join(OUT, '10-replay-start.png'));
    const problems = V.problems.filter((p) => !/favicon/.test(p));
    ok('the replay runs without errors', problems.length === 0, problems.join(' | '));
  } finally { if (!process.argv.includes('--keep')) await V.close(); }
  report.trainer_problems = T.problems; report.learner_problems = L.problems;
} catch (err) {
  failed = true;
  console.error(err);
  console.error('learner:', JSON.stringify(await L.evaluate('({ stats: __learner.stats, reps: [...__learner.reps.keys()], ready: [...__learner.reps.values()].map((r) => r.ready), state: __learner.state, html: document.getElementById("mirror").innerHTML.slice(0, 400) })').catch((e) => String(e))));
  console.error('learner problems:', L.problems.slice(0, 10), 'trainer problems:', T.problems.slice(0, 10));
  await shot(T, 'zz-trainer-failed').catch(() => {}); await shot(L, 'zz-learner-failed').catch(() => {});
} finally {
  report.checks = checks;
  writeFileSync(path.join(OUT, 'drive.json'), JSON.stringify(report, null, 2));
  console.log(`\n${checks.filter((c) => c.ok).length}/${checks.length} checks; report and screenshots in ${OUT}`);
  if (!process.argv.includes('--keep')) { await T.close(); await L.close(); engine.kill(); rmSync(work, { recursive: true, force: true }); }
  else console.log(`kept: trainer ${room.trainer_url}?token=${token}\n      learner ${room.learner_link}`);
}
process.exit(failed || checks.some((c) => !c.ok) ? 1 : 0);
