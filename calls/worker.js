// Spark calls: the relay. A Cloudflare Worker and one Durable Object per call.
//
// It passes the people's offers, answers and ICE candidates to each other over WebSockets, serves the guest's page,
// and hands each side short-lived ICE servers (Cloudflare's TURN, C2). It never carries the sound or the pictures:
// those go browser to browser (DTLS-SRTP), or through TURN, which cannot read them either.
//
//   POST /rooms                      Authorization: Bearer <HOST_KEY>  ->  {room, host, guest, expires, max}: a new call,
//                                    the host's own key for it, and the link to send. Only Spark makes calls (it holds
//                                    HOST_KEY). Body {hours} (1 to 168, default 12): a call planned ahead keeps
//                                    its link that long; {group: true}: up to 4 people, else one guest.
//   GET  /rooms/<room>/ws?role=host&key=<host>[&v=2|3] | ?role=guest[&id=<guest id>][&name=]   the signalling socket
//   POST|PUT /rooms/<room>/sfu/<operation>   Authorization: Bearer <member key>: Cloudflare's Realtime SFU, through this
//                                    relay (§2i): a page never holds the App Secret, and only a member of this call can use it
//   GET  /rooms/<room>/ice           {iceServers}: STUN, and TURN when TURN_KEY_ID / TURN_KEY_API_TOKEN are set
//   GET  /health                     {ok, turn, group: 4 (a relay that makes group calls), sfu, most (20 with the SFU, else 4)},
//                                    and {key} (whether it is HOST_KEY) when sent Spark's key
//   GET  /call                       the call page (the guest's; Spark opens its own copy for the host)
//   /w/<id>, /wr/<id>, /webinars/…    webinars of 21 to about 1,000: calls/webinar.mjs, one WEBINARS
//                                    object a webinar
//   GET  /r/<room>, /web/*, /vendor/*, WS /ws/<room>   the lesson room inside a call: its learner's
//                                    page, which the guest's call page shows as the lesson tile, and its sealed frames
//                                    (room/relay/lesson.mjs, the same code as the room's own relay; one LESSONS object a room)
//
// Secrets (whoever deploys the relay sets them: `npx wrangler secret put HOST_KEY` …): HOST_KEY (any long random string, the
// same one pasted into Spark), TURN_KEY_ID and TURN_KEY_API_TOKEN (Cloudflare dashboard → Realtime → TURN), and for calls
// of up to 20, REALTIME_APP_ID and REALTIME_APP_TOKEN (Realtime → Serverless SFU → Create app: its App ID and App Secret).
// REALTIME_API (a plain variable, not a secret) points the SFU's calls elsewhere: the local stand-in, for the drives.
import { DurableObject } from 'cloudflare:workers';
import page from './call.html';
import { lessonRoute, RoomObject } from '../room/relay/lesson.mjs';
import { webinarRoute, Webinar } from './webinar.mjs';
import { sfuBody, sfuAnswer } from './sfu-body.mjs';

export { Webinar };

/** A lesson room inside a call: the room's own Durable Object (room/relay/lesson.mjs), under this Worker. */
export class Lesson extends RoomObject {}

const ROOM_ID = /^[A-Za-z0-9_-]{22}$/;
const ROLES = ['host', 'guest'];
const ROOM_TTL = 12 * 3600 * 1000; // a call link lives half a day, then the room is gone
const ROOM_TTL_MAX = 7 * 24 * 3600 * 1000; // a call planned ahead (create_call): its link, up to a week
const MAX_QUEUE = 500; // messages kept for a person who is not connected (a reload, the guest not there yet)
const MAX_PEOPLE = 4; // a group call: the host and three guests, each pair connected browser to browser
const MAX_SFU = 20; // a call through the SFU (§2i); bigger is a webinar (§2j)
const SFU_FROM = 4; // the fourth person moves the call onto the SFU, and it stays there
const SFU_OPS = /^sessions\/([A-Za-z0-9_-]{1,128})\/(tracks\/new|tracks\/update|tracks\/close|renegotiate)$/;
const sfuKeys = (env) => Boolean(env.REALTIME_APP_ID && env.REALTIME_APP_TOKEN);
const GUEST_ID = /^[A-Za-z0-9_-]{8,32}$/; // a guest's own id, kept by their page for its tab
const GONE_AFTER = 75_000; // a guest socket silent this long (the pages ping every 25 s) holds no place in a full call
const MAX_MESSAGE = 64_000;
const TURN_TTL = 6 * 3600; // seconds a TURN credential is good for
const STUN = { urls: ['stun:stun.cloudflare.com:3478', 'stun:stun.l.google.com:19302'] };

const json = (body, status = 200, extra = {}) =>
	new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store', ...cors, ...extra } });
// The host's page is Spark's own copy (app://call), so the relay answers it across origins. Nothing here uses cookies.
const cors = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Headers': 'Authorization, Content-Type', 'Access-Control-Allow-Methods': 'GET, POST, PUT, OPTIONS' };
const bearer = (request) => (request.headers.get('Authorization') || '').replace(/^Bearer\s+/i, '');

const b64url = (bytes) => btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const random = (n) => b64url(crypto.getRandomValues(new Uint8Array(n)));
async function sha256(text) {
	return b64url(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))));
}
/** Compares two strings in time that does not depend on where they differ. */
function same(a, b) {
	if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
	let d = 0;
	for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
	return d === 0;
}

export default {
	async fetch(request, env) {
		const url = new URL(request.url);
		const [, kind, room, what] = url.pathname.split('/');
		if (request.method === 'OPTIONS') return new Response(null, { status: 204, headers: cors });
		if (['GET', 'HEAD'].includes(request.method) && (url.pathname === '/' || url.pathname === '/call')) {
			return new Response(page, {
				headers: {
					'Content-Type': 'text/html; charset=utf-8',
					'Cache-Control': 'no-store',
					// the page's own script and style, and the blur's files from this relay (/mediapipe: its WebAssembly
					// needs 'wasm-unsafe-eval'); it talks to this relay and to nothing else
					// ws(s) named as well as 'self': older Safari does not count a WebSocket to its own host as 'self'
					'Content-Security-Policy': `default-src 'none'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; style-src 'unsafe-inline'; connect-src 'self' wss://${url.host} ws://${url.host}; media-src blob: mediastream:; img-src data: blob:; frame-src 'self'`,
					'Referrer-Policy': 'no-referrer',
					'X-Content-Type-Options': 'nosniff',
					'Permissions-Policy': 'camera=(self), microphone=(self), display-capture=(self)'
				}
			});
		}
		const lesson = await lessonRoute(request, env, { binding: 'LESSONS', ancestors: "'self'" });
		if (lesson) return lesson;
		const webinar = await webinarRoute(request, env);
		if (webinar) return webinar;
		if (url.pathname === '/health') {
			// With Spark's key, it also says whether that key is this relay's (Settings, Calls: a wrong paste shows at once)
			const given = (request.headers.get('Authorization') || '').replace(/^Bearer\s+/i, '');
			return json({ ok: true, turn: Boolean(env.TURN_KEY_ID && env.TURN_KEY_API_TOKEN), group: MAX_PEOPLE, sfu: sfuKeys(env), most: sfuKeys(env) ? MAX_SFU : MAX_PEOPLE, webinar: Boolean(env.WEBINARS), ...(given ? { key: Boolean(env.HOST_KEY) && same(given, env.HOST_KEY) } : {}) });
		}
		if (request.method === 'POST' && url.pathname === '/rooms') {
			const given = (request.headers.get('Authorization') || '').replace(/^Bearer\s+/i, '');
			if (!env.HOST_KEY || !same(given, env.HOST_KEY)) return json({ error: 'not Spark: this relay makes calls for its owner only' }, 401);
			const id = random(16); // 128 bits: a link cannot be guessed
			const host = random(24);
			const stub = env.ROOMS.get(env.ROOMS.idFromName(id));
			let hours = 0, group = false;
			try { const body = await request.json(); hours = Number(body.hours) || 0; group = body.group === true; } catch { /* no body: a call now */ }
			const ttl = hours ? Math.min(ROOM_TTL_MAX, Math.max(3600 * 1000, hours * 3600 * 1000)) : ROOM_TTL;
			await stub.make(await sha256(host), ttl, group);
			return json({ room: id, host, guest: `${url.origin}/call#room=${id}`, expires: new Date(Date.now() + ttl).toISOString(), max: group ? (sfuKeys(env) ? MAX_SFU : MAX_PEOPLE) : 2 }, 201);
		}
		if (kind !== 'rooms' || !ROOM_ID.test(room || '')) return json({ error: 'not found' }, 404);
		const stub = env.ROOMS.get(env.ROOMS.idFromName(room));
		if (request.method === 'GET' && what === 'ice') {
			if (!(await stub.made())) return json({ error: 'no such call (ended, or the link is wrong)' }, 404);
			return json({ iceServers: await iceServers(env) });
		}
		if (what === 'sfu' && ['POST', 'PUT', 'GET'].includes(request.method)) return stub.fetch(request);
		if (request.method === 'GET' && what === 'ws') {
			if (request.headers.get('Upgrade') !== 'websocket') return json({ error: 'a WebSocket' }, 426);
			return stub.fetch(request);
		}
		return json({ error: 'not found' }, 404);
	}
};

/** STUN always; Cloudflare's TURN (C2) when its key is set. Browsers refuse port 53, so those URLs are left out. */
async function iceServers(env) {
	if (!env.TURN_KEY_ID || !env.TURN_KEY_API_TOKEN) return [STUN];
	try {
		const res = await fetch(`https://rtc.live.cloudflare.com/v1/turn/keys/${env.TURN_KEY_ID}/credentials/generate-ice-servers`, {
			method: 'POST',
			headers: { Authorization: `Bearer ${env.TURN_KEY_API_TOKEN}`, 'Content-Type': 'application/json' },
			body: JSON.stringify({ ttl: TURN_TTL })
		});
		if (!res.ok) throw new Error(`TURN ${res.status}`);
		const body = await res.json();
		const list = Array.isArray(body.iceServers) ? body.iceServers : [body.iceServers];
		const servers = list.filter(Boolean).map((s) => ({ ...s, urls: [].concat(s.urls).filter((u) => !/:53(\?|$)/.test(u)) })).filter((s) => s.urls.length);
		return servers.length ? servers : [STUN];
	} catch (e) {
		console.log('TURN credentials failed, STUN only:', String(e));
		return [STUN];
	}
}

/** One call: the host and up to three guests (MAX_PEOPLE), every pair of them connected browser to browser (a mesh),
 *  or, with the SFU's keys and a host page that knows it (`v=3`), up to 20 (MAX_SFU): from the
 *  fourth person on, everyone sends once to Cloudflare's SFU and takes from it what they show (§2i). Each socket is
 *  tagged with its role and its person: `id:host`, or `id:<guest id>`, the id a guest's page keeps for its tab
 *  (sessionStorage), so a reload replaces only that guest's own socket. Hibernation lets it sleep between messages, so
 *  what must outlive that (the host's key, the queues, who was removed, the mode) is in storage, and what belongs to
 *  one socket (its member key, its SFU sessions, what it publishes, a raised hand) in that socket's attachment.
 *
 *  A call made by a Spark from before groups (its POST had no `group`, and its host page says no `v=2`) is a one-guest
 *  call, exactly as before: every guest is `id:guest`, so a second guest replaces the first (4000), and a message goes
 *  to the other side. That keeps today's installed Spark working against this relay.
 *
 *  A message naming `dest` (a person's id) goes to that person only; one without goes to everyone else. The relay
 *  stamps each message with who sent it (`id`, `role`): a page cannot speak as another.
 *
 *  The waiting room (the host's switch): a guest who comes while it is on gets a socket tagged `waiting` (no `id:`,
 *  so it is in no one's count and nothing it says is passed on) until the host lets them in; their page then connects
 *  again as a member. */
export class Room extends DurableObject {
	constructor(ctx, env) {
		super(ctx, env);
		this.env = env;
		// a ping answered without waking the object: the pages ping every 25 s to keep the socket open through proxies
		ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair('ping', 'pong'));
	}

	async make(hostHash, ttl = ROOM_TTL, group = false) {
		await this.ctx.storage.put({ made: Date.now(), host: hostHash, ...(group ? { group: true } : {}) });
		await this.ctx.storage.setAlarm(Date.now() + Math.min(ttl, ROOM_TTL_MAX));
	}

	async made() {
		return Boolean(await this.ctx.storage.get('made'));
	}

	async alarm() {
		this.end('the call link has expired');
	}

	async end(why) {
		for (const ws of this.ctx.getWebSockets()) {
			try {
				ws.send(JSON.stringify({ type: 'end', why }));
				ws.close(1000, 'ended');
			} catch {}
		}
		await this.ctx.storage.deleteAll();
		await this.ctx.storage.deleteAlarm();
	}

	/** Who a socket is: {id, role}, from its tags. A refused socket (the call full) and one in the waiting room have none. */
	who(ws) {
		const tags = this.ctx.getTags(ws);
		const id = (tags.find((t) => t.startsWith('id:')) || '').slice(3);
		return id ? { id, role: tags[0] } : null;
	}

	/** What a socket carries: {seen, member, pub, hand, name}. A person's SFU sessions are in storage (`sfu:<id>`): a
	 *  page whose socket drops and comes back keeps its session. */
	att(ws) {
		try { return ws.deserializeAttachment() || {}; } catch { return {}; }
	}
	setAtt(ws, more) {
		try { ws.serializeAttachment({ ...this.att(ws), ...more }); } catch {}
	}

	/** Every socket of a person in the call, or of everyone but one person. */
	sockets(id) { return this.ctx.getWebSockets('id:' + id); }
	others(id) { return this.ctx.getWebSockets().filter((ws) => { const w = this.who(ws); return w && w.id !== id; }); }
	/** The people in the call now: one id each, however many sockets. */
	present() { return new Set(this.ctx.getWebSockets().map((ws) => (this.who(ws) || {}).id).filter(Boolean)); }

	/** The most this call takes, and whether it can go through the SFU: 20 when this relay has the SFU's keys and the
	 *  host's page knows the SFU, 4 in a group call otherwise, 2 in a call of an older Spark. */
	async limits() {
		const got = Object.fromEntries(await this.ctx.storage.get(['group', 'v3', 'mode']));
		const sfu = Boolean(got.group && got.v3 && sfuKeys(this.env));
		return { group: Boolean(got.group), sfu, mode: got.mode === 'sfu' ? 'sfu' : 'mesh', max: !got.group ? 2 : sfu ? MAX_SFU : MAX_PEOPLE };
	}

	/** A guest socket that has said nothing for GONE_AFTER (no ping, no message): its page is gone without closing
	 *  (a phone's tab killed, a laptop shut). Closed here, so a place in a full call is not held by a ghost. */
	prune() {
		const now = Date.now();
		for (const ws of [...this.ctx.getWebSockets('guest'), ...this.ctx.getWebSockets('waiting')]) {
			const w = this.who(ws);
			let seen = this.att(ws).seen || 0;
			try { const t = this.ctx.getWebSocketAutoResponseTimestamp(ws); if (t) seen = Math.max(seen, t.getTime()); } catch {}
			if (seen && now - seen > GONE_AFTER) {
				try { ws.close(4003, 'gone'); } catch {}
				if (w && !this.sockets(w.id).some((s) => s !== ws)) this.tell(this.others(w.id), { type: 'peer', present: false, id: w.id, role: 'guest' });
			}
		}
	}

	async fetch(request) {
		const url = new URL(request.url);
		if (url.pathname.split('/')[3] === 'sfu') return this.sfu(request, url.pathname.split('/').slice(4).join('/'));
		const role = url.searchParams.get('role');
		if (!ROLES.includes(role)) return json({ error: 'role: host or guest' }, 400);
		const got = Object.fromEntries(await this.ctx.storage.get(['made', 'host', 'group', 'removed', 'v3', 'waitroom', 'admitted']));
		if (!got.made) return json({ error: 'no such call (ended, or the link is wrong)' }, 404);
		if (role === 'host' && !same(await sha256(url.searchParams.get('key') || ''), got.host)) return json({ error: 'not the host' }, 403);
		// a call made by an older Spark becomes a group call once a Spark that knows groups hosts it; one that knows the
		// SFU (v=3) lets it grow past four when this relay has the SFU's keys
		const v = Number(url.searchParams.get('v')) || 0;
		if (role === 'host' && v >= 2 && !got.group) await this.ctx.storage.put('group', true);
		if (role === 'host' && v >= 3 && !got.v3) await this.ctx.storage.put('v3', true);
		const { group, sfu, max } = await this.limits();
		const asked = url.searchParams.get('id') || '';
		const id = role === 'host' ? 'host' : group && GUEST_ID.test(asked) ? asked : 'guest';
		const name = (url.searchParams.get('name') || '').slice(0, 60);
		const [client, server] = Object.values(new WebSocketPair());
		const refuse = (code, why, msg) => {
			this.ctx.acceptWebSocket(server, ['refused']);
			server.send(JSON.stringify(msg));
			server.close(code, why);
			return new Response(null, { status: 101, webSocket: client });
		};
		if (role === 'guest' && (got.removed || []).includes(id)) return refuse(4002, 'removed', { type: 'removed' });
		// A place in the call: the host and max - 1 guests. The same guest again (a reload) takes its own place.
		if (role === 'guest' && group) {
			this.prune();
			const guests = new Set(this.ctx.getWebSockets('guest').map((ws) => (this.who(ws) || {}).id).filter((g) => g && g !== id));
			if (guests.size >= max - 1) return refuse(4001, 'full', { type: 'full', max, sfu: sfuKeys(this.env) });
		}
		// The waiting room: a guest the host has not let in waits, known to the host by the name they gave
		if (role === 'guest' && group && got.waitroom && !(got.admitted || []).includes(id)) {
			for (const old of this.ctx.getWebSockets('wait:' + id)) { try { old.close(4000, 'opened elsewhere'); } catch {} }
			this.ctx.acceptWebSocket(server, ['waiting', 'wait:' + id]);
			server.serializeAttachment({ seen: Date.now(), name, wait: id });
			server.send(JSON.stringify({ type: 'lobby-wait' }));
			this.lobby();
			return new Response(null, { status: 101, webSocket: client });
		}
		// The same person again (a reload, a second tab of the same tab's session): the newer page wins, as in the spike.
		for (const old of this.sockets(id)) {
			try { old.close(4000, 'opened elsewhere'); } catch {}
		}
		const member = random(16); // this socket's key to the SFU through the relay: given to it alone
		this.ctx.acceptWebSocket(server, [role, 'id:' + id]);
		server.serializeAttachment({ seen: Date.now(), member, name });
		const queued = (await this.ctx.storage.get(`queue:${id}`)) || [];
		for (const msg of queued) server.send(msg);
		if (queued.length) await this.ctx.storage.delete(`queue:${id}`);
		// the switch: the fourth person moves everyone onto the SFU, for the rest of the call (no flapping back)
		let mode = (await this.limits()).mode;
		if (sfu && mode !== 'sfu' && this.present().size >= SFU_FROM) {
			mode = 'sfu';
			await this.ctx.storage.put('mode', 'sfu');
			this.tell(this.others(id), { type: 'mode', mode });
		}
		const others = this.others(id);
		this.tell(others, { type: 'peer', present: true, id, role });
		if (others.length) server.send(JSON.stringify({ type: 'peer', present: true }));
		// who is in the call already, for a page that knows groups (an older page ignores it): what each publishes on
		// the SFU and whose hand is up
		const here = new Map();
		for (const ws of others) {
			const w = this.who(ws), a = this.att(ws);
			here.set(w.id, { id: w.id, role: w.role, ...(a.pub ? { pub: a.pub } : {}), ...(a.hand ? { hand: true } : {}) });
		}
		server.send(JSON.stringify({ type: 'peers', you: id, group, max, sfu: sfuKeys(this.env), mode, member, waitroom: Boolean(got.waitroom), list: [...here.values()] }));
		if (role === 'host') this.lobby();
		return new Response(null, { status: 101, webSocket: client });
	}

	/** The host's list of who is waiting. */
	lobby() {
		const list = this.ctx.getWebSockets('waiting').map((ws) => { const a = this.att(ws); return { id: a.wait, name: a.name || '' }; }).filter((x) => x.id);
		this.tell(this.sockets('host'), { type: 'lobby', list });
	}

	tell(sockets, msg) {
		const text = typeof msg === 'string' ? msg : JSON.stringify(msg);
		for (const ws of sockets) {
			try { ws.send(text); } catch {}
		}
	}

	/** Cloudflare's Realtime SFU, for a member of this call only (§2i). The page names an operation; the relay checks
	 *  the member key is a live socket's, the session is that member's own, and any session it takes tracks from is
	 *  another member's of this call; then it calls the SFU with the App Secret, which never leaves this Worker. */
	async sfu(request, op) {
		if (!sfuKeys(this.env)) return json({ error: 'this relay has no SFU (REALTIME_APP_ID, REALTIME_APP_TOKEN)' }, 501);
		const key = bearer(request);
		const ws = key ? this.ctx.getWebSockets().find((s) => this.who(s) && same(key, this.att(s).member || '')) : null;
		if (!ws) return json({ error: 'not a member of this call' }, 403);
		if ((await this.limits()).mode !== 'sfu') return json({ error: 'this call is not on the SFU' }, 409);
		const me = this.who(ws);
		const sessions = async (id) => (await this.ctx.storage.get('sfu:' + id)) || [];
		let body = null;
		if (request.method !== 'GET') {
			const text = await request.text();
			if (text.length > 200_000) return json({ error: 'too large' }, 413);
			try { body = text ? JSON.parse(text) : {}; } catch { return json({ error: 'not JSON' }, 400); }
		}
		let method, kind = op;
		if (op === 'sessions/new') method = 'POST';
		else {
			const m = SFU_OPS.exec(op);
			if (!m) return json({ error: 'not an operation of the SFU this relay passes on' }, 404);
			if (!(await sessions(me.id)).includes(m[1])) return json({ error: 'not your session' }, 403);
			method = m[2] === 'tracks/new' ? 'POST' : 'PUT';
			kind = m[2];
			const tracks = body && Array.isArray(body.tracks) ? body.tracks : [];
			if (tracks.length > 64) return json({ error: 'at most 64 tracks at once' }, 400);
			// a track taken from someone: their session must be another member's of this call, there now
			const theirs = new Set();
			for (const id of this.present()) if (id !== me.id) for (const sid of await sessions(id)) theirs.add(sid);
			for (const t of tracks) if (t && t.location === 'remote' && t.sessionId && !theirs.has(t.sessionId)) return json({ error: 'not a session of this call' }, 403);
		}
		// what Cloudflare takes: its schema's fields only, and sessions/new with nothing to say has no body (calls/sfu-body.mjs)
		const sent = method === 'GET' ? { body: undefined } : sfuBody(kind, body);
		if (sent.error) return json({ error: sent.error }, 400);
		const base = (this.env.REALTIME_API || 'https://rtc.live.cloudflare.com').replace(/\/$/, '');
		let res;
		try {
			res = await fetch(`${base}/v1/apps/${this.env.REALTIME_APP_ID}/${op}`, {
				method,
				headers: { Authorization: `Bearer ${this.env.REALTIME_APP_TOKEN}`, ...(sent.body !== undefined ? { 'Content-Type': 'application/json' } : {}) },
				...(sent.body !== undefined ? { body: sent.body } : {})
			});
		} catch (e) {
			return json({ error: 'the SFU did not answer: ' + String(e.message || e) }, 502);
		}
		const text = sfuAnswer(kind, await res.text()); // a track's own error, as the pages read it (calls/sfu-body.mjs)
		if (op === 'sessions/new' && res.ok) {
			try {
				const sid = JSON.parse(text).sessionId;
				if (typeof sid === 'string') await this.ctx.storage.put('sfu:' + me.id, [...(await sessions(me.id)), sid].slice(-4));
			} catch {}
		}
		return new Response(text, { status: res.status, headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store', ...cors } });
	}

	async webSocketMessage(ws, message) {
		if (typeof message !== 'string' || message.length > MAX_MESSAGE) return;
		const me = this.who(ws);
		if (!me) return;
		let msg;
		try { msg = JSON.parse(message); } catch { return; }
		if (!msg || typeof msg !== 'object') return;
		this.setAtt(ws, { seen: Date.now() });
		const host = me.role === 'host';
		if (msg.type === 'end') {
			if (host) return this.end('the host ended the call');
			return; // only the host ends a call; a guest just leaves
		}
		if (msg.type === 'remove') {
			// the host removes a guest: their sockets closed, and their tab's id kept out for the rest of the call
			if (!host || typeof msg.dest !== 'string' || msg.dest === 'host') return;
			const removed = (await this.ctx.storage.get('removed')) || [];
			if (!removed.includes(msg.dest)) { removed.push(msg.dest); await this.ctx.storage.put('removed', removed.slice(-50)); }
			for (const s of this.sockets(msg.dest)) {
				try { s.send(JSON.stringify({ type: 'removed' })); s.close(4002, 'removed'); } catch {}
			}
			this.tell(this.others(msg.dest), { type: 'peer', present: false, id: msg.dest, role: 'guest', removed: true });
			await this.ctx.storage.delete(`queue:${msg.dest}`);
			return;
		}
		// the waiting room: on or off (the host's), and who comes in
		if (msg.type === 'waitroom') {
			if (!host) return;
			const on = msg.on === true;
			await this.ctx.storage.put('waitroom', on);
			if (on) await this.ctx.storage.put('admitted', [...this.present()].filter((x) => x !== 'host').slice(-60));
			else for (const s of this.ctx.getWebSockets('waiting')) this.admit(s);
			return this.lobby();
		}
		if (msg.type === 'admit' || msg.type === 'deny') {
			if (!host) return;
			const waiting = this.ctx.getWebSockets('waiting').filter((s) => msg.all === true || this.att(s).wait === msg.dest);
			if (msg.type === 'admit') {
				const admitted = (await this.ctx.storage.get('admitted')) || [];
				for (const s of waiting) { const w = this.att(s).wait; if (w && !admitted.includes(w)) admitted.push(w); }
				await this.ctx.storage.put('admitted', admitted.slice(-60));
				for (const s of waiting) this.admit(s);
			} else for (const s of waiting) { try { s.send(JSON.stringify({ type: 'denied' })); s.close(4005, 'not now'); } catch {} }
			return this.lobby();
		}
		// what a page publishes on the SFU: its own session only, kept for those who come later
		if (msg.type === 'pub') {
			if (typeof msg.session !== 'string' || !((await this.ctx.storage.get('sfu:' + me.id)) || []).includes(msg.session)) return;
			const tracks = {};
			for (const k of ['mic', 'cam', 'screen', 'screenAudio']) if (typeof (msg.tracks || {})[k] === 'string') tracks[k] = msg.tracks[k].slice(0, 64);
			msg.tracks = tracks;
			this.setAtt(ws, { pub: { session: msg.session, tracks } });
		}
		// a raised hand: anyone's own; the host lowers anyone's
		if (msg.type === 'hand') {
			const whose = host && typeof msg.who === 'string' ? msg.who : me.id;
			if (whose !== me.id && msg.up) return;
			msg.who = whose;
			for (const s of this.sockets(whose)) this.setAtt(s, { hand: Boolean(msg.up) });
		}
		// the host's: everyone's microphone, or one person's, off (each can turn theirs on again)
		if ((msg.type === 'mute-all' || msg.type === 'mute') && !host) return;
		if (msg.type === 'hello' && typeof msg.name === 'string') this.setAtt(ws, { name: msg.name.slice(0, 60) });
		msg.id = me.id; msg.role = me.role; // who sent it, as the relay knows them
		const text = JSON.stringify(msg);
		const dest = typeof msg.dest === 'string' && msg.dest !== me.id ? msg.dest : null;
		const to = dest ? this.sockets(dest) : this.others(me.id);
		if (to.length) return this.tell(to, text);
		// nobody there to take it: kept for them (a reload, a guest not there yet). A message to everyone is kept for
		// the host when a guest sent it, and for the guest in a one-guest call (as before groups); in a group, a page
		// that comes says hello itself.
		const group = Boolean(await this.ctx.storage.get('group'));
		const key = dest ? `queue:${dest}` : me.role === 'guest' ? 'queue:host' : group ? null : 'queue:guest';
		if (!key || (dest && dest !== 'host' && dest !== 'guest' && !GUEST_ID.test(dest))) return;
		const queue = (await this.ctx.storage.get(key)) || [];
		if (queue.length < MAX_QUEUE) {
			queue.push(text);
			await this.ctx.storage.put(key, queue);
		}
	}

	/** A waiting guest let in: their page connects again, as a member. */
	admit(ws) {
		try { ws.send(JSON.stringify({ type: 'admitted' })); ws.close(4004, 'let in'); } catch {}
	}

	async webSocketClose(ws, code) {
		if (this.ctx.getTags(ws)[0] === 'waiting') return this.lobby();
		const me = this.who(ws);
		if (!me) return;
		// a page replaced by a newer one of the same person (4000), or removed (4002: told already), is not them leaving
		if (code !== 4000 && code !== 4002 && !this.sockets(me.id).some((s) => s !== ws)) this.tell(this.others(me.id), { type: 'peer', present: false, id: me.id, role: me.role });
	}

	async webSocketError(ws) {
		this.webSocketClose(ws, 1011);
	}
}
