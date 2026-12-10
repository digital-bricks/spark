import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from engine.api import Engine, Job, Refused, command

# Stand-ins for the CLI: what a job prints, without Gemini or ffmpeg.
SCRIPTS = {
    "ok": "print('[signals] measuring'); print('  -> work/demo/01-signals.json')",
    "fail": "print('[edit]'); raise SystemExit('Missing 03-codewords.json: run the stage before it first.')",
    # A grandchild, as ffmpeg is: cancelling must stop it too.
    "slow": ("import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
             "print('[transcribe]', p.pid, flush=True); time.sleep(60)"),
}


def stand_in(kind, args, work):
    if kind not in SCRIPTS:
        raise Refused(400, f"no job {kind!r}")
    return [sys.executable, "-u", "-c", SCRIPTS[kind]], args.get("slug", "demo"), args


class Commands(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.video = self.work / "my tutorial.mkv"
        self.video.write_bytes(b"")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_yt_job_is_the_cli_line(self):
        argv, slug, args = command("yt", {"video": str(self.video), "draft": True, "camera_left": False, "until": 30},
                                   self.work)
        self.assertEqual(argv[1:], ["-u", "-m", "engine", "yt", str(self.video.resolve()), "--draft", "--until=30.0",
                                    "--slug=my tutorial"])
        self.assertEqual(slug, "my tutorial")
        self.assertEqual(args["until"], 30.0)

    def test_a_value_is_never_read_as_a_flag(self):
        argv, _, _ = command("ingest", {"video": str(self.video), "model": "--until=5"}, self.work)
        self.assertIn("--model=--until=5", argv)

    def test_what_a_job_may_not_ask(self):
        refused = [
            ("render", {"video": str(self.video)}),                      # no such job
            ("yt", {}),                                                  # no video
            ("yt", {"video": "my tutorial.mkv"}),                        # not absolute
            ("yt", {"video": str(self.video) + ".missing"}),             # no such file
            ("yt", {"video": str(self.video), "preview": True}),         # not a yt argument
            ("yt", {"video": str(self.video), "draft": "yes"}),          # not a boolean
            ("yt", {"video": str(self.video), "until": True}),           # a boolean is not a number
            ("yt", {"video": str(self.video), "until": -1}),
            ("yt", {"video": str(self.video), "until": float("nan")}),
            ("yt", {"video": str(self.video), "slug": "../elsewhere"}),
            ("yt", {"video": str(self.video), "slug": "_usage.jsonl"}),  # the engine's own
            ("yt", "not an object"),
        ]
        for kind, args in refused:
            with self.subTest(kind=kind, args=args), self.assertRaises(Refused) as caught:
                command(kind, args, self.work)
            self.assertEqual(caught.exception.status, 400)

    def test_a_render_job_names_its_project(self):
        (self.work / "demo").mkdir()
        (self.work / "demo" / "04-edit.json").write_text("{}")
        argv, slug, _ = command("render", {"slug": "demo", "draft": True, "start": 60, "end": 90.5}, self.work)
        self.assertEqual(argv[4:], ["render", "demo", "--draft", "--start=60.0", "--end=90.5"])
        self.assertEqual(slug, "demo")
        with self.assertRaises(Refused) as caught:
            command("render", {"slug": "elsewhere"}, self.work)
        self.assertEqual(caught.exception.status, 404)


class Progress(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        (self.work / "demo").mkdir()
        (self.work / "demo" / "04-edit.json").write_text(json.dumps({"stats": {"result": 120.0}}))
        self.job = Job("yt", {}, "demo", [])

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_stage_comes_from_the_cli_lines(self):
        self.job.hear("[signals] 3840×1080 at 30 fps, screen and camera")
        self.job.hear("  412 stretches of sound (louder than -48.2 dB)")
        self.assertEqual(self.job.stage, "signals")
        self.assertIsNone(self.job.progress)
        self.assertEqual(len(self.job.log), 2)

    def test_a_render_has_progress_and_its_lines_are_not_kept(self):
        self.job.hear("[render] draft.mp4, 24 pieces, 120.0 s")
        self.assertEqual(self.job.progress, 0.0)
        self.job.hear("frame= 1800 fps=240 q=-0.0 size=   20480KiB time=00:01:00.00 bitrate=2796.2kbits/s speed=8x")
        self.assertEqual(self.job.progress, 0.5)
        self.assertEqual(self.job.log, ["[render] draft.mp4, 24 pieces, 120.0 s"])
        self.assertTrue(self.job.line.startswith("frame="))

    def test_a_stage_in_parts_has_progress(self):
        self.job.hear("[transcribe] 00:00–08:06 with gemini-3.1-pro-preview")
        self.assertIsNone(self.job.progress)
        self.job.hear("  part 1 of 2: 00:00–04:56")
        self.assertEqual(self.job.progress, 0.0)
        self.job.hear("  part 2 of 2: 04:56–08:06")
        self.assertEqual(self.job.progress, 0.5)
        self.job.hear("[codewords] 67 segments")
        self.assertIsNone(self.job.progress)

    def test_a_render_done_already_has_no_progress(self):
        self.job.hear("[render] draft.mp4 done already (delete it to render again)")
        self.assertIsNone(self.job.progress)

    def test_the_files_a_job_wrote(self):
        self.job.hear("  -> work/demo/04-edit.json")
        self.job.hear("  -> /elsewhere/demo/draft.mp4")
        self.assertEqual([Path(p).parts[-3:] for p in self.job.outputs],
                         [("work", "demo", "04-edit.json"), ("elsewhere", "demo", "draft.mp4")])

    def test_a_long_log_keeps_its_line_numbers(self):
        for i in range(5000):
            self.job.hear(f"line {i}")
        view = self.job.view(4990)
        self.assertEqual(view["log"], [f"line {i}" for i in range(4990, 5000)])
        self.assertEqual(view["next"], 5000)


class Api(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.engine = Engine(0, self.work, token="secret", make=stand_in)
        threading.Thread(target=self.engine.serve_forever, daemon=True).start()

    def tearDown(self):
        self.engine.jobs.close()
        self.engine.shutdown()
        self.engine.server_close()
        self.tmp.cleanup()

    def call(self, method, path, body=None, headers=None, token="secret"):
        c = http.client.HTTPConnection("127.0.0.1", self.engine.port, timeout=10)
        h = {"Authorization": f"Bearer {token}"} if token else {}
        h.update(headers or {})
        if body is not None:
            h["Content-Type"] = "application/json"
        c.request(method, path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        data = r.read()
        c.close()
        is_json = r.headers.get("Content-Type", "").startswith("application/json")
        return r.status, json.loads(data) if is_json else data, r.headers

    def until(self, job_id, *states):
        for _ in range(200):
            _, job, _ = self.call("GET", f"/jobs/{job_id}")
            if job["state"] in states:
                return job
            time.sleep(0.05)
        self.fail(f"job {job_id} never {states}: {job}")

    def test_no_token_no_answer(self):
        self.assertEqual(self.call("GET", "/projects", token=None)[0], 401)
        self.assertEqual(self.call("GET", "/projects", token="guess")[0], 401)
        self.assertEqual(self.call("GET", "/projects?token=secret", token=None)[0], 200)

    def test_the_status_says_when_the_mcp_last_called(self):
        self.assertIsNone(self.call("GET", "/status")[1]["mcp_last_seen"])
        self.call("GET", "/projects", headers={"X-Spark-Client": "mcp"})
        status = self.call("GET", "/status")[1]
        self.assertLessEqual(status["now"] - status["mcp_last_seen"], 5)

    def test_the_settings_read_and_changed(self):
        status, found, _ = self.call("GET", "/settings")
        self.assertEqual((status, found["settings"]["transcriber"]), (200, "auto"))
        status, found, _ = self.call("POST", "/settings", {"transcriber": "gemini"})
        self.assertEqual((status, found["settings"]["transcriber"], found["saved"]), (200, "gemini", ["transcriber"]))
        status, found, _ = self.call("POST", "/settings", {"transcriber": "openai"})
        self.assertEqual(status, 400)
        self.assertIn("transcriber must be one of", found["error"])
        self.assertEqual(self.call("GET", "/settings")[1]["settings"]["transcriber"], "gemini")
        self.assertNotIn("_settings.json", [p["slug"] for p in self.call("GET", "/projects")[1]])

    def test_another_host_is_refused(self):
        status, body, _ = self.call("GET", "/projects", headers={"Host": "evil.example:80"})
        self.assertEqual(status, 403)

    def test_a_preflight_needs_no_token(self):
        status, _, headers = self.call("OPTIONS", "/jobs", token=None)
        self.assertEqual(status, 204)
        self.assertIn("Authorization", headers["Access-Control-Allow-Headers"])

    def test_a_job_runs_and_says_what_it_did(self):
        status, job, _ = self.call("POST", "/jobs", {"kind": "ok", "args": {}})
        self.assertEqual(status, 201)
        job = self.until(job["id"], "done")
        self.assertEqual(job["stage"], "signals")
        self.assertEqual(job["log"], ["[signals] measuring", "  -> work/demo/01-signals.json"])
        self.assertEqual(self.call("GET", f"/jobs/{job['id']}?since=1")[1]["log"], ["  -> work/demo/01-signals.json"])

    def test_a_failed_job_says_why(self):
        _, job, _ = self.call("POST", "/jobs", {"kind": "fail", "args": {}})
        job = self.until(job["id"], "failed")
        self.assertEqual(job["error"], "Missing 03-codewords.json: run the stage before it first.")

    def test_a_job_refused_says_why(self):
        status, body, _ = self.call("POST", "/jobs", {"kind": "render"})
        self.assertEqual((status, body), (400, {"error": "no job 'render'"}))
        self.assertEqual(self.call("POST", "/jobs", None)[0], 400)

    @unittest.skipUnless(os.name == "posix", "process groups; Windows is HC-007c")
    def test_cancel_stops_the_job_and_what_it_started(self):
        _, job, _ = self.call("POST", "/jobs", {"kind": "slow", "args": {}})
        job = self.until(job["id"], "running")
        for _ in range(200):
            job = self.call("GET", f"/jobs/{job['id']}")[1]
            if job["stage"]:
                break
            time.sleep(0.05)
        grandchild = int(job["line"].split()[1])
        status, job, _ = self.call("POST", f"/jobs/{job['id']}/cancel")
        self.assertEqual((status, job["state"]), (200, "cancelled"))
        for _ in range(100):
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            self.fail("the job's own child outlived the cancel")

    def test_clean_waits_for_the_projects_jobs_and_for_an_export(self):
        (self.work / "demo").mkdir()
        _, job, _ = self.call("POST", "/jobs", {"kind": "slow", "args": {"slug": "demo"}})
        status, body, _ = self.call("POST", "/projects/demo/clean")
        self.assertEqual((status, body["error"]), (409, "a job of 'demo' is waiting or running: let it finish, or cancel it"))
        self.call("POST", f"/jobs/{job['id']}/cancel")
        status, body, _ = self.call("POST", "/projects/demo/clean")
        self.assertEqual(status, 400)
        self.assertTrue(body["error"].startswith("not exported yet"))
        self.assertEqual(self.call("POST", "/projects/nothing/clean")[0], 404)

    def test_one_job_at_a_time_in_order(self):
        _, first, _ = self.call("POST", "/jobs", {"kind": "slow", "args": {}})
        _, second, _ = self.call("POST", "/jobs", {"kind": "ok", "args": {}})
        self.until(first["id"], "running")
        self.assertEqual(self.call("GET", f"/jobs/{second['id']}")[1]["state"], "queued")
        self.assertEqual(self.call("POST", f"/jobs/{second['id']}/cancel")[1]["state"], "cancelled")
        self.call("POST", f"/jobs/{first['id']}/cancel")
        _, third, _ = self.call("POST", "/jobs", {"kind": "ok", "args": {}})
        self.until(third["id"], "done")
        self.assertIsNone(self.call("GET", f"/jobs/{second['id']}")[1]["started"])

    def test_projects_and_their_files(self):
        d = self.work / "demo"
        d.mkdir()
        (d / "04-edit.json").write_text(json.dumps({"stats": {"source": 60, "result": 50}, "pieces": [{}, {}],
                                                    "flags": []}))
        (d / "draft.mp4").write_bytes(bytes(range(256)) * 4)
        (self.work / "_usage.jsonl").write_text("{}")
        _, found, _ = self.call("GET", "/projects")
        self.assertEqual([p["slug"] for p in found], ["demo"])
        self.assertTrue(found[0]["stages"]["edit"] and found[0]["stages"]["draft"])
        self.assertFalse(found[0]["stages"]["final"])
        _, one, _ = self.call("GET", "/projects/demo")
        self.assertEqual(one["summary"]["edit"]["pieces"], 2)

        status, body, headers = self.call("GET", "/projects/demo/files/draft.mp4", headers={"Range": "bytes=10-19"})
        self.assertEqual((status, body), (206, bytes(range(10, 20))))
        self.assertEqual(headers["Content-Range"], "bytes 10-19/1024")
        self.assertEqual(headers["Content-Type"], "video/mp4")
        status, body, _ = self.call("GET", "/projects/demo/files/draft.mp4", headers={"Range": "bytes=-4"})
        self.assertEqual((status, body), (206, bytes(range(252, 256))))
        self.assertEqual(self.call("GET", "/projects/demo/files/draft.mp4", headers={"Range": "bytes=2000-"})[0], 416)
        self.assertEqual(len(self.call("GET", "/projects/demo/files/draft.mp4?token=secret", token=None)[1]), 1024)

    def test_the_covers_for_the_composer(self):
        # what the composer in the chat starts from, before there is a cover.json (no frames are read).
        from engine.yt import layout
        d = self.work / "demo"
        d.mkdir()
        (d / "01-signals.json").write_text(json.dumps({"video": "rec.mkv", "duration": 100.0, "width": 1920, "height": 1080,
                                                       "layout": layout(1920, 1080, False)}))
        status, found, _ = self.call("GET", "/projects/demo/cover")
        self.assertEqual(status, 200)
        self.assertEqual(found["covers"], [])
        self.assertEqual(found["blank"]["screen"], {"t": 30.0, "crop": None})
        self.assertIsNone(found["blank"]["face"])  # a screen alone
        self.assertEqual(found["blank"]["layout"], found["places"]["card"]["alone"])
        self.assertEqual((found["duration"], found["camera"], found["drawn"]), (100.0, False, []))
        self.assertEqual(self.call("GET", "/projects/nothing/cover")[0], 404)

    def test_nothing_outside_a_project_is_served(self):
        (self.work / "demo").mkdir()
        for path in ("/projects/demo/files/..%2F_usage.jsonl", "/projects/..%2F..%2Fetc/files/passwd",
                     "/projects/demo/files/missing.json", "/projects/_x"):
            with self.subTest(path=path):
                self.assertEqual(self.call("GET", path)[0], 404)


class Serve(unittest.TestCase):
    """`python3 -m engine serve` as the app starts it: its first line, _engine.json, and how it stops."""

    def start(self, *flags):
        import subprocess
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(__file__).resolve().parents[2]
        env = {**os.environ, "SPARK_WORK": self.tmp.name, "PYTHONUNBUFFERED": "1"}
        proc = subprocess.Popen([sys.executable, "-m", "engine", "serve", "--port", "0", *flags], cwd=root, env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        found = json.loads(proc.stdout.readline())
        self.assertEqual(json.loads((Path(self.tmp.name) / "_engine.json").read_text()), found)
        return proc

    def test_stops_when_stdin_closes(self):
        proc = self.start("--stop-with-stdin")
        proc.stdin.close()
        self.assertEqual(proc.wait(timeout=10), 0)
        self.assertFalse((Path(self.tmp.name) / "_engine.json").exists())

    def test_without_the_flag_stdin_closing_changes_nothing(self):
        proc = self.start()
        proc.stdin.close()
        with self.assertRaises(Exception):
            proc.wait(timeout=1)
        proc.terminate()  # SIGTERM; on Windows, TerminateProcess
        proc.wait(timeout=10)
        if sys.platform != "win32":
            self.assertFalse((Path(self.tmp.name) / "_engine.json").exists())


if __name__ == "__main__":
    unittest.main()
