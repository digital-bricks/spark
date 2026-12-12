import array
import http.client
import json
import math
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from engine import dub
from engine.dub import (SAMPLE_RATE, assemble, budget_for, burned, captions, choose_joins, lines_of, over_budget,
                        readable, retime, speech_level, stale, write_wav)
from engine.api import Engine
from engine.tests.test_publish import piece, said
from engine.yt import layout, whole_graph


def tone(seconds, level=8000, freq=220):
    return array.array("h", (int(level * math.sin(2 * math.pi * freq * i / SAMPLE_RATE))
                             for i in range(int(seconds * SAMPLE_RATE)))).tobytes()


def silence(seconds):
    return bytes(int(seconds * SAMPLE_RATE) * 2)


class Script(unittest.TestCase):
    """What the viewer hears, line by line, in the final's time."""

    def test_a_line_per_segment_the_viewer_hears_through_the_cut(self):
        found = [said(0, 4, "aaa bbb ccc ddd", id=0), said(4, 5, "cut that", role="code", code="cut_that", id=1),
                 said(10, 12, "eee fff", id=2, onscreen="Save"), said(12, 14, "a demo", id=3, keep=True)]
        lines = lines_of(found, [piece(0, 2), piece(10, 14)])
        self.assertEqual([(x["segment"], x["heard"], x["start"], x["end"]) for x in lines],
                         [(0, "aaa bbb", 0, 2), (2, "eee fff", 2, 4), (3, "a demo", 4, 6)])
        self.assertEqual([x["id"] for x in lines], [0, 1, 2])
        self.assertEqual((lines[1]["onscreen"], lines[2]["keep"]), ("Save", True))

    def test_a_segment_the_cut_goes_through_is_two_lines_and_a_teaser_is_dubbed_twice(self):
        found = [said(0, 4, "aaa bbb ccc ddd", id=0)]
        lines = lines_of(found, [piece(2, 3), piece(0, 1), piece(3, 4)])  # a teaser, then the pieces
        self.assertEqual([(x["heard"], x["start"]) for x in lines], [("ccc", 0), ("aaa", 1), ("ddd", 2)])
        self.assertEqual(len({x["run"] for x in lines}), 3)

    def test_the_budget_follows_the_pair(self):
        english = "x" * 40
        self.assertEqual(budget_for(english, 60, ("en", "fr")), 50)  # 25% longer, the slot is no limit
        self.assertEqual(budget_for(english, 2, ("en", "fr")), 38)   # the slot (29) is under the floor, 95%
        self.assertEqual(budget_for(english, 60, ("fr", "en")), 38)  # English runs shorter: the floor

    def test_over_budget_is_15_percent_over(self):
        line = {"keep": False, "budget": 100}
        self.assertEqual(over_budget([{**line, "chars": 114}, {**line, "chars": 116}, {**line, "chars": 300, "keep": True}]),
                         [{**line, "chars": 116}])


class Retime(unittest.TestCase):
    def test_each_line_takes_the_time_its_first_words_are_said(self):
        lines = [{"id": 0, "heard": "Open the terminal.", "start": 0.0, "end": 3.0},
                 {"id": 1, "heard": "Then type the command.", "start": 3.0, "end": 6.0},
                 {"id": 2, "heard": "Zzz unmatched words here.", "start": 6.0, "end": 8.0},
                 {"id": 3, "heard": "And press return.", "start": 8.0, "end": 10.0}]
        timing = [{"start": 0.5, "end": 2.5, "text": "open the terminal"},
                  {"start": 4.0, "end": 6.0, "text": "then type the command"},
                  {"start": 9.0, "end": 10.5, "text": "and press return"}]
        out = retime(lines, timing, 12.0)
        self.assertEqual([x["start"] for x in out[:2] + out[3:]], [0.5, 4.0, 9.0])
        self.assertTrue(4.0 < out[2]["start"] < 9.0)  # placed between its anchored neighbours
        self.assertEqual([x["heard"] for x in out], [x["heard"] for x in lines])

    def test_nothing_matched_leaves_the_lines(self):
        lines = [{"id": 0, "heard": "hello", "start": 1.0, "end": 2.0}]
        self.assertEqual(retime(lines, [], 5.0), lines)


class Joins(unittest.TestCase):
    def test_the_pauses_nearest_the_expected_joins_are_chosen_together(self):
        gaps = [(1.0, 1.2), (2.9, 3.6), (4.0, 4.1), (6.8, 7.5)]
        self.assertEqual(choose_joins(gaps, [3.0, 7.0], 10.0), [3.25, 7.15])
        self.assertIsNone(choose_joins(gaps[:1], [3.0, 7.0], 10.0))  # fewer pauses than joins


class Assemble(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dd = Path(self.tmp.name)
        (self.dd / "tts").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def line(self, i, start, end, **more):
        return {"id": i, "start": start, "end": end, "heard": "x", "dub": "un deux trois", "keep": False,
                "mute": False, **more}

    def test_lines_kept_audio_and_mute(self):
        write_wav(self.dd / "tts" / "seg-000.wav", tone(1.0, level=2000))
        write_wav(self.dd / "tts" / "seg-002.wav", tone(1.0))
        original = silence(4) + tone(1, freq=440) + silence(3)  # the demonstration audio at 4–5 s
        script = [self.line(0, 0.5, 3.0), self.line(1, 3.0, 4.0, mute=True), self.line(2, 6.0, 8.0),
                  self.line(3, 4.0, 5.0, keep=True, dub="")]
        script.sort(key=lambda s: s["start"])
        track, placed, warnings = assemble(self.dd, script, original, 8.0)
        self.assertEqual(len(track), 8 * SAMPLE_RATE * 2)
        # the line after kept audio waits SEGMENT_GAP after it: the kept audio runs to the line's moment
        self.assertEqual([(p["id"], p["start"], p["tempo"]) for p in placed], [(0, 0.5, 1.0), (2, 6.08, 1.0)])
        at = lambda a, b: track[int(a * SAMPLE_RATE) * 2:int(b * SAMPLE_RATE) * 2]
        self.assertEqual(speech_level(at(0, 0.5)), 0.0)
        self.assertEqual(speech_level(at(3.0, 4.0)), 0.0)          # mute: silence
        self.assertGreater(speech_level(at(4.1, 4.9)), 0.0)        # the final's own sound, kept
        quiet, loud = speech_level(at(0.6, 1.4)), speech_level(at(6.1, 6.9))
        self.assertAlmostEqual(quiet / loud, 1.0, delta=0.05)      # both brought to the narration level
        self.assertEqual(warnings, [])

    def test_a_line_too_long_is_sped_up_then_pushes_the_next(self):
        write_wav(self.dd / "tts" / "seg-000.wav", tone(4.0))
        write_wav(self.dd / "tts" / "seg-001.wav", tone(1.0))
        script = [self.line(0, 0.0, 2.0), self.line(1, 2.0, 6.0)]
        track, placed, warnings = assemble(self.dd, script, silence(8), 8.0)
        self.assertEqual(placed[0]["tempo"], dub.MAX_TEMPO)
        self.assertAlmostEqual(placed[0]["end"], 4.0 / dub.MAX_TEMPO, delta=0.1)  # atempo's output runs a little long
        self.assertAlmostEqual(placed[1]["start"], placed[0]["end"] + dub.SEGMENT_GAP, delta=0.01)
        self.assertEqual(warnings, [])  # 1.2 s late: under MAX_DELAY

    def test_a_line_without_a_voice_is_said(self):
        _, placed, warnings = assemble(self.dd, [self.line(0, 0.0, 2.0)], silence(3), 3.0)
        self.assertEqual((placed, warnings), ([], ["#0 has no voice yet: silent"]))

    def test_captions_of_the_dub_where_it_is_said(self):
        script = [self.line(0, 0, 3, dub="Ouvrez le terminal."), self.line(1, 3, 6, dub="Soumis au R G P D ?")]
        placed = [{"id": 0, "start": 0.5, "end": 2.0}, {"id": 1, "start": 4.0, "end": 5.5}]
        found = captions(script, placed, 6.0, "fr")
        self.assertEqual([(c["start"], c["lines"]) for c in found],
                         [(0.5, ["Ouvrez le terminal."]), (4.0, ["Soumis au RGPD\u00a0?"])])
        graph = burned(found, 1920, 1080)
        self.assertEqual(graph.count("drawtext="), 2)
        self.assertIn("fontsize=50", graph)
        self.assertIn("enable='gte(t,4.000)*lt(t,5.500)'", graph)


class Readable(unittest.TestCase):
    """The words the voice was given, as a reader wants them (the earlier tool's subs.py)."""

    def test_french(self):
        cases = {
            "soumis au R G P D, et trente pour cent des formateurs": "soumis au RGPD, et 30\u00a0% des formateurs",
            "en mille neuf cent cinquante-quatre, quatre-vingt-dix-neuf apprenants": "en 1954, 99 apprenants",
            "mille fois, Quatre sur vingt, dix-neuf sur vingt, deux trois": "mille fois, Quatre sur vingt, 19 sur 20, deux trois",
            "Vraiment ? Oui : « bonjour »": "Vraiment\u00a0? Oui\u00a0: «\u00a0bonjour\u00a0»",
            "de dix à vingt pour cent": "de 10 à 20\u00a0%",
        }
        for said, read in cases.items():
            with self.subTest(said=said):
                self.assertEqual(readable(said, "fr"), read)

    def test_english(self):
        cases = {
            "the A P I and the G D P R, thirty percent": "the API and the GDPR, 30%",
            "in nineteen fifty-four, ninety-nine learners": "in 1954, 99 learners",
            "a hundred times, four out of twenty, nineteen out of twenty, two three": "a hundred times, four out of twenty, 19 out of 20, two three",
            "from ten to twenty per cent": "from 10 to 20%",
            "twelve thousand five hundred people in two thousand and twenty-six": "12,500 people in 2026",
            "one hundred and five, seven, twenty, forty-two and nine": "105, seven, twenty, 42 and nine",
            "bread and twenty-one eggs, a thousand words": "bread and 21 eggs, a thousand words",
            "the nineteen eighties, in twenty twelve, eleven twelve": "the 1980s, in 2012, eleven twelve",
        }
        for said, read in cases.items():
            with self.subTest(said=said):
                self.assertEqual(readable(said, "en"), read)


class Stale(unittest.TestCase):
    def test_a_final_rendered_again_is_another_dub(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "demo"
            (d / "dub-fr").mkdir(parents=True)
            final = d / "demo.mp4"
            final.write_bytes(b"final")
            self.assertIsNone(stale(d, "fr"))  # no dub yet
            (d / "dub-fr" / "00-source.json").write_text(json.dumps({"final": dub.final_print(final)}))
            self.assertIsNone(stale(d, "fr"))
            final.write_bytes(b"another final")
            self.assertEqual(stale(d, "fr"), "the final has been rendered again since")


class Routes(unittest.TestCase):
    """The review stop over the API: start a dub, read its script, correct it, voice it."""
    signals = {"video": "rec.mkv", "duration": 120.0, "until": 0.0, "fps": 30.0, "sample_rate": 48000,
               "video_start": 0.0, "audio_start": 0.0, "layout": layout(1920, 1080, False)}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.d = self.work / "demo"
        self.d.mkdir()
        self.edit = {"pieces": [piece(0, 40)]}
        (self.d / "01-signals.json").write_text(json.dumps(self.signals))
        (self.d / "04-edit.json").write_text(json.dumps(self.edit))
        # Any job, run as nothing: the routes are what is tested, not dub.py's run.
        anything = lambda kind, args, work: ([sys.executable, "-c", "pass"], args["slug"], args)
        self.engine = Engine(0, self.work, token="secret", make=anything)
        threading.Thread(target=self.engine.serve_forever, daemon=True).start()

    def tearDown(self):
        self.engine.jobs.close()
        self.engine.shutdown()
        self.engine.server_close()
        self.tmp.cleanup()

    def call(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.engine.port, timeout=10)
        c.request(method, path, json.dumps(body) if body is not None else None, {"Authorization": "Bearer secret"})
        r = c.getresponse()
        data = json.loads(r.read())
        c.close()
        return r.status, data

    def script(self):
        dd = self.d / "dub-fr"
        (dd / "tts").mkdir(parents=True)
        (dd / "00-source.json").write_text(json.dumps({"final": dub.final_print(self.d / "demo.mp4"), "duration": 40}))
        lines = [{"id": 0, "start": 0, "end": 4, "heard": "Open the terminal.", "dub": "Ouvrez le terminal.",
                  "onscreen": "", "keep": False, "mute": False, "budget": 22, "chars": 19},
                 {"id": 1, "start": 4, "end": 8, "heard": "Then type.", "dub": "Puis tapez.", "onscreen": "",
                  "keep": False, "mute": False, "budget": 12, "chars": 11}]
        (dd / "02-script.json").write_text(json.dumps(lines))
        write_wav(dd / "tts" / "seg-000.wav", tone(0.5))
        (dd / "tts" / "spoken.json").write_text(json.dumps({"0": "Ouvrez le terminal."}))

    def test_a_dub_needs_the_final_as_the_cut_stands(self):
        self.assertEqual(self.call("POST", "/projects/demo/dub", {"lang": "fr"})[0], 409)  # no final
        (self.d / "demo.mp4").write_bytes(b"final")
        (self.d / "demo-filter.txt").write_text("another cut")
        status, found = self.call("POST", "/projects/demo/dub", {"lang": "fr"})
        self.assertEqual(status, 409)
        self.assertIn("render the final again", found["error"])
        (self.d / "demo-filter.txt").write_text(whole_graph(self.signals, self.edit, False))
        self.assertEqual(self.call("POST", "/projects/demo/dub", {"lang": "de"})[0], 400)
        self.assertEqual(self.call("POST", "/projects/demo/dub", {"lang": "fr", "voice": "Kore"})[0], 400)
        self.assertEqual(self.call("GET", "/projects/demo/dub/fr")[0], 404)
        self.script()
        (self.d / "demo.mp4").write_bytes(b"the final made again")
        status, found = self.call("POST", "/projects/demo/dub", {"lang": "fr"})
        self.assertEqual(status, 409)
        self.assertIn("again: true", found["error"])

    def test_the_script_read_corrected_and_voiced(self):
        (self.d / "demo.mp4").write_bytes(b"final")
        self.script()
        status, found = self.call("GET", "/projects/demo/dub/fr")
        self.assertEqual((status, found["stage"], found["to_voice"], found["over_budget"], found["stale"]),
                         (200, "voicing", [1], [], None))
        self.assertEqual(self.call("GET", "/projects/demo")[1]["summary"]["dubs"],
                         {"fr": {"script": True, "dubbed": False, "stale": None}})
        refused = [{"lines": []}, {"lines": [{"id": 9, "dub": "x"}]}, {"lines": [{"id": 0, "start": 3}]},
                   {"lines": [{"id": 0, "dub": 3}]}, {"lines": [{"id": 0, "keep": "yes"}]},
                   {"lines": [{"id": 0, "keep": True, "mute": True}]}]
        for body in refused:
            with self.subTest(body=body):
                self.assertEqual(self.call("POST", "/projects/demo/dub/fr", body)[0], 400)
        status, found = self.call("POST", "/projects/demo/dub/fr",
                                  {"lines": [{"id": 0, "dub": "  Ouvrez   donc le terminal, maintenant.  "}]})
        self.assertEqual(status, 200)
        self.assertEqual((found["lines"][0]["dub"], found["lines"][0]["chars"]), ("Ouvrez donc le terminal, maintenant.", 36))
        self.assertEqual((found["to_voice"], found["over_budget"]), ([0, 1], [0]))  # changed: voiced again
        status, job = self.call("POST", "/projects/demo/dub/fr/speak", {"voice": "Nobody"})
        self.assertEqual(status, 400)
        status, job = self.call("POST", "/projects/demo/dub/fr/speak", {"voice": "Kore", "subtitled": True})
        self.assertEqual((status, job["kind"], job["args"]),
                         (201, "dub-speak", {"slug": "demo", "lang": "fr", "voice": "Kore", "subtitled": True}))

    def test_export_copies_a_dub_of_this_final_and_clean_takes_its_sound(self):
        from engine.publish import clean, export
        (self.d / "demo.mp4").write_bytes(b"final")
        (self.d / "demo-filter.txt").write_text(whole_graph(self.signals, self.edit, False))
        self.script()
        for name in ("demo.fr.mp4", "demo.fr.m4a", "demo.fr.srt", "demo.fr.vtt"):
            (self.d / name).write_text(name)
        elsewhere = tempfile.TemporaryDirectory()  # outside the work folder, as export wants
        self.addCleanup(elsewhere.cleanup)
        out = Path(elsewhere.name) / "out"
        found = export(self.d, self.signals, self.edit, str(out))
        self.assertTrue({"demo.fr.mp4", "demo.fr.m4a", "demo.fr.srt", "demo.fr.vtt"} <= set(found["files"]))
        done = clean(self.d)
        self.assertIn("dub-fr/tts/seg-000.wav", done["deleted"])
        self.assertTrue((self.d / "dub-fr" / "02-script.json").exists())
        self.assertFalse((self.d / "demo.fr.mp4").exists())  # exported, so deleted with the final's other copies
        (self.d / "demo.fr.mp4").write_text("dubbed")
        (self.d / "demo.mp4").write_bytes(b"the final made again")  # the dub is of the final before
        (self.d / "demo-filter.txt").write_text(whole_graph(self.signals, self.edit, False))
        found = export(self.d, self.signals, self.edit, str(out))
        self.assertIn("the fr dub is not copied: the final has been rendered again since; dub it again", found["notes"])


if __name__ == "__main__":
    unittest.main()
