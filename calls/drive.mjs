// Drives a call through the relay: two headless Chrome pages, a test tone for each microphone (headless Chrome cannot
// open one on macOS), and checks what a call must do:
//   1. they connect; the host records; the guest's page shows the notice, and clears it on stop;
//   2. the guest's page reloads mid-recording (a new page, tone 880): the call comes back and the recording goes on;
//   3. mic.webm carries the host's tone, system.webm the guest's (660, then 880 after the reload);
//   4. the guest's camera on and off: the host sees one tile for the guest throughout, the picture then the name
//      (20 Nov, the first real call: a black tile beside the camera's, the sound's own stream);
//   5. the guest's camera blurred (MediaPipe from the relay); the host presents: the guest sees the screen large and
//      the host beside it, then the host large again (21 Nov: the layout);
//   6. the host ends the call: the guest is told, and the link stops working.
//
//   cd calls && npx wrangler@4 dev --port 47930        then
//   node calls/drive.mjs [runs] [out-dir]               (CALLS_URL, HOST_KEY to drive another relay)
//
// Needs Google Chrome, ffmpeg and playwright-core (found by ./playwright.mjs): a test's tool, never a dependency of
// Spark's.
import { existsSync, mkdirSync } from 'node:fs';
import { tones } from './tones.mjs';
import path from 'node:path';

// Both ends on this Mac: ICE over 127.0.0.1. A VPN here (2026-12-07, utun6) drops UDP to the Mac's own LAN address,
// so the host candidates never pair; loopback ones, with mDNS names off, do (room/test/cdp.mjs, the same finding).
// Chrome gathers from every interface, 127.0.0.1 among them, only for a page allowed the camera or microphone: these
// pages make their own tone and picture, so they are allowed both up front (MEDIA), or they gather the VPN's alone.
const LOOPBACK = ['--disable-features=WebRtcHideLocalIpsWithMdns', '--allow-loopback-in-peer-connection'];
const MEDIA = ['microphone', 'camera'];
import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');
const runs = Number(process.argv[2] || 1);
const out = path.resolve(process.argv[3] || 'call-drive-out');
const base = (process.env.CALLS_URL || 'http://127.0.0.1:47930').replace(/\/$/, '');
const key = process.env.HOST_KEY || 'dev-host-key-for-local-tests-only';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

const browser = await chromium.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true,
	args: ['--autoplay-policy=no-user-gesture-required', ...LOOPBACK] });
let passed = 0;
for (let run = 1; run <= runs; run++) {
	const dir = path.join(out, String(run));
	mkdirSync(dir, { recursive: true });
	const fails = [];
	const check = (ok, what) => { if (!ok) fails.push(what); };
	const ctx = await browser.newContext({ acceptDownloads: true, permissions: MEDIA });
	const host = await ctx.newPage(), guest = await ctx.newPage();
	const made = await (await fetch(base + '/rooms', { method: 'POST', headers: { Authorization: 'Bearer ' + key } })).json();
	await host.goto(`${base}/call#room=${made.room}&key=${made.host}&tone=440&title=Drive`);
	await guest.goto(`${base}/call#room=${made.room}&tone=660&auto=1&name=Guest&fakecam=1&fx=blur`);
	const look = (p) => p.evaluate(() => ({ conn: window.pc && pc.connectionState, banner: !document.getElementById('recBanner').hidden, state: document.getElementById('state').textContent }));
	const until = async (p, ok, ms = 15000) => { for (let t = 0; t < ms; t += 250) { if (ok(await look(p))) return true; await wait(250); } return false; };
	check(await until(host, (l) => l.conn === 'connected'), 'connected');
	await wait(1000);
	await host.click('#record');
	check(await until(guest, (l) => l.banner, 5000), 'the guest sees the notice');
	await wait(3000);
	// the guest's page again, as a new page with another tone
	await guest.goto(`${base}/call#room=${made.room}&tone=880&auto=1&name=Guest&fakecam=1&fx=blur`);
	await guest.reload();
	check(await until(host, (l) => l.conn === 'connected' && /connected/.test(l.state), 15000), 'connected again after the reload');
	check(await until(guest, (l) => l.banner, 8000), 'the reloaded guest sees the notice');
	await wait(3000);
	const downloads = [];
	host.on('download', (d) => downloads.push(d));
	await host.click('#record');
	check(await until(guest, (l) => !l.banner, 5000), 'the notice cleared on stop');
	await wait(1500);
	const files = {};
	for (const d of downloads) {
		const file = path.join(dir, d.suggestedFilename());
		await d.saveAs(file);
		files[d.suggestedFilename()] = file;
	}
	const mic = files['mic.webm'] ? tones(files['mic.webm']) : '';
	const system = files['system.webm'] ? tones(files['system.webm']) : '';
	check(/^(\S+ )*440( 440)+/.test(mic) && !/660|880/.test(mic), 'mic.webm is the host alone: ' + mic);
	check(/660/.test(system) && /880/.test(system) && system.indexOf('660') < system.indexOf('880') && !/440/.test(system), 'system.webm is the guest, 660 then 880: ' + system);
	// the guest's own tile (data-who="them" on the host's side is the guest; their screen is data-kind="screen")
	const tiles = () => host.evaluate(() => [...document.querySelectorAll('#videos figure[data-who="them"][data-kind="person"]')].map((f) => (f.classList.contains('voice') ? 'voice:' : 'video:') + f.querySelector('figcaption').textContent).join(' '));
	await guest.click('#cam');
	let seen = '';
	for (let t = 0; t < 40 && (seen = await tiles()) !== 'video:Guest'; t++) await wait(250);
	check(seen === 'video:Guest', 'camera on: one tile, the picture: ' + seen);
	await guest.click('#cam');
	for (let t = 0; t < 40 && (seen = await tiles()) !== 'voice:Guest'; t++) await wait(250);
	check(seen === 'voice:Guest', 'camera off: still one tile, the name: ' + seen);
	// the background blur on the guest's camera (fx=blur): MediaPipe loads from the relay and looks at every frame
	await guest.evaluate(() => { window.fxMasks = 0; });
	await guest.click('#cam');
	let fxSeen = 0;
	for (let t = 0; t < 60 && (fxSeen = await guest.evaluate(() => window.fxMasks || 0)) < 10; t++) await wait(250);
	const fxLog = await guest.evaluate(() => (document.getElementById('log').textContent.match(/no blur.*|the blur failed.*/) || [''])[0]);
	check(fxSeen >= 10 && !fxLog, `the blur runs on the guest's camera: ${fxSeen} masks ${fxLog}`);
	for (let t = 0; t < 40 && (seen = await tiles()) !== 'video:Guest'; t++) await wait(250);
	check(seen === 'video:Guest', 'the blurred camera reaches the host: ' + seen);
	await guest.click('#cam');
	// the host presents (a drawn screen: headless Chrome has none to pick): the guest sees it large, the host beside it
	await host.evaluate(() => {
		navigator.mediaDevices.getDisplayMedia = async () => {
			const c = Object.assign(document.createElement('canvas'), { width: 1280, height: 720 }), g = c.getContext('2d');
			setInterval(() => { g.fillStyle = '#' + ((Date.now() / 30) & 0xfff).toString(16).padStart(3, '0'); g.fillRect(0, 0, 1280, 720); }, 100);
			return c.captureStream(10);
		};
	});
	await host.click('#screen');
	const where = () => guest.evaluate(() => {
		const at = (f) => f && (f.parentElement.id + (f.classList.contains('voice') ? ':voice' : ':video'));
		return { screen: at(document.querySelector('#videos figure[data-who="them"][data-kind="screen"]')), host: at(document.querySelector('#videos figure[data-who="them"][data-kind="person"]')) };
	});
	let w = {};
	for (let t = 0; t < 40 && !((w = await where()).screen === 'stage:video' && /^strip/.test(w.host)); t++) await wait(250);
	check(w.screen === 'stage:video' && /^strip/.test(w.host), "the guest sees the host's screen large and the host beside it: " + JSON.stringify(w));
	await host.click('#screen');
	for (let t = 0; t < 40 && (w = await where()).host !== 'stage:voice'; t++) await wait(250);
	check(w.host === 'stage:voice', 'presenting stopped: the host large again: ' + JSON.stringify(w));
	await host.click('#hangup');
	check(await until(guest, (l) => /ended the call/.test(l.state), 5000), 'the guest is told the call ended');
	check((await fetch(`${base}/rooms/${made.room}/ice`)).status === 404, 'the link stops working');
	await ctx.close();
	if (!fails.length) passed++;
	console.log(`run ${run}: ${fails.length ? 'FAILED ' + fails.join('; ') : 'ok'}  mic[${mic}] system[${system}]`);
}
await browser.close();
console.log(`${passed}/${runs}`);
process.exit(passed === runs ? 0 : 1);
