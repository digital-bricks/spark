import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from engine import screen
from engine.api import Engine
from engine.tests.test_publish import piece
from engine.yt import layout, whole_graph

BLUE = (30, 60, 140)


def blue_frame(w=40, h=30, colour=BLUE) -> bytes:
    return bytes(colour) * (w * h)


class Pieces(unittest.TestCase):
    def setUp(self):
        screen.use_picture(1920, 1080)

    def test_spread_is_zero_for_the_same_profile_and_large_when_ink_moves_to_one_end(self):
        a = screen.bins([1] * 50 + [0] * 50)
        self.assertEqual(screen.spread(a, a), 0.0)
        self.assertGreater(screen.spread(a, screen.bins([0] * 50 + [1] * 50)), 0.9)

    def test_subtract_trims_spans_and_their_fades(self):
        s = {"start": 0.0, "end": 10.0, "cover": [0.0, 10.0], "fade_in": 0.4, "fade_out": 0.3}
        out = screen.subtract([s], [{"start": 4.0, "end": 6.0}])
        self.assertEqual([(x["start"], x["end"], x["fade_in"], x["fade_out"]) for x in out],
                         [(0.0, 4.0, 0.4, 0.0), (6.0, 10.0, 0.0, 0.3)])

    def test_no_line_ends_on_an_elided_word(self):
        self.assertEqual(screen.tidy("OPPORTUNITÉS D'\nAPPLICATION"), "OPPORTUNITÉS\nD'APPLICATION")

    def test_a_list_that_builds_up_keeps_the_translation_of_its_first_steps(self):
        data = {"blocks": [
            {"id": 0, "text": "Baby steps", "translation": "Petits pas", "translate": True, "spans": [{"start": 1}]},
            {"id": 1, "text": "Baby steps\nRepeat", "translation": "Pas de bébé\nRépéter", "translate": True,
             "spans": [{"start": 5}]}]}
        screen.same_steps(data)
        self.assertEqual(data["blocks"][1]["translation"], "Petits pas\nRépéter")

    def test_gathering_the_readings_joins_the_same_text_in_the_same_place(self):
        reads = [{"t": 1.0, "blocks": [{"text": "Goals", "box_2d": [100, 100, 150, 300], "translate": True}]},
                 {"t": 2.0, "blocks": [{"text": "goals", "box_2d": [101, 99, 151, 301], "translate": False},
                                       {"text": "Goals", "box_2d": [600, 100, 650, 300], "translate": False},
                                       {"text": "", "box_2d": [1, 1, 2, 2]}]}]
        blocks = screen.gather(reads)
        self.assertEqual([(b["text"], b["seen"], b["translate"]) for b in blocks],
                         [("Goals", [1.0, 2.0], True), ("Goals", [2.0], True)])  # one text, one decision

    def test_a_band_of_burned_in_subtitles_is_left_out_of_the_reading(self):
        screen.use_picture(1920, 1080, 880)
        try:
            blocks = screen.gather([{"t": 1.0, "blocks": [{"text": "subtitle", "box_2d": [900, 100, 950, 900]}]}])
            self.assertEqual(blocks, [])
            self.assertIn("ABOVE the band", screen.read_prompt("en"))
        finally:
            screen.use_picture(1920, 1080)
        self.assertNotIn("band", screen.read_prompt("en"))


class Covers(unittest.TestCase):
    def setUp(self):
        screen.use_picture(40, 30)

    def test_a_flat_box_is_rebuilt_flat(self):
        raw = screen.rebuild(blue_frame(), [10, 10, 30, 20])
        self.assertEqual(set(raw[i:i + 3] for i in range(0, len(raw), 3)), {bytes(BLUE)})

    def test_a_gradient_is_rebuilt_as_a_gradient(self):
        frame = b"".join(bytes((x * 6, 0, 0)) for y in range(30) for x in range(40))
        raw = screen.rebuild(frame, [10, 10, 30, 20])
        row = [raw[i * 3] for i in range(20)]  # the first row of the area, left to right
        self.assertEqual(row, sorted(row))
        self.assertLess(abs(row[0] - 60) + abs(row[-1] - 174), 12)

    def test_an_appearance_holds_one_picture_unless_what_is_behind_it_fades(self):
        settled = screen.rebuild(blue_frame(), [10, 10, 30, 20])
        frames = {}
        orig = screen.run_of
        screen.run_of = lambda video, first, n, fps: [frames.get(first + k, blue_frame()) for k in range(n)]
        try:
            s = {"start": 1.0, "end": 3.0, "cover": [0.8, 3.0], "fade_in": 0.4, "fade_out": 0.0}
            out = screen.sequence(Path("v"), s, [10, 10, 30, 20], settled, 10)
            self.assertEqual([(img is settled, n) for img, n in out], [(True, 22)])  # a still panel: one picture
            # A dissolve: the frames of the fade in differ, each its own picture, then the panel held.
            frames.update({10 + k: blue_frame(colour=(70 + 40 * k, 60, 140)) for k in range(4)})
            out = screen.sequence(Path("v"), s, [10, 10, 30, 20], settled, 10)
            self.assertEqual([n for _, n in out], [2, 1, 1, 1, 1, 16])
            self.assertEqual(sum(n for _, n in out), 22)
            self.assertIs(out[-1][0], settled)
        finally:
            screen.run_of = orig

    def test_a_cover_steps_back_from_a_neighbour_shown_at_the_same_time(self):
        b = {"cover": [100, 100, 400, 160], "ink": [110, 110, 390, 150], "spans": [{"start": 0, "end": 5}]}
        url = {"ink": [110, 155, 300, 175], "spans": [{"start": 1, "end": 4}]}
        later = {"ink": [110, 155, 300, 175], "spans": [{"start": 6, "end": 9}]}
        self.assertEqual(screen.clear_of_neighbours(b, [b, url, later]), [100, 100, 400, 153])
        self.assertEqual(screen.clear_of_neighbours(b, [b, later]), [100, 100, 400, 160])


class Fonts(unittest.TestCase):
    def test_a_font_folder_gives_its_light_regular_and_bold(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp)
            for name in ("Acme-Regular.ttf", "Acme-Bold.ttf", "Acme-BoldItalic.ttf", "Acme-SemiBold.ttf",
                         "Acme-Light.otf", "notes.txt"):
                (f / name).write_bytes(b"")
            got = screen.font_files(f)
            self.assertEqual({k: v.name for k, v in got.items()},
                             {"light": "Acme-Light.otf", "regular": "Acme-Regular.ttf", "bold": "Acme-Bold.ttf"})
            for name in ("Acme-Light.otf", "Acme-Bold.ttf"):
                (f / name).unlink()
            self.assertEqual({k: v.name for k, v in screen.font_files(f).items()},
                             {"light": "Acme-Regular.ttf", "regular": "Acme-Regular.ttf", "bold": "Acme-Regular.ttf"})
            (f / "Acme-Regular.ttf").unlink()
            with self.assertRaises(SystemExit):
                screen.font_files(f)

    def test_the_bundled_font_is_there(self):
        self.assertTrue(all(p.is_file() for p in screen.DEFAULT_FONT.values()))


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class Slides(unittest.TestCase):
    """A slide drawn with the bundled font, found, measured and timed again from its pixels, then redrawn."""
    TITLE, BODY = "Clarity of goals", "Know what to expect"

    @classmethod
    def setUpClass(cls):
        screen.use_picture(1920, 1080)
        screen.use_font(dict(screen.DEFAULT_FONT))
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.video = cls.dir / "slides.mkv"
        bg = "0x%02x%02x%02x" % BLUE
        title = screen.drawn(cls.TITLE, "bold", 200, 300, 72, "white", "between(t,1,4)")
        body = screen.drawn(cls.BODY, "regular", 200, 420, 48, "0xffd040", "between(t,2,4)")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color={bg}:s=1920x1080:r=25:d=5",
                        "-vf", f"{title},{body}", "-c:v", "mjpeg", "-q:v", "2", "-pix_fmt", "yuvj420p",
                        str(cls.video)], check=True)
        cls.boxes = {}
        for text, weight, x, base, size in ((cls.TITLE, "bold", 200, 300, 72), (cls.BODY, "regular", 200, 420, 48)):
            r = screen.ink(text, weight, size)
            cls.boxes[text] = [round((base + r[1]) / 1.08) - 3, round((x + r[0]) / 1.92) - 2,
                               round((base + r[3]) / 1.08) + 3, round((x + r[2]) / 1.92) + 2]
        cls.dd = cls.dir / "screen-fr"
        cls.dd.mkdir()
        cls.blocks = screen.detect(cls.video, cls.dd, "en", read=cls.read)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def read(cls, video, t, source, model=None):
        """What the model would say: each text on screen at t, with a box about where it is."""
        shown = [(cls.TITLE, 1, 4, "bold"), (cls.BODY, 2, 4, "regular")]
        return {"t": t, "blocks": [{"text": text, "box_2d": cls.boxes[text], "weight": w, "align": "left",
                                    "translate": True} for text, a, z, w in shown if a <= t < z]}

    def block(self, text):
        return next(b for b in self.blocks if b["text"] == text)

    def test_each_block_is_measured_as_it_was_drawn(self):
        for text, weight, size in ((self.TITLE, "bold", 72), (self.BODY, "regular", 48)):
            with self.subTest(text=text):
                b = self.block(text)
                self.assertTrue(b["translate"])
                self.assertEqual(b["weight"], weight)
                self.assertAlmostEqual(b["fs"], size, delta=size * 0.03)
                self.assertLess(b["score"], screen.GOOD_FIT)
        colour = self.block(self.TITLE)["color"]  # white, give or take the JPEG
        self.assertTrue(all(int(colour[i:i + 2], 16) >= 0xf0 for i in (1, 3, 5)), colour)
        self.assertAlmostEqual(self.block(self.TITLE)["lines"][0]["baseline"], 300, delta=2)

    def test_each_block_is_timed_to_the_frame(self):
        for text, a, z in ((self.TITLE, 1.0, 4.0), (self.BODY, 2.0, 4.0)):
            with self.subTest(text=text):
                spans = self.block(text)["spans"]
                self.assertEqual(len(spans), 1)
                self.assertAlmostEqual(spans[0]["start"], a, delta=0.05)
                self.assertAlmostEqual(spans[0]["end"], z, delta=0.05)

    def test_the_translation_replaces_the_original(self):
        data = {"fps": 25.0, "blocks": [dict(b) for b in self.blocks]}
        for b in data["blocks"]:
            b["translation"] = {self.TITLE: "Buts clairs", self.BODY: "Savoir à quoi s'attendre"}[b["text"]]
        clips, notes, count = screen.write_graph(self.video, self.dd, data)
        self.assertEqual((count, notes), (2, []))
        still = screen.still(self.video, self.dd, clips, 3.0, self.dir / "still.jpg")
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(still), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             capture_output=True, check=True).stdout
        px = lambda x, y: raw[(y * 1920 + x) * 3:(y * 1920 + x) * 3 + 3]  # noqa: E731
        title = self.block(self.TITLE)
        x1, y0, y1 = title["ink"][2], title["ink"][1], title["ink"][3]
        # "Clarity of goals" runs further right than "Buts clairs": its end is gone, the blue rebuilt there.
        gone = [px(x, y) for x in range(x1 - 60, x1, 3) for y in range(y0, y1, 3)]
        self.assertTrue(all(abs(p[0] - BLUE[0]) + abs(p[1] - BLUE[1]) + abs(p[2] - BLUE[2]) < 40 for p in gone))
        # and the translation drawn where the title starts, in its colour
        drawn_ = [px(x, y) for x in range(200, 300) for y in range(y0, y1)]
        self.assertTrue(any(min(p) > 200 for p in drawn_))


class Routes(unittest.TestCase):
    """The review stop over the API: start it, read it, correct it, render it."""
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
        raw = r.read()
        c.close()
        return r.status, (json.loads(raw) if r.getheader("Content-Type", "").startswith("application/json") else raw)

    def blocks(self):
        dd = self.d / "screen-fr"
        dd.mkdir()
        (dd / "00-source.json").write_text(json.dumps({"final": screen.final_print(self.d / "demo.mp4"),
                                                       "width": 1920, "height": 1080, "band": 1080, "fps": 25.0,
                                                       "duration": 40.0, "lang": "fr"}))
        line = {"text": "Clarity of goals", "x0": 200, "y0": 248, "x1": 640, "y1": 300, "coverage": 0.4,
                "baseline": 300.0}
        title = {"id": 0, "text": "Clarity of goals", "translate": True, "translation": "Buts clairs",
                 "spans": [{"start": 1.0, "end": 4.0, "cover": [1.0, 4.0], "fade_in": 0, "fade_out": 0}],
                 "ref": 2.0, "score": 0.01, "weight": "bold", "fs": 72.0, "color": "#ffffff", "align": "left",
                 "lines": [line], "ink": [200, 248, 640, 300], "panel": None, "cover": [190, 238, 650, 310]}
        app = {"id": 1, "text": "File  Edit  View", "translate": False, "spans": [], "seen": [2.0],
               "ink": [0, 0, 300, 20], "score": 0.02}
        (dd / "10-slides.json").write_text(json.dumps({"fps": 25.0, "blocks": [title, app]}))
        (dd / "stills").mkdir()
        (dd / "stills" / "0002.50.jpg").write_bytes(b"\xff\xd8 a still")

    def test_screen_text_needs_the_final_as_the_cut_stands(self):
        self.assertEqual(self.call("POST", "/projects/demo/screen", {"lang": "fr"})[0], 409)  # no final
        (self.d / "demo.mp4").write_bytes(b"final")
        (self.d / "demo-filter.txt").write_text(whole_graph(self.signals, self.edit, False))
        self.assertEqual(self.call("POST", "/projects/demo/screen", {"lang": "de"})[0], 400)
        self.assertEqual(self.call("POST", "/projects/demo/screen", {"lang": "fr", "voice": "Kore"})[0], 400)
        self.assertEqual(self.call("GET", "/projects/demo/screen/fr")[0], 404)
        status, job = self.call("POST", "/projects/demo/screen", {"lang": "fr"})
        self.assertEqual((status, job["kind"], job["args"]), (201, "screen", {"slug": "demo", "lang": "fr"}))

    def test_the_blocks_read_corrected_and_rendered(self):
        (self.d / "demo.mp4").write_bytes(b"final")
        self.blocks()
        status, found = self.call("GET", "/projects/demo/screen/fr")
        self.assertEqual((status, found["stage"], found["stale"], found["stills"]), (200, "review", None, ["0002.50.jpg"]))
        title, app = found["blocks"]
        self.assertEqual((title["translation"], title["still"], title["scale"]), ("Buts clairs", "0002.50.jpg", 1.0))
        # A still made again keeps its name: the status says when, so a page asks for the new picture.
        still = self.d / "screen-fr" / "stills" / "0002.50.jpg"
        self.assertEqual(found["stills_made"], int(still.stat().st_mtime * 1000))
        os.utime(still, (still.stat().st_atime, still.stat().st_mtime + 60))
        self.assertEqual(self.call("GET", "/projects/demo/screen/fr")[1]["stills_made"], found["stills_made"] + 60000)
        self.assertEqual(self.call("GET", f"/projects/demo/screen/fr/stills/0002.50.jpg?v={found['stills_made']}")[0], 200)
        self.assertEqual(app["why_not"], "not slide text (an app, a name, a brand, a URL…)")
        self.assertEqual(self.call("GET", "/projects/demo")[1]["summary"]["screens"],
                         {"fr": {"review": True, "rendered": False, "stale": None}})
        refused = [{"blocks": []}, {"blocks": [{"id": 9, "translation": "x"}]}, {"blocks": [{"id": 0, "fs": 3}]},
                   {"blocks": [{"id": 0, "translation": " "}]}, {"blocks": [{"id": 0, "translate": "yes"}]},
                   {"blocks": [{"id": 0, "weight": "heavy"}]}]
        for body in refused:
            with self.subTest(body=body):
                self.assertEqual(self.call("POST", "/projects/demo/screen/fr", body)[0], 400)
        status, found = self.call("POST", "/projects/demo/screen/fr",
                                  {"blocks": [{"id": 0, "translation": "  Des   buts clairs "}, {"id": 1, "translate": False}]})
        self.assertEqual((status, found["blocks"][0]["translation"]), (200, "Des buts clairs"))
        kept = json.loads((self.d / "screen-fr" / "10-overrides.json").read_text())
        self.assertEqual(kept["Clarity of goals"], {"exact": True, "translation": "Des buts clairs"})
        self.assertEqual(self.call("GET", "/projects/demo/screen/fr/stills/0002.50.jpg"), (200, b"\xff\xd8 a still"))
        self.assertEqual(self.call("GET", "/projects/demo/screen/fr/stills/..%2Fx.jpg")[0], 400)
        self.assertEqual(self.call("GET", "/projects/demo/screen/fr/stills/0009.00.jpg")[0], 404)
        status, job = self.call("POST", "/projects/demo/screen/fr/render", {"stills": True})
        self.assertEqual((status, job["kind"], job["args"]), (201, "screen-render", {"slug": "demo", "lang": "fr", "stills": True}))
        self.assertEqual(self.call("POST", "/projects/demo/screen/fr", {"blocks": [{"id": 0, "translation": "x"}]})[0],
                         409)  # a render waits or runs
        (self.d / "demo.mp4").write_bytes(b"the final made again")
        self.assertEqual(self.call("GET", "/projects/demo/screen/fr")[1]["stale"], "the final has been rendered again since")


if __name__ == "__main__":
    unittest.main()
