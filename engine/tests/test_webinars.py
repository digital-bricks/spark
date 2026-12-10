"""Webinars (engine/webinars.py): through the engine's API, as the MCP server and the shell use
it. The relay's side is driven in calls/drive-webinar.mjs; the shell's (its window, its recording) in
calls/drive-shell-webinar.mjs."""

import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from engine import webinars
from engine.api import Engine
from engine.tests.test_rooms import no_job

LINK = "https://spark-calls.example.workers.dev/w/AAAAAAAAAAAAAAAAAAAAAA"


class Webinars(unittest.TestCase):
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
        c = http.client.HTTPConnection("127.0.0.1", self.engine.server_port, timeout=10)
        c.request(method, path, body=json.dumps(body) if body is not None else None,
                  headers={"Authorization": "Bearer t", "Content-Type": "application/json"})
        r = c.getresponse()
        out = json.loads(r.read() or b"{}")
        c.close()
        return r.status, out

    def made(self, email=True):
        status, w = self.api("POST", "/webinars", {"title": "Since or for: the webinar", "starts": "2026-12-10T18:00", "email": email})
        self.assertEqual(status, 201)
        self.assertEqual(w["ask"], "link")
        _, asks = self.api("GET", "/webinars/asks")
        self.assertEqual([a["id"] for a in asks["asks"]], [w["id"]])
        self.assertNotIn("host_key", json.dumps(asks), "the shell is asked to make it: no key yet")
        status, w = self.api("POST", f"/webinars/{w['id']}", {"link": LINK, "panel_link": LINK + "#panel=pppppppppppppppppppppppp",
                                                              "expires": "2026-12-17T18:00:00Z", "host_key": "h" * 32})
        self.assertEqual(status, 200)
        return w

    def test_made_by_the_shell_never_shows_its_keys(self):
        w = self.made()
        self.assertEqual(w["link"], LINK)
        self.assertIsNone(w["ask"])
        for path in (f"/webinars/{w['id']}", "/webinars"):
            _, out = self.api("GET", path)
            self.assertNotIn("h" * 32, json.dumps(out), f"{path}: the host key stays in Spark")
        status, out = self.api("POST", f"/webinars/{w['id']}", {"link": LINK, "panel_link": "https://elsewhere.example/x", "host_key": "k" * 30})
        self.assertEqual(status, 400, "a panel link that is not the webinar's own")
        status, out = self.api("POST", "/webinars", {"title": ""})
        self.assertEqual(status, 400)
        self.assertEqual(self.api("POST", "/webinars", {"title": "x", "starts": "next tuesday"})[0], 400)

    def test_start_then_the_window_says_it_started(self):
        w = self.made()
        self.assertEqual(self.api("POST", f"/webinars/{w['id']}/start", {})[0], 200)
        _, asks = self.api("GET", "/webinars/asks")
        self.assertEqual(asks["asks"][0]["ask"], "start")
        self.assertEqual(asks["asks"][0]["rid"], "AAAAAAAAAAAAAAAAAAAAAA")
        _, w = self.api("POST", f"/webinars/{w['id']}", {"started": True})
        self.assertTrue(w["started"])
        self.assertEqual(self.api("GET", "/webinars/asks")[1]["asks"], [])

    def test_live_then_the_pack(self):
        w = self.made()
        wid = w["id"]
        status, live = self.api("GET", f"/webinars/{wid}/live")
        self.assertIsNone(live["live"], "nothing from the window yet")
        t0 = int(time.time() * 1000)
        started = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t0 / 1000)) + "Z"
        page = "<!doctype html><html><head></head><body><h1>Present perfect</h1></body></html>"
        events = [
            {"t": t0 + 1000, "k": "state", "state": "live"},
            {"t": t0 + 3000, "k": "chat", "mid": "m1", "id": "a", "role": "att", "name": "Ana", "text": "Hello!"},
            {"t": t0 + 4000, "k": "chat", "mid": "m2", "id": "b", "role": "att", "name": "Bob", "text": "buy things at spam.example"},
            {"t": t0 + 5000, "k": "del", "mids": ["m2"]},
            {"t": t0 + 6000, "k": "snap", "html": page, "sy": 0, "title": "Present perfect"},
            {"t": t0 + 7000, "k": "snap", "html": page, "sy": 0, "title": "Present perfect"},
            {"t": t0 + 9000, "k": "qa", "q": {"qid": "q1", "text": "Since or for?", "name": "Ana", "votes": 30, "answered": True}},
            {"t": t0 + 9500, "k": "qa", "q": {"qid": "q2", "text": "spam", "name": "Bob", "votes": 0, "answered": False, "gone": True}},
            {"t": t0 + 12000, "k": "poll", "poll": {"pid": "p1", "kind": "options", "question": "Which?", "options": ["since", "for"], "counts": [0, 0], "n": 0}},
            {"t": t0 + 20000, "k": "results", "poll": {"pid": "p1", "kind": "options", "question": "Which?", "options": ["since", "for"], "counts": [61, 30], "n": 91}},
            {"t": t0 + 21000, "k": "nonsense"},
        ]
        live = {"title": w["title"], "state": "live", "started": started, "watching": 105, "peak": 106,
                "stage": [{"name": "Alex", "role": "host"}], "chat": {"count": 2, "last": []}, "qa": [], "polls": []}
        status, out = self.api("POST", f"/webinars/{wid}/live", {"live": live, "events": events})
        self.assertEqual((status, out["events"]), (200, 10), "an unknown kind is left out")
        _, now = self.api("GET", f"/webinars/{wid}/live")
        self.assertEqual((now["watching"], now["peak"], now["state"]), (105, 106, "live"))
        self.assertLessEqual(now["seconds_ago"], 2)
        regs = [{"name": "Ana", "email": "ana@example.test", "at": started}, {"name": "Bob", "email": "bob@example.test", "at": started}]
        # the stage's recording, put in Meetings by the shell: its slug is the meeting's folder, spaces and all
        slug = "2026-12-08 18-34 Since or for the webinar"
        md = self.work / "_meetings" / slug
        (md / "video").mkdir(parents=True)
        (md / "audio").mkdir()
        (md / "meeting.json").write_text(json.dumps({"title": w["title"], "started": started}))
        (md / "video" / "speaker.webm").write_bytes(b"webm")
        (md / "audio" / "mic.m4a").write_bytes(b"m4a")
        status, _ = self.api("POST", f"/webinars/{wid}/live", {"live": {**live, "state": "ended", "recording": {"take": "t", "slug": slug}},
                                                              "events": [], "final": True, "registrants": regs})
        self.assertEqual(status, 200)
        for _ in range(50):
            if self.api("GET", f"/webinars/{wid}")[1]["pack"]:
                break
            time.sleep(0.1)
        status, pack = self.api("GET", f"/webinars/{wid}/pack")
        self.assertEqual(status, 200)
        self.assertEqual([c["text"] for c in pack["chat"]], ["Hello!"], "what the host took down is not in the pack")
        self.assertEqual([q["text"] for q in pack["qa"]], ["Since or for?"])
        self.assertEqual(pack["polls"][0]["counts"], [61, 30])
        self.assertEqual(pack["pages_presented"], ["Present perfect"])
        self.assertEqual((pack["registered"], pack["peak_watching"]), (2, 106))
        self.assertEqual(pack["recording"], {"meeting": slug, "video": True, "sound": True})
        self.assertEqual((Path(pack["folder"]) / "stage.webm").read_bytes(), b"webm", "the stage's recording beside the replay")
        out = Path(pack["folder"])
        data = json.loads((out / "data.json").read_text())
        self.assertEqual(len([e for e in data["events"] if e["k"] == "snap"]), 1, "the same page twice is kept once")
        for f in ("replay.html", "data.js", "chat.md", "qa.json", "polls.json", "README.md"):
            self.assertTrue((out / f).is_file(), f)
        self.assertIn('<script src="data.js"></script>', (out / "replay.html").read_text())
        everything = "".join(p.read_text() for p in out.iterdir() if p.is_file())
        self.assertNotIn("ana@example.test", everything, "no email in the pack")
        kept = json.loads((self.work / "_webinars" / wid / "registrants.json").read_text())
        self.assertEqual([r["email"] for r in kept["list"]], ["ana@example.test", "bob@example.test"], "kept beside it, for the host")

    def test_no_email_kept_unless_asked(self):
        w = self.made(email=False)
        self.api("POST", f"/webinars/{w['id']}/live", {"live": {"state": "ended"}, "events": [], "final": True,
                                                       "registrants": [{"name": "Ana", "email": "ana@example.test"}]})
        kept = json.loads((self.work / "_webinars" / w["id"] / "registrants.json").read_text())
        self.assertEqual(kept["list"], [{"name": "Ana", "at": ""}])

    def test_no_pack_to_share_before_it_ends(self):
        w = self.made()
        status, out = self.api("POST", f"/webinars/{w['id']}/share", {"days": 30})
        self.assertEqual(status, 409)
        self.assertEqual(self.api("POST", f"/webinars/{w['id']}/share", {"days": 3})[0], 400)


if __name__ == "__main__":
    unittest.main()
