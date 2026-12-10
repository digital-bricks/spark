#!/usr/bin/env node
/**
 * The lesson room's relay on this Mac: the same protocol as the Cloudflare Worker (core.mjs), for development,
 * for the tests, and for a lesson with a learner on the same Wi-Fi. Node's standard library only.
 *
 *   node room/relay/node.mjs [--port 8788] [--lan] [--delay <ms>] [--stats] [--print]
 *
 *   GET  /r/<room>          the learner's page (the key is in the link's #fragment, which the browser never sends)
 *   GET  /web/<file>        its scripts;  /vendor/rrweb.js, /vendor/rrweb.css: rrweb 2.2.0's replayer
 *   GET  /health            {ok, rooms}
 *   GET  /stats/<room>      with --stats only: frames and bytes per kind (no content: the relay has none to give)
 *   WS   /ws/<room>         the room (core.mjs)
 *
 * --lan listens on every interface, so a phone or a second computer on the same network can join: that is plain
 * http, which is not a "secure context", so browsers there have no WebCrypto and the room runs without end-to-end
 * encryption (the engine makes such rooms with e2e off). --delay holds every frame back that long, to try a lesson
 * at an internet's latency on one machine. --print writes one JSON line {port, host} when listening, for the engine.
 */
import { createHash } from 'node:crypto';
import { readFileSync, existsSync } from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { Room, isRoomId } from './core.mjs';
import { accept } from './ws.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const RRWEB = path.join(ROOT, 'node_modules', 'rrweb', 'dist');

export const LEARNER_CSP = [
  "default-src 'none'",
  "script-src 'self'",                       // the page's own code, nothing else: rrweb's replay never runs a tab's scripts
  "connect-src 'self' ws: wss:",
  "style-src 'self' 'unsafe-inline' https: data:", // a tab's own styles, as the trainer's page has them (Google Fonts…)
  "font-src 'self' https: data:",
  "img-src 'self' https: data: blob:",
  "media-src 'self' https: data: blob:",
  "frame-src 'self' about: blob: https://www.youtube-nocookie.com", // rrweb's replay frame; a YouTube tab's player
  "base-uri 'none'",
  "form-action 'none'",
  "frame-ancestors 'none'",
].join('; ');
export const OWN_CSP = [ // the same string as lesson.mjs's OWN_CSP: a learner's own copy of an activity (§11k)
  'sandbox allow-scripts allow-forms',
  "default-src 'none'",
  "script-src 'unsafe-inline' 'unsafe-eval' https:",
  "style-src 'unsafe-inline' https: data:",
  "font-src https: data:",
  "img-src https: data: blob:",
  "media-src https: data: blob:",
  "connect-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
  "frame-ancestors 'self'",
].join('; ');

const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.mjs': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8' };
const WEB_FILES = new Set(['learner.js', 'common.js', 'ink.js', 'room.css']);

export function startRelay({ port = 8788, host = '127.0.0.1', delay = 0, stats = false, log = () => {} } = {}) {
  const rooms = new Map();
  const hash = async (s) => createHash('sha256').update(s).digest('hex');
  const room = (id) => {
    let r = rooms.get(id);
    if (!r || r.closed) { r = new Room(id, { hash, log }); rooms.set(id, r); }
    return r;
  };
  // forget a room nobody has been in for an hour (a lesson that ended without "End" included)
  const sweep = setInterval(() => {
    const now = Date.now();
    for (const [id, r] of rooms) {
      if (!r.empty) r.seen = now;
      else if (r.closed || now - (r.seen || now) > 3600e3) rooms.delete(id);
      else r.seen ||= now;
    }
  }, 60e3);
  sweep.unref();

  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://x');
    const parts = url.pathname.split('/').filter(Boolean);
    const send = (status, body, type = 'text/plain; charset=utf-8', extra = {}) => {
      res.writeHead(status, { 'Content-Type': type, 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', ...extra });
      res.end(body);
    };
    if (req.method !== 'GET') return send(405, 'GET only');
    if (parts[0] === 'r' && parts.length === 2 && isRoomId(parts[1])) {
      return send(200, readFileSync(path.join(ROOT, 'web', 'learner.html')), TYPES['.html'], { 'Content-Security-Policy': LEARNER_CSP });
    }
    if (parts[0] === 'own' && parts.length === 1) return send(200, readFileSync(path.join(ROOT, 'web', 'own.html')), TYPES['.html'], { 'Content-Security-Policy': OWN_CSP });
    if (parts[0] === 'web' && parts.length === 2 && WEB_FILES.has(parts[1])) {
      return send(200, readFileSync(path.join(ROOT, 'web', parts[1])), TYPES[path.extname(parts[1])]);
    }
    if (parts[0] === 'vendor' && parts[1] === 'rrweb.js') return send(200, readFileSync(path.join(RRWEB, 'rrweb.umd.min.cjs')), TYPES['.js']);
    if (parts[0] === 'vendor' && parts[1] === 'rrweb.css') return send(200, readFileSync(path.join(RRWEB, 'style.min.css')), TYPES['.css']);
    if (parts[0] === 'health') return send(200, JSON.stringify({ ok: true, rooms: rooms.size }), 'application/json');
    if (stats && parts[0] === 'stats' && isRoomId(parts[1])) {
      const r = rooms.get(parts[1]);
      return send(r ? 200 : 404, JSON.stringify(r ? { ...r.stats, peers: r.peers.size } : { error: 'no such room' }), 'application/json');
    }
    send(404, 'not here');
  });

  server.on('upgrade', (req, socket, head) => {
    const parts = new URL(req.url, 'http://x').pathname.split('/').filter(Boolean);
    if (parts[0] !== 'ws' || !isRoomId(parts[1])) return socket.end('HTTP/1.1 404 Not Found\r\n\r\n');
    const ws = accept(req, socket, head);
    if (!ws) return;
    const out = delay > 0 ? (d) => setTimeout(() => ws.send(d), delay) : (d) => ws.send(d);
    // a held frame must still go out before the close that follows it, as on a real socket
    const h = room(parts[1]).connect(out, delay > 0 ? (code, why) => setTimeout(() => ws.close(code, why), delay) : (code, why) => ws.close(code, why));
    ws.on('message', (d, binary) => (delay > 0 ? setTimeout(() => (binary ? h.binary(d) : h.text(d)), delay) : binary ? h.binary(d) : h.text(d)));
    ws.on('close', () => h.gone());
    ws.on('error', () => {});
  });

  return new Promise((resolve) => server.listen(port, host, () => resolve({ server, port: server.address().port, rooms })));
}

if (process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1])) {
  const arg = (name, dflt) => { const i = process.argv.indexOf(name); return i > 0 ? process.argv[i + 1] : dflt; };
  const has = (name) => process.argv.includes(name);
  if (!existsSync(RRWEB)) { console.error('rrweb is missing: run `npm ci` in room/'); process.exit(1); }
  const host = has('--lan') ? '0.0.0.0' : '127.0.0.1';
  const { port } = await startRelay({ port: Number(arg('--port', 8788)), host, delay: Number(arg('--delay', 0)), stats: has('--stats'), log: has('--print') ? () => {} : console.log });
  if (has('--print')) console.log(JSON.stringify({ port, host }));
  else console.log(`relay on http://${host === '0.0.0.0' ? '<this Mac on the network>' : host}:${port}${has('--delay') ? ` (each frame held ${arg('--delay')} ms)` : ''}`);
  if (has('--stop-with-stdin')) { process.stdin.on('end', () => process.exit(0)); process.stdin.resume(); }
}
