/* Inside a tab (§5). The engine puts this, after rrweb, at the top of every tab page it serves,
 * so it runs before the page's own scripts. The tab is served from another origin than the trainer's page (localhost
 * against 127.0.0.1), so a page from anywhere cannot reach the engine's token: everything goes through postMessage.
 *
 * It: records the page with rrweb and passes the events up; defines window.sparkRoom (the activity contract); passes
 * up what the page says aloud or plays, for the learner's own speakers; applies the learner's pointer and keys while
 * they have control; and, at the end, reads the form fields as they stand (the final state of any page).
 *
 * A web page tab is a page from the internet in a webview of Spark's call window: there this runs in
 * the webview's preload world (shell/web-preload.cjs), out of the site's reach, and talks through its bridge instead
 * of postMessage. What a person types there that is private (passwords, card numbers, codes, addresses, email, phone)
 * reaches the learner as dots, and the pack never has it.
 */
(function () {
  'use strict';
  var bridge = window.__sparkWebBridge || null; // a web page tab (shell/web-preload.cjs): {up(m), on(fn)}
  if (window.sparkRoom || (window.parent === window && !bridge)) return;
  var PEER_POINTER = 77; // the pointerId of the learner's pointer, never a real one
  var tabN = bridge ? 0 : Number((location.pathname.match(/\/t\/[^/]+\/(\d+)\/page\.html$/) || [])[1] || 0); // a web tab's: the call window knows it
  var parentOrigin = (function () { try { return new URL(document.referrer).origin; } catch (e) { return '*'; } })();
  // the trainer's page is the engine on 127.0.0.1; this tab is the same engine as "localhost"
  if (parentOrigin === '*' || parentOrigin === 'null') parentOrigin = location.origin.replace('//localhost', '//127.0.0.1');
  function up(k, data) {
    var m = Object.assign({ spark: 'tab', tab: tabN, k: k }, data || {});
    try { if (bridge) bridge.up(m); else window.parent.postMessage(m, parentOrigin); } catch (e) {}
  }
  /* private: what must not reach the learner from a web page. A field that is a password, a card, a code, an address,
     an email, a phone number (by its type, its autocomplete, or its name) */
  var PRIVATE_AC = /(password|one-time-code|cc-|email|tel|street|address|postal|bday|username|nickname|organization|^name$|given-name|family-name)/i;
  var PRIVATE_NAME = /(pass|pwd|card|cvv|cvc|ccv|iban|bic|sort.?code|account|ssn|passport|secret|token|otp|pin|code|e-?mail|phone|mobile|tel|address|postcode|zip|birth|dob|login|user)/i;
  function isPrivate(el) {
    if (!el || !el.tagName) return false;
    var type = (el.getAttribute('type') || '').toLowerCase();
    if (/^(password|email|tel)$/.test(type)) return true;
    var ac = el.getAttribute('autocomplete') || '';
    if (ac && PRIVATE_AC.test(ac)) return true;
    return PRIVATE_NAME.test((el.getAttribute('name') || '') + ' ' + (el.id || '') + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('placeholder') || ''));
  }

  /* ---------- the activity contract ---------- */
  var lastState = null;
  function plain(x) { try { return JSON.parse(JSON.stringify(x)); } catch (e) { return String(x); } }
  window.sparkRoom = {
    version: 1,
    inRoom: true,
    /** The activity's state as it stands now (what it would need to show the same screen again). The last one is kept. */
    state: function (obj) { lastState = plain(obj); up('state', { s: lastState }); },
    /** A line for the lesson's timeline: "Started the role play", "Asked for the answer". */
    note: function (text) { up('note', { text: String(text).slice(0, 2000) }); },
    /** One answer checked: {id, prompt?, given, expected?, ok, attempt?, explain?}. */
    result: function (r) { up('result', { r: plain(r) }); },
  };

  /* ---------- rrweb ---------- */
  var buf = [], flushAt = 0, stop = null;
  // A hidden tab's canvases are not sampled: an animation behind another tab cost 260 KB a minute for nothing.
  // rrweb's sampler asks canvas.closest(blockSelector) on every frame, while a snapshot only asks matches(). So while
  // this tab is hidden a canvas answers the first with itself (blocked) and the second, as ever, with false: a
  // snapshot taken then keeps the canvas whole. The selector is this page's alone; nothing else ever asks it.
  var shown = true, PAUSED = 'canvas[data-spark-paused-' + Math.random().toString(36).slice(2) + ']';
  var closest0 = Element.prototype.closest;
  Object.defineProperty(HTMLCanvasElement.prototype, 'closest', {
    configurable: true, writable: true,
    value: function (sel) { return sel === PAUSED ? (shown ? null : this) : closest0.call(this, sel); },
  });
  function flush() { flushAt = 0; if (buf.length) { up('events', { e: buf }); buf = []; } }
  var waited = false;
  function start() {
    if (!window.rrweb || stop) return;
    // A tab loaded before its frame is laid out has no viewport yet: a recording begun then says 0×0, and a replay
    // that seeks past a later snapshot keeps that size (an empty page). Wait for a size (two seconds at most).
    if (!innerWidth && !innerHeight && !waited) {
      waited = true;
      var go = function () { removeEventListener('resize', go); clearTimeout(t); start(); }, t = setTimeout(go, 2000);
      addEventListener('resize', go);
      return;
    }
    stop = rrweb.record({
      emit: function (e) { buf.push(e); if (!flushAt) flushAt = setTimeout(flush, 16); },
      recordCanvas: true,
      blockSelector: PAUSED,
      sampling: { canvas: 4, input: 'all', mousemove: 50, scroll: 100 },
      // a page Spark made from a picture or a PDF (meta spark-tab) has its pictures inside it already: drawn again,
      // each would go to the learner twice, the second as a PNG several times the JPEG's size
      inlineImages: !bridge && !document.querySelector('meta[name="spark-tab"]'),
      collectFonts: true,
      // a web page: every field passes through maskInputFn, which keeps what is not private (a search, an answer)
      maskInputOptions: bridge ? { password: true, text: true, email: true, tel: true, search: true, number: true, url: true, textarea: true } : { password: true },
      maskInputFn: bridge ? function (text, el) { return isPrivate(el) ? '•'.repeat(Math.min(String(text).length, 12)) : text; } : undefined,
    });
    up('hello', { title: document.title, w: innerWidth, h: innerHeight, url: bridge ? location.href : undefined });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();

  /* ---------- which page of a PDF is shown: the ink is the page's, not the tab's ---------- */
  addEventListener('spark-view', function (e) { if (e.detail && e.detail.pg > 0) up('view', { pg: Math.floor(e.detail.pg) }); });

  /* ---------- what the page says or plays: the learner hears it from their own speakers ---------- */
  if (window.speechSynthesis) {
    var speak = speechSynthesis.speak.bind(speechSynthesis), cancel = speechSynthesis.cancel.bind(speechSynthesis);
    speechSynthesis.speak = function (u) {
      up('sound', { say: { text: u.text, lang: u.lang, rate: u.rate, pitch: u.pitch, voice: u.voice ? u.voice.name : null } });
      return speak(u);
    };
    speechSynthesis.cancel = function () { up('sound', { cancel: true }); return cancel(); };
  }
  var mPlay = HTMLMediaElement.prototype.play, mPause = HTMLMediaElement.prototype.pause;
  HTMLMediaElement.prototype.play = function () {
    // an element in the page is mirrored with the page (rrweb replays play and pause); one made in code is not
    if (!this.isConnected) up('sound', { src: absolute(this.currentSrc || this.src), rate: this.playbackRate });
    return mPlay.apply(this, arguments);
  };
  HTMLMediaElement.prototype.pause = function () { if (!this.isConnected) up('sound', { cancel: true }); return mPause.apply(this, arguments); };
  function absolute(u) { try { return new URL(u, location.href).href; } catch (e) { return u; } }
  if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
    var gum = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = function (c) { up('mic', { audio: !!(c && c.audio), video: !!(c && c.video) }); return gum(c); };
  }

  /* ---------- the learner's hands, while they have control ---------- */
  var captured = null, downEl = null, over = null, held = null;
  // The learner's focus. Chrome refuses focus() in a cross-origin frame that has no user gesture of its own (it would
  // steal focus), and the learner's events are not gestures here: so the field they clicked is held here, and keys go
  // to it whether the browser gave it the focus or not.
  function focused() { return held && held.isConnected ? held : document.activeElement || document.body; }
  function hold(el) {
    if (el === held) return;
    if (held && held.isConnected) { held.dispatchEvent(new FocusEvent('blur')); held.dispatchEvent(new FocusEvent('focusout', { bubbles: true })); }
    held = el;
    if (el) { try { el.focus({ preventScroll: true }); } catch (x) {} if (document.activeElement !== el) { el.dispatchEvent(new FocusEvent('focus')); el.dispatchEvent(new FocusEvent('focusin', { bubbles: true })); } }
  }
  var setCap = Element.prototype.setPointerCapture, relCap = Element.prototype.releasePointerCapture, hasCap = Element.prototype.hasPointerCapture;
  Element.prototype.setPointerCapture = function (id) { if (id === PEER_POINTER) { captured = this; return; } return setCap.call(this, id); };
  Element.prototype.releasePointerCapture = function (id) { if (id === PEER_POINTER) { if (captured === this) captured = null; return; } return relCap.call(this, id); };
  Element.prototype.hasPointerCapture = function (id) { return id === PEER_POINTER ? captured === this : hasCap.call(this, id); };

  function at(x, y) { return document.elementFromPoint(x, y) || document.body; }
  function mouseInit(ev, extra) {
    return Object.assign({ bubbles: true, cancelable: true, composed: true, view: window, clientX: ev.x, clientY: ev.y, screenX: ev.x, screenY: ev.y,
      button: ev.button || 0, buttons: ev.buttons || 0, ctrlKey: !!ev.ctrl, shiftKey: !!ev.shift, altKey: !!ev.alt, metaKey: !!ev.meta }, extra || {});
  }
  function pointer(type, el, ev) {
    el.dispatchEvent(new PointerEvent(type, mouseInit(ev, { pointerId: PEER_POINTER, pointerType: 'mouse', isPrimary: true, width: 1, height: 1, pressure: ev.buttons ? 0.5 : 0 })));
  }
  function mouse(type, el, ev) { return el.dispatchEvent(new MouseEvent(type, mouseInit(ev))); }
  function focusable(el) {
    for (var n = el; n && n !== document.body; n = n.parentElement) {
      if (n.matches && n.matches('input, textarea, select, button, a[href], [contenteditable=""], [contenteditable="true"], [tabindex]')) return n;
    }
    return null;
  }
  function common(a, b) { for (var n = a; n; n = n.parentElement) if (n.contains(b)) return n; return document.body; }
  function editable(el) {
    if (!el) return null;
    if (el.isContentEditable) return 'rich';
    if (el.tagName === 'TEXTAREA') return 'text';
    if (el.tagName === 'INPUT' && /^(text|search|email|url|tel|number|password|)$/i.test(el.type || '')) return 'text';
    return null;
  }
  function setValue(el, v) { // the way a page that watches .value sees it: through the prototype's setter
    var proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, v);
  }
  function insert(el, text, inputType) {
    var kind = editable(el);
    if (!kind) return;
    if (!el.dispatchEvent(new InputEvent('beforeinput', { bubbles: true, cancelable: true, inputType: inputType, data: text }))) return;
    if (kind === 'rich') { document.execCommand(inputType === 'deleteContentBackward' ? 'delete' : 'insertText', false, text); return; }
    var v = el.value, s, e;
    try { s = el.selectionStart; e = el.selectionEnd; } catch (x) { s = e = null; }
    if (s == null) { s = e = v.length; } // type=number and email have no selection
    if (inputType === 'deleteContentBackward') { if (s === e && s > 0) s -= 1; text = ''; }
    else if (inputType === 'deleteContentForward') { if (s === e && e < v.length) e += 1; text = ''; }
    setValue(el, v.slice(0, s) + text + v.slice(e));
    try { el.setSelectionRange(s + text.length, s + text.length); } catch (x) {}
    el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: inputType, data: text || null }));
  }
  function key(type, ev) {
    var el = focused();
    return el.dispatchEvent(new KeyboardEvent(type, { bubbles: true, cancelable: true, composed: true, key: ev.key, code: ev.code || '',
      ctrlKey: !!ev.ctrl, shiftKey: !!ev.shift, altKey: !!ev.alt, metaKey: !!ev.meta }));
  }
  function nextFocus(back) {
    var all = Array.prototype.filter.call(document.querySelectorAll('input, textarea, select, button, a[href], [tabindex]:not([tabindex="-1"])'),
      function (n) { return !n.disabled && n.offsetParent !== null; });
    var i = all.indexOf(focused());
    var n = all[(i + (back ? -1 : 1) + all.length) % all.length];
    if (n) hold(n);
  }
  function scrollable(el, dx, dy) {
    for (var n = el; n && n !== document.documentElement; n = n.parentElement) {
      var cs = getComputedStyle(n);
      if (dy && /(auto|scroll)/.test(cs.overflowY) && n.scrollHeight > n.clientHeight) return n;
      if (dx && /(auto|scroll)/.test(cs.overflowX) && n.scrollWidth > n.clientWidth) return n;
    }
    return null;
  }
  function apply(ev) {
    var el;
    switch (ev.type) {
      case 'down':
        el = at(ev.x, ev.y); downEl = el;
        pointer('pointerdown', el, Object.assign({}, ev, { buttons: 1 }));
        mouse('mousedown', el, Object.assign({}, ev, { buttons: 1 }));
        hold(focusable(el));
        if (!held && document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
        break;
      case 'move':
        el = captured || at(ev.x, ev.y);
        if (el !== over) { if (over) mouse('mouseout', over, ev); mouse('mouseover', el, ev); over = el; }
        pointer('pointermove', el, ev); mouse('mousemove', el, ev);
        break;
      case 'up':
        el = captured || at(ev.x, ev.y);
        pointer('pointerup', el, ev); mouse('mouseup', el, ev);
        captured = null;
        var target = downEl ? common(downEl, at(ev.x, ev.y)) : el;
        downEl = null;
        if (target.tagName === 'SELECT') break; // its list is the learner's own: see 'choose'
        mouse('click', target, ev);
        break;
      case 'wheel':
        el = at(ev.x, ev.y);
        if (el.dispatchEvent(new WheelEvent('wheel', mouseInit(ev, { deltaX: ev.dx || 0, deltaY: ev.dy || 0, deltaMode: 0 })))) {
          var s = scrollable(el, ev.dx, ev.dy);
          if (s) s.scrollBy(ev.dx || 0, ev.dy || 0); else window.scrollBy(ev.dx || 0, ev.dy || 0);
        }
        break;
      case 'key': // a key that is not a character: Enter, Backspace, arrows, Tab, Escape
        if (!key('keydown', ev)) { key('keyup', ev); break; }
        var a = focused();
        if (ev.key === 'Backspace') insert(a, '', 'deleteContentBackward');
        else if (ev.key === 'Delete') insert(a, '', 'deleteContentForward');
        else if (ev.key === 'Enter' && a && (a.tagName === 'TEXTAREA' || a.isContentEditable)) insert(a, '\n', 'insertLineBreak');
        else if (ev.key === 'Enter' && a && (a.tagName === 'BUTTON' || a.tagName === 'A')) a.click();
        else if (ev.key === 'Enter' && a && a.form && a.tagName === 'INPUT') { try { a.form.requestSubmit(); } catch (x) {} }
        else if (ev.key === 'Tab') nextFocus(ev.shift);
        else if (ev.key === ' ' && a && (a.tagName === 'BUTTON' || (a.tagName === 'INPUT' && /checkbox|radio/.test(a.type)))) a.click();
        else if ((ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') && editable(a) === 'text') {
          try { var p = Math.max(0, Math.min(a.value.length, a.selectionStart + (ev.key === 'ArrowLeft' ? -1 : 1))); a.setSelectionRange(p, p); } catch (x) {}
        }
        key('keyup', ev);
        break;
      case 'choose': // an option picked in the learner's own list (a <select> never opens for a made-up click)
        el = at(ev.x, ev.y);
        while (el && el.tagName !== 'SELECT') el = el.parentElement;
        if (!el || el.disabled || !(ev.index >= 0 && ev.index < el.options.length) || el.options[ev.index].disabled) break;
        hold(el);
        if (el.selectedIndex !== ev.index) {
          el.selectedIndex = ev.index;
          el.dispatchEvent(new Event('input', { bubbles: true }));
          el.dispatchEvent(new Event('change', { bubbles: true }));
        }
        break;
      case 'text': // characters, as the learner's keyboard (or phone) gave them
        for (var i = 0; i < ev.text.length; i++) {
          var ch = ev.text[i], k = { key: ch, shift: ch !== ch.toLowerCase() };
          if (key('keydown', k)) { key('keypress', k); insert(focused(), ch, 'insertText'); }
          key('keyup', k);
        }
        break;
    }
  }

  /* ---------- the final state of any page: its fields as they stand ---------- */
  function path(el) {
    if (el.id) return '#' + CSS.escape(el.id);
    var parts = [];
    for (var n = el; n && n.nodeType === 1 && n !== document.documentElement; n = n.parentElement) {
      var i = 1, s = n;
      while ((s = s.previousElementSibling)) if (s.tagName === n.tagName) i++;
      parts.unshift(n.tagName.toLowerCase() + ':nth-of-type(' + i + ')');
      if (n.id) { parts[0] = '#' + CSS.escape(n.id); break; }
    }
    return parts.join(' > ');
  }
  function fields() {
    var out = [];
    document.querySelectorAll('input, textarea, select, [contenteditable="true"], [contenteditable=""]').forEach(function (el) {
      if (el.type === 'password' || el.type === 'hidden' || (bridge && isPrivate(el))) return;
      var label = el.getAttribute('aria-label') || el.placeholder || el.name || (el.labels && el.labels[0] && el.labels[0].textContent.trim()) || '';
      var f = { at: path(el), tag: el.tagName.toLowerCase(), type: el.type || null, label: label.slice(0, 200) };
      if (el.isContentEditable) f.value = el.innerText.slice(0, 5000);
      else if (el.type === 'checkbox' || el.type === 'radio') f.checked = el.checked, f.value = el.value;
      else f.value = String(el.value).slice(0, 5000);
      out.push(f);
    });
    return out;
  }

  function fromRoom(m) {
    if (!m || m.spark !== 'room') return;
    if (m.k === 'snapshot' && stop) { rrweb.record.takeFullSnapshot(true); flush(); }
    else if (m.k === 'input') apply(m.ev);
    else if (m.k === 'shown') shown = !!m.on; // the trainer is on this tab, or another
    else if (m.k === 'collect') up('final', { fields: fields(), state: lastState, title: document.title, url: bridge ? location.href : location.pathname });
  }
  if (bridge) bridge.on(fromRoom);
  else window.addEventListener('message', function (e) {
    if (e.source !== window.parent || e.origin !== parentOrigin) return;
    fromRoom(e.data || {});
  });
})();
