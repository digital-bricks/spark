import unittest

from engine import codewords
from engine.ingest import apply_codewords, start_phrase_end


class TheDocAndTheCodeAgree(unittest.TestCase):
    def test_every_phrase_in_the_doc_is_matched(self):
        known = set(codewords.VOCABULARY.values())
        missing = [p for p in codewords.doc_phrases() if p not in known]
        self.assertEqual(missing, [], "add these to VOCABULARY, or fix the doc")

    def test_every_matched_phrase_is_in_the_doc(self):
        doc = set(codewords.doc_phrases())
        extra = [p for p in codewords.VOCABULARY.values() if p not in doc]
        self.assertEqual(extra, [], "add a row to CODEWORDS.md before the behaviour")


class Spotting(unittest.TestCase):
    def test_loose_spellings(self):
        self.assertEqual(codewords.spot("Off the record.")["code"], "off_record")
        self.assertEqual(codewords.spot("OK so, back on the record")["code"], "on_record")
        self.assertEqual(codewords.spot("ask them here")["code"], "ask_here")
        self.assertEqual(codewords.spot("This is the bit that people get wrong")["code"], "trap")

    def test_ordinary_sentences_are_not_code_words(self):
        for text in ["Open the Projects page and press Scheduled tasks.",
                     "I record every session, it's on the record anyway",
                     "Let me paste this into the big box.",
                     "You can say that in French too.",
                     # 001-anna-en, 02:08
                     "And Claude does it straight away, and picks its own tools and writes 50 files nobody planned."]:
            self.assertIsNone(codewords.spot(text), text)

    def test_payloads(self):
        self.assertEqual(codewords.spot("A choice: puppy or kitten.")["payload"], ["puppy", "kitten"])
        self.assertEqual(codewords.spot("a choice, Monday brief, Friday wrap or a reading list")["payload"],
                         ["Monday brief", "Friday wrap", "a reading list"])
        self.assertEqual(codewords.spot("Claude, note: she's on Windows, show the Windows menu")["payload"],
                         "she's on Windows, show the Windows menu")

    def test_words_left_over_are_reported(self):
        found = codewords.spot("Ask them here. So what did you get?")
        self.assertEqual(found["rest"], ["so", "what", "did", "you", "get"])


def seg(i, text, start=None):
    start = i * 5.0 if start is None else start
    return {"id": i, "start": start, "end": start + 4.0, "text": text, "lang": "en", "onscreen": "", "keep": False}


class Applying(unittest.TestCase):
    def test_off_the_record_cuts_until_back_on(self):
        out = apply_codewords([seg(0, "Here's the page."), seg(1, "Off the record."),
                               seg(2, "My cat is ill this week."), seg(3, "Back on the record."),
                               seg(4, "Press Create.")])
        self.assertEqual([s["role"] for s in out["segments"]], ["learner", "code", "cut", "code", "learner"])

    def test_off_the_record_never_closed_cuts_to_the_end(self):
        out = apply_codewords([seg(0, "Off the record."), seg(1, "Private.")])
        self.assertEqual(out["segments"][1]["role"], "cut")
        self.assertTrue(any("never closed" in f for f in out["flags"]))

    def test_cut_that_and_say_that_again_drop_the_take_before(self):
        out = apply_codewords([seg(0, "Press the thing."), seg(1, "Cut that."), seg(2, "Press Scheduled tasks."),
                               seg(3, "It sends itsef."), seg(4, "Say that again."), seg(5, "It sends itself.")])
        self.assertEqual([s["role"] for s in out["segments"]],
                         ["cut", "code", "learner", "cut", "code", "learner"])

    def test_notes_and_markers(self):
        out = apply_codewords([seg(0, "Claude, note: go slower with her."), seg(1, "A choice: puppy or kitten."),
                               seg(2, "Ask them here."), seg(3, "What did you see?")])
        self.assertEqual(out["notes"], [{"at": 0.0, "text": "go slower with her."}])
        self.assertEqual([m["code"] for m in out["markers"]], ["choice", "ask_here"])
        self.assertEqual(out["markers"][0]["payload"], ["puppy", "kitten"])

    def test_a_code_word_inside_a_longer_segment_is_flagged(self):
        out = apply_codewords([seg(0, "Ask them here. So what did you get?")])
        self.assertEqual(out["segments"][0]["role"], "code")
        self.assertTrue(any("segment of its own" in f for f in out["flags"]))


class TheStartPhrase(unittest.TestCase):
    def words(self, text, t0=0.0, step=0.4):
        return [{"word": " " + w, "start": t0 + i * step, "end": t0 + i * step + 0.3}
                for i, w in enumerate(text.split())]

    def test_found_and_cut_after_its_last_word(self):
        w = self.words("so Sam is stuck on the scheduled tasks thing okay starting the screen cast now please right")
        end = start_phrase_end(w)
        self.assertAlmostEqual(end, w[-2]["end"], places=2)  # "please"

    def test_not_found(self):
        self.assertIsNone(start_phrase_end(self.words("here is the preamble and nothing else")))


if __name__ == "__main__":
    unittest.main()
