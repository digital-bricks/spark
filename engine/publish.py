"""publish: what goes up to YouTube beside the video: captions, the title, description, tags and chapters, and the
export of it all to a folder.

Both are in the final video's time, the cut list's pieces played one after the other, and both are written
from the cut list as it stands: after the cut changes, write them again (metadata.json keeps a print of the
cut it was written for, and says when that is stale).

  <slug>.<lang>.srt   captions: the words the viewer hears, retimed to the cut; named as players
  <slug>.<lang>.vtt   look for them beside <slug>.mp4, and either one uploads to YouTube
  metadata.json       title, description, tags, chapters, checked against YouTube's rules
  description.txt     the description with the chapters written in, to paste into YouTube as it is

and export copies what is uploaded into a folder of the creator's (~/Movies/Spark/<slug>, or <slug> in the
folder chosen in the settings, unless told), saying what it copied in export.json; clean then deletes the
project's video, sound and pictures, the JSON and text kept, once every file exported is still in that folder as it
was copied.

Chapters are found in the transcript, in the recording's time; each is given either `at` (seconds of the final
video: get_transcript's `out`) or `source` (seconds of the recording), which is mapped here, so the AI never
does the arithmetic.

The final video is the cut list's teaser (extras.py), when it has one, then its pieces: the teaser's words
are captioned where they are heard, and everything after it starts that much later. A chapter given in the
recording's time lands on the pieces, never on the teaser that plays the same moment first.
"""

import hashlib
import json
import math
import re
import shutil
import time
from collections import Counter
from pathlib import Path

from .ingest import write
from .settings import export_root

# Captions. The ceilings are the usual ones for subtitles in Latin scripts (Netflix's and the BBC's guides):
# two lines of 42 characters, read at 20 characters a second at most, on screen 1 to 7 seconds.
MAX_LINE = 42
MAX_LINES = 2
MAX_CPS = 20.0
MIN_CUE = 1.0
MAX_CUE = 7.0
PAUSE = 1.0           # a silence this long ends a caption, so none stays up over nothing said
SAME = 1e-3           # pieces this close in the recording play on without a cut (a punch-in only zooms)

# YouTube's rules, as its own pages give them (read 2026-10-24). Data API, videos: the title "a maximum length
# of 100 characters", the description "5000 bytes" (bytes: an accented French description reaches it before
# 5000 characters), neither with < or >; tags 500 characters in all, the commas between them counted, and a tag
# with a space counted with the quotes it is wrapped in. Help, "Video chapters": the first at 00:00, at least
# three, in ascending order, each 10 seconds or more.
MAX_TITLE = 100
MAX_DESCRIPTION = 5000
MAX_TAGS = 500
MIN_CHAPTERS = 3
MIN_CHAPTER = 10
CHAPTER_SNAP = 5.0    # seconds a chapter given in the recording's time may move on to reach a moment the cut keeps
PLACE = "{chapters}"  # where the chapters go in the description; at the end without it
# A Short's text: the same title, description and tags, without chapters. YouTube Help, "Use hashtags": a
# video with more than 60 has them all ignored.
MAX_HASHTAGS = 60
HASHTAG = re.compile(r"(?<![\w&#])#\w+")
SHORT_NAME = re.compile(r"short-[\w.-]+\.mp4")
EXPORTED = "export.json"
KEPT = (".json", ".txt", ".srt", ".vtt", ".md")  # what clean keeps: small, and what a project is made again from
STAMP_LINE = re.compile(r"^\s*\(?\d{1,2}:\d{2}\b")


class Invalid(ValueError):
    pass


# --------------------------------------------------------------------------
# the final video's time
# --------------------------------------------------------------------------

def length(p: dict) -> float:
    """A piece's seconds in the final video: a piece at speed 2 (cut.py's speed operation) lasts half as long."""
    return (p["end"] - p["start"]) / p.get("speed", 1.0)


def final_length(pieces: list[dict]) -> float:
    return sum(length(p) for p in pieces)


def teaser_pieces(edit: dict) -> list[dict]:
    """The cut list's teaser as pieces, at their speed, played before the rest (extras.check_teaser keeps it)."""
    teaser = edit.get("teaser") or {}
    return [{"start": r["start"], "end": r["end"], "speed": r.get("speed", 1.0), "source": teaser.get("source", "screen"),
             "zoom": 1.0} for r in teaser.get("ranges", [])]


def teaser_length(edit: dict) -> float:
    return final_length(teaser_pieces(edit))


def timeline(edit: dict) -> list[dict]:
    """Everything the final video plays, in order: the teaser, then the pieces."""
    return teaser_pieces(edit) + edit["pieces"]


def fingerprint(pieces: list[dict]) -> str:
    """What the times depend on: the stretches and their speed, not the zoom or the picture."""
    times = [[p["start"], p["end"], p.get("speed", 1.0)] for p in pieces]
    return hashlib.sha256(json.dumps(times).encode()).hexdigest()[:16]


def kept_from(pieces: list[dict], t: float) -> tuple[float, float] | None:
    """Where the first moment the cut keeps at or after `t` (the recording's time) lands in the final video, and
    how far on from `t` that moment is; None when nothing after it is kept. Inside a piece, as cut.out_time."""
    best = None
    at = 0.0
    for p in pieces:
        if p["end"] > t:
            moment = max(t, p["start"])
            if best is None or moment < best[0]:
                best = (moment, at + (moment - p["start"]) / p.get("speed", 1.0))
        at += length(p)
    return None if best is None else (best[1], best[0] - t)


# --------------------------------------------------------------------------
# captions
# --------------------------------------------------------------------------

def segments(d: Path) -> list[dict]:
    """The transcript with its roles, from the same file cut.transcript reads."""
    codes = next((d / n for n in ("03-codewords.json", "03-ingest.json") if (d / n).exists()), None)
    if codes:
        return json.loads(codes.read_text())["segments"]
    if (d / "02-transcript.json").exists():
        return json.loads((d / "02-transcript.json").read_text())
    raise FileNotFoundError("no transcript yet")


def words(s: dict) -> list[dict]:
    """A segment's words with their times: Whisper's own when the segment has them, else its time shared out by
    length. Gemini gives a segment's times, not its words' (yt.py: the times come from the sound), and a word's
    length is the best guess at how long it takes to say."""
    if s.get("words"):
        return [{"text": w["word"].strip(), "start": w["start"], "end": w["end"]} for w in s["words"]
                if w["word"].strip()]
    said = s["text"].split()
    weight = sum(len(w) + 1 for w in said)
    out, t = [], s["start"]
    for w in said:
        step = (s["end"] - s["start"]) * (len(w) + 1) / weight
        out.append({"text": w, "start": t, "end": t + step})
        t += step
    return out


def kept_words(found: list[dict], pieces: list[dict]) -> list[dict]:
    """The words the viewer hears, in the final video's order and time: piece by piece, each word whose middle
    is in the piece, so a segment cut through the middle loses the words on the cut side and a stretch played
    twice (a cold open) is captioned twice. Code words and cut segments are left out whatever the cut keeps of
    them. `run` changes at every cut, where a caption must end."""
    heard = [w for s in found if s.get("role", "learner") == "learner" for w in words(s)]
    out, at, run = [], 0.0, 0
    for i, p in enumerate(pieces):
        if i and abs(p["start"] - pieces[i - 1]["end"]) > SAME:
            run += 1
        speed = p.get("speed", 1.0)
        for w in heard:
            if p["start"] <= (w["start"] + w["end"]) / 2 < p["end"]:
                out.append({"text": w["text"], "run": run,
                            "start": at + (max(w["start"], p["start"]) - p["start"]) / speed,
                            "end": at + (min(w["end"], p["end"]) - p["start"]) / speed})
        at += length(p)
    return out


def lines(text: str) -> list[str] | None:
    """A caption's text on one line, or two as even as they come, broken after punctuation when that costs
    little; None when it doesn't fit in two. A single word longer than a line is let through."""
    if len(text) <= MAX_LINE or " " not in text:
        return [text]
    best = None
    for i, c in enumerate(text):
        if c != " ":
            continue
        a, b = text[:i], text[i + 1:]
        if len(a) > MAX_LINE or len(b) > MAX_LINE:
            continue
        score = max(len(a), len(b)) - (6 if a[-1] in ",.;:?!" else 0)
        if best is None or score < best[0]:
            best = (score, [a, b])
    return best[1] if best else None


def cues(heard: list[dict], total: float) -> list[dict]:
    """The words grouped into captions: ended by a cut, a pause, a full two lines, seven seconds, or the end of
    a sentence; then each kept up long enough to be read, without running into the next."""
    text = lambda g: " ".join(w["text"] for w in g)
    fits = lambda g: g[-1]["end"] - g[0]["start"] <= MAX_CUE and lines(text(g)) is not None
    groups, cur = [], []
    for w in heard:
        if cur and (w["run"] != cur[-1]["run"] or w["start"] - cur[-1]["end"] >= PAUSE):
            groups.append(cur)
            cur = []
        elif cur and not fits(cur + [w]):
            # Full: end it at its last comma when that leaves it half full or more, not mid-clause.
            j = max((j for j, x in enumerate(cur[:-1]) if x["text"][-1] in ",;:"), default=None)
            if j is not None and len(text(cur[:j + 1])) >= MAX_LINE // 2:
                groups.append(cur[:j + 1])
                cur = cur[j + 1:]
            if not fits(cur + [w]):
                groups.append(cur)
                cur = []
        cur.append(w)
        said = text(cur)
        if (re.search(r"[.?!…][\"'”»)]*$", said) and len(said) >= MAX_LINE // 2) \
                or (said[-1] in ",;:" and len(said) > MAX_LINE):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    # A word or two left on its own (a sentence's tail, the last words before a cut) goes with the caption
    # before it when they fit together, rather than flashing up for a fraction of a second.
    merged = []
    for g in groups:
        if merged and g[-1]["end"] - g[0]["start"] < MIN_CUE and g[0]["run"] == merged[-1][-1]["run"] \
                and g[0]["start"] - merged[-1][-1]["end"] < PAUSE and fits(merged[-1] + g):
            merged[-1] = merged[-1] + g
        else:
            merged.append(g)
    groups = merged
    out = []
    for i, g in enumerate(groups):
        said = text(g)
        start = g[0]["start"]
        until = groups[i + 1][0]["start"] if i + 1 < len(groups) else total
        end = min(max(g[-1]["end"], start + max(MIN_CUE, len(said) / MAX_CPS)), until, start + MAX_CUE)
        if end - start >= 0.04:  # a word clipped by a cut to a frame or less: nothing to read
            out.append({"start": round(start, 3), "end": round(end, 3), "lines": lines(said)})
    return out


def stamp(t: float, comma: bool) -> str:
    ms = round(t * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{',' if comma else '.'}{ms:03d}"


def srt(found: list[dict]) -> str:
    return "".join(f"{i}\n{stamp(c['start'], True)} --> {stamp(c['end'], True)}\n" + "\n".join(c["lines"]) + "\n\n"
                   for i, c in enumerate(found, 1))


def vtt(found: list[dict], lang: str) -> str:
    # The header lines are what YouTube's own .vtt files carry; a WebVTT parser ignores what follows WEBVTT.
    escape = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"WEBVTT\nKind: captions\nLanguage: {lang}\n\n" + "".join(
        f"{stamp(c['start'], False)} --> {stamp(c['end'], False)}\n" + "\n".join(map(escape, c["lines"])) + "\n\n"
        for c in found)


def put(path: Path, text: str) -> None:
    part = path.with_name(path.name + ".part")  # as ingest.write: never half a file
    part.write_text(text, encoding="utf-8")
    part.replace(path)


def export_captions(d: Path, edit: dict, lang: str | None = None) -> dict:
    """The captions written as SRT and VTT; their paths, how many, and the first few to look at."""
    found = segments(d)
    spoken = Counter(s["lang"] for s in found if s.get("role", "learner") == "learner" and s.get("lang"))
    language = spoken.most_common(1)[0][0] if spoken else None
    if lang is not None and not re.fullmatch(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})?", lang):
        raise Invalid(f"lang {lang!r} is not a language code (en, fr, pt-BR)")
    if lang and language and lang.split("-")[0] != language:
        raise Invalid(f"the recording is in {language!r}: captions in another language come with translation")
    lang = lang or language
    if not lang:
        raise Invalid("the transcript doesn't say its language: give lang")
    pieces = timeline(edit)
    total = final_length(pieces)
    written = cues(kept_words(found, pieces), total)
    if not written:
        raise Invalid("the cut keeps none of the words the viewer hears")
    paths = [d / f"{d.name}.{lang}.srt", d / f"{d.name}.{lang}.vtt"]
    put(paths[0], srt(written))
    put(paths[1], vtt(written, lang))
    clock = lambda t: f"{int(t) // 60}:{t % 60:04.1f}"
    return {"lang": lang, "captions": len(written), "length": round(total, 1), "files": [str(p) for p in paths],
            "first": [f"{clock(c['start'])}–{clock(c['end'])} {' / '.join(c['lines'])}" for c in written[:3]]}


# --------------------------------------------------------------------------
# title, description, tags, chapters
# --------------------------------------------------------------------------

def chapter_stamp(seconds: int, hours: bool) -> str:
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if hours else f"{m}:{s:02d}"


def one_line(name: str, value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise Invalid(f"{name} must be some text")
    if "\n" in value or "\r" in value:
        raise Invalid(f"{name} must be one line")
    return value.strip()


def no_brackets(name: str, value: str) -> None:
    if "<" in value or ">" in value:
        raise Invalid(f"{name} can't have < or >: YouTube refuses them")


def chapter_times(chapters, pieces: list[dict], lead: float = 0.0) -> list[dict]:
    """Each chapter with its start in the final video, in whole seconds as the description writes it. `lead`: the
    seconds played before the pieces (the teaser)."""
    if not isinstance(chapters, list):
        raise Invalid("chapters must be a list of {title, at} or {title, source}")
    out = []
    for k, c in enumerate(chapters, 1):
        if not isinstance(c, dict):
            raise Invalid(f"chapter {k} must be {{title, at}} or {{title, source}}")
        title = one_line(f"chapter {k}'s title", c.get("title"))
        no_brackets(f"chapter {k}'s title", title)
        given = [key for key in ("at", "source") if c.get(key) is not None]
        if len(given) != 1:
            raise Invalid(f'chapter {k} ("{title}") needs at (seconds of the final video) or source '
                          f"(seconds of the recording), one of them")
        t = c[given[0]]
        if type(t) not in (int, float) or not math.isfinite(t) or t < 0:
            raise Invalid(f'chapter {k} ("{title}"): {given[0]} must be a number of seconds, 0 or more')
        row = {"title": title}
        if given[0] == "source":
            found = kept_from(pieces, t)
            if found is None or found[1] > CHAPTER_SNAP:
                raise Invalid(f'chapter {k} ("{title}"): {t:g} s of the recording is cut, and so is what follows '
                              f"it; take a moment the cut keeps (a line's time in the video, as the transcript gives it)")
            t, row["source"] = lead + found[0], c["source"]
        row["at"] = math.floor(t + 1e-6)
        out.append(row)
    return out


def check_chapters(chapters: list[dict], total: float) -> None:
    if not chapters:
        return  # a video without chapters is allowed; one with one or two is not
    hours = total >= 3600
    name = lambda k: f'chapter {k + 1} ("{chapters[k]["title"]}") at {chapter_stamp(chapters[k]["at"], hours)}'
    if len(chapters) < MIN_CHAPTERS:
        raise Invalid(f"{len(chapters)} chapters: YouTube needs {MIN_CHAPTERS} or more (or none)")
    if chapters[0]["at"] != 0:
        raise Invalid(f"{name(0)}: the first chapter starts at 0:00")
    for k, c in enumerate(chapters):
        if c["at"] >= total:
            raise Invalid(f"{name(k)} is past the end of the video ({chapter_stamp(math.floor(total), hours)})")
        if k and c["at"] <= chapters[k - 1]["at"]:
            raise Invalid(f"{name(k)} comes before or with the one before it: chapters go in order")
    for k, c in enumerate(chapters):
        until = chapters[k + 1]["at"] if k + 1 < len(chapters) else total
        if until - c["at"] < MIN_CHAPTER:
            raise Invalid(f"{name(k)} is {until - c['at']:.0f} s long: each chapter is {MIN_CHAPTER} s or more")


def tags_length(tags: list[str]) -> int:
    return sum(len(t) + (2 if " " in t else 0) for t in tags) + max(len(tags) - 1, 0)


def check_title(title) -> str:
    title = one_line("the title", title)
    no_brackets("the title", title)
    if len(title) > MAX_TITLE:
        raise Invalid(f"the title is {len(title)} characters: YouTube takes {MAX_TITLE}")
    return title


def check_tags(tags) -> list[str]:
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        raise Invalid("tags must be a list of words or phrases")
    tags = [t.strip() for t in tags if t.strip()]
    for t in tags:
        if "," in t:
            raise Invalid(f"the tag {t!r} has a comma: YouTube would read it as two tags")
        no_brackets(f"the tag {t!r}", t)
    if tags_length(tags) > MAX_TAGS:
        raise Invalid(f"the tags come to {tags_length(tags)} characters as YouTube counts them (the commas "
                      f"between them, and quotes round any with a space): it takes {MAX_TAGS}")
    return tags


def check_metadata(title, description, tags, chapters, pieces: list[dict], lead: list[dict] = ()) -> dict:
    """Everything YouTube would refuse, refused here first, with the reason; else what to save. `lead`: the pieces
    played before `pieces` (the teaser's)."""
    title = check_title(title)
    if not isinstance(description, str):
        raise Invalid("description must be text")
    tags = check_tags(tags)
    total = final_length(list(lead) + pieces)
    times = chapter_times(chapters, pieces, final_length(list(lead)))
    check_chapters(times, total)
    for line in description.splitlines():
        if STAMP_LINE.match(line):
            raise Invalid(f"the description has a timestamp of its own ({line.strip()!r}): give it as a chapter, "
                          f"and put {PLACE} where the chapters go")
    hours = total >= 3600
    listed = "\n".join(f"{chapter_stamp(c['at'], hours)} {c['title']}" for c in times)
    body = description.strip()
    if listed:
        body = body.replace(PLACE, listed) if PLACE in body else f"{body}\n\n{listed}".strip()
    else:
        body = re.sub(r"\n{3,}", "\n\n", body.replace(PLACE, "")).strip()
    no_brackets("the description", body)
    if len(body.encode()) > MAX_DESCRIPTION:
        raise Invalid(f"the description is {len(body.encode())} bytes with the chapters written in: YouTube takes "
                      f"{MAX_DESCRIPTION} (an accented letter is two)")
    return {"title": title, "description": description.strip(), "tags": tags, "chapters": times,
            "length": round(total, 1), "cut": fingerprint(list(lead) + pieces), "written": body}


def write_metadata(d: Path, edit: dict, title, description, tags, chapters) -> dict:
    """Checked and saved; the chapters as written, and the files."""
    found = check_metadata(title, description, tags, chapters, edit["pieces"], teaser_pieces(edit))
    body = found.pop("written")
    write(d / "metadata.json", found)
    put(d / "description.txt", body + "\n")
    hours = found["length"] >= 3600
    return {"title": found["title"], "tags": found["tags"], "length": found["length"],
            "chapters": [f"{chapter_stamp(c['at'], hours)} {c['title']}" for c in found["chapters"]],
            "description_bytes": len(body.encode()),
            "files": [str(d / "metadata.json"), str(d / "description.txt")]}


def read_metadata(d: Path, edit: dict | None) -> dict:
    """What was saved, and whether the cut has changed since (the chapters would then point at the wrong times)."""
    path = d / "metadata.json"
    if not path.exists():
        raise FileNotFoundError("no metadata yet")
    found = json.loads(path.read_text())
    stale = edit is not None and found.get("cut") != fingerprint(timeline(edit))
    return {**found, "stale": stale}


# --------------------------------------------------------------------------
# a Short's text
# --------------------------------------------------------------------------
#
# Each Short has a record beside it, <short>.json: its title, description and tags (describe_short), and the cover
# asked for (covers.py, drawn to <short>.cover.png). Export writes the text out as <short>.txt, to paste.

def shorts_of(d: Path) -> list[Path]:
    return [p for p in sorted(d.glob("short-*.mp4")) if not p.name.endswith(".part.mp4")]


def short_named(d: Path, name) -> Path:
    """A Short of the project, by its file; FileNotFoundError names the ones there are."""
    if not isinstance(name, str) or not SHORT_NAME.fullmatch(name) or name.endswith(".part.mp4"):
        raise Invalid("file must be a Short's, as it was made, e.g. short-stack-20-50.mp4")
    if not (d / name).is_file():
        raise FileNotFoundError(f"no {name} in {d.name!r}: its Shorts are "
                                f"{', '.join(p.name for p in shorts_of(d)) or 'none'}")
    return d / name


def short_record(short: Path) -> dict:
    path = short.with_suffix(".json")
    return json.loads(path.read_text()) if path.exists() else {}


def short_cover(short: Path) -> Path | None:
    """The Short's cover as drawn: a PNG, or a JPEG when the PNG would pass YouTube's 2 MB."""
    for kind in ("png", "jpg"):
        if (found := short.with_name(f"{short.stem}.cover.{kind}")).exists():
            return found
    return None


def check_short_text(title, description, tags) -> dict:
    """A Short's text, refused here when YouTube would refuse it."""
    title = check_title(title)
    if description is None:
        description = ""
    if not isinstance(description, str):
        raise Invalid("description must be text")
    description = description.strip()
    no_brackets("the description", description)
    if len(description.encode()) > MAX_DESCRIPTION:
        raise Invalid(f"the description is {len(description.encode())} bytes: YouTube takes {MAX_DESCRIPTION} "
                      f"(an accented letter is two)")
    hashtags = HASHTAG.findall(f"{title}\n{description}")
    if len(hashtags) > MAX_HASHTAGS:
        raise Invalid(f"{len(hashtags)} hashtags: YouTube ignores every one on a video with more than {MAX_HASHTAGS}")
    return {"title": title, "description": description, "tags": check_tags(tags if tags is not None else []),
            "hashtags": hashtags}


def write_short_text(short: Path, title, description, tags) -> dict:
    """Checked and saved in the Short's record, its cover kept."""
    found = check_short_text(title, description, tags)
    write(short.with_suffix(".json"), {**short_record(short), **found})
    return {"file": short.name, **found, "files": [str(short.with_suffix(".json"))]}


def read_short(short: Path) -> dict:
    """GET …/shorts: a Short, its text, the cover asked for and the one drawn."""
    found = short_record(short)
    cover = short_cover(short)
    return {"file": short.name, **{k: found.get(k) for k in ("title", "description", "tags", "hashtags")},
            "cover": found.get("cover"), "drawn": cover.name if cover else None}


def short_paste(found: dict) -> str:
    """<short>.txt: what goes into YouTube's upload form, field by field."""
    out = f"TITLE\n{found['title']}\n"
    if found.get("description"):
        out += f"\nDESCRIPTION\n{found['description']}\n"
    if found.get("tags"):
        out += f"\nTAGS\n{', '.join(found['tags'])}\n"
    return out


# --------------------------------------------------------------------------
# export (SCOPE §5's export(folder))
# --------------------------------------------------------------------------

def print_of(path: Path) -> list[int]:
    """A file as copy() compares it: its size and modification time, which copy2 keeps."""
    found = path.stat()
    return [found.st_size, int(found.st_mtime)]


def copy(source: Path, folder: Path) -> str:
    """Copied beside and renamed when whole; skipped when the copy there is already this file (its size and
    modification time, which copy2 keeps): a second export of a 2 GB final costs nothing."""
    dest = folder / source.name
    if dest.exists() and print_of(dest) == print_of(source):
        return dest.name
    part = dest.with_name(dest.name + ".part")
    shutil.copy2(source, part)
    part.replace(dest)
    return dest.name


def export(d: Path, signals: dict, edit: dict, folder: str | None = None) -> dict:
    """The finished files of a project copied into a folder of the creator's, what they upload: the final video, its
    captions (written again here from the cut as it stands), the description, the title and the tags as text to
    paste, the Shorts with their text and covers, and the covers. Refused when the final or the chapters are not of the cut as it stands. Never the work
    files, the drafts, teaser.mp4 or end-screen.mp4 (the final plays both)."""
    from .yt import whole_graph
    final, record = d / f"{d.name}.mp4", d / f"{d.name}-filter.txt"
    if not final.exists():
        raise Invalid("no final video yet: make the final first (after the creator's yes to the draft)")
    if not record.exists() or record.read_text() != whole_graph(signals, edit, False):
        raise Invalid("the cut list has changed since the final was rendered: render the final again first")
    if folder is not None:
        if not isinstance(folder, str) or not folder.strip():
            raise Invalid("folder must be a path")
        dest = Path(folder.strip()).expanduser()
        if not dest.is_absolute():
            raise Invalid(f"folder must be a full path, not {folder!r}")
    else:
        dest = export_root(d.parent) / d.name
    dest = dest.resolve()
    if dest.is_relative_to(d.parent.resolve()):
        raise Invalid("folder must be outside Spark's work folder")
    if dest.exists() and not dest.is_dir():
        raise Invalid(f"{dest} is a file, not a folder")
    notes, texts = [], {}
    if (d / "metadata.json").exists():
        found = read_metadata(d, edit)
        if found["stale"]:
            raise Invalid("the chapters were written for another cut: write the YouTube text again first")
        texts["title.txt"] = found["title"] + "\n"
        if found["tags"]:
            texts["tags.txt"] = ", ".join(found["tags"]) + "\n"  # as YouTube Studio's tags field takes them
    else:
        notes.append("no title, description or tags: write the YouTube text to have them")
    for short in shorts_of(d):
        found = short_record(short)
        if found.get("title"):
            texts[f"{short.stem}.txt"] = short_paste(found)
        else:
            notes.append(f"{short.name} has no title or description: write its text to have them")
        if short_cover(short) is None:
            notes.append(f"{short.name} has no cover: draw its cover to have one")
    captions = []
    try:
        captions = [Path(p) for p in export_captions(d, edit)["files"]]
    except FileNotFoundError:
        notes.append("no captions: the project has no transcript")
    except Invalid as exc:
        notes.append(f"no captions: {exc}")
    dest.mkdir(parents=True, exist_ok=True)
    copied = {}

    def send(source: Path) -> str:
        copied[source.name] = print_of(source)
        return copy(source, dest)

    files = [send(final)] + [send(p) for p in captions]
    if (d / "description.txt").exists():
        files.append(send(d / "description.txt"))
    for name, text in texts.items():
        put(dest / name, text)
        files.append(name)
    files += [send(p) for p in deliverables(d) if p != final]
    for lang, why in screens(d).items():
        if why:
            notes.append(f"the {lang} screen text is not copied: {why}; make it again")
    for lang, why in dubs(d).items():
        if why:
            notes.append(f"the {lang} dub is not copied: {why}; dub it again")
        else:  # its captions too; deliverables has its video and its sound
            files += [send(p) for p in (d / f"{d.name}.{lang}.srt", d / f"{d.name}.{lang}.vtt") if p.exists()]
    write(d / EXPORTED, {"folder": str(dest), "at": round(time.time()), "files": copied})
    return {"folder": str(dest), "files": files, "notes": notes}


def dubs(d: Path) -> dict[str, str | None]:
    """Each dub put on a final (dub.py: <slug>.<lang>.mp4), and why it is not of the final as it stands, or None."""
    from .dub import LANGUAGES, stale  # dub reads this
    return {lang: stale(d, lang) for lang in LANGUAGES if (d / f"{d.name}.{lang}.mp4").exists()}


def screens(d: Path) -> dict[str, str | None]:
    """Each final with its slides in another language (screen.py: <slug>.<lang>.screen.mp4), and why it is not of
    the final as it stands, or None."""
    from .screen import LANGUAGES, stale  # screen reads this
    return {lang: stale(d, lang) for lang in LANGUAGES if (d / f"{d.name}.{lang}.screen.mp4").exists()}


def deliverables(d: Path) -> list[Path]:
    """The videos, sounds and pictures export copies: the final, the dubs of it (the video, the sound alone for
    YouTube's audio tracks, the video with its captions drawn on), the Shorts and their covers, the covers."""
    final = [d / f"{d.name}.mp4"] if (d / f"{d.name}.mp4").exists() else []
    dubbed = [d / f"{d.name}.{lang}.{kind}" for lang, why in dubs(d).items() if not why
              for kind in ("mp4", "m4a", "subtitled.mp4")]
    dubbed += [d / f"{d.name}.{lang}.screen.mp4" for lang, why in screens(d).items() if not why]
    shorts = [q for p in shorts_of(d) for q in (p, short_cover(p)) if q]
    return final + [p for p in dubbed if p.exists()] + shorts + sorted([*d.glob("cover-*.png"), *d.glob("cover-*.jpg")],
                                                                       key=lambda p: p.stem)


def clean(d: Path, recording: Path | None = None) -> dict:
    """a finished project's video, sound and pictures deleted (the drafts, the final, the teaser, the Shorts,
    the sound sent to be transcribed), its JSON and text kept, so it can be opened, read and rendered again from the
    recording (`recording`, never deleted, should it be in the folder). Refused until it is exported, and while
    anything export copies is not in the export's folder as it was copied: made or changed since, or moved there."""
    try:
        sent = json.loads((d / EXPORTED).read_text())
    except FileNotFoundError:
        raise Invalid("not exported yet: export first, so the final, the Shorts and the covers are kept outside "
                      "the work folder") from None
    folder = Path(sent["folder"])
    for p in deliverables(d):
        if p.name not in sent["files"]:
            raise Invalid(f"{p.name} was made after the export: export again first")
        if print_of(p) != sent["files"][p.name]:
            raise Invalid(f"{p.name} has changed since the export: export again first")
    for name, was in sent["files"].items():
        there = folder / name
        if not there.is_file() or print_of(there) != was:
            raise Invalid(f"{name} is no longer in {folder} as it was exported: export again first")
    deleted, freed = [], 0
    # A dub's sound (dub-<lang>/: the final's, the clips) goes too; its script stays. So do the screen text's
    # covers and stills (screen-<lang>/: made again by its render); its blocks stay.
    for p in sorted([*d.iterdir(), *d.glob("dub-*/*.wav"), *d.glob("dub-*/*/*.wav"),
                     *d.glob("screen-*/patches/*"), *d.glob("screen-*/stills/*")]):
        if not p.is_file() or p.name.startswith(".") or p.suffix.lower() in KEPT:
            continue
        if recording is not None and p.resolve() == recording.resolve():
            continue
        freed += p.stat().st_size
        p.unlink()
        deleted.append(str(p.relative_to(d)))
    write(d / EXPORTED, {**sent, "cleaned": round(time.time())})
    return {"deleted": deleted, "freed": freed, "folder": str(folder)}
