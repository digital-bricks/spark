"""Calls planned with Claude (engine/plans.py): through the engine's API, as the
MCP server and the shell use it. The shell's side (making the link on the relay, opening the window) is driven in
calls/drive-shell.mjs."""

import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from engine import rooms
from engine.api import Engine
from engine.tests.test_rooms import no_job


class Plans(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        (self.work / "calls.json").write_text(json.dumps({"relay": "https://spark-calls.example.workers.dev", "key": "x"}))
        self.old = os.environ.get("SPARK_CALLS_CONFIG")
        os.environ["SPARK_CALLS_CONFIG"] = str(self.work / "calls.json")
        self.engine = Engine(0, self.work, "t", make=no_job)
        threading.Thread(target=self.engine.serve_forever, daemon=True).start()

    def tearDown(self):
        if self.old is None:
            os.environ.pop("SPARK_CALLS_CONFIG", None)
        else:
            os.environ["SPARK_CALLS_CONFIG"] = self.old
        self.engine.relay.close()
        self.engine.recorder.close()
        self.engine.shutdown()
        self.engine.jobs.close()
        self.engine.server_close()
        self.tmp.cleanup()

    def api(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.engine.port, timeout=10)
        data = json.dumps(body).encode() if body is not None else None
        c.request(method, path, body=data, headers={"Authorization": "Bearer t", "Host": f"127.0.0.1:{self.engine.port}",
                                                  **({"Content-Type": "application/json"} if data else {})})
        r = c.getresponse()
        out = json.loads(r.read() or b"{}")
        c.close()
        return r.status, out

    def test_planned_with_its_lesson_then_linked_by_the_shell_then_started(self):
        status, made = self.api("POST", "/calls", {"title": "Since or for, with Sam", "learner": "Sam"})
        self.assertEqual(status, 201, made)
        self.assertEqual((made["ask"], made["link"], made["learner"]), ("link", None, "Sam"))
        lesson = rooms.load(rooms.folder(self.work, made["lesson"]) / "room.json")
        self.assertEqual(lesson["relay"]["http"], "https://spark-calls.example.workers.dev", "on Spark Calls' relay")
        status, tab = self.api("POST", f"/rooms/{made['lesson']}/tabs", {"html": "<title>For or since</title><p>x</p>"})
        self.assertEqual(status, 201, tab)
        # the shell: what it is asked, then its answers
        self.assertEqual([a["ask"] for a in self.api("GET", "/calls/asks")[1]["asks"]], ["link"])
        self.assertEqual(self.api("POST", f"/calls/{made['id']}/start")[0], 409, "no link yet")
        self.assertEqual(self.api("POST", f"/calls/{made['id']}", {"link": "javascript:alert(1)"})[1]["link"], None)
        _, got = self.api("POST", f"/calls/{made['id']}", {"link": "https://spark-calls.example.workers.dev/call#room=abcdefghijklmnopqrstuv", "expires": "2026-12-14T10:00:00Z"})
        self.assertEqual((got["ask"], got["link"]), (None, "https://spark-calls.example.workers.dev/call#room=abcdefghijklmnopqrstuv"))
        self.assertIn({"n": tab["n"], "title": "For or since", "kind": "page"}, got["tabs"], "put in before the call")
        self.assertEqual(self.api("GET", "/calls/asks")[1]["asks"], [])
        self.assertEqual(self.api("POST", f"/calls/{made['id']}/start")[1]["ask"], "start")
        self.assertEqual(self.api("POST", f"/calls/{made['id']}", {"started": True})[1]["ask"], None)
        self.assertTrue(self.api("GET", f"/calls/{made['id']}")[1]["started"])
        self.assertEqual(len(self.api("GET", "/calls")[1]["calls"]), 1)

    def test_refused(self):
        self.assertEqual(self.api("POST", "/calls", {"title": "  "})[0], 400)
        self.assertEqual(self.api("GET", "/calls/nope")[0], 404)
        self.assertEqual(self.api("GET", "/calls/../_engine")[0], 404)
        (self.work / "calls.json").write_text("{}")
        status, out = self.api("POST", "/calls", {"title": "No relay"})
        self.assertEqual(status, 409)
        self.assertIn("Settings, Calls", out["error"])

    def test_a_body_a_route_does_not_read_never_reaches_the_next_request(self):
        # the MCP server's fetch keeps its connection alive, and sends {} to POST /calls/<id>/start
        _, made = self.api("POST", "/calls", {"title": "Kept alive"})
        self.api("POST", f"/calls/{made['id']}", {"link": "https://spark-calls.example.workers.dev/call#room=abcdefghijklmnopqrstuv"})
        c = http.client.HTTPConnection("127.0.0.1", self.engine.port, timeout=10)
        auth = {"Authorization": "Bearer t", "Host": f"127.0.0.1:{self.engine.port}"}
        c.request("POST", f"/calls/{made['id']}/start", body=b"{}", headers={**auth, "Content-Type": "application/json"})
        r = c.getresponse()
        r.read()
        self.assertEqual(r.status, 200)
        c.request("GET", f"/calls/{made['id']}", headers=auth)  # http.client opens again if the engine closed it
        r = c.getresponse()
        self.assertEqual((r.status, json.loads(r.read())["ask"]), (200, "start"))
        c.close()

    def test_the_shell_says_it_could_not(self):
        _, made = self.api("POST", "/calls", {"title": "Later"})
        _, got = self.api("POST", f"/calls/{made['id']}", {"error": "set up calls first"})
        self.assertEqual((got["ask"], got["error"]), (None, "set up calls first"))


    def test_a_plain_call_planned_for_a_time(self):
        """The window's New session sheet (the redesign's phase 3): a call without a lesson, and when it starts."""
        from datetime import datetime, timedelta
        soon = (datetime.now() + timedelta(days=2)).replace(second=0, microsecond=0)
        status, made = self.api("POST", "/calls", {"title": "Catch-up with Ana", "lesson": False,
                                                   "starts": soon.strftime("%Y-%m-%dT%H:%M")})
        self.assertEqual(status, 201, made)
        self.assertEqual((made["kind"], made["lesson"], made["tabs"], made["ask"]), ("call", None, [], "link"))
        self.assertEqual(datetime.fromisoformat(made["starts"]).replace(tzinfo=None), soon)
        self.assertFalse(rooms.root(self.work).exists() and any(rooms.root(self.work).iterdir()), "no lesson room made")
        self.assertEqual(self.api("GET", "/calls")[1]["calls"][0]["kind"], "call")
        status, lesson = self.api("POST", "/calls", {"title": "For or since, with Sam", "learner": "Sam"})
        self.assertEqual((status, lesson["kind"], lesson["starts"]), (201, "lesson", None), "a lesson, now, as before")

    def test_another_app_waits_for_the_link_in_one_ask(self):
        """docs/CALLS.md C5: another app on this Mac (a mail app) plans a plain call and waits for its link in one GET,
        rather than asking every second; the wait ends as soon as the shell answers, or empty-handed when it does not."""
        import time
        _, made = self.api("POST", "/calls", {"title": "Point with Ana", "lesson": False})
        link = "https://spark-calls.example.workers.dev/call#room=" + "a" * 22
        later = threading.Timer(0.6, lambda: self.api("POST", f"/calls/{made['id']}", {"link": link, "expires": "2026-12-18"}))
        later.start()
        t = time.monotonic()
        status, got = self.api("GET", f"/calls/{made['id']}?wait=8")
        self.assertEqual((status, got["link"], got["expires"]), (200, link, "2026-12-18"))
        self.assertLess(time.monotonic() - t, 4, "it came back as soon as the link was made")
        _, other = self.api("POST", "/calls", {"title": "Nobody answers", "lesson": False})
        t = time.monotonic()
        status, got = self.api("GET", f"/calls/{other['id']}?wait=1")
        self.assertEqual((status, got["link"], got["ask"]), (200, None, "link"), "no shell: still asked, no link")
        self.assertGreaterEqual(time.monotonic() - t, 0.9)
        for bad in ("x", "-1", "31"):
            self.assertEqual(self.api("GET", f"/calls/{other['id']}?wait={bad}")[0], 400, bad)

    def test_a_past_session_deleted_its_pack_kept(self):
        """Meet's Past, Delete: the planned call and its lesson room go; the lesson's pack stays where it was written.
        A lesson still running is not deleted."""
        _, made = self.api("POST", "/calls", {"title": "For or since, with Sam", "learner": "Sam"})
        status, out = self.api("POST", f"/calls/{made['id']}/delete")
        self.assertEqual(status, 409, "its lesson has not ended")
        self.assertIn("not ended", out["error"])
        rooms.end(self.work, made["lesson"], self.engine.port, meeting=None)
        pack = self.work / "export" / "Rooms" / "p"
        pack.mkdir(parents=True)
        rooms.write(rooms.folder(self.work, made["lesson"]) / "pack.json", {"folder": str(pack), "at_ms": 1})
        status, out = self.api("POST", f"/calls/{made['id']}/delete")
        self.assertEqual((status, out["deleted"]), (200, made["id"]), out)
        self.assertEqual(out["kept"], str(pack))
        self.assertTrue(pack.is_dir(), "the pack is kept")
        self.assertFalse((rooms.root(self.work) / made["lesson"]).exists(), "its room is gone")
        self.assertEqual((self.api("GET", "/calls")[1]["calls"], self.api("GET", f"/calls/{made['id']}")[0]), ([], 404))
        _, plain = self.api("POST", "/calls", {"title": "Catch-up", "lesson": False})
        self.assertEqual(self.api("POST", f"/calls/{plain['id']}/delete")[1], {"deleted": plain["id"], "kept": None})
        self.assertEqual(self.api("POST", "/calls/aaaaaaaaaaaa/delete")[0], 404)

    def test_a_start_time_refused(self):
        from datetime import datetime, timedelta
        far = (datetime.now() + timedelta(days=8)).strftime("%Y-%m-%dT%H:%M")
        for body, says in (({"title": "x", "starts": "tomorrow"}, "a date and time"),
                           ({"title": "x", "starts": far}, "at most a week"),
                           ({"title": "x", "lesson": "no"}, "true or false")):
            status, out = self.api("POST", "/calls", body)
            self.assertEqual(status, 400, out)
            self.assertIn(says, out["error"])
        self.assertEqual(self.api("GET", "/calls")[1]["calls"], [], "nothing made")


if __name__ == "__main__":
    unittest.main()
