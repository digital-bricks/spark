"""Code words: the spoken shortcuts in CODEWORDS.md, found in a transcript.

CODEWORDS.md is the list the creator reads; VOCABULARY here is what the engine
matches. tests/test_codewords.py fails when a phrase is in one and not the
other, so a row is added to the doc before a behaviour is added here.

Matching is loose on purpose: a transcript writes "OK, starting the screen cast
now" as readily as the phrase on the page. Words are lowercased and stripped of
punctuation, then compared with difflib over a window the phrase's length.
"""

import difflib
import re
from pathlib import Path

DOC = Path(__file__).resolve().parent / "CODEWORDS.md"  # engine/CODEWORDS.md
MATCH = 0.80     # a segment that is little but the phrase counts this close
EMBEDDED = 0.93  # inside a longer sentence it must be closer: "it's on the record anyway" is not "off the record"

# key -> the phrase as written in CODEWORDS.md. A phrase with "…" takes what is
# said after it as its payload (the note, the options).
VOCABULARY = {
    "start": "Ok, starting the screencast now please.",
    "note": "Claude, note: …",
    "off_record": "Off the record.",
    "on_record": "Back on the record.",
    "trap": "This is the bit people get wrong.",
    "ask_here": "Ask them here.",
    "paste_point": "Paste point.",
    "choice": "A choice: … or …",
    "new_conversation": "New conversation from here.",
    "cut_that": "Cut that.",
    "say_again": "Say that again.",
    "slow_down": "Slow down here.",
    "ninety_seconds": "That's the ninety-second version.",
    "dub_this": "Dub this one.",
    "keep_voice": "Keep my voice.",
    "presentation": "Claude, presentation mode.",
    "screen": "Claude, back to the screen.",
    "end_presentation": "Claude, end presentation mode.",
}


def words(text: str) -> list[str]:
    return re.sub(r"[^\w\s']", " ", text.lower().replace("…", " ")).split()


def lead(phrase: str) -> list[str]:
    """The words a phrase is recognised by: everything before its first "…"."""
    return words(phrase.split("…")[0])


def doc_phrases(doc: Path = DOC) -> list[str]:
    """Every bold quoted phrase in the doc's table, in order."""
    return re.findall(r'\*\*"([^"]+)"\*\*', doc.read_text())


def find(phrase_words: list[str], said: list[str], threshold: float = MATCH) -> tuple[int, int] | None:
    hit = best_window(phrase_words, said)
    return hit[:2] if hit and hit[2] >= threshold else None


def best_window(phrase_words: list[str], said: list[str]) -> tuple[int, int, float] | None:
    """Where in `said` the phrase is most likely spoken: a word range and its score.

    Windows one word shorter and longer than the phrase are tried too, since a
    transcript drops "please" or splits "screencast" in two."""
    target = " ".join(phrase_words)
    score = lambda a, b: difflib.SequenceMatcher(None, target, " ".join(said[a:b])).ratio()  # noqa: E731
    n = len(phrase_words)
    best, where = 0.0, None
    for size in (n - 1, n, n + 1):
        if size < 1:
            continue
        for i in range(0, max(len(said) - size, 0) + 1):
            if score(i, i + size) > best:
                best, where = score(i, i + size), (i, i + size)
    if where is None:
        return None
    # A window one word too long still matches; trim it, or the start phrase's
    # cut lands after the screencast's first word.
    a, b = where
    while b - a > 1 and score(a, b - 1) >= score(a, b):
        b -= 1
    while b - a > 1 and score(a + 1, b) >= score(a, b):
        a += 1
    return a, b, score(a, b)


def spot(text: str) -> dict | None:
    """The code word said in one segment, if any: its key, where it sits in the
    segment's words, and its payload. The transcription prompt asks for every
    code word in a segment of its own, so `rest` is normally empty; when it is
    not, the clip boundary is the segment's, and the caller flags it."""
    said = words(text)
    best = None
    for key, phrase in VOCABULARY.items():
        if key == "start":
            continue
        hit = best_window(lead(phrase), said)
        if not hit:
            continue
        a, b, score = hit
        # A phrase that takes a payload is recognised by two or three words, too few
        # for a loose match: "and Claude does it" scored 0.82 against "Claude, note".
        templated = "…" in phrase
        alone = a <= 1 and not templated and len(said) - b <= 1
        if score >= (MATCH if alone else EMBEDDED) and (best is None or score > best[3]):
            best = (key, a, b, score)
    if best is None:
        return None
    key, a, b, _ = best
    found = {"code": key, "before": said[:a]}
    if "…" in VOCABULARY[key]:
        found["payload"] = payload(key, text, said[b:])
        found["rest"] = []
    else:
        found["rest"] = said[b:]
    return found


def payload(key: str, text: str, after: list[str]):
    if key == "choice":
        # "a choice: puppy or kitten" / "a choice: puppy, kitten or hamster"
        tail = re.split(r"(?i)\bchoice\b\W*", text, maxsplit=1)[-1]
        options = [o.strip(" .,!?:;") for o in re.split(r",|\bor\b", tail, flags=re.I)]
        return [o for o in options if o]
    if key == "note":
        tail = re.split(r"(?i)\bnote\b\W*", text, maxsplit=1)[-1]
        return tail.strip() or " ".join(after)
    return " ".join(after)
