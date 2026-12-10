/**
 * The preload of a web page tab: a page from the internet, in a <webview> of a Spark call's
 * window, mirrored to the learner like any tab. It runs before the page, in its own world (contextIsolation): the
 * site never sees what is here. It takes the room's shim (rrweb and room/web/shim.js, from the engine through the
 * shell: a sandboxed preload reads no files) and runs it in this world, with a bridge to the call window:
 *
 *   up(m)    what the shim says (rrweb's events, the page's sounds, its fields at the end) to the call window's page
 *   on(fn)   what the trainer's page asks of it (a full snapshot, the learner's hands, collect)
 *
 * Nothing is exposed to the page's own world (no contextBridge), so a site cannot write into the lesson.
 */
const { ipcRenderer } = require('electron');

const shim = ipcRenderer.sendSync('spark-web-shim');
if (typeof shim === 'string' && shim) {
  window.__sparkWebBridge = {
    up: (m) => ipcRenderer.sendToHost('spark', m),
    on: (fn) => ipcRenderer.on('spark', (_e, m) => fn(m))
  };
  try {
    (0, eval)(shim);
  } catch (err) {
    ipcRenderer.sendToHost('spark', { spark: 'tab', k: 'broken', why: String(err && err.message) });
  }
}
