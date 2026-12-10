/**
 * the panel driven as Claude Desktop would draw it, with no Claude Desktop. Run with the shell's Electron:
 *
 *   env -u ELECTRON_RUN_AS_NODE ../shell/node_modules/.bin/electron test/drive-panel.mjs <view> <slug> <out-dir> [file]
 *
 * against a running engine (SPARK_WORK names its work folder; never the creator's). It starts this extension's server
 * as a host does (stdio, a client that says it draws MCP Apps), calls `show`, reads `ui://spark/panel.html`, and
 * frames the page in a host page of its own on another origin, with the CSP a host builds from the resource's meta
 * (SPARK_DRIVE_EVAL=0: without 'unsafe-eval', as MCP Apps' default has none). It answers ui/initialize, sends the
 * tool's result, and records what the page says back (size-changed, update-model-context). Then the view's steps, with
 * real pointer and key events, a screenshot after each, one line per check; exit 1 on a failure.
 */
import { app, BrowserWindow } from 'electron';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));

const [view, slug, out, file] = process.argv.slice(2).filter((a) => !a.startsWith('--') && a !== '.' && !a.endsWith('drive-panel.mjs'));
const WORK = process.env.SPARK_WORK;
const EVAL = process.env.SPARK_DRIVE_EVAL !== '0';
if (!view || !slug || !out || !WORK) {
	console.error('give <view> <slug> <out-dir> [file], with SPARK_WORK set');
	process.exit(2);
}
mkdirSync(out, { recursive: true });
let failed = 0;
const check = (ok, line) => (console.log(`${ok ? 'ok  ' : 'FAIL'} ${line}`), ok || failed++);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Everything runs once Electron is ready: an ES module main that awaits at its top holds `ready` back.
app.whenReady().then(main).catch((err) => (console.error(err), app.exit(1)));
setTimeout(() => (console.log('FAIL the drive took over 4 minutes'), app.exit(1)), 240000).unref();

async function main() {
const { Client } = await import('@modelcontextprotocol/sdk/client/index.js');
const { StdioClientTransport } = await import('@modelcontextprotocol/sdk/client/stdio.js');

// 1. The extension, as a host starts it.
const client = new Client({ name: 'drive', version: '0' }, { capabilities: { extensions: { 'io.modelcontextprotocol/ui': { mimeTypes: ['text/html;profile=mcp-app'] } } } });
await client.connect(new StdioClientTransport({
	command: process.env.SPARK_NODE || 'node', args: [path.join(HERE, '..', 'server.js')],
	env: { ...process.env, ELECTRON_RUN_AS_NODE: '', SPARK_NO_OPEN: '1' }
}));
const tools = (await client.listTools()).tools;
const show = tools.find((t) => t.name === 'show');
check(show?._meta?.ui?.resourceUri === 'ui://spark/panel.html', `show names the panel (${show?._meta?.ui?.resourceUri})`);
const resource = (await client.readResource({ uri: 'ui://spark/panel.html' })).contents[0];
const csp = resource._meta?.ui?.csp || {};
check(resource.mimeType === 'text/html;profile=mcp-app' && (csp.connectDomains || []).length === 1, `the page is MCP Apps HTML, its CSP naming ${csp.connectDomains}`);
const result = await client.callTool({ name: 'show', arguments: { slug, view, ...(file ? { file } : {}) } });
check(!result.isError && result.structuredContent?.panel?.view === view, `show answered: ${result.content[0].text}`);

// 2. The host: a page on its own origin framing the resource as a srcdoc, with the CSP the meta asks for.
const origin = csp.connectDomains[0];
const policy = [`default-src 'none'`, `script-src 'unsafe-inline' ${EVAL ? "'unsafe-eval' " : ''}${csp.resourceDomains.join(' ')}`,
	`style-src 'unsafe-inline' ${csp.resourceDomains.join(' ')}`, `img-src data: ${csp.resourceDomains.join(' ')}`,
	`media-src ${csp.resourceDomains.join(' ')}`, `font-src ${csp.resourceDomains.join(' ')}`, `connect-src ${csp.connectDomains.join(' ')}`,
	`base-uri ${csp.baseUriDomains.join(' ')}`].join('; ');
const framed = resource.text.replace('<head>', `<head><meta http-equiv="Content-Security-Policy" content="${policy}">`);
const inline = (value) => JSON.stringify(value).replace(/<\//g, '<\\/'); // inside a <script>, "</script>" would end it
const host = http.createServer((req, res) => {
	res.writeHead(200, { 'Content-Type': 'text/html' });
	res.end(`<!doctype html><html><body style="margin:0;background:#262624">
<iframe id="app" sandbox="allow-scripts allow-same-origin allow-forms" style="border:0;width:720px;height:300px;display:block"></iframe>
<script>
  window.said = [];
  const frame = document.getElementById('app');
  window.addEventListener('message', (e) => {
    const m = e.data;
    if (e.source !== frame.contentWindow || !m || m.jsonrpc !== '2.0') return;
    window.said.push(m);
    const reply = (result) => frame.contentWindow.postMessage({ jsonrpc: '2.0', id: m.id, result }, '*');
    if (m.method === 'ui/initialize') reply({ protocolVersion: '2026-01-26', hostInfo: { name: 'drive', version: '0' }, hostCapabilities: { updateModelContext: {} }, hostContext: { displayMode: 'inline' } });
    else if (m.method === 'ui/notifications/initialized') {
      frame.contentWindow.postMessage({ jsonrpc: '2.0', method: 'ui/notifications/tool-input', params: { arguments: ${inline({ slug, view })} } }, '*');
      frame.contentWindow.postMessage({ jsonrpc: '2.0', method: 'ui/notifications/tool-result', params: ${inline(result)} }, '*');
    } else if (m.method === 'ui/notifications/size-changed') frame.style.height = m.params.height + 'px';
    else if (m.id != null) reply({});
  });
  frame.srcdoc = ${inline(framed)};
</script></body></html>`);
});
await new Promise((r) => host.listen(0, '127.0.0.1', r));

// 3. The page, drawn and driven.
const win = new BrowserWindow({ width: 760, height: 1300, show: false, webPreferences: { offscreen: true } });
const errors = [];
win.webContents.on('console-message', (e) => {
	if (e.level === 'error') errors.push(e.message);
	if (process.env.SPARK_DRIVE_LOG) console.log(`page (${e.level}): ${e.message.slice(0, 300)}`);
});
await win.loadURL(`http://127.0.0.1:${host.address().port}/`);
const inFrame = (code) => win.webContents.executeJavaScript(`(async () => { const d = document.getElementById('app').contentDocument, w = document.getElementById('app').contentWindow; ${code} })()`);
const until = async (code, what, ms = 20000) => {
	for (const end = Date.now() + ms; Date.now() < end; await sleep(200)) if (await inFrame(code).catch(() => false)) return true;
	return check(false, `waited for ${what}`) && false;
};
const shot = async (name) => {
	const height = await win.webContents.executeJavaScript('document.getElementById("app").offsetHeight');
	win.setContentSize(760, Math.max(300, Math.min(2400, height + 20)));
	await sleep(400);
	writeFileSync(path.join(out, `${name}.png`), (await win.webContents.capturePage()).toPNG());
};
const box = (selector) => win.webContents.executeJavaScript(`(() => { const f = document.getElementById('app'); const r = f.contentDocument.querySelector(${JSON.stringify(selector)}).getBoundingClientRect(); const o = f.getBoundingClientRect(); return { x: o.left + r.left + r.width / 2, y: o.top + r.top + r.height / 2, w: r.width, h: r.height }; })()`);
const mouse = (type, x, y) => win.webContents.sendInputEvent({ type, x: Math.round(x), y: Math.round(y), button: 'left', clickCount: 1 });
const press = async (text) => {
	const at = await win.webContents.executeJavaScript(`(() => { const f = document.getElementById('app'); const b = [...f.contentDocument.querySelectorAll('button')].find((b) => b.textContent.trim() === ${JSON.stringify(text)}); if (!b) return null; b.scrollIntoView({ block: 'center' }); const r = b.getBoundingClientRect(), o = f.getBoundingClientRect(); return { x: o.left + r.left + r.width / 2, y: o.top + r.top + r.height / 2, on: !b.disabled }; })()`);
	if (!at) return check(false, `a button "${text}"`);
	mouse('mouseDown', at.x, at.y);
	mouse('mouseUp', at.x, at.y);
	return at.on;
};
const said = () => win.webContents.executeJavaScript('window.said');

if (!EVAL) {
	await until(`return [...d.querySelectorAll('button')].some((b) => b.textContent.includes('Open it in your browser'))`, 'the browser button');
	check(true, 'no eval: the panel is one button to the browser');
	await shot('no-eval');
	check(await press('Open it in your browser'), 'the button asks the extension to open the browser (not opened here: SPARK_NO_OPEN)');
	// The page that button opens, as a browser shows it: the same panel, with the key in its address.
	const secret = JSON.parse(readFileSync(path.join(WORK, '_panel.json'), 'utf8')).secret;
	const browser = new BrowserWindow({ width: 760, height: 1300, show: false, webPreferences: { offscreen: true } });
	await browser.loadURL(`${origin}/panel.html?${new URLSearchParams({ token: secret, view, slug })}`);
	let drawn = false;
	for (const end = Date.now() + 20000; !drawn && Date.now() < end; await sleep(200)) {
		drawn = await browser.webContents.executeJavaScript(`document.querySelectorAll('[data-cover] img, video, input').length > 0`);
	}
	check(drawn, 'in the browser, the panel draws');
	writeFileSync(path.join(out, 'in-browser.png'), (await browser.webContents.capturePage()).toPNG());
} else if (view === 'covers') {
	await until(`return d.querySelectorAll('[data-cover] img').length > 0 && [...d.querySelectorAll('[data-cover] img')].every((i) => i.complete && i.naturalWidth)`, 'the covers drawn');
	const covers = await inFrame(`return d.querySelectorAll('[data-cover]').length`);
	const lines = await inFrame(`return [...d.querySelectorAll('.hc-line')].map((e) => e.textContent).join('|')`);
	check(covers >= 2, `${covers} covers on the page (the stage and the row)`);
	check(lines.length > 0, `their lines drawn: ${lines.slice(0, 80)}`);
	await sleep(800);
	const opened = await inFrame(`return d.body.innerText.includes('Changed, not drawn yet')`);
	check(!opened, 'nothing counts as changed when it opens');
	const look = await inFrame(`const s = d.querySelector('select'); return s ? s.value + ' / ' + s.options.length : null`);
	check(/^(card|full) \/ [23]$/.test(look), `the Look shows its value (${look})`);
	await shot('1-covers');
	// The big line reworded, typed as a person does.
	const field = await inFrame(`const i = [...d.querySelectorAll('input')].find((i) => i.value.includes('*')); if (!i) return null; i.focus(); i.select(); return i.value`);
	check(field !== null, `the big line's field: "${field}"`);
	win.webContents.insertText('Hide the *names* first');
	await until(`return [...d.querySelectorAll('.hc-lit')].some((e) => e.textContent.trim() === 'names')`, 'the new lit word on the stage');
	check(true, 'typed "Hide the *names* first": the stage shows it, "names" lit');
	// The big line dragged up the stage by 120 px of the panel.
	const stageLine = await inFrame(`const all = [...d.querySelectorAll('[data-cover]')]; const big = all.sort((a, b) => b.getBoundingClientRect().width - a.getBoundingClientRect().width)[0]; const l = [...big.querySelectorAll('.hc-bottom')][0].parentElement; l.id = 'drag-me'; return true`);
	const at = await box('#drag-me');
	mouse('mouseDown', at.x, at.y);
	for (let i = 1; i <= 10; i++) (mouse('mouseMove', at.x, at.y - i * 12), await sleep(16));
	mouse('mouseUp', at.x, at.y - 120);
	await until(`return d.body.innerText.includes('Changed, not drawn yet')`, 'the composer to say it changed');
	check(stageLine, 'dragged the big line up the stage');
	await shot('2-changed');
	check(await press('Draw them'), 'Draw them was on');
	await until(`return d.body.innerText.includes('Drawn:')`, 'the engine to draw them', 120000);
	const told = (await said()).filter((m) => m.method === 'ui/update-model-context');
	check(told.length === 1 && told[0].params.content[0].text.includes('Hide the *names* first'), `Claude was told: ${told[0]?.params.content[0].text.slice(0, 160)}…`);
	const saved = JSON.parse(readFileSync(path.join(WORK, slug, 'cover.json'), 'utf8')).variants[0];
	const before = JSON.parse(readFileSync(path.join(WORK, slug, 'cover', 'cover-1.json'), 'utf8'));
	check(saved.bottom === 'Hide the *names* first' && saved.layout.bottom.y < 520, `cover.json: "${saved.bottom}", the big line at y ${saved.layout.bottom.y} (was 597 or 555)`);
	check(before.bottom === 'Hide the *names* first', 'the engine drew it from that (cover/cover-1.json)');
	await shot('3-drawn');
} else if (view === 'short' || view === 'video') {
	await until(`const v = d.querySelector('video'); return v && v.readyState >= 1`, 'the video to load');
	const v = await inFrame(`const v = d.querySelector('video'); return { w: v.videoWidth, h: v.videoHeight, d: v.duration }`);
	check(v.w > 0, `the video plays from the engine through the panel's server: ${v.w}×${v.h}, ${v.d.toFixed(1)} s`);
	await inFrame(`const v = d.querySelector('video'); v.currentTime = Math.min(5, v.duration / 2); return true`);
	await until(`return d.querySelector('video').readyState >= 2`, 'a seek (a Range through the server)');
	check(true, 'it seeks');
	await shot('1-' + view);
	if (view === 'short') { // the Short's own text and cover
		await until(`return d.body.innerText.includes('For YouTube')`, "the Short's text");
		const cover = await inFrame(`const i = [...d.querySelectorAll('img')].find((x) => x.alt === "The Short's cover"); return i ? { ok: i.complete && i.naturalWidth > 0, w: i.naturalWidth, h: i.naturalHeight } : null`);
		check(cover ? cover.ok : (await inFrame(`return d.body.innerText.includes('No cover yet')`)), cover ? `the cover shows, ${cover.w}×${cover.h}` : 'no cover yet, and the panel says so');
		const title = await inFrame(`const i = [...d.querySelectorAll('input')].find((x) => x.closest('[data-hc-control]')?.innerText.includes('Title') || x.getAttribute('aria-label') === 'Title') || [...d.querySelectorAll('input')].slice(-2)[0]; i.scrollIntoView(); i.focus(); i.select(); return i.value`);
		win.webContents.insertText('A Short, retitled in the chat');
		await until(`return d.body.innerText.includes('Changed, not saved')`, 'the panel to say it changed');
		await shot('2-short-text');
		check(await press('Save the text'), 'Save the text was on');
		await until(`return d.body.innerText.includes('Saved the text of')`, 'the engine to save it');
		const told = (await said()).filter((m) => m.method === 'ui/update-model-context');
		check(told.length === 1 && told[0].params.content[0].text.includes('A Short, retitled in the chat'), `Claude was told the new title (it was "${title}")`);
		await shot('3-short-saved');
	}
} else if (view === 'description') {
	await until(`return d.querySelectorAll('input').length > 0`, 'the fields');
	await shot('1-description');
	const title = await inFrame(`const i = d.querySelector('input'); i.focus(); i.select(); return i.value`);
	win.webContents.insertText('GDPR for trainers: anonymise first');
	await until(`return d.body.innerText.includes('Changed, not saved')`, 'the panel to say it changed');
	check(await press('Save'), 'Save was on');
	await until(`return d.body.innerText.includes('Saved,')`, 'the engine to save it');
	const told = (await said()).filter((m) => m.method === 'ui/update-model-context');
	check(told.length === 1 && told[0].params.content[0].text.includes('GDPR for trainers: anonymise first'), `Claude was told the new title (it was "${title}")`);
	await shot('2-saved');
}
const sizes = (await said()).filter((m) => m.method === 'ui/notifications/size-changed').map((m) => m.params.height);
check(sizes.length > 0, `the page told the host its height (${sizes.slice(-1)[0]} px)`);
check(errors.length === 0, `no console errors${errors.length ? ': ' + errors.slice(0, 3).join(' | ') : ''}`);
console.log(failed ? `${failed} check(s) failed` : 'all checks ok');
await client.close();
host.close();
app.exit(failed ? 1 : 0);
}
