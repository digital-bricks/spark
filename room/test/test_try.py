"""room/try.py and an engine already running on the work folder: one started before the checkout's code changed is
not reused (2026-12-07: the second try reused an engine from before the call, which served no call.js).

    python3 -m unittest room/test/test_try.py
"""
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOM = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOM))
spec = importlib.util.spec_from_file_location("try_room", ROOM / "try.py")  # "try" is a keyword: loaded by path
T = importlib.util.module_from_spec(spec)
spec.loader.exec_module(T)


class TestAnOlderEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo, self.work = self.tmp / "checkout", self.tmp / "work"
        for d in ("engine", "room/web", "room/relay", "elsewhere"):
            (self.repo / d).mkdir(parents=True, exist_ok=True)
        self.work.mkdir()
        old = time.time() - 3600
        for f in ("engine/api.py", "room/web/learner.js", "room/relay/core.mjs"):
            (self.repo / f).write_text("x")
            os.utime(self.repo / f, (old, old))

    def engine(self, cwd):
        """A stand-in for the engine: a process in that folder, named in _engine.json."""
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=cwd)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        (self.work / "_engine.json").write_text(json.dumps({"pid": p.pid, "port": 9, "token": "t"}))
        time.sleep(1.2)  # ps tells the start to the second
        return p

    def changed(self, f="room/web/call.js"):
        (self.repo / f).write_text("new")  # now: after the engine started

    def test_an_engine_older_than_the_code_it_runs_from_here_is_stopped(self):
        p = self.engine(self.repo)
        self.changed()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertIsNone(T.running(self.work, self.repo))
        self.assertIsNotNone(p.wait(5), "stopped")
        self.assertIn("room/web/call.js changed", out.getvalue())

    def test_one_from_elsewhere_is_left_alone_and_the_way_on_said(self):
        p = self.engine(self.repo / "elsewhere")  # the Spark app, another checkout
        self.changed("engine/rooms.py")
        with self.assertRaises(SystemExit) as e:
            T.running(self.work, self.repo)
        self.assertIn("engine/rooms.py changed", str(e.exception))
        self.assertIn("quit Spark", str(e.exception))
        self.assertIsNone(p.poll(), "still running")

    def test_an_engine_newer_than_the_code_is_kept(self):
        p = self.engine(self.repo)
        with contextlib.suppress(SystemExit):
            T.running(self.work, self.repo)  # goes on to ask it for /rooms (nothing on port 9 here)
        self.assertIsNone(p.poll(), "not stopped")
        self.assertIsNone(T.stale(p.pid, self.repo))


if __name__ == "__main__":
    unittest.main()
