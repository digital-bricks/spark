// A webinar from Spark itself: the shell (Electron, from this checkout, on a scratch work folder
// and its own user data) makes the webinar on the relay as Claude's create_webinar asks, opens the host's window
// (app://call/webinar.html, with the bridge), records the stage, posts what is going on for get_webinar_live, and when
// it ends the recording is a meeting, the pack is written, and the replay is shared sealed and opened from its link.
//
//   node calls/sfu-standin.mjs
//   cd calls && npx wrangler@4 dev --port 47930 --var REALTIME_APP_ID:local \
//        --var REALTIME_APP_TOKEN:standin-secret-for-local-tests-only --var REALTIME_API:http://127.0.0.1:47940
//   node calls/drive-shell-webinar.mjs <scratch-dir> [--audience 20] [--shots <dir>]
//   SPARK_APP=shell/dist/mac-arm64/Spark.app/Contents/MacOS/Spark node calls/drive-shell-webinar.mjs <scratch-dir>   (a build)
//
// Silent: Spark and every Chrome --mute-audio; the host's microphone is a tone (SPARK_CALL_TEST_TONE).
import { mkdirSync, readFileSync, existsSync, rmSync } from 'node:fs';
import { spawn, execFileSync } from 'node:child_process';
import path from 'node:path';

import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');
const arg = (name, dflt) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : dflt);
const LOOPBACK = ['--disable-features=WebRtcHideLocalIpsWithMdns', '--allow-loopback-in-peer-connection', '--mute-audio'];
const scratch = path.resolve(process.argv.slice(2).find((a, i, all) => !a.startsWith('--') && !['--audience', '--shots'].includes(all[i - 1])) || 'drive-shell-webinar-out');
const AUDIENCE = Number(arg('--audience', '20'));
const shots = arg('--shots', '');
const CDP = Number(process.env.SPARK_CDP_PORT) || 9335;
const relay = (process.env.CALLS_URL || 'http://127.0.0.1:47930').replace(/\/$/, '');
const key = process.env.HOST_KEY || 'dev-host-key-for-local-tests-only';
const shellDir = path.resolve(import.meta.dirname, '../shell');
const work = path.join(scratch, 'work'), userData = path.join(scratch, 'user-data');
for (const d of [work, userData]) { rmSync(d, { recursive: true, force: true }); mkdirSync(d, { recursive: true }); }
if (shots) mkdirSync(shots, { recursive: true });
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const fails = [];
const check = (ok, what) => { console.log((ok ? 'ok   ' : 'FAIL ') + what); if (!ok) fails.push(what); };
/** Opens a panel from the bar (the webinar's room, as the call's): a click only if it is not open, since a second click closes it. */
const pane = async (p, name) => { if ((await p.getAttribute(`[data-tab="${name}"]`, 'aria-expanded')) !== 'true') await p.click(`[data-tab="${name}"]`); };
async function until(fn, ms = 20000) { const end = Date.now() + ms; while (Date.now() < end) { if (await fn().catch(() => false)) return true; await wait(300); } return false; }
const shot = async (p, name) => { if (!shots) return; await wait(400); await p.screenshot({ path: path.join(shots, name + '.png') }).catch(() => {}); };

const env = { ...process.env, SPARK_WORK: work, SPARK_EXPORT: path.join(work, 'export'), SPARK_USER_DATA: userData, SPARK_CALL_TEST_TONE: '440' };
delete env.ELECTRON_RUN_AS_NODE;
try { execFileSync('pkill', ['-9', '-f', `remote-debugging-port=${CDP}`]); await wait(800); } catch {}
// SPARK_APP=<a packaged Spark's executable>: that app, not this checkout's. It does not honour the test tone: Chromium's
// fake microphone (a beep) stands in, so Ana is then asked to hear something from the host, not 440 Hz.
const packaged = process.env.SPARK_APP;
const electron = packaged
	? spawn(packaged, ['--remote-debugging-port=' + CDP, ...LOOPBACK, '--use-fake-device-for-media-stream'], { env, stdio: ['ignore', 'pipe', 'pipe'] })
	: spawn(path.join(shellDir, 'node_modules/.bin/electron'), ['.', '--remote-debugging-port=' + CDP, ...LOOPBACK, '--use-fake-device-for-media-stream'], { cwd: shellDir, env, stdio: ['ignore', 'pipe', 'pipe'] });
let said = '';
electron.stdout.on('data', (d) => (said += d));
electron.stderr.on('data', (d) => (said += d));

let app, browser;
const crowd = [];
try {
	for (let i = 0; i < 60 && !app; i++) { await wait(500); try { app = await chromium.connectOverCDP('http://127.0.0.1:' + CDP); } catch {} }
	if (!app) throw new Error('Electron did not open its debugging port');
	const pages = () => app.contexts().flatMap((c) => c.pages());
	let main;
	for (let i = 0; i < 60 && !main; i++) { main = pages().find((p) => p.url().startsWith('app://spark')); if (!main) await wait(500); }
	check(Boolean(main), 'the main window is open');
	await main.waitForFunction(() => window.spark && window.spark.calls);
	const saved = await main.evaluate(([relay, key]) => spark.calls.configure({ relay, key }), [relay, key]);
	check(!saved.error, 'Settings, Calls: the relay and its key (' + (saved.error || 'saved') + ')');
	const eng = JSON.parse(readFileSync(path.join(work, '_engine.json'), 'utf8'));
	const api = async (route, method = 'GET', body) => { const r = await fetch(`http://127.0.0.1:${eng.port}${route}`, { method, headers: { Authorization: 'Bearer ' + eng.token, 'Content-Type': 'application/json' }, ...(body ? { body: JSON.stringify(body) } : {}) }); return { status: r.status, ...(await r.json()) }; };

	// --- 1. made as create_webinar does: the engine asks, Spark makes it on the relay with its key
	const made = await api('/webinars', 'POST', { title: 'Since or for: the webinar', starts: new Date(Date.now() + 3600e3).toISOString() });
	let w = made;
	for (let i = 0; i < 40 && !w.link && !w.error; i++) { await wait(250); w = await api(`/webinars/${made.id}`); }
	check(/\/w\/[\w-]{22}$/.test(w.link || '') && (w.panel_link || '').startsWith(w.link + '#panel='), 'Spark made the webinar on the relay: its join link and its panel link (' + (w.error || 'made') + ')');
	const kept = JSON.parse(readFileSync(path.join(userData, 'planned-webinars.json'), 'utf8'))[made.id];
	const given = JSON.parse(readFileSync(path.join(work, '_webinars', made.id, 'webinar.json'), 'utf8')).host_key; // the engine's, for sharing
	const shown = JSON.stringify([await api('/webinars'), await api(`/webinars/${made.id}`)]);
	check(kept && kept.host && given && given.length >= 20 && !kept.host.includes(given) && !shown.includes(given), "its host key kept encrypted by Spark, and never in what the engine shows");

	// --- 2. start_webinar: the host's window
	await api(`/webinars/${made.id}/start`, 'POST', {});
	let host;
	for (let i = 0; i < 40 && !host; i++) { host = pages().find((p) => p.url().startsWith('app://call/webinar.html')); if (!host) await wait(250); }
	check(Boolean(host), "Spark opened the webinar's window (app://call/webinar.html)");
	await host.waitForFunction(() => window.wb && wb.id === 'host', null, { timeout: 20000 });
	check(await host.evaluate(() => Boolean(window.sparkCall && sparkCall.webinar)) && !(await host.evaluate(() => location.hash)), 'with the bridge, and no key left in its address');
	check((await api(`/webinars/${made.id}`)).started, '... and said so to the engine');

	// --- 3. attendees: one in Chrome, the rest headless
	browser = await chromium.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true, args: ['--autoplay-policy=no-user-gesture-required', ...LOOPBACK, '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'] });
	const ctx = await browser.newContext({ permissions: ['microphone', 'camera'], viewport: { width: 1280, height: 800 } });
	const ana = await ctx.newPage();
	ana.on('pageerror', (e) => console.log('  pageerror:', e.message));
	await ana.goto(w.link + '#auto=1&name=Ana');
	await ana.waitForFunction(() => window.wb && wb.id);
	const rid = w.link.split('/w/')[1];
	await Promise.all(Array.from({ length: AUDIENCE }, async (_, i) => {
		const r = await fetch(`${relay}/webinars/${rid}/register`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: 'Guest ' + (i + 1) }) }).then((x) => x.json());
		const c = { i, polls: [] };
		await new Promise((ok) => { c.ws = new WebSocket(`${relay.replace(/^http/, 'ws')}/webinars/${rid}/ws?t=${r.token}`); c.ws.onopen = ok; c.ws.onmessage = (e) => { if (e.data === 'pong') return; const m = JSON.parse(e.data); if (m.type === 'poll') c.polls.push(m.poll); }; });
		c.send = (m) => c.ws.send(JSON.stringify(m));
		crowd.push(c);
	}));
	check(await until(() => host.evaluate((n) => wb.n === n, AUDIENCE + 1)), `${AUDIENCE + 1} watching, in Spark's window: "${await host.textContent('#count')}"`);

	// --- 4. the start: recorded in Spark, heard by the attendee
	await host.click('#startBtn');
	check(await until(() => host.evaluate(() => wb.rec && wb.rec.take && document.getElementById('recChip').textContent === 'Recording')), 'started: Spark records the stage (its take: ' + (await host.evaluate(() => wb.rec && wb.rec.take)) + ')');
	const hears = () => ana.evaluate(async () => { const ctx = new AudioContext(), out = []; const an = [...wb.incoming].filter(([k, t]) => k.endsWith(':mic') && t.readyState === 'live').map(([, t]) => { const a = ctx.createAnalyser(); a.fftSize = 4096; ctx.createMediaStreamSource(new MediaStream([t])).connect(a); return a; }); await new Promise((r) => setTimeout(r, 600)); for (const a of an) { const f = new Float32Array(a.frequencyBinCount); a.getFloatFrequencyData(f); let b = 1; for (let i = 2; i < f.length; i++) if (f[i] > f[b]) b = i; out.push(f[b] > -70 ? Math.round(b * ctx.sampleRate / a.fftSize) : 0); } ctx.close(); return out; });
	const heard = await until(async () => (await hears()).some((h) => (packaged ? h > 0 : Math.abs(h - 440) < 30)), 30000);
	check(heard, 'Ana hears Spark\'s host: ' + JSON.stringify(await hears()) + (heard ? '' : ' | the host: ' + await host.evaluate(() => JSON.stringify({ stage: wb.stage.map((x) => ({ role: x.role, session: Boolean(x.session), tracks: x.tracks })), sfu: wb.sfu, log: document.getElementById('log').textContent.slice(-600) })) + ' | Ana: ' + await ana.evaluate(() => JSON.stringify({ incoming: [...wb.incoming.keys()], sfu: wb.sfu }))));
	check(await until(() => ana.evaluate(() => [...document.querySelectorAll('#cams video')].some((v) => v.videoWidth > 0))), '... and sees its camera');
	await shot(host, 'webinar-spark-host');

	// --- 5. what Claude reads, live: the chat, a question, a poll's results
	await ana.fill('#chatText', 'Hello from Ana'); await ana.press('#chatText', 'Enter');
	await pane(ana, 'qa'); await ana.fill('#qaText', 'Is it since 2019 or for 2019?'); await ana.press('#qaText', 'Enter');
	await pane(host, 'polls');
	await host.fill('#pollQ', 'Since or for: "I have lived here ___ six years"');
	await host.fill('#pollOpts', 'since\nfor');
	await host.click('#pollForm button[type="submit"]');
	await until(() => Promise.resolve(crowd.every((c) => c.polls.length === 1)));
	for (const c of crowd) c.send({ type: 'answer', pid: c.polls[0].pid, choice: c.i % 4 === 0 ? 0 : 1 });
	const wantFor = AUDIENCE - Math.ceil(AUDIENCE / 4);
	let live;
	const liveOk = await until(async () => { live = await api(`/webinars/${made.id}/live`); return live.watching === AUDIENCE + 1 && live.chat && live.chat.last.some((l) => l.text === 'Hello from Ana') && live.qa.some((q) => /since 2019/.test(q.text)) && live.polls[0] && live.polls[0].counts[1] === wantFor; }, 15000);
	check(liveOk, 'get_webinar_live: watching, the chat, the question, the poll\'s results (' + JSON.stringify(live && { watching: live.watching, seconds_ago: live.seconds_ago, counts: live.polls && live.polls[0] && live.polls[0].counts, qa: live.qa && live.qa.length }) + ')');
	check(live && live.seconds_ago <= 4 && live.recording && live.recording.take, '... as of a few seconds ago, the recording under way');

	// --- 6. a page presented from Spark's window: its frame from the relay, framed by app://call
	await host.evaluate(() => wbPresent('Present perfect', '<!doctype html><html><head></head><body><h1>Present perfect</h1><p>I have lived here for six years.</p></body></html>'));
	check(await until(() => ana.evaluate(() => { const f = document.getElementById('snapView'); return Boolean(f && /for six years/.test(f.srcdoc)); })), 'Spark presents a page: its own frame runs in Spark\'s window, Ana sees it read-only');
	await shot(host, 'webinar-spark-presenting');
	await host.click('#presentBtn');

	// --- 7. the end: the recording a meeting, the pack written, the registrations kept beside it
	await host.evaluate(() => { window.confirm = () => true; });
	await host.click('#endBtn');
	check(await until(() => ana.isVisible('#ended')), 'Spark ends the webinar: the attendee sees it end');
	let after;
	check(await until(async () => { after = await api(`/webinars/${made.id}`); return after.ended && after.meeting && after.pack; }, 90000), 'the recording is a meeting, the pack written: ' + JSON.stringify(after && { ended: after.ended, meeting: after.meeting, pack: after.pack, error: after.error }));
	const pack = await api(`/webinars/${made.id}/pack`);
	check(pack.chat && pack.chat.some((l) => l.text === 'Hello from Ana') && pack.qa.length === 1 && pack.polls[0].counts[1] === wantFor && pack.pages_presented.includes('Present perfect'), 'get_webinar_pack: the chat, the Q&A, the poll, the page presented');
	check(pack.recording && pack.recording.video && pack.recording.sound && existsSync(path.join(pack.folder, 'stage.webm')) && existsSync(path.join(pack.folder, 'sound.m4a')), "the stage's recording beside it: its picture and its sound");
	check(pack.registered === AUDIENCE + 1, 'who registered, kept in Spark (' + pack.registered + ')');
	const meeting = await api(`/meetings/${encodeURIComponent(after.meeting)}`);
	check(meeting && (meeting.meeting || meeting).title === 'Since or for: the webinar', 'in the Library, under the webinar\'s title');
	const offline = await ctx.newPage();
	await offline.goto('file://' + path.join(pack.folder, 'replay.html'));
	check(await until(() => offline.evaluate(() => window.replayReady === true && document.getElementById('video').src.endsWith('stage.webm'))), 'replay.html plays from the pack\'s folder, the stage\'s recording in it');
	await offline.evaluate(() => { const s = document.getElementById('scrub'); s.value = s.max; s.dispatchEvent(new Event('input')); });
	check(await until(() => offline.evaluate(() => /Hello from Ana/.test(document.getElementById('chat').textContent))), '... with its chat');
	await shot(offline, 'webinar-pack-replay');

	// --- 8. share_webinar_pack: sealed, with the stage's sound; opened from its link; revoked
	const shared = await api(`/webinars/${made.id}/share`, 'POST', { days: 7, sound: true });
	check(shared.status === 200 && /\/wr\/[\w-]{22}#k=/.test(shared.link || '') && shared.sound, 'shared, with its sound: ' + JSON.stringify({ status: shared.status, bytes: shared.bytes, error: shared.error }));
	const viewer = await ctx.newPage();
	await viewer.goto(shared.link || 'about:blank');
	check(await until(() => viewer.evaluate(() => window.replayReady === true), 30000) && await until(() => viewer.evaluate(() => { const s = document.getElementById('scrub'); s.value = s.max; s.dispatchEvent(new Event('input')); return /Hello from Ana/.test(document.getElementById('chat').textContent); })), 'the replay link opens it in a browser, its chat in it');
	check(await until(() => viewer.evaluate(() => { const a = document.getElementById('sound'); return !a.hidden && a.src.startsWith('blob:'); })), '... the stage\'s sound with it, opened in the page');
	check(!(await api(`/webinars/${made.id}/pack`)).chat.some((l) => /@/.test(l.text)) && !readFileSync(path.join(pack.folder, 'data.json'), 'utf8').includes('Guest 3"'), 'no registration in what is shared');
	const revoked = await api(`/webinars/${made.id}/unshare`, 'POST', {});
	check(revoked.status === 200 && revoked.revoked, 'revoked');
	const gone = await ctx.newPage(); await gone.goto(shared.link || 'about:blank');
	check(await until(() => gone.evaluate(() => /Nothing is shared/.test(document.getElementById('status').textContent))), '... and the link says nothing is shared now');
} catch (err) {
	check(false, err.message);
} finally {
	for (const c of crowd) try { c.ws.close(); } catch {}
	await browser?.close();
	electron.kill('SIGTERM');
	for (let i = 0; i < 60 && electron.exitCode === null && electron.signalCode === null; i++) await wait(500);
	try { execFileSync('pkill', ['-9', '-f', `remote-debugging-port=${CDP}`]); } catch {}
	if (fails.length) console.log('--- the shell said:\n' + said.slice(-3000));
	console.log(fails.length ? `${fails.length} failed` : 'all passed');
	process.exit(fails.length ? 1 : 0);
}
