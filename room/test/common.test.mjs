// The frames both browsers send (room/web/common.js), run here in a bare context as a browser would run the script:
// the keys from the link, deflate, the seal, the refusals, the parts put back together.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { randomBytes } from 'node:crypto';

const src = readFileSync(new URL('../web/common.js', import.meta.url), 'utf8');
const win = { isSecureContext: true };
const ctx = vm.createContext({ window: win, crypto, TextEncoder, TextDecoder, Blob, Response, CompressionStream, DecompressionStream, btoa, atob, Uint8Array, Uint32Array, DataView, setTimeout, clearTimeout, console });
vm.runInContext(src, ctx);
const C = win.SparkRoomCommon;
const SECRET = C.randomKey(16), ROOM = 'abcdefghijklmnop';

test('the link\'s secret gives the relay a password that is not the secret, and a key the relay never sees', async () => {
  const k = await C.keys(SECRET, ROOM, true);
  assert.notEqual(k.auth, SECRET);
  assert.ok(k.key);
  assert.equal((await C.keys(SECRET, ROOM, true)).auth, k.auth, 'both browsers derive the same');
  assert.notEqual((await C.keys(SECRET, ROOM + 'x', true)).auth, k.auth, 'another room, another password');
  const lan = await C.keys(SECRET, ROOM, false);
  assert.deepEqual([lan.auth, lan.key], [SECRET, null], 'a room on the local network is not encrypted');
});

test('a frame opens to what was sealed, deflated when large', async () => {
  const { key } = await C.keys(SECRET, ROOM, true);
  const big = { e: Array.from({ length: 300 }, (_, i) => ({ type: 3, i, text: 'since three years' })) };
  const f = await C.seal('M', 0, big, key);
  assert.equal(f[2] & 3, 3, 'sealed and deflated');
  assert.ok(f.length < JSON.stringify(big).length / 4);
  const o = await C.open(f, key);
  assert.equal(o.kind, 'M');
  assert.equal(JSON.stringify(o.msg), JSON.stringify(big)); // made in the script's own realm: compared as JSON
  assert.ok(!new TextDecoder().decode(f).includes('since'), 'nothing readable on the wire');
});

test('a sealed frame changed on the way, relabelled, read with another key, or sent in clear is refused', async () => {
  const { key } = await C.keys(SECRET, ROOM, true);
  const other = (await C.keys(C.randomKey(16), ROOM, true)).key;
  const f = await C.seal('N', 0, { field: 'learner', text: 'my notes' }, key);
  const flipped = f.slice(); flipped[flipped.length - 1] ^= 1;
  await assert.rejects(C.open(flipped, key));
  const relabelled = f.slice(); relabelled[0] = 'A'.charCodeAt(0);
  await assert.rejects(C.open(relabelled, key), 'a relay cannot pass notes off as ink');
  await assert.rejects(C.open(f, other));
  const clear = await C.seal('M', 0, { e: [] }, null);
  await assert.rejects(C.open(clear, key), /in clear/, 'no downgrade');
  const peer = f.slice(); peer[1] = 7; // the relay writes who sent it: that byte is not sealed
  assert.equal((await C.open(peer, key)).from, 7);
});

test('a frame over 512 KB goes in parts and comes back whole, in any order', async () => {
  const { key } = await C.keys(SECRET, ROOM, true);
  const noise = randomBytes(700 * 1024).toString('base64'); // does not deflate
  const f = await C.seal('M', 0, { e: [{ data: noise }] }, key);
  const ps = C.parts(f);
  assert.ok(ps.length >= 2);
  const j = new C.Joiner();
  let whole = null;
  for (const p of [...ps].reverse()) whole = j.add(p) || whole;
  assert.equal((await C.open(whole, key)).msg.e[0].data, noise);
});
