/* The pack's replay: the lesson on one clock, from the folder, offline. Each page plays
 * from its own rrweb events (the ones the learner's mirror was drawn from); the timeline says which page was shown
 * when; the ink is redrawn stroke by stroke; the answers and, when the call was recorded, what was said sit beside it.
 * Data: window.SPARK_PACK (replay/data.js, written by engine/rooms.py).
 */
(function () {
  'use strict';
  var P = window.SPARK_PACK, $ = function (id) { return document.getElementById(id); };
  var t0 = P.room.started_ms, dur = Math.max(1, P.room.duration), T = 0, playing = false, speed = 4, last = 0, shownTab = 0;
  var COLORS = ['#4c6ef5', '#12b886', '#f59f00', '#e64980', '#7950f2', '#15aabf'];
  var tabs = P.tabs.filter(function (t) { return t.events.length >= 2; });
  var color = {}; tabs.forEach(function (t, i) { color[t.n] = COLORS[i % COLORS.length]; });
  var switches = P.timeline.filter(function (i) { return i.kind === 'tab'; });
  var reps = {};

  function fmt(s) { s = Math.max(0, Math.round(s)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); }
  // quotes too: linkify puts a link inside href="…", and a chat line or a note may hold one (2026-12-07)
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function tabAt(t) {
    var n = 0;
    for (var i = 0; i < switches.length && switches[i].at <= t; i++) n = switches[i].tab;
    if (!n || !tabs.some(function (x) { return x.n === n; })) n = (tabs[0] || {}).n;
    return n;
  }
  function byN(n) { return tabs.filter(function (t) { return t.n === n; })[0]; }

  /* ---------- the pages ---------- */
  function rep(n) {
    if (reps[n]) return reps[n];
    var t = byN(n), el = document.createElement('div');
    el.className = 'rep'; $('mirror').appendChild(el);
    var r = new rrweb.Replayer(t.events, { root: el, speed: speed, mouseTail: false, UNSAFE_replayCanvas: true, showWarning: false, skipInactive: false, triggerFocus: false });
    var start = t.events[0].timestamp, end = t.events[t.events.length - 1].timestamp;
    var x = reps[n] = { r: r, el: el, start: start, end: end, w: 0, h: 0 };
    var meta = t.events.filter(function (e) { return e.type === 4; })[0];
    if (meta) { x.w = meta.data.width; x.h = meta.data.height; }
    r.on('resize', function (d) {
      if (!d.width || !d.height) return setTimeout(function () { sized(x, n); layout(); }, 0); // a 0×0 start: see sized()
      x.w = d.width; x.h = d.height; layout();
    });
    return x;
  }
  // The page's size at T, from its Meta events and viewport resizes. rrweb keeps the size it was first given when a
  // seek starts from a later snapshot, and a pack written before HC-053's fix can begin at 0×0: set it here.
  function sized(x, n) {
    var at = t0 + T * 1000, w = 0, h = 0;
    byN(n).events.forEach(function (e) {
      if (e.timestamp > at && w) return;
      var d = e.data || {};
      if ((e.type === 4 || (e.type === 3 && d.source === 4)) && d.width && d.height) { w = d.width; h = d.height; }
    });
    var f = x.r.iframe;
    if (!w || !f) return;
    x.w = w; x.h = h;
    if (+f.getAttribute('width') === w && +f.getAttribute('height') === h) return;
    f.setAttribute('width', w); f.setAttribute('height', h);
    var wrap = x.el.querySelector('.replayer-wrapper'); if (wrap) { wrap.style.width = w + 'px'; wrap.style.height = h + 'px'; }
  }
  function offset(x, t) { return Math.max(0, Math.min(x.end - x.start, t0 + t * 1000 - x.start)); }
  function layout() {
    var x = reps[shownTab], st = $('stage').getBoundingClientRect(), ink = $('ink').style;
    if (!x || !x.w) { ink.display = 'none'; return; }
    var s = Math.min(st.width / x.w, st.height / x.h), w = x.w * s, h = x.h * s, l = (st.width - w) / 2, tp = (st.height - h) / 2;
    var wrap = x.el.querySelector('.replayer-wrapper');
    if (wrap) { wrap.style.transform = 'scale(' + s + ')'; wrap.style.transformOrigin = '0 0'; }
    [x.el.style, ink].forEach(function (o) { o.left = l + 'px'; o.top = tp + 'px'; o.width = w + 'px'; o.height = h + 'px'; });
    ink.display = '';
    inkDrawn = -1; drawInk();
  }
  window.addEventListener('resize', layout);

  function seek(t, keepPlaying) {
    T = Math.max(0, Math.min(dur, t));
    var n = tabAt(T);
    if (n !== shownTab) {
      if (reps[shownTab]) reps[shownTab].r.pause();
      shownTab = n;
      Object.keys(reps).forEach(function (k) { reps[k].el.classList.toggle('on', Number(k) === n); });
    }
    var x = n && rep(n);
    if (x) {
      x.el.classList.add('on');
      var before = t0 + T * 1000 < x.start;
      $('notyet').hidden = !before;
      if (keepPlaying && playing && !before) x.r.play(offset(x, T)); else x.r.pause(offset(x, T));
      sized(x, n);
    }
    renderTabs(); layout(); paint();
  }

  /* ---------- ink: the strokes up to now ---------- */
  var ink = SparkInk($('ink'), { by: 'trainer' }), inkDrawn = -1;
  // a PDF's page at T (its 'view' items): the ink shown is that page's
  function pageAt(n) { var pg = 0; P.timeline.forEach(function (i) { if (i.kind === 'view' && i.tab === n && i.at <= T) pg = i.pg; }); return pg || (byN(n) && byN(n).pages ? 1 : 0); }
  function drawInk() {
    var t = byN(shownTab); if (!t) return;
    var ops = t.ink.filter(function (o) { return o.at <= T; }), pg = pageAt(shownTab), key = ops.length + ':' + pg;
    if (key === inkDrawn) return;
    inkDrawn = key;
    ink.reset(); ink.tab(shownTab, pg);
    ops.forEach(function (o) { ink.apply(o); });
  }

  /* ---------- the clock ---------- */
  var spoken = 0;
  function frame(now) {
    if (playing) {
      var dt = (now - last) / 1000; last = now;
      var prev = T, next = T + dt * speed;
      if (next >= dur) { next = dur; setPlaying(false); }
      var n = tabAt(next);
      if (n !== shownTab) seek(next, true); else { T = next; }
      if ($('voice').checked) say(prev, T);
      paint(); drawInk();
    }
    requestAnimationFrame(frame);
  }
  function say(a, b) {
    P.timeline.forEach(function (i) {
      if (i.kind === 'sound' && i.at > a && i.at <= b && i.s && i.s.say && window.speechSynthesis) {
        var u = new SpeechSynthesisUtterance(i.s.say.text); if (i.s.say.lang) u.lang = i.s.say.lang; speechSynthesis.speak(u);
      }
    });
  }
  function setPlaying(on) {
    playing = on; last = performance.now();
    $('play').textContent = on ? 'Pause' : 'Play';
    if (on && T >= dur) T = 0;
    seek(T, true);
  }
  $('play').onclick = function () { setPlaying(!playing); };
  $('speed').onchange = function () { speed = Number(this.value); Object.keys(reps).forEach(function (k) { reps[k].r.setConfig({ speed: speed }); }); };
  var track = $('track');
  function trackSeek(e) { var r = track.getBoundingClientRect(); seek((e.clientX - r.left) / r.width * dur, true); }
  track.addEventListener('pointerdown', function (e) { trackSeek(e); track.setPointerCapture(e.pointerId); track.onpointermove = trackSeek; });
  track.addEventListener('pointerup', function () { track.onpointermove = null; });
  track.addEventListener('keydown', function (e) { if (e.key === 'ArrowRight') seek(T + 5, true); if (e.key === 'ArrowLeft') seek(T - 5, true); });

  /* ---------- what is drawn around the page ---------- */
  function paint() {
    $('time').textContent = fmt(T) + ' / ' + fmt(dur);
    var head = track.querySelector('.head'); if (head) head.style.left = (T / dur * 100) + '%';
    document.querySelectorAll('.lines li').forEach(function (li) { var a = +li.dataset.at, e = +li.dataset.end; li.classList.toggle('now', T >= a && T < e); });
  }
  function renderTabs() {
    var nav = $('tabs'); nav.innerHTML = '';
    if (P.analysis && (P.analysis.learner || Object.keys(P.analysis.learners || {}).length)) {
      var ln = document.createElement('button'); ln.type = 'button'; ln.className = 'tab notes-tab'; ln.textContent = 'Lesson notes';
      ln.onclick = function () { var s = $('lessonNotes'); if (s) s.scrollIntoView({ behavior: 'smooth', block: 'start' }); };
      nav.appendChild(ln);
    }
    tabs.forEach(function (t) {
      var b = document.createElement('button'); b.type = 'button'; b.className = 'tab' + (t.n === shownTab ? ' on' : '');
      b.textContent = t.title; b.style.borderBottom = '3px solid ' + color[t.n];
      b.onclick = function () { var first = switches.filter(function (s) { return s.tab === t.n; })[0]; seek(first ? first.at : 0, true); };
      nav.appendChild(b);
    });
  }
  function buildTrack() {
    var html = '', segs = switches.length ? switches : [{ at: 0, tab: (tabs[0] || {}).n }];
    segs.forEach(function (s, i) {
      var end = i + 1 < segs.length ? segs[i + 1].at : dur;
      if (!color[s.tab]) return;
      html += '<div class="seg" style="left:' + (s.at / dur * 100) + '%;width:' + ((end - s.at) / dur * 100) + '%;background:' + color[s.tab] + '"></div>';
    });
    P.timeline.forEach(function (i) {
      if (i.kind === 'result') html += '<div class="mark ' + (i.r && i.r.ok ? 'ok' : 'no') + '" style="left:' + (i.at / dur * 100) + '%" title="' + esc(i.r && (i.r.id + ' ' + (i.r.ok ? '✓' : '✗'))) + '"></div>';
      if (i.kind === 'control') html += '<div class="mark ctl" style="left:' + (i.at / dur * 100) + '%" title="' + esc(i.to ? 'Control: ' + (i.name || 'learner') : 'Control back to the trainer') + '"></div>';
      // the learner opened another tab than the one shown, to look at it
      if (i.kind === 'look') html += '<div class="mark look" style="left:' + (i.at / dur * 100) + '%;background:' + (color[i.tab] || 'var(--muted)') + '" title="' + esc((i.name || 'The learner') + ' looked at ' + ((tabs.filter(function (t) { return t.n === i.tab; })[0] || {}).title || 'a tab')) + '"></div>';
    });
    track.innerHTML = html + '<div class="head"></div>';
    $('legend').innerHTML = tabs.map(function (t) { return '<span><i style="background:' + color[t.n] + '"></i>' + esc(t.title) + '</span>'; }).join('') +
      '<span><i style="background:var(--ok)"></i>right</span><span><i style="background:var(--no)"></i>to look at again</span><span><i style="background:var(--accent)"></i>control handed over</span>';
  }
  /** Markdown as Claude writes a lesson's notes: headings, lists, bold, italics, links, paragraphs. Escaped first:
      nothing in it is ever HTML. */
  function md(text) {
    var out = [], list = null;
    var inline = function (x) { return linkify(x).replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>').replace(/(^|[\s(])\*([^*\s][^*]*)\*/g, '$1<i>$2</i>'); };
    var close = function () { if (list) { out.push('</' + list + '>'); list = null; } };
    String(text || '').split('\n').forEach(function (line) {
      var m;
      if ((m = /^\s*#{1,6}\s+(.*)$/.exec(line))) { close(); out.push('<h3>' + inline(m[1]) + '</h3>'); }
      else if ((m = /^\s*[-*•]\s+(.*)$/.exec(line))) { if (list !== 'ul') { close(); out.push('<ul>'); list = 'ul'; } out.push('<li>' + inline(m[1]) + '</li>'); }
      else if ((m = /^\s*\d+[.)]\s+(.*)$/.exec(line))) { if (list !== 'ol') { close(); out.push('<ol>'); list = 'ol'; } out.push('<li>' + inline(m[1]) + '</li>'); }
      else if (!line.trim()) close();
      else { close(); out.push('<p>' + inline(line) + '</p>'); }
    });
    close();
    return out.join('');
  }
  function buildSide() {
    var h = '';
    // Claude's notes for the learner (save_lesson_notes), first
    var lang = /^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$/.test((P.analysis && P.analysis.language) || '') ? ' lang="' + P.analysis.language + '"' : '';
    var each = (P.analysis && P.analysis.learners) || {};
    if (P.analysis && (P.analysis.learner || Object.keys(each).length)) {
      h += '<section id="lessonNotes" class="lesson-notes"' + lang + '><h2>Lesson notes</h2>' + (P.analysis.learner ? md(P.analysis.learner) : '') +
        // several learners: a note for each, under their name
        Object.keys(each).map(function (name) { return '<h3 class="for" data-learner="' + esc(name) + '">For ' + esc(name) + '</h3>' + md(each[name]); }).join('') + '</section>';
    }
    var answers = [];
    P.tabs.forEach(function (t) { t.results.forEach(function (r) { answers.push({ t: t, r: r }); }); });
    // several learners: each answer says whose, and a filter shows one learner's (the trainer's own are "trainer")
    var whose = answers.map(function (a) { return a.r.by; }).filter(function (b, i, all) { return b && b !== 'trainer' && all.indexOf(b) === i; });
    var group = whose.length > 1;
    if (answers.length) {
      h += '<section><h2>' + (group ? 'The answers' : 'Your answers') + '</h2>' +
        (group ? '<label class="answer-filter">Show <select id="answerFilter"><option value="">everyone</option>' + whose.map(function (b) { return '<option>' + esc(b) + '</option>'; }).join('') + '</select></label>' : '') +
        '<ol class="feed answers">' + answers.map(function (a) {
        var r = a.r, given = Array.isArray(r.given) ? r.given.join(', ') : r.given, exp = Array.isArray(r.expected) ? r.expected.join(', ') : r.expected;
        var by = r.by === 'trainer' ? 'The trainer' : r.by;
        return '<li class="' + (r.ok ? 'ok' : 'no') + '" data-at="' + r.at + '" data-by="' + esc(r.by || '') + '"><time>' + fmt(r.at) + '</time>' + (group && by ? '<span class="who">' + esc(by) + '</span> ' : '') + '<b>' + esc(r.id || '') + '</b> ' + esc(r.prompt || '') +
          (given != null ? '<br>' + (group ? 'Given' : 'You wrote') + ': <i>' + esc(given) + '</i>' : '') + (r.ok ? ' ✓' : (exp != null ? '<br>The answer: <i>' + esc(exp) + '</i>' : ' ✗')) +
          (r.explain && !r.ok ? '<br><span class="muted">' + esc(r.explain) + '</span>' : '') + '</li>';
      }).join('') + '</ol></section>';
    }
    var n = P.notes || {};
    var noteText = [['Notes', n.notes], ['Homework', n.homework], ['Links', n.links], ['My notes', n.learner]].filter(function (x) { return x[1] && x[1].trim(); });
    if (noteText.length) h += '<section><h2>Notes</h2>' + noteText.map(function (x) { return '<h3>' + x[0] + '</h3><pre class="note-text">' + linkify(x[1]) + '</pre>'; }).join('') + '</section>';
    if ((P.chat || []).length) {
      h += '<section><h2>The chat</h2><ol class="feed lines">' + P.chat.map(function (l) {
        return '<li data-at="' + l.at + '" data-end="' + l.at + '"><time>' + fmt(l.at) + '</time><span class="who">' + esc(l.name) + '</span>' + linkify(l.text) + '</li>';
      }).join('') + '</ol></section>';
    }
    if ((P.videos || []).length) {
      h += '<section><h2>Videos</h2>' + P.videos.map(function (v) { return '<p><a href="' + esc(v.url) + '" target="_blank" rel="noopener noreferrer">' + esc(v.title) + '</a></p>'; }).join('') + '</section>';
    }
    if (P.transcript.length) {
      h += '<section><h2>What was said</h2><ol class="feed lines">' + P.transcript.map(function (l) {
        return '<li data-at="' + l.at + '" data-end="' + (l.at + (l.end - l.start)) + '"><time>' + fmt(l.at) + '</time><span class="who">' + esc(l.who) + '</span>' + esc(l.text) + '</li>';
      }).join('') + '</ol></section>';
    }
    var finals = P.tabs.filter(function (t) { return t.final && t.final.fields && t.final.fields.length; });
    if (finals.length) {
      h += '<section><h2>How the pages were left</h2>' + finals.map(function (t) {
        return '<h3>' + esc(t.title) + '</h3><table class="fields">' + t.final.fields.map(function (f) {
          return '<tr><td>' + esc(f.label || f.tag) + '</td><td>' + esc(f.checked != null ? (f.checked ? '☑ ' : '☐ ') + f.value : f.value) + '</td></tr>';
        }).join('') + '</table>';
      }).join('') + '</section>';
    }
    $('side').innerHTML = h || '<p class="muted">Nothing else was kept from this lesson.</p>';
    var f = $('answerFilter');
    if (f) f.onchange = function () {
      document.querySelectorAll('.answers li').forEach(function (li) { li.hidden = !!f.value && li.dataset.by !== f.value; });
      document.querySelectorAll('#lessonNotes h3.for').forEach(function (h3) { h3.classList.toggle('picked', h3.dataset.learner === f.value); });
    };
    $('side').querySelectorAll('li[data-at]').forEach(function (li) { li.onclick = function () { seek(+li.dataset.at, true); }; });
  }
  function linkify(s) { return esc(s).replace(/https?:\/\/[^\s<]+/g, function (u) { return '<a href="' + u + '" target="_blank" rel="noopener noreferrer">' + u + '</a>'; }); }

  $('title').textContent = P.room.title; document.title = P.room.title;
  $('when').textContent = new Date(P.room.started).toLocaleString() + ' · ' + fmt(dur);
  buildTrack(); buildSide();
  seek(0, false);
  requestAnimationFrame(frame);
  window.__replay = { seek: seek, get T() { return T; }, get tab() { return shownTab; }, reps: reps, play: setPlaying };
})();
