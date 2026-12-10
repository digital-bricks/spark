/**
 * Pulled from tutorials/cdp.mjs (origin: _library/prefabs/cdp-headless-gate-driver), unchanged.
 * P123 — a small CDP driver for the gate and for looking at the page: headless Chrome on its own profile and port,
 * one page, `evaluate`, `click`, `drag`, `type`, `screenshot`. Node's own WebSocket (22+), no dependency.
 *
 *   import { browser } from './cdp.mjs';
 *   const b = await browser({ port: 9333 }); await b.goto(url); await b.evaluate('1+1'); await b.close();
 */
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

// The call's checks (drive.mjs): a fake camera and microphone, allowed without asking; the two Chromes' own addresses
// in the clear (not mDNS names, which two headless Chromes cannot resolve), and the loopback address among them,
// because a VPN on this Mac (utun, 10.5.0.2) drops UDP sent to the Mac's own LAN address (2026-12-07): only 127.0.0.1 gets through.
export async function browser({ port = 9333, width = 1440, height = 900, chrome = process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' } = {}) {
  if (!existsSync(chrome)) throw new Error(`no Chrome at ${chrome}`);
  // Node 22 has a global WebSocket; checked before Chrome starts, so an older Node leaves no headless Chrome behind
  if (typeof WebSocket === 'undefined') throw new Error(`the gate needs Node 22 or later (this is ${process.version}); see .nvmrc`);
  const profile = mkdtempSync(join(tmpdir(), 'nodegx-studio-chrome-'));
  const proc = spawn(chrome, ['--headless=new', '--mute-audio', `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`, '--no-first-run', '--no-default-browser-check', '--use-mock-keychain', '--hide-scrollbars', '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--disable-features=WebRtcHideLocalIpsWithMdns', '--allow-loopback-in-peer-connection', `--window-size=${width},${height}`, 'about:blank'], { stdio: 'ignore' });
  try {
    return await attach({ port, width, height, onClose: async () => { proc.kill(); await wait(200); rmSync(profile, { recursive: true, force: true }); } });
  } catch (err) {
    proc.kill();
    throw err;
  }
}

/**
 * The same driver on a page that something else started — the desktop app's window (`electron --remote-debugging-port`).
 * `close` closes the connection only, unless `onClose` says more. `width`/`height` set the page's viewport when given.
 */
/** `match`: which page target to attach to (the desktop app's window has its tab strip as a page of its own). */
export async function attach({ port, width, height, onClose, match = () => true } = {}) {
  if (typeof WebSocket === 'undefined') throw new Error(`the gate needs Node 22 or later (this is ${process.version}); see .nvmrc`);
  let target;
  for (let i = 0; i < 80 && !target; i++) {
    await wait(250);
    try {
      target = await new Promise((res, rej) => http.get({ host: '127.0.0.1', port, path: '/json/list' }, (r) => { let b = ''; r.on('data', (d) => (b += d)); r.on('end', () => { try { res(JSON.parse(b).find((t) => t.type === 'page' && match(t))); } catch (e) { rej(e); } }); }).on('error', rej));
    } catch { /* not up yet */ }
  }
  if (!target) throw new Error(`no page on the debugging port ${port}`);
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  let seq = 0;
  const waiting = new Map();
  const listeners = new Set();
  ws.onmessage = (m) => {
    const msg = JSON.parse(m.data);
    if (msg.id && waiting.has(msg.id)) { const { ok, no } = waiting.get(msg.id); waiting.delete(msg.id); msg.error ? no(new Error(msg.error.message)) : ok(msg.result); }
    else for (const l of listeners) l(msg);
  };
  // P125 — every call has an answer or an error: a page whose main thread is stuck never answers Runtime.evaluate, and
  // `until`'s own limit is only read between answers, so `check:editor` once sat in `rebuilt(n0)` for good after a step
  // failed under load. 60 s is twice the longest wait the gate asks for (`rebuilt`, 30 s of short evaluates).
  const SEND_MS = 60000;
  const send = (method, params = {}) => new Promise((ok, no) => {
    const id = ++seq;
    const timer = setTimeout(() => { waiting.delete(id); no(new Error(`CDP ${method} had no answer in ${SEND_MS / 1000} s: the page's main thread is stuck${params.expression ? ` (on ${String(params.expression).slice(0, 120)})` : ''}`)); }, SEND_MS);
    waiting.set(id, { ok: (v) => { clearTimeout(timer); ok(v); }, no: (e) => { clearTimeout(timer); no(e); } });
    ws.send(JSON.stringify({ id, method, params }));
  });
  const problems = [];
  listeners.add((m) => {
    if (m.method === 'Runtime.exceptionThrown') problems.push((m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text).split('\n')[0]);
    if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') problems.push(m.params.args.map((a) => a.value ?? a.description).join(' ').slice(0, 300));
  });
  await send('Runtime.enable');
  await send('Page.enable');
  if (width && height) await send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false });
  const evaluate = async (expression) => {
    const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result.value;
  };
  const mouse = (type, x, y, extra = {}) => send('Input.dispatchMouseEvent', { type, x, y, button: 'left', clickCount: 1, ...extra });
  const b = {
    send, evaluate, problems,
    /** Every protocol event, as it arrives (Fetch.requestPaused and the like); returns the way to stop listening. */
    on: (fn) => { listeners.add(fn); return () => listeners.delete(fn); },
    goto: (url) => send('Page.navigate', { url }),
    waitTitle: async (pred, ms = 40000) => { const t = Date.now(); let title = ''; while (Date.now() - t < ms) { title = await evaluate('document.title').catch(() => ''); if (pred(title)) return title; await wait(200); } throw new Error(`title stayed "${title}"`); },
    until: async (expr, ms = 8000) => { const t = Date.now(); let v = await evaluate(expr); while (!v && Date.now() - t < ms) { await wait(120); v = await evaluate(expr); } return v; },
    rectOf: (sel) => evaluate(`(() => { const el = document.querySelector(${JSON.stringify(sel)}); if (!el) return null; el.scrollIntoView?.({ block: 'nearest' }); const r = el.getBoundingClientRect(); return r.width ? { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2), w: r.width, h: r.height, left: r.left, top: r.top } : null; })()`),
    click: async (x, y) => { await mouse('mouseMoved', x, y, { button: 'none' }); await mouse('mousePressed', x, y, { buttons: 1 }); await mouse('mouseReleased', x, y, { buttons: 0 }); },
    clickSel: async (sel) => { const at = await b.rectOf(sel); if (!at) throw new Error(`nothing on screen at ${sel}`); await b.click(at.x, at.y); return at; },
    drag: async (from, to, steps = 12) => {
      await mouse('mouseMoved', from.x, from.y, { button: 'none' });
      await mouse('mousePressed', from.x, from.y, { buttons: 1 });
      for (let i = 1; i <= steps; i++) { await mouse('mouseMoved', Math.round(from.x + (to.x - from.x) * i / steps), Math.round(from.y + (to.y - from.y) * i / steps), { buttons: 1 }); await wait(25); }
      await mouse('mouseReleased', to.x, to.y, { buttons: 0 });
    },
    type: async (text) => { await send('Input.insertText', { text }); },
    key: async (key, code = key, vk) => { for (const type of ['keyDown', 'keyUp']) await send('Input.dispatchKeyEvent', { type, key, code, windowsVirtualKeyCode: vk }); },
    screenshot: async (file) => { const r = await send('Page.captureScreenshot', { format: 'png' }); writeFileSync(file, Buffer.from(r.data, 'base64')); return file; },
    close: async () => { try { ws.close(); } catch {} await onClose?.(); }
  };
  return b;
}
