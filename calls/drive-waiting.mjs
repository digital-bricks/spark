// A webinar's waiting list, driven silently: a relay told to take three (WEBINAR_MAX, the drive's
// own: a real webinar takes 1,000), an audience of Node sockets and one plain Chrome for what a waiting page says.
//
//   cd calls && npx wrangler@4 dev --port 47931 --var WEBINAR_MAX:3 --var HOST_KEY:dev-host-key-for-local-tests-only
//   node calls/drive-waiting.mjs [--relay http://127.0.0.1:47931]
//
// What it checks: past the audience's size a registered attendee waits, told their place, and hears nothing of the
// webinar; the stage alone is told how many wait; an attendee whose socket closed keeps their place if their page
// comes back at once; when they do not, the first in line is let in and those behind move up; someone who gives up
// waiting leaves the line; a place the host frees (Remove) is given at once; the waiting page says where it is and
// comes in by itself; the end reaches those still waiting. Read from what each socket is told, not from close codes:
// a close the relay starts can reach a client late.
import { require } from './playwright.mjs';
const { chromium } = require('playwright-core');
const arg = (name, dflt) => (process.argv.includes(name) ? process.argv[process.argv.indexOf(name) + 1] : dflt);
const relay = arg('--relay', process.env.CALLS_URL || 'http://127.0.0.1:47931').replace(/\/$/, '');
const KEY = process.env.HOST_KEY || 'dev-host-key-for-local-tests-only';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const fails = [];
const check = (ok, what) => { console.log((ok ? 'ok   ' : 'FAIL ') + what); if (!ok) fails.push(what); };
let browser = null;
const crashed = async (e) => { check(false, 'the drive ran to its end: ' + String((e && e.stack) || e).split('\n').slice(0, 3).join(' / ')); await browser?.close().catch(() => {}); console.log(fails.length + ' failed'); process.exit(1); };
process.on('uncaughtException', crashed);
process.on('unhandledRejection', crashed);
async function until(fn, ms = 10000) { const end = Date.now() + ms; while (Date.now() < end) { if (await Promise.resolve(fn()).catch(() => false)) return true; await wait(200); } return false; }

for (let i = 0; i < 120 && !(await fetch(relay + '/health').then((r) => r.ok, () => false)); i++) await wait(500);
const made = await fetch(relay + '/webinars', { method: 'POST', headers: { Authorization: 'Bearer ' + KEY, 'Content-Type': 'application/json' }, body: JSON.stringify({ title: 'A small room', by: 'Sam' }) }).then((r) => r.json());
check(made.id && made.audience === 3, 'a webinar on a relay told to take three: ' + made.audience);
const api = (p) => relay + '/webinars/' + made.id + p;
const wsUrl = (q) => api('/ws').replace(/^http/, 'ws') + '?' + q;

/** One socket: what it was told (by type), its last waiting place, how it closed. */
function socket(q, c = {}) {
	Object.assign(c, { got: [], msgs: [], place: null, hello: null, closed: null, count: null });
	c.ws = new WebSocket(wsUrl(q));
	c.ws.onmessage = (e) => { if (e.data === 'pong') return; const m = JSON.parse(e.data); c.got.push(m.type); c.msgs.push(m); if (m.type === 'waiting') c.place = m.place; if (m.type === 'hello') c.hello = m; if (m.type === 'count') c.count = m; };
	c.ws.onclose = (e) => { c.closed = e.code; };
	c.ws.onerror = () => {};
	c.send = (m) => c.ws.send(JSON.stringify(m));
	return c;
}
async function guest(name) {
	const r = await fetch(api('/register'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name, consent: true }) }).then((x) => x.json());
	return { name, id: r.id, token: r.token };
}
const join = (g) => socket('t=' + g.token, g); // again: a new socket, what the last one was told forgotten
const inside = (g) => until(() => g.hello && g.hello.you.role === 'att');

// --- 1. three come in, the next two wait
const host = socket('host=' + made.host);
check(await until(() => host.hello), 'the host is in');
const g = [];
for (const name of ['Ana', 'Ben', 'Cleo', 'Dan', 'Eve', 'Finn']) g.push(await guest(name));
const [ana, ben, cleo, dan, eve, finn] = g;
for (const x of [ana, ben, cleo]) { join(x); await inside(x); }
check(ana.hello && ben.hello && cleo.hello, 'three registered attendees are in');
join(dan); await until(() => dan.place);
join(eve); await until(() => eve.place);
check(dan.place === 1 && eve.place === 2 && !dan.hello && !eve.hello, 'the fourth and the fifth wait, told their place (1 and 2), and are not in');
const info = await fetch(api('/info')).then((r) => r.json());
check(info.full === true && info.waiting === 2, '/info: full, two waiting');
check(await until(() => host.count && host.count.n === 3 && host.count.waiting === 2), 'the host is told: 3 watching, 2 on the waiting list');
check(await until(() => ana.count && ana.count.n === 3) && !('waiting' in ana.count), 'an attendee is told 3 watching, and nothing of who waits');

// --- 2. those who wait hear nothing of the webinar
host.send({ type: 'chat', text: 'Hello everyone' });
check(await until(() => ana.msgs.some((m) => m.type === 'batch' && (m.chat || []).some((l) => l.text === 'Hello everyone'))), 'the chat reaches an attendee');
await wait(600);
check(dan.got.every((t) => t === 'waiting') && eve.got.every((t) => t === 'waiting'), 'and not those who wait (told their place, nothing else): ' + JSON.stringify([...new Set(dan.got)]));

// --- 3. an attendee whose page opens again keeps their place
ben.ws.close();
await wait(300);
join(ben);
check(await inside(ben), 'Ben\'s socket closed and came back at once: he is in again');
await wait(1500);
check(dan.place === 1 && dan.closed === null && !dan.hello, '... and nobody took his place meanwhile');

// --- 4. an attendee leaves for good: after the moment their place is held, the first in line comes in
cleo.ws.close();
const t0 = Date.now();
check(await until(() => dan.got.includes('admitted'), 30000), `Cleo left: Dan is let in (told so) after ${Math.round((Date.now() - t0) / 1000)} s`);
check(Date.now() - t0 > 15000, '... not before the moment her place was held for her');
check(await until(() => eve.place === 1), 'Eve moves up to first');
join(dan);
check(await inside(dan), 'Dan\'s page connects again: he is in');
join(cleo); await until(() => cleo.place);
check(cleo.place === 2 && !cleo.hello, 'Cleo, back too late, waits behind Eve');

// --- 5. giving up, and the host's Remove
join(finn); await until(() => finn.place);
check(finn.place === 3, 'Finn waits third');
eve.ws.close();
check(await until(() => cleo.place === 1 && finn.place === 2), 'Eve gives up: Cleo and Finn move up');
host.send({ type: 'remove', who: ana.id });
check(await until(() => ana.got.includes('removed')), 'the host removes Ana');
check(await until(() => cleo.got.includes('admitted'), 5000), 'her place is given at once: Cleo is let in');
join(cleo);
check(await inside(cleo), 'Cleo is in');
check(await until(() => finn.place === 1), 'Finn is first');
check(await until(() => host.count && host.count.n === 3 && host.count.waiting === 1), 'the host is told: 3 watching, 1 on the waiting list');

// --- 6. what a waiting page says, and that it comes in by itself
browser = await chromium.launch({ executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true, args: ['--mute-audio'] });
const page = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
page.on('pageerror', (e) => console.log('  pageerror:', e.message));
await page.goto(`${relay}/w/${made.id}#auto=1&name=Zoe`, { timeout: 90000 });
check(await until(() => page.evaluate(() => !document.getElementById('ended').hidden && /number 2 on the waiting list/.test(document.getElementById('endedText').textContent))), 'Zoe\'s page: "' + (await page.textContent('#endedTitle')) + '" / "' + (await page.textContent('#endedText')) + '"');
finn.ws.close();
check(await until(() => page.evaluate(() => /next on the waiting list/.test(document.getElementById('endedText').textContent))), 'Finn gives up: her page says she is next');
host.send({ type: 'remove', who: ben.id });
check(await until(() => page.evaluate(() => document.getElementById('ended').hidden), 8000), 'a place is freed: her page comes in by itself (the notice gone)');
check(await until(() => host.count && host.count.n === 3 && !host.count.waiting), 'the host is told: 3 watching, nobody waiting');

// --- 7. the end reaches those who wait
const gus = join(await guest('Gus'));
await until(() => gus.place);
check(gus.place === 1, 'Gus waits');
host.send({ type: 'end' });
check(await until(() => gus.got.includes('end')), 'the host ends the webinar: Gus, still waiting, is told');

await browser.close();
for (const x of [host, ...g, gus]) try { x.ws.close(); } catch {}
console.log(fails.length ? fails.length + ' failed' : 'all passed');
process.exit(fails.length ? 1 : 0);
