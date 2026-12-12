"""rooms: a room and its keys, a tab's page with what it loads put inside it, the log, the pack (each tab, the
answers, the ink, the notes, the replay), the call's transcript lined up when Meetings recorded it (health masked,
only validated items), the origins the engine serves each part to, the clean-up. No learner's data: all invented."""

import http.client
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from datetime import datetime
from pathlib import Path

from engine import meetings, rooms
from engine.api import Engine
from engine.tests import test_meetings  # its hand-made call (imported as a module: its tests are not run again here)

RELAY = {"http": "http://127.0.0.1:1", "ws": "ws://127.0.0.1:1", "local": True, "lan": False}
LAN = {"http": "http://192.168.1.20:1", "ws": "ws://192.168.1.20:1", "local": True, "lan": True}
HAVE_RRWEB = (rooms.RRWEB / "rrweb.umd.min.cjs").exists()


def scratch_export(case, work: Path) -> None:
    """Packs into the test's own folder, never the trainer's."""
    old = os.environ.get("SPARK_EXPORT")
    os.environ["SPARK_EXPORT"] = str(work / "export")
    case.addCleanup(lambda: os.environ.pop("SPARK_EXPORT", None) if old is None else os.environ.update(SPARK_EXPORT=old))


def minimal_pdf(pages: int) -> bytes:
    """A PDF of `pages` pages, each saying its number: made here, byte offsets and all."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [" + " ".join(f"{3 + 2 * i} 0 R" for i in range(pages)) + f"] /Count {pages} >>"]
    for i in range(pages):
        stream = f"BT /F1 48 Tf 72 700 Td (Page {i + 1}) Tj ET"
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {4 + 2 * i} 0 R "
                    f"/Resources << /Font << /F1 {3 + 2 * pages} 0 R >> >> >>")
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out, offsets = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def ev(t, kind=3, **data):
    return {"type": kind, "timestamp": t, "data": data}


class Room(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        scratch_export(self, self.work)
        self.slug = rooms.create(self.work, RELAY, "For or since?", "Sam")
        self.d = rooms.folder(self.work, self.slug)

    def tearDown(self):
        self.tmp.cleanup()

    def room(self):
        return rooms.load(self.d / "room.json")

    def test_a_room_its_keys_and_who_sees_them(self):
        r = self.room()
        self.assertEqual(stat.S_IMODE((self.d / "room.json").stat().st_mode), 0o600, "the keys: this user only")
        self.assertEqual(stat.S_IMODE(self.d.stat().st_mode), 0o700, "the log too")
        self.assertEqual([t["kind"] for t in r["tabs"]], ["notes"])
        self.assertTrue(r["e2e"])
        link = rooms.learner_link(r)
        self.assertTrue(link.startswith(f"http://127.0.0.1:1/r/{r['room']}#k={r['secret']}"), link)
        self.assertTrue(link.endswith("&e=1"))
        self.assertNotIn(r["secret"], link.split("#")[0], "the secret only in the fragment, never sent to a server")
        seen = json.dumps(rooms.detail(self.work, self.slug, 8000))
        for k in ("trainer_key", "tab_key", "pack_key"):
            self.assertNotIn(r[k], seen, f"{k} is not shown outside the trainer's page")
        self.assertIn(r["trainer_key"], json.dumps(rooms.detail(self.work, self.slug, 8000, trainer=True)))
        lan = rooms.load(rooms.folder(self.work, rooms.create(self.work, LAN, "On the Wi-Fi")) / "room.json")
        self.assertFalse(lan["e2e"], "plain http on the local network: no WebCrypto, so not end-to-end")
        self.assertFalse(rooms.learner_link(lan).endswith("&e=1"))

    def test_a_relay_elsewhere_is_https(self):
        self.assertEqual(rooms.remote_relay("https://relay.example.com/")["ws"], "wss://relay.example.com")
        # on this computer, plain http is a secure context too (wrangler dev, a drive): the frames stay sealed
        self.assertEqual(rooms.remote_relay("http://127.0.0.1:47930")["ws"], "ws://127.0.0.1:47930")
        for bad in ("http://relay.example.com", "http://192.168.1.2:8787", "http://127.0.0.1.evil.com", "https://x.com/<script>", "javascript:alert(1)"):
            with self.subTest(bad=bad), self.assertRaises(rooms.Refused):
                rooms.remote_relay(bad)

    def test_a_page_from_a_file_takes_what_it_loads_with_it(self):
        src = self.work / "activity"
        (src / "img").mkdir(parents=True)
        (src / "img" / "dot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (src / "app.js").write_text("window.x = '</script>';")
        (src / "style.css").write_text("@font-face { font-family: A; src: url('font.woff2'); } body { background: url(img/dot.png) }")
        (src / "font.woff2").write_bytes(b"wOF2")
        (self.work / "secret.txt").write_text("not yours")
        (src / "page.html").write_text(
            "<html><head><title>Words</title><link rel=stylesheet href=style.css><script src=app.js></script></head>"
            "<body><img src='img/dot.png'><img src='../secret.txt'><img src='https://example.com/a.png'>"
            "<audio src=missing.mp3></audio></body></html>")
        tab = rooms.add_tab(self.work, self.slug, path=str(src / "page.html"))
        self.assertEqual((tab["n"], tab["title"]), (2, "Words"))
        self.assertEqual(tab["missing"], ["../secret.txt", "missing.mp3"], "nothing outside the page's folder")
        html = (self.d / "tabs" / "2" / "page.html").read_text()
        self.assertIn("data:image/png;base64,", html)
        self.assertIn("url(data:font/woff2;base64,", html)
        self.assertIn("<\\/script>", html, "a script put inside the page cannot close its own tag")
        self.assertIn("https://example.com/a.png", html, "the web is left as it is")
        self.assertNotIn("not yours", html)

    def test_what_a_tab_may_not_be(self):
        for kw in ({"html": ""}, {"html": None}, {"path": "relative.html"}, {"path": str(self.work / "nope.html")}):
            with self.subTest(kw=kw), self.assertRaises(rooms.Refused) as caught:
                rooms.add_tab(self.work, self.slug, **kw)
            self.assertEqual(caught.exception.status, 400)
        with self.assertRaises(rooms.Refused) as caught:
            rooms.add_tab(self.work, self.slug, html="<p>" + "x" * rooms.MAX_PAGE)
        self.assertEqual(caught.exception.status, 413)
        with self.assertRaises(rooms.Refused):
            rooms.folder(self.work, "../elsewhere")

    def test_a_tab_from_each_kind_of_file(self):
        """Add a tab: a picture, a sound, a film or a PDF in a page of its own, marked for the shim;
        an activity as it is; anything else refused, and a file too big for a tab said plainly."""
        import base64
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
        f = lambda name, data: {"name": name, "data": base64.b64encode(data).decode()}  # noqa: E731
        pic = rooms.add_tab(self.work, self.slug, file=f("Map of the town.png", png))
        self.assertEqual((pic["title"], pic["kind"], pic["source"]), ("Map of the town", "page", "image"))
        page = (self.d / "tabs" / str(pic["n"]) / "page.html").read_text()
        self.assertIn('<meta name="spark-tab" content="image">', page)
        self.assertIn('<img src="data:image/png;base64,', page)
        song = rooms.add_tab(self.work, self.slug, title="Listen", file=f("song.m4a", b"\0" * 64))
        song_page = (self.d / "tabs" / str(song["n"]) / "page.html").read_text()
        self.assertIn('<audio controls preload="auto" src="data:audio/mp4;base64,', song_page)
        self.assertEqual(song["title"], "Listen")
        film = rooms.add_tab(self.work, self.slug, file=f("clip.mp4", b"\0" * 64))
        self.assertIn("<video controls playsinline", (self.d / "tabs" / str(film["n"]) / "page.html").read_text())
        act = rooms.add_tab(self.work, self.slug, file=f("quiz.html", b"<html><head><title>Quiz</title></head><body>q</body></html>"))
        self.assertEqual((act["title"], act.get("source")), ("Quiz", None))
        for bad, status in ((f("notes.docx", b"x"), 415), ({"name": "a.png", "data": "%%%"}, 400), ({"name": "a.png"}, 400),
                            (f("long.mp4", b"\0" * (rooms.MAX_FILE + 1)), 413)):
            with self.subTest(bad=bad.get("name")), self.assertRaises(rooms.Refused) as caught:
                rooms.add_tab(self.work, self.slug, file=bad)
            self.assertEqual(caught.exception.status, status)
        self.assertIn("Present", str(caught.exception), "a film too long for a tab: what to do instead")
        # by path too (Claude's add_room_tab)
        (self.work / "photo.jpg").write_bytes(png)
        self.assertEqual(rooms.add_tab(self.work, self.slug, path=str(self.work / "photo.jpg"))["source"], "image")
        shown = rooms.detail(self.work, self.slug, 8000, trainer=True)["tabs"]
        self.assertEqual([t.get("source") for t in shown], ["image", "audio", "video", None, "image", None], "the notes tab stays last")

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("osascript"), "a PDF's pages need macOS's PDFKit")
    def test_a_pdf_a_page_at_a_time(self):
        import base64
        pdf = minimal_pdf(3)
        tab = rooms.add_tab(self.work, self.slug, file={"name": "Reading.pdf", "data": base64.b64encode(pdf).decode()})
        self.assertEqual((tab["source"], tab["pages"], tab["title"]), ("pdf", 3, "Reading"))
        page = (self.d / "tabs" / str(tab["n"]) / "page.html").read_text()
        self.assertEqual(page.count('src="data:image/jpeg;base64,'), 3)
        self.assertIn("Page 1 of 3", page)
        self.assertIn("spark-view", page, "it says which page it shows: the ink is the page's")
        with self.assertRaises(rooms.Refused) as caught:
            rooms.add_tab(self.work, self.slug, file={"name": "broken.pdf", "data": base64.b64encode(b"not a pdf").decode()})
        self.assertEqual(caught.exception.status, 422)

    def test_a_youtube_tab(self):
        for url, want in (("https://www.youtube.com/watch?v=dQw4w9WgXcQ", ("dQw4w9WgXcQ", 0)),
                          ("youtu.be/dQw4w9WgXcQ?t=1m5s", ("dQw4w9WgXcQ", 65)),
                          ("https://m.youtube.com/watch?v=dQw4w9WgXcQ&t=42", ("dQw4w9WgXcQ", 42)),
                          ("https://www.youtube.com/shorts/dQw4w9WgXcQ", ("dQw4w9WgXcQ", 0)),
                          ("https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?start=10", ("dQw4w9WgXcQ", 10))):
            with self.subTest(url=url):
                self.assertEqual(rooms.youtube_id(url), want)
        for bad in ("https://vimeo.com/123", "https://www.youtube.com/watch?v=short", "https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ",
                    "javascript:alert(1)", ""):
            with self.subTest(bad=bad), self.assertRaises(rooms.Refused):
                rooms.youtube_id(bad)
        tab = rooms.add_tab(self.work, self.slug, title="Small talk", youtube="https://youtu.be/dQw4w9WgXcQ?t=30")
        with mock.patch.object(rooms, "youtube_title", return_value="Never Gonna Give You Up") as asked:
            self.assertEqual(rooms.add_tab(self.work, self.slug, youtube="youtu.be/dQw4w9WgXcQ")["title"], "Never Gonna Give You Up",
                             "no title given: the video's own")
        asked.assert_called_once_with("dQw4w9WgXcQ")
        with mock.patch.object(rooms, "youtube_title", return_value=""):
            self.assertEqual(rooms.add_tab(self.work, self.slug, youtube="youtu.be/dQw4w9WgXcQ")["title"], "YouTube video", "YouTube not reached")
        self.assertEqual((tab["kind"], tab["video"], tab["start"], tab["title"]), ("youtube", "dQw4w9WgXcQ", 30, "Small talk"))
        self.assertFalse((self.d / "tabs" / str(tab["n"])).exists(), "no page of its own: each side plays it from YouTube")
        shown = next(t for t in rooms.detail(self.work, self.slug, 8000, trainer=True)["tabs"] if t["n"] == tab["n"])
        self.assertEqual((shown["video"], shown["start"]), ("dQw4w9WgXcQ", 30))
        self.assertNotIn("url", shown)

    def test_a_web_page_tab(self):
        """A web page as a tab: its address only, opened and mirrored by Spark's call window."""
        for given, want in (("example.com/a?b=1", "https://example.com/a?b=1"), ("http://example.org", "http://example.org"),
                            ("https://www.bbc.co.uk/news", "https://www.bbc.co.uk/news")):
            with self.subTest(given=given):
                self.assertEqual(rooms.web_address(given), want)
        for bad in ("", "javascript:alert(1)", "file:///etc/passwd", "ftp://example.com", "https://user:pw@example.com",
                    "http://localhost:8000", "http://127.0.0.1:5173", "http://192.168.1.1", "http://10.0.0.2/admin",
                    "http://172.20.0.1", "http://[::1]/", "http://printer.local", "https://a b.com"):
            with self.subTest(bad=bad), self.assertRaises(rooms.Refused):
                rooms.web_address(bad)
        with mock.patch.dict(os.environ, {"SPARK_WEB_TAB_LOCAL": "1"}):  # the drives' own test site
            self.assertEqual(rooms.web_address("http://127.0.0.1:9/x"), "http://127.0.0.1:9/x")
        tab = rooms.add_tab(self.work, self.slug, web="www.example.com/page")
        self.assertEqual((tab["kind"], tab["site"], tab["title"]), ("web", "https://www.example.com/page", "example.com"))
        self.assertTrue((self.d / "tabs" / str(tab["n"])).is_dir())
        self.assertFalse((self.d / "tabs" / str(tab["n"]) / "page.html").exists(), "no page of its own")
        with self.assertRaises(rooms.Refused):
            rooms.tab_page(self.work, self.slug, self.room()["tab_key"], str(tab["n"]))
        shown = next(t for t in rooms.detail(self.work, self.slug, 8000, trainer=True)["tabs"] if t["n"] == tab["n"])
        self.assertEqual(shown["site"], "https://www.example.com/page")
        self.assertNotIn("url", shown)

    @unittest.skipUnless(HAVE_RRWEB, "npm install in room/ first")
    def test_a_web_page_tab_in_the_pack(self):
        t0 = 1_800_000_000_000
        self.lesson(t0)
        web = rooms.add_tab(self.work, self.slug, title="The news", web="https://example.com/")
        rooms.append_log(self.work, self.slug, [
            {"t": t0 + 400, "k": "events", "tab": web["n"], "e": [ev(t0 + 400, 4, href="https://example.com/", width=900, height=600), ev(t0 + 401, 2)]},
            {"t": t0 + 450, "k": "nav", "tab": web["n"], "url": "https://example.com/next"}])
        out = Path(rooms.end(self.work, self.slug, 8000, meeting=None)["pack"]["folder"])
        room = json.loads((out / "room.json").read_text())
        entry = next(t for t in room["tabs"] if t["n"] == web["n"])
        self.assertEqual((entry["site"], entry["events"]), ("https://example.com/", 2))
        self.assertFalse((out / entry["folder"] / "page.html").exists())
        items = json.loads((out / "timeline.json").read_text())["items"]
        self.assertIn({"at": 0.45, "kind": "nav", "tab": web["n"], "url": "https://example.com/next"}, items)

    @unittest.skipUnless(HAVE_RRWEB, "npm install in room/ first")
    def test_the_chat_and_the_videos_in_the_pack(self):
        t0 = 1_800_000_000_000
        self.lesson(t0)
        yt = rooms.add_tab(self.work, self.slug, title="Small talk", youtube="https://youtu.be/dQw4w9WgXcQ")
        rooms.append_log(self.work, self.slug, [
            {"t": t0 + 500, "k": "chat", "id": "1-1", "by": "trainer", "name": "Alex", "text": "Look: https://example.com/a", "at": t0 + 500},
            {"t": t0 + 600, "k": "chat", "id": "1-1", "by": "trainer", "name": "Alex", "text": "Look: https://example.com/a", "at": t0 + 500},
            {"t": t0 + 900, "k": "chat", "id": "2-1", "by": "learner", "name": "Sam", "text": "Thanks!", "at": t0 + 900},
            {"t": t0 + 1000, "k": "yt", "tab": yt["n"], "playing": True, "pos": 12.5, "rate": 1},
            {"t": t0 + 1100, "k": "view", "tab": 2, "pg": 2}])
        out = Path(rooms.end(self.work, self.slug, 8000, meeting=None)["pack"]["folder"])
        chat = json.loads((out / "chat.json").read_text())["lines"]
        self.assertEqual([(c["name"], c["text"], c["at"]) for c in chat], [("Alex", "Look: https://example.com/a", 0.5), ("Sam", "Thanks!", 0.9)],
                         "each line once (the call sends the lesson its chat again when the lesson's page reloads)")
        room = json.loads((out / "room.json").read_text())
        self.assertEqual((room["chat"], room["videos"]), (2, [{"n": yt["n"], "title": "Small talk", "url": "https://youtu.be/dQw4w9WgXcQ"}]))
        notes = (out / "notes.md").read_text()
        self.assertIn("## Videos\n\n- [Small talk](https://youtu.be/dQw4w9WgXcQ)", notes)
        self.assertIn("**Sam**: Thanks!", notes)
        items = json.loads((out / "timeline.json").read_text())["items"]
        self.assertIn({"at": 1.0, "kind": "yt", "tab": yt["n"], "playing": True, "pos": 12.5, "rate": 1}, items)
        self.assertIn({"at": 1.1, "kind": "view", "tab": 2, "pg": 2}, items)
        self.assertIn('"chat":[{"at":0.5', (out / "replay" / "data.js").read_text())

    def test_a_tab_page_is_served_with_the_shim_on_top_and_only_with_its_key(self):
        rooms.add_tab(self.work, self.slug, html="<!doctype html><html><head><meta charset=utf-8></head><body>hi</body></html>")
        rooms.add_tab(self.work, self.slug, html="<p>no head</p>")
        key = self.room()["tab_key"]
        page = rooms.tab_page(self.work, self.slug, key, "2").decode()
        self.assertTrue(page.startswith('<!doctype html><html><head><script src="/room/shim.js"></script><meta'), page)
        self.assertTrue(rooms.tab_page(self.work, self.slug, key, "3").decode().startswith('<script src="/room/shim.js">'))
        for k, n in (("wrong", "2"), (key, "9"), (key, "../2"), (key, "1")):
            with self.subTest(k=k, n=n), self.assertRaises(rooms.Refused) as caught:
                rooms.tab_page(self.work, self.slug, k, n)
            self.assertEqual(caught.exception.status, 404)

    def test_the_log_takes_known_records_only(self):
        rooms.add_tab(self.work, self.slug, html="<p>a</p>")
        out = rooms.append_log(self.work, self.slug, [
            {"t": 1000, "k": "events", "tab": 2, "e": [ev(1000, 4), ev(1001, 2)]},
            {"t": 1002, "k": "notes", "field": "homework", "text": "Five sentences."},
            {"t": 1003, "k": "notes", "field": "trainer_key", "text": "x"}])
        self.assertEqual(out, {"events": 2, "records": 2})
        self.assertEqual(self.room()["notes"]["homework"], "Five sentences.", "kept for a reloaded trainer page")
        self.assertNotIn("trainer_key", self.room()["notes"])
        for bad in ("not a list", [{"k": "events"}], [{"t": 1, "k": "shell"}], [{"t": 1, "k": "events", "tab": 9, "e": []}],
                    [{"t": 1, "k": "events", "tab": 2, "e": "x"}], [{"t": 1, "k": "tab"}] * 5001):
            with self.subTest(bad=str(bad)[:60]), self.assertRaises(rooms.Refused):
                rooms.append_log(self.work, self.slug, bad)

    def lesson(self, t0):
        """Two tabs: an activity that reports through window.sparkRoom, and a page that does not."""
        rooms.add_tab(self.work, self.slug, title="For or since?", html="<p>activity</p>")
        rooms.add_tab(self.work, self.slug, title="Slides", html="<p>slides</p>")
        rooms.append_log(self.work, self.slug, [
            {"t": t0, "k": "events", "tab": 2, "e": [ev(t0, 4, href="x", width=800, height=600), ev(t0 + 1, 2)]},
            {"t": t0, "k": "events", "tab": 3, "e": [ev(t0, 4, href="y", width=800, height=600), ev(t0 + 1, 2)]},
            {"t": t0 + 100, "k": "tab", "tab": 2},
            {"t": t0 + 500, "k": "control", "to": 2, "name": "Sam"},
            {"t": t0 + 700, "k": "look", "tab": 3, "name": "Sam"},
            {"t": t0 + 1500, "k": "result", "tab": 2, "r": {"id": "Q1", "type": "cloze", "given": ["since"], "expected": ["for"], "ok": False}},
            {"t": t0 + 1800, "k": "result", "tab": 2, "r": {"id": "Q1", "type": "cloze", "given": ["for"], "expected": ["for"], "ok": True}},
            {"t": t0 + 1900, "k": "state", "tab": 2, "s": {"step": 2, "of": 6}},
            {"t": t0 + 2000, "k": "ink", "op": {"op": "begin", "id": "a1", "tab": 2, "tool": "pen", "by": "trainer", "x": .1, "y": .1}},
            {"t": t0 + 2020, "k": "ink", "op": {"op": "pts", "id": "a1", "pts": [[.2, .2]]}},  # an older log: no tab
            {"t": t0 + 2050, "k": "ink", "op": {"op": "end", "id": "a1"}},
            {"t": t0 + 2100, "k": "ink", "op": {"op": "begin", "id": "b1", "tab": 3, "tool": "highlight", "by": "learner", "x": .5, "y": .5, "color": "#74c0fc", "size": "l"}},
            {"t": t0 + 2150, "k": "ink", "op": {"op": "pts", "id": "b1", "tab": 3, "pts": [[.6, .5]]}},
            {"t": t0 + 2200, "k": "ink", "op": {"op": "erase", "id": "b1", "tab": 3, "by": "trainer"}},
            {"t": t0 + 2500, "k": "notes", "field": "homework", "text": "Write 5 sentences with for and since."},
            {"t": t0 + 2600, "k": "notes", "field": "learner", "text": "Ask about since when. </script>"},
            {"t": t0 + 2700, "k": "final", "tab": 2, "fields": [{"path": "#g1", "value": "for"}], "state": {"step": 6, "of": 6}},
            {"t": t0 + 3000, "k": "end"}])

    @unittest.skipUnless(HAVE_RRWEB, "npm install in room/ first")
    def test_the_pack(self):
        t0 = 1_800_000_000_000
        self.lesson(t0)
        made = rooms.end(self.work, self.slug, 8000, meeting=None)
        out = Path(made["pack"]["folder"])
        self.assertEqual(out.parent, self.work / "export" / "Rooms")
        self.assertTrue(self.room()["ended"])
        room = json.loads((out / "room.json").read_text())
        self.assertEqual((room["format"], room["started_ms"], room["duration"], room["meeting"]), (rooms.FORMAT, t0, 3.0, None))
        act, slides = room["tabs"]
        self.assertEqual((act["folder"], act["results"], act["right"], act["contract"]), ("tabs/02-for-or-since", 2, 1, True))
        self.assertFalse(slides["contract"])
        a = out / act["folder"]
        self.assertEqual(sorted(p.name for p in a.iterdir()), ["annotations.json", "events.json", "final.json", "page.html", "results.json"])
        results = json.loads((a / "results.json").read_text())["results"]
        self.assertEqual([(r["at"], r["ok"], r["given"]) for r in results], [(1.5, False, ["since"]), (1.8, True, ["for"])])
        self.assertEqual(json.loads((a / "final.json").read_text())["state"], {"step": 6, "of": 6})
        self.assertEqual([(o["op"], o["id"]) for o in json.loads((a / "annotations.json").read_text())["ops"]],
                         [("begin", "a1"), ("pts", "a1"), ("end", "a1")], "each tab its own ink, a stroke whole")
        slides_ink = json.loads((out / slides["folder"] / "annotations.json").read_text())["ops"]
        self.assertEqual([(o["op"], o.get("color"), o.get("size")) for o in slides_ink],
                         [("begin", "#74c0fc", "l"), ("pts", None, None), ("erase", None, None)], "colour, size, the rubber")
        self.assertEqual(len(json.loads((a / "events.json").read_text())["events"]), 2)
        notes = (out / "notes.md").read_text()
        self.assertIn("## Homework\n\nWrite 5 sentences", notes)
        self.assertIn("## My notes", notes)
        kinds = [i["kind"] for i in json.loads((out / "timeline.json").read_text())["items"]]
        self.assertEqual(kinds, ["tab", "control", "look", "result", "result", "end"])
        look = [i for i in json.loads((out / "timeline.json").read_text())["items"] if i["kind"] == "look"][0]
        self.assertEqual((look["at"], look["tab"], look["name"]), (0.7, 3, "Sam"), "what the learner looked at, in the pack")
        data = (out / "replay" / "data.js").read_text()
        self.assertTrue(data.startswith("window.SPARK_PACK = "))
        self.assertNotIn("</script>", data, "the notes cannot close the replay's script")
        for f in ("replay.html", "replay/replay.js", "replay/rrweb.js", "replay/ink.js", "README.md"):
            self.assertTrue((out / f).is_file(), f)
        self.assertFalse(list(out.parent.glob("*.partial")))
        summary = rooms.pack_summary(self.work, self.slug, 8000)
        act_s = summary["tabs"][0]
        self.assertEqual([(r["id"], r["ok"], r["given"], r["expected"]) for r in act_s["results"]],
                         [("Q1", False, ["since"], ["for"]), ("Q1", True, ["for"], ["for"])])
        self.assertEqual((act_s["state"], act_s["strokes"]), ({"step": 6, "of": 6}, 1))
        self.assertIn("Write 5 sentences", summary["notes"])
        self.assertTrue(summary["view"].startswith(f"http://127.0.0.1:8000/rooms/{self.slug}/p/"))
        # written again (a meeting recorded since, say): in place, whole
        again = rooms.build_pack(self.work, self.slug, meeting=None)
        self.assertEqual(again["folder"], str(out))
        self.assertEqual(sorted(p.name for p in out.parent.iterdir()), [out.name])

    @unittest.skipUnless(HAVE_RRWEB, "npm install in room/ first")
    def test_the_lesson_so_far_for_claude(self):
        """get_call_live: the answers and the mistakes as the trainer's page saved them, the tab shown,
        who has control."""
        self.lesson(1_800_000_000_000)
        now = rooms.live(self.work, self.slug)
        self.assertEqual((now["learner"], now["right"], now["control"]), ("Sam", 1, "Sam"))
        self.assertEqual([(a["tab_title"], a["ok"], a["given"]) for a in now["answers"]],
                         [("For or since?", False, ["since"]), ("For or since?", True, ["for"])])
        self.assertEqual([a["given"] for a in now["mistakes"]], [["since"]])
        self.assertEqual(now["shown"]["title"], "For or since?")

    @unittest.skipUnless(HAVE_RRWEB, "npm install in room/ first")
    def test_a_group_lesson_each_learner_by_name(self):
        """three learners. Each answer is the learner's who had control (the trainer's own are
        "trainer"); get_call_live and the pack count each by name; each learner's own notes kept under their name;
        Claude's notes for the group and for each, in the pack under their names."""
        t0 = 1_800_000_000_000
        self.lesson(t0)
        r = lambda t, by, given, ok: {"t": t0 + t, "k": "result", "tab": 2, "by": by,  # noqa: E731
                                     "r": {"id": "Q2", "type": "cloze", "given": [given], "expected": ["since"], "ok": ok}}
        rooms.append_log(self.work, self.slug, [
            {"t": t0 + 50, "k": "peer", "op": "joined", "id": 2, "role": "learner", "name": "Sam"},
            {"t": t0 + 60, "k": "peer", "op": "joined", "id": 3, "role": "learner", "name": "Ana"},
            {"t": t0 + 70, "k": "peer", "op": "joined", "id": 4, "role": "learner", "name": "Leo"},
            r(2300, "Ana", "for", False), r(2350, "Ana", "since", True), r(2400, "Leo", "since", True), r(2450, "trainer", "since", True),
            {"t": t0 + 2460, "k": "peer", "op": "left", "id": 4, "name": "Leo"},
            {"t": t0 + 2610, "k": "notes", "field": "learner", "text": "Ana's own note", "by": "learner", "name": "Ana"},
            {"t": t0 + 2620, "k": "notes", "field": "learner", "text": "Sam's own note", "by": "learner", "name": "Sam"}])
        now = rooms.live(self.work, self.slug)
        self.assertEqual(now["here"], ["Sam", "Ana"])
        self.assertEqual({k: (v["answers"], v["right"], len(v["mistakes"])) for k, v in now["learners"].items()},
                         {"trainer": (3, 2, 1), "Ana": (2, 1, 1), "Leo": (1, 1, 0)}, "the older log's answers have no by: the trainer's")
        self.assertEqual(now["learners"]["Ana"]["mistakes"][0]["given"], ["for"])
        # the class view (§11k): Ana wrong then right, right; Leo right (gone since: not waiting); Sam here, not yet
        act = list(now["class"].values())[0]["Q2"]
        self.assertEqual((act["right"], act["stuck"], act["waiting"], act["say"]), (["Ana", "Leo"], [], ["Sam"], "Q2: 0 stuck, 2 right, 1 not yet"))
        self.assertEqual(rooms.class_view([{"tab_title": "T", "id": "4", "by": n, "ok": n == "Bo"} for n in ("Al", "Bo", "Cy")] +
                                          [{"tab_title": "T", "id": "4", "by": "trainer", "ok": False}], ["Al", "Bo", "Cy", "Di"])["T"]["4"]["say"],
                         "Item 4: 2 stuck, 1 right, 1 not yet")
        # a class's own records are taken (an unknown kind refuses the whole batch: every record after it lost)
        rooms.append_log(self.work, self.slug, [{"t": 1, "k": "inkwho", "mode": "some", "who": ["Ana"]}, {"t": 2, "k": "own", "tab": 1, "on": True}])
        with self.assertRaises(rooms.Refused):
            rooms.save_analysis(self.work, self.slug, learners={"Sam": "x" * (rooms.ANALYSIS_MAX + 1)})
        with self.assertRaises(rooms.Refused):
            rooms.save_analysis(self.work, self.slug, learners=["Sam"])
        rooms.save_analysis(self.work, self.slug, learner="Well done, everyone.", learners={"Ana": "Since: yes!", "Leo": "Good start."})
        out = Path(rooms.end(self.work, self.slug, 8000, meeting=None)["pack"]["folder"])
        md = (out / "notes.md").read_text()
        self.assertIn("## Lesson notes\n\nWell done, everyone.", md)
        self.assertIn("## Lesson notes for Ana\n\nSince: yes!", md)
        self.assertIn("Ana:\nAna's own note", md)
        self.assertIn("Sam:\nSam's own note", md)
        data = json.loads((out / "replay" / "data.js").read_text().removeprefix("window.SPARK_PACK = ").rstrip(";\n"))
        self.assertEqual(data["analysis"]["learners"], {"Ana": "Since: yes!", "Leo": "Good start."})
        act = [t for t in data["tabs"] if t["n"] == 2][0]
        self.assertEqual([x.get("by") for x in act["results"]], [None, None, "Ana", "Ana", "Leo", "trainer"])
        self.assertEqual([i.get("by") for i in data["timeline"] if i["kind"] == "result"][-4:], ["Ana", "Ana", "Leo", "trainer"])
        summary = rooms.pack_summary(self.work, self.slug, 8000)
        self.assertEqual(summary["learners"]["Ana"]["answers"], 2)
        self.assertEqual([x.get("by") for x in summary["tabs"][0]["results"]][-2:], ["Leo", "trainer"])

    def test_claudes_notes_the_learners_in_the_pack_the_trainers_beside_it(self):
        """save_lesson_notes: the learner's part in their pack (the replay, notes.md), the trainer's
        beside the pack and never in it; saved again, replaced."""
        self.lesson(1_800_000_000_000)
        with self.assertRaises(rooms.Refused):
            rooms.save_analysis(self.work, self.slug)
        with self.assertRaises(rooms.Refused):
            rooms.save_analysis(self.work, self.slug, learner="x" * (rooms.ANALYSIS_MAX + 1))
        with self.assertRaises(rooms.Refused):
            rooms.save_analysis(self.work, self.slug, learner="ok", language="<script>")
        before = rooms.save_analysis(self.work, self.slug, learner="Well done, Sam.", trainer="Since/for: 1 of 2.")
        self.assertIsNone(before["pack"], "no pack yet: the End writes them in")
        out = Path(rooms.end(self.work, self.slug, 8000, meeting=None)["pack"]["folder"])
        self.assertIn("## Lesson notes\n\nWell done, Sam.", (out / "notes.md").read_text())
        data = json.loads((out / "replay" / "data.js").read_text().removeprefix("window.SPARK_PACK = ").rstrip(";\n"))
        self.assertEqual(data["analysis"]["learner"], "Well done, Sam.")
        self.assertTrue(json.loads((out / "room.json").read_text())["lesson_notes"])
        for f in out.rglob("*"):
            self.assertNotIn(b"Since/for: 1 of 2", f.read_bytes() if f.is_file() else b"", f"the trainer's notes in {f}")
        beside = out.with_name(out.name + " - for the trainer.md")
        self.assertIn("Since/for: 1 of 2.", beside.read_text())
        again = rooms.save_analysis(self.work, self.slug, learner="## Bravo\n- **since** 2019", language="fr")
        self.assertEqual(again["pack"], str(out))
        self.assertIn("## Bravo", (out / "notes.md").read_text())
        self.assertIn("Since/for: 1 of 2.", beside.read_text(), "the part not given is kept")

    def test_a_pack_appears_whole_or_not_at_all(self):
        self.lesson(1_800_000_000_000)
        first = Path(rooms.build_pack(self.work, self.slug, meeting=None)["folder"])
        before = (first / "room.json").read_text()
        real = rooms._write_replay
        rooms._write_replay = lambda *a: (_ for _ in ()).throw(OSError("disk full"))
        try:
            with self.assertRaises(OSError):
                rooms.build_pack(self.work, self.slug, meeting=None)
        finally:
            rooms._write_replay = real
        self.assertEqual((first / "room.json").read_text(), before, "the pack before it, untouched")
        self.assertEqual(sorted(p.name for p in first.parent.iterdir()), [first.name])

    def test_no_pack_before_the_end(self):
        with self.assertRaises(rooms.Refused) as caught:
            rooms.pack_summary(self.work, self.slug, 8000)
        self.assertEqual(caught.exception.status, 409)

    def test_a_pack_preview_needs_its_key_and_stays_in_the_pack(self):
        with self.assertRaises(rooms.Refused):
            rooms.pack_file(self.work, self.slug, self.room()["pack_key"], ["replay.html"])  # no pack yet
        pack = self.work / "pack"
        pack.mkdir()
        (pack / "replay.html").write_text("ok")
        (self.work / "elsewhere.txt").write_text("no")
        rooms.write(self.d / "pack.json", {"folder": str(pack), "at_ms": int(time.time() * 1000)})
        key = self.room()["pack_key"]
        self.assertEqual(rooms.pack_file(self.work, self.slug, key, ["replay.html"]).read_text(), "ok")
        for k, rel in ((key, ["..", "elsewhere.txt"]), ("wrong", ["replay.html"]), (key, ["nope.html"])):
            with self.subTest(rel=rel), self.assertRaises(rooms.Refused):
                rooms.pack_file(self.work, self.slug, k, rel)

    def test_kept_thirty_days_after_the_pack_then_its_log_goes(self):
        old = rooms.create(self.work, RELAY, "Old lesson")
        rooms.write(rooms.folder(self.work, old) / "pack.json", {"folder": "/nowhere", "at_ms": int((time.time() - 31 * 86400) * 1000)})
        rooms.write(self.d / "pack.json", {"folder": "/nowhere", "at_ms": int(time.time() * 1000)})
        self.assertEqual([r["slug"] for r in rooms.listing(self.work)], [self.slug])

    def test_its_log_is_kept_as_long_as_the_settings_say(self):
        from engine import settings
        old = rooms.create(self.work, RELAY, "Old lesson")
        at = lambda days: int((time.time() - days * 86400) * 1000)
        rooms.write(rooms.folder(self.work, old) / "pack.json", {"folder": "/nowhere", "at_ms": at(31)})
        rooms.write(self.d / "pack.json", {"folder": "/nowhere", "at_ms": at(8)})
        settings.update(self.work, {"room_keep_days": 90})
        self.assertEqual({r["slug"] for r in rooms.listing(self.work)}, {self.slug, old})  # 31 days: still there
        (self.work / settings.FILE).write_text('{"room_keep_days": 1}')  # written by hand: not a choice, so 30
        self.assertEqual([r["slug"] for r in rooms.listing(self.work)], [self.slug])
        settings.update(self.work, {"room_keep_days": 7})
        self.assertEqual(rooms.listing(self.work), [])

    def test_deleted_with_its_pack_when_asked(self):
        pack = self.work / "export" / "Rooms" / "p"
        pack.mkdir(parents=True)
        rooms.write(self.d / "pack.json", {"folder": str(pack), "at_ms": 1})
        rooms.delete(self.work, self.slug, pack=False)
        self.assertTrue(pack.exists())
        self.assertFalse(self.d.exists())
        other = rooms.create(self.work, RELAY, "Another")
        rooms.write(rooms.folder(self.work, other) / "pack.json", {"folder": str(pack), "at_ms": 1})
        out = rooms.delete(self.work, other, pack=True)
        self.assertFalse(pack.exists())
        self.assertEqual(len(out["deleted"]), 2)


@unittest.skipUnless(HAVE_RRWEB and shutil.which("ffmpeg"), "npm install in room/, and ffmpeg")
class Shared(unittest.TestCase):
    """The pack shared with the learner through the lesson's relay. The sealing and the upload are
    room/relay/share.mjs's (room/test/pack-relay.mjs and the drive run them against a relay); here, what the engine
    hands it: the replay's data, the sound only when asked, never the trainer's notes; when it may; what it keeps."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        scratch_export(self, self.work)
        self.slug = rooms.create(self.work, rooms.remote_relay("http://127.0.0.1:47930"), "For or since?", "Sam")
        self.d = rooms.folder(self.work, self.slug)
        rooms.add_tab(self.work, self.slug, title="For or since?", html="<p>activity</p>")
        t0 = 1_800_000_000_000
        rooms.append_log(self.work, self.slug, [
            {"t": t0, "k": "events", "tab": 2, "e": [ev(t0, 4, href="x", width=800, height=600), ev(t0 + 1, 2)]},
            {"t": t0 + 100, "k": "tab", "tab": 2},
            {"t": t0 + 900, "k": "chat", "m": {"by": "learner", "name": "Sam", "text": "Thanks!"}},
            {"t": t0 + 1000, "k": "end"}])
        self.jobs = []
        real = rooms.subprocess.run

        def helper(cmd, **kw):  # share.mjs, stood in: what it was given, and the relay's answer
            if not str(cmd[-1]).endswith("share.mjs"):
                return real(cmd, **kw)
            job = json.loads(kw["input"])
            self.jobs.append(job)
            parts = {p["name"]: 100 for p in job["parts"]} | {"manifest": 50}
            return mock.Mock(returncode=0, stdout=json.dumps({"gen": f"gen{len(self.jobs):05d}", "expires": job["expires"], "parts": parts, "bytes": sum(parts.values())}).encode(), stderr=b"")
        patcher = mock.patch.object(rooms.subprocess, "run", side_effect=helper)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def wait_jobs(self, n):
        for _ in range(100):
            if len(self.jobs) >= n:
                return
            time.sleep(0.05)
        self.fail(f"{n} uploads expected, {len(self.jobs)} made")

    @unittest.skipUnless(HAVE_RRWEB, "the replay needs room/node_modules (npm ci in room/)")
    def test_shared_after_the_end_without_the_trainers_notes_nor_the_sound(self):
        rooms.build_pack(self.work, self.slug, meeting=None)  # a pack written during the lesson (POST …/pack)
        with self.assertRaises(rooms.Refused) as early:
            rooms.share(self.work, self.slug)
        self.assertEqual(early.exception.status, 409)
        self.assertIn("has not ended", str(early.exception), "shared after the lesson only, even with a pack written")
        self.assertEqual(self.jobs, [])
        rooms.save_analysis(self.work, self.slug, learner="Well done, Sam.", trainer="Only for the trainer: since/for 1 of 2.")
        made = rooms.end(self.work, self.slug, 8000, meeting=None)
        out = Path(made["pack"]["folder"])
        (out / "audio").mkdir()
        (out / "audio" / "mic.m4a").write_bytes(b"\0" * 2000)
        st = rooms.share_status(self.work, self.slug)
        self.assertEqual((st["pack"], st["can_share"], st["shared"], st["sound_bytes"]), (True, True, None, 2000))
        for bad in ({"days": 5}, {"days": "30"}, {"sound": "yes"}):
            with self.assertRaises(rooms.Refused):
                rooms.share(self.work, self.slug, **bad)
        before = time.time() * 1000
        got = rooms.share(self.work, self.slug, days=7)
        job = self.jobs[-1]
        self.assertEqual([p["name"] for p in job["parts"]], ["data"], "the sound only when asked")
        self.assertEqual(job["parts"][0]["json"], rooms._pack_data(out), "the replay's data, as the pack has it")
        self.assertEqual(job["parts"][0]["json"]["analysis"]["learner"], "Well done, Sam.")
        self.assertNotIn("Only for the trainer", json.dumps(job), "the trainer's notes are never shared")
        room = rooms.load(self.d / "room.json")
        self.assertEqual((job["relay"], job["room"], job["secret"], job["trainer_key"]), ("http://127.0.0.1:47930", room["room"], room["secret"], room["trainer_key"]))
        self.assertAlmostEqual(job["expires"], before + 7 * 86400e3, delta=5000)
        self.assertEqual(got["link"], rooms.learner_link(room), "the learner's own lesson link opens it")
        self.assertEqual(rooms.share_status(self.work, self.slug)["shared"]["days"], 7)
        with_sound = rooms.share(self.work, self.slug, days=30, sound=True)
        names = [p["name"] for p in self.jobs[-1]["parts"]]
        self.assertEqual(names, ["data", "sound-mic"])
        self.assertEqual(self.jobs[-1]["manifest"]["parts"][1], {"name": "sound-mic", "kind": "sound", "label": "Your trainer's side", "type": "audio/mp4"})
        self.assertTrue(with_sound["sound"])

    @unittest.skipUnless(HAVE_RRWEB, "the replay needs room/node_modules (npm ci in room/)")
    def test_a_pack_written_again_is_shared_again_as_chosen(self):
        rooms.end(self.work, self.slug, 8000, meeting=None)
        first = rooms.share(self.work, self.slug, days=90)
        rooms.save_analysis(self.work, self.slug, learner="Bravo.")  # the pack written again
        self.wait_jobs(2)
        self.assertEqual(self.jobs[1]["expires"], first["expires"], "its expiry as the trainer chose it")
        self.assertEqual(self.jobs[1]["parts"][0]["json"]["analysis"]["learner"], "Bravo.")

    @unittest.skipUnless(HAVE_RRWEB, "the replay needs room/node_modules (npm ci in room/)")
    def test_revoked_and_deleted(self):
        rooms.end(self.work, self.slug, 8000, meeting=None)
        rooms.share(self.work, self.slug)
        asked = []

        class Answer:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"revoked":true}'

        def urlopen(req, timeout=0):
            asked.append((req.get_method(), req.full_url, req.headers.get("Authorization")))
            return Answer()
        room = rooms.load(self.d / "room.json")
        with mock.patch.object(rooms.urllib.request, "urlopen", side_effect=urlopen):
            rooms.unshare(self.work, self.slug)
            self.assertEqual(asked, [("DELETE", f"http://127.0.0.1:47930/pack/{room['room']}", f"Bearer {room['trainer_key']}")])
            self.assertIsNone(rooms.share_status(self.work, self.slug)["shared"])
            rooms.save_analysis(self.work, self.slug, learner="After the revoke.")
            time.sleep(0.3)
            self.assertEqual(len(self.jobs), 1, "a revoked pack is not shared again by itself")
            rooms.share(self.work, self.slug)
            rooms.delete(self.work, self.slug, pack=True)
            self.assertEqual(len(asked), 2, "deleting the lesson revokes what was shared first")

    def test_not_from_this_macs_own_relay(self):
        slug = rooms.create(self.work, RELAY, "On the Wi-Fi")
        room = rooms.load(rooms.folder(self.work, slug) / "room.json")
        room["ended"] = rooms.now_iso()
        rooms.save(rooms.folder(self.work, slug), room)
        rooms.write(rooms.folder(self.work, slug) / "pack.json", {"folder": str(self.work)})
        with self.assertRaises(rooms.Refused) as local:
            rooms.share(self.work, slug)
        self.assertIn("Spark Calls' relay", str(local.exception))


class WithTheCall(unittest.TestCase):
    """The call recorded by Meetings while the lesson ran: test_meetings' hand-made call, the lesson inside it."""

    def setUp(self):
        self.call = test_meetings.Meeting("test_echo")
        self.call.setUp()
        self.work = self.call.work
        scratch_export(self, self.work)
        items, _ = self.call.propose_by_hand()
        data = meetings.edit_proposals(self.work, self.call.slug, [
            {"op": "validate", "item": "P1"}, {"op": "validate", "item": "P4"}])  # P4 cites the health line
        self.assertTrue(next(i for i in data["items"] if i["id"] == "P4").get("sensitive"))
        m = meetings.load(self.call.d / "meeting.json")
        self.start_ms = int(datetime.fromisoformat(m["started"]).timestamp() * 1000)
        self.slug = rooms.create(self.work, RELAY, "Lesson during the call")
        rooms.add_tab(self.work, self.slug, title="Activity", html="<p>a</p>")
        t0 = self.start_ms + 1500  # the room opened 1.5 s into the call
        rooms.append_log(self.work, self.slug, [
            {"t": t0, "k": "events", "tab": 2, "e": [ev(t0, 4), ev(t0 + 1, 2)]},
            {"t": t0 + 3000, "k": "end"}])

    def tearDown(self):
        self.call.tearDown()

    def test_the_call_is_found_by_time_and_lined_up(self):
        made = rooms.build_pack(self.work, self.slug)
        out = Path(made["folder"])
        room = json.loads((out / "room.json").read_text())
        self.assertEqual(room["meeting"]["title"], "Appel test")
        self.assertAlmostEqual(room["meeting"]["offset"], 1.5, places=2)
        self.assertEqual(sorted(p.name for p in (out / "audio").iterdir()), ["mic.m4a", "system.m4a"])
        self.assertTrue((out / "meeting.json").exists(), "with its sound the pack is a meeting package too")
        transcript = (out / "transcript.json").read_text()
        self.assertNotIn("malade", transcript, "a line about health is masked in a learner's pack")
        self.assertIn("version deux", transcript)
        texts = [i["text"] for i in json.loads((out / "proposals.json").read_text())["items"]]
        self.assertEqual(texts, ["On part sur la version deux."], "validated, and nothing sensitive")
        self.assertNotIn("ne va pas bien", (out / "summary.md").read_text())
        data = (out / "replay" / "data.js").read_text()
        self.assertNotIn("malade", data)
        line = json.loads(data.removeprefix("window.SPARK_PACK = ").rstrip(";\n"))["transcript"][0]
        self.assertAlmostEqual(line["at"], line["start"] - 1.5, places=2, msg="on the lesson's clock")
        self.assertFalse((self.call.d / "exported.json").exists(), "the meeting's own export is not touched")

    def test_without_the_sound(self):
        out = Path(rooms.build_pack(self.work, self.slug, audio=False)["folder"])
        self.assertFalse((out / "audio").exists())
        self.assertFalse((out / "meeting.json").exists(), "no track: not a meeting package, named by room.json alone")
        self.assertEqual([i["text"] for i in json.loads((out / "proposals.json").read_text())["items"]],
                         ["On part sur la version deux."])
        self.assertNotIn("malade", (out / "transcript.json").read_text())

    def test_no_call_over_the_lesson(self):
        slug = rooms.create(self.work, RELAY, "A week later")
        rooms.add_tab(self.work, slug, html="<p>a</p>")
        later = self.start_ms + 7 * 86400e3
        rooms.append_log(self.work, slug, [{"t": later, "k": "end"}])
        self.assertIsNone(json.loads((Path(rooms.build_pack(self.work, slug)["folder"]) / "room.json").read_text())["meeting"])


    def test_a_lesson_named_by_its_call_takes_that_recording(self):
        """the recording of the call the lesson was given in, not one found by its times."""
        slug = rooms.create(self.work, RELAY, "Linked, a week later")
        rooms.add_tab(self.work, slug, html="<p>a</p>")
        rooms.append_log(self.work, slug, [{"t": self.start_ms + 7 * 86400e3, "k": "end"}])
        rooms.link_meeting(self.work, slug, self.call.slug)
        rooms.link_meeting(self.work, slug, self.call.slug)
        self.assertEqual(rooms.load(rooms.folder(self.work, slug) / "room.json")["meetings"], [self.call.slug], "once")
        room = json.loads((Path(rooms.build_pack(self.work, slug)["folder"]) / "room.json").read_text())
        self.assertEqual(room["meeting"]["title"], "Appel test")

    def test_a_transcribed_call_writes_its_lesson_pack_again(self):
        self.assertIsNone(rooms.repack_for_meeting(self.work, self.call.slug), "no lesson named by the call")
        m = meetings.load(self.call.d / "meeting.json")
        m.setdefault("call", {})["lesson"] = "no-such-lesson"
        rooms.write(self.call.d / "meeting.json", m)
        self.assertIsNone(rooms.repack_for_meeting(self.work, self.call.slug), "a lesson that is not there")
        m["call"]["lesson"] = self.slug
        rooms.write(self.call.d / "meeting.json", m)
        self.assertIsNone(rooms.repack_for_meeting(self.work, self.call.slug), "still going: its End does it")
        rooms.end(self.work, self.slug, 1, meeting=None)
        first = json.loads((Path(rooms.load(rooms.folder(self.work, self.slug) / "pack.json")["folder"]) / "room.json").read_text())
        self.assertIsNone(first["meeting"])
        made = rooms.repack_for_meeting(self.work, self.call.slug)
        self.assertEqual(made["meeting"], "Appel test")
        self.assertTrue((Path(made["folder"]) / "transcript.json").exists())


def no_job(kind, args, work):
    raise AssertionError("no job here")


class Origins(unittest.TestCase):
    """The trainer's page on 127.0.0.1, the tabs' pages on localhost: another origin, so a page running in a tab can
    never read the token the trainer's page holds."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.engine = Engine(0, self.work, "t", make=no_job)
        threading.Thread(target=self.engine.serve_forever, daemon=True).start()
        self.slug = rooms.create(self.work, RELAY, "Origins")
        rooms.add_tab(self.work, self.slug, html="<html><head></head><body>tab</body></html>")
        self.room = rooms.load(rooms.folder(self.work, self.slug) / "room.json")

    def tearDown(self):
        self.engine.relay.close()
        self.engine.recorder.close()
        self.engine.shutdown()
        self.engine.jobs.close()
        self.engine.server_close()
        self.tmp.cleanup()

    def get(self, path, host="127.0.0.1", token=False):
        port = self.engine.port
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        headers = {"Host": f"{host}:{port}"}
        if token:
            headers["Authorization"] = "Bearer t"
        c.request("GET", path, headers=headers)
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, body

    def post(self, path, body):
        port = self.engine.port
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("POST", path, json.dumps(body), {"Host": f"127.0.0.1:{port}", "Authorization": "Bearer t", "Content-Type": "application/json"})
        r = c.getresponse()
        out = json.loads(r.read() or b"{}")
        c.close()
        return r.status, out

    def test_a_call_makes_its_lesson_on_its_own_relay(self):
        """Spark Calls' window makes the lesson on the call's relay, whatever the settings say."""
        status, made = self.post("/rooms", {"title": "In a call", "relay": "https://spark-calls.example.workers.dev"})
        self.assertEqual(status, 201, made)
        room = rooms.load(rooms.folder(self.work, made["slug"]) / "room.json")
        self.assertEqual(room["relay"]["ws"], "wss://spark-calls.example.workers.dev")
        self.assertTrue(room["e2e"])
        self.assertEqual(self.post("/rooms", {"title": "x", "relay": "http://evil.example"})[0], 400)
        self.assertEqual(self.post("/rooms", {"title": "x", "relay": 5})[0], 400)

    def test_a_lesson_on_its_own_takes_spark_calls_relay(self):
        """From the Meetings page (no call): Spark Calls' relay, over the settings' (one relay)."""
        (self.work / "calls.json").write_text(json.dumps({"relay": "https://spark-calls.example.workers.dev", "key": "x"}))
        (self.work / "_settings.json").write_text(json.dumps({"room_relay": "https://old-relay.example.workers.dev"}))
        old = os.environ.get("SPARK_CALLS_CONFIG")
        os.environ["SPARK_CALLS_CONFIG"] = str(self.work / "calls.json")
        try:
            status, made = self.post("/rooms", {"title": "On its own", "lan": False})
            self.assertEqual(status, 201, made)
            self.assertEqual(made["relay"]["http"], "https://spark-calls.example.workers.dev")
            (self.work / "calls.json").write_text("{}")
            status, made = self.post("/rooms", {"title": "No calls yet", "lan": False})
            self.assertEqual(made["relay"]["http"], "https://old-relay.example.workers.dev", "then the settings'")
        finally:
            if old is None:
                os.environ.pop("SPARK_CALLS_CONFIG", None)
            else:
                os.environ["SPARK_CALLS_CONFIG"] = old

    def test_each_part_to_its_own_origin(self):
        s, k = self.slug, self.room["tab_key"]
        tab = f"/rooms/{s}/t/{k}/2/page.html"
        self.assertEqual(self.get(f"/rooms/{s}/trainer")[0], 200)
        self.assertEqual(self.get(f"/rooms/{s}/trainer", "localhost")[0], 401, "never served to the tabs' origin")
        status, body = self.get(tab, "localhost")
        self.assertEqual(status, 200)
        self.assertIn(b'<script src="/room/shim.js">', body)
        for host, token in (("127.0.0.1", False), ("127.0.0.1", True)):
            with self.subTest(host=host, token=token):
                self.assertNotEqual(self.get(tab, host, token)[0], 200, "a tab's page never on the trainer's origin")
        self.assertEqual(self.get(f"/rooms/{s}/t/wrong/2/page.html", "localhost")[0], 404)
        self.assertEqual(self.get("/room/shim.js", "127.0.0.1")[0], 401)
        self.assertEqual(self.get("/rooms", "localhost")[0], 401, "the API wants the token on either name")
        self.assertEqual(self.get("/rooms", "evil.example:1")[0], 403)
        self.assertEqual(self.get("/rooms", "127.0.0.1", token=True)[0], 200)
        status, body = self.get(f"/rooms/{s}/trainer.json", token=True)
        self.assertEqual(json.loads(body)["trainer_key"], self.room["trainer_key"])
        self.assertEqual(self.get("/room/web/../rooms.py")[0], 401)
        self.assertEqual(self.get("/room/web/learner.js")[0], 401, "the learner's own page comes from the relay")


if __name__ == "__main__":
    unittest.main()
