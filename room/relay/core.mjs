/**
 * The lesson room's relay, whatever hosts it: the local Node relay (node.mjs) and the
 * Cloudflare Worker's Durable Object (worker.mjs) both run this, so the two cannot speak different protocols.
 *
 * The relay is a switchboard. It never reads a lesson: with end-to-end encryption on (a room on an https relay), every
 * data frame is AES-GCM under a key that only the two browsers derive from the link's fragment, which no browser sends
 * to a server. What it does know: a room's id, how many people are in it, their roles, and how many bytes of which kind
 * went by.
 *
 * Text frames are control, JSON:
 *   peer → relay   {t:'hello', role:'trainer', room, auth, learnerAuth, name?}   the first trainer hello claims the room
 *                  {t:'hello', role:'learner', room, auth, name?}
 *                  {t:'close'}                                  trainer only: the lesson is over, the room forgotten
 *   relay → peer   {t:'welcome', id, role, peers:[{id, role, name}]}
 *                  {t:'joined', peer:{id, role, name}}, {t:'left', id}
 *                  {t:'refused', why}   then the connection closes;   {t:'closed'}   the trainer ended the room
 * Binary frames are data: [kind, peer, ...payload]. `peer` is who it is for (0: as the kind routes it); the relay
 * rewrites it to who it is FROM before passing it on. The payload is opaque here.
 */

export const KINDS = {
  M: 'mirror',   // trainer → learners: rrweb events of one tab
  S: 'state',    // trainer → learners: the room (tabs, the active one, who has control, notes)
  X: 'sound',    // trainer → learners: speech or a sound a tab played, for the learner's own speakers
  I: 'input',    // learner → trainer: a pointer, key or wheel event, applied only while the learner has control
  Q: 'ask',      // learner → trainer: "I need a fresh snapshot", "may I have control?"
  A: 'ink',      // anyone → everyone else: a stroke, or a clear
  P: 'pointer',  // anyone → everyone else: where my pointer is over the page
  N: 'notes',    // anyone → everyone else: a notes field changed (each field has one owner, enforced by the pages)
  T: 'probe',    // anyone → everyone else: a latency probe, echoed by whoever receives it (measurement)
  V: 'call',     // anyone → one named peer: what sets up the call between two browsers (offer, answer, ICE); the
                 // sound and the pictures go browser to browser, never through here
  E: 'own',      // trainer → learners: an activity's page, for each to do on their own
  R: 'result',   // learner → trainer: an answer given on their own copy of that page
};
const CODE = Object.fromEntries(Object.keys(KINDS).map((k) => [k.charCodeAt(0), k]));
const TRAINER_ONLY = new Set(['M', 'S', 'X', 'E']);
const TO_TRAINER_ONLY = new Set(['I', 'Q', 'R']);
const TO_ONE = new Set(['V']); // must name its peer: a call is set up between two people, never broadcast
export const MAX_PEERS = 21; // a call of 20: the trainer and 19 learners, and one for a reload's overlap
const ROOM_ID = /^[A-Za-z0-9_-]{16,64}$/;

export function isRoomId(s) { return typeof s === 'string' && ROOM_ID.test(s); }

/**
 * One room. `hash(text)` → Promise<hex string> (sha-256), from the host. `stored` / `store` keep the room's two
 * auth hashes across a Durable Object's restarts (the Node host keeps them in memory).
 */
export class Room {
  constructor(id, { hash, stored = null, store = async () => {}, log = () => {} }) {
    this.id = id;
    this.hash = hash;
    this.auth = stored; // {trainer, learner}: sha-256 of each role's auth
    this.store = store;
    this.log = log;
    this.peers = new Map(); // id → {id, role, name, send, close, ready}
    this.nextId = 1;
    this.stats = { frames: 0, bytes: 0, byKind: {} };
    this.closed = false;
  }

  /** A new connection: `send(string|Uint8Array)`, `close(code, reason)`. Returns its handlers. */
  connect(send, close) {
    const peer = { id: 0, role: null, name: '', send, close, ready: false, pending: [] };
    let helloing = null;
    return {
      text: (s) => {
        let m;
        try { m = JSON.parse(s); } catch { return this.refuse(peer, 'not JSON'); }
        if (m.t === 'hello') {
          if (helloing || peer.ready) return;
          helloing = this.hello(peer, m).finally(() => { for (const b of peer.pending.splice(0)) this.data(peer, b); });
          return;
        }
        if (m.t === 'close' && peer.role === 'trainer') return this.end();
      },
      binary: (b) => {
        if (!peer.ready) { if (helloing && peer.pending.length < 64) peer.pending.push(b); return; }
        this.data(peer, b);
      },
      gone: () => this.leave(peer),
    };
  }

  async hello(peer, m) {
    if (this.closed) return this.refuse(peer, 'this lesson has ended');
    if (m.room !== this.id) return this.refuse(peer, 'wrong room');
    if (m.role !== 'trainer' && m.role !== 'learner') return this.refuse(peer, 'role: trainer or learner');
    if (typeof m.auth !== 'string' || m.auth.length < 16 || m.auth.length > 200) return this.refuse(peer, 'no key');
    const h = await this.hash(m.auth);
    if (!this.auth) {
      // A room exists once its trainer says so; a learner who comes first waits for nothing: it is told to come back.
      if (m.role !== 'trainer') return this.refuse(peer, 'the lesson has not started yet');
      if (typeof m.learnerAuth !== 'string' || m.learnerAuth.length < 16) return this.refuse(peer, 'no learner key');
      this.auth = { trainer: h, learner: await this.hash(m.learnerAuth) };
      await this.store(this.auth);
    } else if (h !== this.auth[m.role]) {
      return this.refuse(peer, 'wrong key');
    }
    if (m.role === 'trainer') { // a trainer who reconnects (a reload) replaces the old connection
      for (const p of this.peers.values()) if (p.role === 'trainer') { this.peers.delete(p.id); p.close(4000, 'replaced'); }
    }
    if (this.peers.size >= MAX_PEERS) return this.refuse(peer, 'the room is full');
    peer.id = m.role === 'trainer' ? 1 : this.freeId();
    peer.role = m.role;
    peer.name = String(m.name || '').slice(0, 60);
    peer.ready = true;
    const others = [...this.peers.values()].map(({ id, role, name }) => ({ id, role, name }));
    this.peers.set(peer.id, peer);
    peer.send(JSON.stringify({ t: 'welcome', id: peer.id, role: peer.role, peers: others }));
    this.broadcastText({ t: 'joined', peer: { id: peer.id, role: peer.role, name: peer.name } }, peer.id);
    this.log(`room ${this.id.slice(0, 6)}: ${peer.role} ${peer.id} in (${this.peers.size})`);
  }

  freeId() {
    for (let i = 2; i < 256; i++) if (!this.peers.has(i)) return i;
    return 255;
  }

  data(peer, b) {
    if (!peer.ready || b.length < 2) return;
    const kind = CODE[b[0]];
    if (!kind) return;
    if (TRAINER_ONLY.has(kind) && peer.role !== 'trainer') return; // a learner never writes the mirror
    if (TO_ONE.has(kind) && (!b[1] || b[1] === peer.id || !this.peers.has(b[1]))) return;
    const s = this.stats;
    s.frames++; s.bytes += b.length;
    const k = (s.byKind[KINDS[kind]] ||= { frames: 0, bytes: 0 });
    k.frames++; k.bytes += b.length;
    const target = b[1];
    const out = new Uint8Array(b); // a copy: the sender's id goes in byte 1
    out[1] = peer.id;
    for (const p of this.peers.values()) {
      if (p === peer) continue;
      if (TO_TRAINER_ONLY.has(kind) && p.role !== 'trainer') continue;
      if (target && p.id !== target) continue;
      p.send(out);
    }
  }

  broadcastText(m, except = 0) {
    const s = JSON.stringify(m);
    for (const p of this.peers.values()) if (p.id !== except) p.send(s);
  }

  refuse(peer, why) {
    try { peer.send(JSON.stringify({ t: 'refused', why })); } catch { /* gone */ }
    peer.close(4001, why);
  }

  leave(peer) {
    if (!peer.ready || this.peers.get(peer.id) !== peer) return;
    this.peers.delete(peer.id);
    this.broadcastText({ t: 'left', id: peer.id });
    this.log(`room ${this.id.slice(0, 6)}: ${peer.role} ${peer.id} out (${this.peers.size})`);
  }

  end() {
    this.closed = true;
    this.broadcastText({ t: 'closed' });
    for (const p of this.peers.values()) p.close(1000, 'the lesson has ended');
    this.peers.clear();
  }

  get empty() { return this.peers.size === 0; }
}
