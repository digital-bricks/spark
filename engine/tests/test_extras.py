import http.client
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from engine import publish
from engine.api import Engine
from engine.cut import BadEdit, transcript
from engine.extras import (FONT, MAX_SHORT, SHORT, cap_height, caption_filters, caption_groups, check_short,
                           check_end_screen, check_teaser, encode, end_screen_graph, final_range, fit, frames,
                           label_filters, seek, short_graph, stack_boxes, teaser_graph, teaser_length,
                           teaser_seeks, text_width,
                           with_end_screen, with_teaser)
from engine.yt import filter_graph, layout, whole_graph, whole_seeks

SIGNALS = {"video": "rec.mkv", "duration": 762.9, "until": 0.0, "fps": 30.0, "sample_rate": 48000,
           "video_start": 0.044, "audio_start": 0.0, "width": 3840, "height": 1080, "layout": layout(3840, 1080, False)}
SCREEN_ONLY = {**SIGNALS, "width": 1920, "layout": layout(1920, 1080, False)}
# 2026-10-23's teaser, as make_teaser takes it.
TEASER = {"ranges": [{"start": 224.5, "end": 229.96}, {"start": 229.96, "end": 236.9, "speed": 2}],
          "zoom": [400, 65, 1300, 731]}


def piece(start, end, source="screen", **more):
    return {"start": start, "end": end, "source": source, "zoom": 1.0, **more}


def word(text, start, end, run=0):
    return {"text": text, "start": start, "end": end, "run": run}


class Text(unittest.TestCase):
    """The font's own widths, read from the file."""

    def test_widths_add_up_and_a_wide_letter_is_wider(self):
        self.assertGreater(text_width("WW", 52), text_width("ii", 52) * 2)
        self.assertAlmostEqual(text_width("a b", 52), text_width("a", 52) + text_width(" ", 52) + text_width("b", 52))
        self.assertAlmostEqual(text_width("Hello", 104), 2 * text_width("Hello", 52))
        self.assertGreater(text_width("…", 52), 0)

    def test_the_cap_height_of_inter(self):
        self.assertEqual(cap_height(2048), 1490)  # Inter's OS/2 sCapHeight, at its 2048 units to the em

    def test_the_font_and_its_licence_are_in_the_repo(self):
        self.assertTrue(FONT.is_file())
        self.assertIn("SIL Open Font License", (FONT.parent / "Inter-OFL.txt").read_text())


class Shapes(unittest.TestCase):
    def test_a_region_is_widened_to_the_shape_about_its_middle(self):
        self.assertEqual(fit([0, 0, 1920, 1080], [400, 65, 1300, 731], 16 / 9), [400, 64, 1300, 732])
        self.assertEqual(fit([0, 0, 1920, 1080], [800, 400, 400, 400], 16 / 9), [644, 400, 712, 400])

    def test_at_the_edge_it_moves_in_and_where_it_cant_grow_it_narrows(self):
        self.assertEqual(fit([0, 0, 1920, 1080], [1800, 900, 120, 180], 16 / 9), [1600, 900, 320, 180])
        # 9:16 of a region 700 wide: 1244 tall would leave the picture, so it keeps 1080 and narrows to 608.
        self.assertEqual(fit([0, 0, 1920, 1080], [560, 120, 700, 900], 9 / 16), [606, 0, 608, 1080])

    def test_a_stack_the_screen_on_top_the_camera_below(self):
        screen, camera, top = stack_boxes(SIGNALS, None)
        self.assertEqual(top, 608)                       # 16:9 across 1080
        self.assertEqual(screen, [0, 0, 1920, 1080])
        self.assertEqual(camera, [1920 + 515, 0, 890, 1080])  # 1080:1312, the middle of the camera
        _, camera, _ = stack_boxes(SIGNALS, None, [1567, 0, 2, 1080])  # the creator right of the middle (001)
        self.assertEqual(camera, [1920 + 1030, 0, 890, 1080])
        _, _, top = stack_boxes(SIGNALS, [0, 0, 600, 900])  # a tall region: square at most
        self.assertEqual(top, 1080)
        with self.assertRaisesRegex(BadEdit, "needs the camera"):
            stack_boxes(SCREEN_ONLY, None)


class Teaser(unittest.TestCase):
    def test_2026_10_23s_teaser(self):
        t = check_teaser(TEASER, SIGNALS)
        self.assertEqual(t["ranges"][1], {"start": 229.96, "end": 236.9, "speed": 2.0})
        self.assertEqual((t["zoom"], t["label"], t["source"]), ([400, 64, 1300, 732], "COMING UP…", "screen"))
        self.assertAlmostEqual(teaser_length(t, 30.0), 8.93, places=2)
        self.assertEqual(check_teaser({"ranges": [[10, 13]], "speed": 1.5}, SIGNALS)["ranges"],
                         [{"start": 10.0, "end": 13.0, "speed": 1.5}])

    def test_what_a_teaser_may_not_be(self):
        refused = [
            ({"ranges": [[10, 14]], "speed": 3}, "speed must be 1 to 2"),
            ({"ranges": [{"start": 10, "end": 14, "speed": 0.5}]}, "range 1: speed"),
            ({"ranges": [[10, 30]]}, "lasts 20.0 s: 2 to 15 s"),
            ({"ranges": [[10, 30]], "speed": 2}, None),          # 20 s at 2× is 10 s: fine
            ({"ranges": [[10, 11]]}, "lasts 1.0 s"),
            ({"ranges": [[800, 805]]}, "not inside the recording"),
            ({"ranges": []}, "ranges must be a list"),
            ({"ranges": [[10, 14]], "zoom": [1800, 0, 400, 200]}, "not inside the screen"),
            ({"ranges": [[10, 14]], "source": "camera"}, None),
            ({"ranges": [[10, 14]], "label": "x" * 41}, "40 characters"),
            ({"ranges": [[10, 14]], "music": True}, "takes no music"),
        ]
        for spec, why in refused:
            with self.subTest(spec=spec):
                if why is None:
                    check_teaser(spec, SIGNALS)
                    continue
                with self.assertRaisesRegex(BadEdit, why):
                    check_teaser(spec, SIGNALS)
        with self.assertRaisesRegex(BadEdit, "no camera"):
            check_teaser({"ranges": [[10, 14]], "source": "camera"}, SCREEN_ONLY)

    def test_its_graph_speeds_the_picture_and_the_sound_alike_and_cuts_them_on_the_same_frames(self):
        lines = teaser_graph(SIGNALS, check_teaser(TEASER, SIGNALS))
        self.assertIn("crop=1300:732:400:64,scale=1920:1080", lines[0])
        self.assertIn("setpts=(PTS-STARTPTS)/2,fps=30", lines[2])
        self.assertIn("atempo=2", lines[3])
        self.assertNotIn("atempo", lines[1])
        for i, (v, a) in enumerate(((lines[0], lines[1]), (lines[2], lines[3]))):
            f0, f1 = map(int, re.search(r"start_frame=(\d+):end_frame=(\d+)", v).groups())
            s0, s1 = map(int, re.search(r"start_sample=(\d+):end_sample=(\d+)", a).groups())
            self.assertEqual((s1 - s0) * 30, (f1 - f0) * 48000)
            # loudnorm's 192 kHz must never reach back past the cut, which counts the recording's samples
            self.assertIn(f"[{i}:a]aformat=sample_rates=48000,atrim", a)  # each range from its own input
        self.assertIn("fade=t=out:st=8.633:d=0.3", lines[-2])
        self.assertIn("afade=t=out:st=8.633:d=0.3[ta]", lines[-1])
        self.assertTrue(lines[-2].endswith("[tv]"))

    def test_the_label_panel_fits_its_text_and_scales_with_the_picture(self):
        panel = label_filters("COMING UP…", 1080)
        width = int(re.search(r"drawbox=x=56:y=56:w=(\d+):h=96", panel).group(1))
        self.assertEqual(width, round(34 + text_width("COMING UP…", 52) + 34))
        self.assertIn("text='COMING UP…'", panel)
        self.assertIn("y_align=baseline", panel)
        self.assertIn("drawbox=x=28:y=28", label_filters("COMING UP…", 540))  # the draft's
        self.assertEqual(label_filters("", 1080), "")

    def test_the_final_plays_it_first_in_the_same_encode(self):
        edit = {"pieces": [piece(1.0, 5.0), piece(8.0, 12.0, "camera")]}
        graph = filter_graph(SIGNALS, edit["pieces"], False)
        self.assertEqual(with_teaser(SIGNALS, edit, graph, False), graph)  # none: nothing changes
        both = with_teaser(SIGNALS, {**edit, "teaser": check_teaser(TEASER, SIGNALS)}, graph, False)
        self.assertEqual(both.count("[v]"), 1)
        self.assertEqual(both.count("[a]"), 1)
        self.assertIn("concat=n=2:v=1:a=1[mv][joined]", both)
        self.assertIn("aresample=48000[ma]", both)
        self.assertTrue(both.endswith("[tv][ta][mv][ma]concat=n=2:v=1:a=1[v][a]"))
        draft = with_teaser(SIGNALS, {**edit, "teaser": check_teaser(TEASER, SIGNALS)},
                            filter_graph(SIGNALS, edit["pieces"], True), True)
        self.assertIn("scale=960:540", draft.split("[mv]")[1])  # the teaser at the draft's size, its clock burned in
        self.assertIn("pts\\:hms", draft.split("[mv]")[1])
        self.assertIn("x=w-tw-16", draft.split("[mv]")[1])  # clear of the label
        # Each range from an input of its own, never the pieces' (input 0): 2026-10-27's final, killed for its memory.
        teaser = both.split("[mv]")[1]
        self.assertNotIn("[0:", teaser)
        self.assertEqual(re.findall(r"\[(\d):v\]", teaser), ["1", "2"])
        self.assertEqual(whole_seeks(SIGNALS, edit), [0.0])
        self.assertEqual(whole_seeks(SIGNALS, {**edit, "teaser": check_teaser(TEASER, SIGNALS)}),
                         [0.0, seek(SIGNALS, [224.5])[0], seek(SIGNALS, [229.96])[0]])

    def test_read_from_a_seek_the_frames_and_samples_count_from_there(self):
        at, frame, sample = seek(SIGNALS, [224.5, 229.96])
        self.assertEqual((at, frame, sample), (224.494, 6734, 10775712))  # half a frame before frame 6734
        self.assertEqual(frames(SIGNALS, 224.5, 229.96, (at, frame, sample)), (0, 163, 800, 261600))
        self.assertEqual(seek(SIGNALS, [0.5, 300]), (0.0, 0, 0))  # from the first second: read from the start


class Timeline(unittest.TestCase):
    """The final video is the teaser, then the pieces: captions, chapters and the transcript's out count it."""
    edit = {"pieces": [piece(0, 30), piece(40, 70)],
            "teaser": {"ranges": [{"start": 50, "end": 54, "speed": 2.0}, {"start": 60, "end": 62, "speed": 1.0}],
                       "source": "screen", "zoom": None, "label": ""}}

    def test_the_teaser_comes_first_at_its_speed(self):
        self.assertEqual(publish.teaser_length(self.edit), 4.0)
        self.assertEqual(publish.final_length(publish.timeline(self.edit)), 64.0)
        heard = publish.kept_words([{"start": 50, "end": 54, "text": "aaa bbb ccc ddd", "role": "learner"}],
                                   publish.timeline(self.edit))
        self.assertEqual([round(w["start"], 2) for w in heard], [0, 0.5, 1, 1.5, 44, 45, 46, 47])  # and again in the cut

    def test_a_chapter_in_the_recordings_time_lands_after_the_teaser_not_in_it(self):
        found = publish.check_metadata("T", "", [], [{"title": "Start", "at": 0}, {"title": "Two", "source": 50},
                                                     {"title": "Three", "source": 60}],
                                       self.edit["pieces"], publish.teaser_pieces(self.edit))
        self.assertEqual([c["at"] for c in found["chapters"]], [0, 44, 54])
        self.assertEqual(found["length"], 64.0)

    def test_the_transcripts_out_is_after_the_teaser(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "02-transcript.json").write_text(json.dumps([{"id": 0, "start": 41, "end": 43, "text": "hi"}]))
            (d / "04-edit.json").write_text(json.dumps(self.edit))
            self.assertEqual(transcript(d)["segments"][0]["out"], 35.0)

    def test_a_shorts_range_of_the_final_starts_after_the_teaser(self):
        self.assertEqual(final_range(self.edit, 30.0, 30, 40),
                         [piece(26.0, 30.0), piece(40.0, 46.0)])
        with self.assertRaisesRegex(BadEdit, "first 4.0 s are the teaser"):
            final_range(self.edit, 30.0, 2, 10)

    def test_a_piece_at_speed_counts_its_played_seconds(self):
        edit = {"pieces": [piece(0, 30, speed=2.0), piece(40, 70)]}  # 15 s, then 30 s
        self.assertEqual(final_range(edit, 30.0, 10, 20), [piece(20.0, 30.0, speed=2.0), piece(40.0, 45.0)])
        self.assertEqual(check_short(SIGNALS, edit, 10, 20)["length"], 10.0)


class Short(unittest.TestCase):
    edit = {"pieces": [piece(10, 40), piece(50, 80, "camera"), piece(100, 200)]}

    def test_what_it_is_made_of(self):
        plan = check_short(SIGNALS, self.edit, 20, 45)
        self.assertEqual(plan["pieces"], [piece(30.0, 40.0), piece(50.0, 65.0, "camera")])
        self.assertEqual((plan["length"], plan["file"]), (25.0, "short-stack-20-45.mp4"))
        plan = check_short(SIGNALS, self.edit, 300.5, 320, of="source", layout="screen", crop=[100, 100, 800, 900])
        self.assertEqual((plan["pieces"], plan["file"]), ([piece(300.5, 320.0)], "short-screen-300.5-320-source.mp4"))

    def test_what_it_may_not_be(self):
        refused = [
            (dict(start=0, end=MAX_SHORT + 1), "a Short is 60 s at most"),
            (dict(start=10, end=5), "end must come after start"),
            (dict(start=150, end=200), "not inside the final video"),
            (dict(start=0, end=10, layout="square"), "layout must be one of"),
            (dict(start=0, end=10, of="draft"), "of must be final"),
            (dict(start=0, end=10, crop=[0, 0, 4000, 10]), "not inside the screen"),
            (dict(start=0, end=10, camera="1,2,3"), "four whole numbers"),
        ]
        for given, why in refused:
            with self.subTest(given=given), self.assertRaisesRegex(BadEdit, why):
                check_short(SIGNALS, self.edit, **given)
        with self.assertRaisesRegex(BadEdit, "take layout screen"):
            check_short(SCREEN_ONLY, self.edit, 0, 10)
        check_short(SCREEN_ONLY, self.edit, 0, 10, layout="screen")

    def test_the_words_a_few_at_a_time(self):
        words = [word("So", 0, 0.2), word("this", 0.2, 0.5), word("is", 0.5, 0.6), word("the", 0.6, 0.7),
                 word("app.", 0.7, 1.0), word("Now", 1.1, 1.3), word("later", 3.0, 3.4), word("cut", 3.4, 3.6, run=1)]
        groups = [[w["text"] for w in g] for g in caption_groups(words)]
        self.assertEqual(groups, [["So", "this", "is"], ["the", "app."], ["Now"], ["later"], ["cut"]])
        long = [word("Supercalifragilisticexpialidocious", 0, 1), word("indeed", 1, 2)]
        self.assertEqual(len(caption_groups(long)), 2)  # one word to a line when two won't fit

    def test_each_word_white_while_its_group_is_up_and_lit_while_it_is_said(self):
        text = caption_filters([word("Tap", 1.0, 1.4), word("the", 1.4, 1.6), word("button.", 1.6, 2.2)], 10.0, 1200)
        draws = re.findall(r"text='([^']+)'.*?:x=(\d+):y=1200.*?enable='([^']+)'", text)
        self.assertEqual([d[0] for d in draws], ["Tap", "Tap", "the", "the", "button.", "button."])
        self.assertEqual(draws[0][2], "gte(t,1.000)*lt(t,2.800)")   # the group, until 0.6 s after its last word
        self.assertEqual(draws[1][2], "gte(t,1.000)*lt(t,1.400)")   # "Tap", lit until "the"
        self.assertEqual(draws[5][2], "gte(t,1.600)*lt(t,2.800)")
        xs = [int(d[1]) for d in draws[::2]]
        self.assertEqual(xs[0], int(draws[1][1]))                   # lit over its own place
        wide = text_width("Tap the button.", 84)
        self.assertAlmostEqual(xs[0], (SHORT[0] - wide) / 2, delta=1)  # the line centred
        self.assertAlmostEqual(xs[1] - xs[0], text_width("Tap ", 84), delta=1)
        self.assertIn("fontcolor=0xffd60a", text)

    def test_its_graph(self):
        plan = check_short(SIGNALS, self.edit, 20, 45)
        plan["camera"] = [1567, 0, 2, 1080]
        graph = short_graph(SIGNALS, plan, [word("Hi", 0.1, 0.4)])
        self.assertIn("crop=1920:1080:0:0,scale=1080:608", graph)
        self.assertIn("crop=890:1080:2950:0,scale=1080:1312", graph)
        self.assertEqual(graph.count("vstack"), 2)
        self.assertIn("text='Hi'", graph)
        self.assertTrue(graph.endswith("[sound]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[a]"))
        plan = check_short(SIGNALS, self.edit, 20, 45, layout="screen", crop=[560, 120, 700, 900])
        graph = short_graph(SIGNALS, plan, None)
        self.assertIn("crop=608:1080:606:0,scale=1080:1920", graph)                # the region at 9:16
        self.assertIn(f"crop=608:1080:{1920 + 656}:0,scale=1080:1920", graph)      # the camera piece, its middle
        self.assertNotIn("drawtext", graph)


class EndScreen(unittest.TestCase):
    edit = {"pieces": [piece(0, 30), piece(40, 70)],
            "teaser": {"ranges": [{"start": 50, "end": 54, "speed": 2.0}], "source": "screen", "zoom": None,
                       "label": ""}}

    def test_the_slots(self):
        graph = end_screen_graph(1920, 1080, 20.0, "Thanks for watching")
        self.assertIn("[esfront]scale=928:522", graph)
        self.assertIn("overlay=x=96:y=96", graph)
        self.assertIn("drawbox=x=1088:y=96:w=736:h=414", graph)
        self.assertIn("drawbox=x=1088:y=570:w=736:h=414", graph)
        self.assertIn("text='Thanks for watching'", graph)
        self.assertIn("fade=t=in:st=0:d=0.6:alpha=1", graph)
        self.assertIn("afade=t=out:st=19.000:d=1[a]", graph)
        self.assertNotIn("boxblur", graph)  # GPL-only in ffmpeg's configure; the app's ffmpeg is LGPL
        small = end_screen_graph(1280, 720, 12.0)
        self.assertIn("overlay=x=64:y=64", small)
        self.assertNotIn("drawtext", small)

    def test_what_it_may_not_be(self):
        self.assertEqual(check_end_screen({}, self.edit), {"label": "", "length": 20.0})
        self.assertEqual(check_end_screen({"label": " Thanks ", "length": 8}, self.edit), {"label": "Thanks", "length": 8.0})
        for spec, said in [({"length": 4}, "length must be 5 to 20 s"),
                           ({"length": 21}, "length must be 5 to 20 s"),
                           ({"label": "a\nb"}, "label must be one line"),
                           ({"colour": "red"}, "an end screen takes no colour")]:
            with self.assertRaises(BadEdit) as caught:
                check_end_screen(spec, self.edit)
            self.assertIn(said, str(caught.exception))
        with self.assertRaises(BadEdit) as caught:
            check_end_screen({}, {"pieces": [piece(0, 24)]})
        self.assertIn("YouTube shows an end screen on a video of 25 s or more", str(caught.exception))
        # 15 s of teaser and 12 s of pieces: 27 s of video, but 20 s of end screen would reach into the teaser.
        teased = {"pieces": [piece(0, 12)], "teaser": {"ranges": [{"start": 20, "end": 35, "speed": 1.0}]}}
        with self.assertRaises(BadEdit) as caught:
            check_end_screen({}, teased)
        self.assertIn("make it 12 s or less", str(caught.exception))

    def test_the_final_plays_it_over_its_last_seconds_in_the_same_encode(self):
        plain = whole_graph(SIGNALS, self.edit, False)
        self.assertEqual(with_end_screen(SIGNALS, self.edit, plain, False), plain)  # none: nothing changes
        edit = {**self.edit, "end_screen": {"label": "Thanks for watching", "length": 20.0}}
        both = whole_graph(SIGNALS, edit, False)
        self.assertTrue(both.startswith(plain.rpartition("[v][a]")[0]))  # the teaser and the pieces as they were
        self.assertEqual(both.count("[v]"), 1)
        self.assertEqual(both.count("[a]"), 1)
        self.assertIn("[tv][ta][mv][ma]concat=n=2:v=1:a=1[esv][esa]", both)
        # 2 s of teaser and 60 s of pieces: the end screen from 42 s, the sound faded out over the last second.
        self.assertIn("[esbody]trim=end=42.000[eshead]", both)
        self.assertIn("[esend]trim=start=42.000,setpts=PTS-STARTPTS,scale=1920:1080", both)
        self.assertIn("[eshead][estail]concat=n=2:v=1:a=0[v]", both)
        self.assertTrue(both.endswith("[esa]afade=t=out:st=61.000:d=1[a]"))
        draft = whole_graph(SIGNALS, edit, True)
        self.assertIn("scale=960:540,setsar=1,split=3", draft)
        self.assertIn("overlay=x=48:y=48", draft)
        # Without a teaser, the pieces' own outputs are the ones renamed.
        alone = whole_graph(SIGNALS, {**edit, "teaser": None}, False)
        self.assertIn("concat=n=2:v=1:a=1[esv][joined]", alone)
        self.assertIn("aresample=48000[esa]", alone)

    def test_a_cut_too_short_for_it_since_renders_without_it(self):
        edit = {"pieces": [piece(0, 10)], "end_screen": {"label": "", "length": 20.0}}
        plain = filter_graph(SIGNALS, edit["pieces"], False)
        self.assertEqual(whole_graph(SIGNALS, edit, False), plain)

    def test_the_pieces_read_from_a_seek(self):
        at, frame, sample = seek(SIGNALS, [224.5])
        graph = filter_graph(SIGNALS, [piece(224.5, 229.96)], False, origin=(at, frame, sample))
        self.assertIn("trim=start_frame=0:end_frame=163,", graph)
        self.assertIn("atrim=start_sample=800:end_sample=261600,", graph)


def recorder(kind, args, work):
    """The job's CLI line without running anything long."""
    return [sys.executable, "-c", "print('[render] x')"], args["slug"], args


class Api(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.d = self.work / "demo"
        self.d.mkdir()
        (self.d / "01-signals.json").write_text(json.dumps(SIGNALS))
        (self.d / "04-edit.json").write_text(json.dumps({"pieces": [piece(10, 40), piece(220, 300)],
                                                         "stats": {"result": 110.0}}))
        self.engine = Engine(0, self.work, token="secret", make=recorder)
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

    def test_a_teaser_is_saved_in_the_cut_list_and_rendered(self):
        status, found = self.call("POST", "/projects/demo/teaser", TEASER)
        self.assertEqual((status, found["job"]["kind"], found["teaser_length"], found["length"]), (201, "teaser", 8.93, 118.9))
        self.assertEqual(json.loads((self.d / "04-edit.json").read_text())["teaser"]["zoom"], [400, 64, 1300, 732])
        self.assertEqual(self.call("POST", "/projects/demo/teaser", {"ranges": [[10, 40]]})[1]["error"],
                         "the teaser lasts 30.0 s: 2 to 15 s (a range at speed 2 lasts half as long)")
        self.assertEqual(self.call("POST", "/projects/demo/teaser", {"remove": True}), (200, {"teaser": None, "length": 110.0}))
        self.assertNotIn("teaser", json.loads((self.d / "04-edit.json").read_text()))

    def test_a_short_is_checked_before_it_is_queued(self):
        status, found = self.call("POST", "/projects/demo/short", {"start": 20, "end": 50, "crop": [0, 0, 960, 540]})
        self.assertEqual((status, found["short"]["file"], found["short"]["length"]), (201, "short-stack-20-50.mp4", 30.0))
        self.assertEqual(found["job"]["args"], {"slug": "demo", "start": 20, "end": 50, "of": "final", "layout": "stack",
                                                "no_captions": False, "crop": "0,0,960,540"})
        self.assertEqual(self.call("POST", "/projects/demo/short", {"start": 0, "end": 61}),
                         (400, {"error": "61.0 s: a Short is 60 s at most"}))
        self.assertEqual(self.call("POST", "/projects/demo/short", {"start": 0, "end": 5, "captions": "no"})[0], 400)

    def test_a_short_not_wanted_is_removed_with_what_it_left(self):
        for name in ("short-stack-20-50.mp4", "short-stack-20-50-filter.txt", "short-stack-20-50.part.mp4",
                     "short-screen-0-30.mp4", "short-screen-0-30-filter.txt"):
            (self.d / name).write_text("x")
        self.assertEqual(self.call("POST", "/projects/demo/short", {"remove": "short-stack-20-50.mp4"}),
                         (200, {"removed": "short-stack-20-50.mp4", "shorts": ["short-screen-0-30.mp4"]}))
        self.assertEqual(sorted(p.name for p in self.d.glob("short-*")),
                         ["short-screen-0-30-filter.txt", "short-screen-0-30.mp4"])
        self.assertEqual(self.call("POST", "/projects/demo/short", {"remove": "short-stack-20-50.mp4"}),
                         (404, {"error": "no short-stack-20-50.mp4 in 'demo': its Shorts are short-screen-0-30.mp4"}))
        for name in ("../01-signals.json", "short-x.part.mp4", "teaser.mp4", True):
            self.assertEqual(self.call("POST", "/projects/demo/short", {"remove": name})[0], 400)
        self.assertTrue((self.d / "01-signals.json").exists())

    def test_a_shorts_text_and_cover_are_saved_in_its_record_and_the_cover_drawn(self):
        (self.d / "short-stack-20-50.mp4").write_text("x")
        status, found = self.call("POST", "/projects/demo/shorts/short-stack-20-50.mp4",
                                  {"title": "The cut, in a minute", "description": "#editing", "tags": ["cut"]})
        self.assertEqual((status, found["title"], found["hashtags"]), (200, "The cut, in a minute", ["#editing"]))
        status, found = self.call("POST", "/projects/demo/shorts/short-stack-20-50.mp4/cover", {"bottom": "The *cut*"})
        self.assertEqual((status, found["file"], found["job"]["kind"], found["job"]["args"]),
                         (201, "short-stack-20-50.cover.png", "short-cover", {"slug": "demo", "file": "short-stack-20-50.mp4"}))
        self.assertEqual(found["cover"]["screen"]["t"], 225.0)  # 15 s into the Short: 5 s into the second piece (220 s)
        self.assertEqual(found["cover"]["template"], "short")
        status, found = self.call("GET", "/projects/demo/shorts")
        self.assertEqual(found["shorts"], [{"file": "short-stack-20-50.mp4", "title": "The cut, in a minute",
                                            "description": "#editing", "tags": ["cut"], "hashtags": ["#editing"],
                                            "cover": {"bottom": "The *cut*", "screen": {"t": 225.0}}, "drawn": None}])
        self.assertEqual(self.call("POST", "/projects/demo/shorts/short-stack-0-9.mp4", {"title": "A"})[0], 404)
        self.assertEqual(self.call("POST", "/projects/demo/shorts/short-stack-20-50.mp4", {"title": ""})[0], 400)
        self.assertEqual(self.call("POST", "/projects/demo/shorts/short-stack-20-50.mp4", {"chapters": []})[0], 400)
        self.assertEqual(self.call("POST", "/projects/demo/shorts/short-stack-20-50.mp4/cover", {"colour": "red"})[0], 400)
        # Removed: its text and cover go with it.
        (self.d / "short-stack-20-50.cover.png").write_text("x")
        self.until_done()
        self.assertEqual(self.call("POST", "/projects/demo/short", {"remove": "short-stack-20-50.mp4"})[0], 200)
        self.assertEqual(sorted(p.name for p in self.d.glob("short-*")), [])

    def until_done(self):
        for _ in range(200):
            if all(j.state not in ("queued", "running") for j in self.engine.jobs.jobs.values()):
                return
            time.sleep(0.05)

    def test_a_short_being_made_is_not_removed(self):
        (self.d / "short-stack-20-50.mp4").write_text("x")
        with self.engine.jobs.cond:  # the job stays queued: the worker waits for the condition
            self.engine.jobs.add("short", {"slug": "demo", "start": 20, "end": 50, "of": "final", "layout": "stack"})
            self.assertEqual(self.call("POST", "/projects/demo/short", {"remove": "short-stack-20-50.mp4"}),
                             (409, {"error": "short-stack-20-50.mp4 is being made: cancel its job first, or let it finish"}))
            self.assertEqual(self.call("POST", "/projects/demo/short", {"remove": "short-stack-0-30.mp4"})[0], 404)
        self.assertTrue((self.d / "short-stack-20-50.mp4").exists())

    def test_an_end_screen_is_saved_in_the_cut_list_and_rendered(self):
        status, found = self.call("POST", "/projects/demo/end-screen", {"label": "Thanks for watching"})
        self.assertEqual((status, found["job"]["kind"], found["job"]["args"], found["from"], found["length"]),
                         (201, "end-screen", {"slug": "demo"}, 90.0, 110.0))
        self.assertEqual(json.loads((self.d / "04-edit.json").read_text())["end_screen"],
                         {"label": "Thanks for watching", "length": 20.0})
        self.assertEqual(self.call("POST", "/projects/demo/end-screen", {"length": 30}),
                         (400, {"error": "length must be 5 to 20 s"}))
        self.assertEqual(self.call("POST", "/projects/demo/end-screen", {"remove": True}), (200, {"end_screen": None}))
        self.assertNotIn("end_screen", json.loads((self.d / "04-edit.json").read_text()))
        self.assertEqual(self.call("POST", "/projects/demo/end-screen")[0], 201)  # no body: the defaults


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class Renders(unittest.TestCase):
    """A real 6 s recording, screen and camera side by side: a teaser read from a seek, and a Short, each as long as
    it should be, sound and picture."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.d = Path(cls.tmp.name)
        video = cls.d / "rec.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x180:r=30:d=6",
                        "-f", "lavfi", "-i", "sine=f=440:d=6:sample_rate=48000", "-c:v", "mpeg4", "-c:a", "aac",
                        "-shortest", str(video)], check=True)
        cls.signals = {**SIGNALS, "video": str(video), "duration": 6.0, "width": 640, "height": 180,
                       "video_start": 0.0, "layout": layout(640, 180, False)}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def lengths(self, path):
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration,width,height",
                              "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
        return {s["codec_type"]: s for s in json.loads(out)["streams"]}

    def test_a_teaser_and_a_short(self):
        teaser = check_teaser({"ranges": [{"start": 1.5, "end": 3.0}, {"start": 3.0, "end": 5.0, "speed": 2}]},
                              self.signals)
        self.assertTrue(all(teaser_seeks(self.signals, teaser)))
        lines = teaser_graph(self.signals, teaser)
        lines[-2], lines[-1] = lines[-2].replace("[tv]", "[v]"), lines[-1].replace("[ta]", "[a]")
        encode(Path(self.signals["video"]), self.d / "teaser.mp4", ";\n".join(lines), 2.5, "2 ranges",
               seek=teaser_seeks(self.signals, teaser))
        found = self.lengths(self.d / "teaser.mp4")
        self.assertEqual((found["video"]["width"], found["video"]["height"]), (320, 180))
        self.assertAlmostEqual(float(found["video"]["duration"]), 2.5, delta=0.05)
        self.assertAlmostEqual(float(found["audio"]["duration"]), 2.5, delta=0.1)

        plan = check_short(self.signals, {"pieces": [piece(0.5, 2.5), piece(3.0, 4.5)]}, 0, 3.5)
        plan["camera"] = None
        encode(Path(self.signals["video"]), self.d / "short.mp4",
               short_graph(self.signals, plan, [word("Hello", 0.2, 0.8), word("there.", 0.8, 1.4)]), 3.5, "stack")
        found = self.lengths(self.d / "short.mp4")
        self.assertEqual((found["video"]["width"], found["video"]["height"]), SHORT)
        self.assertAlmostEqual(float(found["video"]["duration"]), 3.5, delta=0.05)
        self.assertAlmostEqual(float(found["audio"]["duration"]), 3.5, delta=0.1)

    def test_the_final_with_a_teaser_from_after_its_pieces(self):
        edit = {"pieces": [piece(0.2, 2.2), piece(2.5, 3.5)],
                "teaser": check_teaser({"ranges": [{"start": 3.8, "end": 5.0}, {"start": 5.1, "end": 5.9}]}, self.signals)}
        encode(Path(self.signals["video"]), self.d / "teased.mp4", whole_graph(self.signals, edit, False), 5.0,
               "the whole video", seek=whole_seeks(self.signals, edit))
        found = self.lengths(self.d / "teased.mp4")
        self.assertAlmostEqual(float(found["video"]["duration"]), 5.0, delta=0.05)
        self.assertAlmostEqual(float(found["audio"]["duration"]), 5.0, delta=0.1)

    def test_a_piece_at_speed_in_the_final_and_a_short(self):
        edit = {"pieces": [piece(0.5, 3.5, speed=2.0), piece(4.0, 5.5)]}  # 1.5 s, then 1.5 s
        encode(Path(self.signals["video"]), self.d / "faster.mp4", whole_graph(self.signals, edit, False), 3.0, "2 pieces")
        found = self.lengths(self.d / "faster.mp4")
        self.assertAlmostEqual(float(found["video"]["duration"]), 3.0, delta=0.05)
        self.assertAlmostEqual(float(found["audio"]["duration"]), 3.0, delta=0.1)

        plan = check_short(self.signals, edit, 0, 2.5, layout="screen")
        self.assertEqual(plan["length"], 2.5)
        encode(Path(self.signals["video"]), self.d / "faster-short.mp4", short_graph(self.signals, plan, None), 2.5,
               "screen")
        found = self.lengths(self.d / "faster-short.mp4")
        self.assertAlmostEqual(float(found["video"]["duration"]), 2.5, delta=0.05)
        self.assertAlmostEqual(float(found["audio"]["duration"]), 2.5, delta=0.1)

    def test_the_end_screen_in_the_final_and_on_its_own(self):
        """30 s: the final with and without it is as long, the same at the start, not at the end; the preview is
        the last 8 s, read from a seek."""
        video = self.d / "long.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x180:r=30:d=30",
                        "-f", "lavfi", "-i", "sine=f=440:d=30:sample_rate=48000", "-c:v", "mpeg4", "-q:v", "3",
                        "-c:a", "aac", "-shortest", str(video)], check=True)
        signals = {**self.signals, "video": str(video), "duration": 30.0}
        edit = {"pieces": [piece(0.0, 12.0), piece(14.0, 28.0)]}
        for name, e in (("plain.mp4", edit), ("ended.mp4", {**edit, "end_screen": {"label": "Thanks", "length": 8}})):
            encode(video, self.d / name, whole_graph(signals, e, False), 26.0, "the whole video")
            found = self.lengths(self.d / name)
            self.assertAlmostEqual(float(found["video"]["duration"]), 26.0, delta=0.05)
            self.assertAlmostEqual(float(found["audio"]["duration"]), 26.0, delta=0.1)
        grab = lambda name, t: subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", str(t), "-i", str(self.d / name),
                                               "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                                              capture_output=True, check=True).stdout
        differs = lambda t: sum(abs(x - y) for x, y in zip(grab("plain.mp4", t), grab("ended.mp4", t))) / (320 * 180)
        self.assertLess(differs(5.0), 2)    # the same picture, but for the encoder
        self.assertGreater(differs(24.0), 20)  # the end screen, faded in by 18.6 s

        import engine.extras as extras
        work, extras.WORK = extras.WORK, self.d
        try:
            project = self.d / "demo"
            project.mkdir()
            (project / "01-signals.json").write_text(json.dumps(signals))
            (project / "04-edit.json").write_text(json.dumps({**edit, "end_screen": {"label": "Thanks", "length": 8}}))
            extras.end_screen("demo")
        finally:
            extras.WORK = work
        found = self.lengths(project / "end-screen.mp4")
        self.assertEqual((found["video"]["width"], found["video"]["height"]), (320, 180))
        self.assertAlmostEqual(float(found["video"]["duration"]), 8.0, delta=0.05)
        self.assertAlmostEqual(float(found["audio"]["duration"]), 8.0, delta=0.1)


if __name__ == "__main__":
    unittest.main()
