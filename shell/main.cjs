/**
 * Spark as a desktop app. One window on the deployed `ui/`
 * (`ui-dist/`, made by `npm run ui`), and the
 * engine as a child process: started here with a fresh token on a free port, handed to the window as
 * `?engine=<port>&token=<token>` (the App's "Find the engine" reads them), and stopped when the app quits by closing its
 * stdin (`serve --stop-with-stdin`): however the app ends, a crash or a force quit included, the pipe closes and the
 * engine stops with it, on Windows too.
 * The MCP, which Claude Desktop starts, finds the same engine through `<work>/_engine.json`, which the engine writes.
 *
 *   npm start                 the app, from this folder (the engine is the repo's `engine/`, run with python3)
 *   npm start -- --smoke [--route <path> --expect <text>]
 *                             starts, waits for the window to draw and reach the engine (and for <text> on <path>),
 *                             prints the result, quits (0/1); SPARK_SMOKE_SHOT=<file.png> keeps a picture
 *   electron . --render <page.html> <picture.png> […]
 *                             no window and no engine: each page drawn at 1280×720 to a PNG (render.cjs); the engine runs
 *                             it for covers, from SPARK_RENDERER, which is set here
 *
 * The window is served from `app://spark/`, not `file://`: the deploy writes absolute asset URLs (`/noodl.deploy.js`)
 * and the router navigates by path (`/project/<slug>`), and on `file://` both would point at the root of the disk.
 * Every path that is not a file of the deploy is answered with `index.html`, as a host does for a single-page app.
 *
 * io.digitalbricks.spark://project/<slug> and io.digitalbricks.spark://review/<slug> bring the window forward on
 * that page: the panel in the chat's "Open in Spark" (the extension opens the link, mcp/panel.js). No spark:// scheme:
 * Readdle's Spark mail app uses that one, so the scheme is the bundle id.
 *
 *   SPARK_WORK     the work folder (default: ~/Spark)
 *   SPARK_PYTHON   the Python to run the engine with (default: the app's own when packaged, python3 from here)
 *   SPARK_USER_DATA  Electron's own folder somewhere else (the smoke run, so it leaves no trace)
 *
 * Packaged, the app needs nothing installed (scripts/vendor.mjs): its resources hold the engine, a
 * Python (python/) and ffmpeg and ffprobe (bin/, their libraries in lib/), and bin/ goes first on the engine's PATH, so
 * every `ffmpeg` the engine runs is the app's, LGPL, whatever the creator has installed. bin/ is also where
 * whisper-cli goes. From this folder (`npm start`) the engine runs on the computer's python3 and ffmpeg, as in
 * a terminal.
 */
const { app, BrowserWindow, Menu, clipboard, dialog, ipcMain, net, protocol, shell } = require('electron');
const { spawn, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

if (process.env.SPARK_USER_DATA) {
  app.setPath('userData', path.resolve(process.env.SPARK_USER_DATA));
  app.setAppLogsPath(path.join(app.getPath('userData'), 'logs'));
} else {
  // Electron would name its own folder after productName, Spark, which Readdle's Spark mail app may also use: this one
  // is named after the bundle id, which no other app has.
  app.setPath('userData', path.join(app.getPath('appData'), 'io.digitalbricks.spark'));
}

const args = process.argv.slice(app.isPackaged ? 1 : 2).filter((a) => a !== '.');
const smoke = args.includes('--smoke');
const option = (name) => (args.includes(name) ? args[args.indexOf(name) + 1] : null);
const HOST = 'spark';
const UI = path.join(__dirname, 'ui-dist');
// Packaged, the engine is in the app's resources (extraResources); here it is the repo's.
const ENGINE_ROOT = app.isPackaged ? process.resourcesPath : path.join(__dirname, '..');
const WORK = path.resolve((process.env.SPARK_WORK || path.join(os.homedir(), 'Spark')).replace(/^~(?=$|[\\/])/, os.homedir()));
// The app's own Python (python-build-standalone's layout: python/bin/python3 on the Mac, python/python.exe on Windows).
const BUNDLED_PYTHON = path.join(ENGINE_ROOT, 'python', process.platform === 'win32' ? 'python.exe' : path.join('bin', 'python3'));
const PYTHON = process.env.SPARK_PYTHON || (app.isPackaged ? BUNDLED_PYTHON : process.platform === 'win32' ? 'python' : 'python3');
// The call page: calls/call.html, the same file the relay serves to the guest; packaged, in the resources.
const CALLS = app.isPackaged ? path.join(process.resourcesPath, 'calls') : path.join(__dirname, '..', 'calls');
const STOP_GRACE = 5000; // ms between asking the engine to stop and killing it, as it gives its own jobs (api.py STOP_GRACE)

protocol.registerSchemesAsPrivileged([
  { scheme: 'app', privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true } }
]);

// The app as a renderer of pages (covers): a process of its own beside the app, which draws and quits (render.cjs).
if (args[0] === '--render') return require('./render.cjs')(args.slice(1));

// One Spark at a time: two engines on one work folder would each write _engine.json, and the MCP would follow
// whichever wrote last.
if (!smoke && !app.requestSingleInstanceLock()) app.exit(0);

let win = null;
let engine = null; // {proc, port, token, pid}
let asked = null; // a io.digitalbricks.spark:// link that came before the window
let quitting = false;
let log = null;
// Calls: the relay's settings, a call's window, its recording into Meetings.
const calls = require('./calls.cjs')({ app, root: CALLS, mainWindow: () => win, engine: () => engine, say: (line) => say(line) });
// The todo list's projects: a meeting's and a call's project picked from them.
require('./projects.cjs')({ app, work: WORK, mainWindow: () => win, say: (line) => say(line) });

function say(line) {
  if (smoke) console.log(`smoke: ${line}`);
  log?.write(`[shell] ${line}\n`);
}

/** The engine's environment. Packaged: the app's bin/ first on the PATH; nothing from a Python the creator may have set
 *  up (PYTHONHOME, PYTHONPATH, their user site-packages) reaches the app's Python; and no .pyc is written, as the
 *  resources are inside the signed app and a file added there breaks its signature. The engine's jobs (api.py runs them
 *  with sys.executable) inherit all of it.
 *  Until 2026-10-24 the Homebrew folders were put on the PATH here: a Mac app started from the Finder has
 *  /usr/bin:/bin…, where python3 is Apple's 3.9 and there is no ffmpeg. The packaged app has its own now, and `npm start`
 *  runs from a terminal, whose PATH has them. */
function engineEnv() {
  const env = { ...process.env, SPARK_WORK: WORK, PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8' };
  delete env.ELECTRON_RUN_AS_NODE;
  // This app, run again as a renderer of covers (render.cjs): packaged, its executable; here, Electron on this folder.
  env.SPARK_RENDERER = JSON.stringify([process.execPath, ...(app.isPackaged ? [] : [__dirname]), '--render']);
  // Spark Calls' settings (calls.cjs): the engine reads the relay's address from it for a lesson started on its own
  // (one relay). The host key in it is encrypted by the system, and the engine never reads it.
  env.SPARK_CALLS_CONFIG = path.join(app.getPath('userData'), 'calls.json');
  if (app.isPackaged) {
    const key = Object.keys(env).find((k) => k.toUpperCase() === 'PATH') || 'PATH'; // `Path` on Windows
    env[key] = [path.join(ENGINE_ROOT, 'bin'), env[key]].filter(Boolean).join(path.delimiter);
    for (const name of ['PYTHONHOME', 'PYTHONPATH', 'PYTHONSTARTUP', 'PYTHONUSERBASE']) delete env[name];
    env.PYTHONNOUSERSITE = '1';
    env.PYTHONDONTWRITEBYTECODE = '1';
  }
  return env;
}

/** What the engine's `ffmpeg` and `ffprobe` are, asked of the engine's Python in the engine's environment (the smoke
 *  run reports it, and npm run check holds the packaged app to its own). */
function engineTools() {
  const code = 'import json, shutil, sys; print(json.dumps({"python": sys.executable, "version": sys.version.split()[0], '
    + '"ffmpeg": shutil.which("ffmpeg"), "ffprobe": shutil.which("ffprobe"), "whisper-cli": shutil.which("whisper-cli")}))';
  const run = spawnSync(PYTHON, ['-c', code], { cwd: ENGINE_ROOT, env: engineEnv(), encoding: 'utf8', windowsHide: true });
  try {
    return JSON.parse(run.stdout);
  } catch {
    return { error: (run.stderr || run.error?.message || '').trim().split('\n').pop() };
  }
}

/** Starts the engine and resolves with its first line, {port, token, pid}. Everything it says after goes to the log. */
function startEngine() {
  return new Promise((resolve, reject) => {
    const proc = spawn(PYTHON, ['-m', 'engine', 'serve', '--port', '0', '--stop-with-stdin'], {
      cwd: ENGINE_ROOT,
      env: engineEnv(),
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true
    });
    let first = '';
    let ready = false;
    proc.stdout.setEncoding('utf8');
    proc.stdout.on('data', (chunk) => {
      if (ready) return log.write(chunk);
      first += chunk;
      const end = first.indexOf('\n');
      if (end < 0) return;
      ready = true;
      log.write(first.slice(end + 1));
      try {
        const found = JSON.parse(first.slice(0, end)); // not logged: the token is the engine's only lock
        resolve({ proc, port: found.port, token: found.token, pid: found.pid });
      } catch {
        reject(new Error(`the engine's first line is not its address: ${first.slice(0, end)}`));
      }
    });
    proc.stderr.on('data', (chunk) => log.write(chunk));
    proc.on('error', (err) => reject(new Error(`could not start ${PYTHON}: ${err.message}`)));
    proc.on('exit', (code, signal) => {
      log.write(`[shell] the engine exited (${signal || code})\n`);
      if (!ready) return reject(new Error(`the engine stopped before it was ready (${signal || code})`));
      if (engine?.proc === proc) engineLost();
    });
  });
}

/** Asks the engine to stop by closing its stdin (it stops its running job and removes _engine.json), and kills it if it
 *  has not after STOP_GRACE. */
function stopEngine() {
  const running = engine;
  engine = null;
  if (!running || running.proc.exitCode !== null) return Promise.resolve();
  return new Promise((resolve) => {
    const timer = setTimeout(() => running.proc.kill('SIGKILL'), STOP_GRACE);
    running.proc.once('exit', () => (clearTimeout(timer), resolve()));
    running.proc.stdin.end();
  });
}

/** The engine stopped by itself while the app runs. Started again once; a second loss is shown and the app quits,
 *  since a window without its engine can show nothing. */
let restarted = false;
async function engineLost() {
  engine = null;
  if (quitting) return;
  if (restarted || smoke) return fail('The engine stopped.');
  restarted = true;
  try {
    engine = await startEngine();
    say(`the engine stopped; started again on port ${engine.port}`);
    win?.loadURL(home());
  } catch (err) {
    fail(err.message);
  }
}

function fail(message) {
  say(`failed: ${message}`);
  if (smoke) return quit(1);
  dialog.showErrorBox('Spark could not start its engine', `${message}\n\nWhat it said is in ${logFile()}`);
  quit(1);
}

function logFile() {
  return path.join(app.getPath('logs'), 'engine.log');
}

function home(route = '/') {
  const url = new URL(route, `app://${HOST}/`);
  url.searchParams.set('engine', String(engine.port));
  url.searchParams.set('token', engine.token);
  return url.href;
}

/** app://call/…: call.html, or a file of calls/assets/mediapipe (the blur's runtime and model). Nothing else. */
const CALL_CSP = "default-src 'none'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; " +
  "connect-src 'self' https: wss: http://127.0.0.1:* ws://127.0.0.1:*; img-src 'self' data: blob:; media-src blob: mediastream:; " +
  "font-src 'self' data:; worker-src 'self' blob:; frame-src http://127.0.0.1:* https:; object-src 'none'; base-uri 'none'; form-action 'none'";
const WEBINAR_CSP = CALL_CSP.replace("img-src 'self' data: blob:", "img-src 'self' data: blob: https:").replace("style-src 'self' 'unsafe-inline'", "style-src 'self' 'unsafe-inline' https:").replace("font-src 'self' data:", "font-src 'self' data: https:");
const CALL_TYPES = { '.mjs': 'text/javascript', '.js': 'text/javascript', '.wasm': 'application/wasm', '.tflite': 'application/octet-stream' };
async function callFile(pathname) {
  if (pathname === '/webinar.html') {
    // a webinar's host window (calls.cjs openWebinar): the call window's policy, and a presented page's pictures, fonts
    // and styles from anywhere (its snapshot, shown read-only); its own frames come from the relay (https)
    const page = await net.fetch(pathToFileURL(path.join(CALLS, 'webinar.html')).href);
    return new Response(page.body, { headers: { 'Content-Type': 'text/html; charset=utf-8', 'Content-Security-Policy': WEBINAR_CSP } });
  }
  if (pathname === '/call.html') {
    // its policy, as the relay gives the guest's copy (calls/worker.js), but for Spark's side: the relay (https, or this
    // Mac's in a drive), the lesson's trainer page from the engine (127.0.0.1), the blur's runtime from app://call. The
    // window holds Spark's bridge, so nothing else may run or load in it. frame-src https: in case a web page tab's
    // webview counts as a frame (the drives' site is on 127.0.0.1, so they cannot tell).
    const page = await net.fetch(pathToFileURL(path.join(CALLS, 'call.html')).href);
    return new Response(page.body, { headers: { 'Content-Type': 'text/html; charset=utf-8', 'Content-Security-Policy': CALL_CSP } });
  }
  const root = path.join(CALLS, 'assets', 'mediapipe');
  const wanted = pathname.startsWith('/mediapipe/') && path.normalize(path.join(CALLS, 'assets', decodeURIComponent(pathname)));
  const type = wanted && CALL_TYPES[path.extname(wanted)];
  if (!type || !wanted.startsWith(root + path.sep) || !fs.existsSync(wanted)) return new Response('Not found', { status: 404 });
  return new Response(await fs.promises.readFile(wanted), { headers: { 'Content-Type': type } });
}

/** app://spark/<path>: a file of the deploy, or index.html for a route. Nothing outside ui-dist. */
function serveUi() {
  protocol.handle('app', (request) => {
    const url = new URL(request.url);
    // app://call/call.html: a call's own window (calls.cjs). That file, and the background blur's (calls/assets/mediapipe).
    if (url.host === 'call') return callFile(url.pathname);
    if (url.host !== HOST) return new Response('Not found', { status: 404 });
    const wanted = path.normalize(path.join(UI, decodeURIComponent(url.pathname)));
    const inside = wanted.startsWith(UI + path.sep);
    const file = inside && fs.existsSync(wanted) && fs.statSync(wanted).isFile() ? wanted : path.join(UI, 'index.html');
    return net.fetch(pathToFileURL(file).href);
  });
}

function openWindow() {
  win = new BrowserWindow({
    width: 1280,
    height: 840,
    minWidth: 960,
    minHeight: 640,
    title: 'Spark',
    backgroundColor: '#18161a', // --background, so the window does not flash white before the page draws
    show: !smoke,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false
    }
  });
  // The window shows Spark and nothing else: a link elsewhere opens in the browser, a navigation elsewhere does not
  // happen.
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//.test(url)) shell.openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (event, url) => {
    if (new URL(url).protocol === 'app:') return;
    event.preventDefault();
    if (/^https?:\/\//.test(url)) shell.openExternal(url);
  });
  win.on('closed', () => (win = null));
  win.loadURL(home());
  return win;
}

/** The folder picker for the Settings page (preload's chooseFolder): the folder chosen, or "" when cancelled. The engine
 *  checks the path when the page saves it, as it checks one typed in. */
ipcMain.handle('choose-folder', async (event, start) => {
  if (!win || event.sender !== win.webContents) return '';
  const found = await dialog.showOpenDialog(win, {
    title: 'Where Spark exports',
    buttonLabel: 'Export here',
    defaultPath: start && path.isAbsolute(start) ? start : os.homedir(),
    properties: ['openDirectory', 'createDirectory']
  });
  return found.canceled ? '' : found.filePaths[0] || '';
});

/** The Claude drawer's hand-off (the redesign's phase 5): Spark runs no model of its own, so what the creator asks goes
 *  to Claude Desktop, with what they were looking at named in it. It is copied too, for a Claude that opens without
 *  it (an older one, or one not signed in): {opened, copied}. */
ipcMain.handle('ask-claude', async (event, text) => {
  if (!win || event.sender !== win.webContents || typeof text !== 'string' || !text.trim()) return { opened: false, copied: false };
  const asked = text.slice(0, 4000);
  clipboard.writeText(asked);
  let opened = true;
  try {
    await shell.openExternal('claude://claude.ai/new?q=' + encodeURIComponent(asked));
  } catch {
    opened = false; // no Claude Desktop on this Mac
  }
  return { opened, copied: true };
});

/** Reload goes back through home(): the page reads the engine from its URL once, and the router drops the query. */
function menu() {
  const reload = { label: 'Reload', accelerator: 'CmdOrCtrl+R', click: () => win?.loadURL(home()) };
  const view = { label: 'View', submenu: [reload, { role: 'toggleDevTools' }, { type: 'separator' }, { role: 'resetZoom' }, { role: 'zoomIn' }, { role: 'zoomOut' }, { type: 'separator' }, { role: 'togglefullscreen' }] };
  const template = [
    ...(process.platform === 'darwin' ? [{ role: 'appMenu' }] : [{ role: 'fileMenu' }]),
    { role: 'editMenu' },
    view,
    { role: 'windowMenu' }
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

/** What pathForFile says of a File from the disk: index.html is given to a file input in the page through the DevTools
 *  protocol, as a file the creator picked or dropped would be, since a File made in the page has no path. */
async function droppedPath() {
  const dbg = win.webContents.debugger;
  try {
    dbg.attach('1.3');
    await win.webContents.executeJavaScript(`{ const i = document.createElement('input'); i.type = 'file'; i.id = 'smoke-file'; i.hidden = true; document.body.append(i); }`);
    const { root } = await dbg.sendCommand('DOM.getDocument');
    const { nodeId } = await dbg.sendCommand('DOM.querySelector', { nodeId: root.nodeId, selector: '#smoke-file' });
    await dbg.sendCommand('DOM.setFileInputFiles', { nodeId, files: [path.join(UI, 'index.html')] });
    return await win.webContents.executeJavaScript(`(() => { const i = document.getElementById('smoke-file'); const p = window.spark.pathForFile(i.files[0]); i.remove(); return p; })()`);
  } catch (err) {
    return `failed: ${err.message}`;
  } finally {
    if (dbg.isAttached()) dbg.detach();
  }
}

/** --smoke: the page drew Spark, and from the page (its origin, its CORS) the engine answered with the projects.
 *  With --route <path> --expect <text>, the window is then opened on that path, as a reload there would, and the text
 *  has to appear: the router works on app://. */
async function smokeCheck() {
  const timer = setTimeout(() => fail('the window did not draw in 60 s'), 60000);
  const loaded = () => new Promise((resolve) => win.webContents.once('did-finish-load', resolve));
  // any of the texts given (a first page is Home, or Welcome on a first run)
  const waitFor = (...texts) => `(async () => {
    const there = () => ${JSON.stringify(texts)}.some((t) => document.body.innerText.includes(t));
    for (let i = 0; i < 100 && !there(); i++) await new Promise((r) => setTimeout(r, 100));
    return there();
  })()`;
  const run = (code) => win.webContents.executeJavaScript(code).catch((err) => ({ error: err.message }));
  await loaded();
  const check = `(async () => {
    const firstPage = await ${waitFor('Today', 'What will you use Spark for?')};
    const engineUrl = window.Noodl?.Variables?.engineUrl, token = window.Noodl?.Variables?.engineToken;
    const res = await fetch(engineUrl + '/projects?token=' + token);
    const body = await res.json();
    return { title: document.title, firstPage, engineUrl, status: res.status,
             projects: Array.isArray(body) ? body.length : (body.projects || []).length, pathFor: typeof window.spark?.pathForFile,
             chooser: typeof window.spark?.chooseFolder };
  })()`;
  const seen = await run(check);
  seen.pathFor = await droppedPath();
  const index = path.join(UI, 'index.html');
  let ok = seen.firstPage && seen.status === 200 && seen.engineUrl === `http://127.0.0.1:${engine?.port}` && seen.pathFor === index;
  const route = option('--route');
  if (route) {
    win.loadURL(home(route));
    await loaded();
    seen.route = route;
    seen.found = await run(waitFor(option('--expect') || ''));
    seen.at = await run('location.pathname');
    // A page with a player (Review): the draft has to play from the engine, from this origin.
    seen.video = await run(`(async () => {
      for (let i = 0; i < 100 && !(document.querySelector('video')?.readyState >= 1); i++) await new Promise((r) => setTimeout(r, 100));
      const v = document.querySelector('video');
      return v ? { readyState: v.readyState, duration: v.duration, error: v.error?.message || null } : null;
    })()`);
    ok = ok && seen.found === true && (!seen.video || seen.video.readyState >= 1);
  }
  seen.tools = engineTools();
  clearTimeout(timer);
  say(JSON.stringify({ ...seen, enginePid: engine?.pid }));
  if (process.env.SPARK_SMOKE_SHOT) {
    const image = await win.webContents.capturePage();
    fs.writeFileSync(process.env.SPARK_SMOKE_SHOT, image.toPNG());
  }
  say(ok ? 'ok' : 'not ok');
  quit(ok ? 0 : 1);
}

async function quit(code = 0) {
  quitting = true;
  // a call's recording still being taken in (an hour's takes a minute or two): wait for it, ten minutes at most;
  // what is not done by then is taken in when Spark starts again (calls.recover)
  await Promise.race([calls.handingOver(), new Promise((r) => setTimeout(r, 10 * 60 * 1000))]);
  await stopEngine();
  app.exit(code);
}

/** io.digitalbricks.spark://project/<slug> or review/<slug>: the window on that page, in front. Anything else: just in front. */
function follow(link) {
  if (!win || !engine) return void (asked = link);
  try {
    const url = new URL(link);
    const [slug] = url.pathname.split('/').filter(Boolean);
    if (url.protocol === 'io.digitalbricks.spark:' && ['project', 'review'].includes(url.host) && slug) {
      win.loadURL(home(`/${url.host}/${encodeURIComponent(decodeURIComponent(slug))}`));
    }
  } catch {}
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
}

// Packaged, the app is the links' handler (electron-builder's `protocols`). From this folder it does not claim them:
// that would take them from the installed app on this computer; a link from here opens the installed one.
if (!smoke && app.isPackaged) app.setAsDefaultProtocolClient('io.digitalbricks.spark');
app.on('open-url', (event, link) => (event.preventDefault(), follow(link))); // the Mac
app.on('second-instance', (event, argv) => {
  const link = argv.find((a) => a.startsWith('io.digitalbricks.spark://')); // Windows: the link is the second copy's argument
  if (link) return follow(link);
  if (!win) return;
  if (win.isMinimized()) win.restore();
  win.focus();
});

app.on('before-quit', (event) => {
  if (quitting) return;
  event.preventDefault();
  quit(0);
});

app.on('window-all-closed', () => quit(0));

app.whenReady().then(async () => {
  if (!fs.existsSync(path.join(UI, 'index.html'))) return fail(`there is no window to show: ${UI} is empty (npm run ui)`);
  fs.mkdirSync(app.getPath('logs'), { recursive: true });
  log = fs.createWriteStream(logFile(), { flags: 'a' });
  log.write(`\n[shell] ${new Date().toISOString()} Spark ${app.getVersion()}, work folder ${WORK}\n`);
  try {
    engine = await startEngine();
  } catch (err) {
    return fail(err.message);
  }
  say(`engine on port ${engine.port}, pid ${engine.pid}, work folder ${WORK}`);
  serveUi();
  calls.permissions();
  calls.recover().catch((err) => say(`[calls] ${err.message}`)); // a recording left from before, into Meetings
  menu();
  openWindow();
  const first = asked || args.find((a) => a.startsWith('io.digitalbricks.spark://'));
  if (first) win.webContents.once('did-finish-load', () => follow(first));
  if (smoke) smokeCheck();
});
