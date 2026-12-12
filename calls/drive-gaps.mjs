// Two small things from the handoff (11 Dec): a Spark call is not recorded while the Mac's own recorder runs (the
// shell refuses, the call page says why), and a past session comes off Meet's list with Delete (asked twice; the
// lesson's pack is kept). The Mac's recorder is a stand-in (SPARK_REC, as engine/tests/test_meetings.py has it).
//
//   cd calls && npx wrangler@4 dev --port 47930        then
//   node calls/drive-gaps.mjs <scratch-dir> [--shots <dir>]
//   SPARK_APP=<…/Spark.app/Contents/MacOS/Spark> node calls/drive-gaps.mjs <scratch-dir>
// Start a call copies the guest's link to the clipboard, as drive-shell.mjs does.
import { mkdirSync, readFileSync, existsSync, rmSync, writeFileSync, chmodSync, readdirSync } from 'node:fs';
import { spawn, execFileSync } from 'node:child_process';
import path from 'node:path';

import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');
const arg = (name, dflt) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : dflt);
const scratch = path.resolve(process.argv.slice(2).find((a, i, all) => !a.startsWith('--') && all[i - 1] !== '--shots') || 'drive-gaps-out');
const shots = arg('--shots', '');
if (shots) mkdirSync(shots, { recursive: true });
const CDP = Number(process.env.SPARK_CDP_PORT) || 9343;
const relay = (process.env.CALLS_URL || 'http://127.0.0.1:47930').replace(/\/$/, '');
const key = process.env.HOST_KEY || 'dev-host-key-for-local-tests-only';
const shellDir = path.resolve(import.meta.dirname, '../shell');
const work = path.join(scratch, 'work'), userData = path.join(scratch, 'user-data');
for (const d of [work, userData]) { rmSync(d, { recursive: true, force: true }); mkdirSync(d, { recursive: true }); }
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const fails = [];
const check = (ok, what) => { console.log((ok ? 'ok   ' : 'FAIL ') + what); if (!ok) fails.push(what); };
const shot = async (p, name) => { if (!shots) return; await wait(500); await p.screenshot({ path: path.join(shots, name + '.png') }).catch(() => {}); };
async function until(fn, ms = 15000) { const end = Date.now() + ms; while (Date.now() < end) { if (await fn().catch(() => false)) return true; await wait(300); } return false; }

if (!(await fetch(relay + '/health').then((r) => r.ok).catch(() => false))) { console.log(`FAIL no relay at ${relay}: cd calls && npx wrangler@4 dev --port 47930`); process.exit(1); }

// the Mac's recorder, a stand-in: says it started, a level now and then, writes its tracks when told to stop
const rec = path.join(scratch, 'spark-rec');
writeFileSync(rec, `#!${execFileSync('which', ['python3']).toString().trim()}
import json, sys, threading, time, wave, pathlib
out = pathlib.Path(sys.argv[sys.argv.index("--out") + 1]); mode = sys.argv[sys.argv.index("--mode") + 1]
print(json.dumps({"started": True, "mode": mode, "voice_processing": False}), flush=True)
t0 = time.time()
def levels():
    while True:
        time.sleep(0.2); print(json.dumps({"t": round(time.time() - t0, 1), "mic": -30}), flush=True)
threading.Thread(target=levels, daemon=True).start()
sys.stdin.read()
with wave.open(str(out / "mic.wav"), "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b"\\x00\\x10" * 16000)
(out / "rec.json").write_text(json.dumps({"format": "spark-rec/1", "mode": mode, "tracks": {"mic": {"file": "mic.wav", "rate": 16000, "samples": 16000, "seconds": 1.0, "first_host_time": 50.0, "heard": True}}}))
print(json.dumps({"stopped": True}), flush=True)
`);
chmodSync(rec, 0o755);

const env = { ...process.env, SPARK_WORK: work, SPARK_EXPORT: path.join(work, 'export'), SPARK_USER_DATA: userData, SPARK_REC: rec, SPARK_CALL_TEST_TONE: '440' };
delete env.ELECTRON_RUN_AS_NODE;
try { execFileSync('pkill', ['-9', '-f', `remote-debugging-port=${CDP}`]); await wait(800); } catch {}
const LOOPBACK = ['--disable-features=WebRtcHideLocalIpsWithMdns', '--allow-loopback-in-peer-connection', '--mute-audio'];
const packaged = process.env.SPARK_APP;
const electron = packaged
	? spawn(packaged, ['--remote-debugging-port=' + CDP, ...LOOPBACK, '--use-fake-device-for-media-stream'], { env, stdio: ['ignore', 'pipe', 'pipe'] })
	: spawn(path.join(shellDir, 'node_modules/.bin/electron'), ['.', '--remote-debugging-port=' + CDP, ...LOOPBACK], { cwd: shellDir, env, stdio: ['ignore', 'pipe', 'pipe'] });
let said = '';
electron.stdout.on('data', (d) => (said += d));
electron.stderr.on('data', (d) => (said += d));

let app, guestBrowser;
try {
	for (let i = 0; i < 60 && !app; i++) { await wait(500); try { app = await chromium.connectOverCDP('http://127.0.0.1:' + CDP); } catch {} }
	if (!app) throw new Error('Electron did not open its debugging port');
	const pages = () => app.contexts().flatMap((c) => c.pages());
	let main;
	for (let i = 0; i < 60 && !main; i++) { main = pages().find((p) => p.url().startsWith('app://spark')); if (!main) await wait(500); }
	check(Boolean(main), 'the main window is open');
	await main.waitForFunction(() => window.spark);
	for (let i = 0; i < 40 && !existsSync(path.join(work, '_engine.json')); i++) await wait(250);
	const eng = JSON.parse(readFileSync(path.join(work, '_engine.json'), 'utf8'));
	const api = async (route, body) => { const r = await fetch(`http://127.0.0.1:${eng.port}${route}`, body
		? { method: 'POST', headers: { Authorization: 'Bearer ' + eng.token, 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
		: { headers: { Authorization: 'Bearer ' + eng.token } }); return { status: r.status, ...(await r.json()) }; };
	check((await api('/settings', { studios: ['meet', 'make'] })).status === 200, 'settings: Meet and Make on');
	check(!(await main.evaluate(([relay, key]) => spark.calls.configure({ relay, key }), [relay, key])).error, 'calls set up: the local relay');
	const home = new URL(main.url());
	const route = (r) => main.goto(`app://spark/${r}${home.search}`);
	const text = (p = main) => p.evaluate(() => document.body.innerText);

	// --- 1. the Mac's recorder runs: a Spark call is not recorded over it
	const recording = await api('/meetings', { title: 'A call in another app', mode: 'room', told_everyone: true });
	check(recording.status === 201 && (await api('/meetings/status')).recording, "the Mac's recorder is recording (" + recording.status + ')');
	const started = await main.evaluate(() => spark.calls.start({ title: 'Gaps call' }));
	check(/\/call#room=/.test(started.guest || ''), 'a Spark call is open: ' + (started.guest || started.error));
	let call;
	for (let i = 0; i < 40 && !call; i++) { call = pages().find((p) => p.url().startsWith('app://call/call.html')); if (!call) await wait(250); }
	check(Boolean(call), 'its window is open');
	// a guest from the link (Record waits for someone to record), in a headless Chrome as drive-shell.mjs has it
	guestBrowser = await chromium.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true, args: ['--autoplay-policy=no-user-gesture-required', ...LOOPBACK] });
	const guest = await (await guestBrowser.newContext({ permissions: ['microphone', 'camera'] })).newPage();
	await guest.goto(started.guest + '&tone=660&auto=1&name=Ana');
		const takes = path.join(userData, 'calls'); // the shell's own folder of recordings being made
	const takesNow = () => (existsSync(takes) ? readdirSync(takes).length : 0);
	const before = takesNow();
	check(await until(() => call.evaluate(() => !document.getElementById('record').disabled), 30000), 'the guest is in: Record can be pressed');
	await call.click('#record');
	check(await until(async () => /already recording a meeting on this Mac: stop it in the Library first/.test(await text(call)), 8000), 'Record: the call page says the Mac is already recording, and how to go on');
	await shot(call, '1-refused');
	check(takesNow() === before && !(await call.evaluate(() => document.getElementById('record').classList.contains('on'))), 'nothing was recorded: no take, the button not on');
	// stopped in the Library: then the call records
	check((await api(`/meetings/${recording.slug}/stop`, {})).status < 300, "the Mac's recorder stopped");
	await until(async () => !(await api('/meetings/status')).recording, 8000);
	await call.click('#record');
	check(await until(() => call.evaluate(() => document.getElementById('record').classList.contains('on') || /Stop/i.test(document.getElementById('record').textContent))), 'once it stopped, Record records the call');
	await call.click('#record'); // stop again: nobody joined, so there is nothing to hand over
	await wait(1500);
	await call.close().catch(() => {});

	// --- 2. Delete a past session: a plain call, and a lesson whose pack is kept
	const plain = await api('/calls', { title: 'Catch-up with Ana', lesson: false });
	await api(`/calls/${plain.id}`, { link: relay.replace(/^http:/, 'https:') + '/call#room=' + 'b'.repeat(22), expires: '2026-12-18' });
	await api(`/calls/${plain.id}`, { started: true });
	const lessonPlan = await api('/calls', { title: 'For or since, with Sam', learner: 'Sam' });
	check(lessonPlan.status === 201 && lessonPlan.lesson, 'a planned lesson: ' + lessonPlan.lesson);
	await api(`/rooms/${lessonPlan.lesson}/end`, {});
	await route('meet');
	await main.getByText('Past', { exact: true }).first().click();
	const del = (title) => main.locator('div').filter({ hasText: new RegExp('^' + title) }).locator('button').filter({ hasText: /^Delete( it)?$/ }).first();
	check(await until(() => del('Catch-up with Ana').isVisible()), 'Meet, Past: Delete beside the past call');
	check(await until(() => del('For or since, with Sam').isVisible()), 'and beside the past lesson');
	// the lesson's link is made by the shell after the lesson has ended here: a row's link changing must not share it
	await until(async () => (await api(`/calls/${lessonPlan.id}`)).link, 8000);
	await wait(3500);
	check(!/Not shared|Shared with|Sealing the lesson/.test(await text()), 'nothing is shared that nobody asked to share (the row\'s link came after)');
	await del('For or since, with Sam').click();
	check(await until(async () => /Delete this session from Spark\? Its lesson room goes/.test(await text())), 'the first press asks, in words');
	await shot(main, '2-asked');
	check((await api('/calls')).calls.length === 2, 'nothing deleted yet');
	await main.locator('button').filter({ hasText: /^Delete it$/ }).first().click();
	check(await until(async () => !(await api('/calls')).calls.some((c) => c.id === lessonPlan.id)), 'the second press deletes it');
	check(!existsSync(path.join(work, '_rooms', lessonPlan.lesson)), 'its lesson room is gone');
	check(await until(async () => !/For or since, with Sam/.test(await text())), 'and it is off the list');
	await del('Catch-up with Ana').click();
	await main.locator('button').filter({ hasText: /^Delete it$/ }).first().click();
	check(await until(async () => (await api('/calls')).calls.length === 0), 'the past call goes the same way');
	await shot(main, '3-deleted');
} catch (err) {
	check(false, 'the drive ran to the end: ' + (err.stack || err.message || err));
} finally {
	await guestBrowser?.close().catch(() => {});
	await app?.close().catch(() => {});
	electron.kill();
	await wait(500);
}
if (fails.length) console.log('\n' + said.split('\n').slice(-30).join('\n'));
console.log(fails.length ? `${fails.length} failed` : 'all passed');
process.exit(fails.length ? 1 : 0);
