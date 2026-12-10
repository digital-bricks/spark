#!/usr/bin/env node
/**
 * The relay's protocol test against the Cloudflare Worker + Durable Object host (relay/worker.mjs), run locally under
 * `wrangler dev --local`: no account, no login, nothing deployed. Node's standard library only.
 *
 *   node test/worker.mjs                 (from room/; WRANGLER=/path/to/wrangler to use another binary)
 *
 * wrangler is not a dependency of this project. Without one at $WRANGLER or on the PATH, this prints
 * "skipped: no wrangler here" and exits 0. Otherwise it starts wrangler dev on a free port (state in a temp folder),
 * checks the learner page's CSP equals node.mjs's and that rrweb is served, runs test/relay.test.mjs with
 * RELAY=ws://127.0.0.1:<port>, stops wrangler, and exits with the test's code.
 */
import { spawn, spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { LEARNER_CSP } from '../relay/node.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const WRANGLER = process.env.WRANGLER || (spawnSync('sh', ['-c', 'command -v wrangler']).stdout || '').toString().trim() || 'wrangler';

if (!existsSync(WRANGLER)) { console.log('skipped: no wrangler here'); process.exit(0); }

const port = await new Promise((resolve) => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(p)); }); });
const state = mkdtempSync(path.join(os.tmpdir(), 'spark-room-wrangler-'));
const base = `http://127.0.0.1:${port}`;
let log = '';
const wrangler = spawn(WRANGLER, ['dev', '--local', '--port', String(port), '--ip', '127.0.0.1', '--persist-to', state, '--config', path.join(ROOT, 'relay', 'wrangler.toml')], {
  cwd: ROOT,
  env: { ...process.env, WRANGLER_SEND_METRICS: 'false', CI: '1' },
  stdio: ['ignore', 'pipe', 'pipe'],
  detached: true, // its own process group, so stop() takes workerd down with it
});
wrangler.stdout.on('data', (d) => { log += d; });
wrangler.stderr.on('data', (d) => { log += d; });
let exited = false;
wrangler.on('exit', () => { exited = true; });

function stop() {
  try { process.kill(-wrangler.pid, 'SIGTERM'); } catch { /* gone */ }
  rmSync(state, { recursive: true, force: true });
}
function fail(why) { console.error(`worker test: ${why}\n--- wrangler output ---\n${log}`); stop(); process.exit(1); }
process.on('SIGINT', () => { stop(); process.exit(130); });

const ready = Date.now() + 60e3;
for (;;) {
  if (exited) fail('wrangler exited before it was ready');
  if (Date.now() > ready) fail('wrangler was not ready within 60 s');
  try { if ((await fetch(`${base}/health`)).ok) break; } catch { /* not yet */ }
  await new Promise((r) => setTimeout(r, 300));
}
console.log(`wrangler dev ready on ${base}`);

const page = await fetch(`${base}/r/${'a'.repeat(22)}`);
if (page.headers.get('content-security-policy') !== LEARNER_CSP) fail(`the learner page's CSP differs from node.mjs's: ${page.headers.get('content-security-policy')}`);
const rr = await fetch(`${base}/vendor/rrweb.js`);
if (!rr.ok || !rr.headers.get('content-type')?.startsWith('text/javascript') || !(await rr.text()).includes('rrweb')) fail('/vendor/rrweb.js is not rrweb');
console.log('learner page CSP = node.mjs LEARNER_CSP; /vendor/rrweb.js served');

const test = spawn(process.execPath, ['--test', '--test-timeout=15000', 'test/relay.test.mjs'], {
  cwd: ROOT, env: { ...process.env, RELAY: `ws://127.0.0.1:${port}` }, stdio: 'inherit',
});
const code = await new Promise((resolve) => test.on('exit', (c) => resolve(c ?? 1)));
stop();
process.exit(code);
