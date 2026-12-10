// A stand-in for Cloudflare's Realtime SFU, on this Mac, for the drives. It answers the part of the
// SFU's API Spark uses (developers.cloudflare.com/realtime/sfu/https-api), and forwards the media through one headless
// Chrome page (no new dependency: Playwright as the drives find it, ./playwright.mjs): each session is a connection in that page;
// a track a page publishes is what that connection receives; a track a page pulls is the publisher's received track,
// sent on the puller's connection. The layer asked for (simulcast `f`/`h`/`q`) is kept, and the picture sent at that
// size (the whole, a half, a quarter), so the drives can read both what was asked and what arrived.
//
//   node calls/sfu-standin.mjs [--port 47940] [--token <the App Secret it expects>]
//   cd calls && npx wrangler@4 dev --port 47930 --var REALTIME_APP_ID:local --var REALTIME_APP_TOKEN:<token> \
//        --var REALTIME_API:http://127.0.0.1:47940
//
// Also, for the drives only: GET /standin/state (every session: what it publishes, what it pulls and at which layer),
// GET /standin/log (every call made to it). What it does not do as the real one does: it is not ICE-lite (a full
// Chrome connection), it receives one layer of a simulcast camera (Chrome takes no simulcast in), and it chooses the
// layer by scaling down what it sends. The live run (§2i) is the real thing.
import { existsSync } from 'node:fs';
import http from 'node:http';
import path from 'node:path';

const arg = (name, dflt) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : dflt);
const PORT = Number(arg('--port', process.env.STANDIN_PORT || 47940));
const TOKEN = arg('--token', process.env.STANDIN_TOKEN || 'standin-secret-for-local-tests-only');
import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');

const browser = await chromium.launch({
	executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
	headless: true,
	args: ['--disable-features=WebRtcHideLocalIpsWithMdns', '--allow-loopback-in-peer-connection', '--mute-audio', '--autoplay-policy=no-user-gesture-required']
});
const page = await browser.newPage();
await page.setContent('<title>SFU stand-in</title>');
page.on('console', (m) => { if (m.type() === 'error') console.log('page:', m.text()); });
page.on('crash', () => { console.log('the stand-in\'s page crashed (too much to forward on this Mac?)'); process.exit(2); });
await page.evaluate(() => {
	const SCALE = { f: 1, h: 2, q: 4 };
	// what a forwarded picture may cost this Mac: the real SFU forwards without encoding; this one encodes each copy
	const RATE = { f: 900_000, h: 300_000, q: 100_000 };
	const layer = async (sender, rid) => {
		const p = sender.getParameters();
		if (!p.encodings || !p.encodings[0]) return;
		Object.assign(p.encodings[0], { scaleResolutionDownBy: SCALE[rid] || 1, maxBitrate: RATE[rid] || RATE.h, maxFramerate: 15 });
		try { await sender.setParameters(p); } catch {}
	};
	const S = (window.S = { sessions: new Map(), n: 0 });
	const gathered = (pc) => new Promise((done) => {
		if (pc.iceGatheringState === 'complete') return done();
		const t = setTimeout(done, 3000);
		pc.addEventListener('icegatheringstatechange', () => { if (pc.iceGatheringState === 'complete') { clearTimeout(t); done(); } });
	});
	const desc = (pc) => ({ type: pc.localDescription.type, sdp: pc.localDescription.sdp });
	// The layer a pull gets, as Cloudflare: preferredRid, unless priorityOrdering is 'asciibetical', which makes the
	// alphabetically first rid the most desirable ("a is most desirable", its simulcast guide): f, bandwidth allowing.
	const asked = (sim) => (!sim ? null : sim.priorityOrdering === 'asciibetical' ? 'f' : sim.preferredRid || null);
	const session = (id) => { const s = S.sessions.get(id); if (!s) throw Object.assign(new Error('no such session'), { status: 404 }); return s; };
	window.api = {
		async newSession() {
			const id = 'st' + (++S.n) + [...crypto.getRandomValues(new Uint8Array(10))].map((b) => b.toString(16).padStart(2, '0')).join('');
			const pc = new RTCPeerConnection({ bundlePolicy: 'max-bundle' });
			S.sessions.set(id, { id, pc, pub: new Map(), pulls: new Map(), made: Date.now() });
			return { sessionId: id };
		},
		async tracksNew(id, body) {
			const s = session(id), pc = s.pc, out = [];
			const tracks = Array.isArray(body.tracks) ? body.tracks : [];
			if (body.sessionDescription && body.sessionDescription.type === 'offer') {
				// a page publishes: its offer's sendonly tracks become what this session publishes, by name
				await pc.setRemoteDescription(body.sessionDescription);
				for (const t of tracks.filter((x) => x.location === 'local')) {
					const tr = pc.getTransceivers().find((x) => x.mid === String(t.mid));
					if (!tr) { out.push({ trackName: t.trackName, mid: t.mid, errorCode: 'not_found', errorDescription: 'no such mid in the offer' }); continue; }
					tr.direction = 'recvonly';
					s.pub.set(t.trackName, { tr, kind: tr.receiver.track.kind, at: Date.now() });
					// Chrome decodes a received sound only while something plays it: an <audio> (this Chrome is muted).
					// A picture is decoded for its sends without one.
					if (tr.receiver.track.kind === 'audio') {
						const el = Object.assign(document.createElement('audio'), { autoplay: true, srcObject: new MediaStream([tr.receiver.track]) });
						document.body.append(el); el.play().catch(() => {});
						tr.receiver.track.addEventListener('ended', () => el.remove());
					}
					out.push({ trackName: t.trackName, mid: String(t.mid) });
				}
				await pc.setLocalDescription(await pc.createAnswer());
				await gathered(pc);
				return { requiresImmediateRenegotiation: false, sessionDescription: desc(pc), tracks: out };
			}
			// a page pulls: the publisher's received track, sent on this session's connection; the SFU offers
			// As Cloudflare (the second live run, 2026-12-08): an error is flat on the track (errorCode, errorDescription), and
			// a track pulled just after it was published is refused, a mid given all the same: a page that reads only
			// `error`, or takes a mid for "pulled", never hears that person. (What Cloudflare's own refusal looks like is not
			// documented; the live pages took such tracks as pulled, so it carried a mid or no error at all.)
			let added = 0;
			for (const t of tracks.filter((x) => x.location === 'remote')) {
				const from = S.sessions.get(t.sessionId), src = from && from.pub.get(t.trackName);
				if (!src) { out.push({ trackName: t.trackName, sessionId: t.sessionId, errorCode: 'not_found', errorDescription: 'track not found' }); continue; }
				// (its first 2 s: this Chrome is a full ICE peer and connects a page once a pull's renegotiation brings the page's
				// candidates, so it cannot wait for the publisher's connection as Cloudflare, ICE-lite, can)
				if (Date.now() - src.at < 2000) { out.push({ trackName: t.trackName, sessionId: t.sessionId, mid: String(900 + (++S.n)), errorCode: 'track_not_ready', errorDescription: 'the publisher\'s media is not there yet' }); continue; }
				const rid = asked(t.simulcast);
				const tr = pc.addTransceiver(src.tr.receiver.track, { direction: 'sendonly' });
				const pull = { tr, from: t.sessionId, trackName: t.trackName, kind: src.kind, rid, asked: [rid] };
				out.push({ trackName: t.trackName, sessionId: t.sessionId, pull });
				added++;
			}
			if (!added) return { requiresImmediateRenegotiation: false, tracks: out };
			await pc.setLocalDescription(await pc.createOffer());
			await gathered(pc);
			for (const o of out) {
				if (!o.pull) continue;
				o.mid = o.pull.tr.mid;
				s.pulls.set(o.mid, o.pull);
				if (o.pull.kind === 'video') await layer(o.pull.tr.sender, o.pull.rid || 'h');
				delete o.pull;
			}
			return { requiresImmediateRenegotiation: true, sessionDescription: desc(pc), tracks: out };
		},
		async renegotiate(id, body) {
			const s = session(id);
			await s.pc.setRemoteDescription(body.sessionDescription);
			return {};
		},
		async tracksUpdate(id, body) {
			const s = session(id), out = [];
			for (const t of body.tracks || []) {
				const pull = s.pulls.get(String(t.mid));
				if (!pull) { out.push({ mid: t.mid, errorCode: 'not_found', errorDescription: 'no such pull' }); continue; }
				const rid = asked(t.simulcast) || pull.rid;
				pull.rid = rid; pull.asked.push(rid);
				if (pull.kind === 'video') await layer(pull.tr.sender, rid);
				out.push({ mid: String(t.mid), trackName: pull.trackName, sessionId: pull.from });
			}
			return { requiresImmediateRenegotiation: false, tracks: out };
		},
		async tracksClose(id, body) {
			const s = session(id), pc = s.pc;
			const mids = (body.tracks || []).map((t) => String(t.mid));
			for (const mid of mids) {
				const pull = s.pulls.get(mid);
				if (pull) { s.pulls.delete(mid); }
				for (const [name, p] of s.pub) if (p.tr.mid === mid) s.pub.delete(name);
			}
			if (body.sessionDescription && body.sessionDescription.type === 'offer') {
				await pc.setRemoteDescription(body.sessionDescription);
				await pc.setLocalDescription(await pc.createAnswer());
				return { requiresImmediateRenegotiation: false, sessionDescription: desc(pc), tracks: mids.map((mid) => ({ mid })) };
			}
			for (const tr of pc.getTransceivers()) if (mids.includes(tr.mid)) { try { tr.stop(); } catch {} }
			await pc.setLocalDescription(await pc.createOffer());
			return { requiresImmediateRenegotiation: true, sessionDescription: desc(pc), tracks: mids.map((mid) => ({ mid })) };
		},
		async get(id) {
			const s = session(id);
			return { tracks: [...s.pub].map(([trackName, p]) => ({ location: 'local', trackName, mid: p.tr.mid, status: 'active' })).concat([...s.pulls].map(([mid, p]) => ({ location: 'remote', trackName: p.trackName, sessionId: p.from, mid, status: 'active' }))) };
		},
		async state() {
			const out = [];
			for (const s of S.sessions.values()) {
				let bytesIn = 0, bytesOut = 0;
				if (s.pc.connectionState !== 'closed') (await s.pc.getStats()).forEach((r) => { if (r.type === 'inbound-rtp') bytesIn += r.bytesReceived || 0; if (r.type === 'outbound-rtp') bytesOut += r.bytesSent || 0; });
				out.push({ ...this.one(s), bytesIn, bytesOut });
			}
			return out;
		},
		one(s) {
			return ({
				id: s.id, conn: s.pc.connectionState,
				pub: [...s.pub].map(([name, p]) => ({ name, kind: p.kind, live: p.tr.receiver.track.readyState === 'live' })),
				pulls: [...s.pulls].map(([mid, p]) => ({ mid, from: p.from, name: p.trackName, kind: p.kind, rid: p.rid, asked: p.asked }))
			});
		}
	};
});

const log = [];
let queue = Promise.resolve();
const one = (fn) => { const run = queue.then(fn, fn); queue = run.catch(() => {}); return run; };
const reply = (res, status, body) => { res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(body)); };

http.createServer(async (req, res) => {
	const url = new URL(req.url, 'http://x');
	if (url.pathname === '/standin/state') return reply(res, 200, await one(() => page.evaluate(() => window.api.state())));
	if (url.pathname === '/standin/log') return reply(res, 200, log);
	const m = /^\/v1\/apps\/([^/]+)\/(.+)$/.exec(url.pathname);
	if (!m) return reply(res, 404, { errorCode: 'not_found' });
	if ((req.headers.authorization || '') !== 'Bearer ' + TOKEN) return reply(res, 401, { errorCode: 'unauthorized', errorDescription: 'wrong App Secret' });
	let text = '';
	for await (const c of req) text += c;
	let body = {};
	try { body = text ? JSON.parse(text) : {}; } catch { return reply(res, 400, { errorCode: 'bad_json' }); }
	const op = m[2];
	let s;
	const call = op === 'sessions/new' && req.method === 'POST' ? ['newSession']
		: (s = /^sessions\/([^/]+)\/tracks\/new$/.exec(op)) && req.method === 'POST' ? ['tracksNew', s[1]]
		: (s = /^sessions\/([^/]+)\/renegotiate$/.exec(op)) && req.method === 'PUT' ? ['renegotiate', s[1]]
		: (s = /^sessions\/([^/]+)\/tracks\/update$/.exec(op)) && req.method === 'PUT' ? ['tracksUpdate', s[1]]
		: (s = /^sessions\/([^/]+)\/tracks\/close$/.exec(op)) && req.method === 'PUT' ? ['tracksClose', s[1]]
		: (s = /^sessions\/([^/]+)$/.exec(op)) && req.method === 'GET' ? ['get', s[1]]
		: null;
	if (!call) return reply(res, 404, { errorCode: 'not_found', errorDescription: op });
	// what Cloudflare refuses, refused here too (its schema, calls-api-2024-05-21.yaml, and what it did live on 2026-12-08:
	// sessions/new with the body {} is "Body JSON validation error: sessionDescription"; with no body, a session)
	const refused = (what) => reply(res, 400, { errorCode: 'invalid_request_body', errorDescription: 'Body JSON validation error: ' + what });
	const desc = (d) => d && (d.type === 'offer' || d.type === 'answer') && typeof d.sdp === 'string';
	if (call[0] === 'newSession' && text && !desc(body.sessionDescription)) return refused('sessionDescription');
	if (call[0] === 'tracksClose' && (!Array.isArray(body.tracks) || !body.tracks.length || body.tracks.some((t) => !t || typeof t.mid !== 'string' || !t.mid))) return refused('tracks');
	if (call[0] === 'tracksClose' && typeof body.force !== 'boolean') return refused('force');
	for (const t of Array.isArray(body.tracks) ? body.tracks : []) {
		const sim = t && t.simulcast;
		if (sim && ['priorityOrdering', 'ridNotAvailable'].some((k) => k in sim && !['none', 'asciibetical'].includes(sim[k]))) return refused('tracks.simulcast');
		if (t && 'location' in t && !['local', 'remote'].includes(t.location)) return refused('tracks.location');
	}
	const entry = { at: Date.now(), op: call[0], session: call[1] || null, tracks: (body.tracks || []).map((t) => ({ location: t.location, name: t.trackName, from: t.sessionId, mid: t.mid, rid: t.simulcast && t.simulcast.preferredRid })) };
	log.push(entry);
	if (log.length > 5000) log.shift();
	try {
		const out = await one(() => page.evaluate(([fn, id, b]) => (fn === 'newSession' ? window.api.newSession() : window.api[fn](id, b)), [call[0], call[1], body]));
		if (out && out.sessionId) entry.session = out.sessionId;
		reply(res, call[0] === 'newSession' ? 201 : 200, out);
	} catch (e) {
		entry.error = String(e.message || e);
		reply(res, /no such session/.test(entry.error) ? 404 : 500, { errorCode: 'failed', errorDescription: entry.error });
	}
}).listen(PORT, '127.0.0.1', () => console.log(`SFU stand-in on http://127.0.0.1:${PORT} (its App Secret: the --token given)`));

for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, async () => { await browser.close().catch(() => {}); process.exit(0); });
