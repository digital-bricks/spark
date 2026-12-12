// The MCP server end to end: a real engine (python3 -m engine serve), a 6 s recording made by ffmpeg, and a
// transcript written by hand so no Gemini call is made. Needs python3 and ffmpeg.

import { spawn, execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync, mkdirSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';

import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js';
import { ToolListChangedNotificationSchema } from '@modelcontextprotocol/sdk/types.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(HERE, '..', '..');
const work = mkdtempSync(path.join(os.tmpdir(), 'spark-mcp-'));
const video = path.join(work, 'rec.mp4');
const ui = mkdtempSync(path.join(os.tmpdir(), 'spark-ui-')); // a deploy of ui/, as the window's is shaped
const packs = `${work}-export-root`; // where a lesson's pack goes: never the creator's own folder
let engine, client;

/** A tool's result: its JSON, or its image, or its error. */
async function use(name, args = {}) {
	const r = await client.callTool({ name, arguments: args });
	const c = r.content[0];
	if (r.isError) return { error: c.text };
	return c.type === 'image' ? c : JSON.parse(c.text);
}

before(async () => {
	// The screen and the camera side by side; a tone each even second, so there are words and pauses.
	execFileSync('ffmpeg', ['-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=640x180:r=30:d=6',
		'-f', 'lavfi', '-i', 'aevalsrc=0.5*sin(2*PI*440*t)*lt(mod(t\\,2)\\,1):s=48000:d=6',
		'-c:v', 'libx264', '-preset', 'ultrafast', '-c:a', 'aac', '-shortest', video]);
	mkdirSync(path.join(work, 'demo'));
	const said = ['First, open the terminal.', 'Now type the name.', 'And there it is.'];
	writeFileSync(path.join(work, 'demo', '02-transcript.json'), JSON.stringify(said.map((text, id) =>
		({ id, start: id * 2, end: id * 2 + 1, text, lang: 'en', onscreen: '', keep: false }))));

	engine = spawn('python3', ['-B', '-m', 'engine', 'serve'], { cwd: REPO, env: { ...process.env, SPARK_WORK: work, SPARK_EXPORT: packs, SPARK_CALLS_CONFIG: path.join(work, 'calls.json') } });
	await new Promise((resolve, reject) => {
		createInterface({ input: engine.stdout }).once('line', resolve);
		engine.once('exit', (code) => reject(new Error(`the engine stopped: ${code}`)));
	});

	writeFileSync(path.join(ui, 'index.html'), `<!DOCTYPE html><html><head><title>Spark</title></head><body><div id="root"></div>
<script src="/index-0d3b5a22289546f0.js"></script>
<script>
(function () {
  Noodl.Env['BaseUrl'] = '/';
})();
</script>
<script src="/noodl.deploy.js"></script>
<script type="application/javascript">
      document.addEventListener("DOMContentLoaded", function () {
        const root = document.getElementById("root");
        window.Noodl._viewerReact.renderDeployed(root, __noodl_modules, window.projectData);
      });
    </script></body></html>`);
	writeFileSync(path.join(ui, 'noodl.deploy.js'), '/* the runtime */');

	client = new Client({ name: 'test', version: '0' });
	await client.connect(new StdioClientTransport({
		command: process.execPath, args: [path.join(HERE, '..', 'server.js')],
		env: { ...process.env, SPARK_WORK: work, SPARK_UI: ui, SPARK_PANEL_PORT: '0', SPARK_NO_OPEN: '1', SPARK_STUDIO_LOOK: '200' }
	}));
});

after(async () => {
	await client?.close();
	engine?.kill('SIGTERM');
	rmSync(work, { recursive: true, force: true });
	rmSync(ui, { recursive: true, force: true });
	rmSync(packs, { recursive: true, force: true });
});

test('the tools and the instructions', async () => {
	const names = (await client.listTools()).tools.map((t) => t.name).sort();
	assert.deepEqual(names, ['cancel_job', 'contact_sheet', 'describe_short', 'dub', 'export', 'export_captions', 'get_covers', 'get_cut_list', 'get_dub',
		'add_room_tab', 'create_room', 'add_call_tab', 'create_call', 'get_call', 'get_call_live', 'get_call_pack', 'list_calls', 'save_lesson_notes', 'share_call_pack', 'start_call', 'create_webinar', 'list_webinars', 'start_webinar', 'get_webinar_live', 'get_webinar_pack', 'share_webinar_pack', 'get_frame', 'get_job', 'get_meeting', 'get_meeting_summary', 'get_meeting_transcript', 'get_metadata', 'get_project',
		'get_room', 'get_room_pack', 'get_transcript', 'import_meeting', 'import_recording', 'list_meetings', 'list_projects', 'list_rooms', 'make_cover',
		'make_end_screen', 'make_short', 'make_short_cover', 'make_teaser', 'remove_short', 'render_draft', 'render_final', 'show', 'speak_dub',
		'translate_screen_text', 'get_screen_text', 'update_screen_text', 'render_screen_text', 'get_screen_still',
		'update_cut_list', 'update_dub', 'update_meeting', 'write_metadata', 'write_notes'].sort());
	// the extension's manifest (what Claude Desktop lists before it runs the server) names the same tools
	const listed = JSON.parse(readFileSync(path.join(HERE, '..', 'manifest.json'), 'utf8')).tools.map((t) => t.name).sort();
	assert.deepEqual(listed, names, 'mcp/manifest.json lists the tools the server has');
	assert.match(client.getInstructions(), /Never render a final without a yes/);
	assert.match(client.getInstructions(), /never point at something you have not written to them/);
	assert.match(client.getInstructions(), /never present a proposed item as decided/);
});

test('a studio switched off in Spark hides its tools, and switched on brings them back (the redesign, phase 5)', async () => {
	const names = async () => (await client.listTools()).tools.map((t) => t.name);
	const changed = new Promise((resolve) => client.setNotificationHandler(ToolListChangedNotificationSchema, () => resolve(true)));
	const set = async (studios) => {
		const { port, token } = JSON.parse(readFileSync(path.join(work, '_engine.json'), 'utf8'));
		const r = await fetch(`http://127.0.0.1:${port}/settings`, { method: 'POST', headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, body: JSON.stringify({ studios }) });
		assert.equal(r.status, 200, await r.text());
	};
	const until = async (test) => { for (let i = 0; i < 50; i++) { if (test(await names())) return true; await new Promise((r) => setTimeout(r, 100)); } return false; };
	await set(['make']);
	assert.ok(await until((n) => !n.includes('create_call')), 'Meet off: its tools are not offered');
	assert.equal(await Promise.race([changed, new Promise((r) => setTimeout(() => r(false), 2000))]), true, 'Claude is told the list changed');
	const n = await names();
	for (const kept of ['make_short', 'import_recording', 'get_job', 'list_meetings']) assert.ok(n.includes(kept), `${kept} is still offered`);
	for (const gone of ['create_webinar', 'create_room', 'get_call_pack']) assert.ok(!n.includes(gone), `${gone} is not offered`);
	assert.match((await client.callTool({ name: 'create_call', arguments: { title: 'x' } }).catch((e) => ({ isError: true, content: [{ text: e.message }] }))).content[0].text, /disabled|not found/i);
	await set([]);
	assert.ok(await until((n) => !n.includes('make_short') && n.includes('list_meetings') && n.includes('get_job')), 'both off: the Library and the jobs only');
	await set(null);
	assert.ok(await until((n) => n.includes('make_short') && n.includes('create_call')), 'not chosen: every tool');
});

test('a meeting imported: listed, read, its job named', async () => {
	const memo = path.join(work, 'memo.m4a');
	execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-f', 'lavfi', '-i', 'sine=frequency=300:duration=2', '-c:a', 'aac', memo]);
	const refused = await client.callTool({ name: 'import_meeting', arguments: { path: 'memo.m4a' } });
	assert.ok(refused.isError);
	const made = await use('import_meeting', { path: memo, title: 'Mémo', language: 'fr' });
	assert.equal(made.job.kind, 'meeting');
	const [listed] = await use('list_meetings');
	assert.equal(listed.slug, made.meeting);
	assert.equal(listed.mode, 'import');
	const one = await use('get_meeting', { meeting: made.meeting });
	assert.equal(one.title, 'Mémo');
	await client.callTool({ name: 'cancel_job', arguments: { job_id: made.job.id } }); // no Whisper in this test
	const none = await client.callTool({ name: 'get_meeting_summary', arguments: { meeting: made.meeting } });
	assert.ok(none.isError);
	assert.match(none.content[0].text, /no proposals/);
});

test('a recording imported, cut, looked at and rendered', async () => {
	const started = await use('import_recording', { video, slug: 'demo' });
	assert.equal(started.kind, 'yt');
	const imported = await use('get_job', { job_id: started.id, wait_seconds: 50 });
	assert.equal(imported.state, 'done', JSON.stringify(imported));
	assert.ok(imported.outputs.some((f) => f.endsWith('04-edit.json')));
	assert.ok(!existsSync(path.join(work, 'demo', 'draft.mp4')), 'import renders nothing');

	const [project] = await use('list_projects');
	assert.equal(project.slug, 'demo');
	assert.equal(project.stages.edit, true);

	const cut = await use('get_cut_list', { slug: 'demo' });
	assert.equal(cut.pieces[0].piece, 0);
	assert.equal(cut.pieces[0].out, 0);

	const transcript = await use('get_transcript', { slug: 'demo' });
	assert.equal(transcript.segments.length, 3);
	assert.equal(transcript.segments[0].role, 'learner');

	const changed = await use('update_cut_list', { slug: 'demo', ops: [{ op: 'trim', piece: 0, start: 0.5, why: 'a false start' }] });
	assert.equal(changed.pieces[0].start, 0.5);
	assert.equal(changed.reasons.at(-1).why, 'a false start');
	assert.ok((await use('get_transcript', { slug: 'demo' })).removed.some((r) => r.reason.includes('a false start')));
	const faster = await use('update_cut_list', { slug: 'demo', ops: [{ op: 'speed', piece: 0, speed: 2 }] });
	const first = faster.pieces[0];
	assert.equal(first.speed, 2);
	assert.equal(first.length, +((first.end - first.start) / 2).toFixed(3), 'a piece at speed 2 plays in half the time');
	if (faster.pieces[1]) assert.equal(faster.pieces[1].out, +first.length.toFixed(2));
	const again = await use('update_cut_list', { slug: 'demo', ops: [{ op: 'speed', piece: 0, speed: 1 }] });
	assert.equal(again.pieces[0].speed, undefined, 'speed 1 is no speed');
	const refused = await use('update_cut_list', { slug: 'demo', ops: [{ op: 'drop', piece: 9 }] });
	assert.match(refused.error, /^operation 0 \(drop\): piece must be a piece number/);

	const sheet = await use('contact_sheet', { slug: 'demo', every: 1 });
	assert.equal(sheet.type, 'image');
	assert.equal(sheet.mimeType, 'image/jpeg');
	assert.equal((await use('get_frame', { slug: 'demo', time: 2, source: 'camera' })).type, 'image');
	assert.match((await use('get_frame', { slug: 'demo', time: 60 })).error, /not inside the recording/);

	const draft = await use('get_job', { job_id: (await use('render_draft', { slug: 'demo', start: 1, end: 4 })).id, wait_seconds: 50 });
	assert.equal(draft.state, 'done', JSON.stringify(draft));
	assert.deepEqual(draft.outputs.map((f) => path.basename(f)), ['draft-1-4.mp4']);
	assert.ok(existsSync(draft.outputs[0]));

	const final = await use('get_job', { job_id: (await use('render_final', { slug: 'demo' })).id, wait_seconds: 50 });
	assert.equal(final.state, 'done', JSON.stringify(final));
	assert.deepEqual(final.outputs.map((f) => path.basename(f)), ['demo.mp4']);
});

test('captions, and the title, description, tags and chapters', async () => {
	const captions = await use('export_captions', { slug: 'demo' });
	assert.equal(captions.lang, 'en');
	assert.deepEqual(captions.files.map((f) => path.basename(f)), ['demo.en.srt', 'demo.en.vtt']);
	assert.ok(captions.files.every((f) => existsSync(f)));
	assert.match((await use('export_captions', { slug: 'demo', lang: 'fr' })).error, /come with translation/);

	// The cut video is a few seconds long: a chapter at 30 s can't be in it, and the reason says so.
	const chapters = [{ title: 'Open', at: 0 }, { title: 'Type', source: 2 }, { title: 'Done', at: 30 }];
	const refused = await use('write_metadata', { slug: 'demo', title: 'A demo', chapters });
	assert.match(refused.error, /^chapter 3 \("Done"\) at 0:30 is past the end of the video \(0:0\d\)$/);
	assert.match((await use('get_metadata', { slug: 'demo' })).error, /no metadata in 'demo' yet/);

	const saved = await use('write_metadata', { slug: 'demo', title: 'A demo', description: 'About it.', tags: ['demo tag'] });
	assert.deepEqual(saved.files.map((f) => path.basename(f)), ['metadata.json', 'description.txt']);
	const read = await use('get_metadata', { slug: 'demo' });
	assert.equal(read.title, 'A demo');
	assert.equal(read.stale, false);
});

test('a Short, a teaser and the end screen', async () => {
	const short = await use('make_short', { slug: 'demo', start: 1, end: 4, of: 'source' });
	assert.equal(short.short.file, 'short-stack-1-4-source.mp4');
	const shortDone = await use('get_job', { job_id: short.job.id, wait_seconds: 50 });
	assert.equal(shortDone.state, 'done', JSON.stringify(shortDone));
	assert.deepEqual(shortDone.outputs.map((f) => path.basename(f)), ['short-stack-1-4-source.mp4']);
	assert.match((await use('make_short', { slug: 'demo', start: 0, end: 90, of: 'source' })).error, /60 s at most/);
	const again = await use('make_short', { slug: 'demo', start: 1, end: 3.5, of: 'source', layout: 'screen' });
	assert.equal((await use('get_job', { job_id: again.job.id, wait_seconds: 50 })).state, 'done');
	assert.deepEqual(await use('remove_short', { slug: 'demo', file: 'short-stack-1-4-source.mp4' }),
		{ removed: 'short-stack-1-4-source.mp4', shorts: ['short-screen-1-3.5-source.mp4'] });
	assert.match((await use('remove_short', { slug: 'demo', file: 'short-stack-1-4-source.mp4' })).error, /no short-stack-1-4-source.mp4/);

	const teaser = await use('make_teaser', { slug: 'demo', ranges: [{ start: 1, end: 5 }], speed: 2, label: '' });
	assert.equal(teaser.teaser_length, 2);
	const teaserDone = await use('get_job', { job_id: teaser.job.id, wait_seconds: 50 });
	assert.equal(teaserDone.state, 'done', JSON.stringify(teaserDone));
	assert.deepEqual(teaserDone.outputs.map((f) => path.basename(f)), ['teaser.mp4']);
	const cut = await use('get_cut_list', { slug: 'demo' });
	assert.equal(cut.pieces[0].out, 2, 'the cut starts after the teaser');
	assert.match((await use('make_teaser', { slug: 'demo', ranges: [{ start: 1, end: 2 }] })).error, /2 to 15 s/);

	// The end screen is rendered in the engine's tests (a 30 s recording); this one is too short for YouTube's.
	assert.match((await use('make_end_screen', { slug: 'demo', label: 'Thanks' })).error, /on a video of 25 s or more$/);
	assert.equal((await use('make_end_screen', { slug: 'demo', remove: true })).end_screen, null);
	assert.equal((await use('make_teaser', { slug: 'demo', remove: true })).teaser, null);
});

test('covers, drawn by the app', async () => {
	const made = await use('make_cover', { slug: 'demo', pill: 'Spark', screen: { t: 2 },
		variants: [{ bottom: 'A *demo*' }, { template: 'full', top: 'Small', bottom: 'Big' }] });
	assert.deepEqual(made.files, ['cover-1.png', 'cover-2.png']);
	assert.deepEqual(made.covers[0].face, { t: 2, crop: null }); // the camera at the screen's moment, by default
	const done = await use('get_job', { job_id: made.job.id, wait_seconds: 50 });
	assert.equal(done.state, 'done', JSON.stringify(done));
	assert.deepEqual(done.outputs.map((f) => path.basename(f)), ['cover-1.png', 'cover-2.png']);
	const seen = await client.callTool({ name: 'get_covers', arguments: { slug: 'demo' } });
	assert.equal(seen.content[0].mimeType, 'image/jpeg');
	assert.match((await use('make_cover', { slug: 'demo', screen: { t: 99 } })).error, /not inside the recording/);

	// A Short's own text and cover, on the Short left by the test before.
	const file = 'short-screen-1-3.5-source.mp4';
	const described = await use('describe_short', { slug: 'demo', file, title: 'A demo Short', description: 'What it shows. #demo', tags: ['demo'] });
	assert.deepEqual(described.hashtags, ['#demo']);
	assert.match((await use('describe_short', { slug: 'demo', file, title: 'x'.repeat(100), description: '<b>' })).error, /can't have < or >/);
	const cover = await use('make_short_cover', { slug: 'demo', file, bottom: 'A *Short*' });
	assert.equal(cover.file, 'short-screen-1-3.5-source.cover.png');
	assert.equal(cover.cover.screen.t, 2.25); // the Short's middle
	const drawn = await use('get_job', { job_id: cover.job.id, wait_seconds: 50 });
	assert.equal(drawn.state, 'done', JSON.stringify(drawn));
	const look = await client.callTool({ name: 'get_covers', arguments: { slug: 'demo', file } });
	assert.equal(look.content[0].mimeType, 'image/jpeg');
	const listed = (await use('get_project', { slug: 'demo' })).shorts;
	assert.deepEqual(listed.map((x) => [x.file, x.title, x.drawn]), [[file, 'A demo Short', 'short-screen-1-3.5-source.cover.png']]);
});

test('the finished files exported to a folder', async () => {
	const folder = path.join(work, '..', `${path.basename(work)}-export`);
	try {
		const done = await use('export', { slug: 'demo', folder });
		assert.equal(done.folder, realpathSync(path.dirname(folder)) + path.sep + path.basename(folder));
		assert.deepEqual(done.files, ['demo.mp4', 'demo.en.srt', 'demo.en.vtt', 'description.txt', 'title.txt', 'tags.txt',
			'short-screen-1-3.5-source.txt', 'short-screen-1-3.5-source.mp4', 'short-screen-1-3.5-source.cover.png', 'cover-1.png', 'cover-2.png']);
		assert.equal(readFileSync(path.join(folder, 'title.txt'), 'utf8'), 'A demo\n');
		assert.match(readFileSync(path.join(folder, 'short-screen-1-3.5-source.txt'), 'utf8'), /^TITLE\nA demo Short\n\nDESCRIPTION\nWhat it shows\. #demo\n/);
		assert.deepEqual(done.notes, []);

		// A teaser changes the video: the final no longer matches the cut until it is rendered again.
		await use('make_teaser', { slug: 'demo', ranges: [{ start: 1, end: 5 }], speed: 2, label: '' });
		assert.match((await use('export', { slug: 'demo', folder })).error, /render the final again first$/);
		await use('make_teaser', { slug: 'demo', remove: true });
		assert.match((await use('export', { slug: 'demo', folder: 'relative/path' })).error, /must be a full path/);
		assert.match((await use('export', { slug: 'demo', folder: path.join(work, 'out') })).error, /outside Spark's work folder/);
	} finally {
		rmSync(folder, { recursive: true, force: true });
	}
});

test('the panel in the chat', async () => {
	const show = (await client.listTools()).tools.find((t) => t.name === 'show');
	assert.equal(show._meta.ui.resourceUri, 'ui://spark/panel.html');
	const [page] = (await client.readResource({ uri: 'ui://spark/panel.html' })).contents;
	assert.equal(page.mimeType, 'text/html;profile=mcp-app');
	const origin = page._meta.ui.csp.connectDomains[0];
	assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
	assert.deepEqual(page._meta.ui.csp.resourceDomains, [origin]);
	assert.ok(page.text.includes(`<base href="${origin}/">`), 'the deploy is loaded from the panel\'s server');
	assert.ok(page.text.includes(`Noodl.Env['BaseUrl'] = "${origin}/"`), 'and its bundles');
	assert.ok(page.text.includes("window.projectData.rootComponent = \"/Panel/App\""), 'opened on Panel/App');
	assert.ok(page.text.includes('window.__sparkBoot = function () {') && !page.text.includes('DOMContentLoaded", function'),
		'drawn once the host says what to show');

	// This client draws no panels: the same page in the browser (not opened here: SPARK_NO_OPEN).
	const shown = await client.callTool({ name: 'show', arguments: { slug: 'demo', view: 'covers' } });
	assert.deepEqual(shown.structuredContent, { panel: { view: 'covers', slug: 'demo', file: '' } });
	assert.match(shown.content[0].text, /opened in the creator's browser instead/);
	assert.match((await use('show', { slug: 'demo', view: 'video', file: 'nothing.mp4' })).error, /demo has no nothing.mp4: .*demo\.mp4/);

	// The panel's server: the engine through it with the panel's key, never without; a name other than 127.0.0.1 refused.
	const { secret } = JSON.parse(readFileSync(path.join(work, '_panel.json'), 'utf8'));
	assert.ok(!page.text.includes(JSON.parse(readFileSync(path.join(work, '_engine.json'), 'utf8')).token), 'the engine\'s token is not in the page');
	assert.equal((await fetch(`${origin}/engine/projects`)).status, 401);
	const listed = await fetch(`${origin}/engine/projects?token=${secret}`);
	assert.equal(listed.status, 200);
	assert.equal(listed.headers.get('access-control-allow-origin'), '*');
	assert.equal((await listed.json())[0].slug, 'demo');
	const part = await fetch(`${origin}/engine/projects/demo/files/demo.mp4`, { headers: { Authorization: `Bearer ${secret}`, Range: 'bytes=0-99' } });
	assert.equal(part.status, 206, 'a Range is passed on: a video seeks');
	assert.equal((await part.arrayBuffer()).byteLength, 100);
	assert.equal((await fetch(`${origin}/noodl.deploy.js`)).status, 200, 'the deploy is served without the key: it is the app\'s code, not the creator\'s');
	assert.equal((await fetch(`${origin}/panel.html`)).status, 401, 'the page with the key in it is not');
	assert.equal((await fetch(`${origin}/../../../etc/passwd`)).status, 404);
	const named = await new Promise((resolve) => {
		const u = new URL(origin);
		http.get({ host: u.hostname, port: u.port, path: '/noodl.deploy.js', headers: { Host: `evil.example:${u.port}` } }, (r) => resolve(r.statusCode));
	});
	assert.equal(named, 403);
	const opened = await fetch(`${origin}/app/open`, { method: 'POST', headers: { Authorization: `Bearer ${secret}` }, body: JSON.stringify({ slug: 'demo' }) });
	assert.deepEqual(await opened.json(), { opened: true });
});

test('a call planned with Claude: its link from Spark, a tab put in, the lesson followed, the notes saved', async () => {
	assert.match((await use('create_call', { title: 'Since or for, with Sam', learner: 'Sam' })).error, /Settings, Calls/);
	writeFileSync(path.join(work, 'calls.json'), JSON.stringify({ relay: 'https://spark-calls.example.workers.dev' }));
	const { port, token } = JSON.parse(readFileSync(path.join(work, '_engine.json'), 'utf8'));
	const api = async (route, body) => (await fetch(`http://127.0.0.1:${port}${route}`, body ? { method: 'POST', headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { headers: { Authorization: `Bearer ${token}` } })).json();
	// Spark's shell, as it does every 2 s: what it is asked, and its answer (the link it made on the relay)
	let shellRuns = true;
	const shell = (async () => {
		while (shellRuns) {
			for (const a of (await api('/calls/asks')).asks) {
				if (a.ask === 'link') await api(`/calls/${a.id}`, { link: 'https://spark-calls.example.workers.dev/call#room=abcdefghijklmnopqrstuv', expires: '2026-12-14T10:00:00Z' });
				if (a.ask === 'start') await api(`/calls/${a.id}`, { started: true });
			}
			await new Promise((r) => setTimeout(r, 200));
		}
	})();
	try {
		const made = await use('create_call', { title: 'Since or for, with Sam', learner: 'Sam' });
		assert.equal(made.learner_link, 'https://spark-calls.example.workers.dev/call#room=abcdefghijklmnopqrstuv');
		assert.equal(made.learner, 'Sam');
		assert.match(made.next, /learner_link to send/);
		const tab = await use('add_call_tab', { call: made.call, html: '<!doctype html><title>For or since</title><p>x</p>' });
		assert.deepEqual([tab.title, tab.kind, tab.shown], ['For or since', 'page', true]);
		assert.match((await use('add_call_tab', { call: made.call, room: made.lesson, html: '<p>x</p>' })).error, /one of the two/);
		assert.match((await use('add_call_tab', { call: made.call, html: '<p>x</p>', web: 'https://example.com' })).error, /one of the four/);
		assert.deepEqual((await use('get_call', { call: made.call })).tabs.map((t) => t.title), ['For or since', 'Notes']);
		assert.equal((await use('list_calls'))[0].id, made.call);
		const started = await use('start_call', { call: made.call });
		assert.ok(started.started, JSON.stringify(started));

		// during the call: what the trainer's page saves, then what Claude reads
		const t0 = Date.now();
		await api(`/rooms/${made.lesson}/log`, { records: [
			{ t: t0, k: 'tab', tab: tab.n },
			{ t: t0 + 500, k: 'result', tab: tab.n, r: { id: 'Q1', type: 'cloze', prompt: 'I have lived here ___ 2019.', given: 'for', expected: 'since', ok: false } },
			{ t: t0 + 900, k: 'result', tab: tab.n, r: { id: 'Q2', type: 'cloze', prompt: 'I have known her ___ ten years.', given: 'for', expected: 'for', ok: true } }] });
		const live = await use('get_call_live', { call: made.call });
		assert.deepEqual([live.right, live.mistakes.map((m) => m.id), live.shown.title, live.ended], [1, ['Q1'], 'For or since', null]);

		// shared with the learner only after the lesson: refused while it is going
		assert.match((await use('share_call_pack', { call: made.call })).error, /has not ended/);

		// after: the pack, then Claude's notes, the learner's in it and the trainer's beside it
		const ended = await api(`/rooms/${made.lesson}/end`, {});
		const pack = await use('get_call_pack', { call: made.call });
		assert.equal(pack.tabs[0].results.length, 2);
		assert.match((await use('save_lesson_notes', { call: made.call })).error, /learner, learners, trainer, or several/);
		const saved = await use('save_lesson_notes', { call: made.call, learner: '**Well done, Sam.** Since goes with a starting point.', trainer: 'Sam picks *for* by default: 1 in 2.', language: 'en' });
		assert.deepEqual(saved.saved, ['learner', 'trainer']);
		assert.equal(saved.pack, ended.pack.folder);
		assert.match(readFileSync(path.join(saved.pack, 'notes.md'), 'utf8'), /## Lesson notes[\s\S]*Well done, Sam/);
		let inPack = '';
		try { inPack = execFileSync('grep', ['-rl', 'by default', saved.pack], { encoding: 'utf8' }); } catch { /* grep: none */ }
		assert.equal(inPack, '', "the trainer's notes are never in the pack");
		assert.equal(saved.trainer_file, `${saved.pack} - for the trainer.md`);
		assert.match(readFileSync(saved.trainer_file, 'utf8'), /picks \*for\* by default/);
		// a group: a note for each learner by name, in the pack under their name
		const each = await use('save_lesson_notes', { call: made.call, learners: { Ana: 'Since: right every time.', Leo: 'Good start.' } });
		assert.deepEqual(each.saved, ['learners']);
		assert.match(readFileSync(path.join(each.pack, 'notes.md'), 'utf8'), /## Lesson notes for Ana\n\nSince: right every time\.[\s\S]*## Lesson notes for Leo/);
		assert.ok('learners' in (await use('get_call_live', { call: made.call })), 'get_call_live counts each learner');
	} finally {
		shellRuns = false;
		await shell;
		rmSync(path.join(work, 'calls.json'), { force: true }); // the lesson rooms below use this Mac's relay
	}
});

test('a lesson room: made, a page put in, the lesson ended (as the trainer\'s page would), its pack read', async () => {
	const made = await use('create_room', { title: 'For or since?', learner: 'Sam', open: false });
	assert.match(made.learner_link, /^http:\/\/127\.0\.0\.1:\d+\/r\/[\w-]{16,}#k=[\w-]+&e=1$/);
	assert.equal(made.encrypted, true);
	assert.equal(made.relay, 'this Mac');
	assert.ok(!JSON.stringify(made).includes('trainer_key'), 'the keys stay with the trainer\'s page');
	const tab = await use('add_room_tab', { room: made.room, html: '<!doctype html><html><head><title>Words</title></head><body><p>for, since</p></body></html>' });
	assert.deepEqual(tab, { n: 2, title: 'Words', shown: true });
	assert.match((await use('add_room_tab', { room: made.room })).error, /html, path or youtube/);
	assert.match((await use('add_room_tab', { room: made.room, path: 'words.html' })).error, /full path/);
	assert.deepEqual((await use('get_room', { room: made.room })).tabs.map((t) => t.title), ['Words', 'Notes']);
	assert.equal((await use('list_rooms'))[0].slug, made.room);
	assert.match((await use('get_room_pack', { room: made.room })).error, /no pack yet/);

	// what the trainer's page sends during the lesson, and its End
	const { port, token } = JSON.parse(readFileSync(path.join(work, '_engine.json'), 'utf8'));
	const post = async (route, body) => (await fetch(`http://127.0.0.1:${port}/rooms/${made.room}${route}`, { method: 'POST', headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, body: JSON.stringify(body) })).json();
	const t0 = Date.now();
	await post('/log', { records: [
		{ t: t0, k: 'events', tab: 2, e: [{ type: 4, timestamp: t0, data: { href: 'x', width: 800, height: 600 } }, { type: 2, timestamp: t0 + 1, data: {} }] },
		{ t: t0 + 900, k: 'result', tab: 2, r: { id: 'Q1', type: 'cloze', prompt: 'I have lived here ___ 2019.', given: 'for', expected: 'since', ok: false, explain: '2019 is a starting point.' } },
		{ t: t0 + 1000, k: 'notes', field: 'homework', text: 'Five sentences with since.' }] });
	const ended = await post('/end', {});
	assert.ok(ended.pack.folder.startsWith(packs));
	const pack = await use('get_room_pack', { room: made.room });
	assert.deepEqual(pack.tabs[0].results.map((r) => [r.id, r.given, r.expected, r.ok]), [['Q1', 'for', 'since', false]]);
	assert.match(pack.notes, /Five sentences with since/);
	assert.equal(pack.meeting, null);
	assert.equal((await use('get_room_pack', { room: made.room, rewrite: true })).tabs.length, 1);
	assert.match((await use('add_room_tab', { room: made.room, html: '<p>late</p>' })).error, /ended/);
});

test('a project that is not there, and an engine that is not running', async () => {
	assert.match((await use('get_cut_list', { slug: 'nothing' })).error, /no project 'nothing'/);
	engine.kill('SIGTERM');
	await new Promise((r) => engine.once('exit', r));
	assert.match((await use('list_projects')).error, /Spark isn't running/);
});
