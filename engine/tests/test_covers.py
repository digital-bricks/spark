import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import engine.covers as covers
from engine.covers import (SHORT_SIZE, check_cover, check_one, check_short_cover, places, png_size, renderer, resolved,
                           short_middle, spec, templates)
from engine.cut import BadEdit
from engine.yt import layout

SIGNALS = {"video": "rec.mkv", "duration": 762.9, "until": 0.0, "fps": 30.0, "sample_rate": 48000,
           "video_start": 0.0, "audio_start": 0.0, "width": 3840, "height": 1080, "layout": layout(3840, 1080, False)}
SCREEN_ONLY = {**SIGNALS, "width": 1920, "layout": layout(1920, 1080, False)}
# 2026-10-23's two covers, as make_cover takes them.
YO_DAWG = {"pill": "NodeGX × Claude", "top": "Yo dawg, I heard you like vibe coding…",
           "screen": {"t": 230, "crop": [400, 65, 1300, 731]},
           "variants": [{"bottom": "So I put an *editor* in your chat"}, {"bottom": "So you can *edit* while you vibe"}]}


class Checked(unittest.TestCase):
    def test_2026_10_23s_covers(self):
        found = check_cover(YO_DAWG, SIGNALS)
        self.assertEqual(len(found), 2)
        self.assertEqual(found[0], {"template": "card", "top": "Yo dawg, I heard you like vibe coding…",
                                    "bottom": "So I put an *editor* in your chat", "pill": "NodeGX × Claude",
                                    "screen": {"t": 230.0, "crop": [400, 65, 1300, 731]},
                                    "face": {"t": 230.0, "crop": None},  # the camera at the screen's moment
                                    "layout": places("card", True)})
        self.assertEqual(found[1]["bottom"], "So you can *edit* while you vibe")
        self.assertEqual(check_cover({"screen": 12}, SIGNALS)[0]["screen"], {"t": 12.0, "crop": None})
        self.assertIsNone(check_cover({"screen": 12, "face": None}, SIGNALS)[0]["face"])
        self.assertEqual(templates(), ["card", "full"])

    def test_what_a_cover_may_not_be(self):
        for spec, said in [({}, "screen is needed"),
                           ({"screen": 12, "template": "poster"}, "template must be one of card, full"),
                           ({"screen": 12, "bottom": "x" * 41}, "bottom must be one line of 40 characters"),
                           ({"screen": 12, "top": "a\nb"}, "top must be one line"),
                           ({"screen": 900}, "not inside the recording"),
                           ({"screen": {"t": 12, "crop": [0, 0, 2000, 100]}}, "is not inside the screen"),
                           ({"screen": 12, "face": {"t": 12, "crop": [0, 0, 10]}}, "four whole numbers"),
                           ({"screen": 12, "colour": "red"}, "cover 1: no colour"),
                           ({"screen": 12, "layout": {"logo": {}}}, "layout places the parts screen, face, top"),
                           ({"screen": 12, "layout": {"top": {"rotate": 3}}}, "layout.top takes x, y, w, size"),
                           ({"screen": 12, "layout": {"bottom": {"size": 400}}}, "layout.bottom.size must be a number from 12 to 240"),
                           ({"screen": 12, "layout": {"screen": {"x": "left"}}}, "layout.screen.x must be a number"),
                           ({"screen": 12, "variants": [{}, {}, {}, {}]}, "1 to 3 objects"),
                           ({"screen": 12, "variants": [{}, {"bottom": 5}]}, "cover 2: bottom must be")]:
            with self.assertRaises(BadEdit, msg=spec) as caught:
                check_cover(spec, SIGNALS)
            self.assertIn(said, str(caught.exception))
        self.assertIsNone(check_cover({"screen": 12}, SCREEN_ONLY)[0]["face"])  # no camera, no face
        with self.assertRaises(BadEdit) as caught:
            check_cover({"screen": 12, "face": 12}, SCREEN_ONLY)
        self.assertIn("no camera, so no face", str(caught.exception))


class Placed(unittest.TestCase):
    def test_each_part_sits_where_the_template_puts_it_unless_moved(self):
        card = check_cover({"screen": 12}, SIGNALS)[0]["layout"]
        self.assertEqual(card["screen"], {"x": 46, "y": 140, "w": 610, "h": 420, "rotate": -4})  # 2026-10-23's card
        alone = check_cover({"screen": 12, "face": None}, SIGNALS)[0]["layout"]
        self.assertEqual(alone["screen"], {"x": 160, "y": 132, "w": 960, "h": 440, "rotate": -2})  # no face: wider
        full = check_cover({"screen": 12, "template": "full"}, SCREEN_ONLY)[0]["layout"]
        self.assertEqual(full["bottom"], {"x": 48, "y": 555, "w": 1184, "size": 132})  # nothing on its right
        moved = check_cover({"screen": 12, "layout": {"bottom": {"y": 40, "size": 80.25}}}, SIGNALS)[0]["layout"]
        self.assertEqual(moved["bottom"], {"x": 24, "y": 40, "w": 1232, "size": 80.2})  # the rest of it the template's
        self.assertEqual(moved["top"], card["top"])

    def test_a_cover_as_the_renderer_draws_it(self):
        c = check_cover(YO_DAWG, SIGNALS)[0]
        self.assertEqual(spec(c, "screen-1.jpg", "face-1.jpg"), {
            "template": "card", "size": [1280, 720], "top": "Yo dawg, I heard you like vibe coding…", "bottom": "So I put an *editor* in your chat",
            "pill": "NodeGX × Claude", "layout": places("card", True), "screen": "screen-1.jpg", "face": "face-1.jpg"})

    def test_a_shorts_cover_stands_up(self):
        c = check_one({"screen": 12, "bottom": "A *Short*"}, SIGNALS, 1, short=True)
        self.assertEqual((c["template"], c["layout"]), ("short", places("short", True)))
        self.assertEqual(spec(c, "s.jpg", "f.jpg")["size"], list(SHORT_SIZE))
        face = c["layout"]["face"]
        self.assertEqual((face["y"] + face["h"], face["x"] * 2 + face["w"]), (1920, 1080))  # centred, to the bottom
        moved = check_one({"screen": 12, "layout": {"bottom": {"y": 1500}}}, SIGNALS, 1, short=True)
        self.assertEqual(moved["layout"]["bottom"]["y"], 1500)  # further down than a 720-tall cover allows
        for given, said in [({"screen": 12, "template": "card"}, "template must be one of short"),
                            ({"screen": 12, "layout": {"bottom": {"y": 2000}}}, "layout.bottom.y must be a number from -1920 to 1920")]:
            with self.assertRaises(BadEdit) as caught:
                check_one(given, SIGNALS, 1, short=True)
            self.assertIn(said, str(caught.exception))
        with self.assertRaises(BadEdit):  # and a video's cover is not a Short's
            check_cover({"screen": 12, "template": "short"}, SIGNALS)

    def test_a_shorts_cover_takes_the_screen_from_its_middle_unless_told(self):
        edit = {"pieces": [{"start": 100, "end": 110, "source": "screen", "zoom": 1.0},
                           {"start": 200, "end": 230, "source": "screen", "zoom": 1.0}]}
        self.assertEqual(short_middle(SIGNALS, edit, "short-stack-300.5-320-source.mp4"), 310.25)
        self.assertEqual(short_middle(SIGNALS, edit, "short-stack-5-25.mp4"), 205.0)  # 10 s in: the second piece's 5th
        self.assertIsNone(short_middle(SIGNALS, edit, "short-stack-50-60.mp4"))  # past the final's end
        keep, found = check_short_cover({"bottom": "Hi"}, SIGNALS, edit, "short-stack-5-25.mp4")
        self.assertEqual((keep, found["screen"]["t"], found["face"]["t"]), ({"bottom": "Hi", "screen": {"t": 205.0}}, 205.0, 205.0))
        keep, _ = check_short_cover({"screen": {"t": 12}}, SIGNALS, edit, "short-stack-50-60.mp4")
        self.assertEqual(keep["screen"], {"t": 12})
        with self.assertRaises(BadEdit) as caught:
            check_short_cover({}, SIGNALS, edit, "short-stack-50-60.mp4")
        self.assertIn("give screen", str(caught.exception))

    def test_the_fonts_and_their_licences_are_in_the_repo(self):
        fonts = Path(covers.__file__).parent / "fonts"  # drawtext's
        for font, licence in [("Anton-Regular.ttf", "Anton-OFL.txt"), ("Inter-Bold.ttf", "Inter-OFL.txt")]:
            self.assertTrue((fonts / font).is_file())
            self.assertIn("SIL Open Font License", (fonts / licence).read_text())
        look = Path(covers.__file__).parents[1] / "ui" / "noodl_modules" / "cover-look"  # Cover/Cover's: the same Anton
        self.assertEqual((look / "Anton-Regular.ttf").read_bytes(), (fonts / "Anton-Regular.ttf").read_bytes())
        self.assertIn("SIL Open Font License", (look / "Anton-OFL.txt").read_text())

    def test_the_renderer_is_the_apps_when_it_says_so(self):
        os.environ["SPARK_RENDERER"] = json.dumps(["/Applications/Spark.app/Contents/MacOS/Spark", "--render"])
        try:
            self.assertEqual(renderer(), ["/Applications/Spark.app/Contents/MacOS/Spark", "--render"])
        finally:
            del os.environ["SPARK_RENDERER"]


def checkout_renderer() -> bool:
    try:
        return Path(renderer()[0]).exists()
    except SystemExit:
        return False


@unittest.skipUnless(shutil.which("ffmpeg") and checkout_renderer(), "needs ffmpeg and shell/'s Electron (npm install)")
class Drawn(unittest.TestCase):
    """A real 6 s recording, screen and camera side by side, its covers drawn by Electron."""

    def test_two_covers_then_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            d = work / "demo"
            d.mkdir()
            video = d / "rec.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x180:r=30:d=6",
                            "-c:v", "mpeg4", str(video)], check=True)
            signals = {**SIGNALS, "video": str(video), "duration": 6.0, "width": 640, "height": 180,
                       "layout": layout(640, 180, False)}
            (d / "01-signals.json").write_text(json.dumps(signals))
            (d / "cover.json").write_text(json.dumps({"pill": "Spark", "screen": {"t": 2},
                                                      "variants": [{"bottom": "A *demo*"}, {"template": "full"}]}))
            was, covers.WORK = covers.WORK, work
            try:
                covers.cover("demo")
                self.assertEqual(sorted(p.name for p in d.glob("cover-*.*")), ["cover-1.png", "cover-2.png"])
                self.assertEqual(png_size(d / "cover-1.png"), (1280, 720))
                self.assertEqual(len(list((d / "cover").glob("face-*.jpg"))), 1)  # taken once for both
                drawn = json.loads((d / "cover" / "cover-2.json").read_text())
                self.assertEqual((drawn["template"], drawn["pill"]), ("full", "Spark"))
                self.assertTrue((d / "cover" / drawn["screen"]).is_file())
                found = resolved(d, signals)  # what the composer is given
                self.assertEqual(len(found["covers"]), 2)
                self.assertEqual(len(found["covers"][0]["face"]["crop"]), 4)  # the face as it is drawn
                self.assertEqual(found["drawn"], ["cover-1.png", "cover-2.png"])
                self.assertEqual(found["places"]["full"]["alone"], places("full", False))  # a template picked again
                self.assertEqual(found["blank"]["screen"], {"t": 1.8, "crop": None})  # 30% in, to start from
                sheet = covers.sheet(d)
                self.assertEqual(sheet[:2], b"\xff\xd8")
                # Made again as one: the second cover is gone.
                (d / "cover.json").write_text(json.dumps({"screen": 2, "face": None, "bottom": "Only"}))
                covers.cover("demo")
                self.assertEqual(sorted(p.name for p in d.glob("cover-*.*")), ["cover-1.png"])
            finally:
                covers.WORK = was


if __name__ == "__main__":
    unittest.main()
