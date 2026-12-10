import array
import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from engine import api, gemini, ingest, whisper
from engine.ingest import apply_codewords


def w(text, start, end, span=0):
    """A word on the recording's timeline, as whisper.on_recording gives them."""
    return {"word": text, "start": start, "end": end, "p": 0.9, "span": span}


def said(*parts, start=0.0, span=0, gap=0.05):
    """Words for a sentence said at an even pace, 0.3 s a word; "|" is a pause of 0.6 s."""
    out, t = [], start
    for part in parts:
        if part == "|":
            t += 0.6
            continue
        out.append(w(" " + part, round(t, 2), round(t + 0.3, 2), span))
        t += 0.3 + gap
    return out


def texts(segments):
    return [s["text"] for s in segments]


def token(text, start_ms, end_ms, dtw=-1, p=0.9):
    return {"text": text, "offsets": {"from": start_ms, "to": end_ms}, "t_dtw": dtw, "p": p}


class Words(unittest.TestCase):
    def test_tokens_are_joined_into_words_and_special_ones_dropped(self):
        result = {"transcription": [{"tokens": [token("[_BEG_]", 0, 0), token(" Claud", 0, 300), token("e", 300, 400),
                                                token(",", 400, 450), token(" note", 500, 800), token("[_TT_40]", 800, 800)]},
                                    {"tokens": [token(" Paste", 1000, 1300), token(" point", 1300, 1600)]}]}
        self.assertEqual([x["word"] for x in whisper.words_of(result)], [" Claude,", " note", " Paste", " point"])

    def test_an_accent_split_across_two_tokens_is_one_character(self):
        e_acute = "é".encode()
        halves = [b.to_bytes(1, "big").decode("utf-8", "surrogateescape") for b in e_acute]
        result = {"transcription": [{"tokens": [token(" caf", 0, 200), token(halves[0], 200, 250),
                                                token(halves[1], 250, 300)]}]}
        self.assertEqual(whisper.words_of(result)[0]["word"], " café")

    def test_the_aligned_time_starts_a_word_and_it_never_runs_into_the_next(self):
        result = {"transcription": [{"tokens": [token(" Cut", 900, 1400, dtw=120), token(" that", 1400, 2400, dtw=150)]}]}
        cut, that = whisper.words_of(result)
        self.assertEqual((cut["start"], cut["end"]), (1.2, 1.5))
        self.assertEqual(that["start"], 1.5)
        self.assertAlmostEqual(that["end"], 2.5)


class Spans(unittest.TestCase):
    def test_only_the_sound_is_heard_padded_and_joined_when_close(self):
        sounds = [[1.0, 2.0], [2.6, 3.0], [10.0, 11.0], [29.9, 31.0]]
        self.assertEqual(whisper.heard(sounds, 0.0, 30.0), [[0.75, 3.25], [9.75, 11.25], [29.65, 30.0]])

    def test_joined_with_a_silence_between_and_mapped_back(self):
        samples = array.array("h", bytes(20 * whisper.RATE * 2))
        joined, places = whisper.join(samples, 0.0, [[2.0, 4.0], [10.0, 11.0]])
        self.assertEqual(len(joined), round((2.0 + whisper.GAP + 1.0) * whisper.RATE))
        self.assertEqual(places, [(0.0, 2.0, 2.0), (2.0 + whisper.GAP, 10.0, 1.0)])
        self.assertEqual(whisper.to_recording(1.0, places, "start"), (3.0, 0))
        self.assertEqual(whisper.to_recording(2.6, places, "start"), (10.1, 1))
        # in the silence between: a start goes to the next span, an end stays in the last
        self.assertEqual(whisper.to_recording(2.2, places, "start"), (10.0, 1))
        self.assertEqual(whisper.to_recording(2.2, places, "end"), (4.0, 0))

    def test_a_word_timed_in_the_silence_belongs_to_the_next_span_and_none_runs_past_its_own(self):
        places = [(0.0, 2.0, 2.0), (2.5, 10.0, 1.0)]
        early = {"word": " Off", "start": 2.1, "end": 2.3, "p": 0.9}  # Whisper's first word after a silence, early
        long = {"word": " there.", "start": 1.5, "end": 3.2, "p": 0.9}  # a span's last word, given to the next
        off, there = whisper.on_recording([early, long], places)
        self.assertEqual((off["start"], off["span"]), (10.0, 1))
        self.assertAlmostEqual(off["end"], 10.2)
        self.assertEqual((there["start"], there["end"], there["span"]), (3.5, 4.0, 0))


class CodeWords(unittest.TestCase):
    """Every code word in a segment of its own, as the Gemini prompt asks for."""

    def segments(self, ws):
        return texts(whisper.segments_of(ws, "en"))

    def test_sentences_and_a_code_word_between_two(self):
        ws = said("This", "is", "the", "folder.", "|", "Cut", "that.", "|", "Now", "the", "terminal.")
        self.assertEqual(self.segments(ws), ["This is the folder.", "Cut that.", "Now the terminal."])

    def test_a_code_word_set_off_by_pauses_in_one_sentence_without_punctuation(self):
        ws = said("open", "the", "folder", "|", "off", "the", "record", "|", "this", "is", "a", "pain")
        self.assertEqual(self.segments(ws), ["open the folder", "off the record", "this is a pain"])

    def test_a_word_said_as_an_aside_before_comes_with_it(self):
        ws = said("I've", "opened", "my", "folder.", "No,", "|", "cut", "that.")
        self.assertEqual(self.segments(ws), ["I've opened my folder.", "No, cut that."])

    def test_the_viewers_last_word_before_a_pause_stays_theirs(self):
        # YT-tutorial-draft-1 at 1:36: "deploy" was taken with "Claude, presentation mode"
        ws = said("then", "you", "have", "to", "|", "deploy", "|", "Claude", "presentation", "mode.")
        self.assertEqual(self.segments(ws), ["then you have to deploy", "Claude presentation mode."])

    def test_run_into_a_sentence_it_is_taken_from_claude_to_the_end(self):
        ws = said("then", "you", "have", "to", "deploy", "Claude", "presentation", "mode.")
        self.assertEqual(self.segments(ws), ["then you have to deploy", "Claude presentation mode."])
        ws = said("So", "Claud", "you", "can", "cut", "that", "whole", "bit", "up", "to", "here.")
        self.assertEqual(self.segments(ws), ["So Claud you can cut that whole bit up to here."])

    def test_a_near_miss_inside_a_sentence_is_not_a_code_word(self):
        # yt-001 at 0:35: "but that didn't" scored 0.88 against "cut that"
        ws = said("how", "to", "build", "an", "app,", "but", "that", "didn't", "|", "come", "through.")
        segments = whisper.segments_of(ws, "en")
        self.assertEqual(texts(segments), ["how to build an app, but that didn't come through."])
        self.assertFalse(any(s["role"] == "code" for s in apply_codewords([{**s, "id": i}
                                                                            for i, s in enumerate(segments)])["segments"]))

    def test_a_note_runs_to_the_silence_and_a_choice_to_the_end_of_its_sentence(self):
        ws = (said("Rules", "again.", "|", "Claude,", "note:", "check", "Node.", "If", "not,", "add", "a", "step.")
              + said("Next", "one.", start=10, span=1))
        self.assertEqual(self.segments(ws), ["Rules again.", "Claude, note: check Node. If not, add a step.", "Next one."])
        ws = said("A", "choice:", "a", "tracker", "or", "a", "box.", "Pick", "one.")
        self.assertEqual(self.segments(ws), ["A choice: a tracker or a box.", "Pick one."])

    def test_never_across_a_silence_and_never_longer_than_max_segment(self):
        ws = said("and", "then", "we", "wait", span=0) + said("for", "the", "build", start=5, span=1)
        self.assertEqual(self.segments(ws), ["and then we wait", "for the build"])
        long = said(*["word"] * 20, "|", *["word"] * 20, "|", *["word"] * 10)
        pieces = whisper.segments_of(long, "en")
        self.assertTrue(all(s["end"] - s["start"] <= whisper.MAX_SEGMENT for s in pieces))
        self.assertEqual(sum(len(s["text"].split()) for s in pieces), 50)

    def test_the_shape_of_a_gemini_segment_and_who_wrote_it(self):
        segment = whisper.segments_of(said("Hello", "there."), "fr")[0]
        self.assertEqual(segment, {"start": 0.0, "end": 0.65, "text": "Hello there.", "lang": "fr", "keep": False,
                                   "onscreen": "", "by": "whisper"})

    def test_the_prompt_primes_the_code_words_but_not_the_start_phrase(self):
        self.assertIn("Claude, note:", whisper.prompt())
        self.assertIn("Paste point.", whisper.prompt())
        self.assertNotIn("starting the screencast", whisper.prompt())


class Transcribe(unittest.TestCase):
    def test_whisper_cli_is_given_only_the_sound_and_its_times_come_back_on_the_recording(self):
        result = {"result": {"language": "en"}, "transcription": [{"tokens": [
            token(" Cut", 100, 400, dtw=10), token(" that.", 400, 800, dtw=40),
            token(" Back", 2850, 3100, dtw=285), token(" here.", 3100, 3400, dtw=310)]}]}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(whisper, "extract", return_value=array.array("h", bytes(20 * whisper.RATE * 2))), \
                mock.patch.object(whisper, "run_cli", return_value=result) as cli, redirect_stdout(io.StringIO()):
            segments = whisper.transcribe(Path("rec.mkv"), 0.0, 20.0, [[5.25, 7.0], [15.25, 17.0]], Path(tmp))
            self.assertTrue((Path(tmp) / "02-whisper-raw-0000.json").exists())  # kept for diagnosis
            self.assertFalse(list(Path(tmp).glob("*.wav")))
        self.assertEqual(texts(segments), ["Cut that.", "Back here."])
        # the spans heard: 5.0-7.25 and 15.0-17.25, the second 2.75 s into the joined sound (after the gap)
        self.assertEqual(segments[0]["start"], 5.1)
        self.assertEqual(segments[1]["start"], 15.1)
        self.assertEqual(cli.call_args.args[2], whisper.prompt())

    def test_run_cli_reads_the_full_json_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "a.wav"
            wav.write_bytes(b"")

            def fake(cmd, **kw):
                self.assertIn("-ojf", cmd)
                self.assertEqual(cmd[cmd.index("--dtw") + 1], "small")
                Path(cmd[cmd.index("-of") + 1] + ".json").write_bytes(b'{"transcription": [], "result": {"language": "fr"}}')
            with mock.patch.dict(os.environ, {"SPARK_WHISPER": str(wav), "SPARK_MODELS": tmp}), \
                    mock.patch.object(whisper.subprocess, "run", side_effect=fake):
                self.assertEqual(whisper.run_cli(wav, "small")["result"]["language"], "fr")
            self.assertFalse((Path(tmp) / "a.json").exists())


class Setup(unittest.TestCase):
    def test_the_binary_from_the_environment_then_the_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli = Path(tmp) / "whisper-cli"
            cli.write_text("")
            with mock.patch.dict(os.environ, {"SPARK_WHISPER": str(cli)}):
                self.assertEqual(whisper.binary(), str(cli))
            with mock.patch.dict(os.environ, {"SPARK_WHISPER": ""}), \
                    mock.patch.object(whisper.shutil, "which", return_value=str(cli)):
                self.assertEqual(whisper.binary(), str(cli))
            with mock.patch.dict(os.environ, {"SPARK_WHISPER": ""}), \
                    mock.patch.object(whisper.shutil, "which", return_value=None), self.assertRaises(SystemExit):
                whisper.binary()

    def download(self, body: bytes, sha: str):
        out = io.StringIO()
        tmp = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"SPARK_MODELS": tmp}), \
                mock.patch.dict(whisper.MODELS, {"tiny": (len(body), sha)}), \
                mock.patch.object(whisper.urllib.request, "urlopen", return_value=io.BytesIO(body)), \
                redirect_stdout(out):
            try:
                got = whisper.ensure_model("tiny")
            except SystemExit as exc:
                got = exc
            again = whisper.ensure_model("tiny") if not isinstance(got, SystemExit) else None
        return got, again, out.getvalue(), Path(tmp)

    def test_the_model_is_downloaded_once_checked_and_reported_part_by_part(self):
        body = os.urandom(5 << 20)
        got, again, said_, folder = self.download(body, hashlib.sha256(body).hexdigest())
        self.assertEqual((got, again), (True, False))
        self.assertEqual((folder / "ggml-tiny.bin").read_bytes(), body)
        lines = said_.splitlines()
        self.assertTrue(lines[0].startswith("[model] downloading Whisper tiny"))
        parts = [api.PART.match(x) for x in lines if api.PART.match(x)]
        self.assertGreaterEqual(len(parts), 5)
        self.assertTrue(all(m.group(2) == str(whisper.DOWNLOAD_PARTS) for m in parts))
        self.assertFalse(any(api.OUTPUT.match(x) for x in lines))  # the model is not one of the job's outputs

    def test_a_model_that_downloads_wrong_is_refused_and_not_kept(self):
        got, _, _, folder = self.download(b"not a model", "0" * 64)
        self.assertIsInstance(got, SystemExit)
        self.assertEqual(list(folder.iterdir()), [])

    def test_the_models_live_in_the_work_folder_unless_told_otherwise(self):
        with mock.patch.dict(os.environ, {"SPARK_MODELS": ""}):
            self.assertEqual(whisper.models_dir(), gemini.WORK / "_models")
        self.assertFalse(api.is_name("_models"))  # not listed as a project


class Choosing(unittest.TestCase):
    """stage_transcribe: who transcribes, every segment saying which."""

    def run_stage(self, transcriber, gemini_answers, key=True):
        calls = []

        def gemini_span(video, d, a, b, *rest):
            calls.append(("gemini", a))
            answer = gemini_answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return [{"start": a, "end": a + 1, "text": "Gemini heard this.", "lang": "en", "keep": False, "onscreen": ""}]

        def whisper_span(video, a, b, sounds, d, model):
            calls.append(("whisper", a))
            return [{"start": a, "end": a + 1, "text": "Whisper heard this.", "lang": "en", "keep": False,
                     "onscreen": "", "by": "whisper"}]
        tmp = Path(tempfile.mkdtemp())
        out = io.StringIO()
        with mock.patch.object(ingest, "probe_duration", return_value=900.0), \
                mock.patch.object(ingest, "loudness_profile", return_value=[]), \
                mock.patch.object(ingest, "window_bounds", return_value=[0.0, 300.0, 600.0, 900.0]), \
                mock.patch.object(ingest, "transcribe_span", side_effect=gemini_span), \
                mock.patch.object(gemini, "has_key", return_value=key), \
                mock.patch.object(whisper, "binary", return_value="whisper-cli"), \
                mock.patch.object(whisper, "ensure_model", return_value=False), \
                mock.patch.object(whisper, "transcribe", side_effect=whisper_span), redirect_stdout(out):
            segments = ingest.stage_transcribe(Path("rec.mkv"), tmp, 0.0, "gemini-3.1-pro-preview", 0.0,
                                               transcriber=transcriber, sounds=[[0, 900]])
        return calls, segments, out.getvalue(), tmp

    def test_auto_is_gemini_when_it_answers(self):
        calls, segments, _, _ = self.run_stage("auto", [None, None, None])
        self.assertEqual([c[0] for c in calls], ["gemini"] * 3)
        self.assertEqual({s["by"] for s in segments}, {"gemini"})

    def test_auto_without_a_key_is_whisper(self):
        calls, segments, said_, _ = self.run_stage("auto", [], key=False)
        self.assertEqual([c[0] for c in calls], ["whisper"] * 3)
        self.assertIn("no Gemini key", said_)

    def test_auto_goes_on_with_whisper_from_the_window_gemini_cannot_be_reached_for(self):
        calls, segments, said_, d = self.run_stage("auto", [None, OSError("Network is unreachable")])
        self.assertEqual(calls, [("gemini", 0.0), ("gemini", 300.0), ("whisper", 300.0), ("whisper", 600.0)])
        self.assertEqual([s["by"] for s in segments], ["gemini", "whisper", "whisper"])
        self.assertEqual([s["id"] for s in segments], [0, 1, 2])
        self.assertIn("Gemini can't be reached (Network is unreachable)", said_)
        summary = api.summary(d)
        self.assertEqual((summary["segments"], summary["transcriber"]), (3, "gemini+whisper"))

    def test_out_of_credit_falls_back_too(self):
        calls, _, _, _ = self.run_stage("auto", [gemini.OutOfCredit("402")])
        self.assertEqual(calls[0][0], "gemini")
        self.assertEqual({c[0] for c in calls[1:]}, {"whisper"})

    def test_asked_for_gemini_it_does_not_fall_back(self):
        with self.assertRaises(OSError):
            self.run_stage("gemini", [OSError("Network is unreachable")])

    def test_asked_for_whisper_gemini_is_never_called(self):
        calls, segments, said_, d = self.run_stage("whisper", [])
        self.assertEqual({c[0] for c in calls}, {"whisper"})
        self.assertIn("with whisper.cpp small, on this Mac", said_)
        self.assertEqual(api.summary(d)["transcriber"], "whisper")

    def test_a_transcript_from_before_says_gemini(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "02-transcript.json").write_text(json.dumps([{"start": 0, "end": 1, "text": "Hi."}]))
            self.assertEqual(api.summary(Path(tmp))["transcriber"], "gemini")

    def test_an_unknown_transcriber_is_refused(self):
        with self.assertRaises(SystemExit):
            ingest.transcriber_for("groq")


if __name__ == "__main__":
    unittest.main()
