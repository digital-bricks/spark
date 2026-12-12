import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import settings
from engine.api import command
from engine.settings import Invalid, export_root, read, update


class Settings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name) / "work"
        self.work.mkdir()
        self.video = self.work / "my tutorial.mkv"
        self.video.write_bytes(b"")
        self.env = mock.patch.dict(os.environ)
        self.env.start()
        os.environ.pop("SPARK_EXPORT", None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_nothing_saved_is_the_defaults(self):
        found = read(self.work)
        self.assertEqual(found["settings"], settings.DEFAULTS)
        self.assertEqual(found["saved"], [])
        self.assertEqual(found["transcribers"], ["auto", "gemini", "whisper"])
        self.assertEqual(found["whisper_models"]["small"]["mb"], 488)
        self.assertEqual(found["export_root"], str(settings.default_export()))

    def test_only_what_was_chosen_is_saved(self):
        found = update(self.work, {"transcriber": "whisper", "max_pause": 1, "keep_pause": 0.5})
        self.assertEqual(found["saved"], ["keep_pause", "max_pause", "transcriber"])
        self.assertEqual(found["settings"]["whisper_model"], "small")
        self.assertEqual(json.loads((self.work / settings.FILE).read_text()),
                         {"transcriber": "whisper", "max_pause": 1.0, "keep_pause": 0.5})
        # null puts one back to its default; the others stay
        self.assertEqual(update(self.work, {"transcriber": None})["saved"], ["keep_pause", "max_pause"])

    def test_refused_all_or_nothing(self):
        update(self.work, {"max_pause": 1.0})
        refused = [
            ({}, "the settings to change"),
            ([], "the settings to change"),
            ({"voice": "Kore"}, "no setting 'voice'"),
            ({"transcriber": "openai"}, "transcriber must be one of auto, gemini, whisper"),
            ({"whisper_model": "large"}, "whisper_model must be one of base, small"),
            ({"max_pause": "1"}, "max_pause must be a number of seconds"),
            ({"max_pause": True}, "max_pause must be a number of seconds"),
            ({"keep_pause": -0.1}, "keep_pause must be a number of seconds"),
            ({"max_pause": 30}, "from 0 to 5"),
            ({"transcriber": "whisper", "keep_pause": 1.5}, "must not be longer than max_pause"),
            ({"max_pause": 0.2}, "must not be longer than max_pause"),  # under the default keep_pause, 0.3
            ({"export_folder": "Videos/out"}, "must be a full path"),
            ({"export_folder": str(self.work / "out")}, "outside Spark's work folder"),
            ({"export_folder": str(self.video)}, "outside Spark's work folder"),
            ({"export_folder": 3}, "must be a path"),
            ({"dub_lang": "de"}, "dub_lang must be one of en, fr"),
            ({"dub_voice": "Nobody"}, "dub_voice must be one of Gemini's voices"),
            ({"studios": "make"}, "studios must be a list of make and meet"),
            ({"studios": ["make", "edit"]}, "studios must be a list of make and meet"),
        ]
        for changes, why in refused:
            with self.subTest(changes=changes), self.assertRaises(Invalid) as caught:
                update(self.work, changes)
            self.assertIn(why, str(caught.exception))
        self.assertEqual(settings.saved(self.work), {"max_pause": 1.0})
        a_file = Path(self.tmp.name) / "a file"
        a_file.write_text("")
        with self.assertRaises(Invalid) as caught:
            update(self.work, {"export_folder": str(a_file)})
        self.assertIn("is a file, not a folder", str(caught.exception))

    def test_studios(self):
        # not chosen: null, and the window asks; chosen: in the window's order, once each; [] is neither, not unset
        self.assertIsNone(read(self.work)["settings"]["studios"])
        self.assertEqual(update(self.work, {"studios": ["meet", "make", "meet"]})["settings"]["studios"], ["make", "meet"])
        self.assertEqual(update(self.work, {"studios": []})["settings"]["studios"], [])
        self.assertEqual(settings.saved(self.work), {"studios": []})
        self.assertIsNone(update(self.work, {"studios": None})["settings"]["studios"])
        # a job never takes it: it is the window's (and Claude's), no command has such an option
        update(self.work, {"studios": ["make"]})
        argv, _, args = command("ingest", {"video": str(self.video)}, self.work)
        self.assertNotIn("studios", args)
        self.assertFalse(any("studios" in a for a in argv))

    def test_how_long_a_lesson_log_is_kept(self):
        found = read(self.work)
        self.assertEqual((found["settings"]["room_keep_days"], found["room_keep_days"]), (30, [7, 30, 90, 365]))
        self.assertEqual(update(self.work, {"room_keep_days": 90})["settings"]["room_keep_days"], 90)
        for wrong in (14, "30", 30.0, True, 0):
            with self.subTest(wrong=wrong), self.assertRaises(Invalid):
                update(self.work, {"room_keep_days": wrong})
        self.assertEqual(update(self.work, {"room_keep_days": None})["settings"]["room_keep_days"], 30)
        # a job never takes it: the sweep reads it, no command has such an option
        update(self.work, {"room_keep_days": 7})
        self.assertNotIn("room_keep_days", command("ingest", {"video": str(self.video)}, self.work)[2])

    def test_a_file_not_ours_is_no_settings(self):
        for text in ("not json", "[1, 2]", '{"transcriber": "whisper", "dropped": true}'):
            (self.work / settings.FILE).write_text(text)
            self.assertEqual(settings.saved(self.work), {"transcriber": "whisper"} if "dropped" in text else {})

    def test_where_export_goes(self):
        out = Path(self.tmp.name) / "exports"
        self.assertEqual(export_root(self.work), settings.default_export())
        update(self.work, {"export_folder": str(out) + "/"})
        self.assertEqual(export_root(self.work), out.resolve())
        os.environ["SPARK_EXPORT"] = str(Path(self.tmp.name) / "scratch")
        self.assertEqual(export_root(self.work), Path(self.tmp.name) / "scratch")  # a scratch engine's wins
        del os.environ["SPARK_EXPORT"]
        update(self.work, {"export_folder": ""})  # empty: back to the default
        self.assertEqual(export_root(self.work), settings.default_export())

    def test_a_job_takes_what_it_was_not_told(self):
        update(self.work, {"transcriber": "whisper", "whisper_model": "base", "max_pause": 1.2, "keep_pause": 0.4,
                           "export_folder": str(Path(self.tmp.name) / "exports")})
        argv, _, args = command("yt", {"video": str(self.video), "no_render": True, "keep_pause": 0.2}, self.work)
        self.assertEqual(argv[6:], ["--no-render", "--keep-pause=0.2", "--transcriber=whisper", "--whisper-model=base",
                                    "--max-pause=1.2", "--slug=my tutorial"])
        self.assertEqual(args["keep_pause"], 0.2)  # what the job is told wins
        argv, _, _ = command("ingest", {"video": str(self.video)}, self.work)
        self.assertEqual(argv[6:], ["--transcriber=whisper", "--whisper-model=base", "--slug=my tutorial"])
        with self.assertRaises(Exception) as caught:  # told a max_pause under the saved keep_pause
            command("yt", {"video": str(self.video), "max_pause": 0.3}, self.work)
        self.assertIn("keep_pause must not be longer", str(caught.exception))


class DefaultExport(unittest.TestCase):
    """Spark in Movies on a Mac."""

    def test_spark_in_movies(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(Path, "home", return_value=Path(home)):
            videos = Path(home) / "Movies"
            videos.mkdir()
            with mock.patch.object(settings.sys, "platform", "darwin"):
                self.assertEqual(settings.default_export(), videos / "Spark")


if __name__ == "__main__":
    unittest.main()
