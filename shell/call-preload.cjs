/**
 * What a call window's page (app://call/call.html, calls/call.html) gets from the app, as `window.sparkCall`: its
 * recording, handed to the shell a chunk at a time and saved to Meetings when it stops (calls.cjs), and what to share
 * of the screen. Nothing else.
 *
 *   begin({started})               a new recording: its take id
 *   chunk(take, track, ArrayBuffer) a piece of the mic or system track, written to disk as it comes
 *   finish(take, rec)              the recording stopped: {slug, title} of the meeting made, or {error}
 *   ended()                        the call is over
 *   usage(bytes)                   an estimate of what a call through the SFU took from Cloudflare this last minute
 *   sources()                      the screens and windows to share: {sources:[{id,name,screen,thumb}], sound} or {error}
 *   choose({id, name, sound})      what the next getDisplayMedia shares, and whether with the computer's sound
 *   privacy()                      opens macOS's Screen & System Audio Recording settings
 *   lesson({title, learner})       a lesson room on this call's relay: {trainer, learner} (its two pages), or {error}
 *   webVideo(webContentsId)        a web page tab of the lesson as a video source: {id} for getUserMedia, or {error}
 *   webGo(webContentsId, url)      a web page tab goes to that address, if it is on the internet: {ok} or {error}
 *   webinar({live, events, final?, registrants?})   a webinar's host window: what is going on, for Claude
 *                                  (get_webinar_live) and the webinar's pack
 *   share(what, opts)              the lesson's pack for the learner: 'status'; 'share' {days: 7|30|90,
 *                                  sound}; 'unshare' (revoke). The engine's answer, or {error}
 */
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('sparkCall', {
  begin: (info) => ipcRenderer.invoke('call-begin', info),
  chunk: (take, track, data) => ipcRenderer.send('call-chunk', take, track, data),
  finish: (take, rec) => ipcRenderer.invoke('call-finish', take, rec),
  ended: () => ipcRenderer.send('call-ended'),
  usage: (bytes) => ipcRenderer.send('call-usage', bytes),
  sources: () => ipcRenderer.invoke('call-sources'),
  choose: (pick) => ipcRenderer.invoke('call-choose', pick),
  privacy: () => ipcRenderer.send('call-privacy'),
  lesson: (info) => ipcRenderer.invoke('call-lesson', info),
  webVideo: (id) => ipcRenderer.invoke('call-web-video', id),
  webGo: (id, url) => ipcRenderer.invoke('call-web-go', id, url),
  share: (what, opts) => ipcRenderer.invoke('call-share', what, opts),
  webinar: (what) => ipcRenderer.invoke('webinar-live', what)
});
