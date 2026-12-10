"""The Library as one list (the redesign's phase 5, engine/library.py): every recording whatever made it, the notes,
and a search through every transcript and note, through the engine's API as the window uses it."""

import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import quote

from engine import library, meetings
from engine.api import Engine


def quick_job(kind, args, work):
    """A job that does nothing and ends at once, for what is said about it."""
    return [sys.executable, "-c", "pass"], args.get("slug", "demo"), args


def meeting(work: Path, slug: str, title: str, started: str, lines: list[str], **extra) -> None:
    d = meetings.root(work) / slug
    d.mkdir(parents=True)
    (d / "meeting.json").write_text(json.dumps({"title": title, "started": started, "duration": 60.0, "mode": "call",
                                                "language": "fr", "tracks": [{"id": "mic"}], **extra}))
    (d / "transcript.json").write_text(json.dumps({"lines": [{"id": i, "start": i * 10.0, "end": i * 10.0 + 5,
                                                              "text": t, "speaker": "s1", "flags": []}
                                                             for i, t in enumerate(lines)]}))


class Library(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        w = self.work
        meeting(w, "2026-12-01 10-00 Lesson with Sam", "Lesson with Sam", "2026-12-01T10:00:00+01:00",
                ["Bonjour Sam.", "On a vu « since » et « for » à l'été."], call={"guest": "Sam", "lesson": "abc"})
        meeting(w, "2026-12-02 10-00 Team call", "Team call", "2026-12-02T10:00:00+01:00", ["The budget is late."])
        meeting(w, "2026-12-03 10-00 Webinar", "Since or for: the webinar", "2026-12-03T10:00:00+01:00",
                ["Welcome to the webinar about since."], call={})
        meeting(w, "2026-12-04 10-00 Interview", "Interview", "2026-12-04T10:00:00+01:00", ["An imported file."], mode="import")
        wd = w / "_webinars" / "w1"
        wd.mkdir(parents=True)
        (wd / "webinar.json").write_text(json.dumps({"id": "w1", "title": "Since or for", "meeting": "2026-12-03 10-00 Webinar"}))
        p = w / "since-or-for"
        p.mkdir()
        (p / "01-signals.json").write_text(json.dumps({"duration": 30.0}))
        (p / "02-transcript.json").write_text(json.dumps([{"start": 2.0, "end": 6.0, "text": "We use since with a point in time."}]))
        self.engine = Engine(0, self.work, "t", make=quick_job)
        threading.Thread(target=self.engine.serve_forever, daemon=True).start()

    def tearDown(self):
        self.engine.relay.close()
        self.engine.recorder.close()
        self.engine.shutdown()
        self.engine.jobs.close()
        self.engine.server_close()
        self.tmp.cleanup()

    def api(self, method, path, body=None, claude=False):
        c = http.client.HTTPConnection("127.0.0.1", self.engine.port)
        c.request(method, path, body=json.dumps(body) if body is not None else None,
                  headers={"Authorization": "Bearer t", "Content-Type": "application/json",
                           **({"X-Spark-Client": "mcp"} if claude else {})})
        r = c.getresponse()
        data = json.loads(r.read())
        c.close()
        return r.status, data

    def test_every_recording_in_one_list_by_where_it_came_from(self):
        status, got = self.api("GET", "/library")
        self.assertEqual(status, 200)
        said = {i["title"]: (i["kind"], i["source"], i["route"]) for i in got["items"]}
        self.assertEqual(said["Lesson with Sam"], ("session", "Spark lesson with Sam", "/meeting/2026-12-01 10-00 Lesson with Sam"))
        self.assertEqual(said["Since or for: the webinar"][:2], ("session", "Spark webinar"))
        self.assertEqual(said["Team call"][:2], ("meeting", "Recorded call"))
        self.assertEqual(said["Interview"][:2], ("import", "Imported audio"))
        self.assertEqual(said["since-or-for"], ("import", "OBS recording · a Make project", "/project/since-or-for"))
        status, got = self.api("GET", "/library?kind=session")
        self.assertEqual({i["title"] for i in got["items"]}, {"Lesson with Sam", "Since or for: the webinar"})
        self.assertEqual(self.api("GET", "/library?kind=nothing")[0], 400)

    def test_notes_made_changed_listed_and_deleted(self):
        status, note = self.api("POST", "/notes", {"text": "Ask Sam about the homework\nand the next lesson"})
        self.assertEqual(status, 201)
        self.assertEqual(self.api("POST", "/notes", {"text": "  "})[0], 400)
        items = self.api("GET", "/library?kind=note")[1]["items"]
        self.assertEqual([(i["title"], i["route"]) for i in items], [("Ask Sam about the homework", None)])
        status, changed = self.api("POST", f"/notes/{note['id']}", {"title": "Sam"})
        self.assertEqual((status, changed["title"], changed["text"].startswith("Ask Sam")), (200, "Sam", True))
        self.assertEqual(self.api("POST", "/notes/nothere12345/delete")[0], 404)
        self.assertEqual(self.api("POST", f"/notes/{note['id']}/delete"), (200, {"deleted": note["id"]}))
        self.assertEqual(self.api("GET", "/notes")[1], {"notes": []})

    def test_search_every_transcript_and_note(self):
        self.api("POST", "/notes", {"title": "Ideas", "text": "A Short about since and for"})
        status, got = self.api("GET", "/library/search?q=" + quote("SINCE"))
        self.assertEqual(status, 200)
        where = {(h["title"], h["clock"]) for h in got["hits"]}
        self.assertIn(("Lesson with Sam", "0:10"), where)  # « since » found, quotes and case aside
        self.assertIn(("since-or-for", "0:02"), where)
        self.assertIn(("Since or for: the webinar", "0:00"), where)
        self.assertIn(("Ideas", None), where)
        self.assertNotIn("Team call", {h["title"] for h in got["hits"]})
        # accents aside, and every word asked
        got = self.api("GET", "/library/search?q=" + quote("ete for"))[1]
        self.assertEqual([h["title"] for h in got["hits"]], ["Lesson with Sam"])
        self.assertEqual(self.api("GET", "/library/search?q=")[0], 400)

    def test_what_claude_changed_in_plain_words(self):
        self.api("POST", "/notes", {"text": "the window's own"})  # not Claude's: not written down
        self.api("POST", "/notes", {"text": "Claude's"}, claude=True)  # a note is not one of Claude's tools: nothing said
        self.api("POST", "/jobs", {"kind": "render", "args": {"slug": "since-or-for", "draft": True}}, claude=True)
        self.api("POST", "/jobs", {"kind": "short", "args": {"slug": "since-or-for"}}, claude=True)
        self.api("POST", "/projects/since-or-for/captions", {}, claude=True)  # refused (no cut): not written down
        self.api("GET", "/projects/since-or-for", claude=True)  # a read: not written down
        status, got = self.api("GET", "/activity?item=since-or-for")
        self.assertEqual(status, 200)
        self.assertEqual([a["said"] for a in got["activity"]], ["Claude made a Short", "Claude made a draft"])
        for a in got["activity"]:
            self.assertNotRegex(a["said"], r"_|/|render|job")

    def test_a_long_line_is_cut_around_the_word(self):
        text = "word " * 100 + "needle " + "word " * 100
        cut = library.snippet(text, "needle")
        self.assertIn("needle", cut)
        self.assertLessEqual(len(cut), 162)


if __name__ == "__main__":
    unittest.main()
