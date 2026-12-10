/**
 * The app as a renderer of covers to pictures: `Spark --render <cover-1.json> <cover-1.png> […]` draws
 * each cover the engine wrote (engine/covers.py) at its size (1280×720; a Short's, 1080×1920) in the app's own Chromium, offscreen, and writes it as a PNG,
 * then quits (0, or 1 and why). The engine runs it, with this command line in SPARK_RENDERER (main.cjs sets it); from
 * the checkout it is `electron shell --render …`.
 *
 * A cover is drawn by the window's own Cover component (ui/components/Cover), the one the composer in the chat shows the
 * creator: the deploy in ui-dist opened with Cover/Render as its root instead of the App, the spec put on the page before
 * it boots, and the spec's folder served beside it at app://spark/_files/ for its frames. So what the creator composed
 * is what is drawn.
 *
 * A second process beside the app, with an Electron folder of its own (a temporary one), no window, no Dock icon, no
 * engine. Nothing from the network is fetched: the deploy, the spec and its frames are files on disk.
 */
const { app, BrowserWindow, net, protocol, session } = require('electron');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const SIZE = { width: 1280, height: 720 }; // unless the spec says (`size`: [width, height])
const TIMEOUT = 30000; // ms for one cover
const UI = path.join(__dirname, 'ui-dist');
const ROOT = '/Cover/Render';

/** The deploy's index.html, opened on `root` with `globals` on the page before anything of the app runs. */
function rooted(root, globals) {
  const index = fs.readFileSync(path.join(UI, 'index.html'), 'utf8');
  const before = `<script>${Object.entries(globals).map(([k, v]) => `window.${k} = ${JSON.stringify(v)};`).join('')}</script>`;
  // projectData is set by the deploy's index-<hash>.js; its root is changed before noodl.deploy.js renders it.
  const after = `<script>window.projectData.rootComponent = ${JSON.stringify(root)};</script>`;
  return index
    .replace('<head>', `<head>${before}`)
    .replace(/(<script src="\/index-[0-9a-f]+\.js"><\/script>)/, `$1${after}`);
}

/** Resolves once the cover is drawn: its box is on the page, its pictures and fonts are loaded and its lines are fitted. */
const DRAWN = `(async () => {
  const until = Date.now() + ${TIMEOUT - 2000};
  const ready = () => {
    const box = document.querySelector('[data-cover]');
    if (!box) return false;
    const pictures = [...box.querySelectorAll('img')];
    return pictures.length > 0 && pictures.every((i) => i.complete && i.naturalWidth > 0);
  };
  while (!ready()) {
    if (Date.now() > until) throw new Error('the cover did not draw: ' + (document.querySelector('[data-cover]') ? 'a picture did not load' : 'no cover on the page'));
    await new Promise((r) => setTimeout(r, 50));
  }
  await document.fonts.ready;
  await new Promise((r) => setTimeout(r, 250)); // a line made smaller is measured once its font is in
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
})()`;

module.exports = function render(args) {
  const pairs = [];
  for (let i = 0; i + 1 < args.length; i += 2) pairs.push([path.resolve(args[i]), path.resolve(args[i + 1])]);
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), 'spark-render-'));
  app.setPath('userData', scratch);
  app.commandLine.appendSwitch('force-device-scale-factor', '1');
  app.dock?.hide();
  app.on('window-all-closed', () => {}); // each cover's window is closed when drawn: that is not the end
  const done = (code, message) => {
    if (message) console.error(`render: ${message}`);
    fs.rmSync(scratch, { recursive: true, force: true });
    app.exit(code);
  };
  if (!pairs.length || args.length % 2) return done(2, 'give <cover.json> <picture.png>, one pair or more');
  if (!fs.existsSync(path.join(UI, 'index.html'))) return done(1, `there is no window to draw with: ${UI} is empty (npm run ui)`);

  let current = null; // the spec being drawn: its page and its folder
  app.whenReady().then(async () => {
    session.defaultSession.webRequest.onBeforeRequest((details, callback) =>
      callback({ cancel: !/^(app|data|file):/.test(details.url) }));
    protocol.handle('app', (request) => {
      const url = new URL(request.url);
      const at = decodeURIComponent(url.pathname);
      if (at === '/cover.html') return new Response(current.page, { headers: { 'content-type': 'text/html' } });
      const [base, inside] = at.startsWith('/_files/') ? [current.folder, at.slice('/_files/'.length)] : [UI, at];
      const file = path.normalize(path.join(base, inside));
      if (!file.startsWith(base + path.sep) || !fs.existsSync(file)) return new Response('Not found', { status: 404 });
      return net.fetch(pathToFileURL(file).href);
    });
    try {
      for (const [given, picture] of pairs) {
        const spec = JSON.parse(fs.readFileSync(given, 'utf8'));
        const size = Array.isArray(spec.size) ? { width: spec.size[0], height: spec.size[1] } : SIZE;
        current = { folder: path.dirname(given), page: rooted(ROOT, { __sparkCover: { spec, files: 'app://spark/_files/' } }) };
        const win = new BrowserWindow({
          ...size, useContentSize: true, show: false, frame: false,
          webPreferences: { offscreen: true, sandbox: true, contextIsolation: true, nodeIntegration: false }
        });
        const timer = setTimeout(() => done(1, `${given} did not draw in ${TIMEOUT / 1000} s`), TIMEOUT);
        await win.loadURL('app://spark/cover.html');
        await win.webContents.executeJavaScript(DRAWN);
        let image = await win.webContents.capturePage({ x: 0, y: 0, ...size });
        const got = image.getSize();
        if (got.width !== size.width || got.height !== size.height) image = image.resize(size);
        fs.writeFileSync(picture, image.toPNG());
        clearTimeout(timer);
        win.destroy();
        console.log(`render: ${picture}`);
      }
      done(0);
    } catch (err) {
      done(1, err.message);
    }
  });
};
