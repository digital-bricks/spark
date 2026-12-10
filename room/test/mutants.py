"""The tests armed (verification.md): each mutant breaks one promise of the lesson room; the tests must go red. Each
file is put back after its run. From the repository: python3 room/test/mutants.py"""
import os, subprocess, sys, tempfile
from pathlib import Path
PY = [sys.executable, "-m", "unittest", "engine.tests.test_rooms"]
PLANS = [sys.executable, "-m", "unittest", "engine.tests.test_plans"]
MEET = [sys.executable, "-m", "unittest", "engine.tests.test_meetings"]
MCP = ["npm", "--prefix", "mcp", "test"]
NODE = ["node", "--test", *sorted(str(p) for p in Path("room/test").glob("*.test.mjs"))]  # a folder alone is not found by Node 22: every run would fail, every mutant look killed
CF = [sys.executable, "-m", "unittest", "room/test/test_cf_connect.py"]
TRY = [sys.executable, "-m", "unittest", "room/test/test_try.py"]
# The lesson inside a Spark call, driven from Spark's own window: needs the calls relay on this Mac first
# (cd calls && npx wrangler@4 dev --port 47930). Run these alone: python3 room/test/mutants.py lesson
SHELL = ["node", "calls/drive-shell.mjs", os.path.join(tempfile.gettempdir(), "spark-mutant-shell")]
SHELL_PHONE = ["node", "calls/drive-shell.mjs", "--phone", os.path.join(tempfile.gettempdir(), "spark-mutant-shell-phone")]
SHELL_RECONNECT = ["node", "calls/drive-shell.mjs", "--reconnect", os.path.join(tempfile.gettempdir(), "spark-mutant-shell-reconnect")]
# The shared pack on the calls relay, without Spark: wrangler dev reloads a changed file first
PACK_RELAY = ["sh", "-c", "sleep 8 && node room/test/pack-relay.mjs"]
# A group call of four: Spark and three guests. A change to the relay: wrangler dev reloads it first
GROUP = ["sh", "-c", "sleep 8 && node calls/drive-group.mjs " + os.path.join(tempfile.gettempdir(), "spark-mutant-group")]
# Calls of up to 20 through the SFU and the lesson of a class: the SFU's
# stand-in and a relay told of it (node calls/sfu-standin.mjs; wrangler dev on 47930 with the stand-in's vars: the head of
# calls/drive-sfu.mjs). python3 room/test/mutants.py sfu class. The group mutants then want a relay without the SFU's
# vars (CALLS_URL=http://127.0.0.1:47932), where a call stays on the mesh at four.
SFU = ["sh", "-c", "sleep 8 && node calls/drive-sfu.mjs"]
SFU_QUICK = ["sh", "-c", "sleep 8 && node calls/drive-sfu.mjs --quick"]
CLASS = ["sh", "-c", "sleep 8 && node calls/drive-class.mjs " + os.path.join(tempfile.gettempdir(), "spark-mutant-class")]
# Webinars: the relay's drive (an audience of 100 against the SFU's stand-in, as the sfu mutants),
# Spark's (its window, the recording, the pack) and the engine's tests. python3 room/test/mutants.py webinar
WEB = ["sh", "-c", "sleep 8 && node calls/drive-webinar.mjs"]
WEB_SHELL = ["node", "calls/drive-shell-webinar.mjs", os.path.join(tempfile.gettempdir(), "spark-mutant-webinar")]
WEB_PY = [sys.executable, "-m", "unittest", "engine.tests.test_webinars"]
# The room's own drive (two Chromes, a scratch engine and its relay): no relay to start first
DRIVE = ["node", "room/test/drive.mjs", "--pace", "0", "--idle", "1", "--samples", "5", "--out", os.path.join(tempfile.gettempdir(), "spark-mutant-drive")]  # the quick run: a mutant needs its check, not the measures
M = [
 ("tab page served to the trainer's origin", "engine/api.py", 'case ["rooms", slug, "t", key, n, "page.html"] if host == tabs:', 'case ["rooms", slug, "t", key, n, "page.html"]:', PY),
 ("trainer page served to the tabs' origin", "engine/api.py", 'case ["rooms", slug, "trainer"] if host == ours:', 'case ["rooms", slug, "trainer"]:', PY),
 ("health lines not masked in the pack", "engine/rooms.py", 'line["text"] = "…"', 'pass', PY),
 ("sensitive items kept", "engine/rooms.py", 'i.get("status") == "validated" and not i.get("sensitive")', 'i.get("status") == "validated"', PY),
 ("meetings.export used (records an export)", "engine/rooms.py", 'meetings._write_package(d, m if audio else {**m, "tracks": []}, tr, sp, tmp, tmp)', 'shutil.rmtree(tmp); meetings.export(work, mslug, tmp)', PY),
 ("assets outside the page's folder inlined", "engine/rooms.py", 'if not p.is_relative_to(base) or not p.is_file():\n            missing.append(ref)\n            return None', 'if not p.is_file():\n            missing.append(ref)\n            return None', PY),
 ("tab key not checked", "engine/rooms.py", 'if not secrets.compare_digest(key, room["tab_key"]) or not n.isdigit():', 'if not n.isdigit():', PY),
 ("replay data can close its script", "engine/rooms.py", '.replace("</", "<\\\\/")', '', PY),
 ("pack written in place (no .partial)", "engine/rooms.py", 'out = target.with_name(target.name + PARTIAL)', 'out = target', PY),
 ("room.json readable by others", "engine/rooms.py", "os.chmod", "(lambda *a: None)", PY),
 ("an older log's strokes cut to their first point", "engine/rooms.py", 'ink_tab(r.get("op") or {}) == n', '(r.get("op") or {}).get("tab") == n', PY),
 ("a learner may write the mirror", "room/relay/core.mjs", "if (TRAINER_ONLY.has(kind) && peer.role !== 'trainer') return;", "", NODE),
 ("learner input goes to everyone", "room/relay/core.mjs", "if (TO_TRAINER_ONLY.has(kind) && p.role !== 'trainer') continue;", "", NODE),
 ("a frame in clear accepted in an e2e room", "room/web/common.js", "} else if (key) throw new Error('a frame in clear in an encrypted room');", "}", NODE),
 ("the kind not bound to the seal", "room/web/common.js", "additionalData: new Uint8Array([u8[0]]) ", "additionalData: new Uint8Array([u8[0] === 65 ? 78 : u8[0]]) ", NODE),
 ("the OAuth answer's state not checked", "room/cf_connect.py", 'if q.get("state") != state:', 'if False:', CF),
 ("the PKCE challenge is the verifier itself (plain, not S256)", "room/cf_connect.py", 'b64url(hashlib.sha256(verifier.encode()).digest())', 'verifier', CF),
 ("the OAuth test may deploy over the live relay", "room/cf_connect.py", 'if name in LIVE_NAMES:', 'if False:', CF),
 ("the Durable Object migration sent on every deploy", "room/cf_connect.py", 'if not mine or mine.get("migration_tag") != "v1":', 'if True:', CF),
 ("a text module left out of the upload", "room/cf_connect.py", 'out.append((name, data, "text/plain"))', 'pass', CF),
 ("a call frame that names nobody is broadcast", "room/relay/core.mjs", "if (TO_ONE.has(kind) && (!b[1] || b[1] === peer.id || !this.peers.has(b[1]))) return;", "", NODE),
 ("a refused account list stops connect", "room/cf_connect.py", '            except Failed as e:\n                acc = None', '            except ZeroDivisionError as e:\n                acc = None', CF),
 ("try.sh reuses an engine older than the code", "room/try.py", 'if at is None or mtime <= at + 1:', 'if True:', TRY),
 ("try.sh stops an engine that is not its own", "room/try.py", 'if cwd_of(found["pid"]) == repo.resolve():', 'if True:', TRY),
 ("try.sh leaves its own old engine running", "room/try.py", 'if cwd_of(found["pid"]) == repo.resolve():', 'if False:', TRY),
 ("lesson: the guest's page shows a join form inside the call", "room/web/learner.js", "  if (embedded) { $('join').hidden = true; join(", "  if (false) { $('join').hidden = true; join(", SHELL),
 ("lesson: the guest gives up when the host's page is not there yet", "room/web/learner.js", "if (embedded && why === 'the lesson has not started yet'", "if (false && why === 'the lesson has not started yet'", DRIVE),
 ("lesson: the Worker drops binary frames that come as Blobs", "room/relay/lesson.mjs", ["    try { server.binaryType = 'arraybuffer'; } catch { /* older runtimes: ArrayBuffers already */ }\n", "      else if (e.data && typeof e.data.arrayBuffer === 'function')"], ["", "      else if (false)"], SHELL),
 ("lesson: the people are not put beside the lesson", "calls/call.html", "if (lessonOn) { layout = 'sidebar'; main = null; }", "if (false) { layout = 'sidebar'; main = null; }", SHELL),
 ("lesson: Hide lesson does not reach the guest", "calls/call.html", "if (!msg.open) return lesson.open && hideLesson();", "if (!msg.open) return;", SHELL),
 ("lesson: on a phone the call's status line covers the lesson's buttons", "calls/call.html", "		body.lesson-on #state { display: none; }\n", "", SHELL_PHONE),
 # Add a tab and the chat
 ("add: a chat line said twice is kept twice in the pack", "engine/rooms.py", 'if r["k"] == "chat" and r.get("id") not in seen:', 'if r["k"] == "chat":', PY),
 ("add: a YouTube video's moves left out of the timeline", "engine/rooms.py", '"s", "playing", "pos", "rate", "pg", "url", "on")', '"s", "playing", "rate", "pg", "url", "on")', PY),
 ("add: a YouTube link from another site taken", "engine/rooms.py", "(?:youtube\\.com|youtube-nocookie\\.com|youtu\\.be)", "(?:[^/]+)", PY),
 ("add: a film over the cap put in a page", "engine/rooms.py", 'if source != "pdf" and len(data) > MAX_FILE:', 'if False:', PY),
 ("add: the menu's items open no file dialog", "room/web/trainer.js", "$('file').accept = ACCEPT[what]; $('file').click();", "$('file').accept = ACCEPT[what];", DRIVE),
 ("add: a PDF's ink on every page", "room/web/ink.js", "strokes.forEach(function (s) { if (s.tab === tab && (s.pg || 0) === pg) draw(s); });", "strokes.forEach(function (s) { if (s.tab === tab) draw(s); });", DRIVE),
 ("add: the learner's YouTube player never told to play", "room/web/learner.js", "        ytCmd(rep, 'playVideo');\n", "", DRIVE),
 ("chat: a line shown as HTML", "calls/call.html", "	text.append(line.text.slice(last));\n", "	text.innerHTML = line.text;\n", SHELL),
 ("chat: the guest is not told of a line", "calls/call.html", "if (!mine && !chat.open) { chat.unread++; paintBadge();", "if (!mine && !chat.open) {", SHELL),
 ("chat: the lesson is not sent the chat", "calls/call.html", "	chatToLesson(line);\n	return line;", "	return line;", SHELL),
 ("chat: the recording keeps no chat", "calls/call.html", "out.chat = chat.lines.filter((l) => l.at >= from)", "out.chat = [].filter((l) => l.at >= from)", SHELL),
 ("chat: the corner picture covers the chat's box", "calls/call.html", "	body.chat-on #pip { right: 380px; }", "	body.chat-on #nothing { right: 380px; }", SHELL),
 ("chat: on a phone its Close is smaller than a finger", "calls/call.html", "		#chatSend, #chatClose { width: 44px; height: 44px; }", "		#chatSend { width: 44px; height: 44px; }", SHELL_PHONE),
 # the web page tab
 ("web: a password typed in a web page shown to the guest", "room/web/shim.js", "return isPrivate(el) ? '•'.repeat(Math.min(String(text).length, 12)) : text;", "return text;", SHELL),
 ("web: a card number (autocomplete cc-) shown to the guest", "room/web/shim.js", "(password|one-time-code|cc-|email", "(password|one-time-code|email", SHELL),
 ("web: with a pen the page still takes the pointer", "calls/call.html", "v.style.pointerEvents = web.ink ? 'none' : '';", "v.style.pointerEvents = '';", SHELL),
 ("web: the guest's lesson stays over the page's video", "calls/call.html", " && !(theirScreen.present && peerState.screenAs === 'web');", ";", SHELL),
 ("web: the site's own world sees the bridge", "shell/calls.cjs", "preload: path.join(__dirname, 'web-preload.cjs'), contextIsolation: true,", "preload: path.join(__dirname, 'web-preload.cjs'), contextIsolation: false,", SHELL),
 ("web: a page may go anywhere", "shell/calls.cjs", "			wc.on('will-navigate', guard);\n", "", SHELL),
 ("web: the address bar may open any address", "shell/calls.cjs", "if (typeof url !== 'string' || !webAllowed(url)) return { error:", "if (typeof url !== 'string') return { error:", SHELL),
 ("web: the call window's capture of the page refused", "shell/calls.cjs", "callback(ok.has(permission) || capture(permission, details))", "callback(ok.has(permission))", SHELL),
 ("web: Add a tab offers no web page (the webview asked of at load)", "calls/call.html", "const webOk = () => role === 'host' && Boolean(bridge && bridge.webVideo) && Boolean(window.customElements && customElements.get('webview'));", "const webOkAtLoad = role === 'host' && Boolean(bridge && bridge.webVideo) && Boolean(window.customElements && customElements.get('webview')); const webOk = () => webOkAtLoad;", SHELL),
 # one pack, the lesson and its call
 ("pack: the call's recording does not name its lesson", "shell/calls.cjs", "...(lesson ? { lesson: lesson.slug } : {})", "", SHELL),
 ("pack: ending the call leaves its lesson open", "calls/call.html", "	await endLesson();\n", "", SHELL),
 ("pack: a transcribed call does not write its lesson's pack again", "engine/__main__.py", "            made = repack_for_meeting(gemini.WORK, a.slug)", "            made = None", SHELL),
 ("pack: the recording found by its times, not the one the call named", "engine/rooms.py", "(_linked_meeting(work, room, t0, t1) or find_meeting(work, t0, t1))", "find_meeting(work, t0, t1)", PY),
    # calls planned with Claude
    ("plan: the shell never makes a planned call's link", "shell/calls.cjs", "	setInterval(plansTick, 2000).unref();\n", "", SHELL),
    ("plan: Lesson in a planned call opens a new lesson", "shell/calls.cjs", "		if (w.calls.planned) {", "		if (false) {", SHELL),
    ("plan: the call's host key kept in the clear", "shell/calls.cjs", "host: safeStorage.encryptString(made.room.host).toString('base64')", "host: made.room.host", SHELL),
    ("plan: the relay ignores a planned call's hours", "calls/worker.js", "const ttl = hours ? Math.min(ROOM_TTL_MAX, Math.max(3600 * 1000, hours * 3600 * 1000)) : ROOM_TTL;", "const ttl = ROOM_TTL;", SHELL),
    ("plan: the replay shows no Lesson notes", "room/web/replay.js", "if (P.analysis && P.analysis.learner) h +=", "if (false) h +=", SHELL),
    ("plan: Claude's notes drawn as HTML in the replay", "room/web/replay.js", "function linkify(s) { return esc(s).replace(", "function linkify(s) { return String(s).replace(", SHELL),
    ("plan: the trainer's notes put inside the pack", "engine/rooms.py", 'beside = target.with_name(target.name + " - for the trainer.md")', 'beside = target / "for the trainer.md"', PY),
    ("plan: the lesson so far counts no mistakes", "engine/rooms.py", '"mistakes": [a for a in answers if a.get("ok") is False][-100:],', '"mistakes": [],', PY),
    ("plan: a body a route left unread is read as the next request", "engine/api.py", 'and not getattr(self, "body_read", True):', "and False:", PLANS),
    ("plan: create_call returns before Spark made the link", "mcp/server.js", "		const p = await waitLink(made.id);", "		const p = made;", MCP),
    # a recording never lost to Spark quitting or stopping
    # the pack shared after the lesson: the relay's half (the calls relay running), the engine's, the pages'
    ("share: expiry not honoured, neither when read nor by the alarm", "room/relay/lesson.mjs",
     ["    if (pack && pack.expires <= Date.now()) { await this.dropPack(); return null; }", "    if (pack && pack.expires <= now) await this.dropPack();"], ["", ""], PACK_RELAY),
    ("share: a revoke leaves the pack on the relay", "room/relay/lesson.mjs", "      await this.dropPack();\n      await this.rearm();\n      return json(200, { revoked: true });", "      await this.rearm();\n      return json(200, { revoked: true });", PACK_RELAY),
    ("share: any key reads the pack", "room/relay/lesson.mjs", "return h === kept.trainer ? 'trainer' : h === kept.learner ? 'learner' : null;", "return h === kept.trainer ? 'trainer' : 'learner';", PACK_RELAY),
    ("share: the learner may upload or revoke", "room/relay/lesson.mjs", "    if (who !== 'trainer') return json(403, { error: 'only the trainer shares or revokes the pack' });\n", "", PACK_RELAY),
    ("share: the pack stored unsealed", "room/web/pack.js",
     ["    var ct = new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv: iv, additionalData: aad(room, gen, part) }, key, bytes));", "    return new Uint8Array(await crypto.subtle.decrypt({ name: 'AES-GCM', iv: u8.subarray(0, 12), additionalData: aad(room, gen, part) }, key, u8.subarray(12)));"],
     ["    var ct = new Uint8Array(bytes);", "    return u8.slice(12);"], PACK_RELAY),
    ("share: shared before the lesson ends", "engine/rooms.py", '    if not room["ended"]:\n        raise Refused(409, "the lesson has not ended: its pack is shared after it")\n', "", PY),
    ("share: the trainer's notes go with the pack", "engine/rooms.py", '    parts = [{"name": "data", "json": data}]', '    parts = [{"name": "data", "json": {**data, "trainer": (load(d / "analysis.json", {}) or {}).get("trainer")}}]', PY),
    ("share: the call's sound goes when not asked for", "engine/rooms.py", "    if sound:\n        # on a group call", "    if True:\n        # on a group call", PY),
    ("share: a pack written again is not shared again", "engine/rooms.py", '    write(d / "pack.json", made)\n    reshare(work, slug)\n', '    write(d / "pack.json", made)\n', PY),
    ("share: Stop sharing does not delete it on the relay", "engine/rooms.py", 'method="DELETE",', 'method="GET",', PY),
    ("share: the host is never offered to share", "calls/call.html", "\tif (role === 'host' && lesson.src && bridge && bridge.share) sharePanel();\n", "", SHELL),
    ("share: the learner's link does not open the shared pack", "room/web/learner.js", "if (res.ok && !conn) location.replace('/p/' + encodeURIComponent(roomId) + location.hash);", "if (false) location.replace('/p/');", SHELL),
    ("recover: a recording left from before stays left", "shell/main.cjs", "  calls.recover().catch((err) => say(`[calls] ${err.message}`)); // a recording left from before, into Meetings\n", "", SHELL),
    ("recover: a take taken in again makes two meetings", "engine/meetings.py", '            if half and half.get("importing") == take:', "            if False:", MEET),
    # reconnects (the drive's --reconnect)
    ("reconnect: the host is told the connection failed when the guest only left", "calls/call.html", "} else if (!peerHere && (s === 'failed' || s === 'disconnected')) {", "} else if (false) {", SHELL_RECONNECT),
    ("reconnect: a dropped lesson socket is not opened again", "room/web/common.js", "      setTimeout(function () { self.start(); }, self.wait);", "", SHELL_RECONNECT),
    # privacy, as the guest's browser sees it
    ("privacy: the call page loads a font from Google (its policy let it)", ["calls/worker.js", "calls/call.html"],
     ["style-src 'unsafe-inline';", "</head>"],
     ["style-src 'unsafe-inline' https://fonts.googleapis.com;", '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter">\n</head>'], SHELL),
    ("privacy: Spark's call window has no policy", "shell/main.cjs", "{ 'Content-Type': 'text/html; charset=utf-8', 'Content-Security-Policy': CALL_CSP }", "{ 'Content-Type': 'text/html; charset=utf-8' }", SHELL),
    ("privacy: the lobby does not say the call may be recorded", "calls/call.html", '<p class="note"><b>The host may record this call</b> to transcribe it. If they do, this page says so for as long as the recording lasts.</p>', "", SHELL),
    ("privacy: the guest is not shown that the host records", "calls/call.html", "$('recBanner').hidden = !msg.on;", "$('recBanner').hidden = true;", SHELL),
    ("privacy: the lesson's frames go in clear", "room/web/common.js", "    if (key) {\n      var iv = crypto.getRandomValues(new Uint8Array(12));", "    if (false) {\n      var iv = crypto.getRandomValues(new Uint8Array(12));", SHELL),
    # the receiver refuses a frame in clear, so the one above breaks the mirror; this one lets it through, so only the
    # drive's look at the wire can catch it
    # the menus stay on screen (a live call 2026-12-08: "+ Add a tab" ran off the lesson tile's left edge)
    ("menu: Add a tab anchored at its right again, nothing keeping it inside", ["room/web/room.css", "room/web/trainer.js"],
     ["top: calc(100% + 6px); left: 0; right: auto;", "    else placeMenu();\n"],
     ["top: calc(100% + 6px); right: 0;", ""], SHELL),
    ("menu: Add a tab anchored at its right again", "room/web/room.css", "top: calc(100% + 6px); left: 0; right: auto;", "top: calc(100% + 6px); right: 0;", SHELL),
    # the first real test, 2026-12-08: the learner's tabs, the phone's header, the trainer's view
    ("tabs: opening another tab needs control again (the old gate)", "room/web/learner.js", "  function pick(n, e) {\n", "  function pick(n, e) {\n    if (!hasControl) return refused(e);\n", SHELL),
    ("tabs: a learner looking elsewhere is pulled to the trainer's tab", "room/web/learner.js", "    else if (theyMoved) movedTo = s.active; // not pulled away", "    else if (theyMoved) { look = s.active; follow = true; } // not pulled away", SHELL),
    ("tabs: the trainer is not told which tab the learner is on", "room/web/trainer.js", "          learners[from].look = msg.tab;\n", "", SHELL),
    ("tabs: the pack forgets what the learner looked at", "engine/rooms.py", '"nav", "video", "look",\n', '"nav", "video",\n', PY),
    ("phone: the call page runs under the status bar", "calls/call.html", "padding: env(safe-area-inset-top) env(safe-area-inset-right) 0 env(safe-area-inset-left); }", "padding: 0 env(safe-area-inset-right) 0 env(safe-area-inset-left); }", SHELL_PHONE),
    ("phone: the ink's tools always out, two rows again", "room/web/room.css", "  .learner .top .inktools { display: none;", "  .learner .top .inktools { display: flex;", SHELL_PHONE),
    ("desktop: the trainer sees the phone's tab in a phone-sized box", "room/web/trainer.js", "var k = Math.min(sw / view.w, sh / view.h, ZOOM_MAX);", "var k = Math.min(1, sw / view.w, sh / view.h);", SHELL_PHONE),
    ("desktop: the web page tab laid out at the trainer's size", "calls/call.html", "v.setZoomFactor(web.zoom);", "void 0;", SHELL_PHONE),
    ("privacy: the lesson's frames go in clear, and are taken in clear", "room/web/common.js",
     ["    if (key) {\n      var iv = crypto.getRandomValues(new Uint8Array(12));", "    } else if (key) throw new Error('a frame in clear in an encrypted room');"],
     ["    if (false) {\n      var iv = crypto.getRandomValues(new Uint8Array(12));", "    } else if (false) throw new Error('a frame in clear in an encrypted room');"], SHELL),
    # Group calls: python3 room/test/mutants.py group
    ("group: a second guest puts out the first (the kick bug: one guest a call)", "calls/worker.js", "const id = role === 'host' ? 'host' : group && GUEST_ID.test(asked) ? asked : 'guest';", "const id = role === 'host' ? 'host' : 'guest';", GROUP),
    ("group: no cap: a fifth let in", "calls/worker.js", "if (guests.size >= max - 1) return refuse(", "if (false) return refuse(", GROUP),
    ("group: signalling to everyone, not the one it names", "calls/worker.js", "const to = dest ? this.sockets(dest) : this.others(me.id);", "const to = this.others(me.id);", GROUP),
    ("group: answers not the learner's who gave them", "room/web/trainer.js", "var by = control && learners[control] ? learners[control].name || 'The learner' : 'trainer';", "var by = 'trainer';", GROUP),
    ("group: Remove's asking lost at the list's repaint each second (as it was: the button's own)", "calls/call.html",
     ["const sure = removing && removing.id === r.id && Date.now() - removing.at < 10000;", "if (!sure) { removing = { id: r.id, at: Date.now() }; return paintPeople(); }"],
     ["const sure = false;", "if (x.dataset.sure !== '1') { x.dataset.sure = '1'; x.textContent = 'Remove ' + nameOf(r) + ' from the call'; return; }"], GROUP),
    ("group: a phone's recording notice on the lesson's buttons", "calls/call.html", "	body.lesson-on #recBanner { top: auto; left: auto; right: 16px; bottom: 8px;", "	body.lesson-on #recBanner { pointer-events: auto;", GROUP),
    ("group: one ink for all, a learner's Clear takes everyone's", "room/web/ink.js", "function mayTake(op, s) { return op.by !== 'learner' || !op.own || (op.who != null && s.who === op.who); }", "function mayTake(op, s) { return true; }", GROUP),
    ("group: one learner alone may no longer erase the trainer's ink", "room/web/learner.js", "    if (ink) ink.own(Object.keys(state.names).length > 1);", "    if (ink) ink.own(true);", DRIVE),
    # Calls of up to 20: python3 room/test/mutants.py sfu
    ("sfu: the fourth person does not move the call onto the SFU", "calls/worker.js", "if (sfu && mode !== 'sfu' && this.present().size >= SFU_FROM) {", "if (false) {", SFU_QUICK),
    ("sfu: every camera pulled at its best, seen or not", "calls/call.html", "	if (!t.present || !where || where.id === 'parked' || t.fig.hidden) return null;", "	if (t.present) return 'f';", SFU_QUICK),
    ("sfu: the App Secret handed to the pages", "calls/worker.js", "sfu: sfuKeys(this.env), mode, member,", "sfu: sfuKeys(this.env), token: this.env.REALTIME_APP_TOKEN, mode, member,", SFU_QUICK),
    ("sfu: the relay takes tracks for anyone, a member of the call or not", "calls/worker.js", "const ws = key ? this.ctx.getWebSockets().find((s) => this.who(s) && same(key, this.att(s).member || '')) : null;", "const ws = this.ctx.getWebSockets().find((s) => this.who(s));", SFU_QUICK),
    # Cloudflare's own refusals, kept by the stand-in (calls/sfu-body.mjs; live 2026-12-08: {} on sessions/new refused)
    ("sfu: the relay sends {} on sessions/new (Cloudflare refuses it)", "calls/sfu-body.mjs", "return desc ? { body: JSON.stringify({ sessionDescription: desc }) } : { body: undefined };", "return { body: JSON.stringify(b) };", SFU_QUICK),
    ("sfu: a pull's priority 'asciibetical' passed on (Cloudflare sends f, whatever was asked)", "calls/sfu-body.mjs", "if (pulled && sim.preferredRid) { sim.priorityOrdering = 'none';", "if (pulled && sim.preferredRid) { sim.priorityOrdering = sim.priorityOrdering || 'none';", SFU_QUICK),
    ("sfu: a track's own error left as Cloudflare gives it (the page takes it as pulled)", "calls/sfu-body.mjs", "	if (kind !== 'tracks/new' && kind !== 'tracks/update') return text;", "	return text;", SFU_QUICK),
    ("call: the letter painted over the live camera", "calls/call.html", "	.tile .avatar { position: absolute; inset: 0; display: none;", "	.tile .avatar { position: absolute; inset: 0; display: grid;", SFU_QUICK),
    ("sfu: tracks/close sent without force (Cloudflare requires it)", "calls/sfu-body.mjs", "return { body: JSON.stringify({ tracks: mids, force: b.force === true,", "return { body: JSON.stringify({ tracks: mids,", NODE),
    # last: twenty-one people may be more than the stand-in can forward, and its page crashes (restart it after)
    ("sfu: no cap: a 21st let in", "calls/worker.js", "if (guests.size >= max - 1) return refuse(", "if (false) return refuse(", SFU),
    # The lesson of a class: python3 room/test/mutants.py class
    ("class: a learner who may not draw still draws on the trainer's page", "room/web/trainer.js", "case 'A': if (!mayInk(from)) break;", "case 'A':", CLASS),
    ("class: a learner who may not draw still has Draw", "room/web/room.css", "body.no-ink #inkBtn, body.no-ink #inkTools { display: none !important; }", "", CLASS),
    ("class: Everyone does it's answers not the learner's", "room/web/trainer.js", "var rr = plainResult(msg.r), byName = nameOf(from);", "var rr = plainResult(msg.r), byName = 'trainer';", CLASS),
    ("class: a learner's own copy may reach into their page (neither the frame nor its page sandboxed)", ["room/web/learner.js", "room/relay/lesson.mjs"],
     ["f.setAttribute('sandbox', 'allow-scripts allow-forms');", "  'sandbox allow-scripts allow-forms',\n"], ["", ""], CLASS),
    ("class: an activity's scripts do not run in a learner's own copy (written into the learner's page's policy)", "room/web/learner.js", "    f.src = '/own';\n", "    f.srcdoc = ownHtml[n];\n", CLASS),
    ("class: a learner who comes late gets no copy of their own", "room/web/trainer.js", "    Object.keys(own).forEach(function (n) { if (ownHtml[n]) conn.send('E', { tab: Number(n), html: ownHtml[n] }, p.id); });\n", "", CLASS),
    ("class: the engine refuses who may draw (and every record after it)", "engine/rooms.py", '"inkwho", "own"}', '"own"}', PY),
    ("class: get_call_live without the class view", "engine/rooms.py", '"class": class_view(answers, here(recs)),', '"class": {},', PY),
    ("class: the class view counts a learner's first answer, not their last", "engine/rooms.py", '.setdefault(item, {})[who] = "right" if a.get("ok") else "stuck"', '.setdefault(item, {}).setdefault(who, "right" if a.get("ok") else "stuck")', PY),
    ("webinar: the chat sent line by line, not batched", "calls/webinar.mjs", "if (!this.out.timer) this.out.timer = setTimeout(() => this.flush(), CHAT_EVERY);", "this.flush();", WEB),
    ("webinar: an attendee may send a camera", "calls/webinar.mjs", "if (tr && tr.location === 'local' && !me.stage) {", "if (false) {", WEB),
    ("webinar: an attendee pulls from anyone, on the stage or not", "calls/webinar.mjs", "if (tr && tr.location === 'remote' && !stage.has(tr.sessionId))", "if (false)", WEB),
    ("webinar: a fourth on the stage", "calls/webinar.mjs", "if (panel.size >= STAGE_MAX - 1) return refuse(", "if (false) return refuse(", WEB),
    ("webinar: the email kept without the consent", "calls/webinar.mjs", "\t\t\tif (body.consent !== true) return json({ error: 'the consent to keep your email for this webinar' }, 400);\n", "", WEB),
    ("webinar: the lobby does not say it is recorded", "calls/webinar.html", "return (w.record ? 'This webinar is recorded: the stage and the chat, on the host\\'s computer. ", "return (false ? '", WEB),
    ("webinar: links clickable for attendees", "calls/webinar.html", "function linksOn() { return onStage || W.settings.links; }", "function linksOn() { return true; }", WEB),
    ("webinar: the letter painted over the live camera", "calls/webinar.html", "	.tile .avatar { position: absolute; inset: 0; display: none;", "	.tile .avatar { position: absolute; inset: 0; display: grid;", WEB),
    ("webinar: a phone cuts the title to a word", "calls/webinar.html", "header h1 { font-size: 15px; line-height: 1.25; white-space: normal;", "header h1 { font-size: 15px; line-height: 1.25; white-space: nowrap;", WEB),
    ("webinar: a timed-out attendee still writes", "calls/webinar.mjs", "if (a.until && a.until > now) return ws.send(", "if (false) return ws.send(", WEB),
    ("webinar: slow mode not kept", "calls/webinar.mjs", "if (m.settings.slow && now - (a.last || 0) < m.settings.slow * 1000) return", "if (false) return", WEB),
    ("webinar: a vote counted each time it is given", "calls/webinar.mjs", "} else if (i < 0) x.voters.push(me.id);", "} else x.voters.push(me.id);", WEB),
    ("webinar: a poll's results sent with every answer", "calls/webinar.mjs", "this.resultsTimer = setTimeout(() => this.resultsNow(), wait);", "this.resultsNow();", WEB),
    ("webinar: attendees see the wrong answers others gave", "calls/webinar.mjs", "this.tell(rest, { type: 'results', poll: this.pollView(p, null, false) });", "this.tell(rest, { type: 'results', poll: this.pollView(p, null, true) });", WEB),
    ("webinar: a presented page's scripts sent to attendees", "calls/webinar.html", "var rm=c.querySelectorAll('script,iframe,object,embed,noscript');", "var rm=c.querySelectorAll('noscript');", WEB),
    ("webinar: the presented page shown where scripts may run", "calls/webinar.html", "f.title = 'The page presented'; f.setAttribute('sandbox', '');", "f.title = 'The page presented'; f.setAttribute('sandbox', 'allow-scripts');", WEB),
    ("webinar: the relay keeps the registrations after the end", "calls/webinar.mjs", "if (m.w.state === 'ended') return json({ error: 'the webinar has ended: the relay keeps no registration (Spark has them)' }, 410);", "", WEB),
    ("webinar: the App Secret handed to the pages", "calls/webinar.mjs", "member, sfu: sfuKeys(this.env),", "member, sfu: sfuKeys(this.env), token: this.env.REALTIME_APP_TOKEN,", WEB),
    ("webinar: an email kept that was not asked for", "engine/webinars.py", '**({"email": str(r["email"])[:254]} if w.get("email") and r.get("email") else {}),', '**({"email": str(r["email"])[:254]} if r.get("email") else {}),', WEB_PY),
    ("webinar: what the host took down is in the pack", "engine/webinars.py", 'if k == "chat" and e.get("mid") not in gone:', 'if k == "chat":', WEB_PY),
    ("webinar: the meeting's slug refused (no recording in the pack)", "engine/webinars.py", 'and len(rec["slug"]) <= 200 and meetings.is_slug(rec["slug"]):', 'and re.fullmatch(r"[\\w-]{1,80}", rec["slug"]):', WEB_PY),
    ("webinar: the webinar's host key kept in the clear by Spark", "shell/calls.cjs", "rid: made.id, host: safeStorage.encryptString(made.host).toString('base64')", "rid: made.id, host: made.host", WEB_SHELL),
    ("webinar: Spark's window does not record the stage", "calls/webinar.html", "if (rec || !bridge || !bridge.begin || !W.webinar.record || ended) return;", "return;", WEB_SHELL),
    ("webinar: get_webinar_live never told", "calls/webinar.html", "if (bridge && role === 'host') setInterval(() => { if (!ended) liveTick(false); }, 2000);", "", WEB_SHELL),
    ("group: control to the first learner only, no menu", "room/web/trainer.js", "if (Object.keys(learners).length > 1) { e.stopPropagation(); return controlMenu(", "if (false) { e.stopPropagation(); return controlMenu(", GROUP),
]
only = sys.argv[1:]  # words: only the mutants whose name has one of them (the lesson's need the calls relay running)
M = [m for m in M if not only or any(w in m[0] for w in only)]
if not only:
    M = [m for m in M if m[4] not in (SHELL, SHELL_PHONE, SHELL_RECONNECT, PACK_RELAY, GROUP, SFU, SFU_QUICK, CLASS, WEB, WEB_SHELL)]
bad = 0
for name, f, old, new, cmd in M:
    # f a file, old/new a change or a list of changes to it, made together; or f a list of files, one change each
    if isinstance(f, list):
        changes = list(zip(f, old, new))
    else:
        olds, news = (old, new) if isinstance(old, list) else ([old], [new])
        changes = [(f, o, n) for o, n in zip(olds, news)]
    kept = {}  # each file as it was, and its times
    for cf, _, _ in changes:
        if cf not in kept:
            kept[cf] = (Path(cf).read_text(), Path(cf).stat())
    if any(kept[cf][0].count(o) < 1 for cf, o, _ in changes):
        print(f"?? {name}: not found in {f}"); bad += 1; continue
    outs = {cf: src for cf, (src, _) in kept.items()}
    for cf, o, n in changes: outs[cf] = outs[cf].replace(o, n, 1)
    for cf, out in outs.items(): Path(cf).write_text(out)
    try:
        # its own process group: on a time-out the drive under `sh -c` goes too, not only the shell
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            out, err = proc.communicate(timeout=1500 if cmd in (SHELL_RECONNECT, SFU) else 600)
            r = subprocess.CompletedProcess(cmd, proc.returncode, out, err)
        except subprocess.TimeoutExpired:  # a check left waiting for what never came: caught, not passed
            os.killpg(proc.pid, 9)
            proc.communicate()
            r = subprocess.CompletedProcess(cmd, 124)
            subprocess.run(["pkill", "-f", "remote-debugging-port=" + os.environ.get("SPARK_CDP_PORT", "9334" if cmd in (GROUP, CLASS) else "9335" if cmd == WEB_SHELL else "9333")])  # the drive's Spark, left behind by its node
    finally:
        for cf, (src, st) in kept.items():
            Path(cf).write_text(src)
            os.utime(cf, ns=(st.st_atime_ns, st.st_mtime_ns))  # as it was: a mutant run must not make a running engine look older than the code (room/try.py)
    red = r.returncode != 0
    # a drive that never got to its checks (playwright not found, Spark not started) kills nothing: it must have
    # failed one of them (a FAIL line), or waited for what never came (2026-12-07: four "kills" were a missing module)
    crashed = red and cmd in (SHELL, SHELL_PHONE, SHELL_RECONNECT, GROUP, SFU, SFU_QUICK, CLASS, WEB, WEB_SHELL) and r.returncode != 124 and "FAIL " not in (r.stdout or "")
    if crashed:
        print("CRASH", name, "| " + " / ".join((r.stderr or r.stdout or "").strip().splitlines()[-2:])[:300], flush=True)
        bad += 1
        continue
    failed = [l[5:].strip()[:140] for l in (r.stdout or "").splitlines() if l.startswith("FAIL ")][:2]  # what it broke, to see the kill is the right one
    print(("RED  " if red else "GREEN"), name, "(timed out)" if r.returncode == 124 else "", ("| " + " / ".join(failed)) if failed else "", flush=True)
    bad += not red
print("all mutants killed" if not bad else f"{bad} mutant(s) survived")
