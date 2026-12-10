// The Make studio's gate (the redesign's phase 4): an OBS file to an uploadable video, cover and Short from Spark's
// window, without asking Claude. A recording is dropped on Make, the project's page makes a draft, Review approves it
// (which makes the final), "Make from this" makes the captions, a Short and the covers, and Export puts them in the
// export folder. No relay needed: this is the Make studio alone.
//
//   node calls/drive-make.mjs <scratch-dir> [--shots <dir>]
//
// The sample is made here: a 30 s screen (ffmpeg's test pattern) with a voice (macOS `say`), transcribed by whisper
// (the base model, found by engine/whisper.py). Silent: Spark runs with --mute-audio.
import { mkdirSync, readFileSync, existsSync, rmSync, readdirSync } from 'node:fs';
import { spawn, execFileSync } from 'node:child_process';
import path from 'node:path';

import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');
const arg = (name, dflt) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : dflt);
const scratch = path.resolve(process.argv.slice(2).find((a, i, all) => !a.startsWith('--') && all[i - 1] !== '--shots') || 'drive-make-out');
const shots = arg('--shots', '');
const CDP = Number(process.env.SPARK_CDP_PORT) || 9337;
const shellDir = path.resolve(import.meta.dirname, '../shell');
const work = path.join(scratch, 'work'), exported = path.join(scratch, 'export'), userData = path.join(scratch, 'user-data'), media = path.join(scratch, 'media');
for (const d of [work, exported, userData, media]) { rmSync(d, { recursive: true, force: true }); mkdirSync(d, { recursive: true }); }
if (shots) mkdirSync(shots, { recursive: true });
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const fails = [];
const check = (ok, what) => { console.log((ok ? 'ok   ' : 'FAIL ') + what); if (!ok) fails.push(what); };
async function until(fn, ms = 20000) { const end = Date.now() + ms; while (Date.now() < end) { if (await fn().catch(() => false)) return true; await wait(400); } return false; }
const shot = async (p, name) => { if (!shots) return; await wait(500); await p.screenshot({ path: path.join(shots, name + '.png') }).catch(() => {}); };

// --- the sample: what OBS would leave, a screen with a voice over it
const SLUG = 'since-or-for';
const video = path.join(media, SLUG + '.mkv');
const words = 'Hello and welcome. Today we look at since and for. We use since with a point in time, like since Monday. '
	+ 'We use for with a length of time, like for three days. So, I have lived here since twenty twenty, and I have lived here for six years. '
	+ 'Try it yourself with your own sentences. Thanks for watching, and see you next time.';
execFileSync('say', ['-v', 'Daniel', '-o', path.join(media, 'speech.aiff'), words]);
execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=1920x1080:rate=30', '-i', path.join(media, 'speech.aiff'),
	'-vf', "drawtext=text='Since or for':fontsize=120:fontcolor=white:x=(w-text_w)/2:y=h/3:box=1:boxcolor=black@0.6", '-t', '30',
	'-c:v', 'libx264', '-preset', 'veryfast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-af', 'apad', '-shortest', video]);
check(existsSync(video), 'the sample recording is made: ' + path.basename(video));

const env = { ...process.env, SPARK_WORK: work, SPARK_EXPORT: exported, SPARK_USER_DATA: userData };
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
	// what the page logs as an error, but a 404 (a project's metadata before any is written is one, and expected)
	main.on('console', (m) => { if (m.type() === 'error' && !/404|Not Found/.test(m.text())) console.log('page: ' + m.text()); });
	for (let i = 0; i < 40 && !existsSync(path.join(work, '_engine.json')); i++) await wait(250);
	const eng = JSON.parse(readFileSync(path.join(work, '_engine.json'), 'utf8'));
	const api = async (route, body) => (await fetch(`http://127.0.0.1:${eng.port}${route}`, body
		? { method: 'POST', headers: { Authorization: 'Bearer ' + eng.token, 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
		: { headers: { Authorization: 'Bearer ' + eng.token } })).json();
	// the creator's settings: the Make studio on, whisper on this Mac (no minutes spent)
	const set = await api('/settings', { studios: ['make'], transcriber: 'whisper', whisper_model: 'base' });
	check(!set.error, 'settings: the Make studio, whisper here (' + (set.error || 'saved') + ')');
	const home = new URL(main.url());
	const route = (r) => main.goto(`app://spark/${r}${home.search}`);
	const project = () => api('/projects/' + SLUG);

	// --- 1. dropped on Make: the drop zone takes the file as the creator's drop would (a File with its path on disk)
	await route('projects');
	const zone = main.getByText('Drop an OBS recording here', { exact: true });
	await zone.waitFor({ timeout: 15000 });
	await main.evaluate(() => { const i = document.createElement('input'); i.type = 'file'; i.id = 'drive-file'; i.hidden = true; document.body.append(i); });
	// over the DevTools protocol with its path, as shell/main.cjs's droppedPath does: Playwright's setInputFiles sends
	// the bytes to a browser it reached over CDP, and such a File has no path for the shell to give the engine
	const cdp = await main.context().newCDPSession(main);
	const { root } = await cdp.send('DOM.getDocument');
	const { nodeId } = await cdp.send('DOM.querySelector', { nodeId: root.nodeId, selector: '#drive-file' });
	await cdp.send('DOM.setFileInputFiles', { nodeId, files: [video] });
	const dropped = await zone.evaluate((el) => {
		const file = document.getElementById('drive-file').files[0];
		const dt = new DataTransfer(); dt.items.add(file);
		// the zone is the dashed box around its title: the Group with Accept File Drops
		let box = el;
		while (box && getComputedStyle(box).borderTopStyle !== 'dashed') box = box.parentElement;
		if (!box) return 'no dashed box above the title';
		for (const type of ['dragenter', 'dragover', 'drop']) box.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt }));
		return file.name + ' (' + file.size + ' bytes), types ' + [...dt.types].join(',');
	});
	console.log('info dropped: ' + dropped);
	const dropSaid = await main.getByText(/^Importing /).first().textContent({ timeout: 10000 }).catch(() => '');
	check(/^Importing since-or-for\.mkv/.test(dropSaid), 'dropped on Make: ' + (dropSaid || 'nothing said'));
	let p;
	check(await until(async () => { p = await project(); return p.stages && p.stages.edit; }, 180000), 'imported and transcribed here, the first cut written: ' + JSON.stringify(p && p.stages));
	await shot(main, 'make-imported');

	// --- 2. the project's page: its step rail, and a draft from its button
	await route('project/' + SLUG);
	for (const step of ['Imported', 'Cut', 'Review', 'Extras', 'Publish']) await main.getByText(step, { exact: true }).first().waitFor({ timeout: 10000 });
	check(true, 'the step rail: Imported, Cut, Review, Extras, Publish');
	await main.getByRole('button', { name: 'Make a draft' }).click();
	check(await until(async () => { p = await project(); return p.stages.draft; }, 180000), 'Make a draft: draft.mp4 made');

	// --- 3. Review: Approve makes the final
	await route('project/' + SLUG);
	await main.getByRole('button', { name: 'Review the draft' }).click();
	await main.getByRole('button', { name: 'Approve this draft' }).waitFor({ timeout: 15000 });
	await main.getByText('Approve', { exact: false }).first().waitFor();
	await shot(main, 'make-review');
	await main.getByRole('button', { name: 'Approve this draft' }).click();
	const approved = await main.getByText(/^Approved/).first().textContent({ timeout: 10000 }).catch(() => '');
	check(/^Approved · (making the final|the final is being made)/.test(approved), 'Approve: ' + approved);
	check(await until(async () => { p = await project(); return p.stages.final; }, 240000), 'the final is made: ' + SLUG + '.mp4');

	// --- 4. Make from this: captions, a Short, the covers
	await route('project/' + SLUG);
	await main.getByText('Make from this', { exact: true }).first().click();
	await main.getByRole('button', { name: /^Make the captions|^Make them again/ }).click();
	check(await until(() => main.getByText(/^The captions are made/).first().isVisible(), 15000), 'Make the captions: SRT and VTT');
	await main.getByRole('button', { name: 'Make a Short', exact: true }).click();
	await main.locator("input[placeholder='0:00']").fill('0:02');
	await main.locator("input[placeholder='0:30']").fill('0:25');
	await main.getByRole('button', { name: 'Make this Short' }).click();
	check(await until(() => main.getByText(/^The Short is being made/).first().isVisible(), 15000), 'Make this Short: asked');
	check(await until(async () => { p = await project(); return (p.files || []).some((f) => /^short-.+-2-25\.mp4$/.test(f)); }, 240000), 'the Short is made: ' + ((p.files || []).find((f) => /^short-.+\.mp4$/.test(f)) || 'none'));
	await main.getByRole('button', { name: 'Compose the covers' }).click();
	await main.getByRole('button', { name: 'Draw them' }).waitFor({ timeout: 20000 });
	await shot(main, 'make-covers');
	await main.getByRole('button', { name: 'Draw them' }).click();
	check(await until(async () => { p = await project(); return (p.files || []).some((f) => /^cover-1\.(png|jpg)$/.test(f)); }, 180000), 'Draw them: the cover is drawn');
	check(await until(() => main.getByText(/drawn, for YouTube/).first().isVisible(), 10000), "the Covers row says so");
	await shot(main, 'make-extras');

	// --- 5. Export: the files to upload, in the export folder
	await main.getByRole('button', { name: 'Export to folder' }).click();
	const exportSaid = await main.getByText(/^(Exported|Not exported)/).first().textContent({ timeout: 60000 }).catch(() => '');
	check(/^Exported/.test(exportSaid), 'Export to folder: ' + exportSaid);
	const out = path.join(exported, SLUG);
	const there = existsSync(out) ? readdirSync(out, { recursive: true }).map(String) : [];
	check(there.includes(SLUG + '.mp4'), 'the export folder has the final video');
	check(there.some((f) => /cover-1\.(png|jpg)$/.test(f)), '... a cover');
	check(there.some((f) => /short-.+\.mp4$/.test(f)), '... the Short');
	check(there.some((f) => f.endsWith('.srt')), '... and the captions: ' + there.join(', '));
	check(await until(() => main.getByText(/^Exported to /).first().isVisible(), 10000), 'the step rail says where it went');
	await shot(main, 'make-exported');
} catch (err) {
	check(false, err.message);
} finally {
	electron.kill('SIGTERM');
	for (let i = 0; i < 60 && electron.exitCode === null && electron.signalCode === null; i++) await wait(500);
	try { execFileSync('pkill', ['-9', '-f', `remote-debugging-port=${CDP}`]); } catch {}
	if (fails.length) console.log('--- the shell said:\n' + said.slice(-3000));
	console.log(fails.length ? `${fails.length} failed` : 'all passed');
	process.exit(fails.length ? 1 : 0);
}
