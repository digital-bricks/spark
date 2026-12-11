// Webinars, driven silently: plain Chrome, every page --mute-audio (a voice is a test tone, and
// what each page hears is read from the tracks it receives), and an audience of headless clients (Node's own
// WebSocket: they register, receive, chat, ask, vote and answer, as a page would, without pictures).
//
//   node calls/sfu-standin.mjs
//   cd calls && npx wrangler@4 dev --port 47930 --var REALTIME_APP_ID:local \
//        --var REALTIME_APP_TOKEN:standin-secret-for-local-tests-only --var REALTIME_API:http://127.0.0.1:47940
//   node calls/drive-webinar.mjs [--audience 100] [--shots <dir>]
//
// Against the live relay and Cloudflare's own SFU, --live: every check is read from the pages and the relay's answers,
// nothing from a stand-in; an audience of 20 unless --audience says otherwise. Spark's key comes from the environment,
// at run time only, and nothing else a Worker secret holds is needed; with REALTIME_APP_TOKEN also given, the drive
// checks the App Secret is in nothing the pages received (without it, that one check is skipped, and says so):
//   read -s HOST_KEY && export HOST_KEY        (and, for the App Secret check, read -s REALTIME_APP_TOKEN && export …)
//   node calls/drive-webinar.mjs --live --relay https://<the relay> [--audience 20] [--shots <dir>]
// It makes one webinar on the live relay, runs it to its end (the relay deletes its registrations then) and revokes its
// replay; registrants are made-up names with emails at example.test.
//
// What it checks: registration (a name; the email only because the host asked, with its consent); the lobby and its
// recording notice; two on the stage, heard and seen by every attendee (phones at the small layer); an attendee cannot
// send, nor pull from anyone not on the stage, and a third panelist is refused; the chat batched (a hundred lines in a
// few messages), deleted, a time-out, slow mode, links not clickable until the host allows them; Q&A with votes (one
// each) and answered; a poll answered by everyone, its results combined and sent at most once a second; an activity
// done by each attendee on their own screen, its results by item; an attendee invited to speak, heard, taken back; a
// presented page seen read-only; the end; the replay sealed and opened with its link.
import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import path from 'node:path';

import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');
const arg = (name, dflt) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : dflt);
const LIVE = process.argv.includes('--live'); // the live relay and Cloudflare's SFU: page-side checks only
const relay = arg('--relay', process.env.CALLS_URL || 'http://127.0.0.1:47930').replace(/\/$/, '');
const shots = arg('--shots', '');
const AUDIENCE = Number(arg('--audience', LIVE ? '20' : '100'));
const KEY = process.env.HOST_KEY || (LIVE ? '' : 'dev-host-key-for-local-tests-only');
// the App Secret, to look for in what the pages received: the stand-in's, or (live) the real one if given
const SECRET = LIVE ? process.env.REALTIME_APP_TOKEN || '' : process.env.STANDIN_TOKEN || 'standin-secret-for-local-tests-only';
if (LIVE && (!KEY || !/^https:|^http:\/\/127\./.test(relay))) { console.log('--live wants HOST_KEY in the environment and --relay https://… (the live relay)'); process.exit(2); }
if (AUDIENCE < 12) { console.log('--audience: at least 12 (the drive gives some of them parts to play)'); process.exit(2); }
const PHONE = { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true, userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1' };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const fails = [];
const check = (ok, what) => { console.log((ok ? 'ok   ' : 'FAIL ') + what); if (!ok) fails.push(what); };
let browser = null;
const crashed = async (e) => { check(false, 'the drive ran to its end: ' + String((e && e.stack) || e).split('\n').slice(0, 3).join(' / ')); await browser?.close().catch(() => {}); console.log(fails.length + ' failed'); process.exit(1); };
process.on('uncaughtException', crashed);
process.on('unhandledRejection', crashed);
/** Opens a panel from the bar (the webinar's room, as the call's): a click only if it is not open, since a second click closes it. */
const pane = async (p, name) => { if ((await p.getAttribute(`[data-tab="${name}"]`, 'aria-expanded')) !== 'true') await p.click(`[data-tab="${name}"]`); };
async function until(fn, ms = 20000) { const end = Date.now() + ms; while (Date.now() < end) { if (await fn().catch(() => false)) return true; await wait(300); } return false; }
if (shots) mkdirSync(shots, { recursive: true });
const shot = async (p, name) => { if (!shots) return; await p.bringToFront().catch(() => {}); await wait(400); await p.screenshot({ path: path.join(shots, name + '.png') }).catch(() => {}); };

for (let i = 0; i < 120 && !(await fetch(relay + '/health').then((r) => r.ok, () => false)); i++) await wait(500);
const health = await fetch(relay + '/health').then((r) => r.json());
check(health.webinar === true && health.sfu === true, '/health: webinars, and the SFU: ' + JSON.stringify(health));
const made = await fetch(relay + '/webinars', { method: 'POST', headers: { Authorization: 'Bearer ' + KEY, 'Content-Type': 'application/json' }, body: JSON.stringify({ title: 'Since or for: talking about time in English, a webinar', email: true, by: 'Alex', starts: new Date(Date.now() + 600e3).toISOString() }) }).then((r) => r.json());
check(made.id && made.link && made.panelLink && made.audience === 1000 && made.stage === 3, 'a webinar made by Spark\'s key: its join link, the panel\'s, 1,000 at most, 3 on the stage');
check((await fetch(relay + '/webinars', { method: 'POST', body: '{}' })).status === 401, '... and by no one else (401)');
const api = (p) => relay + '/webinars/' + made.id + p;

browser = await chromium.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true, args: ['--autoplay-policy=no-user-gesture-required', '--disable-features=WebRtcHideLocalIpsWithMdns', '--allow-loopback-in-peer-connection', '--mute-audio', '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'] });
const seen = [];
async function open(url, phone = false) {
	const ctx = await browser.newContext({ permissions: ['microphone', 'camera'], ...(phone ? PHONE : { viewport: { width: 1280, height: 800 } }) });
	const p = await ctx.newPage();
	p.on('pageerror', (e) => console.log('  pageerror:', e.message));
	p.on('dialog', (d) => d.accept().catch(() => {}));
	p.on('websocket', (ws) => ws.on('framereceived', (f) => seen.push(String(f.payload))));
	p.on('response', async (r) => { if (r.url().includes('/sfu/')) seen.push(await r.text().catch(() => '')); });
	await p.goto(url, { timeout: 90000 });
	return p;
}
const TONES = { host: 440, panel: 520, speaker: 600 };
/** What a page hears: the loudest frequency of each voice it receives. */
const hears = (p) => p.evaluate(async () => {
	const ctx = new AudioContext(), out = [];
	const an = [...wb.incoming].filter(([k, t]) => k.endsWith(':mic') && t.readyState === 'live').map(([k, t]) => { const a = ctx.createAnalyser(); a.fftSize = 4096; ctx.createMediaStreamSource(new MediaStream([t])).connect(a); return [k, a]; });
	await new Promise((ok) => setTimeout(ok, 600));
	for (const [k, a] of an) { const f = new Float32Array(a.frequencyBinCount); a.getFloatFrequencyData(f); let b = 1; for (let i = 2; i < f.length; i++) if (f[i] > f[b]) b = i; out.push(f[b] > -70 ? Math.round(b * ctx.sampleRate / a.fftSize / 40) * 40 : 0); }
	ctx.close();
	return out.sort((a, b) => a - b);
});
const near = (got, want) => want.every((w) => got.some((g) => Math.abs(g - w) <= 40));
const pulls = (p) => p.evaluate(() => window.sfuPulls || []);
/** Each stage tile as it is on the screen: its camera playing or not, and whether its letter shows (painted at the
 *  tile's middle, or displayed at all). A letter must never be on top of a live picture (the shots of 2026-12-08). */
const tilesSeen = (p) => p.evaluate(() => [...document.querySelectorAll('#cams .tile')].map((el) => {
	const v = el.querySelector('video'), av = el.querySelector('.avatar'), r = el.getBoundingClientRect();
	const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2), cs = getComputedStyle(av);
	return { name: el.querySelector('.name').textContent, cam: !v.hidden && v.videoWidth > 0 && !v.paused, letter: (top && av.contains(top)) || (cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0') };
}));
const tilesSay = (ts) => ts.map((t) => t.name + ':' + (t.cam ? 'camera' : 'none') + (t.letter ? '+letter' : '')).join(' ');

// --- 1. registration: the host asked for emails, so the form asks with its reason; then the lobby
const ana = await open(made.link);
await ana.waitForSelector('#gate:not([hidden])');
const consent = await ana.textContent('#consentText');
check(!(await ana.isHidden('#gateEmail')) && /send you what follows/.test(consent) && /deleted when you ask/.test(consent), 'the form asks for the email, because the host asked, and says why and for how long: "' + consent.slice(0, 80) + '…"');
check(/recorded: the stage and the chat/.test(await ana.textContent('#gateNotice')), 'and says before anything that the webinar is recorded');
await ana.fill('#gateName', 'Ana'); await ana.fill('#gateEmail', 'ana@example.test');
await ana.click('#gateGo');
check(await until(() => ana.isVisible('#gateErr')), 'no email kept without the box ticked: "' + (await ana.textContent('#gateErr')) + '"');
await shot(ana, 'webinar-register');
await ana.check('#gateConsent'); await ana.click('#gateGo');
check(await until(() => ana.isVisible('#lobby')), 'registered: Ana waits in the lobby');
const lobby = await ana.textContent('#lobbyNotice');
check(/recorded/.test(lobby) && /never on/.test(lobby), 'the lobby says it is recorded, and that her camera and microphone are never on');
await shot(ana, 'webinar-lobby');
const noEmail = await fetch(api('/register'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: 'Bob' }) });
check(noEmail.status === 400, 'the relay refuses a registration without the email the host asked for (' + noEmail.status + ')');
const noConsent = await fetch(api('/register'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: 'Bob', email: 'bob@example.test' }) });
check(noConsent.status === 400, '... and one with the email but not the consent to keep it (' + noConsent.status + ')');

// --- 2. the stage: the host and a panelist; more attendees (two on phones)
const host = await open(`${made.link}#host=${made.host}&tone=${TONES.host}`);
await host.waitForFunction(() => window.wb && wb.id === 'host');
check(await host.isVisible('#startBtn'), 'the host is on the stage, the webinar not started: "Start the webinar"');
const pia = await open(`${made.panelLink}&name=Pia&tone=${TONES.panel}`);
await pia.waitForFunction(() => window.wb && wb.id && wb.id.startsWith('p-'));
check(await until(() => host.evaluate(() => wb.stage.filter((x) => x.session && x.tracks && x.tracks.mic && x.tracks.cam).length === 2)), 'two on the stage, each sending a voice and a camera');
const atts = [ana];
// Viewer2 will be invited to speak: a tone for a voice, as the stage has
for (const [i, phone] of [[1, false], [2, false], [3, true], [4, true]]) atts.push(await open(`${made.link}#auto=1&name=Viewer${i}&email=v${i}@example.test${i === 2 ? '&tone=' + TONES.speaker : ''}`, phone));
for (const a of atts) await a.waitForFunction(() => window.wb && wb.id, null, { timeout: 30000 });
check((await Promise.all(atts.map((a) => pulls(a)))).every((p) => p.length === 0), 'in the lobby, attendees take nothing from the SFU');

// --- 3. the audience: headless clients, each registered, each a socket
const crowd = [];
const t0 = Date.now();
await Promise.all(Array.from({ length: AUDIENCE }, async (_, i) => {
	const r = await fetch(api('/register'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: 'Guest ' + (i + 1), email: `g${i + 1}@example.test`, consent: true }) }).then((x) => x.json());
	const c = { i, name: 'Guest ' + (i + 1), id: r.id, token: r.token, got: [], batches: 0, chat: 0, results: 0, polls: [], open: false };
	await new Promise((ok, no) => {
		const ws = new WebSocket(api('/ws').replace(/^http/, 'ws') + '?t=' + r.token);
		c.ws = ws;
		ws.onopen = ok; ws.onerror = () => no(new Error('socket ' + i));
		ws.onmessage = (e) => { if (e.data === 'pong') return; const m = JSON.parse(e.data); c.got.push(m.type); if (m.type === 'batch') { c.batches++; c.chat += (m.chat || []).length; } if (m.type === 'results') c.results++; if (m.type === 'poll') c.polls.push(m.poll); if (m.type === 'hello') c.hello = m; if (m.type === 'timeout' || m.type === 'slow') c.refused = m; };
		ws.onclose = (e) => { c.closed = e.code; };
	});
	c.send = (m) => c.ws.send(JSON.stringify(m));
	crowd.push(c);
}));
crowd.sort((a, b) => a.i - b.i);
check(crowd.length === AUDIENCE && await until(() => Promise.resolve(crowd.every((c) => c.hello && c.hello.you.role === 'att'))), `${AUDIENCE} more registered and connected (${Math.round((Date.now() - t0) / 100) / 10} s)`);
check(await until(() => host.evaluate((n) => wb.n === n, AUDIENCE + atts.length)), 'the host sees ' + (AUDIENCE + atts.length) + ' watching: "' + (await host.textContent('#count')) + '"');

// --- 4. the start: the lobby goes, each attendee hears both voices and sees both cameras
await host.click('#startBtn');
check(await until(() => ana.isHidden('#lobby')), 'the host starts: the lobby goes, everywhere');
check(await until(() => Promise.resolve(crowd.every((c) => c.got.includes('state')))), '... and the audience is told (every socket)');
const bothHeard = await until(async () => (await Promise.all(atts.map((a) => hears(a)))).every((h) => near(h, [TONES.host, TONES.panel])), 30000);
check(bothHeard, 'every attendee hears the host and the panelist: ' + JSON.stringify(await Promise.all(atts.map((a) => hears(a)))));
await until(async () => (await pulls(atts[1])).filter((p) => p.what === 'cam').length === 2 && (await pulls(atts[3])).filter((p) => p.what === 'cam').length === 2);
const deskCams = (await pulls(atts[1])).filter((p) => p.what === 'cam'), phoneCams = (await pulls(atts[3])).filter((p) => p.what === 'cam');
check(deskCams.length === 2 && deskCams.every((c) => c.rid === 'h') && phoneCams.length === 2 && phoneCams.every((c) => c.rid === 'q'), 'the two cameras: at a half on a desktop, a quarter on a phone: ' + deskCams.map((c) => c.rid).join() + ' / ' + phoneCams.map((c) => c.rid).join());
check(await until(() => atts[1].evaluate(() => [...document.querySelectorAll('#cams video')].filter((v) => v.videoWidth > 0).length === 2)), 'and shows them');
{
	const pictures = async () => { const all = await Promise.all([atts[1], atts[3], host].map(tilesSeen)); return all.every((ts) => ts.filter((t) => t.cam).length >= 2 && ts.every((t) => !(t.cam && t.letter))) ? all : null; };
	await until(async () => !!(await pictures()));
	const all = await Promise.all([atts[1], atts[3], host].map(tilesSeen));
	check(!!(await pictures()), 'each camera playing is seen, not a letter on top of it (a desktop, a phone, the host): ' + all.map(tilesSay).join(' / '));
	const t = await atts[3].evaluate(() => { const h = document.getElementById('title'); return { text: h.textContent, cut: h.scrollWidth > h.clientWidth + 1 || h.scrollHeight > h.clientHeight + 1, lines: Math.round(h.clientHeight / parseFloat(getComputedStyle(h).lineHeight)) }; });
	check(!t.cut && t.lines <= 2, 'on a phone the title is whole, on at most two lines: "' + t.text + '" (' + t.lines + (t.cut ? ', cut' : '') + ')');
}
// --- 4b. the room (the webinar folded into the call's room): the call's bar, the panels opened from it
{
	const room = (p) => p.evaluate(() => {
		const r = (el) => el && !el.hidden && el.getBoundingClientRect();
		const side = r(document.getElementById('side')), stage = r(document.getElementById('stage'));
		const words = [...document.querySelectorAll('#controls .middle .ctl')].filter((b) => b.offsetParent).map((b) => b.querySelector('.lbl').textContent);
		return { words, open: document.querySelector('[data-tab][aria-expanded="true"]')?.dataset.tab || null, beside: !!(side && stage && side.left >= stage.right - 1), over: !!(side && stage && side.left <= stage.left + 1 && side.width >= stage.width - 1), tabs: !!document.querySelector('.tabs'), bar: !!document.querySelector('#controls .left #title') };
	});
	const h = await room(host);
	check(h.bar && !h.tabs && ['Mute', 'Stop camera', 'Present', 'Chat', 'Q&A', 'Polls', 'People', 'End webinar'].every((w) => h.words.includes(w)), 'the host\'s bar is the call\'s: the title on its left, ' + h.words.join(' · '));
	check(h.open === 'chat' && h.beside, 'on a desktop the chat is open from the start, beside the stage');
	await host.click('[data-tab="chat"]');
	const closed = await room(host);
	await host.click('[data-tab="qa"]');
	const qa = await room(host);
	check(closed.open === null && qa.open === 'qa' && qa.beside && await host.isVisible('#qaForm'), 'Chat again closes it, Q&A opens its own panel in its place');
	await pane(host, 'chat');
	const ph = await room(atts[3]);
	check(ph.bar && ['Hand', 'Chat', 'Q&A', 'Polls'].every((w) => ph.words.includes(w)) && ph.open === null, 'an attendee\'s phone: the stage first, the bar ' + ph.words.join(' · '));
	await pane(atts[3], 'chat');
	const phOpen = await room(atts[3]);
	check(phOpen.open === 'chat' && phOpen.over, '... the chat opens over the stage, as the call\'s does on a phone');
	await shot(atts[3], 'webinar-attendee-phone-chat');
	await atts[3].click('#sideClose');
	check((await room(atts[3])).open === null, '... and its close button gives the stage back');
}
await shot(atts[1], 'webinar-attendee-stage');
await shot(atts[3], 'webinar-attendee-phone');
await shot(host, 'webinar-host-stage');

// --- 5. what an attendee may not do
{
	const out = await ana.evaluate(async () => {
		const f = (op, body) => fetch(location.origin + '/webinars/' + location.pathname.split('/')[2] + '/sfu/' + op, { method: 'POST', headers: { Authorization: 'Bearer ' + wb.member, 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then((r) => r.status);
		return [
			await f('sessions/' + wb.sfu.session + '/tracks/new', { sessionDescription: { type: 'offer', sdp: 'v=0' }, tracks: [{ location: 'local', mid: '0', trackName: 'cam-1' }] }),
			await f('sessions/' + wb.sfu.session + '/tracks/new', { tracks: [{ location: 'remote', sessionId: 'st-not-on-stage', trackName: 'mic-1' }] }),
		];
	});
	check(out[0] === 403 && out[1] === 403, 'an attendee cannot send anything, nor pull from anyone not on the stage (' + out.join(', ') + ')');
	const no = await fetch(api('/sfu/sessions/new'), { method: 'POST', headers: { Authorization: 'Bearer not-a-member' } });
	check(no.status === 403, 'the SFU refused to anyone not in the webinar (' + no.status + ')');
	// a third panelist: the stage holds three (the host and two)
	const panel = (id) => new Promise((ok) => { const w = new WebSocket(api('/ws').replace(/^http/, 'ws') + `?panel=${made.panelLink.split('#panel=')[1]}&id=${id}&name=X`); const r = { w }; w.onmessage = (e) => { const m = JSON.parse(e.data); if (m.type === 'hello') ok(r); if (m.type === 'full') r.full = true; }; w.onclose = (e) => { r.code = e.code; ok(r); }; });
	const second = await panel('drivepanel2x');
	const third = await panel('drivepanel3x');
	check(second.code === undefined && third.code === 4001, 'a second panelist comes on the stage; a third is refused (the stage holds 3: ' + third.code + ')');
	second.w.close();
}

// --- 6. the chat: a hundred lines, batched; and seen by everyone
{
	await until(() => Promise.resolve(crowd.every((c) => c.got.includes('stage'))));
	for (const c of crowd) { c.batches = 0; c.chat = 0; }
	const t = Date.now();
	await Promise.all(crowd.map((c, i) => wait(i * 10).then(() => c.send({ type: 'chat', text: 'Hello from ' + c.name }))));
	const allGot = await until(() => Promise.resolve(crowd.every((c) => c.chat >= AUDIENCE)), 20000);
	const most = Math.max(...crowd.map((c) => c.batches));
	check(allGot, `${AUDIENCE} lines from ${AUDIENCE} people: every one of them has every line (${Math.round((Date.now() - t) / 100) / 10} s)`);
	check(most <= Math.ceil((Date.now() - t) / 300) + 2 && most < AUDIENCE / 3, `... in ${most} messages, not ${AUDIENCE} (batched every 300 ms)`);
	check(await until(() => ana.evaluate((n) => wb.chat.filter((l) => /^Hello from Guest/.test(l.text)).length >= n, AUDIENCE)), 'Ana\'s page shows them');
	await shot(ana, 'webinar-chat');
}

// --- 7. moderation: a line deleted, a time-out, slow mode, links
{
	await wait(800); // the relay drops an attendee's next line within 700 ms of their last (a small audience is that quick)
	const bad = crowd[7];
	bad.send({ type: 'chat', text: 'buy cheap things at http://spam.example.test now' });
	await until(() => host.evaluate(() => wb.chat.some((l) => /spam/.test(l.text))));
	check(await ana.evaluate(() => { const li = [...document.querySelectorAll('#chatList li')].find((x) => /spam/.test(x.textContent)); return li && !li.querySelector('a'); }), 'a link in the chat: not clickable for attendees (the host has not allowed links)');
	check(await host.evaluate(() => { const li = [...document.querySelectorAll('#chatList li')].find((x) => /spam/.test(x.textContent)); return Boolean(li && li.querySelector('a[rel~="noopener"]')); }), '... clickable on the stage');
	const mid = await host.evaluate(() => wb.chat.find((l) => /spam/.test(l.text)).mid);
	await host.evaluate((mid) => { const li = document.querySelector(`#chatList li[data-mid="${mid}"]`); li.querySelector('.mod button').click(); }, mid);
	check(await until(() => ana.evaluate(() => !wb.chat.some((l) => /spam/.test(l.text)) && ![...document.querySelectorAll('#chatList li')].some((x) => /spam/.test(x.textContent)))), 'the host deletes it: gone from every attendee\'s page');
	await wait(800); // the relay's 700 ms between an attendee's lines
	bad.send({ type: 'chat', text: 'and again' });
	await until(() => host.evaluate(() => wb.chat.some((l) => l.text === 'and again')));
	await host.evaluate(() => { const l = wb.chat.find((x) => x.text === 'and again'); const li = document.querySelector(`#chatList li[data-mid="${l.mid}"]`); li.querySelectorAll('.mod button')[1].click(); });
	check(await until(() => Promise.resolve(bad.refused && bad.refused.type === 'timeout' && bad.refused.until > Date.now())), 'Time out: Guest 8 is told they are kept out of the chat for 5 minutes');
	check(await until(() => host.evaluate(() => !wb.chat.some((l) => l.text === 'and again'))), '... and what they wrote is taken down');
	bad.refused = null; bad.send({ type: 'chat', text: 'can I still?' });
	await wait(1200);
	check(bad.refused && bad.refused.type === 'timeout' && !(await host.evaluate(() => wb.chat.some((l) => l.text === 'can I still?'))), '... and a line they send now goes nowhere');
	check(await host.isVisible('text=Guest 8 until') || (await host.evaluate(() => wb.out.size === 1)), 'the host\'s People list shows who is kept out, with Let back');
	// slow mode
	await host.evaluate(() => { if (document.querySelector('[data-tab="people"]').getAttribute('aria-expanded') !== 'true') document.querySelector('[data-tab="people"]').click(); const s = document.getElementById('setSlow'); s.value = '10'; s.dispatchEvent(new Event('change')); });
	check(await until(() => ana.evaluate(() => wb.settings.slow === 10 && /Slow mode: one message every 10 s/.test(document.getElementById('chatNote').textContent))), 'slow mode, 10 s: every attendee\'s page says so');
	const sl = crowd[9]; sl.refused = null;
	sl.send({ type: 'chat', text: 'first in slow mode' }); await wait(200); sl.send({ type: 'chat', text: 'second in slow mode' });
	await wait(1000);
	check(sl.refused && sl.refused.type === 'slow' && !(await host.evaluate(() => wb.chat.some((l) => l.text === 'second in slow mode'))), 'the second line within 10 s is refused (told to wait ' + (sl.refused && sl.refused.wait) + ' s)');
	await host.evaluate(() => { const s = document.getElementById('setSlow'); s.value = '0'; s.dispatchEvent(new Event('change')); });
	// links allowed
	await host.check('#setLinks');
	crowd[11].send({ type: 'chat', text: 'the slides: https://example.test/slides' });
	check(await until(() => ana.evaluate(() => [...document.querySelectorAll('#chatList li a')].some((a) => a.href === 'https://example.test/slides' && a.target === '_blank'))), 'the host allows links: they open for attendees (in a new tab, no referrer)');
	await host.uncheck('#setLinks');
	await pane(host, 'people');
	check(await until(() => host.evaluate((n) => document.getElementById('regs').textContent.startsWith(n + ' people registered'), AUDIENCE + atts.length)), 'the host\'s People: who registered, as of when it is opened: "' + (await host.textContent('#regs')) + '"');
	await shot(host, 'webinar-host-people');
}

// --- 8. Q&A: asked, voted (once each), answered
{
	await pane(ana, 'qa');
	await ana.fill('#qaText', 'When do we use since rather than for?');
	await ana.press('#qaText', 'Enter');
	check(await until(() => host.evaluate(() => [...wb.qa.values()].some((x) => /since rather than for/.test(x.text)))), 'Ana asks a question: on the host\'s Q&A');
	const qid = await host.evaluate(() => [...wb.qa.values()].find((x) => /since rather than for/.test(x.text)).qid);
	crowd[3].send({ type: 'q', text: 'Is "since" ever used with a length of time?' });
	const VOTES = Math.min(30, AUDIENCE - 5); // and five others vote for the second question
	for (const c of crowd.slice(0, VOTES)) c.send({ type: 'vote', qid });
	for (const c of crowd.slice(0, 10)) c.send({ type: 'vote', qid }); // again: still one each
	for (const c of crowd.slice(-5)) { await until(() => host.evaluate(() => [...wb.qa.values()].some((x) => /length of time/.test(x.text)))); const q2 = await host.evaluate(() => [...wb.qa.values()].find((x) => /length of time/.test(x.text)).qid); c.send({ type: 'vote', qid: q2 }); }
	check(await until(() => host.evaluate(([qid, n]) => wb.qa.get(qid).votes === n, [qid, VOTES])), VOTES + ' votes, each counted once (ten voted twice)');
	check(await until(() => ana.evaluate(() => /since rather than for/.test(document.querySelector('#qaList li').textContent))), 'the most voted is first on every page');
	await pane(host, 'qa');
	await host.evaluate((qid) => document.querySelector(`#qaList li[data-qid="${qid}"] .tools button`).click(), qid);
	check(await until(() => ana.evaluate((qid) => wb.qa.get(qid).answered && document.querySelector(`#qaList li[data-qid="${qid}"]`).classList.contains('answered'), qid)), 'the host marks it answered: shown so on Ana\'s page (and last in the list)');
	await shot(ana, 'webinar-qa');
}

// --- 9. a poll: everyone answers on their own screen, the results combined live, sent at most once a second
{
	await pane(host, 'polls');
	await host.fill('#pollQ', 'Which sounds right: "I have lived here ___ 2019"?');
	await host.fill('#pollOpts', 'since\nfor\nfrom');
	await host.click('#pollForm button[type="submit"]');
	check(await until(() => Promise.resolve(crowd.every((c) => c.polls.length === 1))), 'a poll opened: every attendee has it');
	check(await until(() => ana.evaluate(() => !document.getElementById('pane-polls').hidden && document.querySelectorAll('#pollList .opt').length === 3)), '... and Ana\'s page shows it, its three answers');
	const pid = crowd[0].polls[0].pid;
	for (const c of crowd) c.results = 0;
	const t = Date.now();
	await Promise.all(crowd.map((c, i) => wait(i * 15).then(() => c.send({ type: 'answer', pid, choice: i % 10 < 6 ? 0 : i % 10 < 9 ? 1 : 2 }))));
	await ana.click('#pollList .opt >> nth=0');
	await pane(atts[1], 'polls'); await atts[1].click('#pollList .opt >> nth=1');
	const want = [Math.ceil(AUDIENCE * 0.6) + 1, Math.round(AUDIENCE * 0.3) + 1];
	const counted = await until(() => host.evaluate(([a, b]) => { const p = [...wb.polls.values()][0]; return p.counts[0] === a && p.counts[1] === b; }, want), 20000);
	const secs = (Date.now() - t) / 1000;
	check(counted, 'the results, combined: ' + JSON.stringify(await host.evaluate(() => [...wb.polls.values()][0].counts)) + ' (want ' + want.join(', ') + ', …)');
	await wait(1500);
	const most = Math.max(...crowd.map((c) => c.results));
	check(most <= Math.ceil(secs + 1.5) + 1, `the results sent at most once a second: ${most} in ${Math.round(secs * 10) / 10} s, for ${AUDIENCE + 2} answers`);
	const pc = Math.round(100 * want[0] / (AUDIENCE + 2));
	check(await until(() => ana.evaluate((pc) => document.querySelector('#pollList .opt .n').textContent.endsWith(' ' + pc + '%'), pc)), 'Ana sees the bars: "' + (await ana.textContent('#pollList .opt >> nth=0')) + '" (' + pc + '%)');
	await shot(ana, 'webinar-poll');
	await host.evaluate(() => document.querySelector('#pollList .meta button').click());
	check(await until(() => ana.evaluate(() => [...wb.polls.values()][0].open === false && document.querySelector('#pollList .opt').disabled)), 'closed: no more answers');
}

// --- 10. an activity, done by each attendee on their own screen; the results by item
{
	const ACT = `<!doctype html><html><body><h2>Since or for?</h2><p>I have lived here <select id="a"><option></option><option>since</option><option>for</option></select> 2019.</p><button id="go">Check</button>
<script>document.getElementById('go').onclick=function(){var v=document.getElementById('a').value;window.sparkRoom&&sparkRoom.result({id:'Item 1',prompt:'lived here ___ 2019',given:v,expected:'since',ok:v==='since'});document.body.append(v==='since'?' Right!':' Not yet.');};<\/script></body></html>`;
	// the host picks the file, as with "An activity…"
	await host.setInputFiles('#pollFile', { name: 'since-for.html', mimeType: 'text/html', buffer: Buffer.from(ACT) });
	check(await until(() => ana.evaluate(() => { const f = document.querySelector('#pollList iframe.own'); return Boolean(f); })), 'an activity sent as a poll: each attendee gets their own copy of it');
	const own = async (page) => { await until(async () => page.frames().some((f) => /\/webinars\/own$/.test(f.url()))); return page.frames().find((f) => /\/webinars\/own$/.test(f.url())); };
	const fa = await own(ana), fb = await own(atts[1]), fc = await own(atts[2]);
	for (const [f, v] of [[fa, 'since'], [fb, 'for'], [fc, 'since']]) { await f.waitForSelector('#a'); await f.selectOption('#a', v); await f.click('#go'); }
	check(await until(() => fa.evaluate(() => /Right!/.test(document.body.textContent))), 'the activity\'s own script runs in Ana\'s copy (it checks her answer)');
	const items = async () => host.evaluate(() => { const p = [...wb.polls.values()].find((x) => x.kind === 'activity'); return p && p.items; });
	check(await until(async () => { const it = await items(); return it && it[0] && it[0].right === 2 && it[0].wrong === 1; }), 'the results by item, on the host\'s side: ' + JSON.stringify(await items()));
	check(await until(() => host.evaluate(() => /Item 1: 2 right, 1 not yet \("for" 1\)/.test(document.querySelector('#pollList .item').textContent))), '... "Item 1: 2 right, 1 not yet ("for" 1)": the wrong answers given, for the stage only');
	check(!(await ana.evaluate(() => /"for"/.test((document.querySelector('#pollList .item') || {}).textContent || ''))), 'attendees see the counts, never what others answered');
	await shot(ana, 'webinar-activity');
	await shot(host, 'webinar-host-activity');
}

// --- 11. invited to speak: a hand, the invitation, heard by everyone, taken back
{
	const sp = atts[2];
	await sp.click('#handBtn');
	check(await until(() => host.evaluate(() => wb.hands.some((h) => h.name === 'Viewer2'))), 'Viewer2 raises a hand: the host sees it (People)');
	await pane(host, 'people');
	await host.click('#handList button');
	check(await until(() => sp.isVisible('#invite')), 'the host invites Viewer2 to speak: asked "Speak / Not now"');
	await shot(sp, 'webinar-invited');
	await sp.click('#inviteYes');
	check(await until(async () => near(await hears(ana), [TONES.host, TONES.panel, TONES.speaker]), 30000), 'Viewer2 speaks: Ana hears the host, the panelist and Viewer2: ' + JSON.stringify(await hears(ana)));
	check(await until(async () => near(await hears(host), [TONES.panel, TONES.speaker])), '... and so does the host');
	const cam = await sp.evaluate(async () => fetch(location.origin + '/webinars/' + location.pathname.split('/')[2] + '/sfu/sessions/' + wb.sfu.session + '/tracks/new', { method: 'POST', headers: { Authorization: 'Bearer ' + wb.member, 'Content-Type': 'application/json' }, body: JSON.stringify({ sessionDescription: { type: 'offer', sdp: 'v=0' }, tracks: [{ location: 'local', mid: '1', trackName: 'cam-9' }] }) }).then((r) => r.status));
	check(cam === 403, 'invited, an attendee may send their voice, never a camera (' + cam + ')');
	check(await host.isVisible('text=Viewer2 is speaking'), 'the host\'s People: "Viewer2 is speaking", with Take back');
	let seen = [];
	const voiceTile = await until(async () => { seen = await tilesSeen(atts[1]); const v = seen.find((x) => /Viewer2/.test(x.name)); return !!v && !v.cam && v.letter; });
	check(voiceTile, '... on the stage with no camera: their tile shows their letter: ' + tilesSay(seen));
	await host.click('#takeBack');
	check(await until(async () => !(await hears(ana)).some((h) => Math.abs(h - TONES.speaker) <= 40)), 'the host takes it back: no one hears Viewer2 now');
	check(await until(() => sp.evaluate(() => document.getElementById('speakBar').hidden && !document.getElementById('handBtn').hidden)), '... and Viewer2\'s page is a listener\'s again');
}

// --- 12. a page presented: attendees see it as it is, read-only, nothing of it running
{
	const PAGE = `<!doctype html><html><head><title>Lesson</title></head><body><h1>Present perfect</h1><p id="t">I have lived here since 2019.</p><input id="i" placeholder="type"><script>document.body.dataset.ran='yes';<\/script></body></html>`;
	await host.evaluate((html) => wbPresent('Present perfect', html), PAGE);
	const frame = await until(async () => host.frames().some((f) => /\/webinars\/own$/.test(f.url()) && f.parentFrame() === host.mainFrame()));
	const pf = host.frames().find((f) => /\/webinars\/own$/.test(f.url()) && f.parentFrame() === host.mainFrame());
	check(frame && pf, 'the host presents a page: it runs in its own sandboxed frame');
	check(await until(() => ana.evaluate(() => { const f = document.getElementById('snapView'); return f && /I have lived here since 2019/.test(f.srcdoc); })), 'Ana sees it, as it looks (a snapshot)');
	await pf.fill('#i', 'for ten years');
	check(await until(() => ana.evaluate(() => /value="for ten years"/.test(document.getElementById('snapView').srcdoc))), 'the host types in it: Ana sees what was typed');
	check(await ana.evaluate(() => { const f = document.getElementById('snapView'); return f.getAttribute('sandbox') === '' && !/<script/i.test(f.srcdoc); }), 'shown in a frame where nothing may run, with no script in it');
	await shot(ana, 'webinar-presented');
	await host.click('#presentBtn');
	check(await until(() => ana.evaluate(() => !wb.snap && document.getElementById('snapView').hidden)), 'the host stops presenting: gone from Ana\'s page');
}

// --- 13. a screen, shared by the panelist
{
	await pia.click('#screenBtn');
	check(await until(async () => (await pulls(atts[1])).some((p) => p.what === 'screen')), 'Pia shares her screen: attendees pull it');
	check(await until(async () => (await pulls(atts[1])).filter((p) => p.what === 'cam').every((c) => c.rid === 'q')), '... and the cameras go small beside it (q)');
	await shot(atts[1], 'webinar-screen');
	await pia.click('#screenBtn');
}

// --- 14. the end: for everyone; the registrations go from the relay
{
	const before = await host.evaluate(async () => (await fetch(location.origin + '/webinars/' + location.pathname.split('/')[2] + '/registrants', { headers: { Authorization: 'Bearer ' + new URLSearchParams(location.hash.slice(1)).get('host') } })).json());
	check(before.list.length === AUDIENCE + atts.length && before.list.every((x) => x.email), 'the host has who registered, with the emails it asked for (' + before.list.length + ')');
	await host.click('#endBtn');
	check(await until(() => ana.isVisible('#ended')), 'the host ends it: "' + (await ana.textContent('#endedTitle')) + '" on every page');
	check(await until(() => Promise.resolve(crowd.every((c) => c.closed === 1000))), '... every socket closed');
	const after = await fetch(api('/registrants'), { headers: { Authorization: 'Bearer ' + made.host } });
	const info = await fetch(api('/info')).then((r) => r.json());
	check(info.state === 'ended' && after.status === 410, 'the relay keeps no registration once it has ended (' + after.status + ')');
	const reg = await fetch(api('/register'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: 'Late' }) });
	check(reg.status === 404 || reg.status === 410, 'no one registers for an ended webinar (' + reg.status + ')');
}

// --- 15. the replay: sealed by Spark (room/relay/share.mjs), opened with its link alone
{
	const secret = Buffer.from(crypto.getRandomValues(new Uint8Array(32))).toString('base64url');
	const data = { format: 'spark-webinar/1', title: 'Since or for: a webinar', started: new Date().toISOString(), duration: 120, events: [{ t: 3, k: 'chat', name: 'Ana', text: 'Hello everyone', mid: 'a1' }, { t: 9, k: 'snap', html: '<!doctype html><html><head></head><body><h1>Present perfect</h1></body></html>', sy: 0 }, { t: 30, k: 'results', poll: { pid: 'p1', kind: 'options', question: 'Which?', options: ['since', 'for'], counts: [61, 30], n: 91 } }], qa: [{ qid: 'q', text: 'When do we use since?', name: 'Ana', votes: 30, answered: true }] };
	const job = { relay, room: made.id, secret, trainer_key: made.host, expires: Date.now() + 7 * 86400e3, base: `/webinars/${made.id}/pack`, viewer: true, manifest: { format: 'spark-pack/1', title: data.title, parts: [{ name: 'data', kind: 'data' }] }, parts: [{ name: 'data', json: data }] };
	const run = spawnSync(process.execPath, [path.join(import.meta.dirname, '..', 'room', 'relay', 'share.mjs')], { input: JSON.stringify(job) });
	const done = run.status === 0 ? JSON.parse(String(run.stdout).trim().split('\n').pop()) : null;
	check(done && done.gen && done.parts.data > 0, 'the replay sealed and put on the relay (' + (done ? done.bytes + ' bytes' : String(run.stderr).slice(0, 200)) + ')');
	const raw = await fetch(api('/pack')).then((r) => r.status);
	check(raw === 403, 'without the link\'s key, the relay gives nothing (' + raw + ')');
	const viewer = await open(`${relay}/wr/${made.id}#k=${secret}`);
	check(await until(() => viewer.evaluate(() => window.replayReady === true)), 'the replay opens from its link, in a browser');
	await viewer.fill('#scrub', '40'); await viewer.dispatchEvent('#scrub', 'input');
	check(await until(() => viewer.evaluate(() => /Hello everyone/.test(document.getElementById('chat').textContent) && /since: 61/.test(document.getElementById('polls').textContent) && /When do we use since/.test(document.getElementById('qa').textContent))), 'with its chat, its poll\'s results and its Q&A, as they were');
	await shot(viewer, 'webinar-replay');
	const wrong = await open(`${relay}/wr/${made.id}#k=${Buffer.from(crypto.getRandomValues(new Uint8Array(32))).toString('base64url')}`);
	check(await until(() => wrong.evaluate(() => /could not be opened|Nothing is shared/.test(document.getElementById('status').textContent))), 'with another key: nothing opens ("' + (await wrong.textContent('#status')) + '")');
	const del = await fetch(api('/pack'), { method: 'DELETE', headers: { Authorization: 'Bearer ' + made.host } });
	check(del.status === 200, 'the host revokes it (' + del.status + ')');
}

// --- the App Secret: in nothing any page received
if (SECRET) check(!seen.some((t) => t.includes(SECRET)), 'the App Secret is in nothing the pages received (' + seen.length + ' frames and answers read)');
else console.log('skip the App Secret check: REALTIME_APP_TOKEN not given (' + seen.length + ' frames and answers read)');

for (const c of crowd) try { c.ws.close(); } catch {}
await browser.close();
console.log(fails.length ? fails.length + ' failed' : 'all passed');
process.exit(fails.length ? 1 : 0);
