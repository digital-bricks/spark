/**
 * Run by Electron for scripts/icon.mjs: draws an SVG at 1024 × 1024 on a transparent offscreen page and writes the
 * PNG. `electron scripts/icon-render.cjs <in.svg> <out.png>`.
 */
const { app, BrowserWindow } = require('electron');
const fs = require('node:fs');
const path = require('node:path');

const [svg, png] = process.argv.slice(-2).map((p) => path.resolve(p));
const SIZE = 1024;

app.disableHardwareAcceleration();
app.whenReady().then(async () => {
  const win = new BrowserWindow({
    width: SIZE, height: SIZE, show: false, transparent: true, frame: false, useContentSize: true,
    webPreferences: { offscreen: true }
  });
  win.webContents.setFrameRate(1);
  // Inline, without its XML declaration: the page is the SVG, at its own 1024 × 1024.
  const markup = fs.readFileSync(svg, 'utf8').replace(/^<\?xml[^>]*>\s*/, '');
  const page = `<!doctype html><html><body style="margin:0;background:transparent;overflow:hidden">${markup}</body></html>`;
  await win.loadURL(`data:text/html;base64,${Buffer.from(page).toString('base64')}`);
  await new Promise((r) => setTimeout(r, 300));
  let image = await win.webContents.capturePage();
  if (image.getSize().width !== SIZE) image = image.resize({ width: SIZE, height: SIZE, quality: 'best' });
  fs.writeFileSync(png, image.toPNG());
  app.exit(0);
});
