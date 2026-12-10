/**
 * The shared pack on a relay, without Spark: a lesson started and ended over the room's
 * socket, then its pack sealed and uploaded by room/relay/share.mjs (as the engine runs it), read back as the learner
 * reads it, refused to anyone else, revoked, and expired. Then every byte the relay stored is searched for the pack's
 * words: none may be there in the clear.
 *
 *   node room/test/pack-relay.mjs [relay] [state folder]
 *     relay: http://127.0.0.1:47930 (wrangler dev in calls/); state: calls/.wrangler/state (what wrangler dev keeps)
 * Prints ok/FAIL/skip lines; exits 1 on a failure. Against a live relay (https://…) the storage scan is skipped when
 * there is no state folder here: Cloudflare's storage cannot be searched from this Mac.
 */
import { readFileSync, writeFileSync, mkdtempSync, readdirSync, statSync, existsSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import os from 'node:os';

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, '..', '..');
const relay = (process.argv[2] || 'http://127.0.0.1:47930').replace(/\/+$/, '');
const stateDir = process.argv[3] || path.join(repo, 'calls', '.wrangler', 'state');
const K = {};
new Function('window', readFileSync(path.join(repo, 'room', 'web', 'pack.js'), 'utf8'))(K);
const P = K.SparkPack;

const fails = [];
const check = (ok, what, extra = '') => { console.log(`${ok ? 'ok  ' : 'FAIL'} ${what}${extra ? ': ' + extra : ''}`); if (!ok) fails.push(what); };
const skip = (what, why) => console.log(`skip ${what}: ${why}`);
const rand = (n) => P.b64u(crypto.getRandomValues(new Uint8Array(n)));
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

const room = rand(16), secret = rand(16), trainerKey = rand(24);
const learnerAuth = await P.learnerAuth(secret, room);
const MARK = 'zebra-' + rand(6); // the pack's words: never to be found in the relay's storage
const data = { room: { title: 'Pack relay test', started: new Date().toISOString() }, notes: { homework: `Homework ${MARK}` }, chat: [{ text: `chat ${MARK}` }], analysis: { learner: `Well done ${MARK}` } };
const tmp = mkdtempSync(path.join(os.tmpdir(), 'pack-relay-'));
const soundFile = path.join(tmp, 'mic.m4a');
writeFileSync(soundFile, Buffer.from(`sound ${MARK} `.repeat(30000))); // 600 KB: several chunks, and a mark inside

function share(expires, withSound = true) {
  const job = { relay, room, secret, trainer_key: trainerKey, expires, manifest: { format: 'spark-pack/1', title: data.room.title, parts: [{ name: 'data', kind: 'data' }, ...(withSound ? [{ name: 'sound-mic', kind: 'sound' }] : [])] },
    parts: [{ name: 'data', json: data }, ...(withSound ? [{ name: 'sound-mic', path: soundFile }] : [])] };
  const run = spawnSync(process.execPath, [path.join(repo, 'room', 'relay', 'share.mjs')], { input: JSON.stringify(job), encoding: 'utf8' });
  return { code: run.status, out: run.stdout.trim(), err: run.stderr.trim() };
}
const as = (key, method = 'GET', extra = '') => fetch(`${relay}/pack/${room}${extra}`, { method, headers: { Authorization: `Bearer ${key}` } });

// a lesson, started and ended as the trainer's page does it
const ws = new WebSocket(`${relay.replace(/^http/, 'ws')}/ws/${room}`);
await new Promise((ok, no) => { ws.onopen = ok; ws.onerror = () => no(new Error('the relay did not take the socket')); });
const welcome = new Promise((ok) => { ws.onmessage = (e) => { if (String(e.data).includes('welcome')) ok(); }; });
ws.send(JSON.stringify({ t: 'hello', role: 'trainer', room, auth: trainerKey, learnerAuth, name: 'Trainer' }));
await welcome;
const early = share(Date.now() + 86400e3);
check(early.code !== 0 && /409/.test(early.err), 'before the lesson ends, its pack is refused', early.err);
ws.send(JSON.stringify({ t: 'close' }));
await wait(500);
try { ws.close(); } catch { /* closed by the relay */ }

const first = share(Date.now() + 7 * 86400e3);
check(first.code === 0, 'after it ends, the trainer shares it', first.err || first.out);
const meta = await (await as(learnerAuth)).json();
check(meta.gen && meta.parts && meta.parts.data > 0 && meta.parts['sound-mic'] > 600000, 'the learner sees what is shared', JSON.stringify(meta.parts));
const key = await P.packKey(secret, room);
const got = await P.openJSON(key, room, meta.gen, 'data', new Uint8Array(await (await as(learnerAuth, 'GET', `/${meta.gen}/data`)).arrayBuffer()));
check(got.analysis.learner === data.analysis.learner && got.chat[0].text === data.chat[0].text, 'and opens it with the link\'s key: the same pack');
const sound = await P.open(key, room, meta.gen, 'sound-mic', new Uint8Array(await (await as(learnerAuth, 'GET', `/${meta.gen}/sound-mic`)).arrayBuffer()));
check(Buffer.from(sound).equals(readFileSync(soundFile)), 'the sound, back byte for byte from its chunks');
const otherKey = await P.packKey(rand(16), room);
let opened = true;
try { await P.openJSON(otherKey, room, meta.gen, 'data', new Uint8Array(await (await as(learnerAuth, 'GET', `/${meta.gen}/data`)).arrayBuffer())); } catch { opened = false; }
check(!opened, 'another key cannot open it');
let swapped = true;
try { await P.open(key, room, meta.gen, 'data', new Uint8Array(await (await as(learnerAuth, 'GET', `/${meta.gen}/sound-mic`)).arrayBuffer())); } catch { swapped = false; }
check(!swapped, 'a part passed off as another is refused');
check((await as(rand(32))).status === 403, 'a wrong key is refused');
check((await fetch(`${relay}/pack/${room}`)).status === 403, 'no key is refused');
const put = await fetch(`${relay}/pack/${room}/${P.newGen()}/data`, { method: 'PUT', headers: { Authorization: `Bearer ${learnerAuth}` }, body: new Uint8Array(40) });
check(put.status === 403, 'the learner cannot upload', String(put.status));
check((await as(learnerAuth, 'DELETE')).status === 403, 'the learner cannot revoke');

// shared again: the last upload's parts go
const again = share(Date.now() + 7 * 86400e3, false);
const meta2 = await (await as(learnerAuth)).json();
check(again.code === 0 && meta2.gen !== meta.gen && !('sound-mic' in meta2.parts), 'shared again without the sound: replaced', JSON.stringify(meta2.parts));
check((await as(learnerAuth, 'GET', `/${meta.gen}/sound-mic`)).status === 404, 'the last upload is gone');

// every byte stored: sealed. Only a relay on this Mac (wrangler dev) has its storage here to search; a live relay's is
// Cloudflare's, so there the scan is skipped unless a state folder is named. A local relay with no state is a FAIL: the
// scan must never pass on nothing.
const local = /^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(relay);
if (!local && !(process.argv[3] && existsSync(stateDir))) skip("the relay's storage holds none of the pack's words in the clear", 'no local state (the relay is not on this Mac)');
else {
  const files = [];
  const walk = (d) => { try { for (const f of readdirSync(d)) { const p = path.join(d, f); statSync(p).isDirectory() ? walk(p) : files.push(p); } } catch { /* none */ } };
  walk(stateDir);
  const plain = files.filter((f) => readFileSync(f).includes(MARK));
  check(files.length > 0 && plain.length === 0, `the relay's storage (${files.length} files) holds none of the pack's words in the clear`, plain.join(', '));
}

// revoke, then expiry
const revoke = await as(trainerKey, 'DELETE');
check(revoke.status === 200 && (await as(learnerAuth)).status === 404, 'revoked: the learner gets nothing', String(revoke.status));
check((await as(trainerKey, 'GET', `/${meta2.gen}/data`)).status === 404, 'and its parts are gone');
const brief = share(Date.now() + 3000, false);
check(brief.code === 0 && (await as(learnerAuth)).status === 200, 'shared for three seconds', brief.err);
await wait(4000);
check((await as(learnerAuth)).status === 404, 'expired: the learner gets nothing');
const far = share(Date.now() + 91 * 86400e3, false);
check(far.code !== 0 && /expires/.test(far.err), 'more than 90 days is refused', far.err);

console.log(fails.length ? `${fails.length} failed` : 'all passed');
process.exit(fails.length ? 1 : 0);
