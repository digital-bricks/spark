/**
 * The lesson room on a Cloudflare Worker: its routes and its Durable Object, shared by two Workers so they
 * cannot drift apart. room/relay/worker.mjs is the room's own relay (spark-room-relay); calls/worker.js is Spark Calls'
 * relay, which carries the room inside a call: the same learner's page, the same sealed frames.
 *
 *   GET  /r/<room>          the learner's page, with node.mjs's LEARNER_CSP (test/worker.mjs checks the two are equal)
 *   GET  /web/<file>        learner.js, common.js, ink.js, room.css;  /vendor/rrweb.js, /vendor/rrweb.css: rrweb 2.2.0
 *   WS   /ws/<room>         the room: the Durable Object named by the room id
 *   the lesson's pack, shared after the lesson by the trainer, sealed by Spark (web/pack.js):
 *   GET  /p/<room>          the learner's "Your lesson" page (the pack's replay, opened in the browser with the link's key)
 *   PUT  /pack/<room>/<gen>/<part>   trainer: a sealed part of a new upload (Authorization: Bearer <trainer key>)
 *   POST /pack/<room>/<gen>          trainer: that upload is whole: {expires (ms), parts:[names]}; it replaces the last
 *   GET  /pack/<room>                learner or trainer: {gen, expires, parts:{name: bytes}}, or 404 (none, or expired)
 *   GET  /pack/<room>/<gen>/<part>   learner or trainer: the sealed part
 *   DELETE /pack/<room>              trainer: revoke: every byte of it deleted
 *
 * The static files are bundled into the Worker as text modules (each wrangler.toml's [[rules]]), so nothing is fetched
 * at run time. /vendor/* needs `npm ci` in room/ first (node_modules/rrweb).
 */
import { Room, isRoomId } from './core.mjs';

import LEARNER_HTML from '../web/learner.html';
import OWN_HTML from '../web/own.html';
import LEARNER_JS from '../web/learner.js';
import REPLAY_HTML from '../web/replay.html';
import REPLAY_JS from '../web/replay.js';
import PACK_JS from '../web/pack.js';
import YOURS_JS from '../web/yours.js';
import COMMON_JS from '../web/common.js';
import INK_JS from '../web/ink.js';
import ROOM_CSS from '../web/room.css';
import RRWEB_JS from '../node_modules/rrweb/dist/rrweb.umd.min.cjs';
import RRWEB_CSS from '../node_modules/rrweb/dist/style.min.css';

// The same string as node.mjs's LEARNER_CSP (node.mjs reads files from disk, so a Worker cannot import it).
export const LEARNER_CSP = [
  "default-src 'none'",
  "script-src 'self'",
  "connect-src 'self' ws: wss:",
  "style-src 'self' 'unsafe-inline' https: data:",
  "font-src 'self' https: data:",
  "img-src 'self' https: data: blob:",
  "media-src 'self' https: data: blob:",
  "frame-src 'self' about: blob: https://www.youtube-nocookie.com",
  "base-uri 'none'",
  "form-action 'none'",
  "frame-ancestors 'none'",
].join('; ');

// A learner's own copy of an activity: the empty page it is written into. Sandboxed by its policy as
// well as by the learner's frame (an origin of its own); its inline scripts may run, nothing may connect. The same
// string as node.mjs's OWN_CSP.
export const OWN_CSP = [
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

const HTML = 'text/html; charset=utf-8', JS = 'text/javascript; charset=utf-8', CSS = 'text/css; charset=utf-8';
const WEB = { 'learner.js': [LEARNER_JS, JS], 'common.js': [COMMON_JS, JS], 'ink.js': [INK_JS, JS], 'room.css': [ROOM_CSS, CSS],
  'replay.js': [REPLAY_JS, JS], 'pack.js': [PACK_JS, JS], 'yours.js': [YOURS_JS, JS] };
// The pack's own replay page (web/replay.html, as the pack folder has it), its files from this relay, its data from
// yours.js, which fetches the sealed pack, opens it with the link's key and then starts replay.js
const YOURS_HTML = REPLAY_HTML
  .replace('href="replay/room.css"', 'href="/web/room.css"').replace('href="replay/rrweb.css"', 'href="/vendor/rrweb.css"')
  .replace('<script src="replay/rrweb.js"></script>', '<script src="/vendor/rrweb.js"></script>')
  .replace('<script src="replay/ink.js"></script>', '<script src="/web/ink.js"></script>')
  .replace('<script src="replay/data.js"></script>', '<script src="/web/pack.js"></script>')
  .replace('<script src="replay/replay.js"></script>', '<script src="/web/yours.js"></script>');
const VENDOR = { 'rrweb.js': [RRWEB_JS, JS], 'rrweb.css': [RRWEB_CSS, CSS] };
const FORGET_AFTER = 24 * 3600e3; // a room nobody has been in for a day is deleted (its auth hashes, the lot)
// An ended lesson keeps its two auth hashes this long (or until its shared pack expires, if later), so its trainer can
// still share the pack (once the call is transcribed, say) and its learner read it; they let no one into the lesson.
const KEEP_AFTER_END = 30 * 24 * 3600e3;
export const PACK_MAX_DAYS = 90;
export const PART_MAX = 95 * 1024 * 1024;  // a part in one request: under the Workers' 100 MB request body
export const PACK_MAX = 100 * 1024 * 1024; // a whole pack: what the trainer may tick (the call's sound) stays under it
const CHUNK = 120 * 1024;                  // one storage value (a Durable Object's: 128 KiB at most)
const PACK_PART = /^[a-z0-9-]{1,24}$/, PACK_GEN = /^[A-Za-z0-9_-]{8,32}$/;

export function send(status, body, type = 'text/plain; charset=utf-8', extra = {}) {
  return new Response(body, { status, headers: { 'Content-Type': type, 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', ...extra } });
}


/** The room's answer to a request, or null when the path is not the room's. `ancestors`: who may frame the learner's
 *  page ('none' on the room's own relay; 'self' on Spark Calls', whose guest page shows it as the call's lesson tile). */
export function lessonRoute(request, env, { binding = 'ROOMS', ancestors = "'none'" } = {}) {
  const parts = new URL(request.url).pathname.split('/').filter(Boolean);
  if (parts[0] === 'pack' && parts.length >= 2 && parts.length <= 4 && isRoomId(parts[1])) {
    return env[binding].get(env[binding].idFromName(parts[1])).fetch(request);
  }
  if (request.method !== 'GET') return null;
  if (parts[0] === 'p' && parts.length === 2 && isRoomId(parts[1])) {
    return send(200, YOURS_HTML, HTML, { 'Content-Security-Policy': LEARNER_CSP });
  }
  if (parts[0] === 'ws' && parts.length === 2 && isRoomId(parts[1])) {
    if (request.headers.get('Upgrade')?.toLowerCase() !== 'websocket') return send(426, 'a WebSocket, please');
    return env[binding].get(env[binding].idFromName(parts[1])).fetch(request);
  }
  if (parts[0] === 'r' && parts.length === 2 && isRoomId(parts[1])) {
    return send(200, LEARNER_HTML, HTML, { 'Content-Security-Policy': LEARNER_CSP.replace("frame-ancestors 'none'", `frame-ancestors ${ancestors}`) });
  }
  if (parts[0] === 'own' && parts.length === 1) return send(200, OWN_HTML, HTML, { 'Content-Security-Policy': OWN_CSP });
  if (parts[0] === 'web' && parts.length === 2 && WEB[parts[1]]) return send(200, ...WEB[parts[1]]);
  if (parts[0] === 'vendor' && parts.length === 2 && VENDOR[parts[1]]) return send(200, ...VENDOR[parts[1]]);
  return null;
}

/**
 * One room. Its sockets are accepted with `server.accept()`, not the hibernation API: simpler, and the protocol keeps
 * its peers in memory (core.mjs's Room), which hibernation would throw away. The cost: the object stays in memory, and
 * is billed for duration, for as long as any socket is open (a lesson's length).
 * Storage holds only the room's two auth hashes (so a restart does not let someone else claim the room) and, once the
 * trainer ends it, a tombstone. An alarm a day after the last peer leaves deletes all of it. An ended lesson keeps its
 * two hashes as `kept` (KEEP_AFTER_END), only to let its trainer share its pack and its learner read it: the pack's
 * parts, sealed by Spark, in values of CHUNK bytes (`c:<gen>:<part>:<n>`, sizes in `s:<gen>:<part>`), and `pack`
 * {gen, expires, parts, at}. An expired pack is deleted by an alarm, and refused before then if the alarm is late.
 */
export class RoomObject {
  constructor(state) {
    this.state = state;
    this.room = null;
    state.blockConcurrencyWhile(async () => {
      this.auth = (await state.storage.get('auth')) || null;
      this.ended = (await state.storage.get('ended')) || false;
    });
  }

  async fetch(request) {
    if (new URL(request.url).pathname.startsWith('/pack/')) return this.packRequest(request);
    const id = new URL(request.url).pathname.split('/').filter(Boolean)[1];
    if (!this.room || this.room.id !== id) {
      this.room = new Room(id, {
        hash: async (s) => [...new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s)))].map((b) => b.toString(16).padStart(2, '0')).join(''),
        stored: this.auth,
        store: async (auth) => { this.auth = auth; await this.state.storage.put('auth', auth); },
      });
      if (this.ended) this.room.closed = true;
    }
    const room = this.room;
    const [client, server] = Object.values(new WebSocketPair());
    server.accept();
    // binary frames as ArrayBuffers: from compatibility date 2026 on, Workers give a Blob by default, as browsers do
    // (calls/worker.js is dated 2026-11-01; a Blob reached core.mjs as an empty frame, and no tab ever showed)
    try { server.binaryType = 'arraybuffer'; } catch { /* older runtimes: ArrayBuffers already */ }
    let order = Promise.resolve(); // a Blob, should one still come, is read in turn, so frames keep their order
    await this.state.storage.deleteAlarm();
    const h = room.connect(
      (d) => { try { server.send(d); } catch { /* already closed */ } },
      (code, why) => { try { server.close(code, why); } catch { /* already closed */ } },
    );
    server.addEventListener('message', (e) => {
      if (typeof e.data === 'string') {
        h.text(e.data);
        if (room.closed && !this.ended) { // the trainer ended the lesson: keep only a tombstone until the alarm
          this.ended = true;
          // the hashes no longer let anyone in; they are kept to share the pack (KEEP_AFTER_END), never to join
          if (this.auth) this.state.storage.put('kept', { trainer: this.auth.trainer, learner: this.auth.learner, until: Date.now() + KEEP_AFTER_END });
          this.auth = null;
          this.state.storage.delete('auth');
          this.state.storage.put('ended', true);
          this.state.storage.setAlarm(Date.now() + FORGET_AFTER);
        }
      } else if (e.data instanceof ArrayBuffer) h.binary(new Uint8Array(e.data));
      else if (ArrayBuffer.isView(e.data)) h.binary(new Uint8Array(e.data.buffer, e.data.byteOffset, e.data.byteLength));
      else if (e.data && typeof e.data.arrayBuffer === 'function') { const b = e.data; order = order.then(() => b.arrayBuffer()).then((buf) => h.binary(new Uint8Array(buf))); }
    });
    let gone = false;
    const bye = () => {
      if (gone) return;
      gone = true;
      h.gone();
      if (room.empty) this.state.storage.setAlarm(Date.now() + FORGET_AFTER);
    };
    server.addEventListener('close', () => { bye(); try { server.close(1000); } catch { /* already closed */ } });
    server.addEventListener('error', bye);
    return new Response(null, { status: 101, webSocket: client });
  }

  async alarm() {
    if (this.room && !this.room.empty) return; // someone came back; the next leave sets a new alarm
    const now = Date.now(), kept = await this.state.storage.get('kept'), pack = await this.state.storage.get('pack');
    if (pack && pack.expires <= now) await this.dropPack();
    if (kept && kept.until > now) return this.rearm(); // an ended lesson, kept for its pack
    await this.state.storage.deleteAll();
    this.room = null;
    this.auth = null;
    this.ended = false;
  }

  /** The next thing to forget: the pack's expiry, or the end of what an ended lesson keeps. */
  async rearm() {
    const kept = await this.state.storage.get('kept'), pack = await this.state.storage.get('pack');
    const next = Math.min(...[kept?.until, pack?.expires].filter(Number.isFinite));
    if (Number.isFinite(next)) await this.state.storage.setAlarm(next);
  }

  // ------------------------------------------------------------------------------------------------ the shared pack

  /** Who is asking: 'trainer', 'learner' or null, by the hashes an ended lesson kept. */
  async who(request) {
    const kept = await this.state.storage.get('kept');
    const given = (request.headers.get('Authorization') || '').replace(/^Bearer\s+/i, '');
    if (!kept || kept.until <= Date.now() || given.length < 16 || given.length > 200) return null;
    const h = [...new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(given)))].map((b) => b.toString(16).padStart(2, '0')).join('');
    return h === kept.trainer ? 'trainer' : h === kept.learner ? 'learner' : null;
  }

  /** The pack, unless it has expired (then it is deleted now, whatever the alarm). */
  async livePack() {
    const pack = await this.state.storage.get('pack');
    if (pack && pack.expires <= Date.now()) { await this.dropPack(); return null; }
    return pack || null;
  }

  /** Every part of every upload, and the pack's record: a revoke, an expiry. */
  async dropPack() {
    await this.dropKeys('c:', () => true);
    await this.dropKeys('s:', () => true);
    await this.state.storage.delete('pack');
  }

  /** The keys under a prefix that `which(key)` picks, a page at a time (a page of chunks is 64 × 120 KiB in memory). */
  async dropKeys(prefix, which) {
    let after;
    for (;;) {
      const got = await this.state.storage.list({ prefix, limit: 64, ...(after ? { startAfter: after } : {}) });
      if (!got.size) return;
      const keys = [...got.keys()];
      after = keys[keys.length - 1];
      const drop = keys.filter(which);
      if (drop.length) await this.state.storage.delete(drop);
    }
  }

  async packRequest(request) {
    const json = (status, value) => send(status, JSON.stringify(value), 'application/json');
    const [, , gen, part] = new URL(request.url).pathname.split('/').filter(Boolean);
    if (!this.ended) return json(409, { error: 'the lesson has not ended: its pack is shared after it' });
    const who = await this.who(request);
    if (!who) return json(403, { error: "not this lesson's key" });
    const m = request.method;
    if (m === 'GET' && !gen) {
      const pack = await this.livePack();
      return pack ? json(200, { gen: pack.gen, expires: pack.expires, parts: pack.parts, at: pack.at }) : json(404, { error: 'nothing shared from this lesson', ended: true });
    }
    if (m === 'GET' && gen && part) {
      const pack = await this.livePack();
      if (!pack || pack.gen !== gen || !(part in pack.parts)) return json(404, { error: 'not in the pack shared now' });
      return this.readPart(gen, part, pack.parts[part]);
    }
    if (who !== 'trainer') return json(403, { error: 'only the trainer shares or revokes the pack' });
    if (m === 'DELETE' && !gen) {
      await this.dropPack();
      await this.rearm();
      return json(200, { revoked: true });
    }
    if (!gen || !PACK_GEN.test(gen)) return json(400, { error: 'an upload id, please' });
    if (m === 'PUT' && part) {
      if (!PACK_PART.test(part)) return json(400, { error: 'a part is named in a–z, 0–9 and -' });
      return this.writePart(request, gen, part);
    }
    if (m === 'POST' && !part) {
      let body;
      try { body = await request.json(); } catch { return json(400, { error: 'JSON, please' }); }
      const now = Date.now(), expires = Number(body.expires);
      if (!Number.isFinite(expires) || expires <= now || expires > now + PACK_MAX_DAYS * 24 * 3600e3 + 3600e3) return json(400, { error: `expires: a time within ${PACK_MAX_DAYS} days` });
      const names = Array.isArray(body.parts) ? body.parts.map(String) : [];
      if (!names.includes('manifest')) return json(400, { error: 'parts: the names uploaded, the manifest among them' });
      const sizes = {};
      for (const name of names) {
        const size = await this.state.storage.get(`s:${gen}:${name}`);
        if (typeof size !== 'number') return json(400, { error: `${name}: not uploaded` });
        sizes[name] = size;
      }
      const total = Object.values(sizes).reduce((a, b) => a + b, 0);
      if (total > PACK_MAX) return json(413, { error: `the pack is ${total} bytes; ${PACK_MAX} at most` });
      const pack = { gen, expires, parts: sizes, at: now };
      await this.state.storage.put('pack', pack);
      // the last upload's parts, and what an upload left half-done, go now
      await this.dropKeys('c:', (k) => { const [, g, p] = k.split(':'); return g !== gen || !(p in sizes); });
      await this.dropKeys('s:', (k) => { const [, g, p] = k.split(':'); return g !== gen || !(p in sizes); });
      const kept = await this.state.storage.get('kept');
      if (kept && kept.until < expires) await this.state.storage.put('kept', { ...kept, until: expires });
      await this.rearm();
      return json(201, { gen, expires, parts: sizes, bytes: total });
    }
    return json(405, { error: 'not a pack request' });
  }

  /** A part, from the request's body to values of CHUNK bytes as it comes (a part can be 95 MB: never all in memory). */
  async writePart(request, gen, part) {
    const json = (status, value) => send(status, JSON.stringify(value), 'application/json');
    const prefix = `c:${gen}:${part}:`;
    await this.dropKeys(prefix, () => true); // the same part sent again
    if (!request.body) return json(400, { error: 'a part, please' });
    const reader = request.body.getReader();
    let buf = new Uint8Array(CHUNK), fill = 0, n = 0, size = 0, batch = {};
    const put = async (force) => {
      const count = Object.keys(batch).length;
      if (count && (force || count >= 32)) { await this.state.storage.put(batch); batch = {}; }
    };
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.length;
      if (size > PART_MAX) {
        reader.cancel().catch(() => {});
        await this.dropKeys(prefix, () => true);
        return json(413, { error: `a part is ${PART_MAX} bytes at most` });
      }
      let at = 0;
      while (at < value.length) {
        const take = Math.min(CHUNK - fill, value.length - at);
        buf.set(value.subarray(at, at + take), fill);
        fill += take; at += take;
        if (fill === CHUNK) { batch[prefix + String(n++).padStart(5, '0')] = buf; buf = new Uint8Array(CHUNK); fill = 0; await put(false); }
      }
    }
    if (fill) batch[prefix + String(n++).padStart(5, '0')] = buf.slice(0, fill);
    await put(true);
    await this.state.storage.put(`s:${gen}:${part}`, size);
    return json(201, { part, bytes: size });
  }

  /** A part, streamed back from its values, a page at a time. */
  readPart(gen, part, size) {
    const storage = this.state.storage, prefix = `c:${gen}:${part}:`;
    let after;
    const body = new ReadableStream({
      async pull(controller) {
        const got = await storage.list({ prefix, limit: 16, ...(after ? { startAfter: after } : {}) });
        for (const [k, v] of got) { controller.enqueue(v instanceof Uint8Array ? v : new Uint8Array(v)); after = k; }
        if (got.size < 16) controller.close();
      },
    });
    return new Response(body, { status: 200, headers: { 'Content-Type': 'application/octet-stream', 'Content-Length': String(size), 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' } });
  }
}
