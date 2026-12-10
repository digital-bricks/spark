/* "Your lesson": the pack the trainer shared after the lesson, opened in the learner's browser.
 * The page is the pack's own replay (replay.html, served by the relay at /p/<room>); this script fetches the
 * sealed parts, opens them with the key from the link's #fragment (which no browser sends to a server), hands the
 * data to replay.js as window.SPARK_PACK and then starts it. The call's sound, when the trainer shared it, is fetched
 * only when asked for.
 */
(function () {
  'use strict';
  var K = window.SparkPack, $ = function (id) { return document.getElementById(id); };
  var room = decodeURIComponent(location.pathname.split('/').filter(Boolean)[1] || '');
  var hash = new URLSearchParams(location.hash.slice(1)), secret = hash.get('k') || '';
  var auth = '', key = null, meta = null;

  function say(title, text) {
    document.title = title;
    document.body.className = '';
    document.body.innerHTML = '';
    var box = document.createElement('main');
    box.id = 'message';
    box.style.cssText = 'max-width:34em;margin:18vh auto;padding:0 20px;font:16px/1.5 system-ui,sans-serif;text-align:center';
    var h = document.createElement('h1'); h.style.fontSize = '24px'; h.textContent = title;
    var p = document.createElement('p'); p.textContent = text || '';
    box.appendChild(h); box.appendChild(p);
    document.body.appendChild(box);
  }
  function get(path) { return fetch(path, { headers: { Authorization: 'Bearer ' + auth }, cache: 'no-store', referrerPolicy: 'no-referrer' }); }
  function part(name) {
    return get('/pack/' + encodeURIComponent(room) + '/' + encodeURIComponent(meta.gen) + '/' + encodeURIComponent(name)).then(function (res) {
      if (!res.ok) throw new Error('the pack could not be read (' + res.status + ')');
      return res.arrayBuffer();
    });
  }
  function mb(n) { return n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB'; }

  function sound(manifest) {
    var tracks = (manifest.parts || []).filter(function (p) { return p.kind === 'sound' && meta.parts[p.name] != null; });
    if (!tracks.length) return;
    var bar = document.createElement('div');
    bar.id = 'sound';
    bar.className = 'legend';
    var label = document.createElement('span'); label.textContent = "The call's sound:"; bar.appendChild(label);
    tracks.forEach(function (t) {
      var b = document.createElement('button');
      b.type = 'button'; b.className = 'small'; b.dataset.part = t.name;
      b.textContent = (t.label || t.name) + ' (' + mb(meta.parts[t.name]) + ')';
      b.onclick = function () {
        b.disabled = true; b.textContent = 'opening…';
        part(t.name).then(function (buf) { return K.open(key, room, meta.gen, t.name, buf); }).then(function (bytes) {
          var a = document.createElement('audio');
          a.controls = true; a.preload = 'auto'; a.dataset.part = t.name;
          a.src = URL.createObjectURL(new Blob([bytes], { type: t.type || 'audio/mp4' }));
          b.replaceWith(a);
        }).catch(function (e) { b.disabled = false; b.textContent = 'could not open it: ' + e.message; });
      };
      bar.appendChild(b);
    });
    var legend = $('legend');
    legend.parentNode.insertBefore(bar, legend);
  }

  function start() {
    if (!room || !secret) return Promise.resolve(say('This link is incomplete', 'Ask your trainer to send it again.'));
    if (!window.isSecureContext || !crypto.subtle) return Promise.resolve(say('This page needs a secure connection', 'Open the link as it was sent (https).'));
    return Promise.all([K.learnerAuth(secret, room), K.packKey(secret, room)]).then(function (got) {
      auth = got[0]; key = got[1];
      return get('/pack/' + encodeURIComponent(room));
    }).then(function (res) {
      if (res.status === 409) { location.replace('/r/' + encodeURIComponent(room) + location.hash); return null; } // still going
      if (res.status === 403) return say('This link does not open a lesson', 'It is not complete, or the lesson was deleted. Ask your trainer to send it again.');
      if (res.status === 404) return say('Nothing to show from this lesson', 'The lesson has ended, and your trainer has not shared it, or no longer shares it. Ask them if you need it.');
      if (!res.ok) throw new Error('the relay said ' + res.status);
      return res.json().then(function (m) {
        meta = m;
        return part('manifest').then(function (buf) { return K.openJSON(key, room, meta.gen, 'manifest', buf); });
      }).then(function (manifest) {
        return part('data').then(function (buf) { return K.openJSON(key, room, meta.gen, 'data', buf); }).then(function (data) {
          window.SPARK_PACK = data;
          document.title = (data.room && data.room.title ? data.room.title + ': ' : '') + 'your lesson';
          var until = document.createElement('span');
          until.id = 'until'; until.className = 'small muted';
          until.textContent = 'shared with you until ' + new Date(meta.expires).toLocaleDateString();
          var when = $('when'); when.parentNode.insertBefore(until, when.nextSibling);
          sound(manifest);
          var s = document.createElement('script');
          s.src = '/web/replay.js';
          document.body.appendChild(s);
        });
      });
    }).catch(function (e) {
      say('The lesson could not be opened', e.name === 'OperationError' ? 'This link does not open this pack: ask your trainer to send it again.' : e.message);
    });
  }
  start();
})();
