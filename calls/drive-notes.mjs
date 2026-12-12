// Notes as a meeting: a call that was not recorded, written down or dictated in the Library's
// New note, saved as meeting notes, then read by the local model and exported as a meeting package with no sound.
// The microphone is Chromium's fake one, playing a sentence `say` spoke, so dictation goes through Whisper for real.
//
//   node calls/drive-notes.mjs <scratch-dir> [--shots <dir>] [--no-model]   Electron from this checkout
//   SPARK_APP=<…/Spark.app/Contents/MacOS/Spark> node calls/drive-notes.mjs <scratch-dir>
// --no-model skips the proposals (they need Ollama and a few minutes).
import { mkdirSync, readFileSync, existsSync, rmSync, readdirSync } from 'node:fs';
import { spawn, execFileSync } from 'node:child_process';
import path from 'node:path';

import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');
const arg = (name, dflt) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : dflt);
const scratch = path.resolve(process.argv.slice(2).find((a, i, all) => !a.startsWith('--') && all[i - 1] !== '--shots') || 'drive-notes-out');
const shots = arg('--shots', '');
const noModel = process.argv.includes('--no-model');
if (shots) mkdirSync(shots, { recursive: true });
const CDP = Number(process.env.SPARK_CDP_PORT) || 9342;
const shellDir = path.resolve(import.meta.dirname, '../shell');
const work = path.join(scratch, 'work'), exported = path.join(scratch, 'export'), userData = path.join(scratch, 'user-data'), media = path.join(scratch, 'media');
for (const d of [work, exported, userData, media]) { rmSync(d, { recursive: true, force: true }); mkdirSync(d, { recursive: true }); }
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const fails = [];
const check = (ok, what) => { console.log((ok ? 'ok   ' : 'FAIL ') + what); if (!ok) fails.push(what); };
const shot = async (p, name) => { if (!shots) return; await wait(500); await p.screenshot({ path: path.join(shots, name + '.png') }).catch(() => {}); };
async function until(fn, ms = 15000) { const end = Date.now() + ms; while (Date.now() < end) { if (await fn().catch(() => false)) return true; await wait(300); } return false; }

// what the fake microphone says: a sentence, then silence (Chromium loops the file)
const spoken = path.join(media, 'spoken.wav');
execFileSync('say', ['-v', 'Daniel', '-o', path.join(media, 'spoken.aiff'), 'Alex will send the revised quote to Sam by Friday.']);
execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-i', path.join(media, 'spoken.aiff'), '-af', 'apad=pad_dur=6', '-ar', '48000', '-ac', '1', spoken]);

const env = { ...process.env, SPARK_WORK: work, SPARK_EXPORT: exported, SPARK_USER_DATA: userData };
delete env.ELECTRON_RUN_AS_NODE;
try { execFileSync('pkill', ['-9', '-f', `remote-debugging-port=${CDP}`]); await wait(800); } catch {}
// --no-sandbox: the fake microphone cannot read its file from inside the sandbox (only this drive runs so)
const FAKE = ['--no-sandbox', '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--use-file-for-fake-audio-capture=' + spoken];
const packaged = process.env.SPARK_APP;
const electron = packaged
	? spawn(packaged, ['--remote-debugging-port=' + CDP, '--mute-audio', ...FAKE], { env, stdio: ['ignore', 'pipe', 'pipe'] })
	: spawn(path.join(shellDir, 'node_modules/.bin/electron'), ['.', '--remote-debugging-port=' + CDP, '--mute-audio', ...FAKE], { cwd: shellDir, env, stdio: ['ignore', 'pipe', 'pipe'] });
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
	check(!(await api('/settings', { studios: ['meet', 'make'], meeting_language: 'en', team: ['Sam'] })).error, 'settings: Meet and Make on, meetings in English, Sam on the team');
	const home = new URL(main.url());
	const route = (r) => main.goto(`app://spark/${r}${home.search}`);
	const text = () => main.evaluate(() => document.body.innerText);

	// --- 1. the Library's New note: typed, then dictated
	await route('library');
	const newNote = main.getByRole('button', { name: 'New note', exact: true });
	check(await until(() => newNote.isVisible()), 'the Library: New note');
	await newNote.click();
	const title = main.getByPlaceholder('Title (or its first line is used)');
	const body = main.locator('textarea').first();
	await title.fill('Call with Alex about the quote');
	await body.fill('- Alex wants the quote split into two phases.\n- We agreed to start phase one in January.');
	await shot(main, '0-new-note');
	// found by its text: its icon's glyph is part of its accessible name (an OpenNoodl finding: the icon is not aria-hidden)
	const button = (t) => main.locator('button').filter({ hasText: new RegExp('^' + t + '$') });
	const dictate = button('Dictate');
	check(await dictate.isVisible() && await main.getByRole('button', { name: 'Save as meeting notes', exact: true }).isVisible(), 'beside Save: Dictate and Save as meeting notes');
	await dictate.click();
	check(await until(async () => /Listening/.test(await text()), 5000), 'Dictate: listening, the button now stops it');
	await shot(main, '1-listening');
	await wait(5000);
	await button('Stop and add the words').click();
	check(await until(async () => /Added: \d+ s dictated/.test(await text()), 120000), 'stopped: Whisper wrote it down on this Mac');
	const written = await body.inputValue();
	check(/agreed to start phase one in January\.\n\n/.test(written), 'what was typed is kept, the dictation added after it');
	check(/quote/i.test(written.split('\n\n').pop()) && /friday/i.test(written), 'the words dictated: ' + JSON.stringify(written.split('\n\n').pop()));
	check(!existsSync(path.join(work, '_dictation')) || readdirSync(path.join(work, '_dictation')).length === 0, 'no sound kept from the dictation');
	await shot(main, '2-dictated');

	// --- 2. saved as meeting notes: its page
	await main.getByRole('button', { name: 'Save as meeting notes', exact: true }).click();
	check(await until(async () => /\/meeting\//.test(main.url())), 'saved: the notes\' own page opens');
	const slug = decodeURIComponent(new URL(main.url()).pathname.split('/').pop());
	const m = await api('/meetings/' + slug);
	check(m.mode === 'notes' && m.stage === 'named', 'a meeting with mode notes, ready for proposals (' + m.stage + ')');
	check(m.meeting.made_by && /typed and dictated/.test(m.meeting.made_by.notes), 'how it was made: ' + JSON.stringify(m.meeting.made_by));
	check(await until(async () => /Notes, dictated · English/.test(await text())), 'the page says what it is: notes, dictated, in English');
	check(await until(async () => /Notes of a meeting that was not recorded/.test(await text())), 'its status: not recorded, make the proposals');
	await main.getByText('Transcript', { exact: false }).first().click().catch(() => {});
	check(await until(async () => /Alex wants the quote split into two phases/.test(await text())), 'its lines: the note, a list item a line');
	check(await until(async () => /Sam/.test(await text())), 'written by Sam, the team\'s first name');
	const plays = await main.locator('button').filter({ hasText: /^\d+:\d\d$/ }).count();
	check(plays === 0, 'no play buttons: there is no sound (' + plays + ')');
	await shot(main, '3-notes-page');

	// --- 3. in the Library, under Meetings
	const lib = await api('/library?kind=meeting');
	check((lib.items || []).some((i) => i.id === slug && /^Notes of a meeting, dictated$/.test(i.source)), 'the Library lists it under Meetings: "Notes of a meeting, dictated"');
	const found = await api('/library/search?q=phase+January');
	check((found.hits || []).some((h) => h.id === slug && h.clock == null), 'search finds it, with no time to point at');

	// --- 4. the proposals, by the local model, then the package
	const p = (await api('/meetings/status')).proposer || {};
	if (noModel || !p.ready) {
		console.log('skip the proposals: ' + (noModel ? '--no-model' : p.why));
	} else {
		await main.getByText(/^Proposals/).first().click();
		await main.getByRole('button', { name: 'Make proposals', exact: true }).click();
		check(await until(async () => (await api('/meetings/' + slug)).stage === 'proposed', 600000), 'the local model read the notes: proposals to review');
		const pr = await api('/meetings/' + slug + '/proposals');
		check((pr.items || []).length > 0 && pr.items.every((i) => i.cites.every((c) => c.at == null && /^L\d+$/.test(c.line))), (pr.items || []).length + ' proposals, each citing a line, none a time');
		check((pr.items || []).some((i) => /phase|quote|friday/i.test(i.text)), 'they are about the notes: ' + JSON.stringify((pr.items || []).map((i) => i.kind + ': ' + i.text)));
		check(await until(async () => /from line \d/.test(await text())), 'a proposal says which line it comes from');
		check(await main.locator('button').filter({ hasText: /^\d+:\d\d/ }).count() === 0, 'and has nothing to play');
		await shot(main, '4-proposals');
		await api('/meetings/' + slug + '/proposals', { ops: pr.items.map((i) => ({ op: 'validate', item: i.id })) });
		const x = await api('/meetings/' + slug + '/export', {});
		check(!x.error, 'exported' + (x.error ? ': ' + x.error : ''));
		const folder = x.folder;
		if (folder) {
			const files = readdirSync(folder);
			check(files.includes('notes.md') && !files.includes('audio'), 'the package: notes.md, no audio folder (' + files.join(', ') + ')');
			const pkg = JSON.parse(readFileSync(path.join(folder, 'meeting.json'), 'utf8'));
			check(pkg.mode === 'notes' && Array.isArray(pkg.tracks) && pkg.tracks.length === 0, 'its meeting.json: mode notes, no tracks');
			check(readFileSync(path.join(folder, 'notes.md'), 'utf8').trim() === written.trim(), 'notes.md is the note as written');
		}
	}
} catch (err) {
	check(false, 'the drive ran to the end: ' + (err.stack || err.message || err));
} finally {
	await app?.close().catch(() => {});
	electron.kill();
	await wait(500);
}
if (fails.length) console.log('\n' + said.split('\n').slice(-30).join('\n'));
console.log(fails.length ? `${fails.length} failed` : 'all passed');
process.exit(fails.length ? 1 : 0);
