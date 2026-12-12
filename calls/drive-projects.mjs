// The todo list's projects in Spark: Settings signs in to the todo list, the Meeting page and
// Meet's New session pick a project from its list, and the meeting is filed under that project's id. The todo list is a
// stand-in here (its Parse-style wire), so nothing reaches the real one.
//
//   node calls/drive-projects.mjs <scratch-dir> [--shots <dir>]   Electron from this checkout
//   SPARK_APP=<…/Spark.app/Contents/MacOS/Spark> node calls/drive-projects.mjs <scratch-dir>
import { mkdirSync, readFileSync, existsSync, rmSync } from 'node:fs';
import { spawn, execFileSync } from 'node:child_process';
import http from 'node:http';
import path from 'node:path';

import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');
const arg = (name, dflt) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : dflt);
const scratch = path.resolve(process.argv.slice(2).find((a, i, all) => !a.startsWith('--') && all[i - 1] !== '--shots') || 'drive-projects-out');
const shots = arg('--shots', '');
if (shots) mkdirSync(shots, { recursive: true });
const CDP = Number(process.env.SPARK_CDP_PORT) || 9341;
const shellDir = path.resolve(import.meta.dirname, '../shell');
const work = path.join(scratch, 'work'), exported = path.join(scratch, 'export'), userData = path.join(scratch, 'user-data'), media = path.join(scratch, 'media');
for (const d of [work, exported, userData, media]) { rmSync(d, { recursive: true, force: true }); mkdirSync(d, { recursive: true }); }
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const fails = [];
const check = (ok, what) => { console.log((ok ? 'ok   ' : 'FAIL ') + what); if (!ok) fails.push(what); };
const shot = async (p, name) => { if (!shots) return; await wait(500); await p.screenshot({ path: path.join(shots, name + '.png') }).catch(() => {}); };
async function until(fn, ms = 15000) { const end = Date.now() + ms; while (Date.now() < end) { if (await fn().catch(() => false)) return true; await wait(300); } return false; }

// --- the stand-in todo list: Sam's three projects, one of them quiet
const PROJECTS = [
	{ objectId: 'p1', name: 'Orchard Lane', kind: 'earning', position: 2, rate: 90 },
	{ objectId: 'p2', name: 'Tide', kind: 'dormant', position: 1 },
	{ objectId: 'p3', name: 'Kestrel', kind: 'building', position: 3 }
];
const seen = [];
const todo = http.createServer((req, res) => {
	let body = '';
	req.on('data', (d) => (body += d));
	req.on('end', () => {
		const json = (code, data) => { res.writeHead(code, { 'content-type': 'application/json' }); res.end(JSON.stringify(data)); };
		const b = body ? JSON.parse(body) : {};
		seen.push({ method: req.method, url: req.url, app: req.headers['x-parse-application-id'], token: req.headers['x-parse-session-token'] || '', body: b });
		if (req.method !== 'POST') return json(403, { code: 119, error: 'not here' });
		if (req.url === '/login') return b.username === 'sam@example.com' && b.password === 'right'
			? json(200, { objectId: 'u1', username: b.username, sessionToken: 'tok-1' })
			: json(404, { code: 101, error: 'Invalid username/password.' });
		if (req.headers['x-parse-session-token'] !== 'tok-1') return json(400, { code: 209, error: 'Invalid session token' });
		if (req.url === '/logout') return json(200, {});
		if (req.url === '/classes/Project' && b._method === 'GET') return json(200, { results: PROJECTS });
		json(404, { error: 'no ' + req.url });
	});
});
await new Promise((r) => todo.listen(0, '127.0.0.1', r));
const TODO = 'http://127.0.0.1:' + todo.address().port;

// a meeting to file: a few seconds of a voice, imported without transcribing it
const audio = path.join(media, 'point.m4a');
execFileSync('say', ['-v', 'Daniel', '-o', path.join(media, 'point.aiff'), 'A quick word on the orchard.']);
execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-i', path.join(media, 'point.aiff'), '-c:a', 'aac', audio]);

const env = { ...process.env, SPARK_WORK: work, SPARK_EXPORT: exported, SPARK_USER_DATA: userData, SPARK_TODO_URL: TODO };
delete env.ELECTRON_RUN_AS_NODE;
try { execFileSync('pkill', ['-9', '-f', `remote-debugging-port=${CDP}`]); await wait(800); } catch {}
const packaged = process.env.SPARK_APP;
const electron = packaged
	? spawn(packaged, ['--remote-debugging-port=' + CDP, '--mute-audio'], { env, stdio: ['ignore', 'pipe', 'pipe'] })
	: spawn(path.join(shellDir, 'node_modules/.bin/electron'), ['.', '--remote-debugging-port=' + CDP, '--mute-audio'], { cwd: shellDir, env, stdio: ['ignore', 'pipe', 'pipe'] });
let said = '';
electron.stdout.on('data', (d) => (said += d));
electron.stderr.on('data', (d) => (said += d));

let app;
try {
	for (let i = 0; i < 60 && !app; i++) { await wait(500); try { app = await chromium.connectOverCDP('http://127.0.0.1:' + CDP); } catch {} }
	if (!app) throw new Error('Electron did not open its debugging port');
	const pages = () => app.contexts().flatMap((c) => c.pages());
	let main;
	for (let i = 0; i < 60 && !main; i++) { main = pages().find((p) => p.url().startsWith('app://spark')); if (!main) await wait(500); }
	check(Boolean(main), 'the main window is open');
	await main.waitForFunction(() => window.spark);
	main.on('console', (m) => { if (m.type() === 'error' && !/404|Not Found/.test(m.text())) console.log('page: ' + m.text()); });
	for (let i = 0; i < 40 && !existsSync(path.join(work, '_engine.json')); i++) await wait(250);
	const eng = JSON.parse(readFileSync(path.join(work, '_engine.json'), 'utf8'));
	const api = async (route, body) => (await fetch(`http://127.0.0.1:${eng.port}${route}`, body
		? { method: 'POST', headers: { Authorization: 'Bearer ' + eng.token, 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
		: { headers: { Authorization: 'Bearer ' + eng.token } })).json();
	check(!(await api('/settings', { studios: ['meet', 'make'] })).error, 'settings: Meet and Make on');
	const home = new URL(main.url());
	const route = (r) => main.goto(`app://spark/${r}${home.search}`);
	const text = () => main.evaluate(() => document.body.innerText);

	// --- 1. before a sign-in: Settings says so, and the bridge answers signed out
	await route('settings');
	check(await until(async () => /Not signed in: meetings and calls take a project name you type/.test(await text())), 'Settings, Projects: not signed in yet');
	check((await main.evaluate(() => window.spark.projects.list())).signedIn === false, 'the list before a sign-in: signed out, nothing asked of the todo list');
	check(!seen.length, 'nothing reached the todo list before a sign-in');

	// --- 2. a wrong password, then the right one
	const email = main.getByLabel('Todo list email'), password = main.getByLabel('Password', { exact: true });
	await email.fill('sam@example.com');
	await password.fill('wrong');
	await main.getByRole('button', { name: 'Sign in', exact: true }).click();
	check(await until(async () => /Not signed in: the todo list did not know that email and password/.test(await text())), 'a wrong password: said in plain words');
	await password.fill('right');
	await main.getByRole('button', { name: 'Sign in', exact: true }).click();
	check(await until(async () => /Signed in to 127\.0\.0\.1:\d+ as sam@example\.com\. 3 projects to pick from\./.test(await text())), 'signed in: the address, who, and 3 projects');
	await main.getByText('Projects', { exact: true }).first().scrollIntoViewIfNeeded().catch(() => {});
	await shot(main, '1-settings-signed-in');
	check(await main.getByRole('button', { name: 'Sign out', exact: true }).isVisible(), 'Sign out shows, the form does not');
	check(!(await email.isVisible().catch(() => false)), 'the email field is gone once signed in');
	const login = seen.find((s) => s.url === '/login' && s.body.password === 'right');
	check(login && login.app === 'todo-list' && login.body._method === 'GET', "the sign-in speaks the todo list's wire (its app id, _method GET)");
	check(seen.filter((s) => s.url !== '/login').every((s) => s.token === 'tok-1') && seen.every((s) => s.method === 'POST'), 'every read carries the session, and nothing but POST is sent (never a write)');
	const kept = JSON.parse(readFileSync(path.join(userData, 'todo.json'), 'utf8'));
	check(kept.username === 'sam@example.com' && kept.secret && !JSON.stringify(kept).includes('tok-1'), 'the session is kept encrypted, never in the clear');
	const cache = JSON.parse(readFileSync(path.join(work, '_projects.json'), 'utf8'));
	check(JSON.stringify(cache.projects) === JSON.stringify([{ id: 'p1', name: 'Orchard Lane', kind: 'earning' }, { id: 'p3', name: 'Kestrel', kind: 'building' }, { id: 'p2', name: 'Tide', kind: 'dormant' }]),
		"the engine's copy: ids, names and kinds only, in the list's order, the quiet one last");

	// --- 3. a meeting's project picked from the list
	const made = await api('/meetings/import', { path: audio, title: 'A word on the orchard', transcribe: false });
	check(made.slug, 'a meeting to file: ' + made.slug);
	await route('meeting/' + made.slug);
	const pick = main.locator('select').filter({ has: main.locator('option', { hasText: 'Orchard Lane' }) }).first();
	check(await until(() => pick.isVisible()), 'the Meeting page: a dropdown of the todo list\'s projects');
	// the Dropdown's own empty first option is its placeholder: it must not be one a person can choose
	const options = await pick.evaluate((el) => [...el.options].map((o) => ({ text: o.text, open: !o.hidden && !o.disabled })));
	const choosable = options.filter((o) => o.open).map((o) => o.text);
	check(JSON.stringify(choosable) === JSON.stringify(['No project', 'Orchard Lane', 'Kestrel', 'Tide (quiet)']), 'its choices: ' + choosable.join(', ') + (options.length > choosable.length ? ' (and ' + (options.length - choosable.length) + ' placeholder, not choosable)' : ''));
	await pick.selectOption({ label: 'Kestrel' });
	check(await until(async () => JSON.stringify((await api('/meetings/' + made.slug)).project) === JSON.stringify({ name: 'Kestrel', id: 'p3' })), 'picked: the meeting is filed under Kestrel, with its id');
	check(await until(async () => /Saved: filed under Kestrel\./.test(await text())), 'the page says where it is filed');
	await shot(main, '2-meeting-filed');
	await pick.selectOption({ label: 'No project' });
	check(await until(async () => (await api('/meetings/' + made.slug)).project == null), 'No project takes it off');

	// --- 4. a project set by a name the list does not have is kept, and shown as such
	await api('/meetings/' + made.slug + '/about', { project: 'Old name' });
	await route('meeting/' + made.slug);
	check(await until(async () => (await pick.locator('option').allInnerTexts()).includes('Old name (not in your todo list)')), 'a name the list does not have stays, said as such');
	// and a name Claude gives takes the list's id
	const viaClaude = await api('/meetings/' + made.slug + '/about', { project: 'orchard lane' });
	check(JSON.stringify(viaClaude.project) === JSON.stringify({ name: 'Orchard Lane', id: 'p1' }), "a name given as Claude would (update_meeting): the list's name and id");

	// --- 5. Meet, New session: a call's project is the same picker
	await route('meet');
	const newPick = main.locator('select').filter({ has: main.locator('option', { hasText: 'Kestrel' }) }).first();
	check(await until(() => newPick.isVisible()), "New session (a call, now): the todo list's projects to pick from");
	check(await main.getByText('Project (optional)', { exact: true }).isVisible(), 'its label says it is optional');
	await shot(main, '3-new-session');

	// --- 6. sign out: the form again, the engine's copy gone
	await route('settings');
	await main.getByRole('button', { name: 'Sign out', exact: true }).click();
	check(await until(async () => /Not signed in/.test(await text())), 'signed out: Settings says so');
	check(!existsSync(path.join(userData, 'todo.json')) && !existsSync(path.join(work, '_projects.json')), 'the session and the engine\'s copy are gone');
	check(seen.some((s) => s.url === '/logout' && s.token === 'tok-1'), 'the todo list was told (logout)');
	await route('meeting/' + made.slug);
	check(await until(async () => main.getByPlaceholder('Which project is this for?').isVisible()), 'signed out, the Meeting page has the field to type a name again');
} catch (err) {
	check(false, 'the drive ran to the end: ' + (err.stack || err.message || err));
} finally {
	await app?.close().catch(() => {});
	electron.kill();
	todo.close();
	await wait(500);
}
if (fails.length) console.log('\n' + said.split('\n').slice(-30).join('\n'));
console.log(fails.length ? `${fails.length} failed` : 'all passed');
process.exit(fails.length ? 1 : 0);
