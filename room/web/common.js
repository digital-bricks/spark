/* The lesson room, both sides: the link's key, the data frames (deflated, then sealed with
 * AES-GCM when the room is end-to-end), and a connection to the relay that reconnects and keeps frames in order.
 * A classic script (window.SparkRoomCommon): the learner's page allows only its own scripts, no modules from elsewhere.
 *
 * A data frame: [kind, peer, flags, ...payload]. flags: 1 sealed (12-byte IV, then AES-GCM), 2 deflated (raw deflate),
 * 4 a part: a frame larger than PART (a full snapshot with its pictures) goes as parts of the same kind, each
 * [kind, peer, 4, id (4 bytes), index (2), count (2), ...bytes], put back together on arrival (a Durable Object
 * takes WebSocket messages up to 32 MiB, but one huge frame would hold up every pointer and key behind it). The payload, once opened, is JSON. Kinds and routing: relay/core.mjs.
 */
(function () {
  'use strict';
  var enc = new TextEncoder(), dec = new TextDecoder();
  var SEALED = 1, DEFLATED = 2, PART_FLAG = 4, DEFLATE_FROM = 1024, PART = 512 * 1024;

  function b64u(bytes) {
    var s = '';
    for (var i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
    return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }
  function unb64u(s) {
    s = s.replace(/-/g, '+').replace(/_/g, '/');
    while (s.length % 4) s += '=';
    var b = atob(s), out = new Uint8Array(b.length);
    for (var i = 0; i < b.length; i++) out[i] = b.charCodeAt(i);
    return out;
  }
  function randomKey(n) { return b64u(crypto.getRandomValues(new Uint8Array(n || 16))); }

  /** From the link's secret: what the relay is shown (auth) and, for an e2e room, the key it never sees. */
  async function keys(secret, room, e2e) {
    if (!e2e) return { auth: secret, key: null };
    if (!window.isSecureContext || !crypto.subtle) throw new Error('This page needs https (or this computer) for an encrypted lesson.');
    var base = await crypto.subtle.importKey('raw', unb64u(secret), 'HKDF', false, ['deriveBits', 'deriveKey']);
    var salt = enc.encode('spark-room/1 ' + room);
    var authBits = await crypto.subtle.deriveBits({ name: 'HKDF', hash: 'SHA-256', salt: salt, info: enc.encode('auth') }, base, 256);
    var key = await crypto.subtle.deriveKey({ name: 'HKDF', hash: 'SHA-256', salt: salt, info: enc.encode('e2e') }, base, { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
    return { auth: b64u(new Uint8Array(authBits)), key: key };
  }

  async function squeeze(bytes, how) {
    var s = new Blob([bytes]).stream().pipeThrough(how === 'in' ? new DecompressionStream('deflate-raw') : new CompressionStream('deflate-raw'));
    return new Uint8Array(await new Response(s).arrayBuffer());
  }

  async function seal(kind, peer, obj, key) {
    var body = enc.encode(JSON.stringify(obj)), flags = 0;
    if (body.length >= DEFLATE_FROM && typeof CompressionStream !== 'undefined') { body = await squeeze(body, 'out'); flags |= DEFLATED; }
    if (key) {
      var iv = crypto.getRandomValues(new Uint8Array(12));
      var ct = new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv: iv, additionalData: new Uint8Array([kind.charCodeAt(0)]) }, key, body)); // the kind is bound: a relay cannot pass one kind off as another
      var sealed = new Uint8Array(12 + ct.length); sealed.set(iv); sealed.set(ct, 12);
      body = sealed; flags |= SEALED;
    }
    var out = new Uint8Array(3 + body.length);
    out[0] = kind.charCodeAt(0); out[1] = peer || 0; out[2] = flags; out.set(body, 3);
    return out;
  }

  async function open(u8, key) {
    var flags = u8[2], body = u8.subarray(3);
    if (flags & SEALED) {
      if (!key) throw new Error('an encrypted frame, and no key');
      body = new Uint8Array(await crypto.subtle.decrypt({ name: 'AES-GCM', iv: body.subarray(0, 12), additionalData: new Uint8Array([u8[0]]) }, key, body.subarray(12)));
    } else if (key) throw new Error('a frame in clear in an encrypted room'); // never accept a downgrade
    if (flags & DEFLATED) body = await squeeze(body, 'in');
    return { kind: String.fromCharCode(u8[0]), from: u8[1], msg: JSON.parse(dec.decode(body)) };
  }

  /** A sealed frame as the frames to send: itself, or its parts. */
  function parts(u8) {
    if (u8.length <= PART + 3) return [u8];
    var body = u8.subarray(3), count = Math.ceil(body.length / PART), id = crypto.getRandomValues(new Uint32Array(1))[0], out = [];
    for (var i = 0; i < count; i++) {
      var piece = body.subarray(i * PART, (i + 1) * PART), f = new Uint8Array(11 + piece.length);
      f[0] = u8[0]; f[1] = u8[1]; f[2] = PART_FLAG;
      new DataView(f.buffer).setUint32(3, id); new DataView(f.buffer).setUint16(7, i); new DataView(f.buffer).setUint16(9, count);
      f.set(piece, 11); out.push(f);
    }
    // the first part carries the whole frame's own flags at the front of its bytes
    var first = new Uint8Array(out[0].length + 1); first.set(out[0].subarray(0, 11)); first[11] = u8[2]; first.set(out[0].subarray(11), 12); out[0] = first;
    return out;
  }
  /** Parts put back together: null until the last one is in. */
  function Joiner() { this.open = {}; }
  Joiner.prototype.add = function (u8) {
    if (!(u8[2] & PART_FLAG)) return u8;
    var dv = new DataView(u8.buffer, u8.byteOffset), id = u8[1] + ':' + dv.getUint32(3), i = dv.getUint16(7), count = dv.getUint16(9);
    var o = this.open[id] || (this.open[id] = { got: 0, pieces: new Array(count), flags: 0 });
    var bytes = u8.subarray(11);
    if (i === 0) { o.flags = bytes[0]; bytes = bytes.subarray(1); }
    if (!o.pieces[i]) { o.pieces[i] = bytes; o.got++; }
    if (o.got < count) return null;
    delete this.open[id];
    var len = o.pieces.reduce(function (n, p) { return n + p.length; }, 0), whole = new Uint8Array(3 + len), at = 3;
    whole[0] = u8[0]; whole[1] = u8[1]; whole[2] = o.flags;
    o.pieces.forEach(function (p) { whole.set(p, at); at += p.length; });
    return whole;
  };

  /**
   * A connection to the room: hello, then frames in and out in order (sealing and opening are async; a queue keeps the
   * order), reconnecting after a drop. on: {welcome, joined, left, data(kind, from, msg), refused, closed, status}.
   */
  function Conn(opts) {
    this.o = opts; this.ws = null; this.id = 0; this.peers = {}; this.outQ = Promise.resolve(); this.inQ = Promise.resolve();
    this.stopped = false; this.wait = 500; this.bytesOut = 0; this.bytesIn = 0; this.framesOut = 0; this.joiner = new Joiner(); this.co = {};
  }
  Conn.prototype.start = function () {
    var self = this, o = this.o;
    if (this.stopped) return;
    var ws = new WebSocket(o.url);
    ws.binaryType = 'arraybuffer';
    this.ws = ws;
    o.on.status && o.on.status('connecting');
    ws.onopen = function () { ws.send(JSON.stringify(Object.assign({ t: 'hello', room: o.room, role: o.role, auth: o.auth, name: o.name || '' }, o.extra || {}))); };
    ws.onmessage = function (ev) {
      if (typeof ev.data === 'string') {
        var m = JSON.parse(ev.data);
        if (m.t === 'welcome') { self.id = m.id; self.wait = 500; self.peers = {}; m.peers.forEach(function (p) { self.peers[p.id] = p; }); o.on.status && o.on.status('connected'); o.on.welcome && o.on.welcome(m); }
        else if (m.t === 'joined') { self.peers[m.peer.id] = m.peer; o.on.joined && o.on.joined(m.peer); }
        else if (m.t === 'left') { var p = self.peers[m.id]; delete self.peers[m.id]; o.on.left && o.on.left(m.id, p); }
        else if (m.t === 'refused') { self.stopped = true; o.on.refused && o.on.refused(m.why); }
        else if (m.t === 'closed') { self.stopped = true; o.on.closed && o.on.closed(); }
        return;
      }
      var u8 = new Uint8Array(ev.data);
      self.bytesIn += u8.length;
      u8 = self.joiner.add(u8);
      if (!u8) return;
      self.inQ = self.inQ.then(function () { return open(u8, o.key); }).then(function (f) { o.on.data(f.kind, f.from, f.msg); })
        .catch(function (e) { console.warn('room: a frame could not be read', e); });
    };
    ws.onclose = function (ev) {
      if (self.ws !== ws) return;
      o.on.status && o.on.status(self.stopped ? 'ended' : 'reconnecting');
      if (ev.code === 4000 || ev.code === 4001) self.stopped = true; // replaced by a newer tab, or refused
      if (self.stopped) return;
      setTimeout(function () { self.start(); }, self.wait);
      self.wait = Math.min(self.wait * 2, 5000);
    };
  };
  /* What goes to the relay is coalesced: on Cloudflare's free plan each frame a page sends is a request, and a day has
     100,000. A kind that has been quiet goes at once, so a click keeps its lag; while it keeps
     coming, it goes at most once per its window, merged. What cannot merge (a click after moves, a stroke's end, the
     next tab's events) first sends what is waiting, then goes at once: the order holds. Other kinds go as they come. */
  var WINDOW = {
    M: 150, A: 150, N: 300,
    P: 250, // where the learner points ("this one?")
    I: function (m) { return m.type === 'move' && !m.buttons ? 300 : 100; }, // a hover, or a drag that must follow the finger
  };
  var MERGE = {
    M: function (a, b) { return a.tab === b.tab ? { tab: a.tab, e: a.e.concat(b.e) } : null; }, // rrweb events, in order
    I: function (a, b) { return a.type === 'move' && b.type === 'move' ? b : null; }, // the learner's moves: the latest
    P: function (a, b) { return b; }, // where the learner points: the latest
    A: function (a, b) { return a.op === 'pts' && b.op === 'pts' && a.id === b.id ? { op: 'pts', id: a.id, tab: a.tab, pts: a.pts.concat(b.pts) } : null; },
    N: function (a, b) { return a.field === b.field ? b : null; }, // a note as it stands
  };
  // rrweb events from a person's action (a click, an input: incremental sources 2 and 5) go at once: the change it
  // makes comes in the same batch, and a click is what the other side is waiting to see
  function urgent(kind, msg) { return kind === 'M' && msg.e.some(function (e) { return e.type === 3 && e.data && (e.data.source === 2 || e.data.source === 5); }); }
  /** kind: one letter (relay/core.mjs); to: a peer id, or 0 for whoever the kind goes to. */
  Conn.prototype.send = function (kind, msg, to) {
    var win = typeof WINDOW[kind] === 'function' ? WINDOW[kind](msg) : WINDOW[kind];
    if (!win) return this.sendNow(kind, msg, to);
    var self = this, key = kind + (to || 0), c = this.co[key] || (this.co[key] = { at: 0, msg: null, timer: 0 }), now = Date.now(), both;
    if (c.msg && !urgent(kind, msg) && (both = MERGE[kind](c.msg, msg))) { c.msg = both; return this.outQ; }
    if (c.msg) this.flushOne(kind, to, c); // what cannot merge: what waits goes first
    // after a quiet spell, or a thing that never merges (a click, a key, a stroke's start or end): at once
    if (now - c.at >= win || !MERGE[kind](msg, msg) || urgent(kind, msg)) { c.at = now; return this.sendNow(kind, msg, to); }
    c.msg = msg;
    c.timer = setTimeout(function () { self.flushOne(kind, to, c); }, win - (now - c.at));
    return this.outQ;
  };
  Conn.prototype.flushOne = function (kind, to, c) {
    clearTimeout(c.timer); c.timer = 0;
    if (!c.msg) return;
    var m = c.msg; c.msg = null; c.at = Date.now();
    this.sendNow(kind, m, to);
  };
  /** Sends what is waiting now (before the lesson ends, a page closes). */
  Conn.prototype.flush = function () { for (var key in this.co) this.flushOne(key[0], Number(key.slice(1)) || 0, this.co[key]); return this.outQ; };
  Conn.prototype.sendNow = function (kind, msg, to) {
    var self = this, key = this.o.key;
    this.outQ = this.outQ.then(function () { return seal(kind, to || 0, msg, key); }).then(function (u8) {
      if (self.ws && self.ws.readyState === 1) parts(u8).forEach(function (f) { self.ws.send(f); self.bytesOut += f.length; self.framesOut++; });
    }).catch(function (e) { console.warn('room: a frame could not be sent', e); });
    return this.outQ;
  };
  Conn.prototype.control = function (m) { var self = this; this.flush(); this.outQ.then(function () { if (self.ws && self.ws.readyState === 1) self.ws.send(JSON.stringify(m)); }); };
  Conn.prototype.stop = function () { this.flush(); this.stopped = true; var ws = this.ws; this.outQ.then(function () { if (ws) ws.close(1000); }); };

  window.SparkRoomCommon = { b64u: b64u, unb64u: unb64u, randomKey: randomKey, keys: keys, seal: seal, open: open, parts: parts, Joiner: Joiner, Conn: Conn };
})();
