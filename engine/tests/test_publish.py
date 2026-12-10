import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from engine.api import Engine
from engine.publish import (Invalid, check_metadata, clean, cues, export, export_captions, fingerprint, kept_from, kept_words,
                            lines, read_metadata, read_short, short_named, srt, tags_length, vtt, write_metadata,
                            write_short_text)
from engine.yt import layout, whole_graph


def piece(start, end, **more):
    return {"start": start, "end": end, "source": "screen", "zoom": 1.0, **more}


def said(start, end, text, role="learner", **more):
    return {"start": start, "end": end, "text": text, "role": role, "lang": "en", **more}


def texts(found):
    return [" ".join(c["lines"]) for c in found]


class Retimed(unittest.TestCase):
    """The words the viewer hears, in the final video's time."""

    def test_a_cut_inside_a_segment_keeps_the_words_on_its_kept_side(self):
        # Four words of equal length over 0–4 s, a word a second; the cut keeps 0–2 s and 10–12 s.
        found = [said(0, 4, "aaa bbb ccc ddd"), said(10, 12, "eee fff")]
        heard = kept_words(found, [piece(0, 2), piece(10, 12)])
        self.assertEqual([w["text"] for w in heard], ["aaa", "bbb", "eee", "fff"])
        self.assertEqual([(round(w["start"], 2), round(w["end"], 2)) for w in heard],
                         [(0, 1), (1, 2), (2, 3), (3, 4)])
        self.assertEqual([w["run"] for w in heard], [0, 0, 1, 1])  # a caption ends at the cut

    def test_code_words_and_cut_segments_are_left_out_even_where_the_cut_keeps_them(self):
        found = [said(0, 2, "keep this."), said(2, 3, "cut that", role="code", code="cut_that"),
                 said(3, 5, "a take", role="cut", why="cut that"), said(5, 7, "and this.")]
        self.assertEqual([w["text"] for w in kept_words(found, [piece(0, 7)])], ["keep", "this.", "and", "this."])

    def test_a_stretch_played_twice_is_captioned_twice(self):
        found = [said(10, 12, "the end"), said(0, 2, "hello there")]
        heard = kept_words(found, [piece(10, 12), piece(0, 2), piece(10, 12)])  # a cold open
        self.assertEqual([w["text"] for w in heard], ["the", "end", "hello", "there", "the", "end"])
        self.assertEqual(round(heard[-2]["start"], 2), 4.0)

    def test_a_zoom_moves_nothing_and_a_punch_in_is_not_a_cut(self):
        found = [said(0, 4, "aaa bbb ccc ddd")]
        heard = kept_words(found, [piece(0, 2), piece(2, 4, zoom=1.08)])
        self.assertEqual([(w["start"], w["run"]) for w in heard], [(0, 0), (1, 0), (2, 0), (3, 0)])

    def test_a_piece_at_speed_two_takes_half_the_time(self):
        found = [said(0, 4, "aaa bbb ccc ddd"), said(4, 6, "eee fff")]
        heard = kept_words(found, [piece(0, 4, speed=2.0), piece(4, 6)])
        self.assertEqual([w["start"] for w in heard], [0, 0.5, 1, 1.5, 2, 3])
        self.assertEqual(kept_from([piece(0, 4, speed=2.0), piece(4, 6)], 5.0), (3.0, 0.0))

    def test_whispers_own_word_times_are_used_when_there(self):
        words = [{"word": " Hello", "start": 0.0, "end": 0.2}, {"word": " world.", "start": 1.5, "end": 2.0}]
        heard = kept_words([said(0, 2, "Hello world.", words=words)], [piece(1, 2)])
        self.assertEqual([(w["text"], w["start"]) for w in heard], [("world.", 0.5)])


class Captions(unittest.TestCase):
    def test_lines_are_42_characters_two_at_most_broken_evenly(self):
        self.assertEqual(lines("Short enough."), ["Short enough."])
        two = lines("So this is really like just a prototype, just got something working")
        self.assertEqual(two, ["So this is really like just a prototype,", "just got something working"])
        self.assertTrue(all(len(x) <= 42 for x in two))
        self.assertIsNone(lines("x" * 40 + " " + "y" * 40 + " " + "z" * 10))
        self.assertEqual(lines("https://example.com/" + "a" * 40), ["https://example.com/" + "a" * 40])

    def test_a_caption_ends_at_a_cut_a_pause_or_a_sentence(self):
        heard = [{"text": t, "start": s, "end": s + 0.4, "run": r} for t, s, r in [
            ("First,", 0, 0), ("open", 0.5, 0), ("the", 1, 0), ("terminal", 1.5, 0), ("window", 2, 0),
            ("please.", 2.5, 0), ("Then", 3, 0), ("type.", 3.5, 0),  # a sentence ends; then a short one
            ("After", 4, 1),                                         # a cut
            ("a", 7, 1), ("pause", 7.5, 1)]]                        # 2.6 s of silence
        self.assertEqual(texts(cues(heard, 10)),
                         ["First, open the terminal window please. Then type.", "After", "a pause"])

    def test_each_is_up_long_enough_to_read_but_not_into_the_next(self):
        heard = [{"text": "Hi.", "start": 0, "end": 0.3, "run": 0},
                 {"text": "Bye", "start": 0.5, "end": 0.8, "run": 1}]
        first, second = cues(heard, 1.2)
        self.assertEqual((first["start"], first["end"]), (0, 0.5))   # stops where the next starts
        self.assertEqual((second["start"], second["end"]), (0.5, 1.2))  # a second would pass the end

    def test_seven_seconds_at_most(self):
        heard = [{"text": f"w{i}", "start": i, "end": i + 0.9, "run": 0} for i in range(10)]
        found = cues(heard, 20)
        self.assertTrue(all(c["end"] - c["start"] <= 7 for c in found))
        self.assertEqual(texts(found), ["w0 w1 w2 w3 w4 w5 w6", "w7 w8 w9"])

    def test_srt_and_vtt(self):
        found = [{"start": 0.21, "end": 3.5, "lines": ["Hey everyone,", "this is <Spark> & co"]},
                 {"start": 3661.0, "end": 3663.25, "lines": ["An hour in."]}]
        self.assertEqual(srt(found),
                         "1\n00:00:00,210 --> 00:00:03,500\nHey everyone,\nthis is <Spark> & co\n\n"
                         "2\n01:01:01,000 --> 01:01:03,250\nAn hour in.\n\n")
        self.assertEqual(vtt(found, "en"),
                         "WEBVTT\nKind: captions\nLanguage: en\n\n"
                         "00:00:00.210 --> 00:00:03.500\nHey everyone,\nthis is &lt;Spark&gt; &amp; co\n\n"
                         "01:01:01.000 --> 01:01:03.250\nAn hour in.\n\n")

    def test_written_beside_the_video_in_its_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "demo"
            d.mkdir()
            (d / "03-codewords.json").write_text(json.dumps({"segments": [
                said(0, 2, "Bonjour à tous.", lang="fr"), said(3, 4, "coupe", role="code"),
                said(5, 8, "On commence.", lang="fr")]}))
            edit = {"pieces": [piece(0, 2), piece(5, 8)]}
            found = export_captions(d, edit)
            self.assertEqual((found["lang"], found["captions"], found["length"]), ("fr", 2, 5.0))
            self.assertEqual([Path(f).name for f in found["files"]], ["demo.fr.srt", "demo.fr.vtt"])
            self.assertIn("00:00:02,000 --> 00:00:05,000\nOn commence.", (d / "demo.fr.srt").read_text())
            self.assertTrue((d / "demo.fr.vtt").read_text().startswith("WEBVTT\nKind: captions\nLanguage: fr\n"))
            with self.assertRaisesRegex(Invalid, "come with translation"):
                export_captions(d, edit, "en")
            with self.assertRaisesRegex(Invalid, "not a language code"):
                export_captions(d, edit, "../x")
            with self.assertRaisesRegex(Invalid, "keeps none of the words"):
                export_captions(d, {"pieces": [piece(3, 4)]})


EDIT = {"pieces": [piece(0, 30), piece(40, 70), piece(80, 120)]}  # 100 s of video


def chapters(*times):
    return [{"title": f"Part {i}", "at": t} for i, t in enumerate(times)]


class Metadata(unittest.TestCase):
    def check(self, title="A title", description="", tags=(), chapters=(), pieces=EDIT["pieces"]):
        return check_metadata(title, description, list(tags), list(chapters), pieces)

    def refused(self, pattern, **given):
        with self.assertRaisesRegex(Invalid, pattern):
            self.check(**given)

    def test_chapters_follow_youtubes_rules(self):
        self.assertEqual(len(self.check(chapters=chapters(0, 30, 60))["chapters"]), 3)
        self.assertEqual(self.check(chapters=[])["chapters"], [])  # none at all is allowed
        self.refused(r"2 chapters: YouTube needs 3 or more", chapters=chapters(0, 30))
        self.refused(r'chapter 1 \("Part 0"\) at 0:05: the first chapter starts at 0:00', chapters=chapters(5, 30, 60))
        self.refused(r"chapter 3 .* at 0:20 comes before or with the one before it", chapters=chapters(0, 30, 20))
        self.refused(r"chapter 2 .* at 0:30 is 9 s long: each chapter is 10 s or more", chapters=chapters(0, 30, 39))
        self.refused(r"chapter 3 .* at 1:31 is 9 s long", chapters=chapters(0, 30, 91))      # the last runs to 100 s
        self.refused(r"chapter 3 .* at 1:45 is past the end of the video \(1:40\)", chapters=chapters(0, 30, 105))
        self.refused(r"chapter 2 \(\"b\"\) needs at .* or source", chapters=[{"title": "a", "at": 0},
                                                                                  {"title": "b"}, {"title": "c", "at": 50}])

    def test_the_final_length_comes_from_the_cut_list(self):
        self.check(chapters=chapters(0, 30, 90))
        self.refused("past the end", chapters=chapters(0, 30, 90), pieces=EDIT["pieces"][:2])  # 60 s

    def test_a_chapter_in_the_recordings_time_is_mapped_to_the_final_videos(self):
        given = [{"title": "Start", "source": 0.4}, {"title": "Middle", "source": 45.5},
                 {"title": "End", "source": 77.0}]  # 77 s is cut: on to 80 s, the next moment kept
        found = self.check(chapters=given)["chapters"]
        self.assertEqual([(c["at"], c["source"]) for c in found], [(0, 0.4), (35, 45.5), (60, 77.0)])
        self.refused(r"31 s of the recording is cut, and so is what follows it",
                     chapters=[given[0], {"title": "Gap", "source": 31}, given[2]])

    def test_written_in_where_asked_or_at_the_end(self):
        at_end = self.check(description="Hello.\n\nLinks", chapters=chapters(0, 30, 60))["written"]
        self.assertEqual(at_end, "Hello.\n\nLinks\n\n0:00 Part 0\n0:30 Part 1\n1:00 Part 2")
        placed = self.check(description="Hello.\n\nChapters\n{chapters}\n\nLinks", chapters=chapters(0, 30, 60))
        self.assertEqual(placed["written"], "Hello.\n\nChapters\n0:00 Part 0\n0:30 Part 1\n1:00 Part 2\n\nLinks")
        self.assertEqual(self.check(description="Hi\n\n{chapters}\n\nBye")["written"], "Hi\n\nBye")
        self.refused(r"has a timestamp of its own \('0:00 Intro'\)", description="Hi\n0:00 Intro")
        long = [piece(0, 4000)]
        self.assertIn("1:06:40 Part 2", self.check(chapters=chapters(0, 30, 4000), pieces=long + long)["written"])

    def test_title_description_and_tags(self):
        self.check(title="x" * 100)
        self.refused("the title is 101 characters: YouTube takes 100", title="x" * 101)
        self.refused("the title must be some text", title="  ")
        self.refused("the title must be one line", title="a\nb")
        self.refused("can't have < or >", title="a <b>")
        self.refused("can't have < or >", description="1 < 2")
        self.check(description="e" * 5000)
        self.check(description="é" * 2500)              # 5000 bytes
        self.refused(r"the description is 5002 bytes .* takes 5000", description="é" * 2501)
        self.refused(r"is 5017 bytes with the chapters written in", description="e" * 4980,
                     chapters=chapters(0, 30, 60))
        self.assertEqual(tags_length(["Foo-Baz"]), 7)  # YouTube's own example
        self.assertEqual(tags_length(["Foo Baz"]), 9)
        self.assertEqual(tags_length(["a", "b c"]), 1 + 1 + 5)
        self.check(tags=["x" * 99] * 5)                # 495 and 4 commas
        self.refused(r"the tags come to 501 characters", tags=["x" * 99] * 4 + ["x" * 101])
        self.refused("has a comma", tags=["a, b"])


class Saved(unittest.TestCase):
    def test_saved_with_the_project_and_stale_when_the_cut_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            found = write_metadata(d, EDIT, "A title", "About it.\n\n{chapters}", ["a", "b"], chapters(0, 30, 60))
            self.assertEqual(found["chapters"], ["0:00 Part 0", "0:30 Part 1", "1:00 Part 2"])
            self.assertEqual((d / "description.txt").read_text(), "About it.\n\n0:00 Part 0\n0:30 Part 1\n1:00 Part 2\n")
            saved = read_metadata(d, EDIT)
            self.assertEqual((saved["title"], saved["description"], saved["stale"]),
                             ("A title", "About it.\n\n{chapters}", False))
            zoomed = {"pieces": [{**EDIT["pieces"][0], "zoom": 1.5}] + EDIT["pieces"][1:]}
            self.assertFalse(read_metadata(d, zoomed)["stale"])  # a zoom moves no time
            self.assertTrue(read_metadata(d, {"pieces": EDIT["pieces"][1:]})["stale"])
            self.assertNotEqual(fingerprint(EDIT["pieces"]), fingerprint(EDIT["pieces"][1:]))


class ShortText(unittest.TestCase):
    def test_a_shorts_text_is_checked_and_saved_beside_it_its_cover_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "short-stack-1-4.mp4").write_bytes(b"short")
            short = short_named(d, "short-stack-1-4.mp4")
            (d / "short-stack-1-4.json").write_text(json.dumps({"cover": {"bottom": "Hi"}}))
            found = write_short_text(short, " A Short #tips ", "What it shows.\n\n#tips #nodegx", ["a", "b c"])
            self.assertEqual((found["title"], found["hashtags"]), ("A Short #tips", ["#tips", "#tips", "#nodegx"]))
            self.assertEqual(read_short(short), {"file": "short-stack-1-4.mp4", "title": "A Short #tips",
                                                 "description": "What it shows.\n\n#tips #nodegx", "tags": ["a", "b c"],
                                                 "hashtags": ["#tips", "#tips", "#nodegx"], "cover": {"bottom": "Hi"},
                                                 "drawn": None})
            (d / "short-stack-1-4.cover.jpg").write_bytes(b"jpeg")
            self.assertEqual(read_short(short)["drawn"], "short-stack-1-4.cover.jpg")
            self.assertEqual(write_short_text(short, "Only a title", None, None)["tags"], [])

    def test_what_youtube_would_refuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "short-stack-1-4.mp4").write_bytes(b"short")
            short = d / "short-stack-1-4.mp4"
            for given, said in [(("", "", []), "the title must be some text"),
                                (("x" * 101, "", []), "the title is 101 characters"),
                                (("A", "<b>", []), "the description can't have < or >"),
                                (("A", "é" * 2501, []), "5002 bytes"),
                                (("A", " ".join(f"#t{i}" for i in range(61)), []), "61 hashtags"),
                                (("A", "", ["a,b"]), "has a comma")]:
                with self.assertRaises(Invalid, msg=given) as caught:
                    write_short_text(short, *given)
                self.assertIn(said, str(caught.exception))
            self.assertFalse((d / "short-stack-1-4.json").exists())
            with self.assertRaises(Invalid):
                short_named(d, "../demo.mp4")
            with self.assertRaises(FileNotFoundError) as caught:
                short_named(d, "short-stack-9-12.mp4")
            self.assertIn("its Shorts are short-stack-1-4.mp4", str(caught.exception))


class Export(unittest.TestCase):
    signals = {"video": "rec.mkv", "duration": 120.0, "until": 0.0, "fps": 30.0, "sample_rate": 48000,
               "video_start": 0.0, "audio_start": 0.0, "layout": layout(1920, 1080, False)}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name) / "work"
        self.d = self.work / "demo"
        self.d.mkdir(parents=True)
        self.edit = {"pieces": [piece(0, 40), piece(50, 90)]}
        (self.d / "demo.mp4").write_bytes(b"final")
        (self.d / "demo-filter.txt").write_text(whole_graph(self.signals, self.edit, False))
        (self.d / "short-stack-1-4.mp4").write_bytes(b"short")
        (self.d / "short-stack-5-9.part.mp4").write_bytes(b"half")
        (self.d / "draft.mp4").write_bytes(b"draft")
        self.out = Path(self.tmp.name) / "out"

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_files_to_upload_and_nothing_else(self):
        (self.d / "02-transcript.json").write_text(json.dumps([said(1, 3, "Hello there."), said(55, 57, "And then.")]))
        write_metadata(self.d, self.edit, "A title", "About it.", ["one", "two words"], [])
        write_short_text(self.d / "short-stack-1-4.mp4", "A Short", "The bit about it. #demo", ["one"])
        (self.d / "short-stack-1-4.cover.png").write_bytes(b"cover")
        found = export(self.d, self.signals, self.edit, str(self.out))
        self.assertEqual(found["files"], ["demo.mp4", "demo.en.srt", "demo.en.vtt", "description.txt", "title.txt",
                                          "tags.txt", "short-stack-1-4.txt", "short-stack-1-4.mp4",
                                          "short-stack-1-4.cover.png"])
        self.assertEqual((self.out / "short-stack-1-4.txt").read_text(),
                         "TITLE\nA Short\n\nDESCRIPTION\nThe bit about it. #demo\n\nTAGS\none\n")
        self.assertEqual((found["folder"], found["notes"]), (str(self.out.resolve()), []))
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), sorted(found["files"]))
        self.assertEqual((self.out / "tags.txt").read_text(), "one, two words\n")
        self.assertEqual((self.out / "demo.mp4").read_bytes(), b"final")
        # Again: the final is already there, so it is not copied (a marker in the copy survives).
        (self.out / "demo.mp4").write_bytes(b"FINAL")
        os.utime(self.out / "demo.mp4", (0, (self.d / "demo.mp4").stat().st_mtime))
        export(self.d, self.signals, self.edit, str(self.out))
        self.assertEqual((self.out / "demo.mp4").read_bytes(), b"FINAL")

    def test_without_metadata_or_a_transcript_it_says_what_is_missing(self):
        os.environ["SPARK_EXPORT"] = str(self.out)
        try:
            found = export(self.d, self.signals, self.edit)
        finally:
            del os.environ["SPARK_EXPORT"]
        self.assertEqual(found["folder"], str((self.out / "demo").resolve()))  # a folder per project
        self.assertEqual(found["files"], ["demo.mp4", "short-stack-1-4.mp4"])
        self.assertEqual(found["notes"], ["no title, description or tags: write the YouTube text to have them",
                                          "short-stack-1-4.mp4 has no title or description: write its text to have them",
                                          "short-stack-1-4.mp4 has no cover: draw its cover to have one",
                                          "no captions: the project has no transcript"])

    def test_refused(self):
        for folder, why in [("out", "must be a full path"), (str(self.work / "x"), "outside Spark's work folder")]:
            with self.assertRaises(Invalid) as caught:
                export(self.d, self.signals, self.edit, folder)
            self.assertIn(why, str(caught.exception))
        write_metadata(self.d, self.edit, "A title", "", [], [])
        with self.assertRaises(Invalid) as caught:  # the end screen changes the final, not its times
            export(self.d, self.signals, {**self.edit, "end_screen": {"label": "", "length": 20}}, str(self.out))
        self.assertIn("render the final again first", str(caught.exception))
        shorter = {"pieces": self.edit["pieces"][:1]}
        (self.d / "demo-filter.txt").write_text(whole_graph(self.signals, shorter, False))
        with self.assertRaises(Invalid) as caught:
            export(self.d, self.signals, shorter, str(self.out))
        self.assertIn("write the YouTube text again first", str(caught.exception))
        (self.d / "demo.mp4").unlink()
        with self.assertRaises(Invalid) as caught:
            export(self.d, self.signals, shorter, str(self.out))
        self.assertIn("no final video yet", str(caught.exception))
        self.assertFalse(self.out.exists())  # nothing made for a refused export

    def test_cleaned_once_exported_the_json_and_text_kept(self):
        (self.d / "04-edit.json").write_text(json.dumps(self.edit))
        (self.d / "02-upload.wav").write_bytes(b"sound")
        (self.d / "cover-1.png").write_bytes(b"cover")
        with self.assertRaisesRegex(Invalid, "^not exported yet"):
            clean(self.d)
        export(self.d, self.signals, self.edit, str(self.out))
        (self.d / "short-stack-20-30.mp4").write_bytes(b"later")
        with self.assertRaisesRegex(Invalid, "^short-stack-20-30.mp4 was made after the export"):
            clean(self.d)
        (self.d / "short-stack-20-30.mp4").unlink()
        (self.out / "cover-1.png").unlink()
        with self.assertRaisesRegex(Invalid, f"^cover-1.png is no longer in {self.out.resolve()} as it was exported"):
            clean(self.d)
        export(self.d, self.signals, self.edit, str(self.out))
        (self.d / "demo.mp4").write_bytes(b"rendered again")
        with self.assertRaisesRegex(Invalid, "^demo.mp4 has changed since the export"):
            clean(self.d)
        export(self.d, self.signals, self.edit, str(self.out))

        (self.d / "rec.mkv").write_bytes(b"the recording, kept in the work folder")
        found = clean(self.d, self.d / "rec.mkv")
        self.assertEqual(found["deleted"], ["02-upload.wav", "cover-1.png", "demo.mp4", "draft.mp4",
                                            "short-stack-1-4.mp4", "short-stack-5-9.part.mp4"])
        self.assertEqual(found["freed"], 38)  # bytes
        self.assertEqual(sorted(p.name for p in self.d.iterdir()),
                         ["04-edit.json", "demo-filter.txt", "export.json", "rec.mkv"])
        self.assertIn("cleaned", json.loads((self.d / "export.json").read_text()))
        self.assertEqual((self.out / "demo.mp4").read_bytes(), b"rendered again")  # the export is not touched


class OverHttp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.d = self.work / "demo"
        self.d.mkdir()
        (self.d / "02-transcript.json").write_text(json.dumps(
            [{"id": 0, "start": 1, "end": 4, "text": "First, open the terminal.", "lang": "en"}]))
        self.engine = Engine(0, self.work, token="secret")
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

    def test_captions_and_metadata(self):
        self.assertEqual(self.call("POST", "/projects/demo/captions", {}),
                         (404, {"error": "no 04-edit.json in 'demo' yet"}))
        (self.d / "04-edit.json").write_text(json.dumps({**EDIT, "stats": {"result": 100.0}}))
        status, found = self.call("POST", "/projects/demo/captions")
        self.assertEqual((status, found["captions"], found["first"]), (200, 1, ["0:01.0–0:04.0 First, open the terminal."]))
        self.assertEqual(self.call("POST", "/projects/demo/captions", {"lang": "de"})[0], 400)

        self.assertEqual(self.call("GET", "/projects/demo/metadata"), (404, {"error": "no metadata in 'demo' yet"}))
        status, said = self.call("POST", "/projects/demo/metadata", {"title": "T", "chapters": chapters(0, 30)})
        self.assertEqual((status, said["error"]), (400, "2 chapters: YouTube needs 3 or more (or none)"))
        status, said = self.call("POST", "/projects/demo/metadata", {"title": "T", "chapters": chapters(0, 30, 60)})
        self.assertEqual((status, said["length"]), (200, 100.0))
        self.assertFalse(self.call("GET", "/projects/demo/metadata")[1]["stale"])
        (self.d / "04-edit.json").write_text(json.dumps({"pieces": EDIT["pieces"][1:]}))
        self.assertTrue(self.call("GET", "/projects/demo/metadata")[1]["stale"])


if __name__ == "__main__":
    unittest.main()
