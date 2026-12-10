// A group call of four, driven silently: Spark (this checkout's shell) is the
// host, with three guests in Chrome: Ana on a desktop, Sam and Leo on phones. Every Chrome runs with --mute-audio and
// a page's sound is a test tone (440 the host, 660 Ana, 770 Sam, 880 Leo): what each hears is read from the tracks it
// receives, never from a speaker. The cameras are Chromium's fake one (a moving picture), so the bytes are a call's.
//
//   cd calls && npx wrangler@4 dev --port 47930          (the relay of this checkout)
//   node calls/drive-group.mjs <scratch> [--soak <minutes>]
//
// What it checks: four meshed, each hearing the three others; the caps; the grid (2×2 on a phone); a fifth refused; a
// guest reloads and only they reconnect; chat to all, each line once; the lesson per learner (follow, who is where,
// control to one by name, a request with its name, ink by person, answers by name); the recording a track a person;
// Remove; the pack and get_call_live by learner; the notes per learner in the replay.
import { execFileSync, spawn } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import path from 'node:path';

import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');
const LOOPBACK = ['--disable-features=WebRtcHideLocalIpsWithMdns', '--allow-loopback-in-peer-connection', '--mute-audio'];
const FAKE = ['--use-fake-device-for-media-stream'];
const MEDIA = ['microphone', 'camera'];
const PHONE = { viewport: { width: 390, height: 844 }, deviceScaleFactor: 3, isMobile: true, hasTouch: true, userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1' };
const SOAK = process.argv.includes('--soak') ? Number(process.argv[process.argv.indexOf('--soak') + 1]) || 20 : 0;
const scratch = path.resolve(process.argv.slice(2).find((a, i, all) => !a.startsWith('--') && all[i - 1] !== '--soak') || 'drive-group-out');
const CDP = Number(process.env.SPARK_CDP_PORT) || 9334;
const relay = (process.env.CALLS_URL || 'http://127.0.0.1:47930').replace(/\/$/, '');
const key = process.env.HOST_KEY || 'dev-host-key-for-local-tests-only';
const shellDir = path.resolve(import.meta.dirname, '../shell');
const work = path.join(scratch, 'work'), userData = path.join(scratch, 'user-data');
for (const d of [work, userData]) { rmSync(d, { recursive: true, force: true }); mkdirSync(d, { recursive: true }); }
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const fails = [];
const check = (ok, what) => { console.log((ok ? 'ok   ' : 'FAIL ') + what); if (!ok) fails.push(what); };
async function until(fn, ms = 15000) { const end = Date.now() + ms; while (Date.now() < end) { if (await fn().catch(() => false)) return true; await wait(250); } return false; }

const env = { ...process.env, SPARK_WORK: work, SPARK_EXPORT: path.join(work, 'export'), SPARK_USER_DATA: userData, SPARK_CALL_TEST_TONE: '440' };
delete env.ELECTRON_RUN_AS_NODE;
try { execFileSync('pkill', ['-9', '-f', `remote-debugging-port=${CDP}`]); await wait(800); } catch {}
const electron = spawn(path.join(shellDir, 'node_modules/.bin/electron'), ['.', '--remote-debugging-port=' + CDP, ...LOOPBACK, ...FAKE], { cwd: shellDir, env, stdio: ['ignore', 'pipe', 'pipe'] });
let said = '';
electron.stdout.on('data', (d) => (said += d));
electron.stderr.on('data', (d) => (said += d));

/** CPU % and resident MB of a process and everything under it, or of every process whose command has `match`. */
function usage({ root, match }) {
	const rows = execFileSync('ps', ['-A', '-o', 'pid=,ppid=,%cpu=,rss=,command='], { encoding: 'utf8' }).trim().split('\n').map((l) => { const m = l.trim().match(/^(\d+)\s+(\d+)\s+([\d.]+)\s+(\d+)\s+(.*)$/); return m && { pid: +m[1], ppid: +m[2], cpu: +m[3], rss: +m[4], cmd: m[5] }; }).filter(Boolean);
	let mine;
	if (match) mine = rows.filter((r) => r.cmd.includes(match));
	else { const set = new Set([root]); let grew = true; while (grew) { grew = false; for (const r of rows) if (set.has(r.ppid) && !set.has(r.pid)) { set.add(r.pid); grew = true; } } mine = rows.filter((r) => set.has(r.pid)); }
	return { cpu: Math.round(mine.reduce((a, r) => a + r.cpu, 0)), mb: Math.round(mine.reduce((a, r) => a + r.rss, 0) / 1024), procs: mine.length };
}

/** What a page hears: the loudest frequency of each live incoming audio track, snapped to the drive's tones. */
const TONES = [440, 660, 770, 880, 990];
const hears = (p) => p.evaluate(async (TONES) => {
	const ctx = new AudioContext(); const out = [];
	for (const x of call.peers.values()) {
		if (!x.pc || !x.here) continue;
		for (const r of x.pc.getReceivers()) {
			if (!r.track || r.track.kind !== 'audio' || r.track.readyState !== 'live') continue;
			const a = ctx.createAnalyser(); a.fftSize = 4096; ctx.createMediaStreamSource(new MediaStream([r.track])).connect(a);
			await new Promise((ok) => setTimeout(ok, 400));
			const f = new Float32Array(a.frequencyBinCount); a.getFloatFrequencyData(f);
			let best = 0; for (let i = 1; i < f.length; i++) if (f[i] > f[best]) best = i;
			const hz = best * ctx.sampleRate / a.fftSize;
			out.push(f[best] > -60 ? TONES.reduce((m, y) => (Math.abs(y - hz) < Math.abs(m - hz) ? y : m)) : 0);
		}
	}
	ctx.close();
	return out.sort();
}, TONES);
/** Each page's view of the mesh: per other person, their name and whether connected, with video coming in. */
const mesh = (p) => p.evaluate(() => [...call.peers.values()].filter((x) => x.here).map((x) => ({ name: x.name || x.role, pc: x.pc && x.pc.connectionState, video: x.pc ? x.pc.getReceivers().filter((r) => r.track && r.track.kind === 'video' && r.track.readyState === 'live' && !r.track.muted).length : 0 })));
/** Bytes per other person (sent, received) from each pair's stats. */
const bytes = (p) => p.evaluate(async () => {
	const out = {};
	for (const x of call.peers.values()) {
		if (!x.pc) continue;
		let sent = 0, got = 0, h = 0;
		(await x.pc.getStats()).forEach((r) => { if (r.type === 'outbound-rtp') { sent += r.bytesSent || 0; if (r.kind === 'video' && r.frameHeight) h = Math.max(h, r.frameHeight); } if (r.type === 'inbound-rtp') got += r.bytesReceived || 0; });
		out[x.name || x.role] = { sent, got, h };
	}
	return out;
}).catch(() => ({}));
/** A track's loudest test tone, from its file (Goertzel at each tone, over its first seconds). */
function toneOf(file) {
	const pcm = execFileSync('ffmpeg', ['-loglevel', 'error', '-i', file, '-ss', '1', '-t', '4', '-ac', '1', '-ar', '8000', '-f', 'f32le', '-'], { maxBuffer: 1 << 26 });
	const s = new Float32Array(pcm.buffer, pcm.byteOffset, pcm.length / 4);
	const power = (f) => { const w = 2 * Math.PI * f / 8000, c = 2 * Math.cos(w); let a = 0, b = 0; for (const x of s) { const n = x + c * a - b; b = a; a = n; } return a * a + b * b - c * a * b; };
	const ps = TONES.map(power);
	return TONES[ps.indexOf(Math.max(...ps))];
}

let app, browser;
try {
	for (let i = 0; i < 60 && !app; i++) { await wait(500); try { app = await chromium.connectOverCDP('http://127.0.0.1:' + CDP); } catch {} }
	if (!app) throw new Error('Electron did not open its debugging port');
	const pages = () => app.contexts().flatMap((c) => c.pages());
	let main;
	for (let i = 0; i < 60 && !main; i++) { main = pages().find((p) => p.url().startsWith('app://spark')); if (!main) await wait(500); }
	check(Boolean(main), 'the main window is open');
	await main.waitForFunction(() => window.spark && window.spark.calls);
	const conf = await main.evaluate(([relay, key]) => spark.calls.configure({ relay, key }), [relay, key]);
	check(!conf.error, 'Spark set up for the relay: ' + JSON.stringify(conf));
	const engine = JSON.parse(readFileSync(path.join(work, '_engine.json'), 'utf8'));
	const api = async (route) => (await fetch(`http://127.0.0.1:${engine.port}${route}`, { headers: { Authorization: 'Bearer ' + engine.token } })).json();
	const apiPost = async (route, body) => { const r = await fetch(`http://127.0.0.1:${engine.port}${route}`, { method: 'POST', headers: { Authorization: 'Bearer ' + engine.token, 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) }); return { status: r.status, ...(await r.json()) }; };
	const home = new URL(main.url());
	await main.goto(`app://spark/meet${home.search}`);
	await main.getByRole('button', { name: 'Start a call' }).waitFor({ timeout: 8000 });
	await wait(1000);
	await main.getByLabel('Name', { exact: true }).last().fill('Group drive');
	await main.getByRole('button', { name: 'Start a call' }).click();
	const startSaid = await main.getByText(/^(The call is open|Not started)/).first().textContent({ timeout: 10000 }).catch(() => '');
	const link = (startSaid.match(/https?:\/\/\S+/) || [])[0];
	check(/\/call#room=/.test(link || ''), 'Spark started a call: ' + startSaid);
	let call;
	for (let i = 0; i < 40 && !call; i++) { call = pages().find((p) => p.url().startsWith('app://call/call.html')); if (!call) await wait(250); }
	check(Boolean(call), 'the call window is open');
	const callSaid = [];
	call.on('pageerror', (e) => callSaid.push(e.message.slice(0, 200)));

	browser = await chromium.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true, args: ['--autoplay-policy=no-user-gesture-required', ...LOOPBACK, ...FAKE] });
	const relayFrames = { call: 0 }, destsTo = {};
	const open = async (name, tone, phone) => {
		const p = await (await browser.newContext({ permissions: MEDIA, ...(phone ? PHONE : {}) })).newPage();
		p.on('pageerror', (e) => console.log(`  ${name} pageerror:`, e.message.slice(0, 200)));
		p.on('websocket', (ws) => {
			if (!/\/rooms\//.test(ws.url())) return; // the call's signalling (the lesson's socket is /ws/<id>)
			ws.on('framesent', () => relayFrames.call++);
			// what the relay hands this page: a message addressed to one person goes to them alone
			ws.on('framereceived', ({ payload }) => { try { const m = JSON.parse(payload); if (m.dest) (destsTo[name] = destsTo[name] || []).push(m.dest); } catch {} });
		});
		await p.goto(`${link}&tone=${tone}&auto=1&name=${name}`);
		return p;
	};
	const ana = await open('Ana', 660, false);
	await until(() => call.evaluate(() => [...call.peers.values()].some((x) => x.here && x.pc && x.pc.connectionState === 'connected')), 20000);
	const sam = await open('Sam', 770, true);
	const leo = await open('Leo', 880, true);
	const guests = { Ana: ana, Sam: sam, Leo: leo };
	const all = [call, ana, sam, leo];
	const four = () => Promise.all(all.map(mesh)).then((ms) => ms.every((m) => m.length === 3 && m.every((x) => x.pc === 'connected')));
	check(await until(four, 30000), 'four people, each connected to the three others: ' + JSON.stringify(await Promise.all(all.map(mesh))));
	const ids = await Promise.all(all.map((p) => p.evaluate(() => call.myId)));
	check(ids[0] === 'host' && new Set(ids).size === 4, 'the host is "host", each guest an id of their own: ' + JSON.stringify(ids.map((x) => x.slice(0, 6))));
	const strays = Object.fromEntries(['Ana', 'Sam', 'Leo'].map((n, i) => [n, (destsTo[n] || []).filter((d) => d !== ids[i + 1]).length]));
	check(Object.values(strays).every((k) => k === 0) && (destsTo.Ana || []).length > 0, "signalling goes to the one it names: no guest was handed another's (" + JSON.stringify(strays) + ', Ana got ' + (destsTo.Ana || []).length + ' of her own)');
	const names = await call.evaluate(() => [...call.peers.values()].map((x) => x.name).sort().join());
	check(names === 'Ana,Leo,Sam', 'the host knows each guest by name: ' + names);
	await wait(1500);
	const heard = await Promise.all(all.map(hears));
	check(JSON.stringify(heard) === JSON.stringify([[660, 770, 880], [440, 770, 880], [440, 660, 880], [440, 660, 770]]), 'each hears exactly the three others (their tracks, not a speaker): ' + JSON.stringify(heard));

	// cameras on, everyone: then the caps, the pictures, the grid
	for (const p of all) { if (p === sam || p === leo) await p.tap('#cam').catch(() => {}); else await p.click('#cam').catch(() => {}); }
	for (const p of [call, ana]) await p.mouse.move(5, 5).catch(() => {}); // no tooltip left in the pictures
	await until(() => Promise.all(all.map(mesh)).then((ms) => ms.every((m) => m.every((x) => x.video >= 1))), 20000);
	const videoIn = await Promise.all(all.map(mesh));
	check(videoIn.every((m) => m.every((x) => x.video >= 1)), "each sees the three others' cameras: " + JSON.stringify(videoIn.map((m) => m.map((x) => x.video))));
	const caps = await Promise.all(all.map((p) => p.evaluate(() => window.callCaps)));
	check(caps.every((c) => c && c.h === 360 && c.bitrate === 500000), 'four people: each sends 360p at 500 kb/s at most, to each: ' + JSON.stringify(caps[0]));
	const grid = async (p) => p.evaluate(() => { const ts = [...document.querySelectorAll('#stage .tile:not(.lesson)')].filter((t) => !t.hidden && t.offsetParent); const rs = ts.map((t) => t.getBoundingClientRect()); return { cls: document.getElementById('stage').className, n: ts.length, cols: new Set(rs.map((r) => Math.round(r.left))).size, rows: new Set(rs.map((r) => Math.round(r.top))).size, speaking: ts.filter((t) => t.classList.contains('speaking')).length, w: innerWidth, sideways: document.documentElement.scrollWidth - innerWidth }; });
	await wait(2000);
	const hostGrid = await grid(call), phoneGrid = await grid(sam);
	check(/grid/.test(hostGrid.cls) && hostGrid.n === 4 && hostGrid.speaking >= 1, "Spark's call window: a grid of the four, the one speaking ringed: " + JSON.stringify(hostGrid));
	check(phoneGrid.n === 4 && phoneGrid.cols === 2 && phoneGrid.rows === 2 && phoneGrid.sideways <= 0, 'a phone: the four as 2×2, nothing sideways: ' + JSON.stringify(phoneGrid));
	await call.screenshot({ path: path.join(scratch, 'call-window-4.png') });
	await sam.screenshot({ path: path.join(scratch, 'phone-guest-4.png') });
	await ana.screenshot({ path: path.join(scratch, 'desktop-guest-4.png') });

	// what a phone sends and takes with three others, over 10 s (4G: a few Mb/s up, more down)
	const b0 = await bytes(sam); await wait(10000); const b1 = await bytes(sam);
	const kbps = (k) => Math.round(Object.keys(b1).reduce((a, n) => a + (b1[n][k] - ((b0[n] || {})[k] || 0)), 0) * 8 / 10 / 1000);
	const phoneRate = { up: kbps('sent'), down: kbps('got'), heights: Object.fromEntries(Object.entries(b1).map(([n, v]) => [n, v.h])) };
	check(phoneRate.up > 100 && phoneRate.up <= 2000 && phoneRate.down <= 2500 && Object.values(phoneRate.heights).every((h) => h <= 360), 'a phone with three others: ' + phoneRate.up + ' kb/s up, ' + phoneRate.down + ' kb/s down, pictures at ' + JSON.stringify(phoneRate.heights) + ' px');

	// a fifth: told the call is full; nobody else put out
	const fifth = await open('Fifth', 990, false);
	check(await until(() => fifth.evaluate(() => !document.getElementById('ended').hidden && document.getElementById('endedTitle').textContent === 'This call is full (4 people)')), 'a fifth is told: ' + await fifth.evaluate(() => document.getElementById('endedTitle').textContent));
	await wait(1000);
	check(await four(), '... and the four are still connected');
	await fifth.context().close();

	// chat: one line to everyone, each once; a guest's line too
	const lines = (p) => p.evaluate(() => [...document.querySelectorAll('#chatList li:not(.empty) .text')].map((t) => t.textContent));
	const send = async (p, text, touch) => { if (touch) await p.tap('#chatBtn'); else await p.click('#chatBtn'); await p.fill('#chatText', text); await p.press('#chatText', 'Enter'); if (touch) await p.tap('#chatClose'); else await p.click('#chatClose'); };
	await send(call, 'Hello, all three');
	await send(sam, 'Hi from Sam', true);
	await wait(2000);
	const chats = await Promise.all(all.map(lines));
	check(chats.every((c) => c.filter((t) => t === 'Hello, all three').length === 1 && c.filter((t) => t === 'Hi from Sam').length === 1), 'chat: each line reaches all four, once: ' + JSON.stringify(chats));

	// the recording: a track a person
	await call.click('#record');
	const told = await Promise.all([ana, sam, leo].map((p) => p.waitForFunction(() => !document.getElementById('recBanner').hidden, null, { timeout: 5000 }).then(() => true, () => false)));
	check(told.every(Boolean), 'recording: each guest sees the notice');

	// The lesson, with three learners
	await call.click('#lessonBtn');
	const trainerFrame = async () => { for (let i = 0; i < 60; i++) { const f = call.frames().find((x) => /\/rooms\/[^/]+\/trainer/.test(x.url())); if (f) return f; await wait(250); } return null; };
	const learnerFrame = async (g) => { for (let i = 0; i < 60; i++) { const f = g.frames().find((x) => /\/r\/[A-Za-z0-9_-]{22}/.test(x.url())); if (f) return f; await wait(250); } return null; };
	const tf = await trainerFrame();
	const lfs = {};
	for (const [n, g] of Object.entries(guests)) lfs[n] = await learnerFrame(g);
	check(tf && Object.values(lfs).every(Boolean), 'the lesson opens in the call window and on each guest\'s page');
	const whoNow = () => tf.evaluate(() => document.getElementById('who').textContent);
	check(await until(() => whoNow().then((t) => ['Ana', 'Sam', 'Leo'].every((n) => t.includes(n))), 20000), 'the three are in the lesson, by the names they gave the call: ' + await whoNow());
	const rooms = await api('/rooms');
	const lesson = rooms[0] && rooms[0].slug;
	const ACTIVITY = '<!doctype html><html><head><title>For or since</title></head><body style="font:20px sans-serif"><p>I have lived here ___ 2019.</p><button id="check" style="font-size:24px;padding:16px 32px" onclick="window.sparkRoom && sparkRoom.result({id: \'Q1\', type: \'cloze\', prompt: \'I have lived here ___ 2019.\', given: \'for\', expected: \'since\', ok: false, explain: \'2019 is a starting point.\'}); this.textContent = \'Checked\'">Check</button></body></html>';
	check((await apiPost(`/rooms/${lesson}/tabs`, { title: 'Since or for', html: ACTIVITY, show: true })).status === 201, 'an activity put in the lesson');
	const shows = (lf, re) => lf.waitForFunction((re) => [...document.querySelectorAll('#mirror iframe')].some((f) => { try { return new RegExp(re).test(f.contentDocument.body.innerText); } catch { return false; } }), re, { timeout: 15000 }).then(() => true, () => false);
	const seen = await Promise.all(Object.values(lfs).map((lf) => shows(lf, 'lived here')));
	check(seen.every(Boolean), 'each learner sees it: ' + JSON.stringify(seen));
	const tabN = await tf.evaluate(() => { const m = {}; window.__room.tabs.forEach((t) => { m[t.title] = t.n; }); return m; });
	const sinceN = tabN['Since or for'], notesN = tabN.Notes;
	const tapOrClick = async (lf, sel, phone) => { if (phone) await lf.tap(sel); else await lf.click(sel); };
	const isPhone = { Ana: false, Sam: true, Leo: true };

	// follow, per learner: Sam and Leo each open Notes; the trainer sees who is where; each comes back on their own
	for (const n of ['Sam', 'Leo']) { const b = lfs[n].locator('#tabs button', { hasText: 'Notes' }).first(); await b.tap(); }
	await until(() => tf.evaluate(() => /Sam is looking at “Notes”/.test(document.getElementById('looking').textContent) && /Leo is looking at “Notes”/.test(document.getElementById('looking').textContent)), 6000);
	const looking = await tf.evaluate(() => ({ text: document.getElementById('looking').textContent, notesTab: [...document.querySelectorAll('#tabs button')].map((b) => b.title).find((t) => /looking at this/.test(t)) || '' }));
	const anaLook = await lfs.Ana.evaluate(() => ({ look: __learner.look, follow: __learner.follow }));
	check(/Sam is looking at “Notes”/.test(looking.text) && /Leo is looking at “Notes”/.test(looking.text) && /Sam/.test(looking.notesTab) && /Leo/.test(looking.notesTab) && anaLook.look === sinceN && anaLook.follow, 'follow per learner: Sam and Leo on Notes, Ana still following, the trainer told who is where: ' + JSON.stringify({ looking, anaLook }));
	await lfs.Sam.tap('#follow');
	await until(() => tf.evaluate(() => !/Sam/.test(document.getElementById('looking').textContent)), 5000);
	const afterSam = await tf.evaluate(() => document.getElementById('looking').textContent);
	check(!/Sam/.test(afterSam) && /Leo is looking at “Notes”/.test(afterSam), 'Sam follows again; Leo stays on Notes: ' + JSON.stringify(afterSam));
	await lfs.Leo.tap('#follow');
	await until(() => tf.evaluate(() => document.getElementById('looking').hidden || !document.getElementById('looking').textContent), 5000);

	// control: a request names who asks; the menu gives control to one by name; the others are told who has it
	await lfs.Leo.tap('#ask');
	check(await until(() => tf.evaluate(() => /Leo asks for control/.test(document.getElementById('feed').textContent)), 5000), 'a request shows who is asking: "Leo asks for control"');
	const menuLabel = await tf.evaluate(() => document.getElementById('control').textContent);
	await tf.click('#control');
	const menu = await tf.evaluate(() => [...document.querySelectorAll('#controlMenu button')].map((b) => b.textContent));
	check(/Give control to/.test(menuLabel) && ['Ana', 'Sam', 'Leo'].every((n) => menu.includes('Give control to ' + n)), 'the control button opens a menu of the learners by name: ' + JSON.stringify({ menuLabel, menu }));
	await tf.locator('#controlMenu button', { hasText: 'Give control to Sam' }).click();
	const ctl = async () => Object.fromEntries(await Promise.all(Object.entries(lfs).map(async ([n, lf]) => [n, await lf.evaluate(() => document.getElementById('ctl').textContent)])));
	await until(() => ctl().then((c) => c.Sam === 'You have control'), 5000);
	const c1 = await ctl();
	check(c1.Sam === 'You have control' && c1.Ana === 'Sam has control' && c1.Leo === 'Sam has control' && /Control: Sam/.test(await tf.evaluate(() => document.getElementById('control').textContent)), 'control to Sam: he has it, the others are told "Sam has control": ' + JSON.stringify(c1));
	await sam.screenshot({ path: path.join(scratch, 'phone-sam-has-control.png') });
	await leo.screenshot({ path: path.join(scratch, 'phone-leo-sam-has-control.png') });
	/** A learner presses Check in their own copy of the page (their hands on the trainer's page while they have control). */
	const pressCheck = async (n) => {
		const lf = lfs[n], g = guests[n];
		const at = await lf.evaluate(() => { for (const f of document.querySelectorAll('#mirror iframe')) { try { const b = f.contentDocument.getElementById('check'); if (b && f.offsetParent) { const r = b.getBoundingClientRect(), o = f.getBoundingClientRect(), s = o.width / f.offsetWidth || 1; return { x: o.x + (r.x + r.width / 2) * s, y: o.y + (r.y + r.height / 2) * s }; } } catch {} } return null; });
		const off = await g.evaluate(() => { const r = document.querySelector('.tile.lesson iframe').getBoundingClientRect(); return { x: r.x, y: r.y }; });
		if (!at) return false;
		if (isPhone[n]) await g.touchscreen.tap(off.x + at.x, off.y + at.y); else await g.mouse.click(off.x + at.x, off.y + at.y);
		return true;
	};
	const liveBy = async () => { const l = await api(`/rooms/${lesson}/live`); return l; };
	await pressCheck('Sam');
	let live = null;
	await until(async () => { live = await liveBy(); return live.learners && live.learners.Sam; }, 10000);
	check(live && live.learners && live.learners.Sam && live.learners.Sam.mistakes.length === 1 && live.answers.some((a) => a.by === 'Sam'), "Sam's answer, given while he has control, is his (get_call_live): " + JSON.stringify(live && live.learners));
	// Leo, without control, taps the page: told who has it, and the trainer hears of it by name
	await pressCheck('Leo');
	const leoTold = await lfs.Leo.waitForFunction(() => !document.getElementById('toast').hidden && document.getElementById('toast').textContent, null, { timeout: 5000 }).then((h) => h.jsonValue(), () => '');
	check(/Sam has control/.test(leoTold), 'Leo taps the page without control: "' + leoTold + '"');
	check(await until(() => tf.evaluate(() => /Leo tried to use the page/.test(document.getElementById('feed').textContent)), 5000), 'the trainer is told "Leo tried to use the page"');
	// control to Ana, from the menu: her answer hers
	await tf.click('#control');
	await tf.locator('#controlMenu button', { hasText: 'Give control to Ana' }).click();
	await until(() => ctl().then((c) => c.Ana === 'You have control'), 5000);
	const c2 = await ctl();
	check(c2.Ana === 'You have control' && c2.Sam === 'Ana has control' && c2.Leo === 'Ana has control', 'control moved to Ana: ' + JSON.stringify(c2));
	await pressCheck('Ana');
	await until(async () => { live = await liveBy(); return live.learners && live.learners.Ana; }, 10000);
	check(live.learners.Ana && live.learners.Ana.answers === 1 && live.learners.Sam.answers === 1 && !live.learners.Leo && live.control === 'Ana', 'get_call_live: an answer each for Sam and Ana, none for Leo, Ana has control: ' + JSON.stringify({ learners: Object.fromEntries(Object.entries(live.learners).map(([k, v]) => [k, v.answers])), control: live.control, here: live.here }));
	check(['Ana', 'Sam', 'Leo'].every((n) => (live.here || []).includes(n)), 'get_call_live: who is here: ' + JSON.stringify(live.here));
	await tf.click('#control');
	await tf.locator('#controlMenu button', { hasText: 'Take control back' }).click();

	// ink by person: Ana draws with the mouse, Sam with a finger; each has their own colour; Ana's Clear takes hers only
	const drawAs = async (n, y) => {
		const lf = lfs[n], g = guests[n];
		if (isPhone[n]) await lf.tap('#inkBtn'); // a phone's ink tools fold away behind Draw; a desktop shows them
		await tapOrClick(lf, '[data-tool="pen"]', isPhone[n]);
		const box = await lf.locator('#ink').boundingBox();
		const x0 = box.x + box.width * 0.2, y0 = box.y + box.height * y;
		if (!isPhone[n]) { await g.mouse.move(x0, y0); await g.mouse.down(); for (let i = 1; i <= 10; i++) await g.mouse.move(x0 + i * box.width * 0.04, y0 + Math.sin(i) * 8); await g.mouse.up(); }
		else {
			const cdp = await g.context().newCDPSession(g);
			const t = (type, x, yy) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints: type === 'touchEnd' ? [] : [{ x, y: yy }] });
			await t('touchStart', x0, y0); for (let i = 1; i <= 10; i++) { await t('touchMove', x0 + i * box.width * 0.04, y0 + Math.sin(i) * 8); await wait(16); } await t('touchEnd');
			await cdp.detach();
		}
		await tapOrClick(lf, '[data-tool=""]', isPhone[n]);
	};
	await drawAs('Ana', 0.4);
	await drawAs('Sam', 0.6);
	const strokesAt = (f, ref) => f.evaluate((ref) => (ref === 'trainer' ? __room.ink() : __learner.ink()).strokes().map((s) => ({ who: s.who, by: s.by, name: s.name, color: s.color })), ref);
	await until(() => strokesAt(tf, 'trainer').then((s) => s.length >= 2), 6000);
	const s1 = await strokesAt(tf, 'trainer');
	const anaS = s1.find((s) => s.name === 'Ana'), samS = s1.find((s) => s.name === 'Sam');
	check(anaS && samS && anaS.color !== samS.color && anaS.who !== samS.who, "ink: Ana's and Sam's strokes are theirs, each in their own colour: " + JSON.stringify(s1));
	await until(() => strokesAt(lfs.Leo, 'learner').then((s) => s.length >= 2), 6000);
	check((await strokesAt(lfs.Leo, 'learner')).length >= 2, "Leo sees both learners' ink");
	await lfs.Ana.click('#clear');
	await wait(1500);
	const s2 = { trainer: await strokesAt(tf, 'trainer'), Leo: await strokesAt(lfs.Leo, 'learner'), Sam: await strokesAt(lfs.Sam, 'learner') };
	check(Object.values(s2).every((s) => s.length === 1 && s[0].who === samS.who), "ink: Ana's Clear takes only her strokes, everywhere; Sam's stays: " + JSON.stringify(Object.fromEntries(Object.entries(s2).map(([k, v]) => [k, v.map((s) => s.who)]))));
	await lfs.Ana.click('[data-tool=""]').catch(() => {});
	await call.mouse.move(5, 5);
	await call.screenshot({ path: path.join(scratch, 'lesson-host-4.png') });
	await sam.screenshot({ path: path.join(scratch, 'lesson-phone-4.png') });
	const lessonLayout = await sam.evaluate(() => ({ lesson: !document.querySelector('#stage .tile.lesson').hidden, strip: [...document.querySelectorAll('#strip .tile')].filter((t) => t.offsetParent).length, sideways: document.documentElement.scrollWidth - innerWidth }));
	check(lessonLayout.lesson && lessonLayout.strip >= 3 && lessonLayout.sideways <= 0, 'a phone in the lesson: the lesson large, the three others in the strip: ' + JSON.stringify(lessonLayout));

	// recording, in the lesson, on a phone: the notice is shown, and not on the lesson (its buttons are at its top)
	const banner = await sam.evaluate(() => { const b = document.getElementById('recBanner'), r = b.getBoundingClientRect(), l = document.querySelector('#stage .tile.lesson').getBoundingClientRect(); return { shown: !b.hidden && r.width > 0, over: r.left < l.right && r.right > l.left && r.top < l.bottom && r.bottom > l.top, at: [Math.round(r.left), Math.round(r.top)] }; });
	check(banner.shown && !banner.over, "a phone, recording, in the lesson: the notice shown, over the people, not on the lesson's buttons: " + JSON.stringify(banner));
	// a guest reloads: only they reconnect; the others' connections are the same ones
	await call.evaluate(() => { for (const x of call.peers.values()) if (x.pc) x.pc.__mark = x.name || x.role; });
	await ana.evaluate(() => { for (const x of call.peers.values()) if (x.pc) x.pc.__mark = x.name || x.role; });
	const samId = await sam.evaluate(() => call.myId);
	await sam.reload();
	check(await until(four, 30000), 'Sam reloads: the four are connected again');
	const marks = { host: await call.evaluate(() => [...call.peers.values()].filter((x) => x.here).map((x) => (x.name || x.role) + ':' + (x.pc.__mark || 'new'))), Ana: await ana.evaluate(() => [...call.peers.values()].filter((x) => x.here).map((x) => (x.name || x.role) + ':' + (x.pc.__mark || 'new'))) };
	const samIdAfter = await sam.evaluate(() => call.myId);
	check(samIdAfter === samId && marks.host.includes('Sam:new') && marks.host.includes('Ana:Ana') && marks.host.includes('Leo:Leo') && marks.Ana.includes('Sam:new') && marks.Ana.includes('Leo:Leo') && marks.Ana.includes('host:host'), 'only Sam reconnects (the same id), every other pair untouched: ' + JSON.stringify({ samId: samIdAfter === samId, ...marks }));
	lfs.Sam = await learnerFrame(sam);
	const heard2 = await hears(sam);
	check(JSON.stringify(heard2) === '[440,660,880]', 'Sam hears the three again: ' + JSON.stringify(heard2));

	// the soak (--soak <minutes>): four people, cameras on, the lesson going; sampled each minute
	if (SOAK) await soak();

	// Remove: the host removes Leo (two steps); Leo is told, the others too; Leo's tab cannot come back
	await call.click('#peopleBtn');
	const leoId = await leo.evaluate(() => call.myId);
	const rm = call.locator(`[data-remove="${leoId}"]`);
	await rm.click();
	await wait(2500); // past the list's repaints (each second): the asking is kept
	const sure = await rm.textContent();
	await rm.click();
	check(/Remove Leo from the call/.test(sure), 'Remove asks once more: "' + sure + '"');
	check(await until(() => leo.evaluate(() => !document.getElementById('ended').hidden && document.getElementById('endedTitle').textContent === 'The host removed you from this call')), 'Leo is told: ' + await leo.evaluate(() => document.getElementById('endedTitle').textContent));
	const anaToast = await ana.waitForFunction(() => /Leo was removed from the call/.test(document.getElementById('toasts').textContent), null, { timeout: 5000 }).then(() => true, () => false);
	check(anaToast, 'the others are told: "Leo was removed from the call."');
	await call.keyboard.press('Escape').catch(() => {});
	const three = await Promise.all([call, ana, sam].map(mesh));
	check(three.every((m) => m.length === 2 && m.every((x) => x.pc === 'connected')), 'the three left are still connected: ' + JSON.stringify(three.map((m) => m.map((x) => x.name))));
	await leo.reload();
	check(await until(() => leo.evaluate(() => !document.getElementById('ended').hidden && document.getElementById('endedTitle').textContent === 'The host removed you from this call')), "Leo's tab, reloaded, is still kept out");
	await wait(6000); // more than a chunk after the removal

	// hang up: the recording and the lesson
	await call.click('#hangup');
	check(await until(() => ana.evaluate(() => /ended the call/.test(document.getElementById('state').textContent)), 6000), 'the guests are told the call ended');
	let pack = null;
	for (let i = 0; i < (SOAK ? 600 : 60) && !(pack && pack.pack); i++) { pack = await api(`/rooms/${lesson}`); if (!pack.pack) await wait(500); }
	check(pack && pack.ended && pack.pack, 'the lesson ended with the call, its pack written');
	let rec = null;
	for (let i = 0; i < 120 && !rec; i++) {
		for (const m of (await api('/meetings')).meetings || []) { const full = JSON.parse(readFileSync(path.join(work, '_meetings', m.slug, 'meeting.json'), 'utf8')); if (full.call && (full.tracks || []).length) rec = { slug: m.slug, full }; }
		if (!rec) await wait(500);
	}
	const tracks = rec ? rec.full.tracks.map((t) => ({ id: t.id, name: t.name || '', tone: toneOf(path.join(work, '_meetings', rec.slug, 'audio', t.file)) })) : [];
	console.log('info tracks ' + JSON.stringify(tracks));
	const want = { mic: ['', 440], system: ['Ana', 660], guest2: ['Sam', 770], guest3: ['Leo', 880] };
	check(tracks.length === 4 && tracks.every((t) => want[t.id] && want[t.id][0] === t.name && want[t.id][1] === t.tone), 'the recording: four tracks, one a person, each named and with that person\'s sound (Sam\'s across his reload): ' + JSON.stringify(tracks.map((t) => `${t.id}:${t.name}:${t.tone}`)));
	const packed = pack && pack.pack && pack.pack.folder;
	const summary = await api(`/rooms/${lesson}/pack`);
	const byTab = (summary.tabs || []).flatMap((t) => t.results.map((r) => r.by));
	check(summary.learners && summary.learners.Sam && summary.learners.Ana && byTab.includes('Sam') && byTab.includes('Ana'), 'get_call_pack: the answers by learner: ' + JSON.stringify({ learners: Object.keys(summary.learners || {}), byTab }));
	const notes = await apiPost(`/rooms/${lesson}/analysis`, { learner: 'A good group lesson.', learners: { Sam: 'Sam: *since* with a year.', Ana: 'Ana: well done with the ink.', Leo: 'Leo: ask sooner.' }, trainer: 'Leo was quiet.' });
	const md = packed ? readFileSync(path.join(packed, 'notes.md'), 'utf8') : '';
	check(notes.status === 200 && /## Lesson notes for Sam/.test(md) && /## Lesson notes for Ana/.test(md) && /## Lesson notes for Leo/.test(md) && !/Leo was quiet/.test(md), 'save_lesson_notes: the group\'s notes and each learner\'s, under their name; the trainer\'s not in the pack');
	const rp = await (await browser.newContext()).newPage();
	await rp.goto('file://' + path.join(packed, 'replay.html')).catch(() => {});
	const replay = await rp.waitForSelector('#lessonNotes', { timeout: 8000 }).then(() => rp.evaluate(() => ({ fors: [...document.querySelectorAll('#lessonNotes h3')].map((h) => h.textContent), filter: [...document.querySelectorAll('#answerFilter option')].map((o) => o.textContent) })), () => null);
	check(replay && ['Sam', 'Ana', 'Leo'].every((n) => replay.fors.some((f) => f.includes(n))), 'the replay shows each learner\'s notes by name: ' + JSON.stringify(replay && replay.fors));
	check(replay && replay.filter.includes('Sam') && replay.filter.includes('Ana'), 'the replay can show one learner\'s answers: ' + JSON.stringify(replay && replay.filter));
	await rp.screenshot({ path: path.join(scratch, 'replay-group.png'), fullPage: true }).catch(() => {});
	const share = await call.waitForSelector('#sharePack:not([hidden])', { timeout: 15000 }).then(() => call.evaluate(() => ({ title: document.getElementById('shareTitle').textContent, what: (document.getElementById('shareWhat') || {}).textContent || '' })), () => null);
	check(share && /group/.test(share.title + share.what), 'the end screen offers the pack to the whole group, and says so: ' + JSON.stringify(share));
	check(!callSaid.length, "no errors in Spark's call window: " + JSON.stringify(callSaid));

	async function soak() {
		const t0 = Date.now(), samples = [];
		const heap = (p) => p.evaluate(() => performance.memory ? Math.round(performance.memory.usedJSHeapSize / 1048576) : null).catch(() => null);
		const lessonFrames = async () => {
			let n = await tf.evaluate(() => window.__room.conn ? __room.conn.framesOut : 0).catch(() => 0);
			for (const lf of Object.values(lfs)) n += await lf.evaluate(() => window.__learner && __learner.conn ? __learner.conn.framesOut : 0).catch(() => 0);
			return n;
		};
		const allBytes = async () => Object.fromEntries(await Promise.all(all.map(async (p, i) => [['host', 'Ana', 'Sam', 'Leo'][i], await bytes(p)])));
		// every camera on (a guest who reloaded comes back with theirs off), as in a real lesson
		for (const p of all) if (!(await p.evaluate(() => Boolean(cam)).catch(() => true))) { if (p === sam || p === leo) await p.tap('#cam').catch(() => {}); else await p.click('#cam').catch(() => {}); }
		await wait(3000);
		const cams = await Promise.all(all.map((p) => p.evaluate(() => Boolean(cam)).catch(() => null)));
		check(cams.every(Boolean), 'soak: the four cameras on: ' + JSON.stringify(cams));
		const f0 = await lessonFrames(), c0 = relayFrames.call, m0 = await allBytes();
		let tick = 0;
		console.log(`info soak: ${SOAK} min, four people, cameras on, the lesson going (a tab every 15 s, ink each minute)`);
		while (Date.now() - t0 < SOAK * 60000) {
			await tf.evaluate((n) => window.__room.show(n), tick % 2 ? notesN : sinceN).catch(() => {});
			if (tick % 4 === 1) { // a stroke of the trainer's and one of Ana's on the activity, each minute; cleared every five
				const fb = await tf.locator('#frames').boundingBox().catch(() => null);
				if (fb) {
					await tf.click('[data-tool="pen"]').catch(() => {});
					await call.mouse.move(fb.x + fb.width * 0.3, fb.y + fb.height * 0.5); await call.mouse.down();
					for (let i = 1; i <= 10; i++) await call.mouse.move(fb.x + fb.width * (0.3 + i * 0.03), fb.y + fb.height * (0.5 + Math.sin(i) * 0.05));
					await call.mouse.up();
					await tf.click('[data-tool=""]').catch(() => {});
				}
				await drawAs('Ana', 0.3).catch(() => {});
				if (tick % 20 === 1) { await tf.click('#clear').catch(() => {}); await lfs.Ana.click('#clear').catch(() => {}); }
			}
			if (tick % 4 === 0) {
				const host = usage({ root: electron.pid }), them = usage({ match: 'playwright_chromiumdev_profile' });
				const up = await Promise.all(all.map(mesh)).then((ms) => ms.map((m) => m.filter((x) => x.pc === 'connected').length));
				const s = { min: Math.round((Date.now() - t0) / 6000) / 10, host, guests: them, heap: { call: await heap(call), trainer: await heap(tf), Ana: await heap(ana), Sam: await heap(sam), Leo: await heap(leo) }, up, frames: { lesson: await lessonFrames() - f0, call: relayFrames.call - c0 } };
				samples.push(s);
				console.log('soak ' + JSON.stringify(s));
			}
			tick++;
			await wait(15000);
		}
		const hours = (Date.now() - t0) / 3600000, m1 = await allBytes();
		const perPeer = {};
		for (const who of Object.keys(m1)) for (const [to, v] of Object.entries(m1[who])) { const was = (m0[who] || {})[to] || { sent: 0, got: 0 }; perPeer[`${who}->${to}`] = Math.round((v.sent - was.sent) / 1048576 / hours); }
		const received = Object.values(m1).reduce((a, x) => a + Object.values(x).reduce((b, v) => b + v.got, 0), 0) - Object.values(m0).reduce((a, x) => a + Object.values(x).reduce((b, v) => b + v.got, 0), 0);
		const frames = (await lessonFrames() - f0) + relayFrames.call - c0;
		const first = samples.slice(0, 3), last = samples.slice(-3);
		const heapAvg = (xs) => Math.round(xs.reduce((a, x) => a + Object.values(x.heap).reduce((b, v) => b + (v || 0), 0), 0) / xs.length);
		const report = {
			minutes: Math.round(hours * 600) / 10, samples: samples.length,
			always_connected: samples.every((x) => x.up.every((k) => k === 3)),
			host: { cpu_avg: Math.round(samples.reduce((a, x) => a + x.host.cpu, 0) / samples.length), cpu_max: Math.max(...samples.map((x) => x.host.cpu)), mb_first: samples[0].host.mb, mb_last: samples.at(-1).host.mb },
			guests_chrome: { cpu_avg: Math.round(samples.reduce((a, x) => a + x.guests.cpu, 0) / samples.length), mb_first: samples[0].guests.mb, mb_last: samples.at(-1).guests.mb },
			heap_mb: { first3: heapAvg(first), last3: heapAvg(last) },
			mb_per_hour_per_pair: perPeer,
			turn_gb_per_hour_if_all_relayed: Math.round(received / 1073741824 / hours * 100) / 100,
			relay_frames: { total: frames, per_hour: Math.round(frames / hours), free_plan_hours_a_day: Math.round(100000 / Math.max(1, frames / hours) * 10) / 10 }
		};
		writeFileSync(path.join(scratch, 'soak-group.json'), JSON.stringify({ report, samples }, null, 1));
		console.log('soak report ' + JSON.stringify(report));
		check(report.always_connected, 'soak: the four connected at every sample, ' + report.minutes + ' min');
		check(report.heap_mb.last3 < report.heap_mb.first3 * 2 + 40, 'soak: memory does not keep growing: ' + JSON.stringify(report.heap_mb));
		check(report.relay_frames.free_plan_hours_a_day >= 4, "soak: relay frames within Cloudflare's free plan for 4 hours a day or more: " + JSON.stringify(report.relay_frames));
	}
} catch (e) {
	check(false, 'the drive ran to its end: ' + (e && e.stack || e));
} finally {
	await browser?.close().catch(() => {});
	await app?.close().catch(() => {});
	electron.kill();
	await wait(500);
	try { execFileSync('pkill', ['-9', '-f', `remote-debugging-port=${CDP}`]); } catch {}
}
if (fails.length) console.log(said.split('\n').filter((l) => /error/i.test(l)).slice(-15).join('\n'));
console.log(fails.length ? `${fails.length} failed` : 'all passed');
process.exit(fails.length ? 1 : 0);
