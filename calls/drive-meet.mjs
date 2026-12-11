// The Meet studio's gate (the redesign's phase 3): a webinar planned, run and its replay shared from Spark's window,
// without asking Claude; then a lesson given in someone else's call, its pack shared and taken back from its row. Meet's New session sheet plans it (Webinar, Later), its row in the sessions list starts it,
// the host's window runs it with an attendee, and once it has ended the Past list shares its replay; the link opens it.
//
//   node calls/sfu-standin.mjs --port 47942
//   cd calls && npx wrangler@4 dev --port 47932 --var REALTIME_APP_ID:local \
//        --var REALTIME_APP_TOKEN:standin-secret-for-local-tests-only --var REALTIME_API:http://127.0.0.1:47942
//   CALLS_URL=http://127.0.0.1:47932 node calls/drive-meet.mjs <scratch-dir> [--shots <dir>]
//
// Silent: Spark and Chrome --mute-audio; the host's microphone is a tone (SPARK_CALL_TEST_TONE).
import { mkdirSync, readFileSync, existsSync, rmSync } from 'node:fs';
import { spawn, execFileSync } from 'node:child_process';
import path from 'node:path';

import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');
const arg = (name, dflt) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : dflt);
const LOOPBACK = ['--disable-features=WebRtcHideLocalIpsWithMdns', '--allow-loopback-in-peer-connection', '--mute-audio'];
const scratch = path.resolve(process.argv.slice(2).find((a, i, all) => !a.startsWith('--') && all[i - 1] !== '--shots') || 'drive-meet-out');
const shots = arg('--shots', '');
const CDP = Number(process.env.SPARK_CDP_PORT) || 9336;
const relay = (process.env.CALLS_URL || 'http://127.0.0.1:47930').replace(/\/$/, '');
const key = process.env.HOST_KEY || 'dev-host-key-for-local-tests-only';
const shellDir = path.resolve(import.meta.dirname, '../shell');
const work = path.join(scratch, 'work'), userData = path.join(scratch, 'user-data');
for (const d of [work, userData]) { rmSync(d, { recursive: true, force: true }); mkdirSync(d, { recursive: true }); }
if (shots) mkdirSync(shots, { recursive: true });
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const fails = [];
const check = (ok, what) => { console.log((ok ? 'ok   ' : 'FAIL ') + what); if (!ok) fails.push(what); };
async function until(fn, ms = 20000) { const end = Date.now() + ms; while (Date.now() < end) { if (await fn().catch(() => false)) return true; await wait(300); } return false; }
const shot = async (p, name) => { if (!shots) return; await wait(400); await p.screenshot({ path: path.join(shots, name + '.png'), fullPage: true }).catch(() => {}); };

const env = { ...process.env, SPARK_WORK: work, SPARK_EXPORT: path.join(work, 'export'), SPARK_USER_DATA: userData, SPARK_CALL_TEST_TONE: '440' };
delete env.ELECTRON_RUN_AS_NODE;
try { execFileSync('pkill', ['-9', '-f', `remote-debugging-port=${CDP}`]); await wait(800); } catch {}
const packaged = process.env.SPARK_APP;
const electron = packaged
	? spawn(packaged, ['--remote-debugging-port=' + CDP, ...LOOPBACK, '--use-fake-device-for-media-stream'], { env, stdio: ['ignore', 'pipe', 'pipe'] })
	: spawn(path.join(shellDir, 'node_modules/.bin/electron'), ['.', '--remote-debugging-port=' + CDP, ...LOOPBACK, '--use-fake-device-for-media-stream'], { cwd: shellDir, env, stdio: ['ignore', 'pipe', 'pipe'] });
let said = '';
electron.stdout.on('data', (d) => (said += d));
electron.stderr.on('data', (d) => (said += d));

const TITLE = 'Since or for: the webinar';
let app, browser;
try {
	for (let i = 0; i < 60 && !app; i++) { await wait(500); try { app = await chromium.connectOverCDP('http://127.0.0.1:' + CDP); } catch {} }
	if (!app) throw new Error('Electron did not open its debugging port');
	const pages = () => app.contexts().flatMap((c) => c.pages());
	let main;
	for (let i = 0; i < 60 && !main; i++) { main = pages().find((p) => p.url().startsWith('app://spark')); if (!main) await wait(500); }
	check(Boolean(main), 'the main window is open');
	await main.waitForFunction(() => window.spark && window.spark.calls);
	const saved = await main.evaluate(([relay, key]) => spark.calls.configure({ relay, key }), [relay, key]);
	check(!saved.error, 'Spark Calls set up: the relay and its key (' + (saved.error || 'saved') + ')');
	const eng = JSON.parse(readFileSync(path.join(work, '_engine.json'), 'utf8'));
	const api = async (route) => (await fetch(`http://127.0.0.1:${eng.port}${route}`, { headers: { Authorization: 'Bearer ' + eng.token } })).json();
	const home = new URL(main.url());

	// --- 1. planned in Meet's New session sheet: Webinar, its name, Later (the day and time it offers), Plan it
	await main.goto(`app://spark/meet${home.search}`);
	await main.getByText('Webinar', { exact: true }).first().click();
	await main.getByRole('button', { name: 'Start the webinar' }).waitFor({ timeout: 8000 });
	check(await main.getByText(/^Record it/).isVisible() && await main.getByText(/^Ask attendees for their email/).isVisible(), "Webinar's extras fold out: recording and email");
	await main.getByText('Later', { exact: true }).first().click();
	await main.getByRole('button', { name: 'Plan it' }).waitFor({ timeout: 5000 });
	const [day, time] = await main.evaluate(() => [...document.querySelectorAll('select')].map((s) => s.value));
	check(/^\d{4}-\d\d-\d\d$/.test(day) && /^\d\d:\d\d$/.test(time), `Later offers a day and a time (${day} ${time})`);
	await main.getByLabel('Name', { exact: true }).first().fill(TITLE);
	await until(() => main.getByRole('button', { name: 'Plan it' }).isEnabled());
	await wait(800); // the sheet asks the shell whether Spark Calls is set up
	await main.getByRole('button', { name: 'Plan it' }).click();
	const planSaid = await main.getByText(/^(Planned|Not planned)/).first().textContent({ timeout: 30000 }).catch(() => '');
	check(/^Planned for .*\/w\/[\w-]{22}$/.test(planSaid), 'Plan it: ' + planSaid);
	let w = ((await api('/webinars')).webinars || []).find((x) => x.title === TITLE);
	check(w && w.starts && w.starts.startsWith(`${day}T${time}`) && w.link && !w.started, 'the engine has it, at that time, its link made, not started: ' + JSON.stringify(w && { starts: w.starts, link: Boolean(w.link) }));
	const row = main.locator('div').filter({ has: main.getByText(TITLE, { exact: true }) }).filter({ has: main.getByRole('button', { name: 'Start', exact: true }) }).last();
	check(await until(() => row.isVisible(), 8000), 'its row under Upcoming, with Start');
	check(/Webinar · .*\d\d:\d\d/.test(await row.textContent()), '... saying when: ' + (await row.textContent()).slice(0, 120));
	await shot(main, 'meet-planned');

	// --- 2. started from its row: the host's window opens; an attendee joins and chats; the host starts and ends it
	await row.getByRole('button', { name: 'Start', exact: true }).click();
	let host;
	for (let i = 0; i < 60 && !host; i++) { host = pages().find((p) => p.url().startsWith('app://call/webinar.html')); if (!host) await wait(250); }
	check(Boolean(host), "Start opened the webinar's window");
	await host.waitForFunction(() => window.wb && wb.id === 'host', null, { timeout: 20000 });
	check(await until(async () => (await api(`/webinars/${w.id}`)).started), '... and the engine knows it has started');
	check(await until(() => main.getByText(/^Live now · Webinar/).first().isVisible(), 8000), 'Meet lists it as Live now');
	browser = await chromium.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true, args: ['--autoplay-policy=no-user-gesture-required', ...LOOPBACK, '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'] });
	const ctx = await browser.newContext({ permissions: ['microphone', 'camera'], viewport: { width: 1280, height: 800 } });
	const ana = await ctx.newPage();
	await ana.goto(w.link + '#auto=1&name=Ana');
	await ana.waitForFunction(() => window.wb && wb.id, null, { timeout: 30000 });
	check(await until(() => host.evaluate(() => wb.n === 1)), 'Ana is watching (the host is not counted): ' + await host.textContent('#count'));
	await host.click('#startBtn');
	check(await until(() => host.evaluate(() => wb.rec && wb.rec.take)), 'the host starts it, recorded');
	await ana.fill('#chatText', 'Hello from Ana'); await ana.press('#chatText', 'Enter');
	await wait(3000);
	await host.evaluate(() => { window.confirm = () => true; });
	await host.click('#endBtn');
	check(await until(() => ana.isVisible('#ended')), 'ended: Ana sees it end');
	check(await until(async () => { w = await api(`/webinars/${w.id}`); return w.ended && w.pack; }, 90000), 'its pack is written: ' + JSON.stringify({ ended: w.ended, pack: w.pack, meeting: w.meeting, error: w.error }));

	// --- 3. its replay shared from Past, in the window; the link opens it
	await main.bringToFront();
	await main.getByText('Past', { exact: true }).first().click();
	const past = main.locator('div').filter({ has: main.getByText(TITLE, { exact: true }) }).filter({ has: main.getByRole('button', { name: 'Share the replay' }) }).last();
	check(await until(() => past.isVisible(), 10000), 'under Past, with Share the replay: ' + ((await past.textContent().catch(() => '')) || '').slice(0, 140));
	await past.getByRole('button', { name: 'Share the replay' }).click();
	const shareSaid = await main.getByText(/^(The replay is shared|Not shared)/).first().textContent({ timeout: 60000 }).catch(() => '');
	const link = (shareSaid.match(/https?:\/\/\S+/) || [])[0];
	check(/\/wr\/[\w-]{22}#k=/.test(link || ''), 'Share the replay: ' + shareSaid);
	await shot(main, 'meet-shared');
	const viewer = await ctx.newPage();
	await viewer.goto(link || 'about:blank');
	check(await until(() => viewer.evaluate(() => window.replayReady === true), 30000) && await until(() => viewer.evaluate(() => { const s = document.getElementById('scrub'); s.value = s.max; s.dispatchEvent(new Event('input')); return /Hello from Ana/.test(document.getElementById('chat').textContent); })), 'the link opens the replay in a browser, the chat in it');
	check(await until(() => main.getByText(/replay shared until/).first().isVisible(), 8000) && await main.getByRole('button', { name: 'Copy the replay link' }).first().isVisible(), 'the row says it is shared, and offers its link again');
	check(await main.getByText(/^The replay is shared/).first().isVisible(), '... and still shows what came of sharing, through the list re-reading');
	await shot(viewer, 'meet-replay');

	// --- 4. a lesson given in someone else's call (the lesson room, made as Claude's create_room makes it): under
	// Upcoming with Open my page; ended, its pack under Past: Share with the learner, Open the pack, Notes with Claude,
	// then Copy their link and Stop sharing (the redesign's last tools without a button). The window's own opens are
	// caught here: a drive never opens the Mac's browser or Claude Desktop.
	const post = async (route, body) => { const r = await fetch(`http://127.0.0.1:${eng.port}${route}`, { method: 'POST', headers: { Authorization: 'Bearer ' + eng.token, 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) }); return { status: r.status, body: await r.json() }; };
	const LESSON = 'Since or for, with Sam';
	const made = await post('/rooms', { title: LESSON, learner: 'Sam' });
	check(made.status === 201 && made.body.slug, 'a lesson room on Spark Calls\' relay: ' + JSON.stringify({ status: made.status, slug: made.body.slug, error: made.body.error }));
	const slug = made.body.slug;
	await main.evaluate(() => { window.__opened = []; window.open = (u) => { window.__opened.push(String(u)); return null; }; });
	await main.getByText('Upcoming', { exact: true }).first().click();
	const roomRow = main.locator('div').filter({ has: main.getByText(LESSON, { exact: true }) }).filter({ has: main.getByRole('button', { name: 'Open my page' }) }).last();
	check(await until(() => roomRow.isVisible(), 10000), 'under Upcoming: ' + ((await roomRow.textContent().catch(() => '')) || '').slice(0, 120));
	check(/Lesson in another call with Sam/.test(await roomRow.textContent()), '... named for what it is: a lesson in another call, with Sam');
	await roomRow.getByRole('button', { name: 'Open my page' }).click();
	check(await until(() => main.evaluate((s) => window.__opened.some((u) => u.includes('/rooms/' + s + '/trainer?token=')), slug)), 'Open my page opens the trainer\'s page (in the browser)');
	// the lesson, started and ended on the relay as the trainer's page does it (room/test/pack-relay.mjs): the relay
	// shares a pack only once it knows the lesson ended
	{
		const t = await api(`/rooms/${slug}/trainer.json`);
		const K = {}; new Function('window', readFileSync(path.resolve(import.meta.dirname, '../room/web/pack.js'), 'utf8'))(K);
		const learnerAuth = await K.SparkPack.learnerAuth(t.secret, t.room);
		const ws = new WebSocket(`${t.relay_ws}/ws/${t.room}`);
		await new Promise((ok, no) => { ws.onopen = ok; ws.onerror = () => no(new Error('the relay did not take the trainer\'s socket')); });
		const welcome = new Promise((ok) => { ws.onmessage = (e) => { if (String(e.data).includes('welcome')) ok(); }; });
		ws.send(JSON.stringify({ t: 'hello', role: 'trainer', room: t.room, auth: t.trainer_key, learnerAuth, name: 'Trainer' }));
		await welcome;
		ws.send(JSON.stringify({ t: 'close' }));
		await wait(500);
		try { ws.close(); } catch { /* closed by the relay */ }
	}
	const ended = await post(`/rooms/${slug}/end`, { meeting: null, audio: false });
	check(ended.status === 200, 'the lesson ends, its pack written (' + ended.status + (ended.body.error ? ': ' + ended.body.error : '') + ')');
	await main.getByText('Past', { exact: true }).first().click();
	const lessonRow = () => main.locator('div').filter({ has: main.getByText(LESSON, { exact: true }) }).filter({ has: main.getByRole('button', { name: 'Open the pack' }) }).last();
	check(await until(() => lessonRow().getByRole('button', { name: 'Share with Sam' }).isVisible(), 10000), 'under Past, its pack ready: Share with Sam, Open the pack, Notes with Claude: ' + ((await lessonRow().textContent().catch(() => '')) || '').slice(0, 160));
	check(await lessonRow().getByRole('button', { name: 'Notes with Claude' }).isVisible() && !(await lessonRow().getByRole('button', { name: 'Stop sharing' }).isVisible()), '... Notes with Claude there, Stop sharing not yet');
	await lessonRow().getByRole('button', { name: 'Open the pack' }).click();
	check(await until(() => main.evaluate((s) => window.__opened.some((u) => new RegExp('/rooms/' + s + '/p/[^/]+/replay\\.html$').test(u)), slug)), 'Open the pack opens its replay on this Mac');
	const opened = await main.evaluate(() => window.__opened.at(-1));
	const replay = await fetch(opened);
	check(replay.ok && /<html/i.test(await replay.text()), '... and the engine serves it (' + replay.status + ')');
	await lessonRow().getByRole('button', { name: 'Share with Sam' }).click();
	const lessonSaid = await main.getByText(/^(Shared with Sam|Not shared)/).first().textContent({ timeout: 60000 }).catch(() => '');
	check(/^Shared with Sam until .*\/r\/[\w-]+#k=/.test(lessonSaid), 'Share with Sam: ' + lessonSaid);
	const share = await api(`/rooms/${slug}/share`);
	check(Boolean(share.shared), 'the engine says it is shared, until ' + (share.shared && new Date(share.shared.expires).toISOString().slice(0, 10)));
	check(await until(() => lessonRow().getByRole('button', { name: 'Copy their link' }).isVisible(), 8000) && await lessonRow().getByRole('button', { name: 'Stop sharing' }).isVisible() && /shared with Sam until/.test(await lessonRow().textContent()), 'the row: shared with Sam until…, Copy their link, Stop sharing');
	await shot(main, 'meet-lesson-shared');
	await lessonRow().getByRole('button', { name: 'Stop sharing' }).click();
	const stopSaid = await main.getByText(/^(No longer shared|Still shared)/).first().textContent({ timeout: 30000 }).catch(() => '');
	check(/^No longer shared/.test(stopSaid) && !(await api(`/rooms/${slug}/share`)).shared, 'Stop sharing: ' + stopSaid);
	check(await until(() => lessonRow().getByRole('button', { name: 'Share with Sam' }).isVisible(), 8000), '... and the row offers Share with Sam again');
} catch (err) {
	check(false, err.message);
} finally {
	await browser?.close();
	electron.kill('SIGTERM');
	for (let i = 0; i < 60 && electron.exitCode === null && electron.signalCode === null; i++) await wait(500);
	try { execFileSync('pkill', ['-9', '-f', `remote-debugging-port=${CDP}`]); } catch {}
	if (fails.length) console.log('--- the shell said:\n' + said.slice(-3000));
	console.log(fails.length ? `${fails.length} failed` : 'all passed');
	process.exit(fails.length ? 1 : 0);
}
