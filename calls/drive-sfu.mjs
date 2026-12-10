// Calls of up to 20 through the SFU, driven silently in plain Chrome (every one --mute-audio; a
// page's sound is a test tone, and what each hears is read from the tracks it receives). The SFU is the stand-in on
// this Mac (calls/sfu-standin.mjs), the relay this checkout's, told where the stand-in is:
//
//   node calls/sfu-standin.mjs
//   cd calls && npx wrangler@4 dev --port 47930 --var REALTIME_APP_ID:local \
//        --var REALTIME_APP_TOKEN:standin-secret-for-local-tests-only --var REALTIME_API:http://127.0.0.1:47940
//   node calls/drive-sfu.mjs [--shots <dir>] [--quick]
//
// Against the live relay and Cloudflare's own SFU (once the keys are on the Worker), --live: every check is read from
// the pages, nothing from the stand-in. The keys are asked for only when it runs, and never written anywhere:
//
//   read -s HOST_KEY && read -s REALTIME_APP_TOKEN && export HOST_KEY REALTIME_APP_TOKEN
//   node calls/drive-sfu.mjs --live --relay https://<the relay> [--shots <dir>] [--quick]
//
// (REALTIME_APP_TOKEN is the App Secret: given, the drive checks it is in nothing a page received; left out, it says
// that check was skipped.) It uses about 1 GB of the month's 1,000 free with --quick, about 3 with twenty.
//
// What it checks: three on the mesh; the fourth moves everyone onto the SFU in the middle of the call (each hears every
// other, the direct connections closed, never back); eight (two of them phones), each pulling only the cameras on its
// screen, at their size; speaker view; a page of 4 on a phone; raise hand, lowered by the host; mute everyone (each can
// unmute); the waiting room (let in, not now); a guest drops and comes back on the SFU; twenty, and the 21st refused;
// the App Secret never in anything a page receives, and the SFU's API refused to a non-member.
import { existsSync, mkdirSync } from 'node:fs';
import path from 'node:path';

import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');
const arg = (name, dflt) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : dflt);
const LIVE = process.argv.includes('--live'); // the live relay and Cloudflare's SFU: page-side checks only
const relay = arg('--relay', process.env.CALLS_URL || 'http://127.0.0.1:47930').replace(/\/$/, '');
const standin = arg('--standin', 'http://127.0.0.1:47940');
const shots = arg('--shots', '');
const QUICK = process.argv.includes('--quick'); // up to eight, not twenty
const KEY = process.env.HOST_KEY || (LIVE ? '' : 'dev-host-key-for-local-tests-only');
const SECRET = LIVE ? process.env.REALTIME_APP_TOKEN || '' : process.env.STANDIN_TOKEN || 'standin-secret-for-local-tests-only';
if (LIVE && (!KEY || !/^https:|^http:\/\/127\./.test(relay))) { console.log('--live wants HOST_KEY in the environment and --relay https://… (the live relay)'); process.exit(2); }
const PHONE = { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true, userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1' };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const fails = [];
const check = (ok, what) => { console.log((ok ? 'ok   ' : 'FAIL ') + what); if (!ok) fails.push(what); };
// a step that throws (a page gone, a state that never came) is a failed check, not a crash: so a mutant is caught by
// what it broke (room/test/mutants.py counts a crash as nothing killed)
let browser = null;
const crashed = async (e) => { check(false, 'the drive ran to its end: ' + String((e && e.stack) || e).split('\n').slice(0, 3).join(' / ')); await browser?.close().catch(() => {}); console.log(fails.length + ' failed'); process.exit(1); };
process.on('uncaughtException', crashed);
process.on('unhandledRejection', crashed);
async function until(fn, ms = 20000) { const end = Date.now() + ms; while (Date.now() < end) { if (await fn().catch(() => false)) return true; await wait(300); } return false; }
if (shots) mkdirSync(shots, { recursive: true });
const shot = async (p, name) => { if (!shots) return; await p.bringToFront().catch(() => {}); await wait(400); await p.screenshot({ path: path.join(shots, name + '.png') }).catch(() => {}); };

browser = await chromium.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true, args: ['--autoplay-policy=no-user-gesture-required', '--disable-features=WebRtcHideLocalIpsWithMdns', '--allow-loopback-in-peer-connection', '--mute-audio', '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'] });
const seen = []; // everything a page received from the relay: the App Secret must be in none of it
async function open(url, phone = false) {
	const ctx = await browser.newContext({ permissions: ['microphone', 'camera'], ...(phone ? PHONE : { viewport: { width: 1280, height: 800 } }) });
	const p = await ctx.newPage();
	p.on('pageerror', (e) => console.log('  pageerror:', e.message));
	p.on('websocket', (ws) => ws.on('framereceived', (f) => seen.push(String(f.payload))));
	p.on('response', async (r) => { if (r.url().includes('/sfu/') || r.url().includes('/ice')) seen.push(await r.text().catch(() => '')); });
	// what this page asked the SFU and what it answered, in short: printed when a check about this page fails (live, it
	// is the only way to see what Cloudflare said)
	p.sfuTalk = [];
	p.on('response', async (r) => {
		if (!r.url().includes('/sfu/')) return;
		const op = r.url().split('/sfu/')[1].replace(/sessions\/[\w-]+\//, '').replace(/^sessions\/new$/, 'new');
		let asked = {}, said = {};
		try { asked = JSON.parse(r.request().postData() || '{}'); } catch {}
		try { said = JSON.parse(await r.text()); } catch {}
		const tr = (t) => [t.location === 'remote' ? 'pull' : t.location === 'local' ? 'pub' : '', t.trackName || '', t.mid != null ? 'mid ' + t.mid : '', t.simulcast ? JSON.stringify(t.simulcast) : '', t.errorCode || (t.error && (t.error.errorCode || t.error)) || ''].filter(Boolean).join(' ');
		p.sfuTalk.push(`${new Date().toISOString().slice(14, 23)} ${op} [${(asked.tracks || []).map(tr).join('; ')}] -> ${r.status()} ${said.errorCode ? said.errorCode + ': ' + (said.errorDescription || '') : ''}[${(said.tracks || []).map(tr).join('; ')}]${said.requiresImmediateRenegotiation ? ' reneg' : ''}`);
		if (p.sfuTalk.length > 60) p.sfuTalk.shift();
	});
	await p.goto(url, { timeout: 90000 });
	return p;
}
// the relay may be reloading (wrangler dev, after a change): wait for it to answer first
for (let i = 0; i < 120 && !(await fetch(relay + '/health').then((r) => r.ok, () => false)); i++) await wait(500);
const made = await fetch(relay + '/rooms', { method: 'POST', headers: { Authorization: 'Bearer ' + KEY, 'Content-Type': 'application/json' }, body: JSON.stringify({ group: true }) }).then((r) => r.json());
check(made.max === 20, 'a group call on a relay with the SFU\'s keys takes 20 (max ' + made.max + ')');
const health = await fetch(relay + '/health').then((r) => r.json());
check(health.sfu === true && health.most === 20, '/health says the SFU is there: ' + JSON.stringify(health));

const TONES = [440, 520, 600, 680, 760, 840, 920, 1000, 1080, 1160, 1240, 1320, 1400, 1480, 1560, 1640, 1720, 1800, 1880, 1960, 2040];
const NAMES = ['Host', 'Ana', 'Ben', 'Cy', 'Dee', 'Eve', 'Fay', 'Gus', 'Hal', 'Ivy', 'Jo', 'Kim', 'Lou', 'Max', 'Ned', 'Oz', 'Pat', 'Quin', 'Rae', 'Sol', 'Tam'];
const people = []; // {name, tone, page, phone}
const join = async (i, opts = {}) => {
	const tone = TONES[i], name = NAMES[i];
	const url = i === 0 ? `${relay}/call#room=${made.room}&key=${made.host}&tone=${tone}` : `${made.guest}&tone=${tone}&auto=1&name=${name}${opts.listen ? '&listen=1' : ''}`;
	const page = await open(url, opts.phone);
	if (i === 0) await page.click('#join').catch(() => {});
	const x = { i, name, tone, page, phone: Boolean(opts.phone) };
	people[i] = x;
	return x;
};
const camOn = (x) => x.page.evaluate(() => { if (!document.querySelector('#cam .lbl').textContent.includes('Stop')) document.getElementById('cam').click(); });
/** What a page hears now: each pulled (or direct) sound's loudest frequency, the nearest tone, by person. */
const hears = (p) => p.evaluate(async (tones) => {
	const ctx = new AudioContext(), got = [];
	const tracks = [];
	for (const q of call.peers.values()) {
		const s = q.sfuIn && q.sfuIn.person.getAudioTracks()[0];
		if (s && s.readyState === 'live') tracks.push([q.name || q.id, s]);
		else if (q.pc) for (const r of q.pc.getReceivers()) if (r.track && r.track.kind === 'audio' && r.track.readyState === 'live') tracks.push([q.name || q.id, r.track]);
	}
	const an = tracks.map(([who, t]) => { const a = ctx.createAnalyser(); a.fftSize = 4096; ctx.createMediaStreamSource(new MediaStream([t])).connect(a); return [who, a]; });
	await new Promise((ok) => setTimeout(ok, 600));
	for (const [who, a] of an) {
		const f = new Float32Array(a.frequencyBinCount); a.getFloatFrequencyData(f);
		let best = 1; for (let i = 2; i < f.length; i++) if (f[i] > f[best]) best = i;
		const hz = best * ctx.sampleRate / a.fftSize;
		got.push([who, f[best] > -70 ? tones.reduce((x, y) => (Math.abs(y - hz) < Math.abs(x - hz) ? y : x)) : 0]);
	}
	ctx.close();
	return got.sort();
}, TONES);
/** Each of `who` hears each of the others at their tone (and, when `who` is everyone, no one else). */
async function allHear(who, label, everyone = true) {
	const bad = [];
	for (const x of who) {
		const want = who.filter((y) => y !== x).map((y) => y.tone).sort((a, b) => a - b);
		const ok = await until(async () => { const got = (await hears(x.page)).map(([, hz]) => hz).sort((a, b) => a - b); return everyone ? got.join() === want.join() : want.every((t) => got.includes(t)); }, 25000);
		if (!ok) {
			bad.push(x.name + ' hears ' + JSON.stringify(await hears(x.page)));
			const st = LIVE ? [] : await state();
			if (!LIVE) console.log('  the stand-in:', st.filter((s) => s.conn !== 'closed' && s.conn !== 'failed').map((s) => s.id.slice(0, 6) + ' ' + s.conn + ' in ' + s.bytesIn + ' out ' + s.bytesOut + ' pub ' + s.pub.map((p) => p.name + (p.live ? '' : '(ended)')).join('/')).join(' | '));
			console.log('  ' + x.name + "'s log:", (await x.page.evaluate(() => document.getElementById('log').textContent)).split('\n').filter((l) => /sfu/.test(l)).slice(-6).join(' / '));
			talk(x.page, x.name);
		}
	}
	check(!bad.length, label + (bad.length ? ': ' + bad.join('; ') : ''));
}
const modeOf = (x) => x.page.evaluate(() => call.mode);
/** A page's last exchanges with the SFU (through the relay): what it asked, what came back, per track. */
function talk(page, name, n = 14) { console.log('  ' + name + "'s SFU, the last " + Math.min(n, page.sfuTalk.length) + ':\n    ' + page.sfuTalk.slice(-n).join('\n    ')); }
const pulls = (x) => x.page.evaluate(() => window.sfuPulls || []);
const meshLeft = (x) => x.page.evaluate(() => [...call.peers.values()].filter((q) => q.pc).length);
const state = () => fetch(standin + '/standin/state').then((r) => r.json());
const already = LIVE ? 0 : (await state()).length; // sessions the stand-in holds from other drives (a webinar's attendees)

// --- 1. three: the mesh, as before
for (const i of [0, 1, 2]) await join(i);
await allHear(people.slice(0, 3), 'three people: each hears the two others, directly');
{
	const sessions = LIVE ? (await Promise.all(people.slice(0, 3).map((x) => x.page.evaluate(() => Boolean(call.sfu && call.sfu.session))))).filter(Boolean).length : (await state()).length - already;
	check((await Promise.all(people.slice(0, 3).map(modeOf))).every((m) => m === 'mesh') && sessions === 0, 'three: still the mesh (no SFU session: ' + sessions + ')');
}
for (const x of people.slice(0, 3)) await camOn(x);

// --- 2. the fourth: everyone onto the SFU, in the middle of the call
const t4 = Date.now();
await join(3);
check(await until(async () => (await Promise.all(people.slice(0, 4).map(modeOf))).every((m) => m === 'sfu')), 'the fourth person: everyone moves onto the SFU');
await allHear(people.slice(0, 4), 'four on the SFU: each hears the three others');
const switchMs = Date.now() - t4;
check(await until(async () => (await Promise.all(people.slice(0, 4).map(meshLeft))).every((n) => n === 0)), 'the direct connections closed once the SFU carried each person (switch done in ' + Math.round(switchMs / 100) / 10 + ' s)');
await camOn(people[3]);
await shot(people[0].page, 'sfu-host-4');

// --- 3. eight, two of them phones: each pulls only the cameras on its screen, at their size
for (const i of [4, 5, 6, 7]) { await join(i, { phone: i === 6 || i === 7 }); }
for (const x of people.slice(4, 8)) await camOn(x);
await allHear(people.slice(0, 8), 'eight on the SFU (two phones): each hears the seven others');
check((await Promise.all(people.slice(0, 8).map(meshLeft))).every((n) => n === 0), 'eight: no direct connection between anyone');
// the host's grid: 8 + itself = 9, one page: every camera, at h
await until(async () => (await pulls(people[0])).filter((p) => p.what === 'cam').length === 7, 20000);
{
	const cams = (await pulls(people[0])).filter((p) => p.what === 'cam');
	check(cams.length === 7 && cams.every((c) => c.rid === 'h'), 'the host (a desktop, a grid of 9): seven cameras pulled at h: ' + cams.map((c) => c.who + ':' + c.rid).join(' '));
}
// on the screen: a tile shows its picture or its letter, never both (the webinar page painted the letter over the camera)
{
	const seen = (x) => x.page.evaluate(() => [...document.querySelectorAll('figure.tile:not(.lesson)')].filter((el) => el.getClientRects().length).map((el) => {
		const v = el.querySelector('video'), av = el.querySelector('.avatar'), r = el.getBoundingClientRect();
		const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2), cs = getComputedStyle(av), vs = getComputedStyle(v);
		const picture = !!v && v.videoWidth > 0 && !v.paused && vs.opacity !== '0' && vs.visibility !== 'hidden' && vs.display !== 'none';
		const letter = !!av && ((top && av.contains(top) && cs.visibility !== 'hidden') || (cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0'));
		return { who: el.querySelector('figcaption')?.textContent || '?', picture, letter };
	}));
	let all = [];
	const ok = await until(async () => { all = await Promise.all(people.slice(0, 8).map(seen)); return all.every((ts) => ts.some((t) => t.picture) && ts.every((t) => !(t.picture && t.letter))); });
	check(ok, 'eight: each tile on a screen shows its camera or its letter, never the letter on the picture: ' + all.map((ts) => ts.filter((t) => t.picture && t.letter).map((t) => t.who).join(',') || 'none').join(' / '));
}
// a phone: 4 a page, so 3 others' cameras on its page and the rest not pulled; sound from everyone
{
	const ph = people[6];
	await until(async () => (await pulls(ph)).filter((p) => p.what === 'cam').length === 4, 20000);
	const all = await pulls(ph), cams = all.filter((p) => p.what === 'cam'), mics = all.filter((p) => p.what === 'mic');
	const pager = await ph.page.evaluate(() => !document.getElementById('pager').hidden && document.getElementById('pgN').textContent);
	check(cams.length === 4 && cams.every((c) => c.rid === 'q') && mics.length === 7 && pager === '1 / 2', 'a phone (4 a page, its own tile last): 4 cameras pulled at q, sound from all 7; pager "' + pager + '": ' + cams.map((c) => c.who + ':' + c.rid).join(' '));
	await shot(ph.page, 'sfu-phone-8');
	await ph.page.click('#pgNext');
	await until(async () => { const c = (await pulls(ph)).filter((p) => p.what === 'cam'); return c.length === 3 && !c.some((x) => cams.some((y) => y.id === x.id)); }, 15000);
	const next = (await pulls(ph)).filter((p) => p.what === 'cam');
	check(next.length === 3 && !next.some((x) => cams.some((y) => y.id === x.id)), 'the phone\'s next page: its 3 others\' cameras pulled, the first page\'s closed: ' + next.map((c) => c.who).join(' '));
	await shot(ph.page, 'sfu-phone-8-page2');
	// and what arrived is the size asked: a quarter of the camera's
	const heights = () => ph.page.evaluate(async () => { const st = await call.sfu.pc.getStats(); let hs = []; st.forEach((r) => { if (r.type === 'inbound-rtp' && r.kind === 'video' && r.frameHeight) hs.push(r.frameHeight); }); return hs; });
	let h = [];
	await until(async () => { h = await heights(); return h.length >= 3 && h.every((x) => x <= 180); }, 15000); // frames come a moment after the pulls
	h = await heights();
	check(h.length && h.every((x) => x <= 180), 'a phone receives the small layer (frame heights ' + h.join(', ') + ')');
	if (!(h.length && h.every((x) => x <= 180))) talk(ph.page, ph.name);
}
// what the SFU was asked for: never more cameras than tiles on screen (live: what arrived, from the host's own stats)
if (LIVE) {
	const n = await people[0].page.evaluate(async () => { const st = await call.sfu.pc.getStats(); let n = 0; st.forEach((r) => { if (r.type === 'inbound-rtp' && r.kind === 'video' && r.frameHeight) n++; }); return n; });
	check(n <= 7, 'the SFU sends the host no more cameras than its 7 tiles (' + n + ' video streams arriving)');
} else {
	const st = await state();
	const host = st.find((s) => s.pulls.length && s.pulls.filter((p) => p.kind === 'video').length === 7);
	check(Boolean(host), 'the SFU was asked for no more than what is on screen (the stand-in\'s record)');
}
await shot(people[0].page, 'sfu-host-8-grid');

// --- 4. speaker view: the one speaking large (f), the strip small (q)
await people[0].page.evaluate(() => { document.querySelector('#layouts [data-layout="spotlight"]').click(); });
await until(async () => (await pulls(people[0])).some((p) => p.what === 'cam' && p.rid === 'f'), 15000);
{
	const cams = (await pulls(people[0])).filter((p) => p.what === 'cam');
	const spoke = cams.filter((c) => c.rid === 'f').length === 1 && cams.filter((c) => c.rid !== 'f').every((c) => c.rid === 'q');
	check(spoke, 'speaker view: one camera at f, the strip at q: ' + cams.map((c) => c.who + ':' + c.rid).join(' '));
	if (!spoke) { talk(people[0].page, 'Host'); console.log('  Host\'s log:', (await people[0].page.evaluate(() => document.getElementById('log').textContent)).split('\n').filter((l) => /sfu/.test(l)).slice(-8).join(' / ')); }
	await shot(people[0].page, 'sfu-host-speaker');
}
await people[0].page.evaluate(() => { document.querySelector('#layouts [data-layout="auto"]').click(); });
// the rest is about sound and the people: the cameras off, so the stand-in (which, unlike the SFU, decodes and encodes
// every stream it forwards) does not take this Mac's every core
for (const x of people.slice(0, 8)) await x.page.evaluate(() => { if (document.querySelector('#cam .lbl').textContent.includes('Stop')) document.getElementById('cam').click(); });
check(await until(async () => (await pulls(people[0])).every((p) => p.what !== 'cam')), 'cameras off: their pulls closed');

// --- 5. a raised hand, lowered by the host
await people[1].page.click('#handBtn');
check(await until(() => people[0].page.evaluate(() => [...call.peers.values()].some((q) => q.name === 'Ana' && q.hand) && document.querySelector('.tile.hand') !== null)), 'Ana raises her hand: the host sees it on her tile');
await people[0].page.click('#peopleBtn');
check(await until(() => people[0].page.evaluate(() => (document.querySelector('#peopleList li:nth-child(2) b') || {}).textContent === '✋ Ana')), 'and first in the people list');
await shot(people[0].page, 'sfu-host-hand');
await people[0].page.click('#peopleList [data-lower]');
check(await until(() => people[1].page.evaluate(() => document.getElementById('handBtn').getAttribute('aria-pressed') === 'false')), 'the host lowers it: Ana\'s hand is down on her page');
// a phone: its bar keeps to the screen (Hand is in More there), and its hand goes up from More
const ph = people[6].page;
const bar = await ph.evaluate(() => ({ hand: getComputedStyle(document.getElementById('handBtn')).display, sideways: document.documentElement.scrollWidth - innerWidth, last: Math.round(document.getElementById('hangup').getBoundingClientRect().right), w: innerWidth }));
check(bar.hand === 'none' && bar.sideways <= 0 && bar.last <= bar.w, "a phone's bar fits its screen, Hand not on it: " + JSON.stringify(bar));
await ph.tap('#more');
const item = await ph.evaluate(() => { const b = document.querySelector('#menu [data-do="hand"]'); return !b.hidden && b.textContent; });
await ph.tap('#menu [data-do="hand"]');
check(item === 'Raise my hand' && await until(() => people[0].page.evaluate((n) => [...call.peers.values()].some((q) => q.name === n && q.hand), people[6].name)), 'a phone raises a hand from More ("' + item + '"): the host sees it');
await ph.tap('#more');
const item2 = await ph.evaluate(() => document.querySelector('#menu [data-do="hand"]').textContent);
await ph.tap('#menu [data-do="hand"]');
check(item2 === 'Lower my hand' && await until(() => people[0].page.evaluate((n) => [...call.peers.values()].every((q) => q.name !== n || !q.hand), people[6].name)), 'and lowers it there ("' + item2 + '")');

// --- 6. mute everyone: each microphone off; each can turn theirs on
await people[0].page.click('#muteAll');
check(await until(async () => (await Promise.all(people.slice(1, 8).map((x) => x.page.evaluate(() => document.querySelector('#mic .lbl').textContent === 'Unmute')))).every(Boolean)), 'mute everyone: every guest\'s microphone is off');
await people[0].page.keyboard.press('Escape');
await people[2].page.click('#mic');
await until(async () => (await hears(people[0].page)).some(([, hz]) => hz === people[2].tone), 10000);
const heard = (await hears(people[0].page)).filter(([, hz]) => hz).map(([, hz]) => hz);
check(heard.length === 1 && heard[0] === people[2].tone, 'Ben unmutes: the host hears Ben alone (' + heard.join(', ') + ')');
for (const x of people.slice(1, 8)) await x.page.evaluate(() => { if (document.querySelector('#mic .lbl').textContent !== 'Mute') document.getElementById('mic').click(); });

// --- 7. the waiting room: let in, not now
await people[0].page.click('#peopleBtn');
await people[0].page.check('#waitroom');
await wait(500);
const dee = await open(`${made.guest}&tone=${TONES[8]}&auto=1&name=Hal`);
check(await until(() => dee.evaluate(() => document.getElementById('waitingTitle').textContent === 'The host will let you in' && !document.getElementById('waiting').hidden)), 'the waiting room on: Hal waits ("The host will let you in")');
check(await until(() => people[0].page.evaluate(() => [...document.querySelectorAll('#lobbyList b')].some((b) => b.textContent === 'Hal'))), 'the host sees Hal waiting, with Let in / Not now');
check(await people[0].page.evaluate(() => !document.getElementById('lobby').hidden && document.getElementById('lobbyList').textContent.includes('Hal')), '... shown in the people list as the screenshot is taken');
await shot(people[0].page, 'sfu-host-lobby');
await shot(dee, 'sfu-guest-waiting');
const evePage = await open(`${made.guest}&tone=${TONES[9]}&auto=1&name=Ivy`);
await until(() => people[0].page.evaluate(() => document.querySelectorAll('#lobbyList li').length === 2));
await people[0].page.click('#lobbyList [data-deny]:nth-of-type(1) >> nth=-1').catch(() => {});
await people[0].page.evaluate(() => { const b = [...document.querySelectorAll('#lobbyList li')].find((li) => li.querySelector('b').textContent === 'Ivy'); b && b.querySelector('[data-deny]').click(); });
check(await until(() => evePage.evaluate(() => document.getElementById('endedTitle').textContent === 'The host did not let you in')), 'Not now: Ivy is told "The host did not let you in"');
await people[0].page.evaluate(() => { const b = [...document.querySelectorAll('#lobbyList li')].find((li) => li.querySelector('b').textContent === 'Hal'); b && b.querySelector('[data-admit]').click(); });
check(await until(() => dee.evaluate(() => call.mode === 'sfu' && [...call.peers.values()].filter((q) => q.here).length === 8)), 'Let in: Hal joins, on the SFU, with the eight');
people[8] = { i: 8, name: 'Hal', tone: TONES[8], page: dee };
await people[0].page.uncheck('#waitroom');
await people[0].page.keyboard.press('Escape');
await evePage.context().close();
await allHear([people[0], people[1], people[8]], 'Hal hears and is heard', false);

// --- 8. a guest drops and comes back, on the SFU
{
	const ben = people[2];
	const was = await ben.page.evaluate(() => call.sfu.session);
	const before = LIVE ? 0 : (await state()).length;
	await ben.page.reload();
	check(await until(() => ben.page.evaluate(() => window.call && call.mode === 'sfu' && call.sfu.session)), 'Ben reloads: his page goes straight onto the SFU (a new session)');
	await allHear([people[0], ben, people[3]], 'and he hears and is heard again', false);
	check((await meshLeft(ben)) === 0, '... with no direct connection');
	const now = await ben.page.evaluate(() => call.sfu.session);
	if (LIVE) check(now && now !== was, 'a new session on the SFU (' + String(now).slice(0, 8) + ', was ' + String(was).slice(0, 8) + ')');
	else check((await state()).length === before + 1 && now !== was, 'one new session on the SFU, no more');
}

// --- 8b. a screen shared through the SFU, and the recording: a sound track a person, the speaker's and the screen's video
{
	const host = people[0].page;
	// a plain browser downloads the take (Spark's own window hands it to Spark): kept here instead, since Chrome stops a
	// page's downloads after ten
	await host.evaluate(() => { window.__files = {}; window.download = async (blob, name) => { window.__files[name] = name.endsWith('.json') ? await blob.text() : blob.size; }; });
	await host.click('#record');
	await wait(2500);
	await people[1].page.click('#screen');
	check(await until(async () => (await pulls(people[0])).some((p) => p.what === 'screen' && p.id !== 'host')), 'Ana presents: the others pull her screen from the SFU');
	check(await until(() => host.evaluate(() => [...call.peers.values()].some((q) => q.screen.present && q.screen.stream && q.screen.stream.getVideoTracks().some((t) => !t.muted)))), '... and the host shows it');
	await shot(host, 'sfu-host-screen');
	await wait(4000);
	await host.click('#record');
	const saved = await until(() => host.evaluate(() => typeof window.__files['rec.json'] === 'string'), 45000);
	check(saved, 'the recording stops and is saved');
	if (!saved) {
		console.log('  host:', await host.evaluate(() => JSON.stringify({ recording: Boolean(recording), label: document.querySelector('#record .lbl').textContent, disabled: document.getElementById('record').disabled })));
		console.log('  ' + (await host.evaluate(() => document.getElementById('log').textContent)).split('\n').slice(-6).join('\n  '));
	}
	const rec = saved ? JSON.parse(await host.evaluate(() => window.__files['rec.json'])) : { tracks: {} };
	const named = Object.entries(rec.tracks).map(([k, t]) => k + (t.name ? '=' + t.name : '')).join(' ');
	check(Object.keys(rec.tracks).length === 9 && rec.tracks.mic && rec.tracks.guest8, 'a sound track a person (9): ' + named);
	check(rec.videos && rec.videos.speaker && rec.videos.speaker.bytes > 1000 && rec.videos.screen && rec.videos.screen.bytes > 1000, 'and two videos: the speaker (' + (rec.videos && rec.videos.speaker && rec.videos.speaker.bytes) + ' bytes) and the screen (' + (rec.videos && rec.videos.screen && rec.videos.screen.bytes) + ' bytes)');
	await people[1].page.click('#screen');
}

// --- 9. the App Secret: never in anything a page received; the API refused to anyone not in the call
if (SECRET) check(!seen.some((t) => t.includes(SECRET)), 'the App Secret is in nothing the pages received (' + seen.length + ' frames and answers read)');
else console.log('skip the App Secret check (REALTIME_APP_TOKEN not given)');
{
	const no = await fetch(`${relay}/rooms/${made.room}/sfu/sessions/new`, { method: 'POST', headers: { Authorization: 'Bearer not-a-member' } });
	check(no.status === 403, 'the SFU\'s API through the relay: refused without a member key (' + no.status + ')');
	// a member asking for a session that is not theirs, and for a track of a session not in this call
	const out = await people[1].page.evaluate(async ([relay, room, host]) => {
		const f = (op, body) => fetch(relay + '/rooms/' + room + '/sfu/' + op, { method: op.endsWith('tracks/new') ? 'POST' : 'PUT', headers: { Authorization: 'Bearer ' + window.sfuMember(), 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then((r) => r.status);
		return [await f('sessions/' + host + '/tracks/update', { tracks: [] }), await f('sessions/' + call.sfu.session + '/tracks/new', { tracks: [{ location: 'remote', sessionId: 'st999notinthiscall', trackName: 'mic-1' }] })];
	}, [relay, made.room, await people[0].page.evaluate(() => call.sfu.session)]);
	check(out[0] === 403 && out[1] === 403, 'a member cannot use another\'s session, nor pull from a session not in this call (' + out.join(', ') + ')');
}

// --- 10. twenty, and the 21st refused
if (!QUICK) {
	for (let i = 9; i <= 19; i++) await join(i, { listen: i > 12 });
	check(await until(() => people[0].page.evaluate(() => [...call.peers.values()].filter((q) => q.here).length === 19), 60000), 'twenty in the call');
	await allHear([people[0], people[10], people[12]], 'at twenty: three of them hear each other', false);
	const late = await open(`${made.guest}&tone=${TONES[20]}&auto=1&name=Tam`);
	check(await until(() => late.evaluate(() => document.getElementById('endedTitle').textContent === 'This call is full (20)' && /use a webinar/.test(document.getElementById('endedText').textContent))), 'the 21st is refused: "This call is full (20)", "For bigger sessions, use a webinar"');
	await shot(late, 'sfu-21st-refused');
	await shot(people[0].page, 'sfu-host-20');
}

await browser.close();
console.log(fails.length ? fails.length + ' failed' : 'all passed');
process.exit(fails.length ? 1 : 0);
