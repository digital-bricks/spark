// Spark webinars: 21 to about 1,000 people. One Durable Object a webinar (`Webinar`), under the
// calls relay's Worker (calls/worker.js routes here first).
//
// Who is in it:
//   the host       Spark (HOST_KEY made the webinar; the host's own key for it is what its page shows the relay)
//   the panel      up to two more on stage, by the panel link (one key for the panel, each with their name)
//   attendees      anyone with the join link who registers (a name; an email only if the host asks, with its reason).
//                  They receive only: the stage's sound and pictures through Cloudflare's SFU, the chat, the Q&A, the
//                  polls. The host may invite one of them to speak (sound only) and take it back.
//
//   POST /webinars                     Authorization: Bearer <HOST_KEY>  {title, starts?, hours?, email?, record?, by?}
//                                      -> {id, host, panel, link, panelLink, expires}
//   GET  /w/<id>                       the page, every role (attendee by default; #host=, #panel= for the stage)
//   GET  /wr/<id>                      the replay, shared sealed after the webinar (#k=<the replay's key>)
//   GET  /webinars/own                 an activity poll's own page for each attendee (sandboxed, as the lesson's /own)
//   GET  /webinars/shim.js, pack.js    the activity contract (room/web/shim.js), the sealed pack's reader (room/web/pack.js)
//   GET  /webinars/<id>/info           {title, starts, state, email, record, by}
//   POST /webinars/<id>/register       {name, email?, consent?} -> {token, id}
//   GET  /webinars/<id>/registrants    host: who registered (names; emails only when the host asked for them)
//   GET  /webinars/<id>/ws             ?host=<key> | ?panel=<key>&id=&name= | ?t=<registration token>
//   POST|PUT /webinars/<id>/sfu/<op>   Authorization: Bearer <member key>: the SFU, as a call's (an attendee may only
//                                      pull from the stage, and send one microphone while invited to speak)
//   /webinars/<id>/pack[/<gen>[/<part>]]  the replay, sealed by Spark (the lesson pack's protocol, room/relay/share.mjs)
//
// Scale (§2j): everything goes through this one object, so it is built to stay well under its limits: the chat goes
// out in batches every 300 ms, a poll's results at most once a second, and nothing an attendee sends is passed on
// one by one. Outgoing WebSocket messages are not billed by Cloudflare; incoming ones count 20 to a request.
import { DurableObject } from 'cloudflare:workers';
import PAGE from './webinar.html';
import REPLAY from './webinar-replay.html';
import SHIM_JS from '../room/web/shim.js';
import PACK_JS from '../room/web/pack.js';
import OWN_HTML from '../room/web/own.html';
import { OWN_CSP } from '../room/relay/lesson.mjs';
import { sfuBody, sfuAnswer } from './sfu-body.mjs';

const WID = /^[A-Za-z0-9_-]{22}$/;
const MAX_AUDIENCE = 1000; // the agreed size of one object (§2j: sharding is written down, built when the numbers ask)
const MAX_WAITING = 200; // who waits for a place once the audience is full; past it, "full" as before
const HOLD = 20e3; // a place is kept this long for the one let in from the waiting list (their page connects again), and for
// an attendee whose socket closed while others wait (a page opened again, a network's hiccup)
const MAX_REGISTERED = 5000;
const STAGE_MAX = 3; // the host and two panelists: three cameras at most
const CHAT_EVERY = 300;
const RESULTS_EVERY = 1000;
const RECENT_CHAT = 200; // what a page that comes late (or reloads) is given
const TTL_DEFAULT = 7 * 24 * 3600e3;
const TTL_MAX = 30 * 24 * 3600e3;
const KEEP_AFTER_END = 30 * 24 * 3600e3; // an ended webinar keeps its host's hash this long, to share its replay
const PACK_MAX_DAYS = 90;
const PART_MAX = 95 * 1024 * 1024;
const PACK_MAX = 100 * 1024 * 1024;
const CHUNK = 120 * 1024;
const PACK_PART = /^[a-z0-9-]{1,24}$/, PACK_GEN = /^[A-Za-z0-9_-]{8,32}$/;
const SFU_OPS = /^sessions\/([A-Za-z0-9_-]{1,128})\/(tracks\/new|tracks\/update|tracks\/close|renegotiate)$/;
const MAX_MESSAGE = 1_000_000; // an activity poll's page (900 KB at most), a snapshot of a presented page (300 KB)
const EMAIL = /^[^\s@]{1,64}@[^\s@]{1,190}\.[^\s@]{2,}$/;

/** The audience one webinar takes: 1,000, or WEBINAR_MAX (a drive's, to fill a webinar with a handful). */
const maxAudience = (env) => { const n = Number(env && env.WEBINAR_MAX); return Number.isInteger(n) && n > 0 && n < MAX_AUDIENCE ? n : MAX_AUDIENCE; };

const cors = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Headers': 'Authorization, Content-Type', 'Access-Control-Allow-Methods': 'GET, POST, PUT, DELETE, OPTIONS' };
const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store', ...cors } });
const text = (body, type, extra = {}) => new Response(body, { headers: { 'Content-Type': type, 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', ...extra } });
const bearer = (request) => (request.headers.get('Authorization') || '').replace(/^Bearer\s+/i, '');
const b64url = (bytes) => btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const random = (n) => b64url(crypto.getRandomValues(new Uint8Array(n)));
const sha256 = async (s) => b64url(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s))));
const sha256hex = async (s) => [...new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s)))].map((b) => b.toString(16).padStart(2, '0')).join('');
function same(a, b) {
	if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
	let d = 0;
	for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
	return d === 0;
}
const clean = (s, n) => String(s == null ? '' : s).replace(/[\u0000-\u001f\u007f]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, n);
const sfuKeys = (env) => Boolean(env.REALTIME_APP_ID && env.REALTIME_APP_TOKEN);

// The page: its own script and style; the SFU through this relay; frames: an activity's own page (/webinars/own) and a
// presented page's snapshot (srcdoc, sandboxed with nothing allowed), whose pictures and fonts may come from anywhere
const pageCsp = (host) => `default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https: data:; font-src https: data:; connect-src 'self' wss://${host} ws://${host}; media-src blob: mediastream:; img-src 'self' https: data: blob:; frame-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`;
// An activity poll's own page may be framed by the relay's page and by Spark's own copy of it (app://call)
const WOWN_CSP = OWN_CSP.replace("frame-ancestors 'self'", "frame-ancestors 'self' app:");

/** The relay's answer for a webinar path, or null when it is not one. */
export async function webinarRoute(request, env) {
	const url = new URL(request.url);
	const parts = url.pathname.split('/').filter(Boolean);
	const get = ['GET', 'HEAD'].includes(request.method);
	if (get && parts[0] === 'w' && parts.length === 2 && WID.test(parts[1])) {
		return text(PAGE, 'text/html; charset=utf-8', { 'Content-Security-Policy': pageCsp(url.host), 'Permissions-Policy': 'camera=(self), microphone=(self), display-capture=(self)' });
	}
	if (get && parts[0] === 'wr' && parts.length === 2 && WID.test(parts[1])) {
		return text(REPLAY, 'text/html; charset=utf-8', { 'Content-Security-Policy': `default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; media-src blob:; img-src 'self' https: data: blob:; frame-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'` });
	}
	if (parts[0] !== 'webinars') return null;
	if (get && parts.length === 2 && parts[1] === 'own') return text(OWN_HTML, 'text/html; charset=utf-8', { 'Content-Security-Policy': WOWN_CSP });
	if (get && parts.length === 2 && parts[1] === 'shim.js') return text(SHIM_JS, 'text/javascript; charset=utf-8', cors);
	if (get && parts.length === 2 && parts[1] === 'pack.js') return text(PACK_JS, 'text/javascript; charset=utf-8', cors);
	if (request.method === 'POST' && parts.length === 1) return make(request, env, url);
	if (parts.length < 3 || !WID.test(parts[1])) return json({ error: 'not found' }, 404);
	if (!env.WEBINARS) return json({ error: 'this relay has no webinars (redeploy it)' }, 501);
	if (parts[2] === 'ws' && request.headers.get('Upgrade') !== 'websocket') return json({ error: 'a WebSocket' }, 426);
	return env.WEBINARS.get(env.WEBINARS.idFromName(parts[1])).fetch(request);
}

async function make(request, env, url) {
	if (!env.HOST_KEY || !same(bearer(request), env.HOST_KEY)) return json({ error: 'not Spark: this relay makes webinars for its owner only' }, 401);
	if (!env.WEBINARS) return json({ error: 'this relay has no webinars (redeploy it)' }, 501);
	let body = {};
	try { body = await request.json(); } catch {}
	const title = clean(body.title, 120);
	if (!title) return json({ error: 'title: what the webinar is' }, 400);
	const starts = Date.parse(body.starts || '') || 0;
	const hours = Math.min(TTL_MAX / 3600e3, Math.max(1, Number(body.hours) || TTL_DEFAULT / 3600e3));
	const expires = Math.min(Date.now() + TTL_MAX, Math.max(starts, Date.now()) + hours * 3600e3);
	const id = random(16), host = random(24), panel = random(18);
	await env.WEBINARS.get(env.WEBINARS.idFromName(id)).make({
		id, title, starts, expires, email: body.email === true, record: body.record !== false, by: clean(body.by, 60),
		host: await sha256(host), panel: await sha256(panel)
	});
	const link = `${url.origin}/w/${id}`;
	return json({ id, host, panel, link, panelLink: `${link}#panel=${panel}`, expires: new Date(expires).toISOString(), audience: maxAudience(env), stage: STAGE_MAX, sfu: sfuKeys(env) }, 201);
}

/**
 * One webinar. Sockets are accepted with the hibernation API: a thousand people listening cost no duration while
 * nothing is said. What must outlive a sleep is in storage; what is being batched (the chat of the last 300 ms, the
 * poll results not yet sent) is in memory, and flushed by a timer, which keeps the object awake until it has gone.
 *
 * Sockets are tagged by role (`host`, `panel`, `att`), `id:<id>`, and `stage` for the host and the panel. An attendee's
 * id is the first 12 characters of their registration token's hash: their page keeps the token, a reload is the
 * same person (its old socket closed, 4000).
 */
export class Webinar extends DurableObject {
	constructor(ctx, env) {
		super(ctx, env);
		this.env = env;
		ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair('ping', 'pong'));
		this.mem = null; // loaded from storage on first use (after a sleep, again)
		this.out = { chat: [], del: [], qa: new Map(), timer: 0 };
		this.resultsAt = 0; this.resultsTimer = 0; this.dirtyPolls = new Set();
		this.holds = new Map(); // id -> until: places kept for those just let in from the waiting list
		this.holdTimer = 0;
	}

	async make(w) {
		await this.ctx.storage.put({ w: { ...w, state: 'lobby', made: Date.now() }, settings: { slow: 0, links: false, chat: true }, chat: [], qa: {}, polls: {}, speaker: null, snap: null });
		await this.ctx.storage.setAlarm(w.expires);
	}

	async load() {
		if (this.mem) return this.mem;
		const got = Object.fromEntries(await this.ctx.storage.get(['w', 'settings', 'chat', 'qa', 'polls', 'speaker', 'snap', 'kept', 'viewer']));
		this.mem = { w: got.w || null, settings: got.settings || { slow: 0, links: false, chat: true }, chat: got.chat || [], qa: got.qa || {}, polls: got.polls || {}, speaker: got.speaker || null, snap: got.snap || null, kept: got.kept || null, viewer: got.viewer || null };
		return this.mem;
	}
	async save(...keys) {
		const m = await this.load();
		const put = {};
		for (const k of keys) put[k] = m[k];
		await this.ctx.storage.put(put);
	}

	async alarm() {
		const m = await this.load();
		const pack = await this.ctx.storage.get('pack');
		if (pack && pack.expires <= Date.now()) await this.dropPack();
		const keep = Math.max(m.kept ? m.kept.until : 0, pack && pack.expires > Date.now() ? pack.expires : 0);
		if (m.w && m.w.state !== 'ended' && m.w.expires <= Date.now()) return this.end('the webinar link has expired');
		if (keep > Date.now()) return this.ctx.storage.setAlarm(keep);
		for (const ws of this.ctx.getWebSockets()) { try { ws.close(1000, 'gone'); } catch {} }
		await this.ctx.storage.deleteAll();
		this.mem = null;
	}

	// ------------------------------------------------------------------------------------------------ who is who
	who(ws) {
		const tags = this.ctx.getTags(ws);
		const id = (tags.find((t) => t.startsWith('id:')) || '').slice(3);
		return id ? { id, role: tags[0], stage: tags.includes('stage') } : null;
	}
	att(ws) { try { return ws.deserializeAttachment() || {}; } catch { return {}; } }
	setAtt(ws, more) { try { ws.serializeAttachment({ ...this.att(ws), ...more }); } catch {} }
	sockets(id) { return this.ctx.getWebSockets('id:' + id); }
	stageSockets() { return this.ctx.getWebSockets('stage'); }
	audience(gone = null) { return new Set(this.ctx.getWebSockets('att').filter((ws) => ws !== gone).map((ws) => (this.who(ws) || {}).id).filter(Boolean)); }

	// The waiting list (§2j): past the audience's size, a registered attendee's socket is kept without a part in the
	// webinar (tagged wait, no id: tag, so who() is null and nothing of the webinar is sent to it). When a place is
	// free, the first in line is told, their place held for HOLD, and their page connects again as an attendee.
	waiting(gone = null) { // (one let in has no id any more: their socket may take a moment to close)
		return this.ctx.getWebSockets('wait').filter((ws) => ws !== gone).map((ws) => ({ ws, ...this.att(ws) })).filter((x) => x.id).sort((a, b) => a.at - b.at);
	}
	held(but = '') { const now = Date.now(); let n = 0; for (const [id, until] of this.holds) { if (until <= now) this.holds.delete(id); else if (id !== but) n++; } return n; }
	admit(gone = null) {
		const line = this.waiting(gone);
		let free = maxAudience(this.env) - this.audience(gone).size - this.held();
		while (free > 0 && line.length) {
			const next = line.shift();
			this.holds.set(next.id, Date.now() + HOLD);
			try { next.ws.serializeAttachment({}); next.ws.send(JSON.stringify({ type: 'admitted' })); next.ws.close(4003, 'admitted'); } catch {}
			free--;
		}
		line.forEach((x, i) => { try { x.ws.send(JSON.stringify({ type: 'waiting', place: i + 1, of: line.length })); } catch {} });
		// a place held for someone who did not come back goes to the next in line
		if (this.held() && !this.holdTimer) this.holdTimer = setTimeout(() => { this.holdTimer = 0; this.admit(); }, Math.max(500, Math.min(...this.holds.values()) - Date.now() + 300));
	}
	tell(sockets, msg) {
		const s = typeof msg === 'string' ? msg : JSON.stringify(msg);
		for (const ws of sockets) { try { ws.send(s); } catch {} }
	}
	everyone() { return this.ctx.getWebSockets().filter((ws) => this.who(ws)); }

	/** Who is on the stage now (the host, the panel, an attendee invited to speak) and what each sends on the SFU. */
	stage(gone = null) {
		const m = this.mem, list = [];
		for (const ws of [...this.stageSockets(), ...(m.speaker ? this.sockets(m.speaker.id) : [])]) {
			const w = this.who(ws), a = this.att(ws);
			if (!w || ws === gone || list.some((x) => x.id === w.id)) continue;
			list.push({ id: w.id, role: w.role, name: a.name || '', ...(a.pub ? { session: a.pub.session, tracks: a.pub.tracks } : {}), ...(a.muted ? { muted: true } : {}) });
		}
		return { type: 'stage', list, speaker: m.speaker };
	}
	sayStage(gone = null) { this.tell(this.everyone().filter((s) => s !== gone), this.stage(gone)); }

	// ------------------------------------------------------------------------------------------------ requests
	async fetch(request) {
		const url = new URL(request.url);
		const [, , , what, ...rest] = url.pathname.split('/');
		if (request.method === 'OPTIONS') return new Response(null, { status: 204, headers: cors });
		const m = await this.load();
		if (what === 'pack') return this.packRequest(request, rest);
		if (!m.w) return json({ error: 'no such webinar (ended, or the link is wrong)' }, 404);
		if (what === 'info' && request.method === 'GET') {
			const w = m.w;
			return json({ title: w.title, starts: w.starts ? new Date(w.starts).toISOString() : null, state: w.state, email: w.email, record: w.record, by: w.by, full: this.audience().size + this.held() >= maxAudience(this.env), waiting: this.waiting().length });
		}
		if (what === 'register' && request.method === 'POST') return this.register(request);
		if (what === 'registrants' && request.method === 'GET') {
			if (!same(await sha256(bearer(request)), m.w.host)) return json({ error: 'not the host' }, 403);
			if (m.w.state === 'ended') return json({ error: 'the webinar has ended: the relay keeps no registration (Spark has them)' }, 410);
			const list = [];
			for (const [, r] of await this.ctx.storage.list({ prefix: 'reg:' })) list.push({ name: r.n, ...(r.e ? { email: r.e } : {}), at: new Date(r.at).toISOString() });
			return json({ list: list.sort((a, b) => a.at.localeCompare(b.at)), email: m.w.email });
		}
		if (what === 'sfu') return this.sfu(request, rest.join('/'));
		if (what === 'ws') return this.connect(url);
		return json({ error: 'not found' }, 404);
	}

	async register(request) {
		const m = this.mem;
		if (m.w.state === 'ended') return json({ error: 'this webinar has ended' }, 410);
		let body = {};
		try { body = await request.json(); } catch {}
		const name = clean(body.name, 60);
		if (!name) return json({ error: 'your name, as it will show with what you write' }, 400);
		let email = '';
		if (m.w.email) {
			email = clean(body.email, 254).toLowerCase();
			if (!EMAIL.test(email)) return json({ error: 'your email address' }, 400);
			if (body.consent !== true) return json({ error: 'the consent to keep your email for this webinar' }, 400);
		}
		const n = (await this.ctx.storage.get('regs')) || 0;
		if (n >= MAX_REGISTERED) return json({ error: 'registration is full' }, 409);
		const token = random(18), hash = await sha256(token);
		await this.ctx.storage.put({ ['reg:' + hash]: { n: name, ...(email ? { e: email } : {}), at: Date.now() }, regs: n + 1 });
		return json({ token, id: hash.slice(0, 12), name }, 201);
	}

	async connect(url) {
		const m = this.mem, q = url.searchParams;
		if (m.w.state === 'ended') return json({ error: 'this webinar has ended' }, 410);
		let role, id, name;
		if (q.get('host')) {
			if (!same(await sha256(q.get('host')), m.w.host)) return json({ error: 'not the host' }, 403);
			role = 'host'; id = 'host'; name = clean(q.get('name'), 60) || m.w.by || 'Host';
		} else if (q.get('panel')) {
			if (!same(await sha256(q.get('panel')), m.w.panel)) return json({ error: 'not the panel' }, 403);
			const given = q.get('id') || '';
			if (!/^[A-Za-z0-9_-]{8,32}$/.test(given)) return json({ error: 'id' }, 400);
			role = 'panel'; id = 'p-' + given; name = clean(q.get('name'), 60) || 'Panelist';
		} else {
			const t = q.get('t') || '';
			const hash = t.length >= 16 && t.length <= 64 ? await sha256(t) : '';
			const reg = hash ? await this.ctx.storage.get('reg:' + hash) : null;
			if (!reg) return json({ error: 'register first' }, 403);
			role = 'att'; id = hash.slice(0, 12); name = reg.n;
		}
		const [client, server] = Object.values(new WebSocketPair());
		const refuse = (code, why, msg) => {
			this.ctx.acceptWebSocket(server, ['refused']);
			server.send(JSON.stringify(msg));
			server.close(code, why);
			return new Response(null, { status: 101, webSocket: client });
		};
		if (role === 'att' && (await this.ctx.storage.get('out:' + id))) return refuse(4002, 'removed', { type: 'removed' });
		if (role === 'att' && !this.audience().has(id)) {
			const max = maxAudience(this.env);
			if (this.holds.get(id) > Date.now()) this.holds.delete(id); // let in from the waiting list: this is their place
			else if (this.audience().size + this.held(id) >= max) {
				const line = this.waiting().filter((x) => x.id !== id);
				if (line.length >= MAX_WAITING) return refuse(4001, 'full', { type: 'full', max });
				for (const old of this.ctx.getWebSockets('w:' + id)) { try { old.close(4000, 'opened elsewhere'); } catch {} }
				this.ctx.acceptWebSocket(server, ['wait', 'w:' + id]);
				server.serializeAttachment({ id, at: Date.now() });
				server.send(JSON.stringify({ type: 'waiting', place: line.length + 1, of: line.length + 1, title: m.w.title }));
				this.countSoon();
				return new Response(null, { status: 101, webSocket: client });
			}
		}
		if (role === 'panel') {
			const panel = new Set(this.ctx.getWebSockets('panel').map((ws) => (this.who(ws) || {}).id).filter((x) => x && x !== id));
			if (panel.size >= STAGE_MAX - 1) return refuse(4001, 'stage full', { type: 'full', stage: STAGE_MAX });
		}
		for (const old of this.sockets(id)) { try { old.close(4000, 'opened elsewhere'); } catch {} }
		const member = random(16);
		this.ctx.acceptWebSocket(server, role === 'att' ? ['att', 'id:' + id] : [role, 'id:' + id, 'stage']);
		const until = role === 'att' ? (await this.ctx.storage.get('to:' + id)) || 0 : 0;
		server.serializeAttachment({ member, name, last: 0, ...(until > Date.now() ? { until } : {}) });
		const w = m.w;
		server.send(JSON.stringify({
			type: 'hello', you: { id, role, name }, member, sfu: sfuKeys(this.env),
			webinar: { title: w.title, starts: w.starts ? new Date(w.starts).toISOString() : null, state: w.state, record: w.record, by: w.by, email: w.email, started: w.started || null },
			settings: m.settings, chat: m.chat.slice(-RECENT_CHAT), qa: Object.values(m.qa).map((x) => this.qaView(x, id)),
			polls: Object.values(m.polls).map((p) => this.pollView(p, id, role !== 'att')), snap: m.snap, n: this.audience().size,
			htmls: Object.fromEntries(Object.values(m.polls).filter((p) => p.open && p.html).map((p) => [p.pid, p.html])),
			...(until > Date.now() ? { until } : {}), ...(m.speaker && m.speaker.id === id ? { invited: true } : {})
		}));
		server.send(JSON.stringify(this.stage()));
		if (role !== 'att') { this.sayStage(); this.hands(); }
		else this.countSoon();
		return new Response(null, { status: 101, webSocket: client });
	}

	// ------------------------------------------------------------------------------------------------ the SFU
	/** As a call's (calls/worker.js Room.sfu), for a member of this webinar: the stage publishes, an attendee pulls from
	 *  the stage only, and publishes one microphone only while the host has invited them to speak. */
	async sfu(request, op) {
		if (!sfuKeys(this.env)) return json({ error: 'this relay has no SFU (REALTIME_APP_ID, REALTIME_APP_TOKEN)' }, 501);
		const key = bearer(request);
		const ws = key ? this.everyone().find((s) => same(key, this.att(s).member || '')) : null;
		if (!ws) return json({ error: 'not a member of this webinar' }, 403);
		const me = this.who(ws), a = this.att(ws), m = this.mem;
		let body = {};
		const t = await request.text();
		if (t.length > 200_000) return json({ error: 'too large' }, 413);
		try { body = t ? JSON.parse(t) : {}; } catch { return json({ error: 'not JSON' }, 400); }
		let method, kind = op;
		if (op === 'sessions/new') method = 'POST';
		else {
			const g = SFU_OPS.exec(op);
			if (!g) return json({ error: 'not an operation of the SFU this relay passes on' }, 404);
			if (!(a.sfu || []).includes(g[1])) return json({ error: 'not your session' }, 403);
			method = g[2] === 'tracks/new' ? 'POST' : 'PUT';
			kind = g[2];
			const tracks = Array.isArray(body.tracks) ? body.tracks : [];
			if (tracks.length > 64) return json({ error: 'at most 64 tracks at once' }, 400);
			if (g[2] === 'tracks/new') {
				const stage = new Set(this.stage().list.filter((x) => x.id !== me.id && x.session).map((x) => x.session));
				for (const tr of tracks) {
					if (tr && tr.location === 'remote' && !stage.has(tr.sessionId)) return json({ error: 'not a session on this stage' }, 403);
					if (tr && tr.location === 'local' && !me.stage) {
						const speaking = m.speaker && m.speaker.id === me.id;
						if (!speaking || tracks.filter((x) => x.location === 'local').length > 1 || !/^mic-/.test(String(tr.trackName || ''))) return json({ error: 'an attendee sends only their microphone, and only when invited to speak' }, 403);
					}
				}
			}
		}
		const base = (this.env.REALTIME_API || 'https://rtc.live.cloudflare.com').replace(/\/$/, '');
		let res;
		try {
			const sent = sfuBody(kind, body); // as a call's: Cloudflare's schema, no body on a bare sessions/new
			if (sent.error) return json({ error: sent.error }, 400);
			res = await fetch(`${base}/v1/apps/${this.env.REALTIME_APP_ID}/${op}`, { method, headers: { Authorization: `Bearer ${this.env.REALTIME_APP_TOKEN}`, ...(sent.body !== undefined ? { 'Content-Type': 'application/json' } : {}) }, ...(sent.body !== undefined ? { body: sent.body } : {}) });
		} catch (e) {
			return json({ error: 'the SFU did not answer: ' + String(e.message || e) }, 502);
		}
		const out = sfuAnswer(kind, await res.text()); // a track's own error, as the pages read it (calls/sfu-body.mjs)
		if (op === 'sessions/new' && res.ok) {
			try { const sid = JSON.parse(out).sessionId; if (typeof sid === 'string') this.setAtt(ws, { sfu: [...(a.sfu || []), sid].slice(-3) }); } catch {}
		}
		return new Response(out, { status: res.status, headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store', ...cors } });
	}

	// ------------------------------------------------------------------------------------------------ messages
	async webSocketMessage(ws, message) {
		if (typeof message !== 'string' || message.length > MAX_MESSAGE) return;
		const me = this.who(ws);
		if (!me) return;
		let msg;
		try { msg = JSON.parse(message); } catch { return; }
		if (!msg || typeof msg !== 'object' || typeof msg.type !== 'string') return;
		const m = await this.load();
		if (!m.w) return;
		const host = me.role === 'host', stage = me.stage, a = this.att(ws);
		if (me.role === 'att' && message.length > 4000) return; // an attendee says short things
		switch (msg.type) {
			case 'chat': {
				if (!m.settings.chat && !stage) return;
				const t = clean(msg.text, 500);
				if (!t) return;
				const now = Date.now();
				if (!stage) {
					if (a.until && a.until > now) return ws.send(JSON.stringify({ type: 'timeout', until: a.until }));
					if (m.settings.slow && now - (a.last || 0) < m.settings.slow * 1000) return ws.send(JSON.stringify({ type: 'slow', wait: Math.ceil((m.settings.slow * 1000 - (now - a.last)) / 1000) }));
					if (now - (a.last || 0) < 700) return; // a page that sends faster than a person types
				}
				this.setAtt(ws, { last: now });
				const line = { mid: random(6), id: me.id, role: me.role, name: a.name || '', text: t, at: now };
				m.chat.push(line);
				if (m.chat.length > RECENT_CHAT * 2) m.chat = m.chat.slice(-RECENT_CHAT);
				this.out.chat.push(line);
				return this.flushSoon();
			}
			case 'del': { // a line taken down: the host's and the panel's
				if (!stage || typeof msg.mid !== 'string') return;
				m.chat = m.chat.filter((l) => l.mid !== msg.mid);
				this.out.del.push(msg.mid);
				return this.flushSoon();
			}
			case 'timeout': { // an attendee kept from the chat for some minutes (0: let back)
				if (!stage || typeof msg.who !== 'string') return;
				const until = Math.min(60, Math.max(0, Number(msg.minutes) || 0)) * 60e3;
				const at = until ? Date.now() + until : 0;
				if (at) await this.ctx.storage.put('to:' + msg.who, at); else await this.ctx.storage.delete('to:' + msg.who);
				for (const s of this.sockets(msg.who)) { this.setAtt(s, { until: at }); try { s.send(JSON.stringify({ type: 'timeout', until: at })); } catch {} }
				if (at && msg.clear === true) { // and what they wrote, taken down
					this.out.del.push(...m.chat.filter((l) => l.id === msg.who).map((l) => l.mid));
					m.chat = m.chat.filter((l) => l.id !== msg.who);
				}
				this.tell(this.stageSockets(), { type: 'timed-out', who: msg.who, until: at, name: this.nameOf(msg.who) });
				return this.flushSoon();
			}
			case 'remove': { // an attendee out of the webinar (their registration kept out)
				if (!host || typeof msg.who !== 'string' || !/^[A-Za-z0-9_-]{12}$/.test(msg.who)) return;
				await this.ctx.storage.put('out:' + msg.who, true);
				if (m.speaker && m.speaker.id === msg.who) { m.speaker = null; await this.save('speaker'); }
				for (const s of this.sockets(msg.who)) { try { s.send(JSON.stringify({ type: 'removed' })); s.close(4002, 'removed'); } catch {} }
				return this.sayStage();
			}
			case 'settings': {
				if (!stage) return;
				const s = msg.settings || {};
				if ('slow' in s) m.settings.slow = Math.min(120, Math.max(0, Math.round(Number(s.slow) || 0)));
				if ('links' in s) m.settings.links = s.links === true;
				if ('chat' in s) m.settings.chat = s.chat !== false;
				await this.save('settings');
				return this.tell(this.everyone(), { type: 'settings', settings: m.settings });
			}
			case 'start': case 'end': {
				if (!host) return;
				if (msg.type === 'end') return this.end('the host ended the webinar');
				if (m.w.state === 'live') return;
				m.w.state = 'live'; m.w.started = Date.now();
				await this.save('w');
				return this.tell(this.everyone(), { type: 'state', state: 'live', started: m.w.started });
			}
			case 'pub': { // what a page sends on the SFU: the stage's, or the invited attendee's microphone
				if (typeof msg.session !== 'string' || !(a.sfu || []).includes(msg.session)) return;
				const speaking = m.speaker && m.speaker.id === me.id;
				if (!stage && !speaking) return;
				const tracks = {};
				for (const k of stage ? ['mic', 'cam', 'screen', 'screenAudio'] : ['mic']) if (typeof (msg.tracks || {})[k] === 'string') tracks[k] = msg.tracks[k].slice(0, 64);
				this.setAtt(ws, { pub: { session: msg.session, tracks }, muted: msg.muted === true });
				return this.sayStage();
			}
			case 'hand': {
				if (me.role !== 'att') return;
				this.setAtt(ws, { hand: msg.up === true ? Date.now() : 0 });
				return this.hands();
			}
			case 'invite': { // one attendee at a time may speak (their microphone only)
				if (!host || typeof msg.who !== 'string') return;
				const to = this.sockets(msg.who).filter((s) => this.who(s).role === 'att');
				if (!to.length) return;
				if (m.speaker && m.speaker.id !== msg.who) this.uninvite(m.speaker.id);
				m.speaker = { id: msg.who, name: this.att(to[0]).name || '', at: Date.now(), accepted: false };
				for (const s of to) this.setAtt(s, { hand: 0 });
				await this.save('speaker');
				this.tell(to, { type: 'invited' });
				this.hands();
				return this.sayStage();
			}
			case 'accept': case 'decline': {
				if (!m.speaker || m.speaker.id !== me.id) return;
				if (msg.type === 'accept') m.speaker.accepted = true; else { m.speaker = null; for (const s of this.sockets(me.id)) this.setAtt(s, { pub: null }); }
				await this.save('speaker');
				this.tell(this.stageSockets(), { type: msg.type === 'accept' ? 'accepted' : 'declined', who: me.id, name: a.name || '' });
				return this.sayStage();
			}
			case 'uninvite': {
				if (!(host || (m.speaker && m.speaker.id === me.id)) || !m.speaker) return;
				this.uninvite(m.speaker.id);
				m.speaker = null;
				await this.save('speaker');
				return this.sayStage();
			}
			case 'q': { // a question for the Q&A
				const t = clean(msg.text, 300);
				if (!t) return;
				const now = Date.now();
				if (!stage && now - (a.lastQ || 0) < 5000) return ws.send(JSON.stringify({ type: 'slow', wait: 5, q: true }));
				if (!stage && a.until && a.until > now) return ws.send(JSON.stringify({ type: 'timeout', until: a.until }));
				if (Object.keys(m.qa).length >= 1000) return; // a webinar's Q&A has room for a thousand questions
				this.setAtt(ws, { lastQ: now });
				const qid = random(6);
				m.qa[qid] = { qid, id: me.id, name: a.name || '', text: t, at: now, voters: [], answered: false };
				this.out.qa.set(qid, true);
				return this.flushSoon();
			}
			case 'vote': {
				const x = m.qa[msg.qid];
				if (!x || x.gone || x.id === me.id) return;
				const i = x.voters.indexOf(me.id);
				if (msg.up === false) { if (i >= 0) x.voters.splice(i, 1); } else if (i < 0) x.voters.push(me.id);
				this.out.qa.set(x.qid, true);
				return this.flushSoon();
			}
			case 'answered': case 'qdel': {
				if (!stage) return;
				const x = m.qa[msg.qid];
				if (!x) return;
				if (msg.type === 'answered') x.answered = msg.on !== false; else x.gone = true;
				this.out.qa.set(x.qid, true);
				return this.flushSoon();
			}
			case 'poll': { // a poll opened: options, or an activity each attendee does on their own screen
				if (!host) return;
				const p = this.makePoll(msg.poll || {});
				if (!p) return ws.send(JSON.stringify({ type: 'error', what: 'poll', why: 'a poll is a question and 2 to 8 answers, or an activity\'s page (900 KB at most)' }));
				m.polls[p.pid] = p;
				await this.ctx.storage.put('polls', m.polls);
				return this.tell(this.everyone(), { type: 'poll', poll: this.pollView(p, null, false), html: p.html || undefined });
			}
			case 'poll-close': {
				if (!host || !m.polls[msg.pid]) return;
				const p = m.polls[msg.pid];
				p.open = false; p.closed = Date.now();
				await this.ctx.storage.put('polls', m.polls);
				this.dirtyPolls.add(p.pid);
				this.resultsNow();
				return this.tell(this.everyone(), { type: 'poll-close', pid: p.pid });
			}
			case 'answer': { // an attendee's answer: a choice, or what the activity reported (latest per item)
				const p = m.polls[msg.pid];
				if (!p || !p.open || me.role !== 'att') return;
				if (p.kind === 'options') {
					const c = Number(msg.choice);
					if (!Number.isInteger(c) || c < 0 || c >= p.options.length) return;
					p.answers[me.id] = c;
				} else {
					const r = msg.r || {};
					const key = clean(r.id || r.prompt || '?', 80);
					const mine = p.answers[me.id] || (p.answers[me.id] = {});
					if (!(key in mine) && Object.keys(mine).length >= 50) return;
					mine[key] = { ok: r.ok === true, given: clean(typeof r.given === 'string' ? r.given : JSON.stringify(r.given ?? ''), 60) };
					if (!p.items.includes(key) && p.items.length < 50) p.items.push(key);
				}
				this.dirtyPolls.add(p.pid);
				return this.resultsSoon();
			}
			case 'snap': { // the presented page as it looks now (scripts never run where it is shown)
				if (!stage || typeof msg.html !== 'string' || msg.html.length > 300_000) return;
				m.snap = { html: msg.html, sx: Number(msg.sx) || 0, sy: Number(msg.sy) || 0, w: Number(msg.w) || 0, h: Number(msg.h) || 0, by: me.id, title: clean(msg.title, 120), at: Date.now(), v: (m.snap && m.snap.v || 0) + 1 };
				this.tell(this.everyone().filter((s) => s !== ws), { type: 'snap', snap: m.snap });
				if (!this.snapSaved || Date.now() - this.snapSaved > 5000) { this.snapSaved = Date.now(); await this.save('snap'); }
				return;
			}
			case 'snap-off': {
				if (!stage) return;
				m.snap = null;
				await this.save('snap');
				return this.tell(this.everyone(), { type: 'snap', snap: null });
			}
			case 'hello': return; // a page's own: nothing to pass on
		}
	}

	uninvite(id) {
		for (const s of this.sockets(id)) { this.setAtt(s, { pub: null }); try { s.send(JSON.stringify({ type: 'uninvited' })); } catch {} }
	}
	nameOf(id) { const s = this.sockets(id)[0]; return s ? this.att(s).name || '' : ''; }

	/** The raised hands, for the stage: who would like to speak, the earliest first. */
	hands() {
		const list = this.ctx.getWebSockets('att').map((ws) => ({ w: this.who(ws), a: this.att(ws) })).filter((x) => x.w && x.a.hand).sort((x, y) => x.a.hand - y.a.hand).slice(0, 100).map((x) => ({ id: x.w.id, name: x.a.name || '' }));
		this.tell(this.stageSockets(), { type: 'hands', list, n: this.audience().size });
	}

	makePoll(p) {
		const pid = random(6);
		if (p.kind === 'activity') {
			if (typeof p.html !== 'string' || !p.html || p.html.length > 900 * 1024) return null;
			return { pid, kind: 'activity', title: clean(p.title, 120) || 'Activity', html: p.html, open: true, at: Date.now(), items: [], answers: {} };
		}
		const options = Array.isArray(p.options) ? p.options.map((o) => clean(o, 80)).filter(Boolean).slice(0, 8) : [];
		const question = clean(p.question, 200);
		if (!question || options.length < 2) return null;
		return { pid, kind: 'options', question, options, open: true, at: Date.now(), answers: {} };
	}
	/** A poll as a page sees it: its results combined, and (for an attendee) their own answer. Never who answered what. */
	pollView(p, id, full) {
		const base = { pid: p.pid, kind: p.kind, open: p.open, at: p.at, ...(p.closed ? { closed: p.closed } : {}), n: Object.keys(p.answers).length };
		if (p.kind === 'options') {
			const counts = p.options.map(() => 0);
			for (const c of Object.values(p.answers)) counts[c]++;
			return { ...base, question: p.question, options: p.options, counts, ...(id && id in p.answers ? { mine: p.answers[id] } : {}) };
		}
		const items = p.items.map((key) => {
			let right = 0, wrong = 0; const given = {};
			for (const mine of Object.values(p.answers)) { const r = mine[key]; if (!r) continue; if (r.ok) right++; else { wrong++; given[r.given] = (given[r.given] || 0) + 1; } }
			const top = Object.entries(given).sort((x, y) => y[1] - x[1]).slice(0, 3).map(([v, n]) => ({ v, n }));
			return { key, right, wrong, ...(full ? { wrongs: top } : {}) };
		});
		return { ...base, title: p.title, items };
	}
	resultsSoon() {
		if (this.resultsTimer) return;
		const wait = Math.max(0, RESULTS_EVERY - (Date.now() - this.resultsAt));
		this.resultsTimer = setTimeout(() => this.resultsNow(), wait);
	}
	async resultsNow() {
		clearTimeout(this.resultsTimer); this.resultsTimer = 0;
		this.resultsAt = Date.now();
		const m = await this.load();
		const pids = [...this.dirtyPolls]; this.dirtyPolls.clear();
		if (!pids.length) return;
		const stage = this.stageSockets(), rest = this.ctx.getWebSockets('att');
		for (const pid of pids) {
			const p = m.polls[pid];
			if (!p) continue;
			this.tell(stage, { type: 'results', poll: this.pollView(p, null, true) });
			this.tell(rest, { type: 'results', poll: this.pollView(p, null, false) });
		}
		await this.ctx.storage.put('polls', m.polls);
	}

	/** The chat, the deletions and the Q&A's changes of the last 300 ms, to everyone in one message each. */
	flushSoon() {
		if (!this.out.timer) this.out.timer = setTimeout(() => this.flush(), CHAT_EVERY);
	}
	async flush() {
		this.out.timer = 0;
		const m = await this.load();
		const o = this.out;
		const msg = { type: 'batch', at: Date.now(), n: this.audience().size };
		if (o.chat.length) msg.chat = o.chat;
		if (o.del.length) msg.del = o.del;
		const qa = [...o.qa.keys()].map((qid) => m.qa[qid]).filter(Boolean);
		this.out = { chat: [], del: [], qa: new Map(), timer: 0 };
		if (!msg.chat && !msg.del && !qa.length) return;
		if (qa.length) {
			msg.qa = qa.map((x) => this.qaView(x, null));
			await this.ctx.storage.put('qa', m.qa);
		}
		if (msg.chat || msg.del) await this.save('chat');
		this.tell(this.everyone(), msg);
	}
	qaView(x, id) { return { qid: x.qid, id: x.id, name: x.name, text: x.text, at: x.at, votes: x.voters.length, answered: x.answered, ...(x.gone ? { gone: true } : {}), ...(id && x.voters.includes(id) ? { mine: true } : {}) }; }
	countSoon() {
		if (this.countTimer) return;
		this.countTimer = setTimeout(() => {
			this.countTimer = 0;
			const n = this.audience().size, waiting = this.waiting().length;
			this.tell(this.everyone().filter((ws) => !this.who(ws).stage), { type: 'count', n });
			this.tell(this.stageSockets(), { type: 'count', n, waiting }); // the stage alone is told who waits
		}, 2000);
	}

	async end(why) {
		const m = await this.load();
		await this.flush();
		await this.resultsNow();
		if (m.w) { m.w.state = 'ended'; m.w.ended = Date.now(); }
		for (const ws of this.ctx.getWebSockets()) { try { ws.send(JSON.stringify({ type: 'end', why })); ws.close(1000, 'ended'); } catch {} }
		// kept: the host's hash, to share the replay; nothing an attendee gave (their registrations go)
		const kept = { host: m.w ? m.w.host : '', until: Date.now() + KEEP_AFTER_END, title: m.w ? m.w.title : '' };
		const regs = [...(await this.ctx.storage.list({ prefix: 'reg:' })).keys(), ...(await this.ctx.storage.list({ prefix: 'to:' })).keys(), ...(await this.ctx.storage.list({ prefix: 'out:' })).keys()];
		for (let i = 0; i < regs.length; i += 128) await this.ctx.storage.delete(regs.slice(i, i + 128));
		await this.ctx.storage.delete(['chat', 'qa', 'polls', 'snap', 'speaker', 'settings', 'regs']);
		await this.ctx.storage.put({ w: m.w, kept });
		this.mem = null;
		await this.ctx.storage.setAlarm(kept.until);
	}

	async webSocketClose(ws, code) {
		const me = this.who(ws);
		if (!me) {
			// someone on the waiting list gave up (not: let in, or their page opened again): those behind move up
			if (code !== 4003 && code !== 4000 && this.ctx.getTags(ws).includes('wait')) { this.admit(ws); this.countSoon(); }
			return;
		}
		const m = await this.load();
		if (code === 4000) return;
		if (me.stage) return this.sayStage(ws);
		if (m.speaker && m.speaker.id === me.id && !this.sockets(me.id).some((s) => s !== ws)) { m.speaker = null; await this.save('speaker'); this.sayStage(ws); }
		if (this.att(ws).hand) this.hands();
		// A place is free: the first on the waiting list comes in. Unless the one who left was not put out and others
		// wait: their place is held a moment first, so a page opened again (or a network's hiccup) keeps it.
		if (code !== 4002 && this.waiting().length && !this.sockets(me.id).some((s) => s !== ws)) this.holds.set(me.id, Date.now() + HOLD);
		this.admit(ws);
		this.countSoon();
	}
	async webSocketError(ws) { return this.webSocketClose(ws, 1011); }

	// ------------------------------------------------------------------------------------------------ the replay, sealed
	// The lesson pack's protocol (room/relay/lesson.mjs packRequest, room/relay/share.mjs): Spark seals each part with
	// the replay link's key; this keeps only what it sealed. The host (its key's hash, kept after the end) uploads and
	// revokes; a viewer reads with the link's own password (pack.js learnerAuth), whose hash Spark gives with the upload.
	async packWho(request) {
		const m = await this.load();
		const given = bearer(request);
		if (given.length < 16 || given.length > 200) return null;
		const hostHash = (m.kept && m.kept.until > Date.now() && m.kept.host) || (m.w && m.w.host) || '';
		if (hostHash && same(await sha256(given), hostHash)) return 'host';
		const viewer = await this.ctx.storage.get('viewer');
		if (viewer && same(await sha256hex(given), viewer)) return 'viewer';
		return null;
	}
	async livePack() {
		const pack = await this.ctx.storage.get('pack');
		if (pack && pack.expires <= Date.now()) { await this.dropPack(); return null; }
		return pack || null;
	}
	async dropPack() {
		await this.dropKeys('c:', () => true);
		await this.dropKeys('s:', () => true);
		await this.ctx.storage.delete(['pack', 'viewer']);
	}
	async dropKeys(prefix, which) {
		let after;
		for (;;) {
			const got = await this.ctx.storage.list({ prefix, limit: 64, ...(after ? { startAfter: after } : {}) });
			if (!got.size) return;
			const keys = [...got.keys()];
			after = keys[keys.length - 1];
			const drop = keys.filter(which);
			if (drop.length) await this.ctx.storage.delete(drop);
		}
	}
	async packRequest(request, [gen, part]) {
		const m = await this.load();
		if (!m.w || m.w.state !== 'ended') return json({ error: 'the webinar has not ended: its replay is shared after it' }, 409);
		const who = await this.packWho(request);
		if (!who) return json({ error: "not this webinar's key" }, 403);
		const method = request.method;
		if (method === 'GET' && !gen) {
			const pack = await this.livePack();
			return pack ? json({ gen: pack.gen, expires: pack.expires, parts: pack.parts, at: pack.at, title: m.w.title }) : json({ error: 'nothing shared from this webinar', ended: true }, 404);
		}
		if (method === 'GET' && gen && part) {
			const pack = await this.livePack();
			if (!pack || pack.gen !== gen || !(part in pack.parts)) return json({ error: 'not in the replay shared now' }, 404);
			return this.readPart(gen, part, pack.parts[part]);
		}
		if (who !== 'host') return json({ error: 'only the host shares or revokes the replay' }, 403);
		if (method === 'DELETE' && !gen) { await this.dropPack(); return json({ revoked: true }); }
		if (!gen || !PACK_GEN.test(gen)) return json({ error: 'an upload id, please' }, 400);
		if (method === 'PUT' && part) {
			if (!PACK_PART.test(part)) return json({ error: 'a part is named in a–z, 0–9 and -' }, 400);
			return this.writePart(request, gen, part);
		}
		if (method === 'POST' && !part) {
			let body;
			try { body = await request.json(); } catch { return json({ error: 'JSON, please' }, 400); }
			const now = Date.now(), expires = Number(body.expires);
			if (!Number.isFinite(expires) || expires <= now || expires > now + PACK_MAX_DAYS * 24 * 3600e3 + 3600e3) return json({ error: `expires: a time within ${PACK_MAX_DAYS} days` }, 400);
			if (typeof body.viewer !== 'string' || !/^[0-9a-f]{64}$/.test(body.viewer)) return json({ error: "viewer: the hash of the replay link's password" }, 400);
			const names = Array.isArray(body.parts) ? body.parts.map(String) : [];
			if (!names.includes('manifest')) return json({ error: 'parts: the names uploaded, the manifest among them' }, 400);
			const sizes = {};
			for (const name of names) {
				const size = await this.ctx.storage.get(`s:${gen}:${name}`);
				if (typeof size !== 'number') return json({ error: `${name}: not uploaded` }, 400);
				sizes[name] = size;
			}
			const total = Object.values(sizes).reduce((x, y) => x + y, 0);
			if (total > PACK_MAX) return json({ error: `the replay is ${total} bytes; ${PACK_MAX} at most` }, 413);
			await this.ctx.storage.put({ pack: { gen, expires, parts: sizes, at: now }, viewer: body.viewer });
			await this.dropKeys('c:', (k) => { const [, g, p] = k.split(':'); return g !== gen || !(p in sizes); });
			await this.dropKeys('s:', (k) => { const [, g, p] = k.split(':'); return g !== gen || !(p in sizes); });
			if (m.kept && m.kept.until < expires) { m.kept.until = expires; await this.save('kept'); }
			await this.ctx.storage.setAlarm(Math.max(expires, m.kept ? m.kept.until : 0));
			return json({ gen, expires, parts: sizes, bytes: total }, 201);
		}
		return json({ error: 'not a replay request' }, 405);
	}
	async writePart(request, gen, part) {
		const prefix = `c:${gen}:${part}:`;
		await this.dropKeys(prefix, () => true);
		if (!request.body) return json({ error: 'a part, please' }, 400);
		const reader = request.body.getReader();
		let buf = new Uint8Array(CHUNK), fill = 0, n = 0, size = 0, batch = {};
		const put = async (force) => { const c = Object.keys(batch).length; if (c && (force || c >= 32)) { await this.ctx.storage.put(batch); batch = {}; } };
		for (;;) {
			const { done, value } = await reader.read();
			if (done) break;
			size += value.length;
			if (size > PART_MAX) { reader.cancel().catch(() => {}); await this.dropKeys(prefix, () => true); return json({ error: `a part is ${PART_MAX} bytes at most` }, 413); }
			let at = 0;
			while (at < value.length) {
				const take = Math.min(CHUNK - fill, value.length - at);
				buf.set(value.subarray(at, at + take), fill);
				fill += take; at += take;
				if (fill === CHUNK) { batch[prefix + String(n++).padStart(5, '0')] = buf; buf = new Uint8Array(CHUNK); fill = 0; await put(false); }
			}
		}
		if (fill) batch[prefix + String(n++).padStart(5, '0')] = buf.slice(0, fill);
		await put(true);
		await this.ctx.storage.put(`s:${gen}:${part}`, size);
		return json({ part, bytes: size }, 201);
	}
	readPart(gen, part, size) {
		const storage = this.ctx.storage, prefix = `c:${gen}:${part}:`;
		let after;
		const body = new ReadableStream({
			async pull(controller) {
				const got = await storage.list({ prefix, limit: 16, ...(after ? { startAfter: after } : {}) });
				for (const [k, v] of got) { controller.enqueue(v instanceof Uint8Array ? v : new Uint8Array(v)); after = k; }
				if (got.size < 16) controller.close();
			}
		});
		return new Response(body, { headers: { 'Content-Type': 'application/octet-stream', 'Content-Length': String(size), 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', ...cors } });
	}
}
