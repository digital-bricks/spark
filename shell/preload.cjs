/**
 * What the window gets from the app, as `window.spark`. Nothing else of Electron or Node reaches the page.
 *
 *   app                 true: the page is in the app, not a browser or NodeGX's preview
 *   pathForFile(file)   the path on disk of a File the creator dropped, for the engine's import job. Electron 32
 *                       removed `File.path`; this is its replacement (webUtils), and "" for a File not from the disk.
 *   chooseFolder(start) the macOS (or Windows) folder picker, opened at `start`: the folder chosen, or "" when the
 *                       creator cancels. The Settings page's export folder; a page cannot open one itself.
 *   calls.status()      the call relay as set: {relay, key, keychain, reachable, turn, sfu, keyOk,
 *                       usage: {month, gb, free, estimate}} (usage: calls through the SFU this month, estimated)
 *   calls.configure({relay, key})  the relay's address and host key, the key kept by the Keychain (an empty key
 *                       keeps the saved one): {relay, key} or {error}
 *   calls.start({title, project?})  a new call in its own window, the guest's link copied: {guest} or {error}
 *   projects.status()   the todo list's sign-in: {signedIn, username, endpoint, keychain}
 *   projects.signIn({username, password})  signs in (the session kept by the Keychain): the status, or it with {error}
 *   projects.signOut()  the status
 *   projects.list()     {projects: [{id, name, kind}], signedIn} or with {error}: the todo list's projects, in its order
 *   askClaude(text)     the Claude drawer: the request opened in Claude Desktop (claude://), and copied: {opened, copied}
 */
const { contextBridge, ipcRenderer, webUtils } = require('electron');

contextBridge.exposeInMainWorld('spark', {
  app: true,
  pathForFile: (file) => {
    try {
      return webUtils.getPathForFile(file);
    } catch {
      return '';
    }
  },
  chooseFolder: (start) => ipcRenderer.invoke('choose-folder', typeof start === 'string' ? start : ''),
  askClaude: (text) => ipcRenderer.invoke('ask-claude', typeof text === 'string' ? text : ''),
  projects: {
    status: () => ipcRenderer.invoke('projects-status'),
    signIn: (given) => ipcRenderer.invoke('projects-sign-in', given),
    signOut: () => ipcRenderer.invoke('projects-sign-out'),
    list: () => ipcRenderer.invoke('projects-list')
  },
  calls: {
    status: () => ipcRenderer.invoke('calls-status'),
    configure: (given) => ipcRenderer.invoke('calls-configure', given),
    start: (given) => ipcRenderer.invoke('calls-start', given)
  }
});
