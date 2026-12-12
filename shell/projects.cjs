/**
 * The projects of the creator's todo list, for a meeting's or a call's project (the project is
 * the todo backend's Project, picked from its list, its id in project.id).
 *
 * Spark is one more reader of the NodeGX backend behind the todo list, with its own sign-in. The wire is the
 * backend's Parse-style one, as the NodeGX runtime speaks it (written here, no shared code).
 *   POST /login {username, password, _method: 'GET'}       -> {objectId, sessionToken}
 *   POST /logout                                            (X-Parse-Session-Token)
 *   POST /classes/Project {_method: 'GET', limit}           -> {results}
 * Error 209 is an invalid session. Spark only reads Project, and never writes to the todo list.
 *
 * The session token is kept encrypted by the system (safeStorage: the macOS Keychain), as calls.cjs keeps the relay's
 * host key, and never reaches a page. Each time the list is read, the projects' ids, names and kinds (nothing else) are
 * written to <work>/_projects.json, so the engine can give a project named by Claude (update_meeting) its id.
 */
const { ipcMain, safeStorage } = require('electron');
const fs = require('node:fs');
const path = require('node:path');

const ENDPOINT = (process.env.SPARK_TODO_URL || '').replace(/\/$/, '');
const APP_ID = 'todo-list';
const host = ENDPOINT.replace(/^https?:\/\//, '');

module.exports = function projects({ app, work, mainWindow, say }) {
	const file = () => path.join(app.getPath('userData'), 'todo.json');
	const cache = () => path.join(work, '_projects.json');
	const fromMain = (event) => event.sender === mainWindow()?.webContents;

	function session() {
		try {
			const s = JSON.parse(fs.readFileSync(file(), 'utf8'));
			// a session made against another backend (a test one) is never sent to this one
			if (s.endpoint !== ENDPOINT) return null;
			return { username: s.username, token: safeStorage.decryptString(Buffer.from(s.secret, 'base64')) };
		} catch {
			return null;
		}
	}
	function keep(username, token) {
		if (!safeStorage.isEncryptionAvailable()) throw new Error('this computer cannot keep the sign-in encrypted');
		const tmp = file() + '.tmp';
		fs.mkdirSync(path.dirname(file()), { recursive: true });
		fs.writeFileSync(tmp, JSON.stringify({ endpoint: ENDPOINT, username, secret: safeStorage.encryptString(token).toString('base64') }, null, 2), { mode: 0o600 });
		fs.renameSync(tmp, file());
	}
	function forget() {
		fs.rmSync(file(), { force: true });
	}

	class SignedOut extends Error {}

	async function call(route, body, auth = true) {
		const headers = { 'content-type': 'application/json', 'x-parse-application-id': APP_ID };
		if (auth) {
			const s = session();
			if (!s) throw new SignedOut('not signed in to your todo list');
			headers['x-parse-session-token'] = s.token;
		}
		if (!ENDPOINT) throw new Error('no todo list is set for this Spark (SPARK_TODO_URL)');
		let res;
		try {
			res = await fetch(ENDPOINT + route, { method: 'POST', headers, body: JSON.stringify(body), signal: AbortSignal.timeout(10000) });
		} catch {
			throw new Error(`could not reach your todo list (${host})`);
		}
		let data = {};
		try {
			data = await res.json();
		} catch {}
		if (res.ok) return data;
		if (data.code === 209) {
			forget();
			throw new SignedOut('the todo list ended this sign-in: sign in again in Settings');
		}
		throw new Error(data.error || `the todo list answered ${res.status}`);
	}

	const status = () => {
		const s = session();
		return { signedIn: Boolean(s), username: s ? s.username : '', endpoint: host, keychain: safeStorage.isEncryptionAvailable() };
	};

	/** The projects as the todo list orders them (position, then name); a quiet one ("dormant") last. */
	async function list() {
		const { results = [] } = await call('/classes/Project', { _method: 'GET', limit: 1000 });
		const rows = results
			.filter((r) => r && typeof r.objectId === 'string' && typeof r.name === 'string' && r.name.trim())
			.map((r) => ({ id: r.objectId, name: r.name.trim().slice(0, 120), kind: typeof r.kind === 'string' ? r.kind : '', position: Number(r.position) || 0 }))
			.sort((x, y) => (x.kind === 'dormant') - (y.kind === 'dormant') || x.position - y.position || x.name.localeCompare(y.name))
			.map(({ id, name, kind }) => ({ id, name, kind }));
		try {
			fs.mkdirSync(work, { recursive: true });
			const tmp = cache() + '.tmp';
			fs.writeFileSync(tmp, JSON.stringify({ read: new Date().toISOString(), from: host, projects: rows }, null, 2));
			fs.renameSync(tmp, cache());
		} catch (err) {
			say?.(`projects: the list was not written for the engine (${err.message})`);
		}
		return rows;
	}

	ipcMain.handle('projects-status', (event) => (fromMain(event) ? status() : null));

	ipcMain.handle('projects-sign-in', async (event, given) => {
		if (!fromMain(event)) return null;
		const username = String((given && given.username) || '').trim();
		const password = String((given && given.password) || '');
		if (!username || !password) return { ...status(), error: 'give the email and the password of your todo list' };
		try {
			const me = await call('/login', { username, password, _method: 'GET' }, false);
			if (!me.sessionToken) throw new Error('the todo list gave no session');
			keep(username, me.sessionToken);
			say?.(`projects: signed in to ${host}`);
			return status();
		} catch (err) {
			const m = err.message || String(err);
			return { ...status(), error: /invalid username\/password|password/i.test(m) ? 'the todo list did not know that email and password' : m };
		}
	});

	ipcMain.handle('projects-sign-out', async (event) => {
		if (!fromMain(event)) return null;
		try {
			await call('/logout', {});
		} catch {}
		forget();
		fs.rmSync(cache(), { force: true });
		return status();
	});

	/** {projects: [{id, name, kind}]}, or {projects: [], signedIn: false} before a sign-in, or {projects: [], error}. */
	ipcMain.handle('projects-list', async (event) => {
		if (!fromMain(event)) return null;
		if (!session()) return { projects: [], signedIn: false };
		try {
			return { projects: await list(), signedIn: true };
		} catch (err) {
			return { projects: [], signedIn: Boolean(session()), error: err.message || String(err) };
		}
	});

	return { status, list };
};
