import re
import unittest

from engine.ingest import apply_codewords
from engine.yt import GRID, PUNCH_IN, changes, check_heard, filter_graph, find_sounds, layout, overlay_box, plan


def seg(i, start, end, text):
    return {"id": i, "start": start, "end": end, "text": text, "lang": "en", "onscreen": "", "keep": False}


def cut(segments, sounds, freezes=None, duration=None, camera=True):
    """The plan for a recording whose sounds are exactly where the segments say, plus `sounds`;
    the screen still throughout unless `freezes` says otherwise."""
    codes = apply_codewords(segments)
    heard = sorted([[s["start"], s["end"]] for s in segments] + list(sounds))
    duration = duration or max(b for _, b in heard) + 2
    freezes = [[0, duration]] if freezes is None else freezes
    return plan(duration, 30.0, heard, codes["segments"], codes["markers"], freezes, camera)


def spans(edit):
    return [[p["start"], p["end"], p["source"]] for p in edit["pieces"]]


class Pauses(unittest.TestCase):
    def test_a_long_pause_shrinks_to_the_kept_pause(self):
        edit = cut([seg(0, 1, 2, "First, open the terminal."), seg(1, 4, 5, "Now type the name.")], [])
        self.assertEqual(spans(edit), [[0.85, 2.15, "screen"], [3.85, 5.15, "screen"]])
        self.assertEqual(edit["stats"]["cuts"], 1)

    def test_a_short_pause_is_left_alone(self):
        edit = cut([seg(0, 1, 2, "First, open the terminal."), seg(1, 2.6, 3.5, "Now type the name.")], [])
        self.assertEqual(spans(edit), [[0.85, 3.65, "screen"]])

    def test_a_moving_screen_keeps_its_silence(self):
        segments = [seg(0, 1, 2, "Watch the build."), seg(1, 8, 9, "And it's done.")]
        edit = cut(segments, [], freezes=[[0, 3], [6, 12]])
        self.assertEqual(spans(edit), [[0.85, 2.15, "screen"], [2.8, 6.2, "screen"], [7.85, 9.15, "screen"]])

    def test_a_screen_that_jumps_every_two_seconds_is_being_watched(self):
        segments = [seg(0, 1, 2, "Let's ask Claude."), seg(1, 12, 13, "There we are.")]
        freezes = [[0, 4], [4, 6], [6.1, 8], [8, 10], [10.1, 15]]  # Claude's answer arriving in blocks
        # kept from the first change to the last; the stillness after it is a pause like any other
        self.assertEqual(spans(cut(segments, [], freezes=freezes)),
                         [[0.85, 2.15, "screen"], [3.8, 10.3, "screen"], [11.85, 13.15, "screen"]])

    def test_a_screen_that_only_flickers_does_not(self):
        segments = [seg(0, 1, 2, "Watch the build."), seg(1, 8, 9, "And it's done.")]
        edit = cut(segments, [], freezes=[[0, 3], [3.5, 12]])
        self.assertEqual(len(edit["pieces"]), 2)


class Presenting(unittest.TestCase):
    segments = [seg(0, 1, 2, "Here's the folder."),
                seg(1, 3, 4, "Claude, presentation mode."),
                seg(2, 7, 9, "This is the bit most people miss."),
                seg(3, 10, 12, "They ask for code before questions."),
                seg(4, 15, 16, "Claude, back to the screen."),
                seg(5, 17, 18, "So, back in the terminal.")]
    chair = [[4.2, 6.0], [13.0, 14.5]]  # going back and coming forward: no words

    def test_the_camera_between_the_two_and_the_walk_cut(self):
        edit = cut(self.segments, self.chair)
        self.assertEqual(spans(edit), [[0.85, 2.15, "screen"], [6.85, 9.15, "camera"], [9.85, 12.15, "camera"],
                                       [16.85, 18.15, "screen"]])
        self.assertEqual(edit["stats"]["presentations"], 1)
        self.assertEqual(edit["flags"], [])

    def test_the_screen_moving_during_a_presentation_is_not_kept(self):
        edit = cut(self.segments, self.chair, freezes=[[0, 0.5]])  # never still
        camera = [p for p in edit["pieces"] if p["source"] == "camera"]
        self.assertEqual([[p["start"], p["end"]] for p in camera], [[6.85, 9.15], [9.85, 12.15]])

    def test_every_other_jump_cut_on_the_camera_punches_in(self):
        segments = [seg(0, 1, 2, "Claude, presentation mode."), seg(1, 4, 5, "One."), seg(2, 7, 8, "Two."),
                    seg(3, 10, 11, "Three."), seg(4, 13, 14, "Claude, back to the screen."),
                    seg(5, 16, 17, "Four.")]
        edit = cut(segments, [])
        self.assertEqual([(p["source"], p["zoom"]) for p in edit["pieces"]],
                         [("camera", 1.0), ("camera", PUNCH_IN), ("camera", 1.0), ("screen", 1.0)])

    def test_never_closed_or_twice_is_flagged(self):
        edit = cut([seg(0, 1, 2, "Claude, presentation mode."), seg(1, 4, 5, "Hello."),
                    seg(2, 7, 8, "Claude, presentation mode.")], [])
        self.assertTrue(any("already on the camera" in f for f in edit["flags"]))
        self.assertTrue(any("never closed" in f for f in edit["flags"]))

    def test_end_presentation_mode_goes_back_to_the_screen(self):
        # YT-tutorial-draft-1: said unscripted, and heard as a second "presentation mode"
        edit = cut([seg(0, 1, 2, "Claude, presentation mode."), seg(1, 4, 5, "Hello."),
                    seg(2, 7, 8, "Claude, end presentation mode."), seg(3, 10, 11, "Open the folder.")], [])
        self.assertEqual([p["source"] for p in edit["pieces"]], ["camera", "screen"])
        self.assertEqual(edit["flags"], [])

    def test_no_camera_in_the_recording(self):
        edit = cut(self.segments, self.chair, camera=False)
        self.assertEqual({p["source"] for p in edit["pieces"]}, {"screen"})
        self.assertTrue(any("no camera" in f for f in edit["flags"]))


class CodeWords(unittest.TestCase):
    def test_cut_that_drops_the_take_and_the_silence_around_it(self):
        edit = cut([seg(0, 1, 2, "Open the menu."), seg(1, 4, 5, "Press the wrong thing."),
                    seg(2, 6, 7, "Cut that."), seg(3, 9, 10, "Press Create.")], [])
        self.assertEqual(spans(edit), [[0.85, 2.15, "screen"], [8.85, 10.15, "screen"]])
        self.assertEqual(edit["stats"]["unheard"], 3.0)

    def test_off_the_record_drops_the_screen_too(self):
        edit = cut([seg(0, 1, 2, "Here."), seg(1, 3, 4, "Off the record."), seg(2, 5, 6, "My cat is ill."),
                    seg(3, 12, 13, "Back on the record."), seg(4, 15, 16, "Press Create.")], [],
                   freezes=[[0, 0.5]])  # the screen moves the whole time
        self.assertFalse(any(p["start"] < 13 and p["end"] > 3 for p in edit["pieces"]))

    def test_one_breath_from_a_code_word_into_speech_is_split_and_flagged(self):
        segments = [seg(0, 1, 2.4, "Claude, presentation mode."), seg(1, 2.4, 4, "Right, listen.")]
        codes = apply_codewords(segments)
        edit = plan(6, 30.0, [[1.1, 3.9]], codes["segments"], codes["markers"], [[0, 6]], True)
        self.assertEqual(spans(edit), [[2.4, 4.05, "camera"]])
        self.assertTrue(any("one breath" in f for f in edit["flags"]))


class Noises(unittest.TestCase):
    def test_a_sound_with_no_words_is_dropped_and_listed(self):
        edit = cut([seg(0, 1, 2, "Here."), seg(1, 8, 9, "There.")], [[4.0, 5.5]])
        self.assertEqual(len(edit["pieces"]), 2)
        self.assertEqual(edit["dropped"], [{"start": 4.0, "end": 5.5}])

    def test_a_word_just_outside_its_segment_is_kept(self):
        edit = cut([seg(0, 1, 2, "Here we go.")], [[2.1, 2.4]])
        self.assertEqual(spans(edit), [[0.85, 2.55, "screen"]])


class Signals(unittest.TestCase):
    def test_sounds_against_the_room(self):
        room, voice = -60.0, -25.0
        # 1 s of room, 0.5 s of voice with a 0.1 s dip, 1 s of room, a 0.04 s click, 1 s of room
        db = [room] * 50 + [voice] * 10 + [room] * 5 + [voice] * 10 + [room] * 50 + [voice] * 2 + [room] * 50
        found, threshold = find_sounds(db, 0.0)
        self.assertEqual(found, [[1.0, 1.5]])
        self.assertTrue(room < threshold < voice)

    def test_next_to_no_sound_is_refused_before_the_upload(self):
        with self.assertRaisesRegex(SystemExit, "Only 1.7 s of sound"):
            check_heard([[1.02, 2.58], [3.22, 3.36]])
        check_heard([[0.0, 3.0], [4.0, 6.5]])

    def test_a_camera_in_the_corner_of_the_screen_is_found(self):
        cols, rows = GRID
        face = {(x, y) for x in range(4, 9) for y in range(19, 26)} - {(6, 22), (7, 23)}  # still cells inside
        self.assertEqual(overlay_box(face | {(30, 5)}), [2, 17, 9, rows - 17])

    def test_a_screen_moving_everywhere_or_nothing_moving_is_no_camera(self):
        cols, rows = GRID
        self.assertIsNone(overlay_box(set()))
        self.assertIsNone(overlay_box({(x, y) for x in range(cols) for y in range(rows)}))
        self.assertIsNone(overlay_box({(20, 12), (21, 12), (20, 13)}))
        self.assertIsNone(overlay_box({(x, y) for x in range(18, 24) for y in range(10, 15)}))  # in the middle

    def test_changes_include_the_instant_between_two_freezes(self):
        self.assertEqual(changes([[0, 4], [4, 9], [9.5, 12]], 15), [[4, 4], [9, 9.5], [12, 15]])
        self.assertEqual(changes([[2, 15]], 15), [[0.0, 2]])

    def test_layout(self):
        self.assertEqual(layout(3840, 1080, False), {"screen": [0, 0, 1920, 1080], "camera": [1920, 0, 1920, 1080]})
        self.assertEqual(layout(3840, 1080, True)["screen"], [1920, 0, 1920, 1080])
        self.assertEqual(layout(1920, 1080, False)["camera"], None)


class Render(unittest.TestCase):
    signals = {"fps": 30.0, "sample_rate": 48000, "video_start": 0.044, "audio_start": 0.0,
               "layout": {"screen": [0, 0, 1920, 1080], "camera": [1920, 0, 1920, 1080]}}

    def test_sound_and_picture_cut_on_the_same_frames(self):
        pieces = [{"start": 1.0, "end": 2.013, "source": "screen", "zoom": 1.0},
                  {"start": 3.51, "end": 4.0, "source": "camera", "zoom": PUNCH_IN}]
        graph = filter_graph(self.signals, pieces, draft=False)
        frames = [tuple(map(int, m)) for m in re.findall(r"start_frame=(-?\d+):end_frame=(\d+)", graph)]
        samples = [tuple(map(int, m)) for m in re.findall(r"start_sample=(-?\d+):end_sample=(\d+)", graph)]
        for (f0, f1), (s0, s1) in zip(frames, samples):
            self.assertEqual((s1 - s0) * 30, (f1 - f0) * 48000)
            self.assertEqual(s0, round((0.044 + f0 / 30) * 48000))
        self.assertIn("crop=1778:1000:1991:40", graph)  # the punch-in, centred on the camera

    def test_a_piece_at_speed_is_sped_up_picture_and_sound_after_the_clock(self):
        pieces = [{"start": 1.0, "end": 3.0, "source": "screen", "zoom": 1.0, "speed": 1.5},
                  {"start": 3.0, "end": 4.0, "source": "screen", "zoom": 1.0}]
        fast, sound, plain, _ = filter_graph(self.signals, pieces, draft=True).split(";\n")[:4]
        self.assertTrue(fast.endswith(",setpts=(PTS-STARTPTS)/1.5,fps=30[v0]"))
        self.assertLess(fast.index("pts\\:hms"), fast.index("setpts"))  # the draft's clock still the recording's
        self.assertTrue(sound.endswith(",asetpts=PTS-STARTPTS,atempo=1.5[a0]"))
        self.assertNotIn("atempo", plain)

    def test_a_piece_from_the_very_start_waits_for_the_first_frame(self):
        graph = filter_graph(self.signals, [{"start": 0.0, "end": 1.0, "source": "screen"}], draft=False)
        self.assertIn("start_frame=0:end_frame=29", graph)
        self.assertIn(f"start_sample={round(0.044 * 48000)}:end_sample={round((0.044 + 29 / 30) * 48000)}", graph)

    def test_the_draft_shows_the_source_time(self):
        graph = filter_graph(self.signals, [{"start": 1.0, "end": 2.0, "source": "screen"}], draft=True)
        self.assertIn("pts\\:hms", graph)
        self.assertIn("scale=960:540", graph)

    def test_a_text_is_drawn_on_the_piece_it_falls_in_only(self):
        # YT-tutorial-draft-1: said "npm serve dot", typed npx serve .
        pieces = [{"start": 1.0, "end": 5.0, "source": "screen"}, {"start": 8.0, "end": 12.0, "source": "screen"}]
        texts = [{"at": 9.0, "until": 11.0, "caption": "Oops, I meant", "code": "npx serve ."}]
        first, second = filter_graph(self.signals, pieces, draft=False, texts=texts).split(";\n")[0:3:2]
        self.assertNotIn("drawtext", first)
        self.assertIn("text='npx serve .'", second)
        self.assertIn("enable='between(t,9.0,11.0)'", second)
        self.assertLess(second.index("drawtext"), second.index("setpts"))  # still on the source clock


if __name__ == "__main__":
    unittest.main()
