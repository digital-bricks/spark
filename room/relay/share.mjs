/**
 * Shares a lesson's pack: seals each part with the pack's key (room/web/pack.js, the same
 * file the learner's browser opens it with), uploads it to the lesson's relay, and makes that upload the pack. Run by
 * the engine (engine/rooms.py share) with Node, or with Spark's own Electron as Node in the packaged app.
 *
 * stdin, JSON: {relay: "https://…", room, secret, trainer_key, expires: ms,
 *               manifest: {…}, parts: [{name, json} | {name, path}]}     manifest is sealed as the part "manifest"
 *               base: "/webinars/<id>/pack" (a webinar's replay; default /pack/<room>), viewer: true
 *               (the relay is given the hash of the viewers' password, derived here from the secret, as it is not
 *               told one when the webinar is made)
 * stdout, JSON: {gen, expires, parts: {name: bytes}, bytes}.   On a failure: its reason on stderr, exit 1.
 *
 * The secret never leaves this process: the relay is shown the trainer's key (its hash is what the relay kept) and
 * sealed bytes. Nothing here is written to disk.
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const here = path.dirname(fileURLToPath(import.meta.url));
const K = {};
new Function('window', readFileSync(path.join(here, '..', 'web', 'pack.js'), 'utf8'))(K);
const { SparkPack } = K;

async function main() {
  const chunks = [];
  for await (const c of process.stdin) chunks.push(c);
  const job = JSON.parse(Buffer.concat(chunks).toString('utf8'));
  const relay = String(job.relay || '').replace(/\/+$/, '');
  if (!/^https:\/\/|^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(relay)) throw new Error('the relay is an https:// address');
  const key = await SparkPack.packKey(job.secret, job.room);
  const gen = SparkPack.newGen();
  if (job.base && !/^\/webinars\/[A-Za-z0-9_-]{22}\/pack$/.test(job.base)) throw new Error('base: /webinars/<id>/pack');
  const base = job.base ? relay + job.base : `${relay}/pack/${encodeURIComponent(job.room)}`;
  let viewer;
  if (job.viewer) {
    const pw = await SparkPack.learnerAuth(job.secret, job.room);
    viewer = [...new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(pw)))].map((b) => b.toString(16).padStart(2, '0')).join('');
  }
  const auth = { Authorization: `Bearer ${job.trainer_key}` };
  const answer = async (res, what) => {
    const text = await res.text();
    let body; try { body = JSON.parse(text); } catch { body = { error: text.slice(0, 200) }; }
    if (!res.ok) throw new Error(`${what}: the relay said ${res.status}: ${body.error || ''}`.trim());
    return body;
  };
  const put = async (name, sealed) => answer(await fetch(`${base}/${gen}/${name}`, {
    method: 'PUT', headers: { ...auth, 'Content-Type': 'application/octet-stream' }, body: sealed, signal: AbortSignal.timeout(15 * 60e3),
  }), name);
  const names = [];
  for (const p of job.parts || []) {
    const sealed = 'json' in p ? await SparkPack.sealJSON(key, job.room, gen, p.name, p.json) : await SparkPack.seal(key, job.room, gen, p.name, readFileSync(p.path));
    await put(p.name, sealed);
    names.push(p.name);
  }
  await put('manifest', await SparkPack.sealJSON(key, job.room, gen, 'manifest', job.manifest || {}));
  names.push('manifest');
  const done = await answer(await fetch(`${base}/${gen}`, {
    method: 'POST', headers: { ...auth, 'Content-Type': 'application/json' }, body: JSON.stringify({ expires: job.expires, parts: names, ...(viewer ? { viewer } : {}) }), signal: AbortSignal.timeout(60e3),
  }), 'the pack');
  process.stdout.write(JSON.stringify(done) + '\n');
}

main().catch((err) => { process.stderr.write(`${err.message}\n`); process.exit(1); });
