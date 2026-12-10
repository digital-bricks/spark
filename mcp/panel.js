/**
 * Spark's panel in the chat: the window's own NodeGX app, opened on Panel/App, drawn by Claude Desktop
 * inside the conversation (MCP Apps, `ui://spark/panel.html`) when the AI calls `show`. The creator composes the
 * covers, remakes a Short, corrects the YouTube text or plays a video there, without leaving the chat.
 *
 * The page runs at the host's sandbox origin, so it reaches Spark through a server of this extension's own on
 * 127.0.0.1 (what NodeGX's open_studio measured in Claude Desktop, phase 125: the sandbox honours a loopback origin
 * named in the resource's CSP):
 *
 *   /engine/<route>   the engine's API, forwarded with the engine's token (which changes every launch and the page never
 *                     sees); a Range is passed on, so a video plays and seeks
 *   /app/open         Spark's window brought forward on a project (io.digitalbricks.spark://project/<slug>)
 *   /app/browser      the same panel opened in the creator's browser, for a sandbox that will not run it (below)
 *   /<file>           the deploy of ui/ (index.html, the runtime, the bundles, the fonts)
 *
 * Claude Desktop reads the resource once, when the conversation opens, and keeps it; and it may run more than one copy
 * of this server. So the page must not depend on which copy wrote it: the port and the key are kept in
 * <work>/_panel.json (readable by this user only), the first copy serves them, and a copy that finds the port taken by
 * another copy leaves it there. The key is the lock: every /engine and /app request carries it (a header, or ?token=
 * where a <video src> cannot set one), it is only ever in the resource (read over stdio, never served over HTTP), and a
 * Host other than this one is refused, so a web page cannot reach it by pointing a name at this machine.
 *
 * The bridge to the host is written here, not installed: ui/initialize, the tool's result (which says what to show),
 * size-changed as the page grows, and ui/update-model-context when the creator has made something Claude should know.
 * Claude Desktop holds a ui/message in the composer under a caution banner (phase 125, CCN-008), so the panel says what
 * it did quietly in the model's context instead.
 *
 * NodeGX compiles its Function and Expression nodes at run time (new AsyncFunction), which a CSP without 'unsafe-eval'
 * forbids, and MCP Apps' default CSP has none. Whether Claude Desktop's sandbox allows it is not measured yet.
 * The bridge tries first: where it may not, the panel is one button that opens the same page in the browser.
 */

import { spawn } from 'node:child_process';
import { randomBytes, timingSafeEqual } from 'node:crypto';
import { createReadStream, existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import path from 'node:path';

export const PANEL_URI = 'ui://spark/panel.html';
export const PANEL_MIME = 'text/html;profile=mcp-app';
export const UI_EXTENSION = 'io.modelcontextprotocol/ui';
const PORT = process.env.SPARK_PANEL_PORT ? Number(process.env.SPARK_PANEL_PORT) : 47810; // the engine's development port is 47800; the tests take any
const PROTOCOL = '2026-01-26'; // the MCP Apps version the bridge speaks
const ROOT = '/Panel/App';
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.json': 'application/json', '.css': 'text/css',
	'.woff2': 'font/woff2', '.ttf': 'font/ttf', '.png': 'image/png', '.webp': 'image/webp', '.svg': 'image/svg+xml', '.txt': 'text/plain' };

/** The port and key every copy of this server shares, made on the first start. */
function keys(work) {
	const file = path.join(work, '_panel.json');
	try {
		const found = JSON.parse(readFileSync(file, 'utf8'));
		if (Number.isInteger(found.port) && typeof found.secret === 'string' && found.secret.length >= 32) return { ...found, file };
	} catch {}
	const made = { port: PORT, secret: randomBytes(24).toString('base64url') };
	mkdirSync(work, { recursive: true });
	writeFileSync(file, JSON.stringify(made), { mode: 0o600 });
	return { ...made, file };
}

const same = (a, b) => a.length === b.length && timingSafeEqual(Buffer.from(a), Buffer.from(b));

/**
 * Starts (or finds) the panel's server. `engine()` resolves to the running engine's {port, token}, or throws when
 * Spark is not running. Resolves with {origin, secret, serving}; `serving` is false when another copy has the port.
 */
export async function startPanel({ work, ui, engine, opener = openInApp }) {
	const shared = keys(work);
	const host = (port) => [`127.0.0.1:${port}`, `localhost:${port}`];
	let port = shared.port;

	const server = http.createServer(async (req, res) => {
		const url = new URL(req.url, 'http://127.0.0.1');
		const cors = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Headers': 'Authorization, Content-Type, Range',
			'Access-Control-Allow-Methods': 'GET, POST, OPTIONS', 'Access-Control-Expose-Headers': 'Content-Range, Content-Length, Accept-Ranges' };
		const answer = (status, body, type = 'application/json') => {
			res.writeHead(status, { ...cors, 'Content-Type': type });
			res.end(typeof body === 'string' ? body : JSON.stringify(body));
		};
		if (!host(port).includes(req.headers.host || '')) return answer(403, { error: 'the panel answers on 127.0.0.1 only' });
		if (req.method === 'OPTIONS') return (res.writeHead(204, cors), res.end());
		const given = (req.headers.authorization || '').replace(/^Bearer /, '') || url.searchParams.get('token') || '';
		const allowed = same(given, shared.secret);

		if (url.pathname === '/panel/hello') return allowed ? answer(200, { spark: true }) : answer(401, { error: 'no key' });
		if (url.pathname.startsWith('/engine/')) {
			if (!allowed) return answer(401, { error: 'no key, or not this panel\'s' });
			// The body first (small JSON, when there is one): it has ended by the time the engine is found.
			const body = [];
			for await (const chunk of req) body.push(chunk);
			let found;
			try {
				found = await engine();
			} catch (err) {
				return answer(503, { error: err.message });
			}
			url.searchParams.delete('token');
			const sent = Buffer.concat(body);
			const ahead = http.request({
				host: '127.0.0.1', port: found.port, method: req.method, path: url.pathname.slice('/engine'.length) + url.search,
				headers: { Authorization: `Bearer ${found.token}`, Host: `127.0.0.1:${found.port}`,
					...(req.headers.range ? { Range: req.headers.range } : {}),
					...(req.headers['content-type'] ? { 'Content-Type': req.headers['content-type'] } : {}),
					...(sent.length ? { 'Content-Length': sent.length } : {}) }
			}, (back) => {
				const keep = ['content-type', 'content-length', 'content-range', 'accept-ranges', 'cache-control'];
				res.writeHead(back.statusCode, { ...cors, ...Object.fromEntries(keep.filter((k) => back.headers[k]).map((k) => [k, back.headers[k]])) });
				back.pipe(res);
			});
			ahead.on('error', () => !res.headersSent && answer(503, { error: "Spark isn't running: open it." }));
			res.on('close', () => ahead.destroy()); // a video the page stopped loading: the engine stops sending it
			return ahead.end(sent);
		}
		if (url.pathname === '/app/open' && req.method === 'POST') {
			if (!allowed) return answer(401, { error: 'no key' });
			let body = '';
			for await (const chunk of req) body += chunk;
			let asked;
			try {
				asked = JSON.parse(body);
			} catch {
				return answer(400, { error: 'a JSON body: {slug, page}' });
			}
			if (typeof asked.slug !== 'string' || !asked.slug) return answer(400, { error: 'slug' });
			opener(`io.digitalbricks.spark://${asked.page === 'review' ? 'review' : 'project'}/${encodeURIComponent(asked.slug)}`);
			return answer(200, { opened: true });
		}
		if (url.pathname === '/app/browser' && req.method === 'POST') {
			// A host whose sandbox will not run the app: the same panel in the creator's browser, with the key.
			if (!allowed) return answer(401, { error: 'no key' });
			let body = '';
			for await (const chunk of req) body += chunk;
			let asked;
			try {
				asked = JSON.parse(body);
			} catch {
				return answer(400, { error: 'a JSON body: {view, slug, file}' });
			}
			const what = { token: shared.secret, view: String(asked.view || ''), slug: String(asked.slug || ''), file: String(asked.file || '') };
			opener(`http://127.0.0.1:${port}/panel.html?${new URLSearchParams(what)}`);
			return answer(200, { opened: true });
		}
		if (url.pathname === '/panel.html') {
			// The same page in a browser, for a host that draws no panels, or to look at it: only with the key.
			if (!allowed) return answer(401, { error: 'no key' });
			return answer(200, panelPage({ ui, origin: `http://127.0.0.1:${port}`, secret: shared.secret }), 'text/html');
		}
		if (req.method !== 'GET') return answer(404, { error: `no ${req.method} ${url.pathname}` });
		const file = path.normalize(path.join(ui, decodeURIComponent(url.pathname)));
		if (!file.startsWith(ui + path.sep) || !existsSync(file) || !statSync(file).isFile()) return answer(404, { error: 'not found' });
		res.writeHead(200, { ...cors, 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream' });
		createReadStream(file).pipe(res);
	});

	const listen = (at) => new Promise((resolve, reject) => {
		server.once('error', reject);
		server.listen(at, '127.0.0.1', () => (server.off('error', reject), resolve(server.address().port)));
	});
	const ours = async (at) => {
		try {
			const r = await fetch(`http://127.0.0.1:${at}/panel/hello`, { headers: { Authorization: `Bearer ${shared.secret}` } });
			return r.ok && (await r.json()).spark === true;
		} catch {
			return false;
		}
	};
	try {
		port = await listen(port); // the same, unless the tests asked for any (0)
		server.unref();
		return { origin: `http://127.0.0.1:${port}`, secret: shared.secret, serving: true, server };
	} catch (err) {
		if (err.code !== 'EADDRINUSE') throw err;
	}
	if (await ours(port)) return { origin: `http://127.0.0.1:${port}`, secret: shared.secret, serving: false, server: null };
	// Something else has the port: one of our own from now on, kept for every copy.
	port = await listen(0);
	server.unref();
	writeFileSync(shared.file, JSON.stringify({ port, secret: shared.secret }), { mode: 0o600 });
	return { origin: `http://127.0.0.1:${port}`, secret: shared.secret, serving: true, server };
}

/** Spark's window brought forward on a project (the app answers io.digitalbricks.spark://, shell/main.cjs), or a page opened in
 *  the creator's browser. */
function openInApp(link) {
	if (process.env.SPARK_NO_OPEN) return;
	const [command, args] = process.platform === 'darwin' ? ['open', [link]]
		: process.platform === 'win32' ? ['cmd', ['/c', 'start', '', link]] : ['xdg-open', [link]];
	spawn(command, args, { detached: true, stdio: 'ignore' }).unref();
}

/** The resource's _meta: what the page may load and talk to, and nothing else. */
export function panelMeta(origin) {
	return { ui: { prefersBorder: false, csp: { connectDomains: [origin], resourceDomains: [origin], baseUriDomains: [origin] } } };
}

/** The deploy's index.html, opened on Panel/App at `origin`, the bridge first. */
export function panelPage({ ui, origin, secret }) {
	const index = path.join(ui, 'index.html');
	if (!existsSync(index)) {
		return `<!doctype html><meta charset="utf-8"><body style="font:14px system-ui;color:#ecedef;background:#121317;padding:16px">`
			+ `Spark's panel is missing from this extension (${index}).</body>`;
	}
	const page = readFileSync(index, 'utf8');
	const booting = 'document.addEventListener("DOMContentLoaded", function () {';
	if (!page.includes(booting)) throw new Error(`the deploy's index.html no longer boots on DOMContentLoaded: ${index}`);
	const head = `<base href="${origin}/"><script>${bridge(origin, secret)}</script>`
		+ '<style>html, body { background: #121317 !important; } .body-scroll > #root { min-height: 0 !important; }</style>';
	return page
		.replace('<head>', `<head>${head}`)
		.replace("Noodl.Env['BaseUrl'] = '/';", `Noodl.Env['BaseUrl'] = ${JSON.stringify(origin + '/')};`)
		.replace(/(<script src="\/index-[0-9a-f]+\.js"><\/script>)/, `$1<script>window.projectData.rootComponent = ${JSON.stringify(ROOT)};</script>`)
		// The app is drawn once the host has said what to show (the tool's result), not when the page has loaded.
		.replace(booting, 'window.__sparkBoot = function () {')
		.replace(/(window\.Noodl\._viewerReact\.renderDeployed\([^)]*\);\s*)\}\);/, '$1};');
}

/** The page's side of MCP Apps, and window.sparkHost for the NodeGX app (Panel/*): tell(text), open(slug, page). */
function bridge(origin, secret) {
	return `(() => {
  const ORIGIN = ${JSON.stringify(origin)}, KEY = ${JSON.stringify(secret)};
  const hosted = window.parent !== window;
  let next = 0, booted = false;
  const waiting = new Map();
  const send = (message) => hosted && window.parent.postMessage({ jsonrpc: '2.0', ...message }, '*');
  const ask = (method, params) => new Promise((resolve, reject) => {
    const id = ++next;
    waiting.set(id, { resolve, reject });
    send({ id, method, params });
  });
  let runs = true;
  try {
    runs = new Function('return 1')() === 1;
  } catch (e) {
    runs = false;
  }
  const elsewhere = (what) => {
    // The sandbox will not let the app compile its nodes: the same panel, one click away, in the browser.
    document.body.innerHTML = '<div style="font:14px/1.5 Inter,system-ui,sans-serif;color:#ecedef;padding:16px">'
      + '<p style="margin:0 0 12px">This chat does not let Spark\u2019s panel run inside it.</p>'
      + '<button style="font:600 14px Inter,system-ui,sans-serif;min-height:44px;padding:0 16px;border:0;border-radius:8px;'
      + 'background:#f2b544;color:#1a1405;cursor:pointer">Open it in your browser</button></div>';
    document.querySelector('button').onclick = () => fetch(ORIGIN + '/app/browser', { method: 'POST',
      headers: { Authorization: 'Bearer ' + KEY, 'Content-Type': 'application/json' }, body: JSON.stringify(what) });
  };
  const boot = (what) => {
    if (booted) return;
    booted = true;
    window.__spark = { engine: ORIGIN + '/engine', token: KEY, ...what };
    const go = () => (runs ? window.__sparkBoot && window.__sparkBoot() : elsewhere(what));
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', go);
    else go();
  };
  window.sparkHost = {
    tell: (text) => ask('ui/update-model-context', { content: [{ type: 'text', text }] }).catch(() => {}),
    open: (slug, page) => fetch(ORIGIN + '/app/open', { method: 'POST', headers: { Authorization: 'Bearer ' + KEY,
      'Content-Type': 'application/json' }, body: JSON.stringify({ slug, page: page || 'project' }) }).catch(() => {})
  };
  window.addEventListener('message', (event) => {
    const m = event.data;
    if (event.source !== window.parent || !m || m.jsonrpc !== '2.0') return;
    if (m.id != null && !m.method && waiting.has(m.id)) {
      const w = waiting.get(m.id);
      waiting.delete(m.id);
      return m.error ? w.reject(m.error) : w.resolve(m.result);
    }
    if (m.method === 'ui/notifications/tool-result') {
      const r = m.params || {};
      const panel = r.structuredContent && r.structuredContent.panel;
      const said = (r.content || []).map((c) => c.text || '').join(' ');
      return boot(panel && !r.isError ? panel : { problem: said || 'Claude did not say what to show.' });
    }
    if (m.id != null && m.method) send({ id: m.id, result: {} }); // a teardown or a ping: nothing to keep
  });
  if (hosted) {
    ask('ui/initialize', { protocolVersion: ${JSON.stringify(PROTOCOL)}, appInfo: { name: 'Spark', version: '0.1.0' },
      appCapabilities: { availableDisplayModes: ['inline', 'fullscreen'] } })
      .then(() => send({ method: 'ui/notifications/initialized', params: {} })).catch(() => {});
    let last = 0;
    const measure = () => {
      const drawn = document.querySelector('#root > *');
      const height = Math.ceil(drawn ? drawn.getBoundingClientRect().height : document.body.scrollHeight);
      if (height && height !== last) send({ method: 'ui/notifications/size-changed', params: { height: (last = height) } });
    };
    new MutationObserver(measure).observe(document.documentElement, { subtree: true, childList: true, attributes: true });
    setInterval(measure, 500);
    setTimeout(() => boot({ problem: 'Claude did not say what to show.' }), 20000);
  } else {
    // Opened in a browser (/panel.html?token=…&view=…&slug=…): what to show is in its address.
    const q = new URLSearchParams(location.search);
    boot({ view: q.get('view'), slug: q.get('slug'), file: q.get('file') || '' });
  }
})();`;
}
