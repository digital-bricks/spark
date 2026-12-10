/* The trainer's side of the lesson room. Served by Spark's engine on 127.0.0.1; each tab is an
 * iframe served by the same engine as "localhost" (another origin, so a tab's page never reaches the engine's token).
 * This page holds the one authoritative copy of every tab: it passes each tab's rrweb events to the learner through
 * the relay, applies the learner's hands to the tab while they have control, and logs everything to the engine, from
 * which the pack is made when the lesson ends.
 */
(function () {
  'use strict';
  var C = window.SparkRoomCommon;
  var slug = decodeURIComponent(location.pathname.split('/')[2] || '');
  var q = new URLSearchParams(location.search);
  var TOKEN_KEY = 'spark-room-token:' + slug;
  var token = q.get('token') || sessionStorage.getItem(TOKEN_KEY);
  // Inside a Spark call's window (calls/call.html, ?embed=1): the call has the people and the cameras; this is its
  // lesson tile. Kept in the address when the token leaves it, so a reload stays embedded.
  var embedded = q.get('embed') === '1';
  if (embedded) document.body.classList.add('embedded');
  if (q.get('token')) { sessionStorage.setItem(TOKEN_KEY, token); history.replaceState(null, '', location.pathname + (embedded ? '?embed=1' : '')); }

  var $ = function (id) { return document.getElementById(id); };
  var inkMode = 'all', inkers = {}, own = {}, ownHtml = {}, results = []; // a class
  var room = null, conn = null, ink = null, closedWait = null;
  var mine = {}; // each learner's own notes, by name (several learners)
  var tabs = new Map(), order = [], active = 0, control = 0, learners = {}, notes = { notes: '', homework: '', links: '', learner: '' };
  var log = [], logging = Promise.resolve(), ended = false, loadedAt = Date.now(), finals = {};
  // A web page tab lives in Spark's call window, which this page is framed by: a <webview> works in
  // a window's own page only. The call window says it can (caps) once this page is ready; everything for the web
  // page goes through it.
  var webCaps = false, curTool = '';
  var PARENT = (location.ancestorOrigins && location.ancestorOrigins[0]) || '*';
  function toParent(m) { if (embedded) try { window.parent.postMessage(Object.assign({ spark: 'lesson' }, m), PARENT); } catch (e) {} }
  /** A message for a tab's page: into its iframe, or, for a web page, through the call window to its webview. */
  function toTab(t, m) {
    if (t.iframe && t.iframe.contentWindow) t.iframe.contentWindow.postMessage(m, t.origin);
    else if (t.kind === 'web' && webCaps) toParent({ k: 'web', op: 'down', tab: t.n, m: m });
  }

  function api(method, path, body, keepalive) {
    return fetch(path, { method: method, keepalive: !!keepalive, headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status)); return j; }); });
  }
  function record(k, data) { log.push(Object.assign({ t: Date.now(), k: k }, data)); }
  function flush(keepalive) {
    if (!log.length) return logging;
    var batch = log; log = [];
    logging = logging.then(function () { return api('POST', '/rooms/' + slug + '/log', { records: batch }, keepalive); })
      .catch(function (e) { log = batch.concat(log); console.warn('room: the log could not be saved yet', e); });
    return logging;
  }
  setInterval(function () { if (!ended) flush(); }, 2000);
  window.addEventListener('pagehide', function () { flush(true); });

  /* ---------- tabs ---------- */
  function tabOrigin(t) { try { return new URL(t.url, location.href).origin; } catch (e) { return ''; } }
  function addTab(t) {
    if (tabs.has(t.n)) return false;
    var tab = { n: t.n, title: t.title, kind: t.kind, url: t.url, iframe: null, origin: tabOrigin(t), w: 0, h: 0,
      source: t.source, pages: t.pages, pg: t.pages ? 1 : 0, video: t.video, start: t.start || 0 };
    if (t.kind === 'youtube') ytPlayer(tab);
    if (t.kind === 'web') {
      tab.site = t.site; tab.nav = { url: t.site, back: false, fwd: false, video: false };
      var note = document.createElement('div'); note.className = 'webnote'; note.dataset.n = t.n;
      note.textContent = 'This web page opens in a Spark call: Lesson, in the call window.';
      $('frames').appendChild(note); tab.note = note;
      webOpen(tab);
    }
    if (t.kind === 'page') {
      var f = document.createElement('iframe');
      f.src = t.url; f.title = t.title; f.referrerPolicy = 'no-referrer';
      f.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-forms allow-popups allow-modals allow-pointer-lock allow-downloads');
      f.allow = 'autoplay; microphone; fullscreen';
      f.dataset.n = t.n;
      $('frames').appendChild(f);
      tab.iframe = f;
    }
    tabs.set(t.n, tab); order.push(t.n);
    record('tabs', { tabs: tabList() });
    renderTabs();
    return true;
  }
  function tabList() {
    return order.map(function (n) {
      var t = tabs.get(n), o = { n: t.n, title: t.title, kind: t.kind };
      if (t.source) o.source = t.source;
      if (t.pg) o.pg = t.pg;
      if (t.kind === 'youtube') { o.video = t.video; o.start = t.start; }
      return o;
    });
  }
  function renderTabs() {
    var nav = $('tabs'); nav.innerHTML = '';
    order.forEach(function (n) {
      var t = tabs.get(n), b = document.createElement('button');
      b.type = 'button'; b.textContent = t.title; b.className = n === active ? 'on' : '';
      b.setAttribute('aria-pressed', n === active ? 'true' : 'false');
      b.onclick = function () { show(n); };
      b.dataset.n = n;
      nav.appendChild(b);
    });
    renderLooking();
  }
  // each tab is told whether it is the one on screen: a hidden one stops sampling its canvases (shim.js)
  function shown(t) { toTab(t, { spark: 'room', k: 'shown', on: t.n === active }); }
  function show(n) {
    if (!tabs.has(n) || n === active) return;
    active = n;
    tabs.forEach(function (t) {
      if (t.iframe || t.kind === 'web') shown(t);
      if (t.iframe) t.iframe.classList.toggle('on', t.n === n);
      if (t.player) t.player.classList.toggle('on', t.n === n);
      if (t.note) t.note.classList.toggle('on', t.n === n && !webCaps);
    });
    var isNotes = tabs.get(n).kind === 'notes';
    $('notes').hidden = !isNotes;
    $('stage').classList.toggle('native', isNotes);
    if (isNotes) setTool('');
    ink.tab(n, tabs.get(n).pg || 0);
    fitView();
    paintWebBar();
    hidePointers();
    record('tab', { tab: n });
    renderTabs(); sendState(); renderClassTools();
  }

  /* ---------- a YouTube tab: YouTube's own player on each side, the learner's following this one.
     Its embed is driven by postMessage alone (no script from YouTube in this page): {event:'listening'} asks it to say
     what it does (infoDelivery: playerState, currentTime, playbackRate), {event:'command'} plays, pauses, seeks. ---------- */
  var YT = 'https://www.youtube-nocookie.com';
  function ytPlayer(tab) {
    var f = document.createElement('iframe');
    f.className = 'yt'; f.title = tab.title; f.dataset.n = tab.n;
    // YouTube refuses to play for a page that sends no referrer (error 153): this one says its origin, nothing more
    f.referrerPolicy = 'strict-origin-when-cross-origin';
    f.allow = 'autoplay; encrypted-media; picture-in-picture; fullscreen';
    f.src = YT + '/embed/' + encodeURIComponent(tab.video) + '?' + new URLSearchParams({ enablejsapi: '1', playsinline: '1', rel: '0', start: String(tab.start || 0), origin: location.origin });
    tab.player = f;
    tab.yt = { heard: false, playing: false, t: tab.start || 0, rate: 1, at: Date.now() };
    f.addEventListener('load', function () {
      var tries = 0;
      (function listen() { if (tab.yt.heard || tries++ > 40) return; ytSay(tab, { event: 'listening', id: tab.n, channel: 'widget' }); setTimeout(listen, 500); })();
    });
    $('frames').appendChild(f);
  }
  function ytSay(tab, m) { try { tab.player.contentWindow.postMessage(JSON.stringify(m), YT); } catch (e) {} }
  function ytNow(y) { return y.t + (y.playing ? (Date.now() - y.at) / 1000 * y.rate : 0); }
  function ytInfo(tab, info) {
    var y = tab.yt, was = ytNow(y), changed = false;
    if (typeof info.playbackRate === 'number' && info.playbackRate !== y.rate) { y.t = was; y.at = Date.now(); y.rate = info.playbackRate; changed = true; }
    if (typeof info.playerState === 'number' && info.playerState !== 3) { // 3: buffering, which changes nothing here
      var playing = info.playerState === 1;
      if (playing !== y.playing) { y.t = ytNow(y); y.at = Date.now(); y.playing = playing; changed = true; }
    }
    if (typeof info.currentTime === 'number') {
      if (Math.abs(info.currentTime - ytNow(y)) > 1.5) changed = true; // a seek
      y.t = info.currentTime; y.at = Date.now();
    }
    if (changed) { record('yt', { tab: tab.n, playing: y.playing, pos: Math.round(y.t * 10) / 10, rate: y.rate }); sendState(); }
  }
  function media() {
    var out = {};
    tabs.forEach(function (t) { if (t.yt) out[t.n] = { playing: t.yt.playing, t: Math.round(ytNow(t.yt) * 100) / 100, rate: t.yt.rate }; });
    return out;
  }
  // while a video plays, where it is, now and then: a learner's player that drifted, or was slow to start, catches up
  setInterval(function () { var t = tabs.get(active); if (t && t.yt && t.yt.playing) sendState(); }, 8000);

  /* ---------- what the tabs say ---------- */
  window.addEventListener('message', function (e) {
    var m = e.data || {};
    if (e.origin === YT && typeof m === 'string') {
      var yt = null;
      tabs.forEach(function (t) { if (t.player && e.source === t.player.contentWindow) yt = t; });
      var said; try { said = JSON.parse(m); } catch (x) { return; }
      if (!yt || !said) return;
      yt.yt.heard = true;
      if (said.event === 'infoDelivery' && said.info) ytInfo(yt, said.info);
      else if (said.event === 'onStateChange') ytInfo(yt, { playerState: said.info });
      return;
    }
    if (m.spark === 'call') return fromCall(e, m);
    if (m.spark !== 'tab') return;
    var tab = tabs.get(m.tab);
    if (!tab || !tab.iframe || e.source !== tab.iframe.contentWindow || e.origin !== tab.origin) return;
    fromTab(tab, m, true);
  });
  /** What a tab's page says. `own`: one of ours (an iframe); a web page's (another site's) gets less: its picture,
      its sounds and its fields, never answers or notes for the pack. */
  function fromTab(tab, m, own) {
    if (!own && !/^(events|hello|sound|final|broken)$/.test(m.k)) return;
    switch (m.k) {
      case 'broken': feed(tab.title + ': the page could not be recorded (' + String(m.why).slice(0, 120) + '): try Show as video', 'warn'); break;
      case 'events':
        record('events', { tab: tab.n, e: m.e });
        if (conn) conn.send('M', { tab: tab.n, e: m.e });
        break;
      case 'hello': tab.w = m.w; tab.h = m.h; if (!tab.title && m.title) tab.title = m.title; shown(tab); break;
      case 'view': // a PDF's page: the ink is the page's
        if (!(m.pg > 0) || m.pg === tab.pg) break;
        tab.pg = m.pg; record('view', { tab: tab.n, pg: m.pg });
        if (tab.n === active) ink.tab(tab.n, tab.pg);
        sendState();
        break;
      case 'sound':
        record('sound', { tab: tab.n, s: { say: m.say, src: m.src, cancel: m.cancel, rate: m.rate } });
        if (conn && tab.n === active) conn.send('X', { say: m.say, src: m.src, cancel: m.cancel, rate: m.rate });
        break;
      case 'state': record('state', { tab: tab.n, s: m.s }); break;
      case 'note': record('note', { tab: tab.n, text: m.text }); feed(tab.title + ': ' + m.text); break;
      // whose answer it is: the learner who had control when the page gave it, else the trainer's
      case 'result':
        var by = control && learners[control] ? learners[control].name || 'The learner' : 'trainer';
        record('result', { tab: tab.n, r: m.r, by: by });
        if (m.r) { results.push({ tab: tab.n, r: plainResult(m.r), by: by }); renderClass(); }
        feed((by !== 'trainer' && Object.keys(learners).length > 1 ? by + ': ' : '') + resultLine(tab, m.r), m.r.ok ? 'ok' : 'no');
        break;
      case 'mic': record('mic', { tab: tab.n }); feed(tab.title + ' asked for the microphone: it is this computer\'s, not the learner\'s', 'warn'); break;
      case 'final': finals[tab.n] = true; record('final', { tab: tab.n, fields: m.fields, state: m.state, title: m.title }); break;
    }
  }
  function resultLine(tab, r) {
    var s = (r.id ? r.id + ' ' : '') + (r.prompt ? '“' + r.prompt + '” ' : '');
    var given = Array.isArray(r.given) ? r.given.join(', ') : r.given;
    var expected = Array.isArray(r.expected) ? r.expected.join(', ') : r.expected;
    return s + (given != null ? '— ' + given + ' ' : '') + (r.ok ? '✓' : '✗' + (expected != null ? ' (answer: ' + expected + ')' : ''));
  }
  function feed(text, cls, button) {
    var li = document.createElement('li');
    li.textContent = text; if (cls) li.className = cls;
    var time = document.createElement('time');
    var s = Math.round((Date.now() - loadedAt) / 1000);
    time.textContent = Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
    li.prepend(time);
    if (button) li.appendChild(button);
    $('feed').prepend(li);
  }


  /* ---------- a class: who may draw, everyone on their own page, the class view ---------- */
  function mayInk(id) { return inkMode === 'all' || (inkMode === 'some' && !!inkers[id]); }
  function group() { return Object.keys(learners).length > 1; }
  function inkersHere() { return Object.keys(inkers).filter(function (id) { return learners[id]; }); }
  function renderClassTools() {
    var g = group(), t = tabs.get(active);
    $('inkWho').hidden = !g;
    $('inkWho').textContent = 'Ink: ' + (inkMode === 'all' ? 'everyone' : inkMode === 'none' ? 'you only' : (inkersHere().map(nameOf).join(', ') || 'no one chosen')) + ' ▾';
    $('everyone').hidden = !g || !t || t.kind !== 'page';
    $('everyone').setAttribute('aria-pressed', String(!!(t && own[t.n])));
    $('everyone').textContent = t && own[t.n] ? 'Everyone does it: on' : 'Everyone does it';
    renderClass();
  }
  function inkMenu(open) {
    var m = $('inkMenu');
    if (!m) { m = document.createElement('div'); m.id = 'inkMenu'; m.className = 'ctlmenu'; m.setAttribute('role', 'menu'); m.hidden = true; document.body.appendChild(m); }
    m.hidden = !open;
    $('inkWho').setAttribute('aria-expanded', String(!!open));
    if (!open) return;
    m.textContent = '';
    [['Everyone can draw', 'all'], ['Chosen learners', 'some'], ['Nobody but you', 'none']].forEach(function (o) {
      var b = document.createElement('button'); b.type = 'button'; b.setAttribute('role', 'menuitemradio'); b.dataset.ink = o[1];
      b.setAttribute('aria-checked', String(inkMode === o[1])); b.textContent = o[0];
      b.onclick = function (e) { e.stopPropagation(); setInk(o[1]); inkMenu(o[1] === 'some'); };
      m.appendChild(b);
    });
    if (inkMode === 'some') Object.keys(learners).forEach(function (id) {
      var l = document.createElement('label'); l.className = 'pick';
      var c = document.createElement('input'); c.type = 'checkbox'; c.checked = !!inkers[id]; c.dataset.inker = id;
      c.onchange = function () { if (c.checked) inkers[id] = true; else delete inkers[id]; setInk('some'); };
      l.appendChild(c); l.appendChild(document.createTextNode(nameOf(id)));
      m.appendChild(l);
    });
    var r = $('inkWho').getBoundingClientRect();
    m.style.left = Math.max(8, Math.min(innerWidth - m.offsetWidth - 8, r.left)) + 'px';
    m.style.top = (r.bottom + 4) + 'px';
  }
  function setInk(mode) {
    inkMode = mode;
    record('inkwho', { mode: mode, who: inkersHere().map(nameOf) });
    renderClassTools(); sendState();
  }
  $('inkWho').onclick = function (e) { e.stopPropagation(); inkMenu(!$('inkMenu') || $('inkMenu').hidden); };
  document.addEventListener('click', function (e) { var m = $('inkMenu'); if (m && !m.hidden && !m.contains(e.target) && e.target !== $('inkWho')) inkMenu(false); });
  document.addEventListener('keydown', function (e) { var m = $('inkMenu'); if (e.key === 'Escape' && m && !m.hidden) { inkMenu(false); $('inkWho').focus(); } });
  /* Everyone does it: the activity's page (its shim inside) goes to each learner, sealed like everything here; each
     runs it in a sandboxed frame of their own page, and their answers come back to this page alone, with their name. */
  function ownPage(t) {
    var get = function (u) { return fetch(u, { cache: 'no-store' }).then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.text(); }); };
    return Promise.all([get(t.url), get(new URL('/room/shim.js', t.url).href)]).then(function (got) { // both from the tabs' origin, where they are served
      var shim = '<script>' + got[1].replace(/<\/script/gi, '<\\/script') + '<\/script>';
      var html = got[0].indexOf('<script src="/room/shim.js"></script>') >= 0 ? got[0].replace('<script src="/room/shim.js"></script>', function () { return shim; }) : shim + got[0];
      // one message to each learner, through the call's relay: Cloudflare takes a message of 1 MiB at most
      if (new Blob([html]).size > 900 * 1024) throw new Error('the page is too large to send (' + Math.round(new Blob([html]).size / 1024) + ' KB; 900 at most): its pictures inside it, perhaps');
      return html;
    });
  }
  $('everyone').onclick = function () {
    var t = tabs.get(active);
    if (!t || t.kind !== 'page') return;
    if (own[t.n]) {
      delete own[t.n];
      record('own', { tab: t.n, on: false });
      feed(t.title + ': one page for all again');
      renderClassTools(); return sendState();
    }
    $('everyone').disabled = true;
    ownPage(t).then(function (html) {
      own[t.n] = true; ownHtml[t.n] = html;
      record('own', { tab: t.n, on: true });
      feed(t.title + ': everyone does it on their own page');
      if (conn) conn.send('E', { tab: t.n, html: html });
      renderClassTools(); sendState();
    }).catch(function (e) { feed(t.title + ': it cannot go to each learner (' + e.message + ')', 'warn'); })
      .then(function () { $('everyone').disabled = false; });
  };
  function plainResult(r) {
    var out = {};
    ['id', 'type', 'prompt', 'given', 'expected', 'ok', 'explain'].forEach(function (k) { if (r[k] != null) out[k] = typeof r[k] === 'string' ? r[k].slice(0, 2000) : r[k]; });
    out.ok = !!r.ok;
    return out;
  }
  $('klassTitle').onclick = function () {
    var folded = $('klass').classList.toggle('folded');
    $('klassTitle').setAttribute('aria-expanded', String(!folded));
  };
  function itemKey(r) { return String(r.id || r.prompt || '?').slice(0, 80); }
  /* The class view: for the tab shown, each item: who is stuck (their last answer wrong), who is right, who here has
     not answered yet; each name a click away. The same as get_call_live's `class`. */
  function renderClass() {
    var box = $('klass'), list = $('klassList'), t = tabs.get(active);
    var items = {};
    results.forEach(function (x) { if (t && x.tab === t.n && x.by !== 'trainer') (items[itemKey(x.r)] = items[itemKey(x.r)] || {})[x.by] = x.r.ok ? 'right' : 'stuck'; });
    var keys = Object.keys(items);
    box.hidden = !group() || !keys.length;
    if (box.hidden) return;
    $('klassTitle').textContent = 'The class · ' + (t.title || '');
    var here = Object.keys(learners).map(nameOf), open = {};
    list.querySelectorAll('details[open]').forEach(function (d) { open[d.dataset.item] = true; });
    list.textContent = '';
    keys.forEach(function (k) {
      var cell = items[k], right = [], stuck = [];
      Object.keys(cell).forEach(function (n) { (cell[n] === 'right' ? right : stuck).push(n); });
      var waiting = here.filter(function (n) { return !cell[n]; });
      var li = document.createElement('li'), d = document.createElement('details'), s = document.createElement('summary');
      d.dataset.item = k; d.open = !!open[k];
      s.textContent = (/^\d+$/.test(k) ? 'Item ' + k : k) + ': ' + stuck.length + ' stuck, ' + right.length + ' right, ' + waiting.length + ' not yet';
      if (stuck.length) li.className = 'no';
      d.appendChild(s);
      [['Stuck', stuck], ['Right', right], ['Not yet', waiting]].forEach(function (g) {
        if (!g[1].length) return;
        var p = document.createElement('p'); p.textContent = g[0] + ': ' + g[1].join(', '); d.appendChild(p);
      });
      li.appendChild(d); list.appendChild(li);
    });
  }

  /* ---------- the learner ---------- */
  function firstLearner() { var ids = Object.keys(learners); return ids.length ? Number(ids[0]) : 0; }
  /* "Ana is looking at Notes": a learner who opened another tab than the one shown (their own choice, §11i) */
  function renderLooking() {
    var away = Object.keys(learners).filter(function (id) { var l = learners[id]; return l.look && l.look !== active && tabs.has(l.look); });
    var el = $('looking');
    el.hidden = !away.length;
    el.textContent = away.map(function (id) { var l = learners[id]; return (l.name || 'The learner') + ' is looking at “' + tabs.get(l.look).title + '”'; }).join('; ');
    $('tabs').querySelectorAll('button').forEach(function (b) {
      var n = Number(b.dataset.n), who = away.filter(function (id) { return learners[id].look === n; }).map(function (id) { return learners[id].name || 'learner'; });
      b.classList.toggle('looked', !!who.length);
      b.title = who.length ? who.join(', ') + ' ' + (who.length === 1 ? 'is' : 'are') + ' looking at this' : '';
    });
  }
  function renderWho() {
    var ids = Object.keys(learners);
    $('who').textContent = ids.length ? ids.map(function (id) { return learners[id].name || 'Learner'; }).join(', ') + (ids.length === 1 ? ' is here' : ' are here') : 'No learner yet';
    $('who').className = 'chip' + (ids.length ? ' ok' : '');
    $('consent').textContent = ids.length > 1 ? "Recorded for the group's pack" : "Recorded for the learner's pack";
    var b = $('control');
    b.disabled = !ids.length && !control;
    // several learners: control goes to one, by name, from a menu
    b.textContent = ids.length > 1 ? (control ? 'Control: ' + nameOf(control) + ' ▾' : 'Give control to ▾') : control ? 'Take control back' : 'Give control to the learner';
    b.setAttribute('aria-haspopup', ids.length > 1 ? 'menu' : 'false');
    if (ids.length < 2) controlMenu(false);
    b.classList.toggle('on', !!control);
    document.body.classList.toggle('learner-has-control', !!control);
    $('ctl').textContent = control ? ((learners[control] && learners[control].name) || 'The learner') + ' has control' : 'You have control';
    $('ctl').className = 'chip ' + (control ? 'ok' : '');
    renderClassTools();
    renderLooking();
  }
  function nameOf(id) { return (learners[id] && learners[id].name) || 'The learner'; }
  /** The menu under "Give control to ▾": each learner by name, and "Take control back" while one has it. */
  function controlMenu(open) {
    var m = $('controlMenu');
    if (!m) { m = document.createElement('div'); m.id = 'controlMenu'; m.className = 'ctlmenu'; m.setAttribute('role', 'menu'); m.hidden = true; $('control').after(m); }
    m.hidden = !open;
    $('control').setAttribute('aria-expanded', String(!!open));
    if (!open) return;
    m.textContent = '';
    Object.keys(learners).forEach(function (id) {
      var b = document.createElement('button'); b.type = 'button'; b.setAttribute('role', 'menuitem'); b.dataset.learner = id;
      b.textContent = Number(id) === control ? nameOf(id) + ' has control' : 'Give control to ' + nameOf(id);
      b.disabled = Number(id) === control;
      b.onclick = function () { controlMenu(false); setControl(Number(id)); };
      m.appendChild(b);
    });
    if (control) { var t = document.createElement('button'); t.type = 'button'; t.setAttribute('role', 'menuitem'); t.textContent = 'Take control back'; t.onclick = function () { controlMenu(false); setControl(0); }; m.appendChild(t); }
    var r = $('control').getBoundingClientRect();
    m.style.left = Math.max(8, Math.min(innerWidth - m.offsetWidth - 8, r.left)) + 'px';
    m.style.top = (r.bottom + 4) + 'px';
  }
  document.addEventListener('click', function (e) { var m = $('controlMenu'); if (m && !m.hidden && !m.contains(e.target) && e.target !== $('control')) controlMenu(false); });
  function setControl(id) {
    control = id;
    var who = id ? (learners[id] && learners[id].name) || 'the learner' : 'the trainer';
    record('control', { to: id, name: who });
    feed(id ? 'Control given to ' + who : 'Control taken back');
    renderWho(); sendState();
  }
  function sendState(to) {
    if (!conn) return;
    // names: who each learner is, so every learner's page says who has control ("Sam has control")
    var names = {}; Object.keys(learners).forEach(function (id) { names[id] = learners[id].name || ''; });
    conn.send('S', { title: room.title, tabs: tabList(), active: active, control: control, names: names, notes: notes, e2e: room.e2e, media: media(),
      ink: inkMode, inkers: inkersHere().map(Number), own: Object.keys(own).map(Number) }, to);
  }
  function snapshotAll() {
    tabs.forEach(function (t) { toTab(t, { spark: 'room', k: 'snapshot' }); });
  }
  function joined(p) {
    if (p.role !== 'learner') return;
    learners[p.id] = p;
    record('peer', { op: 'joined', id: p.id, role: p.role, name: p.name });
    feed((p.name || 'The learner') + ' joined');
    renderWho(); sendState(p.id); snapshotAll();
    Object.keys(own).forEach(function (n) { if (ownHtml[n]) conn.send('E', { tab: Number(n), html: ownHtml[n] }, p.id); });
    renderClassTools();
  }

  function connect() {
    return C.keys(room.secret, room.room, room.e2e).then(function (k) {
      conn = new C.Conn({
        url: room.relay_ws + '/ws/' + room.room, room: room.room, role: 'trainer', auth: room.trainer_key, key: k.key,
        extra: { learnerAuth: k.auth }, name: 'Trainer',
        on: {
          status: function (s) { relayDown(s); $('status').textContent = { connecting: 'connecting to the relay…', connected: room.e2e ? 'connected · end-to-end encrypted' : 'connected (local network, not encrypted)', reconnecting: 'connection lost: reconnecting…', ended: 'ended' }[s] || s; },
          welcome: function (m) { m.peers.forEach(joined); },
          joined: joined,
          left: function (id, p) {
            if (!learners[id]) return;
            if (pointers[id]) pointers[id].hidden = true;
            delete learners[id];
            record('peer', { op: 'left', id: id, name: p && p.name });
            feed(((p && p.name) || 'The learner') + ' left');
            if (control === id) setControl(0);
            if (view && view.from === id) setView(id, null);
            renderWho();
          },
          refused: function (why) { $('status').textContent = 'the relay refused: ' + why; },
          closed: function () { if (closedWait) closedWait(); },
          data: onData,
        },
      });
      conn.start();
    });
  }
  /* A learner on a phone: the tabs take the shape of the learner's screen, so the page lays itself out for it (the
     activities are responsive) instead of being shrunk to a third. The trainer sees that same page, laid out at the
     learner's width, but zoomed up to fill the stage: one layout on both sides, so the mirror, the
     ink and control need no mapping, and the trainer is not left with a phone-sized box in the middle of the screen. */
  var view = null, box = null, NARROW = 600, ZOOM_MAX = 3;
  function setView(from, v) {
    var w = v && Number(v.w), h = v && Number(v.h);
    view = w > 0 && h > 0 && w < NARROW ? { from: from, w: Math.min(Math.round(w), 4000), h: Math.min(Math.round(h), 4000) } : null;
    fitView();
  }
  function fitView() {
    var st = $('stage'), sw = st.clientWidth, sh = st.clientHeight;
    // box: where the tab is on the trainer's screen (the stage's pixels); k: how much it is zoomed from the learner's
    box = null;
    if (view && sw && sh) {
      var k = Math.min(sw / view.w, sh / view.h, ZOOM_MAX);
      box = { w: Math.round(view.w * k), h: Math.round(view.h * k), k: k };
      box.left = Math.round((sw - box.w) / 2); box.top = Math.round((sh - box.h) / 2);
    }
    var fs = $('frames').style, is = $('ink').style;
    if (box) {
      fs.left = box.left + 'px'; fs.top = box.top + 'px'; fs.width = view.w + 'px'; fs.height = view.h + 'px'; fs.right = fs.bottom = 'auto';
      fs.transform = 'scale(' + box.k + ')'; fs.transformOrigin = '0 0';
      is.left = box.left + 'px'; is.top = box.top + 'px'; is.width = box.w + 'px'; is.height = box.h + 'px'; is.right = is.bottom = 'auto';
    } else {
      fs.left = fs.top = fs.width = fs.height = fs.right = fs.bottom = fs.transform = fs.transformOrigin = '';
      is.left = is.top = is.width = is.height = is.right = is.bottom = '';
    }
    // a YouTube tab is 16:9 on both sides, its player and the ink over it, so a stroke lands on the same place in the
    // picture (the other tabs keep the whole stage: resizing them would make their pages lay themselves out again)
    var at = tabs.get(active);
    if (at && at.player && sw && sh) {
      var fw = box ? view.w : sw, fh = box ? view.h : sh, z = box ? box.k : 1, ox = box ? box.left : 0, oy = box ? box.top : 0;
      var w = Math.round(Math.min(fw, fh * 16 / 9)), h = Math.round(w * 9 / 16), x = Math.round((fw - w) / 2), y = Math.round((fh - h) / 2), ps = at.player.style;
      ps.left = x + 'px'; ps.top = y + 'px'; ps.width = w + 'px'; ps.height = h + 'px'; // in the frames' own pixels
      box = { left: Math.round(ox + x * z), top: Math.round(oy + y * z), w: Math.round(w * z), h: Math.round(h * z), k: z };
      is.left = box.left + 'px'; is.top = box.top + 'px'; is.width = box.w + 'px'; is.height = box.h + 'px'; is.right = is.bottom = 'auto';
    }
    st.classList.toggle('narrow', !!view);
    placeWeb();
    st.title = view ? 'Laid out as on ' + ((learners[view.from] && learners[view.from].name) || 'the learner') + '\'s screen (' + view.w + '×' + view.h + '), shown ' + Math.round((box ? box.k : 1) * 100) + '% here' : '';
    if (ink) ink.redraw();
  }
  window.addEventListener('resize', fitView);

  /* The relay stops letting the room in (Cloudflare's free plan: the day's 100,000 requests used up), or cannot be
     reached: after 8 s without a connection, say so plainly, with what to do, instead of a page that just stops. */
  var downT = 0, downSince = 0;
  function relayDown(s) {
    if (s === 'connected' || s === 'ended') { clearTimeout(downT); downT = 0; downSince = 0; $('relayDown').hidden = true; return; }
    if (!downSince) downSince = Date.now();
    if (!downT) downT = setTimeout(function tick() {
      var b = $('relayDown'), secs = Math.round((Date.now() - downSince) / 1000);
      if (room.relay && room.relay.local) b.textContent = 'The relay on this Mac is not answering (for ' + secs + ' s). Spark\'s engine may have stopped: open Spark again, then reload this page.';
      else {
        var now = new Date(), mid = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() + 1), left = Math.round((mid - now) / 60000);
        b.textContent = 'The relay on the internet is not letting this lesson in (for ' + secs + ' s, still trying). If this computer is online, ' +
          'the relay\'s free daily allowance is probably used up: it comes back at midnight UTC, in ' + Math.floor(left / 60) + ' h ' + (left % 60) + ' min. ' +
          'Until then, a learner on this Wi-Fi can join a Wi-Fi room (Give a lesson: tick "on this Mac\'s Wi-Fi").';
      }
      b.hidden = false;
      downT = setTimeout(tick, 5000);
    }, 8000);
  }

  /** Each learner's pointer, labelled with their name and in their pen's colour. */
  var pointers = {};
  function pointerOf(id) {
    var pp = pointers[id];
    if (!pp) {
      pp = Object.keys(pointers).length ? $('peerPointer').cloneNode(false) : $('peerPointer');
      if (pp !== $('peerPointer')) { pp.removeAttribute('id'); $('peerPointer').after(pp); }
      pointers[id] = pp;
    }
    pp.textContent = nameOf(id);
    pp.style.setProperty('--who', SparkInk.colourFor(id));
    return pp;
  }
  function hidePointers() { $('peerPointer').hidden = true; Object.keys(pointers).forEach(function (k) { pointers[k].hidden = true; }); }
  function onData(kind, from, msg) {
    switch (kind) {
      case 'I':
        if (control !== from) return; // control was taken back while this was on its way
        if (msg.tab != null && msg.tab !== active) return; // meant for a page no longer shown: never another's
        var t = tabs.get(active);
        if (t) toTab(t, { spark: 'room', k: 'input', ev: msg });
        if (msg.type === 'down' || msg.type === 'key' || msg.type === 'text') record('input', { tab: active, ev: { type: msg.type, x: msg.x, y: msg.y, key: msg.key } });
        break;
      case 'Q':
        if (msg.ask === 'control' && !control) {
          var b = document.createElement('button'); b.type = 'button'; b.textContent = 'Give control';
          b.onclick = function () { if (learners[from]) setControl(from); b.remove(); };
          record('ask', { from: from, what: 'control' });
          feed(((learners[from] && learners[from].name) || 'The learner') + ' asks for control', 'warn', b);
        } else if (msg.ask === 'tried' && control !== from && learners[from]) {
          // the learner tapped the page without control (their page told them how to ask): the trainer hears of it too
          var g = document.createElement('button'); g.type = 'button'; g.textContent = 'Give control';
          g.onclick = function () { if (learners[from]) setControl(from); g.remove(); };
          record('ask', { from: from, what: 'tried' });
          feed((learners[from].name || 'The learner') + ' tried to use the page', 'warn', g);
        } else if (msg.ask === 'release' && control === from) setControl(0);
        else if (msg.ask === 'snapshot') { sendState(from); snapshotAll(); }
        else if (msg.ask === 'view') setView(from, msg);
        // which tab the learner looks at (they open any, without control); kept in the pack
        else if (msg.ask === 'look' && learners[from] && tabs.has(msg.tab)) {
          learners[from].look = msg.tab;
          record('look', { tab: msg.tab, name: learners[from].name || 'the learner' });
          renderLooking();
        }
        // the learner with control leads: the tab they open is the one shown, so the page they use is the trainer's too
        else if (msg.ask === 'tab' && control === from && tabs.has(msg.tab)) show(msg.tab);
        break;
      // a learner's stroke is theirs: who drew it is the relay's word, their name kept with it
      case 'A': if (!mayInk(from)) break; // not allowed to draw now (§11k): every page drops it
        msg.by = 'learner'; msg.who = from; msg.name = learners[from] ? learners[from].name || '' : ''; ink.apply(msg); record('ink', { op: msg }); break;
      case 'P':
        var pp = pointerOf(from);
        if (msg.out || msg.tab !== active) { pp.hidden = true; break; }
        pp.hidden = false;
        if (box) { pp.style.left = (box.left + msg.x * box.w) + 'px'; pp.style.top = (box.top + msg.y * box.h) + 'px'; }
        else { pp.style.left = (msg.x * 100) + '%'; pp.style.top = (msg.y * 100) + '%'; }
        break;
      case 'N':
        if (msg.field !== 'learner' || !learners[from]) return; // each field has one owner: each learner their own
        mine[nameOf(from)] = String(msg.text).slice(0, 20000);
        var who = Object.keys(mine);
        notes.learner = who.length === 1 ? mine[who[0]] : who.filter(function (n) { return mine[n].trim(); }).map(function (n) { return n + ':\n' + mine[n].trim(); }).join('\n\n');
        document.querySelector('[data-field="learner"]').value = notes.learner;
        record('notes', { field: 'learner', text: mine[nameOf(from)], by: 'learner', name: nameOf(from) });
        break;
      case 'T': conn.send('T', { echo: msg }, from); break; // a latency probe: answered at once
      case 'R': // an answer given on the learner's own copy of an activity set to "Everyone does it" (§11k)
        if (!learners[from] || !own[msg.tab] || !msg.r || typeof msg.r !== 'object') break;
        var rr = plainResult(msg.r), byName = nameOf(from);
        record('result', { tab: msg.tab, r: rr, by: byName, own: true });
        results.push({ tab: msg.tab, r: rr, by: byName });
        feed(byName + ': ' + resultLine(tabs.get(msg.tab) || { title: '' }, rr), rr.ok ? 'ok' : 'no');
        renderClass();
        break;
    }
  }

  /* ---------- notes, ink, control, adding a tab, the end ---------- */
  var noteT = {};
  document.querySelectorAll('#notes textarea:not([readonly])').forEach(function (ta) {
    ta.addEventListener('input', function () {
      var f = ta.dataset.field; notes[f] = ta.value;
      clearTimeout(noteT[f]);
      noteT[f] = setTimeout(function () { record('notes', { field: f, text: notes[f], by: 'trainer' }); if (conn) conn.send('N', { field: f, text: notes[f] }); }, 250);
    });
  });
  function setTool(t) {
    document.querySelectorAll('[data-tool]').forEach(function (b) { b.classList.toggle('on', b.dataset.tool === t); });
    ink.tool(t); bar.show(t);
    curTool = t || ''; placeWeb();
  }
  document.querySelectorAll('[data-tool]').forEach(function (b) {
    b.onclick = function () { if (tabs.get(active) && tabs.get(active).kind === 'notes') return; setTool(b.dataset.tool); };
  });
  $('clear').onclick = function () { ink.clear(); };
  $('control').onclick = function (e) {
    if (Object.keys(learners).length > 1) { e.stopPropagation(); return controlMenu($('controlMenu') ? $('controlMenu').hidden : true); }
    setControl(control ? 0 : firstLearner());
  };
  $('copy').onclick = function () { $('link').select(); navigator.clipboard && navigator.clipboard.writeText($('link').value); $('copy').textContent = 'Copied'; setTimeout(function () { $('copy').textContent = 'Copy link'; }, 1500); };
  /* Add a tab: an activity, a YouTube video, a PDF, a picture, a sound or a film. A file goes to
     Spark's engine, which makes it a page the mirror carries (a PDF a page at a time); a video's link becomes a player
     on each side. */
  var ACCEPT = { page: '.html,.htm,text/html', pdf: '.pdf,application/pdf', image: 'image/*', media: 'audio/*,video/*,.m4a,.mp3,.mp4,.mov,.webm,.wav,.ogg' };
  /* Keep the open menu inside the window (in Spark it is the lesson tile, 253 px tall at the call window's smallest):
     from the button's left, moved left as far as it must when its right edge would pass the window, never past the
     window's left; under the button, or over it when there is more room there; scrolled when taller than that room. */
  function placeMenu() {
    var m = $('addMenu'), pad = 8, gap = 6;
    if (m.hidden) return;
    m.style.left = ''; m.style.top = ''; m.style.bottom = ''; m.style.maxHeight = '';
    var wrap = m.parentNode.getBoundingClientRect(), r = m.getBoundingClientRect();
    var left = 0;
    if (r.right > innerWidth - pad) left = innerWidth - pad - r.width - wrap.left;
    if (wrap.left + left < pad) left = pad - wrap.left;
    if (left) m.style.left = left + 'px';
    var below = innerHeight - pad - (wrap.bottom + gap), above = wrap.top - gap - pad;
    if (r.height > below && above > below) { m.style.top = 'auto'; m.style.bottom = 'calc(100% + ' + gap + 'px)'; m.style.maxHeight = Math.max(0, above) + 'px'; }
    else m.style.maxHeight = Math.max(0, below) + 'px';
  }
  function menu(open) {
    $('addMenu').hidden = !open; $('add').setAttribute('aria-expanded', String(open));
    if (!open) { $('ytForm').hidden = true; $('webForm').hidden = true; }
    else placeMenu();
  }
  addEventListener('resize', placeMenu);
  $('add').onclick = function (e) { e.stopPropagation(); menu($('addMenu').hidden); };
  document.addEventListener('click', function (e) { if (!$('addMenu').hidden && !$('addMenu').contains(e.target)) menu(false); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') menu(false); });
  document.querySelectorAll('[data-add]').forEach(function (b) {
    b.onclick = function (e) {
      e.stopPropagation();
      var what = b.dataset.add;
      if (what === 'youtube') { $('ytForm').hidden = false; $('webForm').hidden = true; $('ytUrl').focus(); return; }
      if (what === 'web') { $('webForm').hidden = false; $('ytForm').hidden = true; $('webUrl').focus(); return; }
      menu(false);
      $('file').accept = ACCEPT[what]; $('file').click();
    };
  });
  $('ytForm').onsubmit = function (e) {
    e.preventDefault();
    var url = $('ytUrl').value.trim(); if (!url) return;
    menu(false); $('ytUrl').value = '';
    adding(api('POST', '/rooms/' + slug + '/tabs', { youtube: url, show: true }), 'the video');
  };
  $('webForm').onsubmit = function (e) {
    e.preventDefault();
    var url = address($('webUrl').value); if (!url) return;
    menu(false); $('webUrl').value = '';
    adding(api('POST', '/rooms/' + slug + '/tabs', { web: url, show: true }), 'the web page');
  };
  function b64(buf) {
    var u8 = new Uint8Array(buf), out = '', CH = 0x8000;
    for (var i = 0; i < u8.length; i += CH) out += String.fromCharCode.apply(null, u8.subarray(i, i + CH));
    return btoa(out);
  }
  function adding(p, what) {
    var st = $('status'), was = st.textContent;
    st.textContent = 'adding ' + what + '…';
    return p.then(poll).then(function () { st.textContent = was; }, function (e) { st.textContent = was; alert(what.charAt(0).toUpperCase() + what.slice(1) + ' could not be added: ' + e.message); });
  }
  $('file').onchange = function () {
    var f = this.files[0]; if (!f) return;
    this.value = '';
    var title = f.name.replace(/\.[^.]+$/, '');
    if (/\.html?$/i.test(f.name)) return adding(f.text().then(function (html) { return api('POST', '/rooms/' + slug + '/tabs', { title: title, html: html, show: true }); }), '“' + f.name + '”');
    if (f.size > 11e6 && !/\.pdf$/i.test(f.name)) return alert('“' + f.name + '” is ' + Math.round(f.size / 1e6) + ' MB: a tab takes 11 MB at most. Share a longer one with Present, the Mac\'s sound on.');
    adding(f.arrayBuffer().then(function (buf) { return api('POST', '/rooms/' + slug + '/tabs', { title: title, file: { name: f.name, data: b64(buf) }, show: true }); }), '“' + f.name + '”');
  };

  /* ---------- a web page tab: the page is a webview in Spark's call window, laid over this
     page's stage; this page tells it where, what to do, and passes what its shim says on, as any tab's ---------- */
  function webReady(on) {
    webCaps = on;
    document.querySelector('[data-add="web"]').hidden = !on;
    tabs.forEach(function (t) { if (t.kind === 'web') { webOpen(t); if (t.note) t.note.classList.toggle('on', t.n === active && !on); } });
    placeWeb(); paintWebBar();
    if (on && ink) ink.redraw();
  }
  function webOpen(t) { if (webCaps) toParent({ k: 'web', op: 'open', tab: t.n, url: t.nav.url }); }
  /** Where the web page goes (the stage's box, in this page's own coordinates) and whether it takes the pointer: not
      while a pen, a highlighter or the eraser is chosen (then this page's ink does, under it). */
  function placeWeb() {
    if (!webCaps) return;
    var t = tabs.get(active), on = t && t.kind === 'web' && !ended;
    var r = $('frames').getBoundingClientRect();
    // zoom: the web page is laid out at the learner's width and zoomed up as the other tabs are (fitView)
    toParent({ k: 'web', op: 'place', tab: on ? t.n : 0, rect: { x: r.left, y: r.top, w: r.width, h: r.height }, zoom: view && box ? box.k : 1, ink: !!curTool });
  }
  window.addEventListener('scroll', placeWeb, true);
  var inkQ = 0;
  /** This page's ink, as a picture, for the call window to show over the web page (a webview hides what is under it). */
  function webInk(canvas) {
    var t = tabs.get(active);
    if (!webCaps || !t || t.kind !== 'web' || inkQ || !window.createImageBitmap) return;
    inkQ = requestAnimationFrame(function () {
      inkQ = 0;
      if (canvas.width < 2 || canvas.height < 2) return;
      createImageBitmap(canvas).then(function (b) {
        try { window.parent.postMessage({ spark: 'lesson', k: 'web', op: 'ink', tab: t.n, b: b }, PARENT, [b]); } catch (e) {}
      }, function () {});
    });
  }
  function fromWeb(m) {
    var t = tabs.get(m.tab);
    if (!t || t.kind !== 'web') return;
    if (m.m) return fromTab(t, m.m, false);
    if (m.nav) {
      var url = String(m.nav.url || '').slice(0, 2000);
      if (url && url !== t.nav.url) { record('nav', { tab: t.n, url: url }); }
      t.nav = { url: url || t.nav.url, back: !!m.nav.back, fwd: !!m.nav.fwd, video: t.nav.video };
      t.site = t.nav.url;
      paintWebBar();
    }
    if (m.failed) feed(t.title + ': ' + String(m.failed).slice(0, 160), 'warn');
    if (typeof m.video === 'boolean') {
      t.nav.video = m.video;
      record('video', { tab: t.n, on: m.video });
      feed(m.video ? t.title + ' is shown to the learner as a video' : t.title + ' is mirrored again');
      paintWebBar();
    }
  }
  function paintWebBar() {
    var t = tabs.get(active), on = webCaps && t && t.kind === 'web';
    var was = !$('webBar').hidden;
    $('webBar').hidden = !on;
    if (on) {
      if (document.activeElement !== $('webAt')) $('webAt').value = t.nav.url;
      $('webBack').disabled = !t.nav.back; $('webFwd').disabled = !t.nav.fwd;
      $('webVideo').textContent = t.nav.video ? 'Stop the video' : 'Show as video';
      $('webVideo').classList.toggle('on', t.nav.video);
    }
    if (was !== on) { fitView(); }
  }
  function webGo(op, url) { var t = tabs.get(active); if (t && t.kind === 'web') toParent({ k: 'web', op: op, tab: t.n, url: url }); }
  /** What was typed in the address field: an address (https:// when none is said), or words to look up. */
  function address(v) {
    v = v.trim();
    if (!v) return '';
    if (/^https?:\/\//i.test(v)) return v;
    if (!/\s/.test(v) && /^[^\s/]+\.[a-z]{2,}(:\d+)?(\/|$)/i.test(v)) return 'https://' + v;
    return 'https://duckduckgo.com/?q=' + encodeURIComponent(v);
  }
  $('webBack').onclick = function () { webGo('back'); };
  $('webFwd').onclick = function () { webGo('forward'); };
  $('webReload').onclick = function () { webGo('reload'); };
  $('webBar').onsubmit = function (e) { e.preventDefault(); var u = address($('webAt').value); if (u) { webGo('go', u); $('webAt').blur(); } };
  $('webVideo').onclick = function () { var t = tabs.get(active); if (t && t.kind === 'web') toParent({ k: 'web', op: 'video', tab: t.n, on: !t.nav.video }); };

  /* ---------- the call's chat (calls/call.html): kept in the lesson's log, so it is in the pack ---------- */
  var chatSeen = {};
  function fromCall(e, m) {
    if (!embedded || e.source !== window.parent) return;
    if (m.k === 'caps') return webReady(!!m.web);
    if (m.k === 'end') return end().then(function () { toParent({ k: 'ended' }); }); // the call ended (calls/call.html)
    if (m.k === 'web') return fromWeb(m);
    if (m.k !== 'chat' || !m.line) return;
    var l = m.line;
    if (typeof l.id !== 'string' || chatSeen[l.id]) return;
    chatSeen[l.id] = true;
    var at = Number(l.at) || Date.now();
    // a line said before the lesson opened is kept at its start: the pack's timeline is the lesson's
    log.push({ t: Math.max(at, loadedAt), k: 'chat', id: l.id.slice(0, 60), by: l.by === 'host' ? 'trainer' : 'learner', name: String(l.name || '').slice(0, 60), text: String(l.text || '').slice(0, 4000), at: at });
  }
  var endArmed = 0;
  $('end').onclick = function () {
    if (!endArmed) { endArmed = setTimeout(function () { endArmed = 0; $('end').textContent = 'End lesson'; }, 4000); $('end').textContent = 'Click again to end'; return; }
    end();
  };
  var ending = null;
  /** The lesson ends and its pack is written: a promise, settled once the pack is (or could not be). */
  function end() {
    if (ending) return ending;
    if (ended) return Promise.resolve();
    var done; ending = new Promise(function (r) { done = r; });
    ended = true;
    tabs.forEach(function (t) { toTab(t, { spark: 'room', k: 'collect' }); });
    var pageTabs = order.filter(function (n) { return tabs.get(n).iframe || (tabs.get(n).kind === 'web' && webCaps); }).length, waited = 0;
    (function wait() {
      if (Object.keys(finals).length < pageTabs && waited < 1500) { waited += 100; return setTimeout(wait, 100); }
      record('end', {});
      toParent({ k: 'web', op: 'place', tab: 0 }); // the web pages go with the lesson
      // the relay tells everyone, then closes: stopping here at once would race the close (a late relay sees the
      // trainer leave first and the learner is never told), so wait for its 'closed', two seconds at most
      if (conn) { conn.control({ t: 'close' }); var c = conn; var stop = function () { closedWait = null; c.stop(); }; closedWait = stop; setTimeout(function () { if (closedWait === stop) stop(); }, 2000); }
      $('ended').hidden = false;
      flush().then(function () { return api('POST', '/rooms/' + slug + '/end', {}); }).then(function (r) {
        var p = $('packMsg'); p.textContent = 'The pack for the learner is ready: ' + r.pack.folder + ' ';
        var a = document.createElement('a'); a.href = r.pack.view; a.target = '_blank'; a.textContent = 'Open the replay';
        p.appendChild(a);
        window.__roomPack = r.pack;
      }).catch(function (e) { $('packMsg').textContent = 'The pack could not be written: ' + e.message + ' (the log is kept; try again from Spark)'; }).then(done);
    })();
    return ending;
  }

  /* ---------- new tabs from Spark (Claude's add_room_tab) ---------- */
  function poll() {
    return api('GET', '/rooms/' + slug + '/trainer.json').then(function (r) {
      var showNew = 0;
      r.tabs.forEach(function (t) { if (addTab(t) && t.show && t.added * 1000 > loadedAt) showNew = t.n; });
      if (showNew) show(showNew);
      if (r.ended && !ended) { $('ended').hidden = false; $('packMsg').textContent = 'This lesson has ended.'; ended = true; if (conn) conn.stop(); }
    });
  }

  /* ---------- start ---------- */
  ink = SparkInk($('ink'), { by: 'trainer', emit: function (op) { record('ink', { op: op }); if (conn) conn.send('A', op); }, painted: webInk });
  var bar = SparkInk.bar($('palette'), ink);
  api('GET', '/rooms/' + slug + '/trainer.json').then(function (r) {
    room = r;
    document.title = r.title + ' · Lesson room';
    $('title').textContent = r.title;
    $('link').value = r.learner_link;
    $('consent').hidden = !r.consent;
    if (r.notes) Object.assign(notes, r.notes);
    document.querySelectorAll('#notes textarea').forEach(function (ta) { ta.value = notes[ta.dataset.field] || ''; });
    r.tabs.forEach(addTab);
    var first = r.tabs.filter(function (t) { return t.kind === 'page' || t.kind === 'youtube' || t.kind === 'web'; })[0] || r.tabs[0];
    if (first) show(first.n);
    renderWho();
    if (r.ended) { ended = true; $('ended').hidden = false; $('packMsg').textContent = 'This lesson has ended.'; return; }
    record('open', { title: r.title });
    if (embedded) window.parent.postMessage({ spark: 'lesson', k: 'ready' }, '*'); // the call sends its chat so far
    setInterval(function () { if (!ended) poll().catch(function () {}); }, 1500);
    return connect();
  }).catch(function (e) { document.body.innerHTML = '<p class="fail">This lesson room could not be opened: ' + String(e.message).replace(/</g, '&lt;') + '</p>'; });

  window.__room = { get conn() { return conn; }, tabs: tabs, get active() { return active; }, get control() { return control; }, show: show, setControl: setControl, end: end, notes: notes, ink: function () { return ink; } };
})();
