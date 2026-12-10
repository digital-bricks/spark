// Group calls and the Spark already installed: the relay and the call page change together, but
// an installed Spark keeps its own call page until it is reinstalled, and the live relay keeps its own until it is
// redeployed. Each pair must still make a one-guest call. Plain Chrome, silent (--mute-audio), tones only in the pages.
//
//   new relay (this checkout, :47930)  + an old host page (from git, `OLD_REF`) + new guest pages
//      the call made by an old Spark (no {group}): one guest, and a second replaces the first, as before
//   old relay (`OLD_REF`'s worker, :47931) + a new host page (served here) + the old guest page (the old relay's own)
//   new relay + new pages, a group call: four, and a fifth refused
//
//   cd calls && npx wrangler@4 dev --port 47930
//   (an old relay: git archive <ref> calls room | tar -x -C <dir>; link room/node_modules; wrangler dev --port 47931)
//   node calls/compat.mjs [--old-relay http://127.0.0.1:47931] [--old-ref HEAD]
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import http from 'node:http';
import path from 'node:path';

import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');
const arg = (name, dflt) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : dflt);
const relay = arg('--relay', 'http://127.0.0.1:47930');
const oldRelay = arg('--old-relay', 'http://127.0.0.1:47931');
const OLD_REF = arg('--old-ref', 'HEAD');
const KEY = process.env.HOST_KEY || 'dev-host-key-for-local-tests-only';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const fails = [];
const check = (ok, what) => { console.log((ok ? 'ok   ' : 'FAIL ') + what); if (!ok) fails.push(what); };

// the two call pages, old (from git) and new (this checkout), served from here: Spark's own copy is a file too
const oldPage = execFileSync('git', ['show', `${OLD_REF}:calls/call.html`], { cwd: import.meta.dirname, encoding: 'utf8', maxBuffer: 1 << 26 });
const newPage = readFileSync(path.join(import.meta.dirname, 'call.html'), 'utf8');
const pages = await new Promise((resolve) => {
	const srv = http.createServer((req, res) => {
		const body = req.url.startsWith('/old.html') ? oldPage : req.url.startsWith('/new.html') ? newPage : null;
		if (!body) { res.writeHead(404); return res.end(); }
		res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
		res.end(body);
	});
	srv.listen(0, '127.0.0.1', () => resolve({ srv, url: `http://127.0.0.1:${srv.address().port}` }));
});
const browser = await chromium.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true, args: ['--autoplay-policy=no-user-gesture-required', '--disable-features=WebRtcHideLocalIpsWithMdns', '--allow-loopback-in-peer-connection', '--mute-audio'] });
const open = async (url) => { const p = await (await browser.newContext({ permissions: ['microphone', 'camera'] })).newPage(); p.on('pageerror', (e) => console.log('  pageerror:', e.message)); await p.goto(url); return p; };
const make = (at, body) => fetch(at + '/rooms', { method: 'POST', headers: { Authorization: 'Bearer ' + KEY, 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then((r) => r.json());
const up = (p) => p.evaluate(() => window.pc && pc.connectionState === 'connected').catch(() => false);
async function until(fn, ms = 15000) { const end = Date.now() + ms; while (Date.now() < end) { if (await fn()) return true; await wait(250); } return false; }
/** What a page hears: the loudest frequency of each live incoming audio track, 0 when silent (the tones are 440…). */
const hears = (p) => p.evaluate(async () => {
	const pcs = window.call ? [...call.peers.values()].map((x) => x.pc).filter(Boolean) : window.pc ? [pc] : [];
	const ctx = new AudioContext(); const out = [];
	for (const c of pcs) for (const r of c.getReceivers()) {
		if (!r.track || r.track.kind !== 'audio' || r.track.readyState !== 'live') continue;
		const a = ctx.createAnalyser(); a.fftSize = 4096; ctx.createMediaStreamSource(new MediaStream([r.track])).connect(a);
		await new Promise((ok) => setTimeout(ok, 400));
		const f = new Float32Array(a.frequencyBinCount); a.getFloatFrequencyData(f);
		let best = 0; for (let i = 1; i < f.length; i++) if (f[i] > f[best]) best = i;
		const hz = best * ctx.sampleRate / a.fftSize; // the nearest of the drive's tones (a bin is ~12 Hz wide)
		out.push(f[best] > -60 ? [440, 660, 770, 880, 990].reduce((x, y) => (Math.abs(y - hz) < Math.abs(x - hz) ? y : x)) : 0);
	}
	ctx.close();
	return out.sort();
});

// --- 1. the installed Spark (old host page) on the new relay, a call it made (no group): as before
{
	const made = await make(relay, {});
	check(made.max === 2, 'new relay: a call made without {group} is a one-guest call (max ' + made.max + ')');
	const host = await open(`${pages.url}/old.html?relay=${encodeURIComponent(relay)}#room=${made.room}&key=${made.host}&tone=440`);
	const g1 = await open(made.guest + '&tone=660&auto=1&name=Ana');
	check(await until(() => up(host)) && await until(() => up(g1)), 'old host page + new relay + new guest page: connected');
	await wait(1200);
	check(JSON.stringify(await hears(host)) === '[660]' && JSON.stringify(await hears(g1)) === '[440]', 'and each hears the other: host ' + JSON.stringify(await hears(host)) + ', guest ' + JSON.stringify(await hears(g1)));
	await g1.click('#chatBtn'); await g1.fill('#chatText', 'hello old host'); await g1.press('#chatText', 'Enter');
	check(await until(() => host.evaluate(() => [...document.querySelectorAll('#chatList .text')].some((t) => t.textContent === 'hello old host'))), 'chat from the new guest page reaches the old host page');
	// a second guest replaces the first, as today: the old host knows one guest
	const g2 = await open(made.guest + '&tone=770&auto=1&name=Sam');
	check(await until(() => g1.evaluate(() => !document.getElementById('ended').hidden && document.getElementById('endedTitle').textContent)), 'a second guest in an old call: the first is replaced, as before (' + await g1.evaluate(() => document.getElementById('endedTitle').textContent) + ')');
	check(await until(() => up(g2)), '... and the second is connected to the old host');
	await Promise.all([host, g1, g2].map((p) => p.context().close()));
}

// --- 2. a new Spark (new host page) on the old relay, its old guest page: a one-guest call
if (await fetch(oldRelay + '/health').then((r) => r.ok, () => false)) {
	const made = await make(oldRelay, { group: true });
	check(made.room && made.max === undefined, 'old relay: makes the call (it knows no groups)');
	const host = await open(`${pages.url}/new.html?relay=${encodeURIComponent(oldRelay)}#room=${made.room}&key=${made.host}&tone=440`);
	const g1 = await open(made.guest + '&tone=660&auto=1&name=Ana'); // the old relay's own (old) page
	check(await until(() => up(host)) && await until(() => up(g1)), 'new host page + old relay + old guest page: connected');
	await wait(1200);
	check(JSON.stringify(await hears(host)) === '[660]' && JSON.stringify(await hears(g1)) === '[440]', 'and each hears the other: host ' + JSON.stringify(await hears(host)) + ', guest ' + JSON.stringify(await hears(g1)));
	check(await host.evaluate(() => [...call.peers.values()].map((p) => p.name).join()) === 'Ana', 'the new host knows the old guest by name');
	await host.click('#chatBtn'); await host.fill('#chatText', 'hello old guest'); await host.press('#chatText', 'Enter');
	check(await until(() => g1.evaluate(() => [...document.querySelectorAll('#chatList .text')].some((t) => t.textContent === 'hello old guest'))), 'chat from the new host page reaches the old guest page');
	await Promise.all([host, g1].map((p) => p.context().close()));
} else console.log('skip  no old relay at ' + oldRelay);

// --- 3. new and new: a group of four, each hearing the three others; a fifth refused
{
	const made = await make(relay, { group: true });
	check(made.max === 4, 'new relay: a group call (max ' + made.max + ')');
	const host = await open(`${pages.url}/new.html?relay=${encodeURIComponent(relay)}#room=${made.room}&key=${made.host}&tone=440`);
	const gs = [];
	for (const [i, f] of [660, 770, 880].entries()) gs.push(await open(made.guest + `&tone=${f}&auto=1&name=G${i + 1}`));
	const all = [host, ...gs];
	const meshUp = () => Promise.all(all.map((p) => p.evaluate(() => [...call.peers.values()].filter((x) => x.pc && x.pc.connectionState === 'connected').length))).then((n) => n.every((k) => k === 3));
	check(await until(meshUp, 20000), 'four people, each connected to the three others');
	await wait(1500);
	const heard = await Promise.all(all.map(hears));
	const want = [[660, 770, 880], [440, 770, 880], [440, 660, 880], [440, 660, 770]];
	check(JSON.stringify(heard) === JSON.stringify(want), 'each hears exactly the three others: ' + JSON.stringify(heard));
	const fifth = await open(made.guest + '&tone=990&auto=1&name=Fifth');
	check(await until(() => fifth.evaluate(() => document.getElementById('endedTitle').textContent === 'This call is full (4 people)' && !document.getElementById('ended').hidden)), 'a fifth is told the call is full');
	check(await meshUp(), '... and nobody was put out for them');
	await Promise.all([...all, fifth].map((p) => p.context().close()));
}

await browser.close();
pages.srv.close();
console.log(fails.length ? `${fails.length} failed` : 'all passed');
process.exit(fails.length ? 1 : 0);
