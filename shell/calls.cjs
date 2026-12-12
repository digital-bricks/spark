/**
 * Spark calls in the shell: the relay's settings, a call's own window, and its recording
 * handed to the engine as a meeting with a track a person (mic: the host; system: the first guest; guest2, guest3…).
 *
 * The window (Meetings) reaches this through preload.cjs's `spark.calls`; the call window through call-preload.cjs's
 * `sparkCall`. The relay's host key never reaches a page: it is kept encrypted by the system (safeStorage: the macOS
 * Keychain), read here to make a room, and the call page gets only that room's own key.
 *
 * The call page is calls/call.html, the same file the relay serves to the guest; Spark opens its own copy at
 * app://call/call.html, so nothing from the internet runs with the bridge.
 */
const { BrowserWindow, clipboard, desktopCapturer, ipcMain, safeStorage, session, shell, webContents, systemPreferences } = require('electron');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');

// a track a person: mic is the host, system the first guest (as in a one-guest call), guest2… the others
// … up to guest19 on a call of 20 through the SFU (§2i); and two videos there: the one speaking, and a shared screen
const TRACKS = ['mic', 'system', ...Array.from({ length: 18 }, (_, i) => 'guest' + (i + 2))];
const VIDEOS = ['speaker', 'screen'];
const TAKE = /^[0-9]{8}-[0-9]{6}-[a-f0-9]{8}$/;
const PAGE = 'app://call/call.html';
const WEBINAR_PAGE = 'app://call/webinar.html'; // the host's side of a webinar: the same bridge

module.exports = function calls({ app, root, mainWindow, engine, say }) {
	// The Mac's sound with a shared screen (20 Nov, the first real calls: the screen went, its sound did not). Electron
	// documents loopback audio for Windows only; on macOS, Chromium has it through a Core Audio tap (macOS 14.2+, the
	// way Chrome's own "Share system audio" works) when this feature is on. It needs the app's own "System Audio
	// Recording" permission (NSAudioCaptureUsageDescription, package.json): without it the track arrives and ends at
	// once ("Error when probing audio tap permissions"). Tried 20 Nov in a bare Electron: the tap opens, and fails only
	// on that permission. The ScreenCaptureKit route (MacLoopbackAudioForScreenShare) gave nothing.
	if (process.platform === 'darwin') app.commandLine.appendSwitch('enable-features', 'MacCatapLoopbackAudioForScreenShare');
	const configFile = () => path.join(app.getPath('userData'), 'calls.json');
	const takes = () => path.join(app.getPath('userData'), 'calls');
	const open = new Map(); // take -> {dir, window, title, project, done}
	// The recordings being handed to the engine, and lessons being ended: Spark waits for them before it quits (an
	// hour's call takes a minute or two to take in); a take it could not hand over is taken in when it starts (recover).
	const handing = new Set();

	function config() {
		try {
			return JSON.parse(fs.readFileSync(configFile(), 'utf8'));
		} catch {
			return {};
		}
	}
	function hostKey() {
		const c = config();
		if (!c.key) return '';
		try {
			return safeStorage.decryptString(Buffer.from(c.key, 'base64'));
		} catch {
			return '';
		}
	}
	/** https, or http on this computer (wrangler dev): a relay anywhere else would see the room keys in the clear. */
	function relayUrl(value) {
		try {
			const u = new URL(String(value || '').trim());
			const local = ['127.0.0.1', 'localhost', '[::1]'].includes(u.hostname);
			if (u.protocol === 'https:' || (u.protocol === 'http:' && local)) return u.origin;
		} catch {}
		return '';
	}
	const fromMain = (event) => event.sender === mainWindow()?.webContents;

	/** The relay as set, whether it answers, has TURN, and takes the saved key (keyOk). */
	ipcMain.handle('calls-status', async (event) => {
		if (!fromMain(event)) return null;
		const c = config();
		const u = usage();
		const out = { relay: c.relay || '', key: Boolean(c.key), keychain: safeStorage.isEncryptionAvailable(), reachable: false, turn: false, sfu: false, keyOk: null,
			usage: { month: u.month, gb: Math.round(u.bytes / 1e8) / 10, free: 1000, estimate: true } };
		if (out.relay) {
			try {
				const key = hostKey();
				const res = await fetch(out.relay + '/health', { headers: key ? { Authorization: 'Bearer ' + key } : {}, signal: AbortSignal.timeout(4000) });
				const body = await res.json();
				out.reachable = Boolean(body.ok);
				out.turn = Boolean(body.turn);
				out.sfu = Boolean(body.sfu);
				if (typeof body.key === 'boolean') out.keyOk = body.key; // a relay from before 20 Nov says nothing: null
			} catch {}
		}
		return out;
	});

	/** The relay's address and its host key (Settings). An empty key keeps the one saved. */
	ipcMain.handle('calls-configure', (event, given) => {
		if (!fromMain(event)) return { error: 'not from Spark' };
		const relay = relayUrl(given && given.relay);
		if (!relay) return { error: "the relay's address: https://… (the Worker's URL that wrangler deploy printed)" };
		const c = config();
		const key = typeof given.key === 'string' ? given.key.trim() : '';
		if (key) {
			if (!safeStorage.isEncryptionAvailable()) return { error: 'this computer cannot keep the key encrypted' };
			c.key = safeStorage.encryptString(key).toString('base64');
		}
		if (!c.key) return { error: "the relay's host key (the HOST_KEY you set with wrangler secret put)" };
		c.relay = relay;
		fs.writeFileSync(configFile(), JSON.stringify(c, null, 2), { mode: 0o600 });
		return { relay, key: true };
	});

	/** A new call: a room on the relay, its window, and the guest's link on the clipboard. */
	/** A call's room on the relay: {room, host, guest, expires}, or {error}. hours: a call planned ahead keeps its link
	 *  that long (the relay takes 1 to 168; without, half a day). */
	async function makeRoom(relay, key, hours) {
		try {
			const res = await fetch(relay + '/rooms', { method: 'POST', headers: { Authorization: 'Bearer ' + key, 'Content-Type': 'application/json' }, body: JSON.stringify({ group: true, ...(hours ? { hours } : {}) }), signal: AbortSignal.timeout(8000) });
			const room = await res.json();
			if (res.status === 401) return { error: "the relay does not take Spark's host key: paste the HOST_KEY again in Settings, Calls" };
			if (!res.ok) return { error: room.error || `the relay said ${res.status}` };
			return { room };
		} catch (err) {
			return { error: `the relay does not answer (${relay}): ${err.message}` };
		}
	}
	/** The call's window, on a room made by makeRoom. lesson: a lesson made before the call (a planned call). */
	function openCall({ relay, room, title, project, lesson }) {
		const hash = new URLSearchParams({ room: room.room, key: room.host, guest: room.guest, ...(title ? { title } : {}) });
		// calls/drive-shell.mjs: a tone for the host's microphone, so a drive never opens the real one. Never packaged.
		if (lesson) hash.set('lesson', '1'); // a planned lesson: the window opens on it (call.html)
		if (!app.isPackaged && process.env.SPARK_CALL_TEST_TONE) hash.set('tone', process.env.SPARK_CALL_TEST_TONE);
		if (!app.isPackaged && process.env.SPARK_CALL_TEST_TURN === 'only') hash.set('turn', 'only'); // drive-shell --turn: TURN or nothing
		const w = new BrowserWindow({
			width: 1100,
			height: 760,
			minWidth: 560,
			minHeight: 480,
			title: title || 'Spark call',
			backgroundColor: '#17140f',
			// backgroundThrottling off: the camera's blur draws every frame, and must go on while the host presents another app
			// webviewTag: a lesson's web page tab, checked and locked down in will-attach-webview below
			webPreferences: { preload: path.join(__dirname, 'call-preload.cjs'), contextIsolation: true, sandbox: true, nodeIntegration: false, backgroundThrottling: false, webviewTag: true }
		});
		webTabs(w);
		// a link in the chat (or a lesson's page) opens in the person's own browser; nothing opens inside Spark
		w.webContents.setWindowOpenHandler(({ url }) => { if (/^https?:\/\//.test(url)) shell.openExternal(url); return { action: 'deny' }; });
		w.webContents.on('will-navigate', (e, url) => { if (!url.startsWith(PAGE)) e.preventDefault(); });
		w.calls = { title, project, ...(lesson ? { planned: lesson } : {}) };
		w.on('closed', () => {
			for (const [take, t] of open) if (t.window === w && !t.done) finish(take, null).catch((err) => say(`[calls] ${err.message}`));
			if (w.calls.lesson) {
				const p = lessonAfterClose(w.calls.lesson.slug).catch((err) => say(`[calls] the lesson could not be ended: ${err.message}`));
				handing.add(p); p.finally(() => handing.delete(p)); // Spark waits for it before it quits
			}
		});
		w.loadURL(`${PAGE}?relay=${encodeURIComponent(relay)}#${hash}`);
		say(`[calls] a call opened${title ? `: ${title}` : ''}`);
		return w;
	}
	ipcMain.handle('calls-start', async (event, given) => {
		if (!fromMain(event)) return { error: 'not from Spark' };
		const { relay } = config();
		const key = hostKey();
		if (!relay || !key) return { error: 'set up calls first: Settings, Calls (the relay and its key)' };
		const title = String((given && given.title) || '').trim().slice(0, 120);
		const project = given && given.project && typeof given.project === 'object' && typeof given.project.name === 'string' ? { name: given.project.name.slice(0, 120), ...(typeof given.project.id === 'string' ? { id: given.project.id.slice(0, 120) } : {}) } : typeof (given && given.project) === 'string' && given.project.trim() ? given.project.trim().slice(0, 120) : null;
		const made = await makeRoom(relay, key);
		if (made.error) return { error: made.error };
		openCall({ relay, room: made.room, title, project });
		clipboard.writeText(made.room.guest);
		return { guest: made.room.guest };
	});

	// --- calls planned with Claude: the engine says what it wants (engine/plans.py,
	// GET /calls/asks), this does it while Spark is open: a call's room on the relay (its link, a week), its host key
	// kept here encrypted as the relay's key is; or the call's window, its lesson the one made with the plan.
	const plansFile = () => path.join(app.getPath('userData'), 'planned-calls.json');
	const plansKept = () => { try { return JSON.parse(fs.readFileSync(plansFile(), 'utf8')); } catch { return {}; } };
	let planning = false;
	async function plansTick() {
		const e = engine();
		if (planning || !e) return;
		planning = true;
		try {
			const auth = { Authorization: `Bearer ${e.token}` };
			const res = await fetch(`http://127.0.0.1:${e.port}/calls/asks`, { headers: auth, signal: AbortSignal.timeout(3000) });
			if (!res.ok) return;
			for (const a of (await res.json()).asks || []) {
				if (!/^[a-z0-9]{12}$/.test(a.id || '')) continue;
				const answer = (body) => fetch(`http://127.0.0.1:${e.port}/calls/${a.id}`, { method: 'POST', headers: { ...auth, 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal: AbortSignal.timeout(3000) });
				const { relay } = config();
				const key = hostKey();
				if (a.ask === 'link') {
					if (!relay || !key) { await answer({ error: 'set up calls first: Settings, Calls (the relay and its key)' }); continue; }
					const made = await makeRoom(relay, key, 168);
					if (made.error) { await answer({ error: made.error }); continue; }
					const kept = plansKept();
					for (const [id, k] of Object.entries(kept)) if (k.expires && Date.parse(k.expires) < Date.now()) delete kept[id]; // a link past its week: its key is no use
					kept[a.id] = { relay, room: made.room.room, guest: made.room.guest, host: safeStorage.encryptString(made.room.host).toString('base64'), expires: made.room.expires || null };
					fs.writeFileSync(plansFile(), JSON.stringify(kept), { mode: 0o600 });
					await answer({ link: made.room.guest, expires: made.room.expires || null });
					say(`[calls] a planned call's link made: ${a.id}`);
				} else if (a.ask === 'start') {
					const kept = plansKept()[a.id];
					if (!kept) { await answer({ error: "this Spark did not make the call's link: plan it again" }); continue; }
					let host;
					try { host = safeStorage.decryptString(Buffer.from(kept.host, 'base64')); } catch { await answer({ error: "the call's key could not be read here" }); continue; }
					const w = openCall({ relay: kept.relay, room: { room: kept.room, host, guest: kept.guest }, title: a.title, project: null, lesson: a.lesson });
					w.focus();
					await answer({ started: true });
				}
			}
		} catch {
			// the engine not up yet, or gone: the next tick
		} finally {
			planning = false;
		}
	}
	setInterval(plansTick, 2000).unref();

	// --- webinars, planned with Claude as calls are: the engine asks (engine/webinars.py, GET
	// /webinars/asks), this does it: the webinar made on the relay with its key (the join link, the panel's, and the
	// webinar's own host key, kept here encrypted and given to the engine, which shares the replay with it), or the
	// host's window opened. While it runs, the window's page posts what is going on (webinar-live) every 2 s.
	const webinarsFile = () => path.join(app.getPath('userData'), 'planned-webinars.json');
	const webinarsKept = () => { try { return JSON.parse(fs.readFileSync(webinarsFile(), 'utf8')); } catch { return {}; } };
	let webinaring = false;
	async function webinarsTick() {
		const e = engine();
		if (webinaring || !e) return;
		webinaring = true;
		try {
			const auth = { Authorization: `Bearer ${e.token}` };
			const res = await fetch(`http://127.0.0.1:${e.port}/webinars/asks`, { headers: auth, signal: AbortSignal.timeout(3000) });
			if (!res.ok) return;
			for (const a of (await res.json()).asks || []) {
				if (!/^[a-z0-9]{12}$/.test(a.id || '')) continue;
				const answer = (body) => fetch(`http://127.0.0.1:${e.port}/webinars/${a.id}`, { method: 'POST', headers: { ...auth, 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal: AbortSignal.timeout(3000) });
				if (a.ask === 'link') {
					const { relay } = config();
					const key = hostKey();
					if (!relay || !key) { await answer({ error: 'set up calls first: Settings, Calls (the relay and its key)' }); continue; }
					let made;
					try {
						const r = await fetch(relay + '/webinars', { method: 'POST', headers: { Authorization: 'Bearer ' + key, 'Content-Type': 'application/json' }, body: JSON.stringify({ title: a.title, ...(a.starts ? { starts: a.starts } : {}), email: a.email === true, record: a.record !== false }), signal: AbortSignal.timeout(8000) });
						made = await r.json();
						if (r.status === 501) { await answer({ error: 'the relay has no webinars yet: it needs redeploying' }); continue; }
						if (!r.ok) { await answer({ error: made.error || `the relay said ${r.status}` }); continue; }
					} catch (err) { await answer({ error: `the relay does not answer (${relay}): ${err.message}` }); continue; }
					const kept = webinarsKept();
					for (const [id, k] of Object.entries(kept)) if (k.expires && Date.parse(k.expires) < Date.now() - 30 * 86400e3) delete kept[id];
					kept[a.id] = { relay, rid: made.id, host: safeStorage.encryptString(made.host).toString('base64'), expires: made.expires || null };
					fs.writeFileSync(webinarsFile(), JSON.stringify(kept), { mode: 0o600 });
					await answer({ link: made.link, panel_link: made.panelLink, expires: made.expires, host_key: made.host });
					say(`[calls] a webinar made: ${a.id}`);
				} else if (a.ask === 'start') {
					const kept = webinarsKept()[a.id];
					if (!kept) { await answer({ error: 'this Spark did not make the webinar: plan it again' }); continue; }
					let host;
					try { host = safeStorage.decryptString(Buffer.from(kept.host, 'base64')); } catch { await answer({ error: "the webinar's key could not be read here" }); continue; }
					openWebinar({ relay: kept.relay, rid: kept.rid, host, title: a.title, plan: a.id }).focus();
					await answer({ started: true });
				}
			}
		} catch {
			// the engine not up yet, or gone: the next tick
		} finally {
			webinaring = false;
		}
	}
	setInterval(webinarsTick, 2000).unref();
	/** The host's window of a webinar: its page, Spark's own copy (app://call/webinar.html), with the bridge. One a
	 *  webinar: asked again, the same window comes forward. */
	function openWebinar({ relay, rid, host, title, plan }) {
		for (const w of BrowserWindow.getAllWindows()) if (w.calls && w.calls.webinar === plan && !w.isDestroyed()) return w;
		const hash = new URLSearchParams({ id: rid, host });
		if (!app.isPackaged && process.env.SPARK_CALL_TEST_TONE) hash.set('tone', process.env.SPARK_CALL_TEST_TONE);
		const w = new BrowserWindow({
			width: 1280, height: 820, minWidth: 720, minHeight: 520, title: title || 'Spark webinar', backgroundColor: '#17140f',
			webPreferences: { preload: path.join(__dirname, 'call-preload.cjs'), contextIsolation: true, sandbox: true, nodeIntegration: false, backgroundThrottling: false }
		});
		w.webContents.setWindowOpenHandler(({ url }) => { if (/^https?:\/\//.test(url)) shell.openExternal(url); return { action: 'deny' }; });
		w.webContents.on('will-navigate', (e, url) => { if (!url.startsWith(WEBINAR_PAGE)) e.preventDefault(); });
		w.calls = { title, project: null, webinar: plan };
		w.on('closed', () => {
			for (const [take, t] of open) if (t.window === w && !t.done) finish(take, null).catch((err) => say(`[calls] ${err.message}`));
		});
		w.loadURL(`${WEBINAR_PAGE}?relay=${encodeURIComponent(relay)}#${hash}`);
		say(`[calls] a webinar's window opened${title ? `: ${title}` : ''}`);
		return w;
	}
	ipcMain.handle('webinar-live', async (event, body) => {
		const w = callWindow(event);
		const e = engine();
		if (!w || !w.calls.webinar || !e) return { error: 'not a webinar' };
		if (!body || typeof body !== 'object') return { error: 'nothing said' };
		const res = await fetch(`http://127.0.0.1:${e.port}/webinars/${w.calls.webinar}/live`, { method: 'POST', headers: { Authorization: `Bearer ${e.token}`, 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal: AbortSignal.timeout(15000) });
		if (!res.ok) throw new Error(`the engine said ${res.status}`);
		return res.json();
	});

	// A call window closed without ending the call (its page ends an open lesson itself): the lesson ends here, so its
	// pack is written, once the page's last log has landed (it is sent as the page goes, keepalive).
	async function lessonAfterClose(slug) {
		await new Promise((r) => setTimeout(r, 3000));
		const e = engine();
		if (!e) return;
		const at = `http://127.0.0.1:${e.port}/rooms/${encodeURIComponent(slug)}`, auth = { Authorization: `Bearer ${e.token}` };
		const room = await (await fetch(at, { headers: auth })).json();
		if (!room || room.ended) return;
		const res = await fetch(`${at}/end`, { method: 'POST', headers: { ...auth, 'Content-Type': 'application/json' }, body: '{}' });
		say(`[calls] the lesson ended with its window: ${res.status}`);
	}

	// --- the call window's recording: written to disk as it comes, handed to the engine when it stops
	const callWindow = (event) => {
		const w = BrowserWindow.fromWebContents(event.sender);
		const url = event.sender.getURL();
		return w && w.calls && (url.startsWith(PAGE) || (w.calls.webinar && url.startsWith(WEBINAR_PAGE))) ? w : null;
	};
	// --- the lesson inside the call: a room the engine makes on this call's own relay, its
	// trainer's page (127.0.0.1, with the engine's token: the call window is Spark's own page) shown as the call's
	// lesson tile, and its learner's path (/r/<room>#k=…), which the page sends the guest over the data channel.
	// One a call window: asked again, the same one.
	ipcMain.handle('call-lesson', async (event, given) => {
		const w = callWindow(event);
		if (!w || event.senderFrame !== event.sender.mainFrame) return { error: 'not a call window' };
		if (w.calls.lesson) return w.calls.lesson;
		const { relay } = config();
		const e = engine();
		if (!relay) return { error: 'no relay: Settings, Calls' };
		if (!e) return { error: 'the engine is not running' };
		if (w.calls.planned) { // a planned call (step 5): its lesson, made with it, its tabs already in
			try {
				const res = await fetch(`http://127.0.0.1:${e.port}/rooms/${encodeURIComponent(w.calls.planned)}`, { headers: { Authorization: `Bearer ${e.token}` }, signal: AbortSignal.timeout(8000) });
				const room = await res.json();
				if (!res.ok) return { error: room.error || `the engine said ${res.status}` };
				const link = new URL(room.learner_link);
				if (link.origin !== new URL(relay).origin) return { error: "the planned lesson is on another relay than this call's" };
				const trainer = `http://127.0.0.1:${e.port}/rooms/${encodeURIComponent(room.slug)}/trainer?${new URLSearchParams({ token: e.token, embed: '1' })}`;
				w.calls.lesson = { slug: room.slug, trainer, learner: link.pathname + link.hash };
				await loadShim();
				say(`[calls] the planned lesson opened in the call: ${room.slug}`);
				return w.calls.lesson;
			} catch (err) {
				return { error: `the engine did not answer: ${err.message}` };
			}
		}
		const title = String((given && given.title) || w.calls.title || '').trim().slice(0, 120) || 'Lesson';
		const learner = String((given && given.learner) || '').trim().slice(0, 80);
		try {
			const res = await fetch(`http://127.0.0.1:${e.port}/rooms`, {
				method: 'POST',
				headers: { Authorization: `Bearer ${e.token}`, 'Content-Type': 'application/json' },
				body: JSON.stringify({ title, learner, relay }),
				signal: AbortSignal.timeout(8000)
			});
			const made = await res.json();
			if (!res.ok) return { error: made.error || `the engine said ${res.status}` };
			const res2 = await fetch(`http://127.0.0.1:${e.port}/rooms/${encodeURIComponent(made.slug)}`, { headers: { Authorization: `Bearer ${e.token}` } });
			const room = await res2.json();
			const link = new URL(room.learner_link);
			const trainer = `http://127.0.0.1:${e.port}/rooms/${encodeURIComponent(made.slug)}/trainer?${new URLSearchParams({ token: e.token, embed: '1' })}`;
			w.calls.lesson = { slug: made.slug, trainer, learner: link.pathname + link.hash };
			await loadShim();
			say(`[calls] a lesson opened in the call: ${made.slug}`);
			return w.calls.lesson;
		} catch (err) {
			return { error: `the engine did not answer: ${err.message}` };
		}
	});
	// --- the lesson's pack, shared with the learner after the call: the call window's end
	// screen asks; the engine seals it and puts it on this call's relay; only the call window's own lesson, never another
	ipcMain.handle('call-share', async (event, what, opts) => {
		const w = callWindow(event);
		if (!w || event.senderFrame !== event.sender.mainFrame) return { error: 'not a call window' };
		const slug = w.calls.lesson && w.calls.lesson.slug;
		if (!slug) return { error: 'no lesson in this call' };
		const e = engine();
		if (!e) return { error: 'the engine is not running' };
		const at = `http://127.0.0.1:${e.port}/rooms/${encodeURIComponent(slug)}/`;
		const headers = { Authorization: `Bearer ${e.token}`, 'Content-Type': 'application/json' };
		try {
			let res;
			if (what === 'status') res = await fetch(at + 'share', { headers, signal: AbortSignal.timeout(8000) });
			else if (what === 'share') {
				const days = [7, 30, 90].includes(opts && opts.days) ? opts.days : 30;
				res = await fetch(at + 'share', { method: 'POST', headers, body: JSON.stringify({ days, sound: Boolean(opts && opts.sound) }), signal: AbortSignal.timeout(30 * 60e3) });
			} else if (what === 'unshare') res = await fetch(at + 'unshare', { method: 'POST', headers, body: '{}', signal: AbortSignal.timeout(60e3) });
			else return { error: 'status, share or unshare' };
			const body = await res.json();
			if (!res.ok) return { error: body.error || `the engine said ${res.status}` };
			if (what !== 'status') say(`[calls] the lesson's pack: ${what}d (${slug})`);
			return body;
		} catch (err) {
			return { error: `the engine did not answer: ${err.message}` };
		}
	});
	// --- a lesson's web page tab: a page from the internet in a <webview> of the call
	// window's page, over the lesson's stage, mirrored to the learner like any tab. The call page asks for it; this
	// decides what it may be: only in a call window with a lesson, http(s) on the internet only, the room's shim in its
	// own world (web-preload.cjs), a session of its own (persist:spark-lesson-web: the trainer's sign-ins stay there),
	// nothing downloaded, no camera, microphone or location, and a link that opens a window opens in the same tab.
	const WEB_PARTITION = 'persist:spark-lesson-web';
	const LOCAL_OK = process.env.SPARK_WEB_TAB_LOCAL === '1'; // the drives' own test site (calls/drive-shell.mjs)
	function webAllowed(url) {
		let u;
		try { u = new URL(url); } catch { return false; }
		if (!['http:', 'https:'].includes(u.protocol) || u.username || u.password) return false;
		const h = u.hostname.toLowerCase().replace(/^\[|\]$/g, '');
		if (LOCAL_OK) return true;
		return !(h === 'localhost' || h === '0.0.0.0' || h.endsWith('.localhost') || h.endsWith('.local') || h.includes(':')
			|| /^(127|10|192\.168|169\.254)\./.test(h) || /^172\.(1[6-9]|2\d|3[01])\./.test(h));
	}
	let webSession = null;
	function lockWebSession() {
		if (webSession) return;
		webSession = session.fromPartition(WEB_PARTITION);
		const ok = new Set(['fullscreen', 'clipboard-sanitized-write']);
		// "media" with no media types and the call window as the one asking: its "Show as video" capturing the page (the
		// request comes as the page's, its securityOrigin the call window's, which a site cannot give). A site's own
		// camera or microphone is refused: its securityOrigin is its own.
		const capture = (permission, d) => permission === 'media' && String(d && d.securityOrigin).startsWith('app://call/') && !(d.mediaTypes || []).length;
		webSession.setPermissionRequestHandler((_wc, permission, callback, details) => callback(ok.has(permission) || capture(permission, details)));
		webSession.setPermissionCheckHandler((_wc, permission) => ok.has(permission));
		webSession.on('will-download', (event, item) => { event.preventDefault(); say(`[calls] a web tab's download refused: ${item.getFilename()}`); });
	}
	function webTabs(w) {
		w.webContents.on('will-attach-webview', (event, prefs, params) => {
			if (!w.calls.lesson || !webAllowed(params.src)) { event.preventDefault(); return; }
			lockWebSession();
			for (const k of Object.keys(prefs)) if (/preload/i.test(k)) delete prefs[k];
			Object.assign(prefs, { preload: path.join(__dirname, 'web-preload.cjs'), contextIsolation: true, sandbox: true, nodeIntegration: false,
				nodeIntegrationInSubFrames: false, webSecurity: true, allowRunningInsecureContent: false, partition: WEB_PARTITION, backgroundThrottling: false });
			params.partition = WEB_PARTITION;
			delete params.allowpopups;
		});
		w.webContents.on('did-attach-webview', (_event, wc) => {
			wc.setWindowOpenHandler(({ url }) => { if (webAllowed(url)) wc.loadURL(url); return { action: 'deny' }; });
			const guard = (event, url) => { if (!webAllowed(url)) { event.preventDefault(); say(`[calls] a web tab was kept from ${url.slice(0, 120)}`); } };
			wc.on('will-navigate', guard);
			wc.on('will-redirect', (event, url, _inPlace, isMainFrame) => { if (isMainFrame) guard(event, url); });
		});
	}
	const shims = new Map(); // engine port -> the shim's source (rrweb and room/web/shim.js), as the engine serves it
	async function loadShim() {
		const e = engine();
		if (!e || shims.has(e.port)) return;
		try {
			const res = await fetch(`http://localhost:${e.port}/room/shim.js`, { signal: AbortSignal.timeout(8000) });
			if (res.ok) shims.set(e.port, await res.text());
		} catch (err) { say(`[calls] the web tab's shim did not load: ${err.message}`); }
	}
	ipcMain.on('spark-web-shim', (event) => {
		const host = event.sender.hostWebContents;
		const w = host && BrowserWindow.fromWebContents(host);
		const e = engine();
		event.returnValue = w && w.calls && w.calls.lesson && e && event.senderFrame === event.sender.mainFrame ? shims.get(e.port) || '' : '';
	});
	// an address typed in the lesson's address bar: loaded only if it may be (loadURL is not checked by will-navigate)
	ipcMain.handle('call-web-go', (event, id, url) => {
		const w = callWindow(event);
		const wc = w && Number.isInteger(id) ? webContents.fromId(id) : null;
		if (!wc || wc.hostWebContents !== event.sender) return { error: 'no such web tab' };
		if (typeof url !== 'string' || !webAllowed(url)) return { error: 'a web tab opens pages on the internet only (http or https)' };
		wc.loadURL(url).catch(() => {});
		return { ok: true };
	});
	// "Show as video": the call page captures the web tab (its picture and its sound) as a screen it presents
	ipcMain.handle('call-web-video', (event, id) => {
		const w = callWindow(event);
		const wc = w && Number.isInteger(id) ? webContents.fromId(id) : null;
		if (!wc || wc.hostWebContents !== event.sender) return { error: 'no such web tab' };
		return { id: wc.getMediaSourceId(event.sender) };
	});

	ipcMain.handle('call-begin', async (event, info) => {
		const w = callWindow(event);
		if (!w) return null;
		// one recording at a time: the Mac's own recorder (a call in another app, or the room) holds the microphone and
		// the Mac's sound, and two meetings of the same minutes would each have half of what was said
		const e = engine();
		if (e) {
			try {
				const res = await fetch(`http://127.0.0.1:${e.port}/meetings/status`, { headers: { Authorization: `Bearer ${e.token}` }, signal: AbortSignal.timeout(3000) });
				const st = await res.json();
				if (st.recording) return { error: 'Spark is already recording a meeting on this Mac: stop it in the Library first, then record the call' };
			} catch {}
		}
		const stamp = new Date().toISOString().replace(/[-:]/g, '').replace('T', '-').slice(0, 15);
		const take = `${stamp}-${crypto.randomBytes(4).toString('hex')}`;
		const dir = path.join(takes(), take);
		fs.mkdirSync(dir, { recursive: true });
		const started = typeof (info && info.started) === 'string' ? info.started : new Date().toISOString();
		open.set(take, { dir, window: w, started, done: false });
		return take;
	});
	ipcMain.on('call-chunk', (event, take, track, data) => {
		const t = open.get(take);
		if (!t || t.done || !callWindow(event) || !(TRACKS.includes(track) || VIDEOS.includes(track)) || !(data instanceof ArrayBuffer || ArrayBuffer.isView(data))) return;
		fs.appendFileSync(path.join(t.dir, `${track}.webm`), data instanceof ArrayBuffer ? Buffer.from(data) : Buffer.from(data.buffer, data.byteOffset, data.byteLength));
	});
	ipcMain.handle('call-finish', async (event, take, rec) => {
		if (!callWindow(event) || !open.has(take)) return { error: 'no such recording' };
		return finish(take, rec);
	});
	ipcMain.on('call-ended', (event) => {
		if (callWindow(event)) say('[calls] a call ended');
	});

	/** What calls through the SFU took from Cloudflare this month: an estimate, from what this Mac's
	 *  host page received each minute times the people in the call (each receives about as much), against the free
	 *  1,000 GB a month (then $0.05 a GB). Mesh calls are not counted: they go straight between the people. */
	const usageFile = () => path.join(app.getPath('userData'), 'calls-usage.json');
	const month = () => new Date().toISOString().slice(0, 7);
	function usage() {
		try { const u = JSON.parse(fs.readFileSync(usageFile(), 'utf8')); if (u && u.month === month() && Number.isFinite(u.bytes)) return u; } catch {}
		return { month: month(), bytes: 0 };
	}
	ipcMain.on('call-usage', (event, bytes) => {
		if (!callWindow(event) || typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes <= 0 || bytes > 2e10) return; // a minute of 20 people is well under 20 GB
		const u = usage();
		u.bytes += bytes;
		try { fs.writeFileSync(usageFile(), JSON.stringify(u)); } catch {}
	});

	/** The take's rec.json (what the page said, or, when its window closed first, what is on disk) and the meeting. */
	function finish(take, rec) {
		const p = finishNow(take, rec);
		handing.add(p);
		p.finally(() => handing.delete(p));
		return p;
	}
	async function finishNow(take, rec) {
		const t = open.get(take);
		if (!t || t.done) return { error: 'already saved' };
		t.done = true;
		const tracks = {};
		for (const name of TRACKS) {
			const file = path.join(t.dir, `${name}.webm`);
			if (!fs.existsSync(file)) continue;
			const said = rec && rec.tracks && rec.tracks[name];
			tracks[name] = { file: `${name}.webm`, offset: said && Number.isFinite(said.offset) ? Math.max(0, said.offset) : 0, bytes: fs.statSync(file).size };
			// whose voice it is: the guest's name as their page gave it (Meetings names the track's voice with it)
			if (said && typeof said.name === 'string' && said.name.trim() && name !== 'mic') tracks[name].name = said.name.trim().slice(0, 60);
		}
		const videos = {};
		for (const name of VIDEOS) {
			const file = path.join(t.dir, `${name}.webm`);
			if (!fs.existsSync(file) || !fs.statSync(file).size) continue;
			const said = rec && rec.videos && rec.videos[name];
			videos[name] = { file: `${name}.webm`, offset: said && Number.isFinite(said.offset) ? Math.max(0, said.offset) : 0, bytes: fs.statSync(file).size };
		}
		const out = {
			format: 'spark-call-rec/1',
			started: t.started,
			tracks,
			...(Object.keys(videos).length ? { videos } : {}),
			route: rec && ['relay', 'direct'].includes(rec.route) ? rec.route : null,
			guest: rec && typeof rec.guest === 'string' ? rec.guest.slice(0, 200) : null, // the guests' names, "Ana, Sam"
			// the chat while it recorded, as the page kept it
			chat: rec && Array.isArray(rec.chat) ? rec.chat.slice(0, 2000).filter((l) => l && typeof l.text === 'string').map((l) => ({
				by: l.by === 'host' ? 'host' : 'guest', name: String(l.name || '').slice(0, 60), text: l.text.slice(0, 2000), at: Number(l.at) || 0 })) : [],
			notice: 'shown' // the page shows the notice from the lobby on, and tells the guest the moment it records
		};
		const { title, project, lesson } = t.window.calls || {};
		out.spark = { title: title || '', project: project || null, lesson: lesson ? lesson.slug : null }; // for recover
		fs.writeFileSync(path.join(t.dir, 'rec.json'), JSON.stringify(out, null, 2));
		const e = engine();
		try {
			const res = await fetch(`http://127.0.0.1:${e.port}/meetings/call`, {
				method: 'POST',
				headers: { Authorization: `Bearer ${e.token}`, 'Content-Type': 'application/json' },
				// the lesson given in the call, if one was: one pack, the lesson and this recording
				body: JSON.stringify({ folder: t.dir, ...(title ? { title } : {}), ...(project ? { project } : {}), ...(lesson ? { lesson: lesson.slug } : {}) })
			});
			const body = await res.json();
			if (!res.ok) {
				say(`[calls] the engine refused the recording, kept in ${t.dir}: ${body.error}`);
				return { error: body.error || `the engine said ${res.status}` };
			}
			fs.rmSync(t.dir, { recursive: true, force: true });
			open.delete(take);
			say(`[calls] recorded: ${body.slug}`);
			return { slug: body.slug, title: body.meeting.title };
		} catch (err) {
			say(`[calls] the recording is kept in ${t.dir}: ${err.message}`);
			return { error: err.message };
		}
	}

	// --- the screen: Electron gives getDisplayMedia nothing until the app says what to share. The microphone and the
	// camera need no handler (Electron grants them; macOS asks the person, with the app's usage strings).
	//
	// Spark draws its own picker (call.html): the screens and windows, and "Share the Mac's sound" (Chrome's own
	// dialog has the same switch). The system's picker (macOS 15+) cannot be asked for the sound, so it is not used.
	// The page asks for the list (call-sources), says what was picked (call-choose), then calls getDisplayMedia, which
	// lands in the handler below with that choice.
	const chosen = new Map(); // webContents id -> {id, name, sound}
	ipcMain.handle('call-sources', async (event) => {
		if (!callWindow(event)) return { error: 'not a call' };
		const access = process.platform === 'darwin' ? systemPreferences.getMediaAccessStatus('screen') : 'granted';
		let sources = [];
		try {
			sources = await desktopCapturer.getSources({ types: ['screen', 'window'], thumbnailSize: { width: 320, height: 200 } });
		} catch {}
		const own = new Set(BrowserWindow.getAllWindows().map((w) => w.getMediaSourceId()));
		const list = sources.filter((s) => !own.has(s.id)).map((s) => ({ id: s.id, name: s.name, screen: s.id.startsWith('screen:'), thumb: s.thumbnail.isEmpty() ? '' : s.thumbnail.toDataURL() }));
		// without the permission macOS gives no list, or windows with no picture: say how to allow it
		if (access !== 'granted' && !list.some((s) => s.thumb)) return { error: 'permission', sources: [] };
		return { sources: list, sound: process.platform !== 'linux' };
	});
	ipcMain.handle('call-choose', (event, pick) => {
		if (!callWindow(event)) return false;
		if (!pick || typeof pick.id !== 'string') return chosen.delete(event.sender.id), false;
		chosen.set(event.sender.id, { id: pick.id, name: String(pick.name || ''), sound: pick.sound === true });
		return true;
	});
	ipcMain.on('call-privacy', (event) => {
		if (!callWindow(event) || process.platform !== 'darwin') return;
		shell.openExternal('x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture');
	});
	function permissions() {
		session.defaultSession.setDisplayMediaRequestHandler((request, callback) => {
			if (!(request.frame && request.frame.url.startsWith('app://call'))) return callback({});
			const wc = webContents.fromFrame(request.frame);
			const pick = wc && chosen.get(wc.id);
			if (wc) chosen.delete(wc.id);
			if (!pick) return callback({});
			callback({ video: { id: pick.id, name: pick.name }, ...(pick.sound && request.audioRequested ? { audio: 'loopback' } : {}) });
		});
	}

	/** When Spark starts: a take left in its folder (Spark quit or stopped while the engine took it in, or during the
	 *  call itself) is taken in now, as the meeting it should have been. A take with no rec.json (the call stopped
	 *  mid-recording) gets one from its files: the guest's page showed the notice from the lobby on (C4). */
	async function recover() {
		let dirs = [];
		try { dirs = fs.readdirSync(takes()).filter((d) => /^\d{8}-\d{6}-[0-9a-f]{8}$/.test(d) && !open.has(d)); } catch { return; }
		for (const take of dirs) {
			const dir = path.join(takes(), take);
			let rec = null;
			try { rec = JSON.parse(fs.readFileSync(path.join(dir, 'rec.json'), 'utf8')); } catch {}
			if (!rec) {
				const tracks = {};
				for (const name of TRACKS) { const f = path.join(dir, `${name}.webm`); if (fs.existsSync(f) && fs.statSync(f).size) tracks[name] = { file: `${name}.webm`, offset: 0, bytes: fs.statSync(f).size }; }
				if (!Object.keys(tracks).length) { fs.rmSync(dir, { recursive: true, force: true }); continue; } // nothing was recorded
				const m = take.match(/^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})/);
				rec = { format: 'spark-call-rec/1', started: `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6]}.000Z`, tracks, route: null, guest: null, chat: [], notice: 'shown', recovered: true };
				fs.writeFileSync(path.join(dir, 'rec.json'), JSON.stringify(rec, null, 2));
			}
			const kept = rec.spark || {};
			const day = take.slice(0, 4) + '-' + take.slice(4, 6) + '-' + take.slice(6, 8);
			const e = engine();
			try {
				const res = await fetch(`http://127.0.0.1:${e.port}/meetings/call`, {
					method: 'POST', headers: { Authorization: `Bearer ${e.token}`, 'Content-Type': 'application/json' },
					body: JSON.stringify({ folder: dir, title: kept.title || `Recovered call (${day})`, ...(kept.project ? { project: kept.project } : {}), ...(kept.lesson ? { lesson: kept.lesson } : {}) })
				});
				const body = await res.json();
				if (!res.ok) { say(`[calls] a recording left from before could not be taken in, kept in ${dir}: ${body.error}`); continue; }
				fs.rmSync(dir, { recursive: true, force: true });
				say(`[calls] a recording left from before is in Meetings: ${body.slug}`);
			} catch (err) {
				say(`[calls] a recording left from before is kept in ${dir}: ${err.message}`);
			}
		}
	}
	/** Before Spark quits: its call windows closed as their own close would (the call ended for the guest, the
	 *  recording handed over, the lesson ended), then every hand-over under way, settled. */
	async function handingOver() {
		for (const w of BrowserWindow.getAllWindows()) if (w.calls && !w.isDestroyed()) w.close();
		await new Promise((r) => setTimeout(r, 500)); // their 'closed' handlers start their hand-overs
		await Promise.allSettled([...handing]);
	}

	return { permissions, recover, handingOver, page: path.join(root, 'call.html') };
};
