/* The learner's side of the lesson room. A plain page served by the relay: nothing to install,
 * nothing loaded from anywhere but the relay (its CSP says so), the key in the link's #fragment. Each tab the trainer
 * shows is mirrored here by rrweb's replayer in live mode: the page itself runs only on the trainer's computer, so
 * timers, randomness and sound cannot drift apart. While the learner has control, their pointer and keys go back to
 * the trainer's copy and come back as the page's own changes.
 */
(function () {
  'use strict';
  var C = window.SparkRoomCommon;
  var roomId = decodeURIComponent(location.pathname.split('/')[2] || '');
  var hash = new URLSearchParams(location.hash.slice(1));
  var secret = hash.get('k') || '', e2e = hash.get('e') === '1';
  var $ = function (id) { return document.getElementById(id); };
  var conn = null, ink = null, state = { tabs: [], active: 0, control: 0, notes: {} }, reps = new Map(), scale = 1, rect = null;
  /* The tab on this screen (`look`): the trainer's (`state.active`) while the learner follows them, which is the default;
     any other the learner opens to look at, without control. Control is for using a page, never for
     choosing which one to look at. */
  var look = 0, follow = true, movedTo = 0;
  var hasControl = false, probes = {}, stats = { frames: 0, events: 0, lastAt: 0, sent: {}, sounds: {} };

  /* ---------- joining ---------- */
  // on a slow phone the page shows before this script runs: keep what the learner already typed, and Join (disabled
  // in the HTML until now) only works from here on
  // Inside a Spark call (calls/call.html, ?embed=1&name=…): the call's own page has the people, the cameras and the
  // controls; this is its lesson tile, joined at once with the name the guest gave the call.
  var query = new URLSearchParams(location.search), retries = 0, retrying = false;
  var embedded = query.get('embed') === '1';
  if (embedded) document.body.classList.add('embedded');
  if (!$('name').value) $('name').value = (embedded && query.get('name')) || localStorage.getItem('spark-room-name') || '';
  $('joinBtn').disabled = false;
  $('joinForm').onsubmit = function (e) {
    e.preventDefault();
    var name = $('name').value.trim();
    if (!embedded) localStorage.setItem('spark-room-name', name);
    // a click lets this page speak and play sound later (browsers wait for one)
    try { if (window.speechSynthesis) speechSynthesis.speak(new SpeechSynthesisUtterance('')); } catch (x) {}
    $('joinBtn').disabled = true;
    join(name).catch(function (err) { $('joinErr').hidden = false; $('joinErr').textContent = err.message; $('joinBtn').disabled = false; });
  };
  $('noticeOk').onclick = function () { $('notice').hidden = true; };
  // opened after the lesson, its pack shared: straight to it, no form to fill in
  if (!embedded && secret && roomId && e2e && window.isSecureContext) {
    C.keys(secret, roomId, e2e).then(function (k) {
      return fetch('/pack/' + encodeURIComponent(roomId), { headers: { Authorization: 'Bearer ' + k.auth }, cache: 'no-store' });
    }).then(function (res) { if (res.ok && !conn) location.replace('/p/' + encodeURIComponent(roomId) + location.hash); }).catch(function () {});
  }
  if (embedded) { $('join').hidden = true; join($('name').value.trim() || 'Guest').catch(function (err) { $('join').hidden = false; $('joinErr').hidden = false; $('joinErr').textContent = err.message; }); }
  // The lesson has ended: this same link shows the lesson's pack once the trainer shares it (/p/), and
  // says so plainly until then, looking again every 30 s for half an hour.
  var looking = 0;
  function afterEnd(auth, atOnce) {
    if (!e2e || looking) return;
    var tries = 0;
    function look() {
      fetch('/pack/' + encodeURIComponent(roomId), { headers: { Authorization: 'Bearer ' + auth }, cache: 'no-store' }).then(function (res) {
        if (res.ok) return location.replace('/p/' + encodeURIComponent(roomId) + location.hash);
        $('join').hidden = true;
        $('waiting').hidden = false;
        $('waiting').textContent = 'The lesson has ended. Nothing from it has been shared with you yet: if your trainer shares it, it opens here.';
        document.body.classList.add('over');
        if (++tries < 60) looking = setTimeout(look, 30000);
      }).catch(function () { if (++tries < 60) looking = setTimeout(look, 30000); });
    }
    looking = setTimeout(look, atOnce ? 0 : 3000);
  }

  function join(name) {
    if (!secret || !roomId) return Promise.reject(new Error('This link is incomplete: ask your trainer to send it again.'));
    return C.keys(secret, roomId, e2e).then(function (k) {
      var proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      conn = new C.Conn({
        url: proto + '//' + location.host + '/ws/' + encodeURIComponent(roomId), room: roomId, role: 'learner', auth: k.auth, key: k.key, name: name,
        on: {
          status: function (s) { $('status').textContent = { connecting: retrying ? 'opening the lesson…' : 'connecting…', connected: e2e ? 'connected · end-to-end encrypted' : 'connected', reconnecting: 'connection lost: reconnecting…', ended: retrying ? 'opening the lesson…' : '' }[s] || s; },
          welcome: function () { retrying = false; $('join').hidden = true; if (embedded) $('notice').hidden = false; if (ink) ink.me(conn.id); sendView(); },
          refused: function (why) {
            // inside a call the guest is shown the lesson as the host opens it, often before the host's page has reached
            // the relay: try again quietly, every 1.5 s for a minute, rather than show a form there is nothing to fill in
            if (embedded && why === 'the lesson has not started yet' && (retries = (retries || 0) + 1) <= 40) { conn = null; retrying = true; $('status').textContent = 'opening the lesson…'; setTimeout(function () { join(name).catch(function () {}); }, 1500); return; }
            if (why === 'this lesson has ended' && !embedded) { conn = null; return afterEnd(k.auth, true); }
            $('join').hidden = false; $('joinErr').hidden = false; $('joinErr').textContent = why === 'the lesson has not started yet' ? 'The lesson has not started yet: try again in a moment.' : 'You could not join: ' + why; $('joinBtn').disabled = false; conn = null; },
          closed: function () { $('waiting').hidden = false; $('waiting').textContent = 'The lesson has ended.'; document.body.classList.add('over'); if (!embedded) afterEnd(k.auth, false); },
          left: function (id, p) { if (p && p.role === 'trainer') { $('waiting').hidden = false; $('waiting').textContent = 'Your trainer has left for a moment…'; } },
          data: onData,
        },
      });
      conn.start();
    });
  }

  function onData(kind, from, msg) {
    switch (kind) {
      case 'S': setState(msg); break;
      case 'M': stats.frames++; mirror(msg.tab, msg.e); break;
      case 'X': sound(msg); break;
      case 'A': // whose stroke: the relay's word (an erase or a clear takes only theirs); a learner's only while they may draw (§11k)
        if (state.names && state.names[from] !== undefined && !mayInk(from)) break;
        msg.who = from; ink.apply(msg); break;
      case 'E': // an activity to do on my own page (§11k): kept, and shown while it is the tab looked at
        if (typeof msg.html !== 'string' || !(msg.tab > 0)) break;
        ownHtml[msg.tab] = msg.html;
        if (ownFrames[msg.tab]) { ownFrames[msg.tab].remove(); delete ownFrames[msg.tab]; }
        showActive();
        break;
      case 'N': if (msg.field !== 'learner') { state.notes[msg.field] = msg.text; renderNotes(); } break;
      case 'T':
        if (msg.echo && probes[msg.echo.id]) { probes[msg.echo.id](performance.now() - msg.echo.at); delete probes[msg.echo.id]; }
        break;
    }
  }

  /* ---------- the mirror ---------- */
  function mirror(tab, events) {
    var rep = reps.get(tab);
    for (var i = 0; i < events.length; i++) {
      // played as it comes: its time becomes this computer's now, so the two clocks need not agree
      var e = Object.assign({}, events[i], { timestamp: Date.now() });
      stats.events++;
      if (!rep) {
        if (e.type !== 4) continue; // nothing to draw before a Meta and its full snapshot
        rep = make(tab);
      }
      rep.r.addEvent(e);
      if (e.type === 2) rep.ready = true;
    }
    stats.lastAt = performance.now();
    if (tab === look) { $('waiting').hidden = !!(rep && rep.ready); layout(); }
  }
  function make(tab) {
    var el = document.createElement('div');
    el.className = 'rep'; el.dataset.tab = tab;
    $('mirror').appendChild(el);
    var r = new rrweb.Replayer([], { root: el, liveMode: true, mouseTail: false, UNSAFE_replayCanvas: true, showWarning: false, triggerFocus: false }); // the mirror never takes the focus: the learner's keys must go to the trainer's copy
    r.startLive(Date.now()); // an event stamped now (below) is due at once: drawn on the next frame
    var rep = { r: r, el: el, ready: false, w: 0, h: 0 };
    r.on('resize', function (d) { rep.w = d.width; rep.h = d.height; layout(); });
    reps.set(tab, rep);
    showActive();
    return rep;
  }
  /* ---------- a YouTube tab: YouTube's player here too, following the trainer's play, pause, seek
     and speed, which come in the room's state. Driven by postMessage alone: no script from YouTube in this page. ---------- */
  var YT = 'https://www.youtube-nocookie.com';
  function makeYt(t) {
    var el = document.createElement('div');
    el.className = 'rep yt'; el.dataset.tab = t.n;
    var f = document.createElement('iframe');
    f.title = t.title; f.referrerPolicy = 'strict-origin-when-cross-origin'; // YouTube plays for no page without one
    f.allow = 'autoplay; encrypted-media; picture-in-picture; fullscreen';
    f.src = YT + '/embed/' + encodeURIComponent(t.video) + '?' + new URLSearchParams({ enablejsapi: '1', playsinline: '1', rel: '0', start: String(t.start || 0), origin: location.origin });
    var tap = document.createElement('p'); tap.className = 'yt-tap'; tap.hidden = true;
    tap.textContent = 'Tap the video once to start it: then it follows your trainer.';
    el.append(f, tap);
    $('mirror').appendChild(el);
    var rep = { el: el, ready: true, w: 1600, h: 900, yt: { f: f, tap: tap, heard: false, state: -1, t: t.start || 0, at: Date.now(), rate: 1, want: null, asked: 0 } };
    f.addEventListener('load', function () {
      var tries = 0;
      (function listen() { if (rep.yt.heard || tries++ > 40) return; ytSay(rep, { event: 'listening', id: t.n, channel: 'widget' }); setTimeout(listen, 500); })();
    });
    reps.set(t.n, rep);
    return rep;
  }
  function ytSay(rep, m) { try { rep.yt.f.contentWindow.postMessage(JSON.stringify(m), YT); } catch (e) {} }
  function ytCmd(rep, func, args) { ytSay(rep, { event: 'command', func: func, args: args || [] }); }
  window.addEventListener('message', function (e) {
    if (e.origin !== YT || typeof e.data !== 'string') return;
    var rep = null; reps.forEach(function (r) { if (r.yt && e.source === r.yt.f.contentWindow) rep = r; });
    var said; try { said = JSON.parse(e.data); } catch (x) { return; }
    if (!rep || !said) return;
    var y = rep.yt, first = !y.heard;
    y.heard = true;
    var info = said.event === 'onStateChange' ? { playerState: said.info } : said.event === 'infoDelivery' ? said.info || {} : {};
    if (typeof info.playerState === 'number') { y.state = info.playerState; if (y.state === 1) y.tap.hidden = true; }
    if (typeof info.currentTime === 'number') { y.t = info.currentTime; y.at = Date.now(); }
    if (typeof info.playbackRate === 'number') y.rate = info.playbackRate;
    if (first) ytApply(rep);
  });
  function ytApply(rep) {
    var y = rep.yt, w = y.want;
    if (!w || !y.heard) return;
    var target = w.t + (w.playing ? (Date.now() - w.got) / 1000 * (w.rate || 1) : 0);
    var pos = y.t + (y.state === 1 ? (Date.now() - y.at) / 1000 * y.rate : 0);
    if (w.rate && w.rate !== y.rate) ytCmd(rep, 'setPlaybackRate', [w.rate]);
    if (w.playing) {
      if (Math.abs(pos - target) > (y.state === 1 ? 2 : 0.7)) ytCmd(rep, 'seekTo', [target + 0.2, true]);
      if (y.state !== 1 && y.state !== 3) {
        ytCmd(rep, 'playVideo');
        // a browser that will not start sound without a tap of its own (a phone): say so, over the video
        clearTimeout(y.asked); y.asked = setTimeout(function () { if (y.want && y.want.playing && y.state !== 1 && y.state !== 3) y.tap.hidden = false; }, 2500);
      }
    } else {
      y.tap.hidden = true;
      if (y.state === 1 || y.state === 3) ytCmd(rep, 'pauseVideo');
      if (Math.abs(pos - target) > 0.5) ytCmd(rep, 'seekTo', [target, true]);
    }
  }
  function ytState(s) {
    var made = false;
    (s.tabs || []).forEach(function (t) { if (t.kind === 'youtube' && !reps.has(t.n)) { makeYt(t); made = true; } });
    var m = s.media || {};
    reps.forEach(function (rep, n) { if (rep.yt && m[n]) { rep.yt.want = Object.assign({ got: Date.now() }, m[n]); ytApply(rep); } });
    return made;
  }

  function layout() {
    var rep = reps.get(look), stage = $('stage').getBoundingClientRect();
    var isNotes = activeTab() && activeTab().kind === 'notes';
    if (!rep || !rep.w || isNotes) { rect = null; place(null); return; }
    scale = Math.min(stage.width / rep.w, stage.height / rep.h);
    var w = rep.w * scale, h = rep.h * scale, left = (stage.width - w) / 2, top = (stage.height - h) / 2;
    var wrap = rep.el.querySelector('.replayer-wrapper');
    if (wrap) { wrap.style.transform = 'scale(' + scale + ')'; wrap.style.transformOrigin = '0 0'; }
    rep.el.style.left = left + 'px'; rep.el.style.top = top + 'px'; rep.el.style.width = w + 'px'; rep.el.style.height = h + 'px';
    rect = { left: left, top: top, width: w, height: h };
    place(rect, !!rep.yt);
  }
  function place(r, video) {
    ['hands', 'ink'].forEach(function (id) {
      var s = $(id).style;
      // over a video the learner's own taps go to YouTube's player (a phone wants one before it plays sound)
      if (!r || (video && id === 'hands')) { s.display = 'none'; return; }
      s.display = ''; s.left = r.left + 'px'; s.top = r.top + 'px'; s.width = r.width + 'px'; s.height = r.height + 'px';
    });
    if (ink) ink.redraw();
  }
  window.addEventListener('resize', layout);
  // this screen's shape, for the trainer: on a phone the tabs are laid out for it (trainer.js setView)
  var viewT = 0;
  function sendView() { if (conn) { var r = $('stage').getBoundingClientRect(); conn.send('Q', { ask: 'view', w: Math.round(r.width), h: Math.round(r.height) }); } }
  window.addEventListener('resize', function () { clearTimeout(viewT); viewT = setTimeout(sendView, 300); });
  function activeTab() { return state.tabs.filter(function (t) { return t.n === look; })[0]; }
  /* ---------- Everyone does it: the activity on this page, in a sandboxed frame (scripts only: no
     way to this page, its key or the relay), its answers sent to the trainer alone ---------- */
  var ownHtml = {}, ownFrames = {};
  function isOwn(n) { return (state.own || []).indexOf(n) >= 0 && typeof ownHtml[n] === 'string'; }
  function ownFrame(n) {
    if (ownFrames[n]) return ownFrames[n];
    var f = document.createElement('iframe');
    f.className = 'ownframe'; f.dataset.tab = n; f.title = titleOf(n);
    f.setAttribute('sandbox', 'allow-scripts allow-forms');
    // the relay's empty page, with a policy that lets the activity's scripts run (this page's would not: a srcdoc, blob:
    // or data: frame keeps it); when it says it is ready, it is given the activity (below)
    f.src = '/own';
    $('stage').appendChild(f);
    ownFrames[n] = f;
    return f;
  }
  window.addEventListener('message', function (e) {
    var m = e.data, n = 0;
    Object.keys(ownFrames).forEach(function (k) { if (ownFrames[k].contentWindow === e.source) n = Number(k); });
    if (!n || !m) return;
    // its origin is its own (sandboxed): '*' is the only way to reach it, and the message goes to that frame alone
    if (m.spark === 'own-ready' && typeof ownHtml[n] === 'string') return e.source.postMessage({ spark: 'own', html: ownHtml[n], origin: location.origin + '/' }, '*');
    if (m.spark !== 'tab' || m.k !== 'result' || !m.r || !conn) return;
    conn.send('R', { tab: n, r: m.r });
  });
  /* who has control, said plainly at the top; on a copy of my own (Everyone does it), that it is mine to do */
  function ctlChip() {
    var own = isOwn(look);
    $('ctl').textContent = own ? 'Your own copy: do it yourself' : hasControl ? 'You have control' : !state.control ? 'Your trainer has control' : (state.names[state.control] || 'Another learner') + ' has control';
    $('ctl').className = 'chip ' + (own || hasControl ? 'ok' : 'warn');
  }
  function mayInk(id) { return !state.ink || state.ink === 'all' || (state.ink === 'some' && (state.inkers || []).indexOf(Number(id)) >= 0); }
  function showActive() {
    reps.forEach(function (rep, n) { rep.el.classList.toggle('on', n === look); });
    var own = isOwn(look);
    if (own) ownFrame(look);
    Object.keys(ownFrames).forEach(function (k) { ownFrames[k].classList.toggle('on', own && Number(k) === look); });
    $('stage').classList.toggle('own-tab', own);
    ctlChip();
    var t = activeTab(), isNotes = !!t && t.kind === 'notes';
    $('notes').hidden = !isNotes;
    $('stage').classList.toggle('native', isNotes);
    var rep = reps.get(look);
    $('waiting').hidden = isNotes || own || !!(rep && rep.ready);
    if (isNotes) setTool('');
    if (ink) ink.tab(look, (t && t.pg) || 0);
    layout();
  }
  /* The learner's own choice of tab. Following: the trainer's tab, and the next one they open. Looking elsewhere: that
     tab stays, the trainer's is marked in the strip, and a chip brings them back. With control the learner leads: their
     choice moves the trainer's page too, so the page they use is the one the trainer shows. */
  function pick(n, e) {
    if (!state.tabs.some(function (t) { return t.n === n; })) return;
    if (hasControl && n !== state.active && conn) conn.send('Q', { ask: 'tab', tab: n });
    follow = hasControl || n === state.active;
    movedTo = 0;
    goTo(n);
  }
  function goTo(n) {
    var changed = n !== look;
    look = n;
    renderTabs(); renderFollow();
    if (changed) { showActive(); if (conn) conn.send('Q', { ask: 'look', tab: look }); }
  }
  function titleOf(n) { var t = state.tabs.filter(function (x) { return x.n === n; })[0]; return t ? t.title : ''; }
  function renderTabs() {
    var nav = $('tabs'); nav.innerHTML = '';
    state.tabs.forEach(function (t) {
      var b = document.createElement('button');
      b.type = 'button'; b.textContent = t.title; b.dataset.n = t.n;
      b.className = 'tab' + (t.n === look ? ' on' : '') + (t.n === state.active && t.n !== look ? ' theirs' : '');
      b.setAttribute('aria-pressed', String(t.n === look));
      if (t.n === state.active && t.n !== look) b.title = 'Your trainer is on this tab';
      b.onclick = function (e) { pick(t.n, e); };
      nav.appendChild(b);
    });
    var on = nav.querySelector('.on');
    if (on && on.scrollIntoView) on.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
  function renderFollow() {
    var f = $('follow');
    if (look === state.active) { f.hidden = true; return; }
    f.hidden = false;
    f.textContent = movedTo === state.active ? 'Your trainer moved to “' + titleOf(state.active) + '”: follow' : 'Back to your trainer’s tab (“' + titleOf(state.active) + '”)';
  }
  $('follow').onclick = function () { follow = true; movedTo = 0; goTo(state.active); };

  /* ---------- the room's state: tabs, the one shown, who has control, notes ---------- */
  function setState(s) {
    var theyMoved = s.active !== state.active, was = activeTab(), lookWas = look;
    var ownWas = (state.own || []).join();
    state = { title: s.title, tabs: s.tabs, active: s.active, control: s.control, names: s.names || {}, notes: s.notes || {},
      ink: s.ink || 'all', inkers: s.inkers || [], own: s.own || [] };
    hasControl = !!conn && s.control === conn.id;
    if (ink) ink.own(Object.keys(state.names).length > 1); // a group: each one's eraser and Clear take their own
    if (hasControl) follow = true; // with control the learner leads, on the trainer's tab
    // a tab looked at that has gone, or none yet: the trainer's
    if (!look || !s.tabs.some(function (t) { return t.n === look; })) follow = true;
    if (s.active === look) follow = true; // the trainer came to the tab looked at: together again, following
    if (follow) { look = s.active; movedTo = 0; }
    else if (theyMoved) movedTo = s.active; // not pulled away: told, with a way to follow
    var tabChanged = look !== lookWas;
    if (ytState(s)) tabChanged = true; // a new player: shown as a tab that has just come
    var now = activeTab();
    if (!tabChanged && ink && now && (now.pg || 0) !== ((was && was.pg) || 0)) ink.tab(look, now.pg || 0); // a PDF's page turned
    document.title = s.title || 'Lesson';
    $('title').textContent = s.title || 'Lesson';
    renderTabs(); renderFollow();
    if (look !== lookWas && conn) conn.send('Q', { ask: 'look', tab: look });
    document.body.classList.toggle('has-control', hasControl);
    // who has control, said plainly at the top: the page answers only the one who has it
    ctlChip();
    $('ask').textContent = hasControl ? 'Hand back control' : 'Ask for control';
    if (hasControl) { setTool(''); askedAt = 0; hideToast(); }
    else if (s.control && askedAt) askedAt = 0; // the trainer gave it to another learner: the ask was passed over, not pending
    // who may draw (§11k): a learner who may not has no Draw, and their pen is put down
    var mayI = !!conn && mayInk(conn.id);
    if (!mayI && !document.body.classList.contains('no-ink')) setTool('');
    document.body.classList.toggle('no-ink', !mayI);
    if ((state.own || []).join() !== ownWas) tabChanged = true;
    renderNotes();
    if (tabChanged) showActive(); else layout();
  }
  function renderNotes() {
    document.querySelectorAll('#notes textarea[readonly]').forEach(function (ta) { ta.value = state.notes[ta.dataset.field] || ''; });
    var links = $('links'); links.innerHTML = '';
    String(state.notes.links || '').split(/\n+/).forEach(function (line) {
      line = line.trim(); if (!line) return;
      var m = line.match(/https?:\/\/\S+/), d = document.createElement('div');
      if (m) { var a = document.createElement('a'); a.href = m[0]; a.textContent = line; a.target = '_blank'; a.rel = 'noopener noreferrer'; d.appendChild(a); }
      else d.textContent = line;
      links.appendChild(d);
    });
  }
  var mineT = 0;
  document.querySelector('#notes [data-field="learner"]').addEventListener('input', function (e) {
    var text = e.target.value;
    clearTimeout(mineT);
    mineT = setTimeout(function () { if (conn) conn.send('N', { field: 'learner', text: text }); }, 250);
  });

  /* ---------- sound: what the trainer's page says aloud, said here too ---------- */
  var audio = null;
  function sound(m) {
    stats.sounds[m.cancel ? 'cancel' : m.say ? 'say' : 'src'] = (stats.sounds[m.cancel ? 'cancel' : m.say ? 'say' : 'src'] || 0) + 1;
    if (m.cancel) { if (window.speechSynthesis) speechSynthesis.cancel(); if (audio) { audio.pause(); audio = null; } return; }
    if (m.say && window.speechSynthesis) {
      var u = new SpeechSynthesisUtterance(m.say.text);
      if (m.say.lang) u.lang = m.say.lang;
      u.rate = m.say.rate || 1; u.pitch = m.say.pitch || 1;
      var v = speechSynthesis.getVoices().filter(function (x) { return x.name === m.say.voice; })[0]
        || speechSynthesis.getVoices().filter(function (x) { return m.say.lang && x.lang.replace('_', '-') === m.say.lang; })[0];
      if (v) u.voice = v;
      speechSynthesis.cancel(); speechSynthesis.speak(u);
    } else if (m.src && /^(data:|https:)/.test(m.src)) {
      if (audio) audio.pause();
      audio = new Audio(m.src); audio.playbackRate = m.rate || 1; audio.play().catch(function () {});
    }
  }

  /* ---------- the learner's hands: sent to the trainer's copy while they have control ---------- */
  var hands = $('hands'), keys = $('keys'), moveT = 0, lastMove = null, wheelAcc = null;
  function pt(e) { return { x: Math.round((e.clientX - hands.getBoundingClientRect().left) / scale), y: Math.round((e.clientY - hands.getBoundingClientRect().top) / scale) }; }
  function mods(e) { return { ctrl: e.ctrlKey || undefined, shift: e.shiftKey || undefined, alt: e.altKey || undefined, meta: e.metaKey || undefined }; }
  function send(ev) { if (conn && hasControl) { ev.tab = look; conn.send('I', ev); stats.sent[ev.type] = (stats.sent[ev.type] || 0) + 1; } }
  /* A finger is not a mouse. A tap is sent as a click when the finger lifts; a swipe scrolls the page (as wheel input),
     unless the page under the finger takes drags itself (touch-action: none, draggable: the activities' chips), when it
     goes as a drag. The phone's keyboard opens only for a tap on a field. */
  var finger = null;
  function dragsHere(p) {
    for (var el = mirrorAt(p); el && el.nodeType === 1; el = el.parentElement) {
      if (el.draggable) return true;
      var ta = el.ownerDocument.defaultView.getComputedStyle(el).touchAction;
      if (ta === 'none' || ta === 'pinch-zoom') return true;
    }
    return false;
  }
  function textAt(p) {
    var el = mirrorAt(p);
    return !!el && (el.tagName === 'TEXTAREA' || el.isContentEditable || el.tagName === 'SELECT' ||
      (el.tagName === 'INPUT' && !/^(button|submit|reset|checkbox|radio|range|color|file|image|hidden)$/i.test(el.type)));
  }
  hands.addEventListener('pointerdown', function (e) {
    if (!hasControl) return refused(e);
    e.preventDefault();
    try { hands.setPointerCapture(e.pointerId); } catch (x) {}
    if (e.pointerType === 'touch') {
      var p0 = pt(e);
      finger = { x: e.clientX, y: e.clientY, lx: e.clientX, ly: e.clientY, p: p0, mode: dragsHere(p0) ? 'drag' : 'tap' };
      if (finger.mode !== 'drag') return;
    }
    send(Object.assign({ type: 'down', button: e.button, buttons: 1 }, pt(e), mods(e)));
  });
  // a press on the overlay would move the focus to the page's body: kept on the hidden field instead, so the learner's
  // keyboard (a phone's too) types into the page
  hands.addEventListener('mousedown', function (e) { if (hasControl) e.preventDefault(); });
  hands.addEventListener('pointermove', function (e) {
    if (!hasControl) return;
    if (finger && finger.mode !== 'drag') {
      if (finger.mode === 'tap' && Math.abs(e.clientX - finger.x) + Math.abs(e.clientY - finger.y) > 10) finger.mode = 'scroll';
      if (finger.mode !== 'scroll') return;
      if (!wheelAcc) { wheelAcc = { type: 'wheel', x: finger.p.x, y: finger.p.y, dx: 0, dy: 0 }; setTimeout(function () { send(wheelAcc); wheelAcc = null; }, 30); }
      wheelAcc.dx += (finger.lx - e.clientX) / scale; wheelAcc.dy += (finger.ly - e.clientY) / scale;
      finger.lx = e.clientX; finger.ly = e.clientY;
      return;
    }
    lastMove = Object.assign({ type: 'move', buttons: e.buttons }, pt(e));
    if (!moveT) moveT = setTimeout(function () { moveT = 0; if (lastMove) send(lastMove); lastMove = null; }, 25);
  });
  function upEv(e) {
    if (!hasControl) return;
    var touch = e.pointerType === 'touch', g = finger;
    finger = null;
    if (touch && g && g.mode !== 'drag') {
      if (g.mode !== 'tap' || e.type !== 'pointerup') return;
      send(Object.assign({ type: 'down', button: 0, buttons: 1 }, g.p));
      send(Object.assign({ type: 'up', button: 0, buttons: 0 }, g.p));
      return afterUp(g.p, touch);
    }
    if (moveT) { clearTimeout(moveT); moveT = 0; if (lastMove) send(lastMove); lastMove = null; }
    var p = pt(e);
    send(Object.assign({ type: 'up', button: e.button, buttons: 0 }, p, mods(e)));
    if (e.type === 'pointerup') afterUp(p, touch);
  }
  function afterUp(p, touch) {
    var sel = mirrorAt(p);
    if (sel && sel.tagName === 'SELECT' && !sel.disabled) return picker(sel, p);
    if (!touch || textAt(p)) keys.focus({ preventScroll: true });
    else keys.blur(); // a tap on a button: the phone's keyboard closes
  }
  // the element of the mirror under a point of the page (the mirror is the same DOM as the trainer's copy)
  function mirrorAt(p) {
    var rep = reps.get(look), f = rep && rep.el.querySelector('iframe');
    var d = f && f.contentDocument, el = d && d.elementFromPoint(p.x, p.y);
    while (el && el.tagName === 'OPTION' || el && el.tagName === 'OPTGROUP') el = el.parentElement;
    return el;
  }
  // a <select> opens its list only for a real click, and a list opened in the trainer's copy would not be mirrored
  // anyway: the learner gets their own list, made from the mirror's options, and the choice goes back as 'choose'
  function picker(sel, p) {
    closePicker();
    var r = sel.getBoundingClientRect(), list = document.createElement('select');
    list.id = 'picker'; list.className = 'picker'; list.setAttribute('aria-label', 'Choose');
    list.size = Math.min(Math.max(sel.options.length, 2), 8);
    Array.prototype.forEach.call(sel.options, function (o, i) { var c = new Option(o.text, String(i), false, i === sel.selectedIndex); c.disabled = o.disabled; list.add(c); });
    var st = $('stage').getBoundingClientRect(), hr = hands.getBoundingClientRect();
    list.style.left = (hr.left - st.left + r.left * scale) + 'px';
    list.style.top = (hr.top - st.top + r.bottom * scale) + 'px';
    list.style.minWidth = Math.max(r.width * scale, 120) + 'px';
    list.addEventListener('change', function () { send({ type: 'choose', x: p.x, y: p.y, index: Number(list.value) }); closePicker(); keys.focus({ preventScroll: true }); });
    list.addEventListener('keydown', function (e) { if (e.key === 'Escape') { closePicker(); keys.focus({ preventScroll: true }); } });
    list.addEventListener('blur', function () { setTimeout(closePicker, 150); });
    $('stage').appendChild(list);
    // inside the stage: moved left when it would pass its right edge, never past its left
    var over = list.getBoundingClientRect().right - (st.right - 8);
    if (over > 0) list.style.left = Math.max(8, parseFloat(list.style.left) - over) + 'px';
    list.focus({ preventScroll: true });
  }
  function closePicker() { var l = $('picker'); if (l) l.remove(); }
  hands.addEventListener('pointerup', upEv);
  hands.addEventListener('pointercancel', upEv);
  hands.addEventListener('wheel', function (e) {
    if (!hasControl) return;
    e.preventDefault();
    var p = pt(e);
    if (!wheelAcc) { wheelAcc = { type: 'wheel', x: p.x, y: p.y, dx: 0, dy: 0 }; setTimeout(function () { send(wheelAcc); wheelAcc = null; }, 30); }
    wheelAcc.dx += e.deltaX; wheelAcc.dy += e.deltaY;
  }, { passive: false });
  var NAMED = /^(Enter|Backspace|Delete|Tab|Escape|ArrowLeft|ArrowRight|ArrowUp|ArrowDown|Home|End|PageUp|PageDown)$/;
  keys.addEventListener('keydown', function (e) {
    if (!hasControl) return;
    if (NAMED.test(e.key) || ((e.ctrlKey || e.metaKey) && e.key.length === 1)) {
      e.preventDefault();
      send(Object.assign({ type: 'key', key: e.key, code: e.code }, mods(e)));
    }
  });
  keys.addEventListener('beforeinput', function (e) {
    if (!hasControl) return;
    if (e.inputType === 'insertText' && e.data) { e.preventDefault(); send({ type: 'text', text: e.data }); }
    else if (e.inputType === 'deleteContentBackward') { e.preventDefault(); send({ type: 'key', key: 'Backspace' }); }
    else if (e.inputType === 'insertLineBreak') { e.preventDefault(); send({ type: 'key', key: 'Enter' }); }
  });
  // what got into the field anyway (a composition, a phone's keyboard that will not be held back) goes as text
  keys.addEventListener('input', function (e) { if (e.isComposing) return; if (hasControl && keys.value) send({ type: 'text', text: keys.value }); keys.value = ''; });
  keys.addEventListener('compositionend', function (e) { if (hasControl && e.data) send({ type: 'text', text: e.data }); keys.value = ''; });

  /* A tap on the page without control does nothing to it: say so where the finger is (a ripple), in words (a toast:
     who has control, and how to ask), and point at the button (it pulses). The trainer sees "Sam tried to use the page". */
  var askedAt = 0, triedAt = 0, toastT = 0;
  function refused(e) {
    if (!rect || !conn) return;
    var st = $('stage').getBoundingClientRect(), r = document.createElement('span');
    r.className = 'ripple'; r.style.left = Math.round(e.clientX - st.left) + 'px'; r.style.top = Math.round(e.clientY - st.top) + 'px';
    $('stage').appendChild(r);
    setTimeout(function () { r.remove(); }, 1000);
    var verb = e.pointerType === 'touch' ? 'Tap' : 'Click';
    toast(Date.now() - askedAt < 30000 ? 'You have asked for control: the page is yours when your trainer gives it.'
      : (state.control ? (state.names[state.control] || 'Another learner') + ' has control of the page.' : 'Your trainer has control of the page.') + ' ' + verb + ' “Ask for control” to use it yourself.');
    var a = $('ask'); a.classList.remove('pulse'); void a.offsetWidth; a.classList.add('pulse');
    if (Date.now() - triedAt > 8000) { triedAt = Date.now(); conn.send('Q', { ask: 'tried' }); }
  }
  $('ask').addEventListener('animationend', function () { $('ask').classList.remove('pulse'); });
  function toast(text, ms) { var t = $('toast'); t.textContent = text; t.hidden = false; clearTimeout(toastT); toastT = setTimeout(hideToast, ms || 4500); }
  function hideToast() { clearTimeout(toastT); $('toast').hidden = true; }

  /* the learner's pointer, shown to the trainer (any mode): where "this one?" points */
  var presT = 0;
  $('stage').addEventListener('pointermove', function (e) {
    if (!conn || !rect || presT || hasControl) return; // with control, the learner's moves show where they point
    var r = hands.getBoundingClientRect();
    var x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
    presT = setTimeout(function () { presT = 0; }, 60);
    if (x < 0 || y < 0 || x > 1 || y > 1) return conn.send('P', { out: true });
    conn.send('P', { tab: look, x: Math.round(x * 1e4) / 1e4, y: Math.round(y * 1e4) / 1e4 });
  });
  $('stage').addEventListener('pointerleave', function () { if (conn) conn.send('P', { out: true }); });

  /* ---------- ink and the buttons ---------- */
  ink = SparkInk($('ink'), { by: 'learner', emit: function (op) { if (conn) conn.send('A', op); } });
  var bar = SparkInk.bar($('palette'), ink);
  function setTool(t) {
    document.querySelectorAll('[data-tool]').forEach(function (b) { b.classList.toggle('on', b.dataset.tool === t); });
    ink.tool(t); bar.show(t);
    if (t) hideToast();
    else inkTools(false); // Look: on a phone the ink's tools fold away behind Draw
  }
  // on a phone (room.css) the ink's tools are a second row, opened from Draw and folded away with Look
  function inkTools(open) {
    document.querySelector('.top').classList.toggle('inking', open);
    $('inkBtn').setAttribute('aria-expanded', String(open));
  }
  $('inkBtn').onclick = function () {
    var open = !document.querySelector('.top').classList.contains('inking');
    if (open && activeTab() && activeTab().kind === 'notes') return;
    if (!open) setTool(''); else inkTools(true);
  };
  document.querySelectorAll('[data-tool]').forEach(function (b) {
    b.onclick = function () { if (activeTab() && activeTab().kind === 'notes') return; setTool(b.dataset.tool); };
  });
  $('clear').onclick = function () { ink.clear(); };
  $('ask').onclick = function () {
    if (!conn) return;
    conn.send('Q', { ask: hasControl ? 'release' : 'control' });
    if (!hasControl) { askedAt = Date.now(); hideToast(); $('ask').textContent = 'Asked…'; setTimeout(function () { if (!hasControl) $('ask').textContent = 'Ask for control'; }, 5000); }
  };

  window.__learner = {
    get conn() { return conn; }, get look() { return look; }, get follow() { return follow; }, reps: reps, ink: function () { return ink; }, get state() { return state; }, stats: stats, get scale() { return scale; }, get rect() { return rect; },
    probe: function () { return new Promise(function (res) { var id = Math.random().toString(36).slice(2); probes[id] = res; conn.send('T', { id: id, at: performance.now() }, 1); }); },
  };
})();
