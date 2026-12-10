/**
 * The relay's protocol (relay/core.mjs), over a real WebSocket. Against the Node relay by default; against any other
 * host of the same protocol with RELAY=ws://host:port (the Worker under `wrangler dev`: test/worker.mjs runs it so).
 *
 *   node --test test/relay.test.mjs
 */
import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';

import { startRelay } from '../relay/node.mjs';

let base, server;
before(async () => {
  if (process.env.RELAY) { base = process.env.RELAY.replace(/\/$/, ''); return; }
  const r = await startRelay({ port: 0, stats: true });
  server = r.server;
  base = `ws://127.0.0.1:${r.port}`;
});
const all = [];
after(() => { for (const p of all) p.ws.close(); server?.close(); });

const roomId = () => 'test' + Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2);
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

/** A peer: its control messages and data frames, in order. */
function peer(room, hello) {
  const ws = new WebSocket(`${base}/ws/${room}`);
  ws.binaryType = 'arraybuffer';
  const p = { ws, texts: [], frames: [], closed: null };
  all.push(p);
  ws.onopen = () => ws.send(JSON.stringify({ t: 'hello', room, ...hello }));
  ws.onmessage = (e) => (typeof e.data === 'string' ? p.texts.push(JSON.parse(e.data)) : p.frames.push(new Uint8Array(e.data)));
  ws.onclose = (e) => { p.closed = e.code; };
  p.until = async (fn, ms = 3000) => { const end = Date.now() + ms; while (Date.now() < end) { const v = fn(p); if (v) return v; await wait(10); } throw new Error('timed out: ' + JSON.stringify(p.texts)); };
  p.send = (kind, peerId, text) => ws.send(new Uint8Array([kind.charCodeAt(0), peerId, 0, ...new TextEncoder().encode(text)]));
  p.welcome = () => p.until((x) => x.texts.find((m) => m.t === 'welcome'));
  return p;
}
const T_KEY = 'trainer-key-0123456789', L_KEY = 'learner-key-0123456789';
const trainer = (room) => peer(room, { role: 'trainer', auth: T_KEY, learnerAuth: L_KEY, name: 'T' });
const learner = (room, auth = L_KEY, name = 'L') => peer(room, { role: 'learner', auth, name });
const payload = (f) => new TextDecoder().decode(f.subarray(3));

test('a learner who comes before the trainer is told to come back', async () => {
  const room = roomId();
  const l = learner(room);
  const r = await l.until((x) => x.texts.find((m) => m.t === 'refused'));
  assert.match(r.why, /not started/);
});

test('the trainer claims the room; a wrong key is refused; the right one is welcomed and announced', async () => {
  const room = roomId();
  const t = trainer(room);
  assert.equal((await t.welcome()).id, 1);
  const bad = learner(room, 'not-the-key-0123456789');
  assert.match((await bad.until((x) => x.texts.find((m) => m.t === 'refused'))).why, /wrong key/);
  const bad2 = peer(room, { role: 'trainer', auth: 'another-trainer-key-012', learnerAuth: L_KEY });
  assert.match((await bad2.until((x) => x.texts.find((m) => m.t === 'refused'))).why, /wrong key/);
  const l = learner(room);
  const w = await l.welcome();
  assert.equal(w.role, 'learner');
  assert.deepEqual(w.peers.map((p) => p.role), ['trainer']);
  const j = await t.until((x) => x.texts.find((m) => m.t === 'joined'));
  assert.equal(j.peer.name, 'L');
});

test('frames go where their kind says, marked with who sent them', async () => {
  const room = roomId();
  const t = trainer(room); await t.welcome();
  const a = learner(room, L_KEY, 'A'); const wa = await a.welcome();
  const b = learner(room, L_KEY, 'B'); const wb = await b.welcome();
  t.send('M', 0, 'mirror'); // trainer → every learner
  await a.until((x) => x.frames.length === 1); await b.until((x) => x.frames.length === 1);
  assert.equal(payload(a.frames[0]), 'mirror');
  assert.equal(a.frames[0][1], 1, 'from the trainer');
  a.send('M', 0, 'forged mirror'); // a learner never writes the mirror
  a.send('I', 0, 'input'); // learner → the trainer only
  await t.until((x) => x.frames.length === 1);
  assert.equal(payload(t.frames[0]), 'input');
  assert.equal(t.frames[0][1], wa.id, 'from learner A');
  a.send('A', 0, 'ink'); // anyone → everyone else
  await t.until((x) => x.frames.length === 2); await b.until((x) => x.frames.length === 2);
  assert.equal(payload(b.frames[1]), 'ink');
  t.send('S', wb.id, 'for B only');
  await b.until((x) => x.frames.length === 3);
  await wait(100);
  assert.equal(a.frames.length, 1, 'A got the mirror only: not the forged mirror, not B\'s state, not its own ink');
  assert.equal(b.frames.filter((f) => payload(f) === 'forged mirror').length, 0);
  assert.equal(b.frames.filter((f) => payload(f) === 'input').length, 0, 'an input never reaches another learner');
});

test('a call frame goes to the one peer it names, and nowhere if it names none', async () => {
  const room = roomId();
  const t = trainer(room); await t.welcome();
  const a = learner(room, L_KEY, 'A'); const wa = await a.welcome();
  const b = learner(room, L_KEY, 'B'); const wb = await b.welcome();
  t.send('V', wa.id, 'offer for A');
  await a.until((x) => x.frames.length === 1);
  assert.equal(payload(a.frames[0]), 'offer for A');
  assert.equal(a.frames[0][1], 1, 'from the trainer');
  a.send('V', wb.id, 'from A to B'); // learner to learner: a call between them too
  await b.until((x) => x.frames.length === 1);
  assert.equal(b.frames[0][1], wa.id);
  a.send('V', 0, 'to everyone'); // a call frame that names nobody is dropped, not broadcast
  a.send('V', wa.id, 'to itself');
  a.send('V', 99, 'to nobody there');
  t.send('A', 0, 'ink after'); // what comes after still goes: the drop stopped nothing else
  await a.until((x) => x.frames.length === 2); await b.until((x) => x.frames.length === 2);
  await wait(100);
  assert.deepEqual(a.frames.map(payload), ['offer for A', 'ink after']);
  assert.deepEqual(b.frames.map(payload), ['from A to B', 'ink after']);
  assert.equal(t.frames.length, 0, 'the trainer got none of A\'s call frames to others');
});

test('a large frame (a full snapshot) arrives whole', async () => {
  const room = roomId();
  const t = trainer(room); await t.welcome();
  const l = learner(room); await l.welcome();
  const big = 'x'.repeat(3 * 1024 * 1024);
  t.send('M', 0, big);
  await l.until((x) => x.frames.length === 1, 10000);
  assert.equal(l.frames[0].length, big.length + 3);
});

test('a learner who leaves is announced; a trainer who comes back replaces the old connection', async () => {
  const room = roomId();
  const t = trainer(room); await t.welcome();
  const l = learner(room); const w = await l.welcome();
  l.ws.close();
  const left = await t.until((x) => x.texts.find((m) => m.t === 'left'));
  assert.equal(left.id, w.id);
  const t2 = trainer(room); await t2.welcome();
  await t.until((x) => x.closed !== null);
});

test('when the trainer closes the room, everyone is told and nobody gets in again', async () => {
  const room = roomId();
  const t = trainer(room); await t.welcome();
  const l = learner(room); await l.welcome();
  t.ws.send(JSON.stringify({ t: 'close' }));
  await l.until((x) => x.texts.find((m) => m.t === 'closed'));
  const again = learner(room);
  const r = await again.until((x) => x.texts.find((m) => m.t === 'refused'));
  assert.match(r.why, /ended|not started/);
});

test("a learner's own copy of an activity (§11k): /own, sandboxed by its policy, its scripts allowed, nothing to connect to", async () => {
  const { OWN_CSP } = await import('../relay/node.mjs');
  const { readFileSync } = await import('node:fs');
  // the Worker's string is the same (lesson.mjs imports text modules, so it is read here, not imported)
  const worker = readFileSync(new URL('../relay/lesson.mjs', import.meta.url), 'utf8');
  const theirs = worker.slice(worker.indexOf('export const OWN_CSP = ['), worker.indexOf("].join('; ');", worker.indexOf('export const OWN_CSP')));
  const lines = theirs.split('\n').map((l) => l.trim().match(/^(['"])(.*)\1,(\s*\/\/.*)?$/)).filter(Boolean).map((m) => m[2]);
  assert.equal(lines.join('; '), OWN_CSP);
  assert.match(OWN_CSP, /^sandbox allow-scripts allow-forms;/);
  assert.doesNotMatch(OWN_CSP, /allow-same-origin/);
  assert.match(OWN_CSP, /connect-src 'none'/);
  const res = await fetch(base.replace(/^ws/, 'http') + '/own');
  assert.equal(res.status, 200);
  assert.equal(res.headers.get('content-security-policy'), OWN_CSP);
  assert.match(await res.text(), /spark: 'own-ready'/);
});
