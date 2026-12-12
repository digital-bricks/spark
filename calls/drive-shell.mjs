// Drives a call from Spark itself: the shell (Electron, from this checkout, on a scratch work folder and its own user
// data) sets the relay up through the window's bridge, opens a call window, a headless Chrome guest joins from the
// link, the host records and stops, and the recording must arrive in the Library as a two-track call.
//
//   cd calls && npx wrangler@4 dev --port 47930        then
//   node calls/drive-shell.mjs <scratch-dir>
//
// The host's microphone is a tone (SPARK_CALL_TEST_TONE, honoured only when not packaged): a drive never opens the
// real one. playwright-core and Chrome are borrowed as in drive.mjs.
import { mkdirSync, readFileSync, existsSync, writeFileSync, rmSync } from 'node:fs';
import { spawn, execFileSync } from 'node:child_process';
import http from 'node:http';
import { readdirSync, statSync } from 'node:fs';
import path from 'node:path';
import { tones } from './tones.mjs';

// Both ends on this Mac: ICE over 127.0.0.1. A VPN here (2026-12-07, utun6) drops UDP to the Mac's own LAN address,
// so the host candidates never pair; loopback ones, with mDNS names off, do (room/test/cdp.mjs, the same finding).
// Chrome gathers from every interface, 127.0.0.1 among them, only for a page allowed the camera or microphone: these
// pages make their own tone and picture, so they are allowed both up front (MEDIA), or they gather the VPN's alone.
// --mute-audio: every browser and Spark the drive starts is silent (2026-12-08: a drive's test tones were heard in
// a real call on the same Mac); the checks measure levels in the page, never the speakers
const LOOPBACK = ['--disable-features=WebRtcHideLocalIpsWithMdns', '--allow-loopback-in-peer-connection', '--mute-audio'];
const MEDIA = ['microphone', 'camera'];
import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');
// --phone: the guest is an iPhone (390×844 at 3×, touch, Safari's user agent): the lesson must fit it, a finger's size
const PHONE = process.argv.includes('--phone');
// --turn: both sides through Cloudflare's TURN or not at all (turn=only: iceTransportPolicy 'relay'). Needs a relay
// that gives TURN (the live one: CALLS_URL=https://spark-calls… HOST_KEY=<its key, typed in your own terminal>)
const TURN = process.argv.includes('--turn');
// --reconnect: during the lesson, the guest goes offline 10 s, then its page is gone 60 s and opened again from the
// link, then the host's call window reloads: the call and the lesson come back each time, and the pack keeps it all
const RECONNECT = process.argv.includes('--reconnect');
// --soak <minutes>: the lesson kept going that long (tabs switched, ink, five minutes of a shared screen), sampled each
// minute: CPU and memory of Spark and of the guest's Chrome, the relay frames each side sent, the call's own bytes
const SOAK = process.argv.includes('--soak') ? Number(process.argv[process.argv.indexOf('--soak') + 1]) || 60 : 0;
const scratch = path.resolve(process.argv.slice(2).find((a, i, all) => !a.startsWith('--') && all[i - 1] !== '--soak') || 'drive-shell-out');
// SPARK_CDP_PORT: Spark's debugging port, when two drives run at once (two checkouts)
const CDP = Number(process.env.SPARK_CDP_PORT) || 9333;
const relay = (process.env.CALLS_URL || 'http://127.0.0.1:47930').replace(/\/$/, '');
const key = process.env.HOST_KEY || 'dev-host-key-for-local-tests-only';
const shellDir = path.resolve(import.meta.dirname, '../shell');
const work = path.join(scratch, 'work'), userData = path.join(scratch, 'user-data');
// the drive's own two folders, fresh each run (a mutant run reuses its scratch: what an earlier run left must not count)
for (const d of [work, userData]) rmSync(d, { recursive: true, force: true });
mkdirSync(work, { recursive: true });
mkdirSync(userData, { recursive: true });
// Two recordings left from before (step 6): one cut off mid-call (Spark stopped: no rec.json), one whose hand-over to
// the engine was stopped (Spark quit while an hour's call was taken in). Spark must take both in when it starts.
const LEFT = { cut: '20261201-100000-aaaaaaaa', stopped: '20261201-110000-bbbbbbbb' };
if (!packaged_()) for (const [kind, take] of Object.entries(LEFT)) {
	const d = path.join(userData, 'calls', take);
	mkdirSync(d, { recursive: true });
	for (const [name, f] of [['mic', 440], ['system', 660]]) execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-f', 'lavfi', '-i', `sine=frequency=${f}:duration=3`, '-c:a', 'libopus', '-b:a', '48k', path.join(d, `${name}.webm`)]);
	if (kind === 'stopped') writeFileSync(path.join(d, 'rec.json'), JSON.stringify({ format: 'spark-call-rec/1', started: '2026-12-01T11:00:00.000Z', tracks: { mic: { file: 'mic.webm', offset: 0 }, system: { file: 'system.webm', offset: 0 } }, route: 'direct', guest: 'Sam', chat: [], notice: 'shown', spark: { title: 'Stopped while taken in', project: null, lesson: null } }));
}
function packaged_() { return Boolean(process.env.SPARK_APP); }
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const fails = [];
const check = (ok, what) => { console.log((ok ? 'ok   ' : 'FAIL ') + what); if (!ok) fails.push(what); };

// A web site for the web page tab, on this Mac (SPARK_WEB_TAB_LOCAL lets a web tab open it). Its
// policy is strict, as many real sites' are: no inline script, no eval in the page's own world.
const PRIVATE = { pw: 'hunter2-secret', card: '4242424242424242' };
const site = await new Promise((resolve) => {
	const pages = {
		'/': '<!doctype html><title>Spark web test</title><h1>Spark web test</h1><form><p><input id="name" name="name" placeholder="Your name"></p><p><input id="pw" type="password" name="pw"></p><p><input id="f3" name="f3" autocomplete="cc-number"></p></form><p><a id="next" href="/two">Page two</a></p>',
		'/two': '<!doctype html><title>Page two</title><h1>Page two</h1><p><button id="b" type="button" style="font-size:24px;padding:12px 24px">Press me</button></p><p id="out">not yet</p><script src="/two.js"></script>',
		'/two.js': "document.getElementById('b').addEventListener('click', function () { document.getElementById('out').textContent = 'pressed'; });"
	};
	const srv = http.createServer((req, res) => {
		const body = pages[req.url.split('?')[0]];
		if (!body) { res.writeHead(404); return res.end(); }
		res.writeHead(200, { 'Content-Type': req.url.endsWith('.js') ? 'text/javascript' : 'text/html; charset=utf-8', 'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'" });
		res.end(body);
	});
	srv.listen(0, '127.0.0.1', () => resolve({ srv, url: `http://127.0.0.1:${srv.address().port}/` }));
});
const env = { ...process.env, SPARK_WEB_TAB_LOCAL: '1', SPARK_WORK: work, SPARK_EXPORT: path.join(work, 'export'), SPARK_USER_DATA: userData, SPARK_CALL_TEST_TONE: '440', ...(TURN ? { SPARK_CALL_TEST_TURN: 'only' } : {}) };
delete env.ELECTRON_RUN_AS_NODE;
// SPARK_APP=<a packaged Spark's executable>: that app, with its own engine and files, not this checkout's (the room's
// files were missing from the installed app on 2026-12-07 while every drive from here passed). It does not honour the
// test tone, so Chromium's fake camera and microphone stand in: a drive never opens the real ones. Not its fake
// permission prompt (--use-fake-ui-for-media-stream): Electron asks nothing, and that flag makes a tab's capture (a web
// page's Show as video) fail with NotFoundError (2026-12-07, tested in a bare Electron window).
if (TURN) {
	const health = await fetch(relay + '/health').then((r) => r.json()).catch(() => ({}));
	if (!health.turn) { console.log(`FAIL --turn: ${relay} gives no TURN (its /health says turn: ${health.turn}); run it against the live relay`); process.exit(1); }
}
const packaged = process.env.SPARK_APP;
// a Spark left on this port by a drive that stopped half-way would take the port; it is a drive's own, so end it
try { execFileSync('pkill', ['-9', '-f', `remote-debugging-port=${CDP}`]); await wait(800); } catch {}
const electron = packaged
	? spawn(packaged, ['--remote-debugging-port=' + CDP, ...LOOPBACK, '--use-fake-device-for-media-stream'], { env, stdio: ['ignore', 'pipe', 'pipe'] })
	// a soak's cameras: Chromium's fake one (a moving picture, 640×480), so the call's bytes are a real call's
	: spawn(path.join(shellDir, 'node_modules/.bin/electron'), ['.', '--remote-debugging-port=' + CDP, ...LOOPBACK, ...(SOAK ? ['--use-fake-device-for-media-stream'] : [])], { cwd: shellDir, env, stdio: ['ignore', 'pipe', 'pipe'] });
let said = '';
electron.stdout.on('data', (d) => (said += d));
electron.stderr.on('data', (d) => (said += d));

// Privacy (step 6): every request of the guest's pages, and every frame on the lesson's socket. The guest's page may
// load only from the call's relay, and the web tab's site (its mirror fetches the site's own pictures);
// the lesson's frames must be sealed (flag 1, or a part whose first says sealed) and no activity's words readable.
const guestLoads = [], wire = { frames: 0, clear: [], readable: [], sockets: [] };
const PLAIN_WORDS = ['lived here', 'Since or for?', 'Added while'];
function watchGuest(page) {
	page.context().on('request', (r) => guestLoads.push(r.url()));
	page.on('websocket', (ws) => {
		if (!/\/ws\/[\w-]+/.test(new URL(ws.url()).pathname) || /\/rooms\//.test(ws.url())) return; // the lesson's, not the call's signalling
		wire.sockets.push(new URL(ws.url()).pathname.replace(/[\w-]{16,}/, '…'));
		const on = ({ payload }) => {
			if (typeof payload === 'string') { if (PLAIN_WORDS.some((w) => payload.includes(w))) wire.readable.push('text: ' + payload.slice(0, 80)); return; }
			const u = Buffer.from(payload);
			wire.frames++;
			const part = u[2] & 4, first = part && u.readUInt16BE(7) === 0;
			if (!(part ? (!first || (u[11] & 1)) : (u[2] & 1))) wire.clear.push(String.fromCharCode(u[0]) + ' flags=' + u[2]);
			if (PLAIN_WORDS.some((w) => u.includes(Buffer.from(w)))) wire.readable.push(String.fromCharCode(u[0]) + ' frame');
		};
		ws.on('framereceived', on); ws.on('framesent', on);
	});
	return page;
}

/** CPU % and resident MB of a process and everything under it (ps), or of every process whose command has `match`. */
function usage({ root, match }) {
	const rows = execFileSync('ps', ['-A', '-o', 'pid=,ppid=,%cpu=,rss=,command='], { encoding: 'utf8' }).trim().split('\n').map((l) => { const m = l.trim().match(/^(\d+)\s+(\d+)\s+([\d.]+)\s+(\d+)\s+(.*)$/); return m && { pid: +m[1], ppid: +m[2], cpu: +m[3], rss: +m[4], cmd: m[5] }; }).filter(Boolean);
	let mine;
	if (match) mine = rows.filter((r) => r.cmd.includes(match));
	else { const set = new Set([root]); let grew = true; while (grew) { grew = false; for (const r of rows) if (set.has(r.ppid) && !set.has(r.pid)) { set.add(r.pid); grew = true; } } mine = rows.filter((r) => set.has(r.pid)); }
	return { cpu: Math.round(mine.reduce((a, r) => a + r.cpu, 0)), mb: Math.round(mine.reduce((a, r) => a + r.rss, 0) / 1024), procs: mine.length };
}
const soakState = {};
async function soak(lessonSlug) {
	const { call, guest, tf } = soakState;
	const minutes = SOAK, samples = [], t0 = Date.now();
	const lfNow = () => soakState.guest().frames().find((x) => /\/r\/[A-Za-z0-9_-]{22}/.test(x.url()));
	const heap = (p) => p.evaluate(() => performance.memory ? Math.round(performance.memory.usedJSHeapSize / 1048576) : null).catch(() => null);
	const media = () => call.evaluate(async () => { let out = 0, inn = 0; (await pc.getStats()).forEach((r) => { if (r.type === 'outbound-rtp') out += r.bytesSent || 0; if (r.type === 'inbound-rtp') inn += r.bytesReceived || 0; }); return { out, inn }; }).catch(() => ({}));
	const frames = async () => ({ trainer: await tf().evaluate(() => window.__room && __room.conn ? __room.conn.framesOut : null).catch(() => null), learner: await (lfNow() || { evaluate: async () => null }).evaluate(() => window.__learner && __learner.conn ? __learner.conn.framesOut : null).catch(() => null) });
	// both cameras on (Chromium's fake one: a moving picture), as in a real lesson
	for (const p of [call, guest()]) await p.click('#cam').catch(() => {});
	await wait(3000);
	const cams = { host: await call.evaluate(() => Boolean(cam)).catch(() => null), guest: await guest().evaluate(() => Boolean(cam)).catch(() => null) };
	check(cams.host && cams.guest, 'soak: both cameras on: ' + JSON.stringify(cams));
	const f0 = await frames(), m0 = await media();
	let shared = false, tick = 0, sharedMs = 0;
	console.log(`info soak: ${minutes} min, sampled each minute`);
	while (Date.now() - t0 < minutes * 60000) {
		const at = (Date.now() - t0) / 60000;
		// a tab switch every 15 s
		await tf().evaluate(() => { const bs = [...document.querySelectorAll('#tabs button')].filter((b) => !/web|Notes/i.test(b.textContent)); const i = bs.findIndex((b) => b.classList.contains('on')); (bs[(i + 1) % bs.length] || bs[0]).click(); }).catch(() => {});
		// a stroke of ink each minute, cleared every five
		if (tick % 4 === 0) {
			const fb = await tf().locator('#frames').boundingBox().catch(() => null);
			if (fb) {
				await tf().click('[data-tool="pen"]').catch(() => {});
				await call.mouse.move(fb.x + fb.width * 0.3, fb.y + fb.height * 0.5); await call.mouse.down();
				for (let i = 1; i <= 10; i++) await call.mouse.move(fb.x + fb.width * (0.3 + i * 0.03), fb.y + fb.height * (0.5 + Math.sin(i) * 0.05));
				await call.mouse.up();
				await tf().click('[data-tool=""]').catch(() => {});
				if (tick % 20 === 0) await tf().click('#clear').catch(() => {});
			}
		}
		// a shared screen for five minutes, from a third of the way in
		if (!shared && at > minutes / 3) {
			await call.click('#screen').catch(() => {});
			const listed = await call.waitForSelector('#picker[open] .sources button', { timeout: 10000 }).then(() => true, () => false);
			if (listed) { await call.click('#picker .sources button'); await call.click('#pickShare'); shared = Date.now(); } else { await call.click('#pickCancel').catch(() => {}); shared = -1; }
		}
		if (shared > 0 && Date.now() - shared > 5 * 60000) { await call.click('#screen').catch(() => {}); sharedMs = Date.now() - shared; shared = -2; }
		if (tick % 4 === 0) {
			const host = usage({ root: electron.pid }), them = usage({ match: 'playwright_chromiumdev_profile' });
			const up = { host: await call.evaluate(() => window.pc && pc.connectionState).catch(() => null), guest: await guest().evaluate(() => window.pc && pc.connectionState).catch(() => null) };
			const s = { min: Math.round(at * 10) / 10, host, guest: them, heap: { call: await heap(call), trainer: await heap(tf()), guest: await heap(guest()) }, up, sharing: shared > 0, frames: await frames(), media: await media() };
			samples.push(s);
			console.log('soak ' + JSON.stringify(s));
		}
		tick++;
		await wait(15000);
	}
	if (shared > 0) { sharedMs = Date.now() - shared; await call.click('#screen').catch(() => {}); }
	const f1 = await frames(), m1 = await media(), hours = (Date.now() - t0) / 3600000;
	const sent = (f1.trainer - f0.trainer) + (f1.learner - f0.learner);
	const perHour = Math.round(sent / hours);
	const avg = (k, who) => Math.round(samples.reduce((a, x) => a + x[who][k], 0) / samples.length);
	const first = samples.slice(0, 5), last = samples.slice(-5);
	const heapAvg = (xs) => Math.round(xs.reduce((a, x) => a + (x.heap.call || 0) + (x.heap.trainer || 0), 0) / xs.length);
	const report = {
		minutes: Math.round(hours * 600) / 10, samples: samples.length, always_connected: samples.every((x) => x.up.host === 'connected' && x.up.guest === 'connected'),
		host: { cpu_avg: avg('cpu', 'host'), cpu_max: Math.max(...samples.map((x) => x.host.cpu)), mb_first: samples[0].host.mb, mb_last: samples.at(-1).host.mb },
		guest: { cpu_avg: avg('cpu', 'guest'), mb_first: samples[0].guest.mb, mb_last: samples.at(-1).guest.mb },
		heap_mb: { first5: heapAvg(first), last5: heapAvg(last) },
		relay_frames: { trainer: f1.trainer - f0.trainer, learner: f1.learner - f0.learner, per_hour: perHour, free_plan_lesson_hours_a_day: Math.round(100000 / Math.max(1, perHour) * 10) / 10 },
		call_media_mb_per_hour: { sent: Math.round((m1.out - m0.out) / 1048576 / hours), received: Math.round((m1.inn - m0.inn) / 1048576 / hours) },
		screen_shared: sharedMs ? Math.round(sharedMs / 6000) / 10 + ' min' : 'no (the picker listed nothing)'
	};
	writeFileSync(path.join(scratch, 'soak.json'), JSON.stringify({ report, samples }, null, 1));
	console.log('soak report ' + JSON.stringify(report));
	check(report.always_connected, 'soak: connected at every sample, ' + report.minutes + ' min');
	check(report.heap_mb.last5 < report.heap_mb.first5 * 2 + 20, "soak: the call's and the lesson's memory does not keep growing: " + JSON.stringify(report.heap_mb));
	check(report.relay_frames.free_plan_lesson_hours_a_day >= 6, "soak: relay frames within Cloudflare's free plan for 6 lesson-hours a day or more: " + JSON.stringify(report.relay_frames));
}

let app, guestBrowser;
try {
	for (let i = 0; i < 60 && !app; i++) {
		await wait(500);
		try { app = await chromium.connectOverCDP('http://127.0.0.1:' + CDP); } catch {}
	}
	if (!app) throw new Error('Electron did not open its debugging port');
	const pages = () => app.contexts().flatMap((c) => c.pages());
	let main;
	for (let i = 0; i < 60 && !main; i++) { main = pages().find((p) => p.url().startsWith('app://spark')); if (!main) await wait(500); }
	check(Boolean(main), 'the main window is open');
	if (!packaged) {
		let left = [], stillThere = [];
		const eng = JSON.parse(readFileSync(path.join(work, '_engine.json'), 'utf8'));
		for (let i = 0; i < 60; i++) {
			left = (await (await fetch(`http://127.0.0.1:${eng.port}/meetings`, { headers: { Authorization: 'Bearer ' + eng.token } })).json()).meetings.map((m) => m.title);
			stillThere = Object.values(LEFT).filter((t) => existsSync(path.join(userData, 'calls', t)));
			if (left.length >= 2 && !stillThere.length) break;
			await wait(500);
		}
		check(left.includes('Recovered call (2026-12-01)') && left.includes('Stopped while taken in') && !stillThere.length, 'step 6: recordings left from before are taken in when Spark starts, under their names: ' + JSON.stringify({ left, stillThere }));
	}
	await main.waitForFunction(() => window.spark && window.spark.calls);
	check((await main.evaluate(() => spark.calls.configure({ relay: 'ftp://x', key: 'k' }))).error, 'a relay that is not https is refused');
	// Settings, Calls: the relay and its key typed and saved, as a person would
	// the routes themselves, with the engine's port and token, as a reload opens them
	const home = new URL(main.url());
	const route = (r) => main.goto(`app://spark/${r}${home.search}`);
	await route('settings');
	await main.getByLabel('Spark Calls address').fill(relay);
	// a wrong key first (20 Nov: the TURN token was pasted for it): Settings must say so at once
	await main.getByLabel('Spark Calls key').fill('not-the-host-key');
	await main.getByRole('button', { name: 'Save and check' }).click();
	const refused = await main.getByText(/does not take this key/).first().textContent({ timeout: 8000 }).catch(() => '');
	check(Boolean(refused), 'a wrong key is shown as wrong: ' + refused);
	await main.getByLabel('Spark Calls key').fill(key);
	await main.getByRole('button', { name: 'Save and check' }).click();
	const settingsSaid = await main.getByText(/^(Saved\.|Not saved)/).first().textContent({ timeout: 8000 }).catch(() => '');
	check(settingsSaid === 'Saved.', 'Settings, Calls saved: ' + settingsSaid);
	const answers = await main.getByText(/Spark Calls answers and takes the key/).first().textContent({ timeout: 8000 }).catch(() => '');
	check(Boolean(answers), 'Settings says the relay answers: ' + answers);
	const kept = JSON.parse(readFileSync(path.join(userData, 'calls.json'), 'utf8'));
	check(kept.key && !kept.key.includes(key) && !Buffer.from(kept.key, 'base64').toString('latin1').includes(key), 'the host key is kept encrypted, not in the clear');
	const status = await main.evaluate(() => spark.calls.status());
	check(status.reachable && status.key && status.relay === relay, 'the relay as saved: ' + JSON.stringify(status));
	// Meet, Call someone: its name and project, Start a call
	await route('meet');
	await main.getByRole('button', { name: 'Start a call' }).waitFor({ timeout: 8000 });
	await wait(1000); // the card asks the shell whether calls are set up
	await main.getByLabel('Name', { exact: true }).last().fill('Drive call');
	// the project picker (Shared/ProjectPicker): not signed in to the todo list, a field to type a name; Tab keeps it
	const project = main.getByPlaceholder('Which project is this for?').last();
	await project.fill('Orchard');
	await project.press('Tab');
	await main.getByRole('button', { name: 'Start a call' }).click();
	const startSaid = await main.getByText(/^(The call is open|Not started)/).first().textContent({ timeout: 10000 }).catch(() => '');
	check(/link to send is copied/.test(startSaid), 'Start a call: ' + startSaid);
	const started = { guest: (startSaid.match(/https?:\/\/\S+/) || [])[0] };
	check(/\/call#room=/.test(started.guest || ''), 'the guest link: ' + started.guest);
	await main.screenshot({ path: path.join(scratch, 'meetings.png') });

	let call;
	for (let i = 0; i < 40 && !call; i++) { call = pages().find((p) => p.url().startsWith('app://call/call.html')); if (!call) await wait(250); }
	check(Boolean(call), 'the call window is open');
	// the window holds Spark's bridge: its page has a policy, so a script from elsewhere (an injected one) never runs
	const policyRefused = call && await call.evaluate(() => new Promise((res) => {
		document.addEventListener('securitypolicyviolation', (e) => res(e.effectiveDirective), { once: true });
		const x = document.createElement('script'); x.src = 'https://example.com/x.js'; document.head.append(x);
		setTimeout(() => res(null), 3000);
	})).catch(() => null);
	check(/^script-src/.test(policyRefused || ''), "privacy: Spark's call window has its policy: a script from elsewhere is refused (" + policyRefused + ')');
	const callSaid = [];
	call && call.on('console', (m) => { if (/error|warn/.test(m.type())) callSaid.push(m.type() + ': ' + m.text().slice(0, 300)); });
	call && call.on('pageerror', (e) => callSaid.push('pageerror: ' + e.message.slice(0, 300)));
	globalThis.__callSaid = callSaid;
	guestBrowser = await chromium.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true, args: ['--autoplay-policy=no-user-gesture-required', ...LOOPBACK, ...(SOAK ? ['--use-fake-device-for-media-stream'] : [])] });
	let guest = await (await guestBrowser.newContext({ permissions: MEDIA, ...(PHONE ? { viewport: { width: 390, height: 844 }, deviceScaleFactor: 3, isMobile: true, hasTouch: true, userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1' } : {}) })).newPage();
	watchGuest(guest);
	// before joining (no auto=1): the guest is told the call may be recorded, with nothing to click to agree (C4)
	const lobby = watchGuest(await (await guestBrowser.newContext()).newPage());
	await lobby.goto(started.guest);
	const notice = await lobby.waitForSelector('#lobby:not([hidden])', { timeout: 8000 }).then(() => lobby.evaluate(() => document.getElementById('lobby').innerText), () => '');
	check(/may record this call/.test(notice) && /says so/.test(notice), "privacy: before joining, the guest is told the host may record, and that the page will say so: " + JSON.stringify(notice.match(/The host[^.]*\./)?.[0] || notice.slice(0, 80)));
	await lobby.context().close();
	await guest.goto(started.guest + '&tone=660&auto=1&name=Ana' + (TURN ? '&turn=only' : ''));
	await call.screenshot({ path: path.join(scratch, 'call-window.png') }).catch(() => {});
	const connected = () => call.evaluate(() => window.pc && pc.connectionState === 'connected');
	let ok = false;
	for (let i = 0; i < 60 && !(ok = await connected()); i++) await wait(250);
	check(ok, 'host (Spark) and guest (Chrome) connected');
	if (TURN) {
		const via = async (p) => { for (let i = 0; i < 20; i++) { const v = await p.evaluate(() => window.connectedVia).catch(() => null); if (v) return v; await wait(250); } return null; };
		const hostVia = await via(call), guestVia = await via(guest);
		check(hostVia === 'relay' && guestVia === 'relay', `TURN: both sides through the relay, none direct (host ${hostVia}, guest ${guestVia})`);
	}
	// the background blur in Spark's own window: MediaPipe from app://call/mediapipe, frame by frame on a drawn camera
	const blur = await call.evaluate(async () => {
		try {
			const c = Object.assign(document.createElement('canvas'), { width: 640, height: 360 }), g = c.getContext('2d');
			const timer = setInterval(() => { g.fillStyle = '#' + ((Date.now() / 40) & 0xfff).toString(16).padStart(3, '0'); g.fillRect(0, 0, 640, 360); }, 50);
			window.fxMasks = 0;
			const fx = await blurred(c.captureStream(20).getVideoTracks()[0], 'blur');
			const v = Object.assign(document.createElement('video'), { muted: true, srcObject: new MediaStream([fx.track]) });
			await v.play();
			await new Promise((r) => setTimeout(r, 2500));
			const out = { masks: window.fxMasks, width: v.videoWidth };
			fx.stop(); clearInterval(timer);
			return out;
		} catch (e) { return { error: e.message || String(e) }; }
	});
	check(blur.masks >= 10 && blur.width === 640, "the blur runs in Spark's call window: " + JSON.stringify(blur));
	await wait(1500);
	await call.click('#record');
	await guest.waitForFunction(() => !document.getElementById('recBanner').hidden, null, { timeout: 5000 }).then(() => check(true, 'the guest sees the notice'), () => check(false, 'the guest sees the notice'));
	// The chat, while it records: the host writes a link, the guest is told, answers, and a line
	// that looks like HTML stays text. Links are only checked, never clicked: Spark opens them in the Mac's browser.
	const lineTexts = (p) => p.evaluate(() => [...document.querySelectorAll('#chatList li:not(.empty) .text')].map((t) => t.textContent));
	const send = async (p, text) => { await p.fill('#chatText', text); await p.press('#chatText', 'Enter'); };
	await call.click('#chatBtn');
	await send(call, 'Look: https://example.com/a');
	const badge = await guest.waitForFunction(() => !document.getElementById('chatBadge').hidden && document.getElementById('chatBadge').textContent, null, { timeout: 5000 }).then((h) => h.jsonValue(), () => '');
	check(badge === '1', 'chat: the guest is told of a line while their chat is closed (the badge): ' + badge);
	if (PHONE) await guest.tap('#chatBtn'); else await guest.click('#chatBtn');
	const link = await guest.waitForSelector('#chatList a', { timeout: 5000 }).then((a) => a.evaluate((x) => ({ href: x.href, target: x.target, rel: x.rel, text: x.textContent })), () => null);
	check(link && link.href === 'https://example.com/a' && link.target === '_blank' && /noopener/.test(link.rel) && (await lineTexts(guest)).includes('Look: https://example.com/a'), 'chat: the guest sees the line, its link a link: ' + JSON.stringify(link));
	check(await guest.evaluate(() => document.getElementById('chatBadge').hidden), 'chat: opening it clears the badge');
	if (PHONE) {
		const fit = await guest.evaluate(() => { const c = document.getElementById('chat').getBoundingClientRect(); return { w: Math.round(c.width), h: Math.round(c.height), sideways: document.documentElement.scrollWidth - innerWidth, small: [...document.querySelectorAll('#chat button')].map((b) => { const r = b.getBoundingClientRect(); return [b.id, Math.round(r.width), Math.round(r.height)]; }).filter(([, w, h]) => w < 44 || h < 44) }; });
		check(fit.w >= 360 && fit.h >= 400 && fit.sideways <= 0 && !fit.small.length, "phone: the chat takes the screen, its buttons a finger's size: " + JSON.stringify(fit));
		await guest.tap('#chatText'); await guest.fill('#chatText', 'Thanks!'); await guest.tap('#chatSend');
	} else await send(guest, 'Thanks!');
	await send(guest, '<img src=x onerror="window.__pwned=1">');
	const hostSees = await call.waitForFunction(() => document.querySelectorAll('#chatList li:not(.empty)').length >= 3, null, { timeout: 5000 }).then(() => lineTexts(call), () => lineTexts(call));
	check(hostSees.join('|') === 'Look: https://example.com/a|Thanks!|<img src=x onerror="window.__pwned=1">', 'chat: the host sees the guest\'s lines, in order: ' + JSON.stringify(hostSees));
	check(!(await call.evaluate(() => window.__pwned || document.querySelector('#chatList img'))), 'chat: a line that looks like HTML is shown as text');
	// nothing of the call over the chat: its text box, Send and Close are where a click lands (the corner picture, the
	// status line and the toasts once were, 2026-12-07)
	const over = (p) => p.evaluate(() => ['#chatText', '#chatSend', '#chatClose', '#chatList li:not(.empty)'].map((sel) => { const e = document.querySelector(sel); if (!e) return sel + ': missing'; const r = e.getBoundingClientRect(); for (const [fx, fy] of [[0.1, 0.5], [0.5, 0.5], [0.9, 0.5]]) { const hit = document.elementFromPoint(r.left + r.width * fx, r.top + r.height * fy); if (!hit || !(e === hit || e.contains(hit) || hit.contains(e) && hit.closest('#chat'))) return sel + ' under ' + (hit ? (hit.id || hit.className || hit.tagName) : 'nothing'); } return ''; }).filter(Boolean));
	const overHost = await over(call), overGuest = await over(guest);
	check(!overHost.length && !overGuest.length, 'chat: nothing covers it, on either side: ' + JSON.stringify({ host: overHost, guest: overGuest }));
	await call.screenshot({ path: path.join(scratch, 'chat-host.png') }).catch(() => {});
	await guest.screenshot({ path: path.join(scratch, 'chat-guest.png') }).catch(() => {});
	if (PHONE) await guest.tap('#chatClose'); else await guest.click('#chatClose');
	await call.click('#chatClose');
	await wait(5500); // more than a chunk: at least one goes through the shell before the stop
	await call.click('#record');
	const saved = await call.waitForFunction(() => /in the Library|could not/.test(document.getElementById('saved').textContent), null, { timeout: 30000 }).then(() => call.evaluate(() => document.getElementById('saved').textContent), () => '');
	check(/in the Library, as "Drive call"/.test(saved), 'saved: ' + saved);
	const engine = JSON.parse(readFileSync(path.join(work, '_engine.json'), 'utf8'));
	const res = await fetch(`http://127.0.0.1:${engine.port}/meetings`, { headers: { Authorization: 'Bearer ' + engine.token } });
	const listing = (await res.json()).meetings;
	const slug = listing[0] && listing[0].slug;
	const m = slug && JSON.parse(readFileSync(path.join(work, '_meetings', slug, 'meeting.json'), 'utf8'));
	check(m && m.mode === 'call' && m.tracks.map((t) => t.id).join() === 'mic,system', 'a two-track call meeting: ' + (m && JSON.stringify(m.tracks)));
	check(m && m.project && m.project.name === 'Orchard' && m.call && m.call.guest === 'Ana', 'its project and its guest: ' + (m && JSON.stringify({ project: m.project, call: m.call })));
	check(m && m.duration > 4.5, 'its length: ' + (m && m.duration));
	const kept2 = existsSync(path.join(work, '_meetings', slug, 'chat.json')) && JSON.parse(readFileSync(path.join(work, '_meetings', slug, 'chat.json'), 'utf8')).lines;
	check(kept2 && kept2.length === 3 && kept2[1].name === 'Ana' && kept2[1].by === 'guest' && kept2.every((l) => l.at >= 0 && l.at < m.duration + 1), "chat: kept with the meeting, each line at its second of the call: " + JSON.stringify(kept2));
	const heard = (t) => tones(path.join(work, '_meetings', slug, 'audio', `${t}.m4a`));
	const mic = heard('mic'), system = heard('system');
	// a packaged app's microphone is Chromium's fake one (its beeps, not 440): only that the guest's 660 is not in it
	if (packaged) check(!/660/.test(mic), 'mic is the host (no 660 in it): ' + mic);
	else check(/440 440 440/.test(mic) && !/660/.test(mic), 'mic is the host (440): ' + mic);
	check(/660 660 660/.test(system) && !/440/.test(system), 'system is the guest (660): ' + system);
	check(!existsSync(path.join(userData, 'calls')) || !require('node:fs').readdirSync(path.join(userData, 'calls')).length, "the shell's copy is deleted once the engine has it");
	// Share screen: Spark's own picker (20 Nov: the system's cannot be asked for the Mac's sound), a screen, the sound on
	await call.click('#screen');
	const listed = await call.waitForSelector('#picker[open] .sources button', { timeout: 10000 }).then(() => call.evaluate(() => document.querySelectorAll('#picker .sources button').length), () => 0);
	// a packaged app built here has not been given Screen Recording (macOS asks it of each app): it lists nothing then,
	// which is reported, not failed, and the picker is closed so the drive goes on
	if (packaged && !listed) console.log("info the picker lists nothing: this build has no Screen Recording permission");
	else check(listed > 0, 'the picker lists screens and windows: ' + listed);
	if (!listed) await call.click('#pickCancel').catch(() => {});
	if (listed) {
		const guestTiles = () => guest.evaluate(() => [...document.querySelectorAll('#videos figure')].filter((f) => !f.classList.contains('voice')).length);
		const before = await guestTiles();
		if (await call.isVisible('#sound')) await call.check('#sound');
		await call.click('#picker .sources button');
		await call.click('#pickShare');
		let after = before;
		for (let i = 0; i < 40 && (after = await guestTiles()) <= before; i++) await wait(250);
		check(after > before, `the guest sees the shared screen (${before} -> ${after} pictures)`);
		const said = await call.evaluate(() => document.getElementById('log').textContent);
		// the sound itself needs Spark's own System Audio Recording permission: an app run from a terminal is checked as
		// the terminal, so here it is only reported (the packaged app is checked by hand)
		console.log('info ' + (/did not come/.test(said) ? "the Mac's sound did not come (permission, from here)" : "the Mac's sound is shared"));
		await call.click('#screen'); // stop sharing
	}
	// The lesson inside the call: the host opens it, the guest is shown it in the same tile, a tab
	// the host adds is mirrored on the guest's page, the people sit beside it, and Hide/Show follows without a reload.
	await call.click('#lessonBtn');
	const trainerFrame = async () => { for (let i = 0; i < 60; i++) { const f = call.frames().find((x) => /\/rooms\/[^/]+\/trainer/.test(x.url())); if (f) return f; await wait(250); } return null; };
	const learnerFrame = async () => { for (let i = 0; i < 60; i++) { const f = guest.frames().find((x) => /\/r\/[A-Za-z0-9_-]{22}/.test(x.url())); if (f) return f; await wait(250); } return null; };
	const tf = await trainerFrame();
	check(Boolean(tf), "the lesson opens in Spark's call window: " + (tf && tf.url().replace(/token=[^&]+/, 'token=…')));
	const lf = await learnerFrame();
	check(Boolean(lf), "the guest's call page shows the lesson, from the call's own relay: " + (lf && lf.url().replace(/#.*/, '#…')));
	let lessonOf = null, notesN = 0, sinceN = 0;
	Object.assign(soakState, { call, guest: () => guest, tf: () => call.frames().find((x) => /\/rooms\/[^/]+\/trainer/.test(x.url())) || tf });
	if (tf && lf) {
		const joined = await tf.waitForFunction(() => /Ana/.test(document.getElementById('who').textContent), null, { timeout: 15000 }).then(() => true, () => false);
		check(joined, 'the guest is in the lesson under the name they gave the call: ' + (await tf.evaluate(() => document.getElementById('who').textContent)));
		const inLesson = await lf.evaluate(() => ({ embedded: document.body.classList.contains('embedded'), form: !document.getElementById('join').hidden, err: document.getElementById('joinErr').textContent, status: document.getElementById('status').textContent }));
		check(inLesson.embedded && !inLesson.form, 'the guest joined it at once, no second form: ' + JSON.stringify(inLesson));
		const rooms = await (await fetch(`http://127.0.0.1:${engine.port}/rooms`, { headers: { Authorization: 'Bearer ' + engine.token } })).json();
		const lessonSlug = rooms[0] && rooms[0].slug;
		lessonOf = lessonSlug;
		const added = await fetch(`http://127.0.0.1:${engine.port}/rooms/${lessonSlug}/tabs`, { method: 'POST', headers: { Authorization: 'Bearer ' + engine.token, 'Content-Type': 'application/json' }, body: JSON.stringify({ title: 'Since or for', html: '<!doctype html><html><head><title>t</title></head><body><h1>Since or for?</h1><p>I have lived here ___ 2019.</p></body></html>', show: true }) });
		check(added.ok, 'a tab added to the lesson: ' + added.status);
		const seen = await lf.waitForFunction(() => { const f = document.querySelector('#mirror iframe'); return f && f.contentDocument && /Since or for\?/.test(f.contentDocument.body.innerText); }, null, { timeout: 15000 }).then(() => true, () => false);
		check(seen, "the guest sees the tab, mirrored from the host's page");
		const beside = async (p) => p.evaluate(() => ({ lesson: !document.querySelector('#stage .tile.lesson').hidden, strip: [...document.querySelectorAll('#strip .tile')].map((t) => t.dataset.kind + ':' + t.dataset.who) }));
		const hostLayout = await beside(call), guestLayout = await beside(guest);
		check(hostLayout.lesson && hostLayout.strip.includes('person:them'), 'host: the lesson large, the guest beside it: ' + JSON.stringify(hostLayout));
		check(guestLayout.lesson && guestLayout.strip.includes('person:them'), 'guest: the lesson large, the host beside it: ' + JSON.stringify(guestLayout));
		await call.screenshot({ path: path.join(scratch, 'lesson-host.png') }).catch(() => {});
		if (PHONE) {
			const fit = await guest.evaluate(() => ({ sideways: document.documentElement.scrollWidth - innerWidth, lesson: Math.round(document.querySelector('#stage .tile.lesson').getBoundingClientRect().height), strip: Math.round(document.getElementById('strip').getBoundingClientRect().height) }));
			check(fit.sideways <= 0 && fit.lesson >= 400, 'phone: the lesson fills the screen above the people, no sideways scrolling: ' + JSON.stringify(fit));
			const small = await lf.evaluate(() => [...document.querySelectorAll('.top button')].filter((b) => b.offsetParent).map((b) => { const r = b.getBoundingClientRect(); return [b.textContent.trim(), Math.round(r.width), Math.round(r.height)]; }).filter(([, w, h]) => w < 44 || h < 44));
			check(small.length === 0, "phone: the lesson's buttons are a finger's size: " + JSON.stringify(small));
			const covered = await guest.evaluate(() => { const l = document.querySelector('#stage .tile.lesson').getBoundingClientRect(); return [...document.querySelectorAll('#videos > .over')].filter((o) => { const r = o.getBoundingClientRect(); return r.width && r.height && getComputedStyle(o).display !== 'none' && r.left < l.right && r.right > l.left && r.top < l.bottom && r.bottom > l.top; }).map((o) => o.id + ': ' + o.textContent.trim()); });
			check(covered.length === 0, "phone: nothing of the call's covers the lesson: " + JSON.stringify(covered));
		}
		await guest.screenshot({ path: path.join(scratch, 'lesson-guest.png') }).catch(() => {});
		// Tabs are the learner's to look at (found on a phone, 2026-12-08: a tap on another tab said
		// "Your trainer has control"): without control the learner opens any tab; the trainer sees where they are; the
		// learner follows the trainer again with one tap, or when the trainer comes to their tab.
		const lookState = () => lf.evaluate(() => { const L = window.__learner, $ = (id) => document.getElementById(id); return { look: L.look, follow: L.follow, active: L.state.active, control: L.state.control, mine: L.conn && L.conn.id, notes: !$('notes').hidden, chip: $('follow').hidden ? '' : $('follow').textContent, toast: $('toast').hidden ? '' : $('toast').textContent, on: (document.querySelector('#tabs .tab.on') || {}).textContent, theirs: (document.querySelector('#tabs .tab.theirs') || {}).textContent || '' }; });
		const trainerAt = () => tf.evaluate(() => ({ active: window.__room.active, looking: document.getElementById('looking').hidden ? '' : document.getElementById('looking').textContent }));
		const tabN = await tf.evaluate(() => { const m = {}; window.__room.tabs.forEach((t) => { m[t.title] = t.n; }); return m; });
		sinceN = tabN['Since or for']; notesN = tabN.Notes;
		const pickTab = async (title) => { const b = lf.locator('#tabs button', { hasText: title }).first(); if (PHONE) await b.tap(); else await b.click(); };
		const s0 = await lookState();
		check(s0.look === sinceN && s0.follow && !s0.chip && s0.control !== s0.mine, "tabs: the learner, without control, follows the trainer's tab: " + JSON.stringify(s0));
		await pickTab('Notes');
		await lf.waitForFunction((n) => window.__learner.look === n, notesN, { timeout: 4000 }).catch(() => {});
		const s1 = await lookState();
		check(s1.look === notesN && s1.notes && !s1.follow && /Back to your trainer/.test(s1.chip) && !/has control/.test(s1.toast) && /^Since or for/.test(s1.theirs), 'tabs: without control the learner opens Notes, no "has control" toast, the trainer\'s tab marked, a way back: ' + JSON.stringify(s1));
		await tf.waitForFunction(() => !document.getElementById('looking').hidden, null, { timeout: 4000 }).catch(() => {});
		const t1 = await trainerAt();
		check(t1.active === sinceN && /Ana is looking at “Notes”/.test(t1.looking), 'tabs: the trainer keeps their tab and sees where the learner is: ' + JSON.stringify(t1));
		await guest.screenshot({ path: path.join(scratch, 'tabs-learner-elsewhere.png') }).catch(() => {});
		if (PHONE) await lf.tap('#follow'); else await lf.click('#follow');
		await lf.waitForFunction((n) => window.__learner.look === n, sinceN, { timeout: 4000 }).catch(() => {});
		await tf.waitForFunction(() => document.getElementById('looking').hidden, null, { timeout: 4000 }).catch(() => {}); // the learner's news on its way to the trainer
		const s2 = await lookState(), t2 = await trainerAt();
		check(s2.look === sinceN && s2.follow && !s2.chip && !t2.looking, 'tabs: "Back to your trainer\'s tab": following again, the trainer told: ' + JSON.stringify({ s2, t2 }));
		await tf.evaluate((n) => window.__room.show(n), notesN);
		await lf.waitForFunction((n) => window.__learner.look === n, notesN, { timeout: 4000 }).catch(() => {});
		const s3 = await lookState();
		await tf.evaluate((n) => window.__room.show(n), sinceN);
		await lf.waitForFunction((n) => window.__learner.look === n, sinceN, { timeout: 4000 }).catch(() => {});
		const s4 = await lookState();
		check(s3.look === notesN && s4.look === sinceN && s4.follow, 'tabs: following, the learner moves with the trainer, tab to tab: ' + JSON.stringify({ s3: s3.look, s4: s4.look }));
		if (PHONE) {
			// The lesson's header wholly on the phone's screen, below its status bar (found on an iPhone, 2026-12-08: the row
			// with "Ask for control" was under it), one compact row, the tabs one line: at two sizes, after load and after
			// trying to scroll the page every way a finger or a script could.
			const cdpG = await guest.context().newCDPSession(guest);
			const inset = await cdpG.send('Emulation.setSafeAreaInsetsOverride', { insets: { top: 47, bottom: 34, left: 0, right: 0 } }).then(() => 47, () => 0);
			const headerBox = async () => {
				const g = await guest.evaluate(() => { const r = document.querySelector('.tile.lesson iframe').getBoundingClientRect(), v = window.visualViewport; return { fx: r.left, fy: r.top, vt: v.offsetTop, vh: v.height, vw: v.width, over: document.scrollingElement.scrollHeight - innerHeight, scrolled: document.scrollingElement.scrollTop + v.offsetTop }; });
				const h = await lf.evaluate(() => { const r = document.querySelector('.top').getBoundingClientRect(), t = document.getElementById('tabs').getBoundingClientRect(), it = document.getElementById('inkTools'); return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, tabsH: t.height, over: document.scrollingElement.scrollHeight - innerHeight, scrolled: document.scrollingElement.scrollTop, inkShown: getComputedStyle(it).display !== 'none' }; });
				const top = g.fy + h.top - g.vt, bottom = g.fy + h.bottom - g.vt;
				return { top: Math.round(top), bottom: Math.round(bottom), height: Math.round(h.bottom - h.top), tabsH: Math.round(h.tabsH), view: [Math.round(g.vw), Math.round(g.vh)], scrolled: [g.scrolled, h.scrolled], over: [g.over, h.over], inkShown: h.inkShown,
					ok: top >= inset - 0.5 && bottom <= g.vh + 0.5 && g.fx + h.left >= -0.5 && g.fx + h.right <= g.vw + 0.5 };
			};
			const tryScroll = async () => {
				await guest.evaluate(() => { window.scrollTo(0, 9999); document.scrollingElement.scrollTop = 9999; });
				await lf.evaluate(() => { window.scrollTo(0, 9999); document.scrollingElement.scrollTop = 9999; });
				const c = await guest.evaluate(() => { const r = document.querySelector('.tile.lesson').getBoundingClientRect(); return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height * 0.6) }; });
				const touch = (type, y) => cdpG.send('Input.dispatchTouchEvent', { type, touchPoints: type === 'touchEnd' ? [] : [{ x: c.x, y }] });
				await touch('touchStart', c.y); for (let i = 1; i <= 8; i++) { await touch('touchMove', c.y - i * 40); await wait(16); } await touch('touchEnd');
				await wait(800);
			};
			for (const [w, hgt] of [[390, 844], [375, 667]]) {
				await guest.setViewportSize({ width: w, height: hgt }); await wait(1500);
				const a = await headerBox();
				await tryScroll();
				const b = await headerBox();
				check(a.ok && b.ok && a.over[0] <= 1 && a.over[1] <= 1 && !b.scrolled[0] && !b.scrolled[1], `phone ${w}×${hgt}: the lesson's header wholly on screen, below the status bar (${inset} px), after load and after trying to scroll; nothing to scroll: ` + JSON.stringify({ a, b }));
				check(a.height <= 64 && a.tabsH <= 48 && !a.inkShown, `phone ${w}×${hgt}: one row for control and Draw (${a.height} px), the ink's tools folded away, the tabs one line (${a.tabsH} px)`);
				await guest.screenshot({ path: path.join(scratch, `phone-${w}x${hgt}.png`) }).catch(() => {});
			}
			if (PHONE) await lf.tap('#inkBtn'); else await lf.click('#inkBtn');
			const opened = await headerBox();
			if (PHONE) await lf.tap('[data-tool=""]'); else await lf.click('[data-tool=""]');
			const folded = await headerBox();
			check(opened.inkShown && opened.ok && !folded.inkShown, 'phone: Draw opens the ink\'s tools under the row, Look folds them away: ' + JSON.stringify({ opened: opened.height, folded: folded.height }));
			await guest.setViewportSize({ width: 390, height: 844 }); await wait(800);
			await cdpG.send('Emulation.setSafeAreaInsetsOverride', { insets: { top: 0, bottom: 0, left: 0, right: 0 } }).catch(() => {});
			await cdpG.detach().catch(() => {});
			// The trainer sees the phone-shaped tab large (a first real test, 2026-12-08: "a small box with lots of padding"): laid out
			// at the learner's width, zoomed up to fill the stage, in the call window at 1440×900; the phone's text as before.
			const cdpC = await call.context().newCDPSession(call);
			await cdpC.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 872, deviceScaleFactor: 0, mobile: false });
			await call.waitForFunction(() => innerWidth === 1440, null, { timeout: 5000 }).catch(() => {});
			await wait(1500);
			const big = await tf.evaluate(() => { const st = document.getElementById('stage').getBoundingClientRect(), f = document.getElementById('frames'), r = f.getBoundingClientRect(), ik = document.getElementById('ink').getBoundingClientRect(); return { stage: [Math.round(st.width), Math.round(st.height)], shown: [Math.round(r.width), Math.round(r.height)], laidOut: f.offsetWidth, ink: [Math.round(ik.left - r.left), Math.round(ik.top - r.top), Math.round(ik.width - r.width), Math.round(ik.height - r.height)] }; });
			const phone = await lf.evaluate(() => ({ scale: Math.round(window.__learner.scale * 100) / 100, width: Math.round(document.getElementById('stage').getBoundingClientRect().width) }));
			const fill = Math.max(big.shown[0] / big.stage[0], big.shown[1] / big.stage[1]);
			check(fill >= 0.95 && big.ink.every((d) => Math.abs(d) <= 2), `desktop 1440×900: the phone's tab fills the trainer's stage (${Math.round(fill * 100)}%), the ink exactly over it: ` + JSON.stringify(big));
			check(Math.abs(big.laidOut - phone.width) <= 2 && phone.scale >= 0.95, "desktop: still laid out at the phone's width, which shows it at its own size (the phone's text no smaller): " + JSON.stringify({ laidOut: big.laidOut, phone }));
			await call.screenshot({ path: path.join(scratch, 'desktop-1440x900.png') }).catch(() => {});
			await cdpC.send('Emulation.clearDeviceMetricsOverride').catch(() => {});
			await cdpC.detach().catch(() => {});
			await wait(800);
		}
		// A web page tab: the host adds a site; it opens in a webview of Spark's call window, over the
		// lesson's stage, and the guest sees it mirrored. The host types (a password and a card number masked on the
		// guest's side), follows a link, draws over it; the learner presses its button; then it goes as a video and back.
		const webItem = await tf.waitForFunction(() => !document.querySelector('[data-add="web"]').hidden, null, { timeout: 8000 }).then(() => true, () => false);
		check(webItem, 'web: Add a tab offers a web page, in the call window');
		// "+ Add a tab" opens inside the lesson tile, at the call window's own size and at the narrowest it allows (the first real test's
		// live call, 2026-12-08: the bar wrapped, the button began a line, and the menu ran off the tile's left edge).
		const menuBox = async (label) => {
			await tf.evaluate(() => { const m = document.getElementById('addMenu'); if (!m.hidden) document.getElementById('add').click(); });
			await tf.click('#add');
			await tf.waitForFunction(() => !document.getElementById('addMenu').hidden, null, { timeout: 3000 }).catch(() => {});
			const inner = await tf.evaluate(() => { const r = document.getElementById('addMenu').getBoundingClientRect(), b = document.getElementById('add').getBoundingClientRect(); return { m: [r.left, r.top, r.right, r.bottom], b: [b.left, b.top], vw: innerWidth, vh: innerHeight, items: [...document.querySelectorAll('#addMenu [data-add]')].filter((x) => !x.hidden).length }; });
			const outer = await call.evaluate(() => { const t = document.querySelector('.tile.lesson').getBoundingClientRect(), f = document.querySelector('.tile.lesson iframe').getBoundingClientRect(); return { t: [t.left, t.top, t.right, t.bottom], f: [f.left, f.top], w: innerWidth }; });
			const [l, t, r, bt] = inner.m, [fx, fy] = outer.f, [tl, tt, tr, tb] = outer.t;
			const inView = l >= 0 && t >= 0 && r <= inner.vw && bt <= inner.vh;
			const inTile = fx + l >= tl - 0.5 && fy + t >= tt - 0.5 && fx + r <= tr + 0.5 && fy + bt <= tb + 0.5;
			await call.screenshot({ path: path.join(scratch, `add-menu-${label}.png`) }).catch(() => {});
			check(inView && inTile && inner.items >= 5, `Add a tab (${label}, window ${outer.w} px, tile ${Math.round(tr - tl)} px, button at x ${Math.round(inner.b[0])}): its menu is wholly inside the tile and its view: ` + JSON.stringify({ menu: inner.m.map(Math.round), view: [inner.vw, inner.vh], tile: outer.t.map(Math.round), frame: outer.f.map(Math.round) }));
			await tf.evaluate(() => { if (!document.getElementById('addMenu').hidden) document.getElementById('add').click(); });
		};
		await menuBox('window');
		// The narrowest the call window allows (shell/calls.cjs: minWidth 560, minHeight 480, so 560×452 inside its title
		// bar), as the page's own viewport: Electron has no CDP Browser.setWindowBounds, and the page lays out the same.
		const cdp = await call.context().newCDPSession(call).catch(() => null);
		if (!cdp) check(false, 'Add a tab: the call window could be made narrow (a CDP session)');
		else {
			await cdp.send('Emulation.setDeviceMetricsOverride', { width: 560, height: 452, deviceScaleFactor: 0, mobile: false });
			await call.waitForFunction(() => innerWidth === 560, null, { timeout: 5000 }).catch(() => {});
			await wait(800);
			await menuBox('narrowest');
			await cdp.send('Emulation.clearDeviceMetricsOverride');
			await call.waitForFunction(() => innerWidth > 560, null, { timeout: 5000 }).catch(() => {});
			await wait(800);
			await cdp.detach().catch(() => {});
		}
		await pickTab('Notes'); // the learner looks at Notes while the trainer adds the web page, and shows it
		await lf.waitForFunction((n) => window.__learner.look === n, notesN, { timeout: 4000 }).catch(() => {});
		await tf.click('#add'); await tf.click('[data-add="web"]');
		await tf.fill('#webUrl', site.url); await tf.click('#webForm button');
		const wv = await call.waitForFunction(() => { try { const v = document.querySelector('.tile.lesson webview.on'); return v && /web test/.test(v.getTitle()); } catch { return false; } }, null, { timeout: 15000 }).then(() => true, () => false);
		check(wv, "web: the site opens in a webview of Spark's call window");
		await lf.waitForFunction(() => /moved to/.test(document.getElementById('follow').textContent) && !document.getElementById('follow').hidden, null, { timeout: 5000 }).catch(() => {});
		const s5 = await lookState();
		check(s5.look === notesN && !s5.follow && s5.active !== notesN && /Your trainer moved to “.*”: follow/.test(s5.chip), 'tabs: the trainer opens another tab while the learner looks elsewhere: told, not pulled away: ' + JSON.stringify(s5));
		await guest.screenshot({ path: path.join(scratch, 'tabs-trainer-moved.png') }).catch(() => {});
		if (PHONE) await lf.tap('#follow'); else await lf.click('#follow');
		await lf.waitForFunction(() => window.__learner.look === window.__learner.state.active, null, { timeout: 4000 }).catch(() => {});
		const s6 = await lookState();
		check(s6.look === s6.active && s6.follow && !s6.chip, 'tabs: Follow: the learner is on the trainer\'s new tab: ' + JSON.stringify(s6));
		const placed = await call.evaluate(() => { const v = document.querySelector('.tile.lesson webview.on').getBoundingClientRect(), f = document.querySelector('.tile.lesson iframe').getBoundingClientRect(); return { v: [v.x, v.y, v.width, v.height].map(Math.round), f: [f.x, f.y, f.width, f.height].map(Math.round) }; });
		const stage = await tf.locator('#frames').boundingBox();
		const near = (a, b) => Math.abs(a - b) <= 2;
		check(stage && near(placed.v[0], stage.x) && near(placed.v[1], stage.y) && near(placed.v[2], stage.width) && near(placed.v[3], stage.height) && placed.v[2] > 200, "web: it lies over the lesson's stage: " + JSON.stringify({ ...placed, stage }));
		if (PHONE) {
			// laid out at the phone's width, as the other tabs, and zoomed up to the stage
			await wait(500);
			const lay = await call.evaluate(() => { const v = document.querySelector('.tile.lesson webview.on'); return v.executeJavaScript('innerWidth').then((w) => ({ inner: w, zoom: Math.round(v.getZoomFactor() * 100) / 100 })); });
			const want = await tf.evaluate(() => { const f = document.getElementById('frames'); return { w: f.offsetWidth, k: Math.round(f.getBoundingClientRect().width / f.offsetWidth * 100) / 100 }; });
			check(Math.abs(lay.inner - want.w) <= 2 && Math.abs(lay.zoom - want.k) <= 0.02, "web: laid out at the phone's width, zoomed as the trainer's other tabs: " + JSON.stringify({ ...lay, want }));
		}
		// keys: the click above focuses the field through the call window, as a hand would; the keys themselves are sent
		// to the web page's own target (sent to the call window's, they stop at its page: a webview is another widget)
		const keysToWeb = async (text) => {
			const list = await (await fetch('http://127.0.0.1:' + CDP + '/json/list')).json();
			const t = list.find((x) => x.type === 'webview' && x.url.startsWith(site.url));
			if (!t) throw new Error('no webview target: ' + JSON.stringify(list.map((x) => x.type + ' ' + x.url)));
			const ws = new WebSocket(t.webSocketDebuggerUrl); let id = 0; const waiting = new Map();
			ws.onmessage = (e) => { const m = JSON.parse(e.data); if (waiting.has(m.id)) { waiting.get(m.id)(m); waiting.delete(m.id); } };
			await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
			const cmd = (method, params) => new Promise((r) => { const n = ++id; waiting.set(n, r); ws.send(JSON.stringify({ id: n, method, params })); });
			for (const ch of text) { await cmd('Input.dispatchKeyEvent', { type: 'keyDown', text: ch, key: ch, unmodifiedText: ch }); await cmd('Input.dispatchKeyEvent', { type: 'keyUp', key: ch }); }
			ws.close();
		};
		const inWeb = (js) => call.evaluate((js) => document.querySelector('.tile.lesson webview.on').executeJavaScript(js), js);
		const mirrorHas = (re, ms = 15000) => lf.waitForFunction((re) => [...document.querySelectorAll('#mirror iframe')].some((f) => { try { return new RegExp(re).test(f.contentDocument.body.innerText); } catch { return false; } }), re, { timeout: ms }).then(() => true, () => false);
		check(await mirrorHas('Spark web test'), "web: the guest sees the site, mirrored from the host's webview");
		const broken = await tf.evaluate(() => [...document.querySelectorAll('#feed li.warn')].map((l) => l.textContent).join(' | '));
		check(!/could not be recorded/.test(broken), 'web: recorded on a site whose policy is strict (no inline script, no eval): ' + broken);
		// the host types in the page: the click lands in the webview (its own coordinates, asked of it), then the keys
		const typeIn = async (id, text) => {
			const r = JSON.parse(await inWeb(`JSON.stringify(document.getElementById('${id}').getBoundingClientRect())`));
			// the page's own coordinates are its CSS pixels: on the screen they are zoomed as the webview is
			const v = await call.evaluate(() => { const w = document.querySelector('.tile.lesson webview.on'), b = w.getBoundingClientRect(); return { x: b.x, y: b.y, z: w.getZoomFactor() }; });
			await call.mouse.click(v.x + (r.x + 8) * v.z, v.y + (r.y + r.height / 2) * v.z);
			await keysToWeb(text);
		};
		await typeIn('name', 'Ana Lopez'); await typeIn('pw', PRIVATE.pw); await typeIn('f3', PRIVATE.card);
		const typed = JSON.parse(await inWeb(`JSON.stringify(['name','pw','f3'].map(function (i) { return document.getElementById(i).value; }))`));
		check(typed.join('|') === `Ana Lopez|${PRIVATE.pw}|${PRIVATE.card}`, 'web: the host types in the page itself: ' + JSON.stringify(typed.map((t, i) => (i ? t.length + ' characters' : t))));
		const mirrored = () => lf.evaluate(() => { for (const f of document.querySelectorAll('#mirror iframe')) { try { const d = f.contentDocument, n = d.getElementById('name'); if (n) return ['name', 'pw', 'f3'].map((i) => d.getElementById(i).value); } catch {} } return null; });
		let seenFields = null;
		for (let i = 0; i < 40; i++) { seenFields = await mirrored(); if (seenFields && seenFields[0] === 'Ana Lopez' && seenFields[1] && seenFields[2]) break; await wait(250); }
		check(seenFields && seenFields[0] === 'Ana Lopez', "web: what the host types is seen on the guest's side: " + JSON.stringify(seenFields && seenFields[0]));
		check(seenFields && seenFields[1] && seenFields[2] && !seenFields[1].includes('hunter') && !/\d/.test(seenFields[2]), "web: the password and the card number are masked on the guest's side: " + JSON.stringify(seenFields && seenFields.slice(1)));
		// a link: the page goes on, and so do the guest's copy and the address bar
		const link = JSON.parse(await inWeb(`JSON.stringify(document.getElementById('next').getBoundingClientRect())`));
		const vb = await call.evaluate(() => { const w = document.querySelector('.tile.lesson webview.on'), b = w.getBoundingClientRect(); return { x: b.x, y: b.y, z: w.getZoomFactor() }; });
		await call.mouse.click(vb.x + (link.x + link.width / 2) * vb.z, vb.y + (link.y + link.height / 2) * vb.z);
		check(await mirrorHas('Page two'), 'web: a link followed in the page is followed on the guest\'s side');
		const at = await tf.waitForFunction(() => /\/two$/.test(document.getElementById('webAt').value) && document.getElementById('webAt').value, null, { timeout: 5000 }).then((h) => h.jsonValue(), () => tf.evaluate(() => document.getElementById('webAt').value));
		check(/\/two$/.test(at), 'web: the address bar follows: ' + at);
		// what a site may not do: see the lesson's bridge, go to a file, or be sent to one from the address bar
		check(await inWeb("typeof window.__sparkWebBridge + ' ' + typeof require + ' ' + typeof process") === 'undefined undefined undefined', "web: the site's own world sees nothing of Spark's");
		await inWeb("location.href = 'file:///etc/hosts'; 1").catch(() => {});
		await wait(800);
		const stayed = await call.evaluate(() => document.querySelector('.tile.lesson webview.on').getURL());
		const refusedGo = await call.evaluate(() => sparkCall.webGo(document.querySelector('.tile.lesson webview.on').getWebContentsId(), 'file:///etc/hosts'));
		await wait(800);
		const stayed2 = await call.evaluate(() => document.querySelector('.tile.lesson webview.on').getURL());
		check(/\/two$/.test(stayed) && /\/two$/.test(stayed2) && refusedGo && refusedGo.error, 'web: a page cannot go to a file, nor be sent to one: ' + JSON.stringify({ stayed, refusedGo, stayed2 }));
		// ink over the page: the webview lets the pointer through to the lesson's ink, and both sides see the strokes
		await tf.click('[data-tool="pen"]');
		const through = await call.evaluate(() => { const v = document.querySelector('.tile.lesson webview.on'), b = v.getBoundingClientRect(), hit = document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2); return { pe: getComputedStyle(v).pointerEvents, hit: hit && hit.tagName }; });
		check(through.pe === 'none' && through.hit === 'IFRAME', 'web: with the pen, the pointer goes through the page to the ink: ' + JSON.stringify(through));
		const fb = await tf.locator('#frames').boundingBox();
		await call.mouse.move(fb.x + fb.width * 0.3, fb.y + fb.height * 0.6); await call.mouse.down();
		for (let i = 1; i <= 12; i++) await call.mouse.move(fb.x + fb.width * (0.3 + i * 0.03), fb.y + fb.height * (0.6 - i * 0.01));
		await call.mouse.up();
		const inked = (p, sel) => p.evaluate((sel) => { const c = document.querySelector(sel); if (!c || !c.width) return 0; const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i]) n++; return n; }, sel);
		let hostInk = 0, guestInk = 0;
		for (let i = 0; i < 20 && !(hostInk && guestInk); i++) { await wait(250); hostInk = await inked(call, 'canvas.webink'); guestInk = await inked(lf, '#ink'); }
		check(hostInk > 50 && guestInk > 50, 'web: the stroke is shown over the page, on both sides: ' + JSON.stringify({ hostInk, guestInk }));
		await call.screenshot({ path: path.join(scratch, 'web-host.png') }).catch(() => {});
		await tf.click('[data-tool="pen"]').catch(() => {}); await tf.click('[data-tool=""]');
		check(await call.evaluate(() => getComputedStyle(document.querySelector('.tile.lesson webview.on')).pointerEvents !== 'none'), 'web: back on Page, the page takes the pointer again');
		await tf.click('#clear').catch(() => {});
		// the learner's hands on the web page: Give control, the guest presses its button in their copy
		await tf.click('#control');
		const press = await lf.evaluate(() => { for (const f of document.querySelectorAll('#mirror iframe')) { try { const b = f.contentDocument.getElementById('b'); if (b) { const r = b.getBoundingClientRect(), o = f.getBoundingClientRect(), s = o.width / f.offsetWidth || 1; return { x: o.x + (r.x + r.width / 2) * s, y: o.y + (r.y + r.height / 2) * s }; } } catch {} } return null; });
		if (press) { await wait(500); if (PHONE) await lf.page().touchscreen.tap(press.x, press.y); else await lf.page().mouse.click(press.x, press.y); }
		const pressed = await call.waitForFunction(() => document.querySelector('.tile.lesson webview.on').executeJavaScript("document.getElementById('out').textContent").then((t) => t === 'pressed'), null, { timeout: 8000, polling: 300 }).then(() => true, () => false);
		check(press && pressed, "web: the learner, given control, presses a button on the host's page: " + JSON.stringify(press));
		check(await mirrorHas('pressed', 5000), 'web: and sees what it did');
		await tf.click('#control');
		// Show as video: the guest's call shows the page as a video, large, with its name; Stop brings the lesson back
		await guest.screenshot({ path: path.join(scratch, 'web-guest.png') }).catch(() => {});
		await call.evaluate(() => { window.__toasts = []; new MutationObserver(() => window.__toasts.push(document.getElementById('toasts').textContent)).observe(document.getElementById('toasts'), { childList: true, subtree: true }); });
		await tf.click('#webVideo');
		const asVideo = await guest.waitForFunction(() => { const l = document.querySelector('#stage .tile.lesson'); const v = [...document.querySelectorAll('#stage video')].find((x) => x.videoWidth > 0 && x.offsetParent); const cap = [...document.querySelectorAll('#stage figcaption, #stage .tile .name, #stage .tile')].map((x) => x.textContent).join(' '); return l.hidden && v && /web page, as a video/.test(cap) && { w: v.videoWidth, h: v.videoHeight, cap: cap.trim().slice(0, 80) }; }, null, { timeout: 15000 }).then((h) => h.jsonValue(), () => null);
		check(asVideo, "web: Show as video: the guest sees the page as a video, large, named: " + JSON.stringify(asVideo) + (asVideo ? '' : ' ' + JSON.stringify(await call.evaluate(() => window.__toasts))));
		const label = await tf.evaluate(() => document.getElementById('webVideo').textContent);
		check(/Stop/.test(label), 'web: the bar says how to stop it: ' + label);
		await guest.screenshot({ path: path.join(scratch, 'web-video-guest.png') }).catch(() => {});
		await tf.click('#webVideo');
		const backToLesson = await guest.waitForFunction(() => !document.querySelector('#stage .tile.lesson').hidden, null, { timeout: 8000 }).then(() => true, () => false);
		check(backToLesson && /Show as video/.test(await tf.evaluate(() => document.getElementById('webVideo').textContent)), 'web: Stop the video: the guest is back on the mirrored lesson');
		// a line said in the lesson; then the lesson ends: its pack has the call's chat, the lines before it too, each once
		await call.click('#chatBtn'); await send(call, 'During the lesson'); await call.click('#chatClose');
		await guest.waitForFunction(() => [...document.querySelectorAll('#chatList .text')].some((t) => t.textContent === 'During the lesson'), null, { timeout: 5000 }).catch(() => {});
		await lf.evaluate(() => { window.__sameLesson = 1; });
		await call.click('#lessonBtn');
		const hidden = await guest.waitForFunction(() => document.querySelector('#stage .tile.lesson').hidden, null, { timeout: 5000 }).then(() => true, () => false);
		check(hidden, "Hide lesson: the guest's page goes back to the people too");
		await call.click('#lessonBtn');
		const back = await guest.waitForFunction(() => !document.querySelector('#stage .tile.lesson').hidden, null, { timeout: 5000 }).then(() => true, () => false);
		const same = back && (await lf.evaluate(() => window.__sameLesson === 1).catch(() => false));
		check(back && same, 'Lesson again: shown on both, the same page (not loaded again)');
		// Step 4: the host records during the lesson, then ends the call with the lesson still open
		await call.click('#record');
		await wait(6000); // more than a chunk
		lessonOf = lessonSlug;
		if (RECONNECT) {
			const addTab = (title, words) => fetch(`http://127.0.0.1:${engine.port}/rooms/${lessonSlug}/tabs`, { method: 'POST', headers: { Authorization: 'Bearer ' + engine.token, 'Content-Type': 'application/json' }, body: JSON.stringify({ title, html: `<!doctype html><title>${title}</title><h1>${words}</h1>`, show: true }) });
			const shows = (re, ms) => guest.waitForFunction((re) => [...document.querySelectorAll('iframe')].some((f) => { try { return [...f.contentDocument.querySelectorAll('#mirror iframe')].some((m) => new RegExp(re).test(m.contentDocument.body.innerText)); } catch { return false; } }), re, { timeout: ms }).then(() => true, () => false);
			const bothUp = async (ms) => { const until = Date.now() + ms; while (Date.now() < until) { const h = await call.evaluate(() => window.pc && pc.connectionState).catch(() => null), g = await guest.evaluate(() => window.pc && pc.connectionState).catch(() => null); if (h === 'connected' && g === 'connected') return (ms - (until - Date.now())) / 1000; await wait(250); } return null; };
			const guestSaw = async () => guest.evaluate(() => ({ state: document.getElementById('state').textContent, pc: window.pc && pc.connectionState, ws: typeof ws !== 'undefined' && ws ? ws.readyState : null })).catch((e) => ({ error: e.message }));
			for (const secs of [10, 60]) {
				// the guest's network gone (Chrome's offline: the page's requests and sockets; WebRTC's own UDP is not cut by it)
				await guest.context().setOffline(true);
				// the sockets a lost network would drop: the call's, and the lesson's
				await guest.evaluate(() => typeof ws !== 'undefined' && ws && ws.close(3001)).catch(() => {});
				const lessonSock = await guest.frames().find((x) => /\/r\/[A-Za-z0-9_-]{22}/.test(x.url()))?.evaluate(() => { const c = window.__learner && __learner.conn; if (!c || !c.ws) return 'none'; c.ws.close(3001); return 'closed'; }).catch((e) => e.message);
				const t0 = Date.now();
				await addTab(`Away ${secs}`, `Added while away ${secs} s`);
				await wait(secs * 1000);
				const during = await guestSaw();
				await guest.context().setOffline(false);
				const back = await bothUp(45000), seenAway = await shows(`Added while away ${secs} s`, 45000);
				check(back !== null && seenAway, `reconnect: the guest offline ${secs} s: the call up again (${back} s after), the tab added meanwhile shown to them (lesson socket ${lessonSock}; during: ${JSON.stringify(during)}; ${Math.round((Date.now() - t0) / 1000)} s in all)`);
			}
			// the guest's page gone a minute (a phone's browser closed), then the same link again
			const link = guest.url();
			await guest.close();
			await addTab('While gone', 'Added while the page was gone');
			await wait(60000);
			const hostSaid = await call.evaluate(() => document.getElementById('state').textContent);
			guest = watchGuest(await (await guestBrowser.newContext({ permissions: MEDIA })).newPage());
			await guest.goto(link);
			const again = await bothUp(45000), seenGone = await shows('Added while the page was gone', 45000);
			check(/they left/.test(hostSaid) && again !== null && seenGone, `reconnect: the guest's page gone 60 s, then the link again: back in the call (${again} s) and the lesson, on the tab shown now (the host meanwhile: "${hostSaid}")`);
			// the trainer's lesson page reloads (in Spark the call window itself has no Reload, and closing it ends the call
			// and its lesson, by design): the lesson comes back on its own, the call never stopped, the guest sees it again
			const tfNow = call.frames().find((x) => x.url().includes(`/rooms/${lessonSlug}/trainer`));
			await tfNow.evaluate(() => location.reload());
			let tfAgain = null;
			for (let i = 0; i < 60 && !tfAgain; i++) { await wait(250); tfAgain = call.frames().find((x) => x.url().includes(`/rooms/${lessonSlug}/trainer`) && x !== tfNow); }
			if (!tfAgain) tfAgain = call.frames().find((x) => x.url().includes(`/rooms/${lessonSlug}/trainer`));
			const stillUp = await bothUp(5000);
			await wait(3000);
			await addTab('After the reload', 'Added after the host reloaded');
			const seenReload = await shows('Added after the host reloaded', 30000);
			const tabsBack = tfAgain ? await tfAgain.evaluate(() => [...document.querySelectorAll('#tabs button')].map((b) => b.textContent)).catch(() => []) : [];
			check(stillUp !== null && seenReload && tabsBack.includes('Away 10'), `reconnect: the trainer's lesson page reloaded: the call went on, the lesson came back with its tabs (${tabsBack.length}), mirrored to the guest`);
			const recOn = await call.evaluate(() => document.getElementById('record').classList.contains('on') || /Stop/i.test(document.getElementById('record').textContent)).catch(() => null);
			check(recOn, 'reconnect: the recording went on through all of it');
			await wait(6000);
		}
		if (SOAK) await soak(lessonSlug);
	}
	// A lesson from Meet, without a call (the Lesson room card, "On this Wi-Fi" off): Spark Calls' relay, and its
	// trainer's page served by the app's own engine (2026-12-07: the installed app had no room/, so it was refused)
	const own = await (await fetch(`http://127.0.0.1:${engine.port}/rooms`, { method: 'POST', headers: { Authorization: 'Bearer ' + engine.token, 'Content-Type': 'application/json' }, body: JSON.stringify({ title: 'On its own', learner: '', lan: false }) })).json();
	check(own.relay && own.relay.http === relay, "a lesson started from Meet is on Spark Calls' relay: " + JSON.stringify(own.relay || own));
	const page = own.slug && await fetch(`http://127.0.0.1:${engine.port}/rooms/${own.slug}/trainer?token=${engine.token}`);
	const html = page && page.ok ? await page.text() : '';
	check(/trainer\.js/.test(html), "its trainer's page is served: " + (page && page.status));
	await call.click('#hangup');
	await guest.waitForFunction(() => /ended the call/.test(document.getElementById('state').textContent), null, { timeout: 5000 }).then(() => check(true, 'the guest is told the call ended'), () => check(false, 'the guest is told the call ended'));
	// The call ended with the lesson open: the lesson ended with it and its pack is written; the call's
	// recording names it; once the recording is transcribed, the pack is written again with the call in it.
	const api = async (route) => (await fetch(`http://127.0.0.1:${engine.port}${route}`, { headers: { Authorization: 'Bearer ' + engine.token } })).json();
	if (lessonOf) {
		let lessonNow = null;
		for (let i = 0; i < (SOAK ? 600 : 60) && !(lessonNow && lessonNow.pack); i++) { lessonNow = await api(`/rooms/${lessonOf}`); if (!lessonNow.pack) await wait(500); }
		check(lessonNow && lessonNow.ended && lessonNow.pack, 'step 4: ending the call ended its lesson, and wrote its pack: ' + JSON.stringify(lessonNow && { ended: lessonNow.ended, pack: lessonNow.pack && lessonNow.pack.folder }));
		const packed = lessonNow && lessonNow.pack && lessonNow.pack.folder;
		const packChat = packed && existsSync(path.join(packed, 'chat.json')) ? JSON.parse(readFileSync(path.join(packed, 'chat.json'), 'utf8')).lines.map((l) => l.by + ':' + l.text) : null;
		check(packChat && packChat.join('|') === 'trainer:Look: https://example.com/a|learner:Thanks!|learner:<img src=x onerror="window.__pwned=1">|trainer:During the lesson', "chat: the lesson's pack has the call's chat, each line once: " + JSON.stringify(packChat));
		const notesMd = packed ? readFileSync(path.join(packed, 'notes.md'), 'utf8') : '';
		check(/## The chat/.test(notesMd) && /\*\*Ana\*\*: Thanks!/.test(notesMd), "chat: in the pack's notes too");
		// the web tab in the pack: its recording, where it went, when it was a video, and nothing private anywhere
		const packRoom = packed ? JSON.parse(readFileSync(path.join(packed, 'room.json'), 'utf8')) : {};
		const webEntry = (packRoom.tabs || []).find((t) => t.site);
		const items = packed ? JSON.parse(readFileSync(path.join(packed, 'timeline.json'), 'utf8')).items : [];
		check(webEntry && webEntry.events > 2 && !existsSync(path.join(packed, webEntry.folder, 'page.html')), "web: the pack has the web tab's recording, no page of its own: " + JSON.stringify(webEntry));
		const navs = items.filter((i) => i.kind === 'nav').map((i) => i.url), vids = items.filter((i) => i.kind === 'video').map((i) => i.on);
		check(navs.some((u) => /\/two$/.test(u)) && vids.join() === 'true,false', 'web: the timeline has where it went and when it was a video: ' + JSON.stringify({ navs, vids }));
		const looks = items.filter((i) => i.kind === 'look').map((i) => i.tab + ':' + i.name);
		check(looks.includes(notesN + ':Ana') && looks.includes(sinceN + ':Ana'), 'tabs: the pack keeps what the learner looked at, and when: ' + JSON.stringify(looks));
		const leaks = [];
		const walk = (dir) => { for (const f of readdirSync(dir)) { const p = path.join(dir, f); if (statSync(p).isDirectory()) walk(p); else { const b = readFileSync(p).toString('latin1'); if (b.includes(PRIVATE.pw) || b.includes(PRIVATE.card)) leaks.push(path.relative(packed, p)); } } };
		if (packed) walk(packed);
		check(packed && !leaks.length, 'web: no password or card number anywhere in the pack: ' + JSON.stringify(leaks));
		if (SOAK && packed) {
			const kb = Number(execFileSync('du', ['-sk', packed], { encoding: 'utf8' }).split(/\s/)[0]);
			const parts = Object.fromEntries(readdirSync(packed).map((f) => [f, Number(execFileSync('du', ['-sk', path.join(packed, f)], { encoding: 'utf8' }).split(/\s/)[0])]).filter(([, k]) => k > 100));
			console.log(`soak pack ${kb} KB: ` + JSON.stringify(parts));
			check(kb < 1024 * 1024, `soak: the pack of a ${SOAK}-minute lesson is ${Math.round(kb / 1024)} MB`);
		}
		if (RECONNECT) {
			const titles = (packRoom.tabs || []).map((t) => t.title);
			check(['Away 10', 'Away 60', 'While gone', 'After the reload'].every((t) => titles.includes(t)) && (packRoom.tabs || []).filter((t) => /^(Away|While|After)/.test(t.title)).every((t) => t.events > 0), "reconnect: the pack has every tab, those added while the guest was away too, each with its recording: " + JSON.stringify(titles));
		}

		let rec = null;
		for (let i = 0; i < 60 && !rec; i++) {
			for (const m of (await api('/meetings')).meetings || []) { const full = JSON.parse(readFileSync(path.join(work, '_meetings', m.slug, 'meeting.json'), 'utf8')); if (full.call && full.call.lesson === lessonOf) rec = m.slug; }
			if (!rec) await wait(500);
		}
		const linked = JSON.parse(readFileSync(path.join(work, '_rooms', lessonOf, 'room.json'), 'utf8')).meetings || [];
		check(rec && linked.includes(rec), "step 4: the call's recording names its lesson, and the lesson its recording: " + JSON.stringify({ rec, linked }));
		// the recording is transcribed on this Mac (whisper, a few seconds of tones): then the pack has the call in it
		let withCall = null;
		for (let i = 0; i < 240 && rec && packed && !withCall; i++) { // none to wait for without the link
			const r = packed && existsSync(path.join(packed, 'room.json')) ? JSON.parse(readFileSync(path.join(packed, 'room.json'), 'utf8')) : null;
			if (r && r.meeting) withCall = r; else await wait(1000);
		}
		check(withCall && existsSync(path.join(packed, 'transcript.json')) && existsSync(path.join(packed, 'audio')), "step 4: once transcribed, the lesson's pack has the call (its words, its sound): " + JSON.stringify(withCall && withCall.meeting));
		const replayData = packed && existsSync(path.join(packed, 'replay', 'data.js')) ? readFileSync(path.join(packed, 'replay', 'data.js'), 'utf8') : '';
		check(/"transcript":\s*\[/.test(replayData) && /"chat":\s*\[\{/.test(replayData), 'step 4: its replay has the call beside the lesson (the transcript, the chat)');
	}

	// a call planned through the engine, as Claude plans it (the MCP's create_call),
	// its link made by Spark's shell, an activity put in the day before; then started, the guest joins from the link,
	// the lesson is the one prepared, the answers are read during the call (get_call_live), and Claude's notes after
	// it go into the pack (the learner's) and beside it (the trainer's).
	const apiPost = async (route, body) => { const r = await fetch(`http://127.0.0.1:${engine.port}${route}`, { method: 'POST', headers: { Authorization: 'Bearer ' + engine.token, 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) }); return { status: r.status, ...(await r.json()) }; };
	const plan = await apiPost('/calls', { title: 'Since or for, with Ana', learner: 'Ana' });
	let planned = plan;
	for (let i = 0; i < 40 && plan.id && !planned.link && !planned.error; i++) { await wait(250); planned = await api(`/calls/${plan.id}`); }
	check(planned.link && planned.link.startsWith(relay + '/call#room=') && Date.parse(planned.expires) - Date.now() > 6 * 86400e3, "step 5: a planned call's link, made by Spark from the engine's ask: " + JSON.stringify({ link: planned.link && planned.link.replace(/room=.*/, 'room=…'), expires: planned.expires, error: planned.error }));
	const keptFile = path.join(userData, 'planned-calls.json');
	const keptPlans = existsSync(keptFile) ? JSON.parse(readFileSync(keptFile, 'utf8')) : {};
	check(keptPlans[plan.id] && (statSync(keptFile).mode & 0o777) === 0o600 && keptPlans[plan.id].host.length > 40, "step 5: its host key kept by the shell, encrypted, the file the user's alone: " + ((existsSync(keptFile) && (statSync(keptFile).mode & 0o777).toString(8)) || 'none'));
	const ACTIVITY = '<!doctype html><html><head><title>For or since</title></head><body><p>I have lived here ___ 2019.</p><button id="check" onclick="window.sparkRoom && sparkRoom.result({id: \'Q1\', type: \'cloze\', prompt: \'I have lived here ___ 2019.\', given: \'for\', expected: \'since\', ok: false, explain: \'2019 is a starting point.\'}); this.textContent = \'Checked\'">Check</button></body></html>';
	const prepared = await apiPost(`/rooms/${plan.lesson}/tabs`, { html: ACTIVITY });
	check(prepared.status === 201, 'step 5: an activity put in its lesson before the call: ' + prepared.status);
	const before = new Set(pages().filter((p) => p.url().startsWith('app://call/call.html')));
	const startedPlan = await apiPost(`/calls/${plan.id}/start`);
	check(startedPlan.status === 200, 'step 5: start asked: ' + startedPlan.status);
	let call2;
	for (let i = 0; i < 40 && !call2; i++) { call2 = pages().find((p) => p.url().startsWith('app://call/call.html') && !before.has(p)); if (!call2) await wait(250); }
	check(Boolean(call2) && (await api(`/calls/${plan.id}`)).started, "step 5: Spark opened the planned call's window, and said so");
	const hostKeyNow = call2 && new URLSearchParams(new URL(call2.url()).hash.slice(1)).get('key');
	check(hostKeyNow && keptPlans[plan.id] && !readFileSync(keptFile, 'latin1').includes(hostKeyNow) && !Buffer.from(keptPlans[plan.id].host, 'base64').toString('latin1').includes(hostKeyNow), "step 5: the call's host key is not in the shell's file in the clear");
	if (call2 && planned.link) {
		const guest2 = watchGuest(await (await guestBrowser.newContext({ permissions: MEDIA })).newPage());
		await guest2.goto(planned.link + '&tone=660&auto=1&name=Ana');
		let up = false;
		for (let i = 0; i < 60 && !(up = await call2.evaluate(() => window.pc && pc.connectionState === 'connected')); i++) await wait(250);
		check(up, 'step 5: the guest joined from the link Claude was given');
		// a planned lesson opens by itself (phase 3): nobody clicks Lesson
		let tf2 = null;
		for (let i = 0; i < 60 && !tf2; i++) { tf2 = call2.frames().find((x) => x.url().includes(`/rooms/${plan.lesson}/trainer`)); if (!tf2) await wait(250); }
		check(Boolean(tf2), "step 5: the planned lesson opens by itself, not a new one: " + (tf2 ? 'yes' : call2.frames().map((f) => f.url().replace(/token=[^&]+/, '…')).join(' ')));
		let act = null;
		for (let i = 0; i < 60 && !act; i++) { act = call2.frames().find((x) => /\/page\.html/.test(x.url()) && x.parentFrame() === tf2); if (!act) await wait(250); }
		const shownTo = await guest2.waitForFunction(() => [...document.querySelectorAll('iframe')].some((f) => { try { return [...f.contentDocument.querySelectorAll('#mirror iframe')].some((m) => /lived here/.test(m.contentDocument.body.innerText)); } catch { return false; } }), null, { timeout: 15000 }).then(() => true, () => false);
		check(Boolean(act) && shownTo, 'step 5: the prepared activity is there, and the guest sees it');
		if (act) await act.click('#check');
		let live = null;
		for (let i = 0; i < 20 && !(live && live.mistakes && live.mistakes.length); i++) { await wait(500); live = await api(`/rooms/${plan.lesson}/live`); }
		check(live && live.mistakes.map((m) => m.id + ':' + m.given).join() === 'Q1:for' && live.shown && live.shown.title === 'For or since', 'step 5: during the call, the answers as Claude reads them (get_call_live): ' + JSON.stringify(live && { mistakes: live.mistakes.map((m) => m.id), shown: live.shown, control: live.control }));
		await call2.click('#hangup');
		let done = null;
		for (let i = 0; i < 60 && !(done && done.pack); i++) { done = await api(`/rooms/${plan.lesson}`); if (!done.pack) await wait(500); }
		check(done && done.ended && done.pack, 'step 5: the call hung up, its lesson ended and packed');
		const notes = await apiPost(`/rooms/${plan.lesson}/analysis`, { learner: '**Well done, Ana.** *Since* goes with a starting point: since 2019.\n\n- Homework: five sentences with *since*.\n\n<img src=x onerror="window.__pwnedNotes=1">', trainer: 'Ana chose *for* with a year: the pattern to work on.', language: 'en' });
		const folder = notes.pack;
		check(folder && /## Lesson notes[\s\S]*Well done, Ana/.test(readFileSync(path.join(folder, 'notes.md'), 'utf8')) && notes.trainer_file === folder + ' - for the trainer.md' && existsSync(notes.trainer_file), "step 5: Claude's notes saved: the learner's in the pack, the trainer's beside it: " + JSON.stringify({ saved: notes.saved, trainer_file: notes.trainer_file && path.basename(notes.trainer_file) }));
		let trainerInPack = [];
		const walk2 = (dir) => { for (const f of readdirSync(dir)) { const p = path.join(dir, f); if (statSync(p).isDirectory()) walk2(p); else if (readFileSync(p).toString('utf8').includes('the pattern to work on')) trainerInPack.push(path.relative(folder, p)); } };
		if (folder) walk2(folder);
		check(folder && !trainerInPack.length, "step 5: nothing of the trainer's notes inside the pack: " + JSON.stringify(trainerInPack));
		// the replay, opened from the pack as the learner would: a Lesson notes tab, its Markdown drawn, nothing run
		const replayPage = await (await guestBrowser.newContext()).newPage();
		await replayPage.goto('file://' + path.join(folder, 'replay.html')).catch(() => {});
		const shown = await replayPage.waitForSelector('#lessonNotes', { timeout: 8000 }).then(() => replayPage.evaluate(() => ({ strong: document.querySelector('#lessonNotes b')?.textContent, li: document.querySelectorAll('#lessonNotes li').length, tab: [...document.querySelectorAll('button')].some((b) => b.textContent.trim() === 'Lesson notes'), html: document.querySelectorAll('#lessonNotes img').length + (window.__pwnedNotes ? 10 : 0), text: /<img src=x/.test(document.getElementById('lessonNotes').textContent) })), () => null);
		check(shown && shown.strong === 'Well done, Ana.' && shown.li === 1 && shown.tab && shown.html === 0 && shown.text, "step 5: the replay shows the Lesson notes, as a tab, HTML in them as text: " + JSON.stringify(shown));
		await replayPage.screenshot({ path: path.join(scratch, 'replay-lesson-notes.png') }).catch(() => {});

		// The pack shared with the learner, after the call: the host's end screen offers it, off until
		// pressed; sealed with the lesson link's key, put on the call's relay; the guest's own lesson link opens it.
		const panel = await call2.waitForSelector('#sharePack:not([hidden])', { timeout: 15000 }).then(() => call2.evaluate(() => ({ title: document.getElementById('shareTitle').textContent, state: document.getElementById('shareState').textContent, sound: document.getElementById('shareSound').disabled })), () => null);
		check(panel && /Ana/.test(panel.title) && /Not shared/.test(panel.state), "share: the host's end screen offers to share the lesson, not shared until asked: " + JSON.stringify(panel));
		const before = await api(`/rooms/${plan.lesson}/share`);
		check(before && before.shared === null, 'share: nothing on the relay before the host shares it');
		if (panel) {
			await call2.click('#shareGo');
			await call2.waitForFunction(() => /Shared until|Not shared:/.test(document.getElementById('shareState').textContent), null, { timeout: 60000 }).catch(() => {});
		}
		const sharedNow = await api(`/rooms/${plan.lesson}/share`);
		const shareText = await call2.evaluate(() => document.getElementById('shareState').textContent).catch(() => '');
		check(sharedNow.shared && /Shared until/.test(shareText) && Math.abs(sharedNow.shared.expires - Date.now() - 30 * 86400e3) < 600e3 && !sharedNow.shared.sound, 'share: shared from the end screen, for 30 days, without the sound: ' + JSON.stringify({ shareText, parts: sharedNow.shared && sharedNow.shared.parts }));
		// the guest's end screen: their own lesson link, to keep
		const mine = await guest2.waitForSelector('#yourLesson:not([hidden])', { timeout: 10000 }).then(() => guest2.getAttribute('#yourLessonOpen', 'href'), () => null);
		check(mine && mine.startsWith(relay + '/r/') && mine.includes('#k=') && mine === before.link, "share: the guest's end screen gives them their lesson link: " + (mine ? mine.replace(/#k=.*/, '#k=…') : 'none'));
		// the learner opens it later, on another device: their lesson, from the relay, opened with the link's key
		const learnerCtx = await guestBrowser.newContext();
		const yours = watchGuest(await learnerCtx.newPage());
		const loads = [];
		yours.on('request', (r) => loads.push(r.url()));
		await yours.goto(mine || before.link);
		const opened = await yours.waitForSelector('#lessonNotes', { timeout: 20000 }).then(() => yours.evaluate(() => ({ url: location.pathname, title: document.title, strong: document.querySelector('#lessonNotes b')?.textContent, tabs: [...document.querySelectorAll('#tabs button')].map((b) => b.textContent.trim()), until: document.getElementById('until')?.textContent, pwned: Boolean(window.__pwnedNotes), pack: JSON.stringify(window.SPARK_PACK) })), () => null);
		check(opened && opened.url.startsWith('/p/') && opened.strong === 'Well done, Ana.' && opened.tabs.some((t) => /For or since/.test(t)) && /shared with you until/.test(opened.until) && !opened.pwned, "share: the learner's link opens their lesson: the replay, the tabs, the Lesson notes: " + JSON.stringify(opened && { url: opened.url.replace(/\/p\/.*/, '/p/…'), title: opened.title, strong: opened.strong, tabs: opened.tabs, until: opened.until }));
		// what the relay holds, opened here with the link's key (room/web/pack.js, as the page does; the page's own copy
		// has been through rrweb's player, which adds to the events): the very pack written on the Mac
		const localData = readFileSync(path.join(folder, 'replay', 'data.js'), 'utf8');
		let same = false;
		try {
			const KP = {};
			new Function('window', readFileSync(path.join(import.meta.dirname, '..', 'room', 'web', 'pack.js'), 'utf8'))(KP);
			const link = new URL(mine || before.link), roomId = link.pathname.split('/')[2], secretK = new URLSearchParams(link.hash.slice(1)).get('k');
			const authK = await KP.SparkPack.learnerAuth(secretK, roomId), keyK = await KP.SparkPack.packKey(secretK, roomId);
			const metaK = await (await fetch(`${relay}/pack/${roomId}`, { headers: { Authorization: 'Bearer ' + authK } })).json();
			const sealedK = new Uint8Array(await (await fetch(`${relay}/pack/${roomId}/${metaK.gen}/data`, { headers: { Authorization: 'Bearer ' + authK } })).arrayBuffer());
			const dataK = await KP.SparkPack.openJSON(keyK, roomId, metaK.gen, 'data', sealedK);
			same = JSON.stringify(dataK) === JSON.stringify(JSON.parse(localData.slice(localData.indexOf('=') + 1).trim().replace(/;$/, '')));
		} catch (err) { console.log('info the pack could not be opened here: ' + err.message); }
		check(same, "share: the very pack written on the Mac (every tab's events, the answers, the notes, the chat, the transcript)");
		check(opened && !opened.pack.includes('the pattern to work on'), "share: the trainer's notes are not in what the learner gets");
		const foreign = [...new Set(loads.filter((u) => !/^(data|blob|about):/.test(u) && new URL(u).origin !== new URL(relay).origin).map((u) => new URL(u).origin))];
		check(loads.length > 3 && !foreign.length, `share: the lesson's page loads from the relay only: ${loads.length} requests, elsewhere: ${JSON.stringify(foreign)}`);
		await yours.screenshot({ path: path.join(scratch, 'shared-lesson.png') }).catch(() => {});
		// on the relay: sealed, every byte (wrangler dev keeps its Durable Objects' storage in calls/.wrangler/state)
		const state = path.join(import.meta.dirname, '.wrangler', 'state');
		if (new URL(relay).hostname === '127.0.0.1' && existsSync(state)) {
			const words = ['Well done, Ana', 'the pattern to work on', 'lived here', 'For or since'];
			const found = [];
			// a webinar's objects are left out: a webinar relays its chat and its presented pages as they are,
			// and the webinar drives present the same sentences
			const walk3 = (dir) => { for (const f of readdirSync(dir)) { const p = path.join(dir, f); if (statSync(p).isDirectory()) { if (!/-Webinar$/.test(f)) walk3(p); } else { const b = readFileSync(p); for (const w of words) if (b.includes(w)) found.push(w + ' in ' + path.basename(p)); } } };
			walk3(state);
			check(!found.length, `share: the relay's storage holds none of the lesson's words in the clear: ${JSON.stringify(found.slice(0, 4))}`);
		} else console.log('info the relay is not this Mac\'s: its storage is not searched (room/test/pack-relay.mjs does it locally)');
		// Stop sharing: deleted on the relay; the same link says so
		await call2.click('#shareStop');
		await call2.waitForFunction(() => /Not shared any more|Not stopped/.test(document.getElementById('shareState').textContent), null, { timeout: 20000 }).catch(() => {});
		await yours.reload();
		const gone = await yours.waitForSelector('#message', { timeout: 15000 }).then(() => yours.textContent('#message'), () => null);
		check(gone && /Nothing to show from this lesson/.test(gone) && (await api(`/rooms/${plan.lesson}/share`)).shared === null, 'share: Stop sharing deletes it: the link says nothing is shared: ' + JSON.stringify(gone));
		const metaGone = await fetch(`${relay}/pack/${new URL(before.link).pathname.split('/')[2]}`).then((r) => r.status);
		check(metaGone === 403, 'share: the relay gives nothing without the learner\'s key: ' + metaGone);
		await learnerCtx.close();
	}
	// The recorded call's lesson (the first call), shared with the call's sound, through the engine as Claude's
	// share_call_pack does it: the learner's page plays it
	if (lessonOf) {
		const withSound = await apiPost(`/rooms/${lessonOf}/share`, { days: 7, sound: true });
		const soundParts = Object.keys(withSound.parts || {}).filter((n) => n.startsWith('sound-'));
		check(withSound.status === 200 && soundParts.length === 2 && withSound.sound, "share: the recorded call's lesson shared with its sound, two tracks: " + JSON.stringify({ status: withSound.status, parts: withSound.parts, error: withSound.error }));
		const ctx = await guestBrowser.newContext();
		const page = await ctx.newPage();
		await page.goto(withSound.link || 'about:blank');
		const soundBtn = await page.waitForSelector('#sound button', { timeout: 20000 }).catch(() => null);
		if (soundBtn) await soundBtn.click();
		const played = await page.waitForFunction(() => { const a = document.querySelector('#sound audio'); return a && a.duration > 0 && isFinite(a.duration) ? a.duration : 0; }, null, { timeout: 20000 }).then((h) => h.jsonValue(), () => 0);
		check(played > 3, `share: the learner's page opens the call's sound when asked, and it plays (${played.toFixed ? played.toFixed(1) : played} s)`);
		const unshared = await apiPost(`/rooms/${lessonOf}/unshare`, {});
		check(unshared.status === 200 && unshared.revoked, 'share: revoked through the engine (share_call_pack stop)');
		await ctx.close();
	}
	const allowed = [new URL(relay).origin, new URL(site.url).origin];
	const elsewhere = [...new Set(guestLoads.filter((u) => !/^(data|blob|about):/.test(u) && !allowed.includes(new URL(u).origin)).map((u) => new URL(u).origin))];
	check(guestLoads.length > 10 && !elsewhere.length, `privacy: the guest's pages loaded only from the relay (and the web tab's own site): ${guestLoads.length} requests, elsewhere: ${JSON.stringify(elsewhere)}`);
	check(wire.sockets.length >= 2 && wire.frames > 20 && !wire.clear.length && !wire.readable.length, `privacy: the lesson's frames to and from the guest all sealed, no activity's words readable: ${wire.frames} frames on ${wire.sockets.length} sockets (${[...new Set(wire.sockets)].join(' ')}); clear: ${JSON.stringify(wire.clear.slice(0, 5))}; readable: ${JSON.stringify(wire.readable.slice(0, 3))}`);
} catch (err) {
	check(false, err.message);
} finally {
	await guestBrowser?.close();
	site.srv.close();
	electron.kill('SIGTERM');
	// Spark's quit waits for a call's hand-over; give it time, then make sure it is gone before the next run.
	for (let i = 0; i < 60 && electron.exitCode === null && electron.signalCode === null; i++) await wait(500);
	try { execFileSync("pkill", ["-9", "-f", `remote-debugging-port=${CDP}`]); } catch {}
	await wait(500);
	if (fails.length) console.log('--- the shell said:\n' + said.slice(-3000));
	if (fails.length && globalThis.__callSaid) console.log('--- the call window said:\n' + globalThis.__callSaid.slice(-30).join('\n'));
	console.log(fails.length ? `${fails.length} failed` : 'all passed');
	process.exit(fails.length ? 1 : 0);
}
