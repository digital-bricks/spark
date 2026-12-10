/* Ink over a tab: a transparent canvas the size of the tab's viewport, strokes in 0..1 of its width and
 * height so they land on the same place at any size. Used by the trainer, the learner and the pack's replay page.
 * Strokes stay until someone clears the tab or erases them; a highlight is wide and see-through.
 *
 *   var ink = SparkInk(canvas, { by: 'trainer', emit: function (op) {…} });
 *   ink.tool('pen' | 'highlight' | 'erase' | null); ink.style({ color, size }); ink.tab(n, pg?); ink.apply(op); ink.clear();
 *   var bar = SparkInk.bar(element, ink, 'trainer'); bar.show(tool)   the colours (and the highlighter's sizes)
 * An op: {op:'begin', id, tab, tool, by, x, y, color?, size?} | {op:'pts', id, tab, pts:[[x,y]…]} | {op:'end', id, tab}
 *      | {op:'erase', id, tab, by} (the eraser: one stroke gone) | {op:'clear', tab, by}
 * Several learners: each op carries `who` (the drawer's peer id, set by whoever receives it from
 * the relay) and a learner's stroke is theirs: a learner's eraser and Clear take only their own strokes; the trainer's
 * take anyone's. Each learner starts with a pen colour of their own (SparkInk.colourFor), so the others' ink is told
 * apart on every screen.
 * A stroke without a colour (packs made before there was a choice) takes its drawer's colour, as it did then.
 * A tab with pages (a PDF) has its ink a page: `pg` on begin, erase's reach and clear; none is 0.
 */
(function () {
  'use strict';
  // mid-tones that read on a light page and on a dark one; a pen stroke also gets a pale edge (draw, below)
  var PEN = [['#e03131', 'red'], ['#1971c2', 'blue'], ['#2f9e44', 'green'], ['#f08c00', 'orange'], ['#9c36b5', 'purple'], ['#0c8599', 'teal']];
  var MARK = [['#ffd43b', 'yellow'], ['#8ce99a', 'green'], ['#ffa8a8', 'pink'], ['#74c0fc', 'blue'], ['#e599f7', 'violet']];
  var SIZES = [['s', 0.012, 'thin'], ['m', 0.022, 'medium'], ['l', 0.04, 'thick']];
  var STYLE = {
    pen: { width: 0.0035, alpha: 1, color: { trainer: '#d6336c', learner: '#1c7ed6' } },
    highlight: { width: 0.022, alpha: 0.38, color: { trainer: '#ffd43b', learner: '#69db7c' } },
  };
  var START = { pen: { trainer: PEN[0][0], learner: PEN[1][0] }, highlight: { trainer: MARK[0][0], learner: MARK[1][0] } };
  function sizeOf(k) { for (var i = 0; i < SIZES.length; i++) if (SIZES[i][0] === k) return SIZES[i][1]; return STYLE.highlight.width; }
  // a share of the tab's width, so a line covers the same words on every screen; a pen never under 2 px (a phone)
  function widthOf(s, w) { return Math.max(2 * (window.devicePixelRatio || 1), (s.tool === 'highlight' ? sizeOf(s.size) : STYLE.pen.width) * w); }

  // a learner's own first pen colour, by their peer id (the relay's, 2…): blue, green, orange, purple, teal, red
  var LEARNER_PENS = [PEN[1][0], PEN[2][0], PEN[3][0], PEN[4][0], PEN[5][0], PEN[0][0]];
  function colourFor(id) { return LEARNER_PENS[(Math.max(2, Number(id) || 2) - 2) % LEARNER_PENS.length]; }

  function SparkInk(canvas, opts) {
    opts = opts || {};
    var by = opts.by || 'trainer', me = 0, own = false; // me: this page's peer id once known (whose strokes are this page's own)
    var strokes = [], byId = {}, current = null, tool = null, tab = 0, pg = 0, pending = [], flushT = 0, seq = 0, erasing = false, frameQ = 0;
    var chosen = { pen: { color: START.pen[by] }, highlight: { color: START.highlight[by], size: 'm' } };
    var ctx = canvas.getContext('2d');

    function size() {
      var r = canvas.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
      var w = Math.max(1, Math.round(r.width * dpr)), h = Math.max(1, Math.round(r.height * dpr));
      if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    }
    function line(s, w, h) {
      ctx.beginPath();
      ctx.moveTo(s.pts[0][0] * w, s.pts[0][1] * h);
      if (s.pts.length === 1) ctx.lineTo(s.pts[0][0] * w + 0.5, s.pts[0][1] * h + 0.5);
      for (var i = 1; i < s.pts.length; i++) ctx.lineTo(s.pts[i][0] * w, s.pts[i][1] * h);
      ctx.stroke();
    }
    function draw(s) {
      var st = STYLE[s.tool] || STYLE.pen, w = canvas.width, h = canvas.height;
      if (!s.pts.length) return;
      ctx.save();
      ctx.lineCap = s.tool === 'highlight' ? 'butt' : 'round';
      ctx.lineJoin = 'round';
      ctx.lineWidth = widthOf(s, w);
      if (s.tool !== 'highlight') { // a pale edge: the colour reads on a dark page too
        ctx.globalAlpha = 0.55; ctx.strokeStyle = '#ffffff'; ctx.lineWidth = widthOf(s, w) + Math.max(2, w * 0.0025); line(s, w, h);
        ctx.lineWidth = widthOf(s, w);
      }
      ctx.globalAlpha = st.alpha;
      ctx.strokeStyle = s.color || st.color[s.by] || st.color.trainer;
      line(s, w, h);
      ctx.restore();
    }
    function redraw() {
      size();
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      strokes.forEach(function (s) { if (s.tab === tab && (s.pg || 0) === pg) draw(s); });
      if (opts.painted) opts.painted(canvas); // a web page tab's ink is shown over it by the call window
    }
    /** Whether an erase or a clear may take this stroke: the trainer's take any; a learner's alone in the lesson, any
     *  too (as before groups); a learner's in a group (op.own), only that learner's. */
    function mayTake(op, s) { return op.by !== 'learner' || !op.own || (op.who != null && s.who === op.who); }
    function apply(op) {
      if (op.op === 'begin') { var s = { id: op.id, tab: op.tab, pg: op.pg || 0, tool: op.tool, by: op.by, who: op.who, name: op.name, color: op.color, size: op.size, pts: [[op.x, op.y]] }; strokes.push(s); byId[op.id] = s; }
      else if (op.op === 'pts' && byId[op.id]) byId[op.id].pts = byId[op.id].pts.concat(op.pts);
      else if (op.op === 'erase') {
        var gone = byId[op.id];
        if (!gone || !mayTake(op, gone)) return redraw(); // a learner erases only their own
        strokes = strokes.filter(function (s) { return s.id !== op.id; }); delete byId[op.id];
      }
      else if (op.op === 'clear') { strokes = strokes.filter(function (s) { return s.tab !== op.tab || (op.pg != null && (s.pg || 0) !== op.pg) || !mayTake(op, s); }); }
      redraw();
    }
    function emit(op) { if (opts.emit) opts.emit(op); }
    function flush() { flushT = 0; if (current && pending.length) { emit({ op: 'pts', id: current.id, tab: current.tab, pts: pending }); pending = []; } }
    function at(e) { var r = canvas.getBoundingClientRect(); return [round((e.clientX - r.left) / r.width), round((e.clientY - r.top) / r.height)]; }
    function round(v) { return Math.round(Math.min(1, Math.max(0, v)) * 10000) / 10000; }

    /* the eraser: every stroke of this tab that passes within reach of the point goes, whoever drew it */
    function near(s, x, y, reach) {
      var w = canvas.width, h = canvas.height, r = reach + widthOf(s, w) / 2, r2 = r * r;
      for (var i = 0; i < s.pts.length; i++) {
        var ax = s.pts[i][0] * w, ay = s.pts[i][1] * h, b = s.pts[i + 1] || s.pts[i], bx = b[0] * w, by2 = b[1] * h;
        var dx = bx - ax, dy = by2 - ay, len = dx * dx + dy * dy, t = len ? Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / len)) : 0;
        var px = ax + t * dx - x, py = ay + t * dy - y;
        if (px * px + py * py <= r2) return true;
      }
      return false;
    }
    function eraseAt(e) {
      var r = canvas.getBoundingClientRect(), dpr = canvas.width / Math.max(1, r.width);
      var x = (e.clientX - r.left) * dpr, y = (e.clientY - r.top) * dpr, reach = (e.pointerType === 'touch' ? 14 : 7) * dpr;
      strokes.filter(function (s) { return s.tab === tab && (s.pg || 0) === pg && (by !== 'learner' || !own || s.who === me) && near(s, x, y, reach); }).forEach(function (s) {
        var op = { op: 'erase', id: s.id, tab: s.tab, by: by };
        if (me) op.who = me;
        if (own) op.own = true;
        apply(op); emit(op);
      });
    }

    canvas.addEventListener('pointerdown', function (e) {
      if (!tool) return;
      e.preventDefault();
      try { canvas.setPointerCapture(e.pointerId); } catch (x) {}
      if (tool === 'erase') { erasing = true; return eraseAt(e); }
      var p = at(e), id = by + (me || '') + '-' + Date.now().toString(36) + '-' + (seq++); // two learners never make one id
      var op = { op: 'begin', id: id, tab: tab, tool: tool, by: by, x: p[0], y: p[1], color: chosen[tool].color };
      if (me) op.who = me;
      if (tool === 'highlight') op.size = chosen.highlight.size;
      if (pg) op.pg = pg;
      apply(op); emit(op); current = byId[id];
    });
    canvas.addEventListener('pointermove', function (e) {
      if (erasing) return eraseAt(e);
      if (!current) return;
      var p = at(e); current.pts.push(p); pending.push(p);
      // the whole picture again, once a frame: a see-through highlight drawn piece by piece shows a seam at every join
      if (!frameQ) frameQ = requestAnimationFrame(function () { frameQ = 0; redraw(); });
      if (!flushT) flushT = setTimeout(flush, 40);
    });
    function up() { erasing = false; if (!current) return; clearTimeout(flushT); flush(); emit({ op: 'end', id: current.id, tab: current.tab }); current = null; }
    canvas.addEventListener('pointerup', up);
    canvas.addEventListener('pointercancel', up);
    window.addEventListener('resize', redraw);

    return {
      tool: function (t) {
        tool = t || null;
        canvas.style.pointerEvents = tool ? 'auto' : 'none';
        canvas.style.cursor = tool === 'erase' ? 'cell' : tool ? 'crosshair' : '';
      },
      style: function (o) { var c = chosen[o.tool]; if (!c) return; if (o.color) { c.color = o.color; c.picked = true; } if (o.size) c.size = o.size; },
      chosen: function (t) { return chosen[t]; },
      tab: function (n, page) { tab = n; pg = page || 0; redraw(); },
      apply: apply,
      clear: function () { var op = { op: 'clear', tab: tab, by: by }; if (pg) op.pg = pg; if (me) op.who = me; if (own) op.own = true; apply(op); emit(op); },
      /** Several learners in the lesson: this learner's eraser and Clear take only their own strokes. */
      own: function (on) { own = !!on; },
      /** This page's peer id (a learner's: their strokes are theirs), and their own first pen colour unless chosen. */
      me: function (id) { if (me === id) return; me = id; if (by === 'learner' && !chosen.pen.picked) chosen.pen.color = colourFor(id); },
      reset: function () { strokes = []; byId = {}; redraw(); },
      redraw: redraw,
      strokes: function () { return strokes; },
    };
  }

  /* The colours for the pen, the colours and sizes for the highlighter: a small bar over the stage's foot, shown while
     one of them is the tool (over the stage, so choosing a tool never changes the stage's size). */
  SparkInk.bar = function (el, ink) {
    function swatches(tool, list) {
      var g = document.createElement('span'); g.className = 'swatches'; g.dataset.for = tool;
      list.forEach(function (c) {
        var b = document.createElement('button');
        b.type = 'button'; b.className = 'swatch'; b.dataset.color = c[0]; b.style.setProperty('--c', c[0]);
        b.title = c[1]; b.setAttribute('aria-label', (tool === 'pen' ? 'Pen: ' : 'Highlighter: ') + c[1]);
        b.onclick = function () { ink.style({ tool: tool, color: c[0] }); mark(); };
        g.appendChild(b);
      });
      return g;
    }
    var sizes = document.createElement('span'); sizes.className = 'sizes'; sizes.dataset.for = 'highlight';
    SIZES.forEach(function (s) {
      var b = document.createElement('button');
      b.type = 'button'; b.className = 'size'; b.dataset.size = s[0]; b.title = s[2]; b.setAttribute('aria-label', 'Highlighter: ' + s[2]);
      var i = document.createElement('i'); i.style.height = Math.round(4 + s[1] * 400) + 'px'; b.appendChild(i);
      b.onclick = function () { ink.style({ tool: 'highlight', size: s[0] }); mark(); };
      sizes.appendChild(b);
    });
    el.classList.add('palette');
    el.setAttribute('role', 'group');
    el.append(swatches('pen', PEN), swatches('highlight', MARK), sizes);
    var shown = null;
    function mark() {
      el.querySelectorAll('[data-for]').forEach(function (g) { g.hidden = g.dataset.for !== shown; });
      if (!shown) return;
      var c = ink.chosen(shown);
      el.querySelectorAll('.swatch').forEach(function (b) { b.classList.toggle('on', b.dataset.color === c.color); b.setAttribute('aria-pressed', String(b.dataset.color === c.color)); });
      el.querySelectorAll('.size').forEach(function (b) { b.firstChild.style.background = c.color; b.classList.toggle('on', b.dataset.size === c.size); b.setAttribute('aria-pressed', String(b.dataset.size === c.size)); });
    }
    return {
      show: function (t) { shown = t === 'pen' || t === 'highlight' ? t : null; el.hidden = !shown; el.setAttribute('aria-label', shown === 'pen' ? 'Pen colour' : 'Highlighter colour and size'); mark(); },
    };
  };
  SparkInk.PEN = PEN; SparkInk.MARK = MARK; SparkInk.SIZES = SIZES; SparkInk.colourFor = colourFor;
  window.SparkInk = SparkInk;
})();
