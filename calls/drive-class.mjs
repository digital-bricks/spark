// The lesson in a call of many, driven silently: Spark (this checkout's shell) is the trainer, with
// five learners in Chrome (Ana, Ben, Cy, Dee on desktops, Sam on a phone): six people, so the call is on the SFU. Every
// Chrome runs with --mute-audio; only Ana and Sam send a test tone, the others join to listen.
//
//   node calls/sfu-standin.mjs                           (the SFU's local stand-in)
//   cd calls && npx wrangler@4 dev --port 47930 --var REALTIME_APP_ID:local \
//        --var REALTIME_APP_TOKEN:standin-secret-for-local-tests-only --var REALTIME_API:http://127.0.0.1:47940
//   node calls/drive-class.mjs <scratch>
//
// What it checks: the six on the SFU and the five in the lesson; the control menu with five names; who may draw
// (everyone, chosen learners, nobody but the trainer: Draw hidden, and a page that draws anyway has its strokes dropped
// everywhere); Everyone does it (each learner answers in their own copy, without control); the trainer's class view
// ("Item 4: 1 stuck, 2 right, 2 not yet"); get_call_live's `class`; a learner who comes late gets their own copy.
import { execFileSync, spawn } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import path from 'node:path';

import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');
const LOOPBACK = ['--disable-features=WebRtcHideLocalIpsWithMdns', '--allow-loopback-in-peer-connection', '--mute-audio'];
const FAKE = ['--use-fake-device-for-media-stream'];
const MEDIA = ['microphone', 'camera'];
const PHONE = { viewport: { width: 390, height: 844 }, deviceScaleFactor: 3, isMobile: true, hasTouch: true, userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1' };
const CDP = Number(process.env.SPARK_CDP_PORT) || 9334;
const relay = (process.env.CALLS_URL || 'http://127.0.0.1:47930').replace(/\/$/, '');
const key = process.env.HOST_KEY || 'dev-host-key-for-local-tests-only';
const shellDir = path.resolve(import.meta.dirname, '../shell');
const scratch = path.resolve(process.argv.slice(2).find((a) => !a.startsWith('--')) || 'drive-class-out');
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
	await main.getByLabel('Name', { exact: true }).last().fill('Class drive');
	await main.getByRole('button', { name: 'Start a call' }).click();
	const startSaid = await main.getByText(/^(The call is open|Not started)/).first().textContent({ timeout: 10000 }).catch(() => '');
	const link = (startSaid.match(/https?:\/\/\S+/) || [])[0];
	check(/\/call#room=/.test(link || ''), 'Spark started a call: ' + startSaid);
	let call;
	for (let i = 0; i < 40 && !call; i++) { call = pages().find((p) => p.url().startsWith('app://call/call.html')); if (!call) await wait(250); }
	check(Boolean(call), 'the call window is open');
	call.on('pageerror', (e) => console.log('  call pageerror:', e.message.slice(0, 200)));

	browser = await chromium.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true, args: ['--autoplay-policy=no-user-gesture-required', ...LOOPBACK, ...FAKE] });
	const open = async (name, { tone, phone } = {}) => {
		const p = await (await browser.newContext({ permissions: MEDIA, ...(phone ? PHONE : {}) })).newPage();
		p.on('pageerror', (e) => console.log(`  ${name} pageerror:`, e.message.slice(0, 200)));
		p.on('websocket', (ws) => { if (/\/rooms\//.test(ws.url())) ws.on('close', () => console.log(`  ${name}: the call's socket closed`)); });
		p.on('console', (m) => { if (/ended|removed|full|close/i.test(m.text())) console.log(`  ${name} says: ${m.text().slice(0, 200)}`); });
		await p.goto(`${link}&auto=1&name=${name}${tone ? '&tone=' + tone : '&listen=1'}`);
		return p;
	};
	const NAMES = ['Ana', 'Ben', 'Cy', 'Dee', 'Sam'];
	const isPhone = { Sam: true };
	const guests = {};
	globalThis.__guests = guests;
	for (const n of NAMES) { guests[n] = await open(n, { tone: { Ana: 660, Sam: 770 }[n], phone: isPhone[n] }); await wait(800); }
	const everyone = [call, ...Object.values(guests)];
	const onSfu = () => Promise.all(everyone.map((p) => p.evaluate(() => call.mode === 'sfu' && [...call.peers.values()].filter((x) => x.here).length))).then((a) => a.every((k) => k === 5));
	check(await until(onSfu, 45000), 'six in the call, each with the five others, on the SFU');

	// the lesson
	await call.click('#lessonBtn');
	const trainerFrame = async () => { for (let i = 0; i < 60; i++) { const f = call.frames().find((x) => /\/rooms\/[^/]+\/trainer/.test(x.url())); if (f) return f; await wait(250); } return null; };
	const learnerFrame = async (g) => { for (let i = 0; i < 60; i++) { const f = g.frames().find((x) => /\/r\/[A-Za-z0-9_-]{22}/.test(x.url())); if (f) return f; await wait(250); } return null; };
	const tf = await trainerFrame();
	const lfs = {};
	for (const n of NAMES) lfs[n] = await learnerFrame(guests[n]);
	check(tf && Object.values(lfs).every(Boolean), 'the lesson opens in the call window and on each learner\'s page');
	const whoNow = () => tf.evaluate(() => document.getElementById('who').textContent);
	check(await until(() => whoNow().then((t) => NAMES.every((n) => t.includes(n))), 30000), 'the five are in the lesson, by name: ' + await whoNow());
	const lesson = (await api('/rooms'))[0].slug;
	const result = (given, ok) => `window.sparkRoom && sparkRoom.result({id: '4', type: 'choice', prompt: 'I have lived here ___ 2019.', given: '${given}', expected: 'since', ok: ${ok}${ok ? '' : ", explain: '2019 is a starting point.'"}}); document.getElementById('said').textContent = '${given}'`;
	const ACTIVITY = `<!doctype html><html><head><title>For or since</title></head><body style="font:20px sans-serif;padding:16px"><p>4. I have lived here ___ 2019.</p><button id="since" style="font-size:22px;padding:12px 28px" onclick="${result('since', true)}">since</button> <button id="for" style="font-size:22px;padding:12px 28px" onclick="${result('for', false)}">for</button><p id="said"></p></body></html>`;
	check((await apiPost(`/rooms/${lesson}/tabs`, { title: 'For or since', html: ACTIVITY, show: true })).status === 201, 'an activity put in the lesson');
	const shows = (lf, re) => lf.waitForFunction((re) => [...document.querySelectorAll('#mirror iframe')].some((f) => { try { return new RegExp(re).test(f.contentDocument.body.innerText); } catch { return false; } }), re, { timeout: 20000 }).then(() => true, () => false);
	const seen = await Promise.all(NAMES.map((n) => shows(lfs[n], 'lived here')));
	check(seen.every(Boolean), 'each learner sees it: ' + JSON.stringify(seen));
	const tapOrClick = async (f, sel, phone) => { if (phone) await f.tap(sel); else await f.click(sel); };

	// control: the menu names the five, fits the window, gives control to one
	await tf.click('#control');
	const menu = await tf.evaluate(() => { const m = document.getElementById('controlMenu'), r = m.getBoundingClientRect(); return { items: [...m.querySelectorAll('button')].map((b) => b.textContent), fits: r.bottom <= innerHeight + 1 && r.top >= 0 }; });
	check(NAMES.every((n) => menu.items.includes('Give control to ' + n)) && menu.fits, 'the control menu names the five, inside the window: ' + JSON.stringify(menu));
	await tf.locator('#controlMenu button', { hasText: 'Give control to Dee' }).click();
	const ctl = async () => Object.fromEntries(await Promise.all(NAMES.map(async (n) => [n, await lfs[n].evaluate(() => document.getElementById('ctl').textContent)])));
	await until(() => ctl().then((c) => c.Dee === 'You have control'), 6000);
	const c1 = await ctl();
	check(c1.Dee === 'You have control' && NAMES.filter((n) => n !== 'Dee').every((n) => c1[n] === 'Dee has control'), 'control to Dee, by name; the four others are told "Dee has control": ' + JSON.stringify(c1));
	await tf.click('#control');
	await tf.locator('#controlMenu button', { hasText: 'Take control back' }).click();
	await until(() => ctl().then((c) => c.Dee === 'Your trainer has control'), 6000);

	// who may draw
	const drawAs = async (n, y) => {
		const lf = lfs[n], g = guests[n];
		if (isPhone[n]) await lf.tap('#inkBtn');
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
	const names = (f, ref) => f.evaluate((ref) => (ref === 'trainer' ? __room.ink() : __learner.ink()).strokes().map((s) => s.name || s.by), ref);
	// what the learner can see: Draw (a phone) or the pen (a desktop) on the screen, whatever the page's classes say
	const canDraw = (n) => lfs[n].evaluate(() => [document.getElementById('inkBtn'), document.querySelector('[data-tool="pen"]')].some((b) => { const r = b.getBoundingClientRect(); return b.offsetParent !== null && r.width > 0 && r.height > 0 && getComputedStyle(b).visibility !== 'hidden'; }));
	const inkWho = () => tf.evaluate(() => { const b = document.getElementById('inkWho'); return b.hidden ? null : b.textContent; });
	check(/^Ink: everyone/.test(await inkWho() || ''), 'the trainer sees who may draw: ' + await inkWho());
	await drawAs('Ana', 0.3);
	check(await until(() => names(tf, 'trainer').then((s) => s.includes('Ana'))), 'everyone may draw: Ana\'s stroke reaches the trainer');
	await tf.click('#inkWho');
	await tf.click('#inkMenu [data-ink="none"]');
	await tf.click('#who');
	const allowed = async () => Object.fromEntries(await Promise.all(NAMES.map(async (n) => [n, await canDraw(n)])));
	await until(() => allowed().then((a) => Object.values(a).every((x) => !x)), 6000);
	const a0 = await allowed();
	check(Object.values(a0).every((x) => !x) && /you only/.test(await inkWho()), 'nobody but the trainer: Draw is gone from every learner\'s page: ' + JSON.stringify({ a0, label: await inkWho() }));
	// a page that draws anyway (an old one, or one meddled with): its strokes are dropped by every other page
	const before = { trainer: (await names(tf, 'trainer')).length, Cy: (await names(lfs.Cy, 'learner')).length };
	await lfs.Ben.evaluate(() => document.body.classList.remove('no-ink'));
	await drawAs('Ben', 0.5);
	await wait(2000);
	const after = { trainer: (await names(tf, 'trainer')).length, Cy: (await names(lfs.Cy, 'learner')).length };
	check(after.trainer === before.trainer && after.Cy === before.Cy, "a stroke drawn anyway by Ben is dropped on the trainer's page and Cy's: " + JSON.stringify({ before, after }));
	await tf.click('#inkWho');
	await tf.click('#inkMenu [data-ink="some"]');
	for (const n of ['Ana', 'Sam']) await tf.locator('#inkMenu label.pick', { hasText: n }).locator('input').check();
	await tf.click('#who');
	await until(() => allowed().then((a) => a.Ana && a.Sam && !a.Cy), 6000);
	const a1 = await allowed();
	check(a1.Ana && a1.Sam && !a1.Ben && !a1.Cy && !a1.Dee && /Ink: Ana, Sam/.test(await inkWho()), 'chosen learners, Ana and Sam: they may draw, the three others not: ' + JSON.stringify({ a1, label: await inkWho() }));
	await drawAs('Sam', 0.7);
	check(await until(() => names(tf, 'trainer').then((s) => s.includes('Sam'))), "Sam, chosen, draws with a finger: it reaches the trainer");
	await call.mouse.move(5, 5);
	await call.screenshot({ path: path.join(scratch, 'class-ink-chosen.png') });
	await tf.click('#inkWho');
	await tf.click('#inkMenu [data-ink="all"]');
	await tf.click('#who');
	check(await until(() => allowed().then((a) => Object.values(a).every(Boolean)), 6000), 'everyone may draw again');

	// Everyone does it: each learner a copy of their own, answers by name, without control
	check(await tf.evaluate(() => !document.getElementById('everyone').hidden), 'Everyone does it is offered for the activity');
	await tf.click('#everyone');
	const ownOn = (n) => lfs[n].evaluate(() => { const f = document.querySelector('.ownframe.on'); return Boolean(f && f.offsetParent !== null && f.getBoundingClientRect().width > 100); });
	const gotOwn = await until(() => Promise.all(NAMES.map(ownOn)).then((a) => a.every(Boolean)), 10000);
	check(gotOwn, 'each learner gets their own copy: ' + JSON.stringify(await Promise.all(NAMES.map(ownOn))));
	if (!gotOwn) console.log('  the trainer\'s feed: ' + await tf.evaluate(() => document.getElementById('feed').innerText.replace(/\s+/g, ' ').slice(0, 300)) + ' | Ana\'s state.own: ' + JSON.stringify(await lfs.Ana.evaluate(() => [__learner.state.own, __learner.look, document.querySelectorAll('.ownframe').length])));
	const ownFrameOf = async (n) => { for (let i = 0; i < 40; i++) { const f = guests[n].frames().find((x) => x.parentFrame() === lfs[n] && /\/own$/.test(x.url())); if (f) return f; await wait(250); } return null; };
	const answer = async (n, which) => { const f = await ownFrameOf(n); await f.waitForSelector('#' + which); await tapOrClick(f, '#' + which, isPhone[n]); return f.evaluate(() => document.getElementById('said').textContent); };
	const own = {};
	own.Ana = await answer('Ana', 'for');
	own.Ben = await answer('Ben', 'for');
	own.Sam = await answer('Sam', 'since');
	const theirs = await lfs.Cy.evaluate(() => { const f = document.querySelector('.ownframe.on'); try { return f.contentDocument ? 'reachable' : 'sealed'; } catch { return 'sealed'; } });
	check(own.Ana === 'for' && own.Ben === 'for' && own.Sam === 'since' && theirs === 'sealed', "Ana, Ben and Sam answer on their own copies (the copy sandboxed: no way into the learner's page): " + JSON.stringify({ own, theirs }));
	const klass = () => tf.evaluate(() => [...document.querySelectorAll('#klassList summary')].map((s) => s.textContent));
	check(await until(() => klass().then((k) => k[0] === 'Item 4: 2 stuck, 1 right, 2 not yet'), 8000), "the trainer's class view: " + JSON.stringify(await klass()));
	const card = await tf.evaluate(() => { const k = document.getElementById('klass'), r = k.getBoundingClientRect(); return { shown: !k.hidden && r.width > 150 && r.top >= 0 && r.bottom <= innerHeight && r.right <= innerWidth, at: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)] }; });
	check(card.shown, "the class view is on the trainer's screen in Spark's call window (a card over the page's corner): " + JSON.stringify(card));
	const chip = await lfs.Cy.evaluate(() => document.getElementById('ctl').textContent);
	check(chip === 'Your own copy: do it yourself', 'a learner on their own copy is told it is theirs: "' + chip + '"');
	own.Ben = await answer('Ben', 'since');
	check(await until(() => klass().then((k) => k[0] === 'Item 4: 1 stuck, 2 right, 2 not yet'), 8000), 'Ben tries again and gets it: ' + JSON.stringify(await klass()));
	await tf.click('#klassTitle');
	const folded = await tf.evaluate(() => document.getElementById('klassList').offsetParent === null);
	await tf.click('#klassTitle');
	check(folded && await tf.evaluate(() => document.getElementById('klassList').offsetParent !== null), 'the class view folds away and back');
	await tf.click('#klassList summary');
	const detail = await tf.evaluate(() => document.querySelector('#klassList details').innerText);
	check(/Stuck: Ana/.test(detail) && /Right: (Ben, Sam|Sam, Ben)/.test(detail) && /Not yet: .*Cy/.test(detail) && /Dee/.test(detail), 'each line opens to the names: ' + JSON.stringify(detail));
	const feedText = await tf.evaluate(() => document.getElementById('feed').textContent);
	check(/Ana: /.test(feedText) && /Sam: /.test(feedText), 'the feed says whose each answer is');
	await call.mouse.move(5, 5);
	await call.screenshot({ path: path.join(scratch, 'class-view.png') });
	await guests.Sam.screenshot({ path: path.join(scratch, 'class-own-page-phone.png') });
	await guests.Ana.screenshot({ path: path.join(scratch, 'class-own-page-desktop.png') });

	// get_call_live carries it
	let live = null;
	await until(async () => { live = await api(`/rooms/${lesson}/live`); const c = live.class && live.class['For or since']; return c && c['4'] && c['4'].right.length === 2; }, 10000);
	const c4 = live && live.class && live.class['For or since'] && live.class['For or since']['4'];
	check(c4 && c4.say === 'Item 4: 1 stuck, 2 right, 2 not yet' && JSON.stringify(c4.stuck) === '["Ana"]' && JSON.stringify(c4.right) === '["Ben","Sam"]' && ['Cy', 'Dee'].every((n) => c4.waiting.includes(n)), "get_call_live's class: " + JSON.stringify(c4));
	check(live.learners && live.learners.Ana && live.learners.Ben && live.learners.Ben.answers === 2, 'get_call_live by learner: ' + JSON.stringify(Object.fromEntries(Object.entries(live.learners || {}).map(([k, v]) => [k, v.answers]))));

	// someone comes late: they get their own copy too, and are counted as not yet
	guests.Eve = await open('Eve', {});
	lfs.Eve = await learnerFrame(guests.Eve);
	check(await until(() => lfs.Eve.evaluate(() => { const f = document.querySelector('.ownframe.on'); return Boolean(f && f.offsetParent !== null); }), 30000), 'Eve comes late: she gets her own copy');
	check(await until(() => klass().then((k) => k[0] === 'Item 4: 1 stuck, 2 right, 3 not yet'), 10000), 'and the class view counts her: ' + JSON.stringify(await klass()));

	// back to one page for all
	await tf.click('#everyone');
	check(await until(() => lfs.Ana.evaluate(() => !document.querySelector('.ownframe.on') && !document.getElementById('stage').classList.contains('own-tab')), 6000), 'Everyone does it off: the one page for all again');
	const recs = readFileSync(path.join(work, '_rooms', lesson, 'log.jsonl'), 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l));
	check(recs.some((r) => r.k === 'own' && r.on) && recs.some((r) => r.k === 'inkwho' && r.mode === 'some') && recs.filter((r) => r.k === 'result' && r.own).length === 4, 'the recording keeps who could draw, Everyone does it and the four answers: ' + JSON.stringify({ own: recs.filter((r) => r.k === 'own').length, inkwho: recs.filter((r) => r.k === 'inkwho').map((r) => r.mode), results: recs.filter((r) => r.k === 'result').length }));
	// Settings → Calls' estimate: Spark's window adds what the call took from the SFU each minute
	const usageFile = path.join(userData, 'calls-usage.json');
	await until(async () => existsSync(usageFile), 70000);
	const usage = existsSync(usageFile) ? JSON.parse(readFileSync(usageFile, 'utf8')) : await call.evaluate(() => ({ none: true, bridge: Boolean(window.sparkCall && sparkCall.usage), timer: Boolean(call.sfu && call.sfu.usageTimer), mode: call.mode }));
	check(usage.month === new Date().toISOString().slice(0, 7) && usage.bytes > 0, "the month's estimate of what the SFU forwarded is counted: " + JSON.stringify(usage));
} catch (e) {
	check(false, 'the drive ran to its end: ' + String(e && e.stack || e).split('\n').slice(0, 3).join(' / '));
	for (const [n, g] of Object.entries(globalThis.__guests || {})) console.log('  ' + n + ': ' + await g.evaluate(() => { const e = document.getElementById('ended'); return e && !e.hidden ? 'ended: ' + e.innerText.replace(/\s+/g, ' ').slice(0, 200) : 'in the call'; }).catch((x) => String(x).slice(0, 80)));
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
