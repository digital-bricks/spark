import http.client
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from engine.api import Engine
from engine.cut import BadEdit, apply, out_time, removed, transcript
from engine.yt import layout, whole_graph, within

SIGNALS = {"duration": 60.0, "until": 0.0, "fps": 30.0, "width": 3840, "height": 1080,
           "layout": layout(3840, 1080, False)}
EDIT = {"pieces": [{"start": 0.85, "end": 10.0, "source": "screen", "zoom": 1.0},
                   {"start": 12.0, "end": 20.0, "source": "camera", "zoom": 1.0},
                   {"start": 30.0, "end": 40.0, "source": "camera", "zoom": 1.08}],
        "dropped": [], "flags": [], "stats": {"source": 60.0, "result": 27.2, "cuts": 2, "unheard": 3.0,
                                              "presentations": 1}}


def spans(edit):
    return [[p["start"], p["end"], p["source"]] for p in edit["pieces"]]


class Operations(unittest.TestCase):
    def test_trim_drop_and_the_new_length(self):
        edit = apply(EDIT, SIGNALS, [{"op": "trim", "piece": 0, "start": 2}, {"op": "drop", "piece": 1}])
        self.assertEqual(spans(edit), [[2.0, 10.0, "screen"], [30.0, 40.0, "camera"]])
        self.assertEqual(edit["stats"]["result"], 18.0)
        self.assertEqual(edit["stats"]["cuts"], 1)
        self.assertEqual(edit["stats"]["presentations"], 1)  # the plan's own numbers are kept
        self.assertEqual(len(EDIT["pieces"]), 3)               # the cut list given is not touched

    def test_pieces_are_numbered_as_the_list_stands(self):
        edit = apply(EDIT, SIGNALS, [{"op": "drop", "piece": 0}, {"op": "drop", "piece": 0}])
        self.assertEqual(spans(edit), [[30.0, 40.0, "camera"]])

    def test_split_move_insert_zoom_source(self):
        edit = apply(EDIT, SIGNALS, [
            {"op": "split", "piece": 0, "at": 5},
            {"op": "move", "piece": 3, "to": 0},          # the 30–40 s piece first: a cold open
            {"op": "insert", "start": 22, "end": 25},     # back in source order: after 12–20
            {"op": "zoom", "piece": 1, "zoom": 1.5},
            {"op": "source", "piece": 3, "source": "screen"},
        ])
        self.assertEqual(spans(edit), [[30.0, 40.0, "camera"], [0.85, 5.0, "screen"], [5.0, 10.0, "screen"],
                                       [12.0, 20.0, "screen"], [22.0, 25.0, "screen"]])
        self.assertEqual(edit["pieces"][1]["zoom"], 1.5)
        self.assertEqual(edit["stats"]["cuts"], 3)  # 5.0 → 5.0 joins without a cut

    def test_speed_shortens_the_piece_in_the_cut_and_1_takes_it_off(self):
        edit = apply(EDIT, SIGNALS, [{"op": "speed", "piece": 2, "speed": 2}, {"op": "split", "piece": 2, "at": 35}])
        self.assertEqual([p.get("speed") for p in edit["pieces"]], [None, None, 2.0, 2.0])  # a split keeps it
        self.assertEqual(edit["stats"]["result"], 22.1)  # 9.15 + 8 + 10 / 2, to a tenth
        self.assertEqual(out_time(edit["pieces"], 37.0), 17.15 + 3.5)
        plain = apply(edit, SIGNALS, [{"op": "speed", "piece": 2, "speed": 1}])
        self.assertNotIn("speed", plain["pieces"][2])
        self.assertEqual(plain["pieces"][3]["speed"], 2.0)

    def test_all_or_nothing_and_which_operation_failed(self):
        bad = [
            [{"op": "drop", "piece": 3}],
            [{"op": "trim", "piece": 0}],
            [{"op": "trim", "piece": 0, "end": 0.5}],             # before its start
            [{"op": "trim", "piece": 2, "end": 61}],              # past the end of the recording
            [{"op": "split", "piece": 0, "at": 11}],
            [{"op": "insert", "start": 5, "end": 5.03}],          # under two frames
            [{"op": "zoom", "piece": 0, "zoom": 4}],
            [{"op": "speed", "piece": 0, "speed": 3}],
            [{"op": "speed", "piece": 0, "speed": 0.5}],             # slower is not offered
            [{"op": "speed", "piece": 0}],
            [{"op": "drop", "piece": True}],
            [{"op": "drop", "piece": 0}, {"op": "drop", "piece": 0}, {"op": "drop", "piece": 0}],
            [],
            "drop 0",
        ]
        for ops in bad:
            with self.subTest(ops=ops), self.assertRaises(BadEdit):
                apply(EDIT, SIGNALS, ops)
        with self.assertRaisesRegex(BadEdit, r"^operation 1 \(zoom\): zoom must be 1 to 3"):
            apply(EDIT, SIGNALS, [{"op": "drop", "piece": 0}, {"op": "zoom", "piece": 0, "zoom": 0.5}])

    def test_a_trim_or_a_drop_keeps_why_until_the_stretch_comes_back(self):
        edit = apply(EDIT, SIGNALS, [{"op": "trim", "piece": 0, "start": 2, "why": " a false start "},
                                     {"op": "drop", "piece": 1, "why": "said again at 0:31"},
                                     {"op": "zoom", "piece": 1, "zoom": 1.2}])
        self.assertEqual(edit["reasons"], [{"start": 0.85, "end": 2.0, "why": "a false start"},
                                           {"start": 12.0, "end": 20.0, "why": "said again at 0:31"}])
        back = apply(edit, SIGNALS, [{"op": "insert", "start": 14, "end": 16}])
        self.assertEqual([[r["start"], r["end"]] for r in back["reasons"]], [[0.85, 2.0], [12.0, 14.0], [16.0, 20.0]])
        self.assertNotIn("reasons", apply(EDIT, SIGNALS, [{"op": "drop", "piece": 0}]))  # no why, nothing kept
        for why in ("", "  ", 3, "x" * 201):
            with self.subTest(why=why), self.assertRaisesRegex(BadEdit, "why must be a few words"):
                apply(EDIT, SIGNALS, [{"op": "drop", "piece": 0, "why": why}])

    def test_no_camera_no_camera_pieces(self):
        screen_only = {**SIGNALS, "width": 1920, "layout": layout(1920, 1080, False)}
        with self.assertRaisesRegex(BadEdit, "no camera"):
            apply(EDIT, screen_only, [{"op": "insert", "start": 41, "end": 45, "source": "camera"}])


class ThroughTheCut(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        segments = [{"id": 0, "start": 1.0, "end": 4.0, "text": "First, open the terminal.", "role": "learner"},
                    {"id": 1, "start": 10.5, "end": 11.5, "text": "Cut that.", "role": "code", "code": "cut_that"},
                    {"id": 2, "start": 13.0, "end": 21.0, "text": "Now the name.", "role": "learner"}]
        (self.d / "03-codewords.json").write_text(json.dumps(
            {"segments": segments, "notes": [{"at": 15.0, "text": "zoom here"}], "markers": [], "flags": []}))
        (self.d / "04-edit.json").write_text(json.dumps(EDIT))
        (self.d / "01-signals.json").write_text(json.dumps(SIGNALS))  # no sounds: the segments' times say

    def tearDown(self):
        self.tmp.cleanup()

    def test_where_a_moment_lands_in_the_cut(self):
        self.assertEqual(out_time(EDIT["pieces"], 1.0), 0.15)
        self.assertEqual(out_time(EDIT["pieces"], 12.0), 9.15)
        self.assertIsNone(out_time(EDIT["pieces"], 11.0))

    def test_each_segment_says_how_much_is_kept_and_where(self):
        found = transcript(self.d)
        rows = {s["id"]: (s["role"], s["kept"], s["out"]) for s in found["segments"]}
        self.assertEqual(rows, {0: ("learner", 1.0, 0.15), 1: ("code", 0.0, None), 2: ("learner", 0.88, 10.15)})
        self.assertEqual(found["segments"][1]["code"], "cut_that")

    def test_a_stretch_of_it(self):
        found = transcript(self.d, start=10, end=14)
        self.assertEqual([s["id"] for s in found["segments"]], [1, 2])
        self.assertEqual(found["notes"], [])
        self.assertEqual([[r["start"], r["end"]] for r in found["removed"]], [[10.0, 12.0]])

    def test_what_the_cut_takes_out_and_why(self):
        found = transcript(self.d)["removed"]
        self.assertEqual([(r["start"], r["end"], r["kind"]) for r in found],
                         [(0.0, 0.85, "pause"), (10.0, 12.0, "code"), (20.0, 30.0, "edit"), (40.0, 60.0, "pause")])
        self.assertEqual(found[1]["reason"], "Code word: \u201cCut that.\u201d")
        self.assertEqual(found[1]["segments"], [1])
        self.assertEqual(found[2]["reason"], "Words taken out, no reason given")  # "Now the name." runs to 21 s
        self.assertEqual(found[0]["reason"], "Silence before you start")
        self.assertEqual(found[3]["reason"], "Silence after you finish")
        self.assertEqual([r["out"] for r in found], [0.0, 9.15, 17.15, None])  # where the cut goes on from

    def test_the_measured_sounds_say_what_was_heard(self):
        segments = [{"id": 0, "start": 0.0, "end": 12.0, "text": "A long one, with a pause in it.", "role": "learner"},
                    {"id": 1, "start": 25.0, "end": 26.0, "text": "Say that again.", "role": "code",
                     "code": "say_again"},
                    {"id": 2, "start": 21.0, "end": 24.5, "text": "The first take.", "role": "cut", "why": "say again"}]
        edit = {**EDIT, "reasons": [{"start": 41.0, "end": 45.0, "why": "a tangent"}]}
        sounds = [[1.0, 9.9], [12.1, 19.9], [21.2, 24.4], [25.1, 25.9], [33.0, 39.0], [50.0, 50.4]]
        found = removed(segments, edit, 60.0, sounds=sounds)
        # 10–12 s is inside segment 0's times, but nothing was heard there: a pause, not words taken out.
        self.assertEqual([(r["start"], r["kind"]) for r in found], [(0.0, "pause"), (10.0, "pause"),
                                                                    (20.0, "take"), (40.0, "sound")])
        self.assertEqual(found[2]["reason"], "A take you said again (\u201cSay that again.\u201d)")
        self.assertEqual(found[2]["segments"], [1, 2])
        self.assertEqual(found[3]["reason"], "A sound with no words; a tangent")


class Ranges(unittest.TestCase):
    def test_a_draft_of_a_stretch_clips_the_pieces(self):
        self.assertEqual([[p["start"], p["end"]] for p in within(EDIT["pieces"], 5, 15, 30.0)],
                         [[5, 10.0], [12.0, 15]])
        self.assertEqual(within(EDIT["pieces"], 10.01, 11.9, 30.0), [])


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class Frames(unittest.TestCase):
    """A real 4 s recording, screen and camera side by side, through the API."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.work = Path(cls.tmp.name)
        video = cls.work / "rec.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x180:r=30:d=4",
                        "-f", "lavfi", "-i", "sine=d=4", "-c:v", "mpeg4", "-c:a", "aac", "-shortest", str(video)],
                       check=True)
        d = cls.work / "demo"
        d.mkdir()
        signals = {**SIGNALS, "video": str(video), "duration": 4.0, "width": 640, "height": 180,
                   "layout": layout(640, 180, False), "sample_rate": 44100, "video_start": 0.0, "audio_start": 0.0}
        (d / "01-signals.json").write_text(json.dumps(signals))
        (d / "04-edit.json").write_text(json.dumps(
            {**EDIT, "pieces": [{"start": 0.0, "end": 3.0, "source": "screen", "zoom": 1.0}]}))
        cls.engine = Engine(0, cls.work, token="secret")
        threading.Thread(target=cls.engine.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.engine.jobs.close()
        cls.engine.shutdown()
        cls.engine.server_close()
        cls.tmp.cleanup()

    def call(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.engine.port, timeout=30)
        c.request(method, path, json.dumps(body) if body is not None else None, {"Authorization": "Bearer secret"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, r.headers.get("Content-Type"), data

    def size(self, jpeg: bytes) -> tuple[int, int]:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0",
                              "-i", "-"], input=jpeg, capture_output=True, check=True).stdout
        w, h = out.decode().strip().split(",")
        return int(w), int(h)

    def test_a_frame_of_the_screen_the_camera_or_a_region(self):
        status, kind, jpeg = self.call("GET", "/projects/demo/frame?t=1.5")
        self.assertEqual((status, kind), (200, "image/jpeg"))
        self.assertEqual(self.size(jpeg), (320, 180))
        self.assertEqual(self.size(self.call("GET", "/projects/demo/frame?t=1.5&source=full")[2]), (640, 180))
        self.assertEqual(self.size(self.call("GET", "/projects/demo/frame?t=1&source=camera&crop=0,0,160,90")[2]),
                         (160, 90))
        self.assertEqual(self.call("GET", "/projects/demo/frame?t=9")[0], 400)
        self.assertEqual(self.call("GET", "/projects/demo/frame?t=1&crop=0,0,400,90")[0], 400)

    def test_a_contact_sheet(self):
        status, _, jpeg = self.call("GET", "/projects/demo/sheet?every=0.5&end=3.5")
        self.assertEqual(status, 200)
        self.assertEqual(self.size(jpeg), (5 * 384, 2 * 216))  # 7 frames, 5 a row
        self.assertEqual(self.size(self.call("GET", "/projects/demo/sheet?times=2")[2]), (384, 216))
        self.assertEqual(self.call("GET", "/projects/demo/sheet?every=0.1")[0], 400)  # 40 frames

    def test_the_recording_itself_for_what_the_cut_takes_out(self):
        status, kind, body = self.call("GET", "/projects/demo/recording")
        self.assertEqual((status, kind), (200, "video/mp4"))
        self.assertEqual(body, (self.work / "rec.mp4").read_bytes())
        (self.work / "elsewhere").mkdir()
        signals = json.loads((self.work / "demo" / "01-signals.json").read_text())
        (self.work / "elsewhere" / "01-signals.json").write_text(json.dumps({**signals, "video": "/nowhere/rec.mkv"}))
        status, _, body = self.call("GET", "/projects/elsewhere/recording")
        self.assertEqual((status, json.loads(body)["error"]), (404, "the recording of 'elsewhere' is no longer at /nowhere/rec.mkv"))

    def test_whether_the_draft_is_this_cut(self):
        d = self.work / "demo"
        signals, edit = json.loads((d / "01-signals.json").read_text()), json.loads((d / "04-edit.json").read_text())
        (d / "draft.mp4").write_bytes(b"")
        self.addCleanup(lambda: [(d / n).unlink(missing_ok=True) for n in ("draft.mp4", "draft-filter.txt")])
        project = lambda: json.loads(self.call("GET", "/projects/demo")[2])["summary"]
        self.assertNotIn("draft", project())  # no graph beside it: a render that never finished
        (d / "draft-filter.txt").write_text(whole_graph(signals, edit, True))
        self.assertEqual(project()["draft"], {"current": True})
        (d / "draft-filter.txt").write_text(whole_graph(signals, {**edit, "pieces": edit["pieces"][:1] + [
            {"start": 3.2, "end": 3.9, "source": "screen", "zoom": 1.0}]}, True))
        self.assertEqual(project()["draft"], {"current": False})

    def test_the_cut_list_edited_over_http(self):
        status, _, body = self.call("POST", "/projects/demo/cut", {"ops": [{"op": "trim", "piece": 0, "end": 2.5}]})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["stats"]["result"], 2.5)
        saved = json.loads((self.work / "demo" / "04-edit.json").read_text())
        self.assertEqual(saved["pieces"][0]["end"], 2.5)
        status, _, body = self.call("POST", "/projects/demo/cut", {"ops": [{"op": "drop", "piece": 0}]})
        self.assertEqual((status, json.loads(body)["error"]), (400, "that leaves nothing of the video"))
        self.assertEqual(json.loads(self.call("GET", "/projects/demo/cut")[2])["pieces"][0]["end"], 2.5)
        self.assertEqual(self.call("GET", "/projects/demo/transcript")[0], 404)


if __name__ == "__main__":
    unittest.main()
