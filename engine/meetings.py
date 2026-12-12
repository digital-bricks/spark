"""meetings: a call or a meeting recorded or imported, transcribed on the Mac, its voices named, its proposals
reviewed, exported as an open meeting package (the format: docs/MEETING-PACKAGE.md).

    python3 -m engine meeting <slug>                       transcribe each track, find the voices, write the lines
    python3 -m engine meeting-import <audio> --title=…     a new meeting from an audio file, then `meeting`
    python3 -m engine meeting-propose <slug>               the summary and proposals, by the local model (propose.py)

A meeting lives in work/_meetings/<slug>/ (the underscore keeps it out of the projects):

  meeting.json            what the package's meeting.json says, as it stands
  audio/mic.wav …         the tracks as recorded (spark-rec) or imported (audio/import.<ext>, the file copied)
  rec.json                the recorder's own account: each track's rate and first sample's host time
  10-whisper-<track>.json Whisper's segments and words, on the track's own clock
  20-voices-<track>.json  the track's pieces (its segments cut where the words pause) and the voice of each
  21-prints-<track>.json  the pieces' voiceprints, to merge and split without hearing again: biometric, deleted by
                          clean, never exported
  transcript.json         the lines: one piece each, on the meeting's clock, with its speaker and flags
  speakers.json           the voices: id, name, kind (team, guest, unknown), track, seconds, samples to play
  proposals.json          the items proposed, each validated, edited or rejected by a person (propose.py)
  summary.md

Each stage writes its file and is skipped when it exists; `again` starts from the transcription again.
"""

import difflib
import json
import re
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import gemini, health, voices, whisper
from .ingest import mmss as _mmss, write


def mmss(seconds) -> str | None:
    """mm:ss of a time, or None for a line with no time (a note's: mode notes)."""
    return None if seconds is None else _mmss(seconds)

FORMAT = "spark-meeting/1"
FOLDER = "_meetings"
MODES = ("call", "room", "import", "notes")  # notes: typed or dictated, no sound (create_notes)
LANGUAGES = {"fr": "French", "en": "English", "auto": "found by Whisper"}
TRACK_NAMES = {"mic": "us (the microphone)", "system": "them (the computer's sound)", "import": "the file"}


def track_name(track: dict) -> str:
    """How a track is spoken of: its person on a group call, else what the track is."""
    if track.get("name"):
        return f"{track['name']} (their own microphone)"
    return TRACK_NAMES.get(track["id"], track["id"])
KINDS = ("team", "guest", "unknown")
SAMPLE_SECONDS = 10.0   # of each voice to play in "Who was this?", in up to three pieces
ECHO_SIMILARITY = 0.8   # a mic line this like a system line said at the same time is the speakers heard by the mic;
                        # at 0.6, "On part sur la version deux" / "D'accord, la version deux" was taken for one
AUDIO_BITRATE = "64k"   # the package's AAC, mono (M5): ~28 MB an hour a track
WHISPER_PARTS = 20


class Refused(ValueError):
    """What the API says back as a 400 (or 404 when it starts "no ")."""


def root(work: Path | None = None) -> Path:
    return (work or gemini.WORK) / FOLDER


def folder(slug: str, work: Path | None = None) -> Path:
    if not is_slug(slug):
        raise Refused(f"no meeting {slug!r}")
    return root(work) / slug


def is_slug(name: str) -> bool:
    return bool(name) and not name.startswith((".", "_")) and not any(c in name for c in "/\\\0")


def load(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def slug_for(title: str, when: datetime, work: Path | None = None) -> str:
    base = re.sub(r"[^\w\- ]+", "", title, flags=re.UNICODE).strip()[:60] or "Meeting"
    slug = f"{when:%Y-%m-%d %H-%M} {base}"
    n, out = 2, slug
    while (root(work) / out).exists():
        out, n = f"{slug} {n}", n + 1
    return out


# --------------------------------------------------------------------------
# a new meeting
# --------------------------------------------------------------------------

def create(work: Path, title: str, description: str = "", language: str = "fr", mode: str = "call",
           told_everyone: bool = False) -> str:
    """A new meeting's folder and meeting.json. A recording needs `told_everyone` (M3); an import says only that the
    file is the user's to use."""
    title = (title or "").strip()
    if not title:
        raise Refused("a meeting needs a name")
    if mode not in MODES:
        raise Refused(f"mode must be one of {', '.join(MODES)}")
    if language not in LANGUAGES:
        raise Refused(f"language must be one of {', '.join(LANGUAGES)}")
    if mode in ("call", "room") and told_everyone is not True:
        raise Refused("tell everyone it is being recorded first: recording a private conversation without their "
                      "agreement is an offence in France (Code pénal art. 226-1)")
    when = datetime.now(timezone.utc).astimezone()
    slug = slug_for(title, when, work)
    d = root(work) / slug
    (d / "audio").mkdir(parents=True)
    meeting = {"format": FORMAT, "id": str(uuid.uuid4()), "title": title, "description": (description or "").strip(),
               "language": language, "started": when.isoformat(timespec="seconds"), "duration": None, "mode": mode,
               "tracks": [], "consent": {"told_everyone": bool(told_everyone), "at": when.isoformat(timespec="seconds")}
               if mode in ("call", "room") else None,
               "made_by": {"app": "Spark", "transcriber": f"whisper.cpp {whisper.MEETING_MODEL}"}}
    write(d / "meeting.json", meeting)
    return slug


def import_file(work: Path, source: Path, title: str = "", description: str = "", language: str = "fr",
                start: float | None = None, end: float | None = None, project: dict | str | None = None) -> str:
    """A meeting from an audio file (a voice memo, an iPhone call recording, a Meet recording): the file copied in, one
    track. With `start` and/or `end` (seconds of the file), only that part is copied: the rest of the call never enters
    Spark, is never transcribed and never reaches a model or a package (`excerpt` in meeting.json says which part)."""
    source = Path(source).expanduser()
    if not source.is_file():
        raise Refused(f"no such file: {source}")
    duration = probe(source)
    if not duration:
        raise Refused(f"{source.name} has no sound ffmpeg can read")
    span = part_of(duration, start, end)
    slug = create(work, title or source.stem, description, language, "import")
    d = root(work) / slug
    try:
        if span:
            target = d / "audio" / "import.m4a"
            cut_audio(source, target, *span)
        else:
            target = d / "audio" / f"import{source.suffix.lower() or '.audio'}"
            shutil.copy2(source, target)
        meeting = load(d / "meeting.json")
        meeting["duration"] = round(probe(target) or (span[1] - span[0] if span else duration), 2)
        meeting["tracks"] = [{"id": "import", "file": target.name, "offset": 0.0, "source": source.name}]
        try:  # the file's own date, when it has one: a voice memo recorded yesterday
            began = source.stat().st_mtime - duration + (span[0] if span else 0)
            meeting["started"] = datetime.fromtimestamp(began, timezone.utc).astimezone().isoformat(timespec="seconds")
        except (OSError, OverflowError, ValueError):
            pass
        if span:
            meeting["excerpt"] = {"start": span[0], "end": span[1], "of": round(duration, 2)}
        if project is not None:
            meeting["project"] = project_of(project, work)
        write(d / "meeting.json", meeting)
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    return slug


NOTES_MAX = 200_000   # characters of a note: a long day's notes, far below what a model is given in parts
LIST_ITEM = re.compile(r"^\s*(?:[-*•–]|\d{1,3}[.)])\s+")


def notes_lines(text: str) -> list[str]:
    """A note's lines, as a model reads them and a proposal cites them: its paragraphs (blank lines between), and
    each item of a list on its own; the lines inside a paragraph that is not a list are joined."""
    out = []
    for para in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        rows = [r.rstrip() for r in para.split("\n") if r.strip()]
        if not rows:
            continue
        if any(LIST_ITEM.match(r) for r in rows):
            cur = []
            for r in rows:
                if LIST_ITEM.match(r) and cur:
                    out.append(" ".join(cur))
                    cur = []
                cur.append(r.strip())
            if cur:
                out.append(" ".join(cur))
        else:
            out.append(" ".join(r.strip() for r in rows))
    return out


def writer_name(work: Path, language: str) -> str:
    """Who wrote a note: the first of the team in Settings (the user), else "Moi" / "Me" until they name it."""
    names = team(work)
    return names[0] if names else ("Moi" if language == "fr" else "Me")


def write_notes(d: Path, m: dict, text: str, work: Path) -> None:
    """notes.md as written, and the transcript and the one voice (the writer) a note's proposals read."""
    if not isinstance(text, str) or not text.strip():
        raise Refused("the notes are empty: write or dictate something first")
    if len(text) > NOTES_MAX:
        raise Refused(f"notes of at most {NOTES_MAX:,} characters")
    rows = notes_lines(text)
    (d / "notes.md").write_text(text.strip() + "\n")
    lines = [{"id": f"L{n}", "start": None, "end": None, "track": None, "speaker": "W1", "piece": n - 1, "text": t,
              "words": [], "flags": []} for n, t in enumerate(rows, 1)]
    health.flag_all(lines, m["language"], team(work))
    write(d / "transcript.json", {"lines": lines})
    old = load(d / "speakers.json") or {}
    name = next((sp["name"] for sp in old.get("speakers", []) if sp.get("id") == "W1" and sp.get("name")), None)
    write(d / "speakers.json", {"speakers": [{"id": "W1", "name": name or writer_name(work, m["language"]),
                                              "kind": "team", "track": None, "seconds": None, "lines": len(lines),
                                              "samples": []}]})


def create_notes(work: Path, title: str, text: str, language: str = "fr", description: str = "",
                 project: dict | str | None = None, dictated: bool | str = False) -> str:
    """A meeting from what the user wrote or dictated about a call that was not recorded (mode notes): no sound, its
    lines the note's paragraphs (notes_lines), with no time; then proposals, review and the package as for a call.
    A dictated note says so (made_by.notes: typed, dictated, or typed and dictated when `dictated` is "partly"); its
    sound is never kept (POST /dictate turns it into text first)."""
    if language not in ("fr", "en"):
        raise Refused("a note's language: fr or en")
    if not isinstance(text, str) or not text.strip():
        raise Refused("the notes are empty: write or dictate something first")
    slug = create(work, title, description, language, mode="notes")
    d = root(work) / slug
    try:
        m = load(d / "meeting.json")
        # dictated: True when all of it was, "partly" when some was typed too
        m["made_by"] = {"app": "Spark", "notes": "typed and dictated" if dictated == "partly" else "dictated" if dictated else "typed"}
        if dictated:
            m["made_by"]["transcriber"] = f"whisper.cpp {whisper.MEETING_MODEL}"
        if project is not None:
            m["project"] = project_of(project, work)
        shutil.rmtree(d / "audio", ignore_errors=True)
        write_notes(d, m, text, work)
        write(d / "meeting.json", m)
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    return slug


def set_notes(work: Path, slug: str, text: str, dictated: bool | str = False) -> dict:
    """A note's text changed. Its proposals cite its lines, so once there are proposals the text stays as it is."""
    d = folder(slug, work)
    m = load(d / "meeting.json")
    if not m or m.get("mode") != "notes":
        raise Refused(f"{slug!r} is not a note")
    if (d / "proposals.json").exists():
        raise Refused("this note has proposals, which cite its lines: write a new note rather than change this one")
    write_notes(d, m, text, work)
    if dictated and m.get("made_by", {}).get("notes") == "typed":
        m["made_by"].update(notes="typed and dictated", transcriber=f"whisper.cpp {whisper.MEETING_MODEL}")
        write(d / "meeting.json", m)
    return detail(work, slug)


def dictate(work: Path, audio: bytes, language: str = "fr", prompt: str = "") -> dict:
    """What the user said, as text, from a few minutes of their microphone (the window's Dictate): the sound goes
    to a folder of its own, whisper-cli reads it, and the folder is deleted, sound and all, whatever happens."""
    import tempfile
    if not audio or len(audio) < 1000:
        raise Refused("nothing was recorded: is the microphone on?")
    if len(audio) > 60_000_000:
        raise Refused("dictate at most about half an hour at a time")
    if language not in ("fr", "en", "auto"):
        language = "fr"
    (Path(work) / "_dictation").mkdir(parents=True, exist_ok=True)  # beside the meetings, never one of them
    tmp = Path(tempfile.mkdtemp(prefix="dictate-", dir=Path(work) / "_dictation"))
    try:
        src, wav = tmp / "said.webm", tmp / "said.wav"
        src.write_bytes(audio)
        run = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ac", "1", "-ar", "16000", str(wav)],
                             capture_output=True, text=True)
        if run.returncode or not wav.exists():
            raise Refused("that sound could not be read: " + (run.stderr.strip().splitlines() or ["?"])[-1])
        result = run_whisper(wav, {"title": prompt[:200] or ("Notes" if language == "en" else "Notes"),
                                   "description": "", "language": language}, team(work))
        text = " ".join(seg["text"] for seg in segments_of(result)).strip()
        seconds = probe(wav)
        return {"text": text, "seconds": round(seconds, 1), "language": language}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def part_of(duration: float, start: float | None, end: float | None) -> tuple[float, float] | None:
    """The part of a file of `duration` seconds to keep, checked; None for all of it."""
    start, end = clock(start, "start"), clock(end, "end")
    if start is None and end is None:
        return None
    s = float(start or 0.0)
    e = min(float(end), duration) if end is not None else duration
    if s >= duration:
        raise Refused(f"start {mmss(s)} is after the end of the file ({mmss(duration)})")
    if e - s < MIN_PART:
        raise Refused(f"the part from {mmss(s)} to {mmss(e)} is under {MIN_PART:.0f} seconds")
    if s < 0.5 and e > duration - 0.5:
        return None  # all of it
    return round(s, 2), round(e, 2)


def clock(v, name: str = "time") -> float | None:
    """Seconds, from a number or a time as a person writes it ("1:00:00", "62:30", "75"); None or "" is none."""
    if v is None or v == "":
        return None
    if type(v) in (int, float):
        seconds = float(v)
    elif isinstance(v, str) and re.fullmatch(r"\s*\d+(?:[.,]\d+)?(?::\d{1,2}(?:[.,]\d+)?){0,2}\s*", v):
        seconds = 0.0
        for bit in v.strip().replace(",", ".").split(":"):
            seconds = seconds * 60 + float(bit)
    else:
        raise Refused(f"{name}: seconds, or a time like 1:00:00 or 62:30")
    if seconds < 0:
        raise Refused(f"{name}: 0 or more")
    return seconds


MIN_PART = 5.0  # seconds: a part shorter than this is a slip of the slider


def cut_audio(source: Path, target: Path, start: float, end: float) -> None:
    """That part of `source` as AAC (mono, the package's bitrate): re-encoded, so the cut is at the sample, whatever
    the source (Meet's mp4 and m4a, a voice memo, a wav)."""
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", str(source),
                    "-vn", "-ac", "1", "-c:a", "aac", "-b:a", AUDIO_BITRATE, str(target)], check=True)


def part(work: Path, slug: str, start: float | None, end: float | None) -> dict:
    """An imported meeting narrowed to a part of its file before it is transcribed: the audio cut in place (the rest
    deleted), `excerpt` and `started` moved. Refused once transcribed: what was cut is gone, and the lines would no
    longer be on the audio's clock."""
    d = folder(slug, work)
    m = load(d / "meeting.json")
    if not m:
        raise Refused(f"no meeting {slug!r}")
    if m.get("mode") != "import" or len(m.get("tracks", [])) != 1:
        raise Refused("only an imported file can be narrowed to a part; a recording is kept whole")
    if any(d.glob("10-whisper-*.json")) or (d / "transcript.json").exists():
        raise Refused("this meeting is already transcribed: import the file again to take another part of it")
    track = m["tracks"][0]
    src = d / "audio" / track["file"]
    duration = probe(src)
    span = part_of(duration, start, end)
    if not span:
        return detail(work, slug)
    tmp = d / "audio" / "import.part.m4a"
    cut_audio(src, tmp, *span)
    target = d / "audio" / "import.m4a"
    if src != target:
        src.unlink()
    tmp.replace(target)
    before = m.get("excerpt") or {"start": 0.0, "of": round(duration, 2)}
    m["excerpt"] = {"start": round(before["start"] + span[0], 2), "end": round(before["start"] + span[1], 2),
                    "of": before["of"]}
    m["tracks"] = [{**track, "file": target.name}]
    m["duration"] = round(probe(target) or span[1] - span[0], 2)
    try:
        m["started"] = (datetime.fromisoformat(m["started"]) + timedelta(seconds=span[0])).isoformat(timespec="seconds")
    except (KeyError, TypeError, ValueError):
        pass
    write(d / "meeting.json", m)
    return detail(work, slug)


def known_projects(work: Path | None) -> list[dict]:
    """The todo list's projects as Spark last read them ([{"id", "name", "kind"}]): the shell writes
    <work>/_projects.json each time it reads the list (shell/projects.cjs); [] before a sign-in."""
    if work is None:
        return []
    data = load(Path(work) / "_projects.json", {}) or {}
    return [p for p in data.get("projects") or [] if isinstance(p, dict) and isinstance(p.get("id"), str)
            and isinstance(p.get("name"), str)]


def project_of(value, work: Path | None = None) -> dict | None:
    """A meeting's project: {"name", "id"?}. The name is what a person reads; the id, when there is one, is the
    project's id in a task manager (so a notes or mail app reading the package can file the meeting under that project).
    A string is a name alone; "" or None takes the project off. A name given without an id takes the id of the todo
    list's project of that name (case and spaces aside), when Spark has read the list (known_projects)."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        value = {"name": value}
    if not isinstance(value, dict) or not isinstance(value.get("name"), str) or not value["name"].strip():
        raise Refused('project: {"name", "id"?} or a name')
    out = {"name": value["name"].strip()[:120]}
    if value.get("id") not in (None, ""):
        if not isinstance(value["id"], str):
            raise Refused("project id: a string")
        out["id"] = value["id"].strip()[:120]
    else:
        key = " ".join(out["name"].split()).casefold()
        same = [p for p in known_projects(work) if " ".join(p["name"].split()).casefold() == key]
        if len(same) == 1:
            out["name"], out["id"] = same[0]["name"].strip()[:120], same[0]["id"][:120]
    return out


def set_about(work: Path, slug: str, changes: dict) -> dict:
    """What a person may change about a meeting at any time: its title, description and project."""
    d = folder(slug, work)
    m = load(d / "meeting.json")
    if not m:
        raise Refused(f"no meeting {slug!r}")
    if not isinstance(changes, dict) or not changes or set(changes) - {"title", "description", "project"}:
        raise Refused("change the title, description or project")
    if "title" in changes:
        if not isinstance(changes["title"], str) or not changes["title"].strip():
            raise Refused("a meeting needs a name")
        m["title"] = changes["title"].strip()
    if "description" in changes:
        if not isinstance(changes["description"], str):
            raise Refused("description: text")
        m["description"] = changes["description"].strip()
    if "project" in changes:
        p = project_of(changes["project"], work)
        if p:
            m["project"] = p
        else:
            m.pop("project", None)
    write(d / "meeting.json", m)
    return detail(work, slug)


def probe(path: Path) -> float:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                              str(path)], capture_output=True, text=True, check=True).stdout.strip()
        return float(out)
    except (subprocess.CalledProcessError, ValueError, FileNotFoundError):
        return 0.0


def recorded(work: Path, slug: str) -> dict:
    """After spark-rec stopped: the tracks it wrote, lined up on one clock (rec.json), into meeting.json."""
    d = folder(slug, work)
    rec = load(d / "audio" / "rec.json") or {}
    tracks = rec.get("tracks", {})
    heard = {name: t for name, t in tracks.items() if t.get("samples")}
    if not heard:
        raise Refused("nothing was recorded")
    first = min(t["first_host_time"] for t in heard.values())
    meeting = load(d / "meeting.json")
    meeting["tracks"] = [{"id": name, "file": t["file"], "offset": round(t["first_host_time"] - first, 3),
                          "heard": bool(t.get("heard"))} for name, t in sorted(heard.items())]
    meeting["duration"] = round(max(t["first_host_time"] - first + t["seconds"] for t in heard.values()), 2)
    meeting["voice_processing"] = rec.get("voice_processing")
    write(d / "meeting.json", meeting)
    return meeting


CALL_FORMAT = "spark-call-rec/1"
# a track a person: mic the host, system the first guest (as in a one-guest call), guest2… others
CALL_TRACKS = ("mic", "system") + tuple(f"guest{n}" for n in range(2, 20))  # up to 20 through the SFU (§2i)
CALL_VIDEOS = ("speaker", "screen")  # on a call through the SFU: the one speaking, and a shared screen (§2i)


def import_call(work: Path, source: Path, title: str = "", description: str = "", language: str = "fr",
                project: dict | str | None = None, lesson: str | None = None) -> str:
    """A meeting from a Spark call: the folder the shell wrote while the call was recorded,
    `rec.json` (spark-call-rec/1) and a WebM a track, `mic` this side and `system` the other; on a group call each
    other guest has their own, `guest2`, `guest3`… with their `name`. Each track becomes AAC
    (MediaRecorder's WebM says no length, and a WebM is not what the package carries), lined up by its offset. The
    guest's page said before they joined that the call may be recorded and shows it while it is (C4): that notice is
    the consent recorded, `told_everyone` with `notice`. The folder is the shell's to delete."""
    source = Path(source).expanduser()
    rec = load(source / "rec.json") if source.is_dir() else None
    if not rec or rec.get("format") != CALL_FORMAT:
        raise Refused(f"no call recording ({CALL_FORMAT} rec.json) in {source}")
    tracks = {}
    for name, t in (rec.get("tracks") or {}).items():
        if name not in CALL_TRACKS or not isinstance(t, dict) or not isinstance(t.get("file"), str):
            continue
        f = source / Path(t["file"]).name
        if f.is_file() and f.stat().st_size and probe_decoded(f):
            tracks[name] = (f, max(0.0, float(t.get("offset") or 0)),
                            str(t.get("name") or "").strip()[:60] if name != "mic" else "")
    if not tracks:
        raise Refused("nothing was recorded on this call")
    notice = rec.get("notice") == "shown"
    if not notice:
        raise Refused("this call's guest was not shown that it is recorded: it cannot be kept (C4)")
    # A take taken in again (Spark quit, or was stopped, while this took it in): the half-made meeting of the last try
    # goes first, so a take is never two meetings. Spark keeps the take until the engine says it has it.
    take = source.name
    if root(work).exists():
        for m in root(work).iterdir():
            half = load(m / "meeting.json") if (m / "meeting.json").is_file() else None
            if half and half.get("importing") == take:
                shutil.rmtree(m, ignore_errors=True)
    slug = create(work, title or (f"Call with {rec['guest']}" if rec.get("guest") else "Call"), description, language,
                  "call", told_everyone=True)
    d = root(work) / slug
    try:
        meeting = load(d / "meeting.json")
        meeting["importing"] = take  # until it is whole: a stopped import is known by it
        write(d / "meeting.json", meeting)
        first = min(off for _, off, _ in tracks.values())
        meeting["tracks"], ends = [], []
        for name, (f, off, person) in sorted(tracks.items(), key=lambda kv: CALL_TRACKS.index(kv[0])):
            target = d / "audio" / f"{name}.m4a"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(f), "-vn", "-ac", "1", "-c:a", "aac",
                            "-b:a", AUDIO_BITRATE, str(target)], check=True)
            offset = round(off - first, 3)
            meeting["tracks"].append({"id": name, "file": target.name, "offset": offset, "heard": True,
                                      **({"name": person} if person else {})})
            ends.append(offset + probe(target))
        # the videos of a call through the SFU (§2i): kept as they are (WebM), lined up like the sound
        videos = []
        for name, v in (rec.get("videos") or {}).items():
            if name not in CALL_VIDEOS or not isinstance(v, dict) or not isinstance(v.get("file"), str):
                continue
            f = source / Path(v["file"]).name
            if not (f.is_file() and f.stat().st_size and probe_decoded(f, video=True)):
                continue
            (d / "video").mkdir(exist_ok=True)
            shutil.copyfile(f, d / "video" / f"{name}.webm")
            videos.append({"id": name, "file": f"video/{name}.webm", "offset": round(max(0.0, float(v.get("offset") or 0)) - first, 3)})
        if videos:
            meeting["videos"] = videos
        meeting["duration"] = round(max(ends), 2)
        try:
            began = datetime.fromisoformat(rec["started"].replace("Z", "+00:00")) + timedelta(seconds=first)
            meeting["started"] = began.astimezone().isoformat(timespec="seconds")
        except (KeyError, TypeError, ValueError, AttributeError):
            pass
        meeting["consent"] = {"told_everyone": True, "at": meeting["started"],
                              "notice": "shown on the guest's call page before joining and while recording"}
        meeting["made_by"]["recorder"] = "Spark call (WebRTC)"
        meeting["call"] = {k: rec[k] for k in ("route", "guest") if rec.get(k)}
        # the lesson given in the call: its pack takes this recording once it is transcribed
        if isinstance(lesson, str) and re.fullmatch(r"[\w-]{1,80}", lesson):
            meeting["call"]["lesson"] = lesson
        # the chat said while it recorded: each line at its second of the meeting
        chat = [l for l in (rec.get("chat") or []) if isinstance(l, dict) and isinstance(l.get("text"), str)][:2000]
        if chat:
            try:
                zero = datetime.fromisoformat(meeting["started"]).timestamp()
            except (KeyError, TypeError, ValueError):
                zero = None
            write(d / "chat.json", {"format": "spark-call-chat/1", "lines": [
                {"at": round(max(0.0, float(l.get("at") or 0) / 1000 - zero), 1) if zero else None,
                 "by": "host" if l.get("by") == "host" else "guest", "name": str(l.get("name") or "")[:60],
                 "text": l["text"][:2000]} for l in chat]})
        if project is not None:
            meeting["project"] = project_of(project, work)
        meeting.pop("importing", None)
        write(d / "meeting.json", meeting)
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    return slug


def probe_decoded(path: Path, video: bool = False) -> bool:
    """Whether ffmpeg can read any sound (or, `video`, any picture) from `path` (a WebM from MediaRecorder has no
    length to probe)."""
    run = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-t", "1", "-an" if video else "-vn", "-f", "null", "-"],
                         capture_output=True)
    return run.returncode == 0


# --------------------------------------------------------------------------
# transcription, one track at a time
# --------------------------------------------------------------------------

def team(work: Path) -> list[str]:
    from .settings import saved
    return [n for n in saved(work).get("team", []) if isinstance(n, str)]


def whisper_prompt(meeting: dict, names: list[str]) -> str:
    """What Whisper is primed with: the meeting's name and description, and the names it should spell right."""
    fr = meeting["language"] == "fr"
    parts = [("Réunion : " if fr else "Meeting: ") + meeting["title"] + "."]
    if meeting.get("description"):
        parts.append(meeting["description"].rstrip(".") + ".")
    if names:
        parts.append(("Participants : " if fr else "People: ") + ", ".join(names) + ".")
    return " ".join(parts)[:600]


def run_whisper(wav: Path, meeting: dict, names: list[str]) -> dict:
    """whisper-cli over one track, its progress said as parts (api.PART) while it runs."""
    whisper.ensure_model(whisper.MEETING_MODEL)
    whisper.ensure_vad()
    out = wav.with_suffix("")
    model = whisper.MEETING_MODEL
    cmd = [whisper.binary(), "-m", str(whisper.model_path(model)), "-f", str(wav),
           "-l", meeting["language"], "-t", str(whisper.THREADS), "-ojf", "-of", str(out), "-pp", "-sns", "-nfa",
           "--dtw", whisper.DTW[model], "--vad", "-vm", str(whisper.vad_path()),
           "--prompt", whisper_prompt(meeting, names), "--carry-initial-prompt"]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace")
    shown, tail = 0, []
    for line in proc.stderr:
        tail = (tail + [line.rstrip()])[-20:]
        if m := re.search(r"progress\s*=\s*(\d+)%", line):
            part = min(int(m.group(1)) * WHISPER_PARTS // 100 + 1, WHISPER_PARTS)
            while shown < part:
                shown += 1
                print(f"  part {shown} of {WHISPER_PARTS}: {m.group(1)}%", flush=True)
    if proc.wait():
        raise SystemExit("whisper-cli failed: " + " | ".join(tail[-3:]))
    path = out.with_suffix(".json")
    data = json.loads(path.read_bytes().decode("utf-8", "surrogateescape"))
    path.unlink()
    return data


def segments_of(result: dict) -> list[dict]:
    """Whisper's segments with their words, seconds on the track's clock."""
    out = []
    for seg in result.get("transcription", []):
        ws = whisper.words_of({"transcription": [seg]})
        text = "".join(w["word"] for w in ws).strip()
        if not text:
            continue
        a, b = seg["offsets"]["from"] / 1000, seg["offsets"]["to"] / 1000
        if ws and (ws[0]["start"] < a - 1 or ws[-1]["end"] > b + 1):
            # With --vad, whisper.cpp (1.9.5) maps a segment's times back onto the recording, but not its tokens':
            # they stay on the clock of the speech alone, minutes early by the end of a call (measured: 17:41 said
            # as 14:26). The words are put back inside their segment, in proportion.
            w0 = ws[0]["start"]
            k = (b - a) / max(ws[-1]["end"] - w0, 0.01)
            for w in ws:
                w["start"], w["end"] = a + (w["start"] - w0) * k, a + (w["end"] - w0) * k
        elif ws:
            a, b = min(a, ws[0]["start"]), max(b, ws[-1]["end"])
        out.append({"start": round(a, 3), "end": round(b, 3), "text": text,
                    "words": [{"word": w["word"], "start": round(w["start"], 3), "end": round(w["end"], 3),
                               "p": round(w["p"], 3)} for w in ws]})
    return out


def stage_transcribe(d: Path, meeting: dict, names: list[str]) -> None:
    for track in meeting["tracks"]:
        out = d / f"10-whisper-{track['id']}.json"
        if out.exists():
            continue
        if track.get("heard") is False:
            print(f"[transcribe] {track['id']}: nothing was heard on this track (no permission for the computer's "
                  "sound?), skipped")
            write(out, {"language": meeting["language"], "segments": [], "skipped": "silent"})
            continue
        print(f"[transcribe] {track['id']}, {track_name(track)}", flush=True)
        wav = d / f"10-{track['id']}-16k.wav"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(d / "audio" / track["file"]), "-vn", "-ac", "1",
                        "-ar", "16000", str(wav)], check=True)
        t = time.time()
        try:
            result = run_whisper(wav, meeting, names)
        finally:
            wav.unlink(missing_ok=True)
        segs = segments_of(result)
        print(f"  {len(segs)} segments in {time.time() - t:.0f} s", flush=True)
        write(out, {"language": result.get("result", {}).get("language", meeting["language"]), "segments": segs})


# --------------------------------------------------------------------------
# voices, then the lines
# --------------------------------------------------------------------------

def stage_voices(d: Path, meeting: dict) -> None:
    for track in meeting["tracks"]:
        out = d / f"20-voices-{track['id']}.json"
        if out.exists():
            continue
        segs = load(d / f"10-whisper-{track['id']}.json")["segments"]
        print(f"[voices] {track['id']}: {len(segs)} segments", flush=True)
        t = time.time()
        found = voices.split_track(d / "audio" / track["file"], segs) if segs else \
            {"pieces": [], "how": {"k": 0, "chosen": "nothing said"}, "prints": {}}
        write(d / f"21-prints-{track['id']}.json", found.pop("prints") or {})
        write(out, {**found, "segments": len(segs)})
        how = found["how"]
        print(f"  {how.get('k')} voice(s) ({how.get('chosen')}; {how.get('scores') or ''}), "
              f"{len(found['pieces'])} pieces, {time.time() - t:.0f} s", flush=True)


def stage_lines(d: Path, meeting: dict, names: list[str]) -> None:
    """transcript.json and speakers.json, from each track's pieces: one line a piece, on the meeting's clock; the
    voices of every track numbered S1, S2… in the order they first speak. Mic lines that are the system track heard
    through the speakers are flagged "echo"."""
    if (d / "transcript.json").exists():
        return
    print("[lines]", flush=True)
    lines, voice_of = [], {}
    for track in meeting["tracks"]:
        found = load(d / f"20-voices-{track['id']}.json")
        for i, p in enumerate(found["pieces"]):
            text = "".join(w["word"] for w in p["words"]).strip()
            if not text:
                continue
            off = track["offset"]
            lines.append({"start": round(p["start"] + off, 3), "end": round(p["end"] + off, 3), "track": track["id"],
                          "voice": (track["id"], p["voice"]), "piece": i, "text": text,
                          "words": [{"word": w["word"], "start": round(w["start"] + off, 3),
                                     "end": round(w["end"] + off, 3)} for w in p["words"]], "flags": []})
    lines.sort(key=lambda l: (l["start"], l["track"]))
    for line in lines:
        voice_of.setdefault(line["voice"], f"S{len(voice_of) + 1}")
    for n, line in enumerate(lines, 1):
        line["id"] = f"L{n}"
        line["speaker"] = voice_of[line.pop("voice")]
    flag_echo(lines)
    health.flag_all(lines, meeting["language"], names)
    write(d / "transcript.json", {"lines": lines})
    speakers = []
    # a guest's own track on a group call carries their name: its one voice is them. A track with
    # more than one voice (two people at one computer) is left for the user to name.
    named = {t["id"]: t["name"] for t in meeting["tracks"] if t.get("name")}
    per_track = {}
    for (track, _) in voice_of:
        per_track[track] = per_track.get(track, 0) + 1
    for (track, _), sid in voice_of.items():
        name = named.get(track, "") if per_track[track] == 1 else ""
        speakers.append({"id": sid, "name": name, "kind": "guest" if name else "unknown", "track": track})
    write(d / "speakers.json", {"speakers": speakers})
    refresh_speakers(d)
    print(f"  {len(lines)} lines, {len(speakers)} voices", flush=True)


def flag_echo(lines: list[dict]) -> int:
    """Mic lines that are another track said at the same time: the host's speakers heard by the host's microphone. On
    a group call every guest's track is "the other side" (each guest's own page cancels its own echo)."""
    system = [l for l in lines if l["track"] != "mic"]
    count = 0
    for line in lines:
        if line["track"] != "mic":
            continue
        for other in system:
            if other["start"] > line["end"] + 1:
                break
            overlap = min(line["end"], other["end"] + 1) - max(line["start"], other["start"] - 1)
            if overlap > 0 and difflib.SequenceMatcher(None, line["text"].lower(), other["text"].lower()).ratio() \
                    >= ECHO_SIMILARITY:
                line["flags"].append("echo")
                count += 1
                break
    return count


def refresh_speakers(d: Path) -> dict:
    """Each voice's talking time and its samples to play (its longest lines, ~10 s in up to three), from the lines
    as they stand; voices with no line left are dropped."""
    lines = [l for l in load(d / "transcript.json")["lines"] if "echo" not in l["flags"]]
    data = load(d / "speakers.json")
    for s in data["speakers"]:
        own = [l for l in lines if l["speaker"] == s["id"]]
        timed = [l for l in own if l["start"] is not None]
        s["seconds"] = round(sum(l["end"] - l["start"] for l in timed), 1) if timed or not own else None
        s["lines"] = len(own)
        picks, total = [], 0.0
        for l in sorted(timed, key=lambda l: l["end"] - l["start"], reverse=True):
            if total >= SAMPLE_SECONDS or len(picks) == 3:
                break
            length = min(l["end"] - l["start"], SAMPLE_SECONDS - total + 1)
            picks.append([l["start"], round(l["start"] + length, 3)])
            total += length
        s["samples"] = sorted(picks)
    data["speakers"] = [s for s in data["speakers"] if s["lines"]]
    write(d / "speakers.json", data)
    return data


def meeting(slug: str, again: bool = False) -> None:
    """The CLI's `meeting`: every track transcribed, its voices found, the lines written."""
    work = gemini.WORK
    d = folder(slug, work)
    m = load(d / "meeting.json")
    if not m:
        raise SystemExit(f"no meeting {slug!r} in {root(work)}")
    if not m["tracks"]:
        raise SystemExit("this meeting has no sound yet")
    if again:
        for p in d.glob("[12]0-*.json"):
            p.unlink()
        for p in (d / "transcript.json", d / "speakers.json"):
            p.unlink(missing_ok=True)
    names = team(work)
    stage_transcribe(d, m, names)
    stage_voices(d, m)
    stage_lines(d, m, names)
    print(f"  -> {d / 'transcript.json'}")


def import_and_transcribe(source: str, title: str = "", description: str = "", language: str = "fr",
                          start: str | None = None, end: str | None = None, project: str | None = None) -> None:
    slug = import_file(gemini.WORK, Path(source), title, description, language, start, end, project or None)
    print(f"[import] {slug}", flush=True)
    meeting(slug)


# --------------------------------------------------------------------------
# the user's corrections: voices, lines, items
# --------------------------------------------------------------------------

def edit_speakers(work: Path, slug: str, ops: list) -> dict:
    """Operations on the voices, all applied or none:
      {"op": "name", "speaker", "name", "kind"?}    a voice named (kind: team, guest, unknown)
      {"op": "merge", "speaker", "into"}           two voices that are one person
      {"op": "split", "speaker"}                   a voice that is two people, grouped again in two
      {"op": "move", "line", "to"}                 one line said by another voice (to: a speaker, or "new": the
                                                   lines one call moves to "new" go to the same new voice)"""
    d = folder(slug, work)
    transcript, speakers = load(d / "transcript.json"), load(d / "speakers.json")
    if not transcript:
        raise Refused(f"no transcript in {slug!r} yet")
    if not isinstance(ops, list) or not ops:
        raise Refused("ops: a list of operations")
    lines = transcript["lines"]
    by_id = {s["id"]: s for s in speakers["speakers"]}

    def speaker(sid):
        if sid not in by_id:
            raise Refused(f"no voice {sid!r}: {', '.join(by_id)}")
        return by_id[sid]

    def new_speaker(track):
        n = max([int(s[1:]) for s in by_id] + [0]) + 1
        s = {"id": f"S{n}", "name": "", "kind": "unknown", "track": track}
        by_id[s["id"]] = s
        speakers["speakers"].append(s)
        return s

    fresh = {}
    for op in ops:
        if not isinstance(op, dict):
            raise Refused("each operation is an object")
        match op.get("op"):
            case "name":
                s = speaker(op.get("speaker"))
                name = op.get("name")
                if not isinstance(name, str):
                    raise Refused("name: the voice's name, as text")
                s["name"] = name.strip()[:80]
                if "kind" in op:
                    if op["kind"] not in KINDS:
                        raise Refused(f"kind must be one of {', '.join(KINDS)}")
                    s["kind"] = op["kind"]
                elif s["name"] and s["kind"] == "unknown":
                    s["kind"] = "team" if s["name"] in team(work) else "guest"
            case "merge":
                a, b = speaker(op.get("speaker")), speaker(op.get("into"))
                if a is b:
                    raise Refused("a voice cannot be merged into itself")
                if a["track"] != b["track"]:
                    raise Refused("those two voices are on different tracks (each track is one side of the call): not one person")
                for line in lines:
                    if line["speaker"] == a["id"]:
                        line["speaker"] = b["id"]
                speakers["speakers"].remove(a)
                del by_id[a["id"]]
            case "split":
                s = speaker(op.get("speaker"))
                own = [l for l in lines if l["speaker"] == s["id"]]
                if len(own) < 2:
                    raise Refused(f"{s['id']} has too few lines to split")
                prints = load(d / f"21-prints-{s['track']}.json", {}) or {}
                labels = voices.regroup(prints, [l["piece"] for l in own], 2) if prints else []
                if not labels or len(set(labels)) < 2:
                    raise Refused(f"{s['id']} cannot be split by voice (its voiceprints are gone, or one voice): move "
                                  "its lines one by one instead")
                other = new_speaker(s["track"])
                for line, lab in zip(own, labels):
                    if lab == 1:
                        line["speaker"] = other["id"]
            case "move":
                line = next((l for l in lines if l["id"] == op.get("line")), None)
                if not line:
                    raise Refused(f"no line {op.get('line')!r}")
                target = op.get("to")
                if target == "new":  # the lines one call moves to "new" go to one new voice (per track)
                    s = fresh.get(line["track"]) or fresh.setdefault(line["track"], new_speaker(line["track"]))
                else:
                    s = speaker(target)
                if s["track"] != line["track"]:
                    raise Refused(f"{line['id']} is on the {line['track']} track, {s['id']} on the {s['track']} one")
                line["speaker"] = s["id"]
            case other:
                raise Refused(f"no operation {other!r}: name, merge, split, move")
    write(d / "transcript.json", transcript)
    write(d / "speakers.json", speakers)
    names = team(work) + [s["name"] for s in speakers["speakers"] if s["name"]]
    health.flag_all(transcript["lines"], load(d / "meeting.json")["language"], names)
    write(d / "transcript.json", transcript)
    return refresh_speakers(d)


def edit_lines(work: Path, slug: str, ops: list) -> dict:
    """{"op": "mask" | "unmask" | "auto", "line"}: what the model reads of a line (health.py); auto: the flag
    decides again."""
    d = folder(slug, work)
    transcript = load(d / "transcript.json")
    if not transcript:
        raise Refused(f"no transcript in {slug!r} yet")
    by_id = {l["id"]: l for l in transcript["lines"]}
    if not isinstance(ops, list) or not ops:
        raise Refused("ops: a list of operations")
    for op in ops:
        line = by_id.get(op.get("line")) if isinstance(op, dict) else None
        if not line:
            raise Refused(f"no line {op.get('line') if isinstance(op, dict) else op!r}")
        match op.get("op"):
            case "mask":
                line["masked"] = True
            case "unmask":
                line["masked"] = False
            case "auto":
                line.pop("masked", None)
            case other:
                raise Refused(f"no operation {other!r}: mask, unmask, auto")
    write(d / "transcript.json", transcript)
    return {"masked": [l["id"] for l in transcript["lines"] if health.masked(l)]}


def edit_proposals(work: Path, slug: str, ops: list) -> dict:
    """The person's review, all applied or none:
      {"op": "validate" | "reject" | "reopen", "item"}
      {"op": "edit", "item", "text"?, "who"?, "due"?, "kind"?}     the original kept in edited_from
      {"op": "add", "kind", "text", "cites": [line ids], "who"?, "due"?}  an item the model missed: validated"""
    from . import propose
    d = folder(slug, work)
    data = load(d / "proposals.json")
    if not data:
        raise Refused(f"no proposals in {slug!r} yet")
    lines = {l["id"]: l for l in load(d / "transcript.json")["lines"]}
    by_id = {i["id"]: i for i in data["items"]}
    if not isinstance(ops, list) or not ops:
        raise Refused("ops: a list of operations")
    stamp = now_iso()
    for op in ops:
        if not isinstance(op, dict):
            raise Refused("each operation is an object")
        kind = op.get("op")
        if kind == "add":
            item = propose.checked_item(op, lines, f"P{len(data['items']) + 1}")
            item.update(status="validated", decided_at=stamp, written_by="person")
            data["items"].append(item)
            by_id[item["id"]] = item
            continue
        item = by_id.get(op.get("item"))
        if not item:
            raise Refused(f"no item {op.get('item')!r}")
        match kind:
            case "validate":
                item.update(status="validated", decided_at=stamp)
            case "reject":
                item.update(status="rejected", decided_at=stamp)
            case "reopen":
                item["status"] = "proposed"
                item.pop("decided_at", None)
            case "edit":
                before = {k: item.get(k) for k in ("kind", "text", "who", "due")}
                changed = {k: op[k] for k in ("kind", "text", "who", "due") if k in op}
                if "kind" in changed and changed["kind"] not in propose.KINDS:
                    raise Refused(f"kind must be one of {', '.join(propose.KINDS)}")
                if "text" in changed and not (isinstance(changed["text"], str) and changed["text"].strip()):
                    raise Refused("text: the item, as text")
                for k, v in changed.items():
                    item[k] = v.strip() if isinstance(v, str) else v
                if any(item.get(k) != before[k] for k in changed):
                    item.setdefault("edited_from", before)
            case other:
                raise Refused(f"no operation {other!r}: validate, reject, reopen, edit, add")
    write(d / "proposals.json", data)
    write_summary(d)
    return data


# --------------------------------------------------------------------------
# reading a meeting
# --------------------------------------------------------------------------

def stage_of(d: Path, m: dict, recording: bool = False) -> str:
    if recording:
        return "recording"
    if (d / "exported.json").exists():
        return "exported"
    if (d / "proposals.json").exists():
        items = load(d / "proposals.json")["items"]
        return "reviewed" if items and all(i["status"] != "proposed" for i in items) else "proposed"
    if (d / "speakers.json").exists():
        sp = load(d / "speakers.json")["speakers"]
        return "named" if sp and all(s["name"] for s in sp) else "transcribed"
    if not m.get("tracks"):
        return "new"
    return "recorded"


def summary(d: Path, recording: bool = False) -> dict:
    m = load(d / "meeting.json") or {}
    out = {"slug": d.name, "title": m.get("title"), "description": m.get("description"), "started": m.get("started"),
           "duration": m.get("duration"), "mode": m.get("mode"), "language": m.get("language"),
           "stage": stage_of(d, m, recording), "project": m.get("project"), "excerpt": m.get("excerpt")}
    if sp := load(d / "speakers.json"):
        out["speakers"] = [{k: s.get(k) for k in ("id", "name", "kind", "track", "seconds")} for s in sp["speakers"]]
    if pr := load(d / "proposals.json"):
        counts = {"proposed": 0, "validated": 0, "rejected": 0}
        for i in pr["items"]:
            counts[i["status"]] = counts.get(i["status"], 0) + 1
        out["items"] = counts
    if x := load(d / "exported.json"):
        out["exported"] = x
    return out


def listing(work: Path, recording: str | None = None) -> list[dict]:
    r = root(work)
    if not r.is_dir():
        return []
    found = [summary(d, d.name == recording) for d in r.iterdir() if d.is_dir() and is_slug(d.name)
             and (d / "meeting.json").exists()]
    return sorted(found, key=lambda m: m.get("started") or "", reverse=True)


def detail(work: Path, slug: str, recording: bool = False) -> dict:
    d = folder(slug, work)
    m = load(d / "meeting.json")
    if not m:
        raise Refused(f"no meeting {slug!r}")
    out = {**summary(d, recording), "meeting": m}
    if m.get("mode") == "notes" and (d / "notes.md").exists():
        out["notes"] = (d / "notes.md").read_text()
    if sp := load(d / "speakers.json"):
        out["speakers"] = sp["speakers"]
    voices_how = {t["id"]: (load(d / f"20-voices-{t['id']}.json") or {}).get("how") for t in m["tracks"]}
    out["voices"] = {k: v for k, v in voices_how.items() if v}
    out["voice_tools"] = voices.available() or "ready"
    return out


def turns(lines: list[dict]) -> list[dict]:
    """Consecutive lines of one speaker joined, for reading: each turn says the ids of its lines."""
    out = []
    for l in lines:
        if "echo" in l["flags"]:
            continue
        if out and out[-1]["speaker"] == l["speaker"] and l["start"] is not None and out[-1]["end"] is not None \
                and l["start"] - out[-1]["end"] < 2.0:
            t = out[-1]
            t["end"], t["text"] = l["end"], t["text"] + " " + l["text"]
            t["lines"].append(l["id"])
            t["masked"] = t["masked"] or health.masked(l)
            t["flags"] = sorted(set(t["flags"]) | set(l["flags"]))
        else:
            out.append({"speaker": l["speaker"], "start": l["start"], "end": l["end"], "at": mmss(l["start"]),
                        "text": l["text"], "lines": [l["id"]], "masked": health.masked(l), "flags": list(l["flags"])})
    return out


def transcript(work: Path, slug: str, start: float | None = None, end: float | None = None,
               speaker: str | None = None, masked_text: bool = False) -> dict:
    """The lines and the turns, with the speakers' names. `masked_text`: what a model may read, the masked lines'
    words replaced (the MCP's view)."""
    d = folder(slug, work)
    data = load(d / "transcript.json")
    if not data:
        raise Refused(f"no transcript in {slug!r} yet")
    names = {s["id"]: s["name"] or s["id"] for s in load(d / "speakers.json")["speakers"]}
    lang = load(d / "meeting.json")["language"]
    lines = []
    for l in data["lines"]:
        if l["start"] is not None and (start is not None and l["end"] < start or end is not None and l["start"] > end):
            continue
        if speaker and l["speaker"] != speaker:
            continue
        view = {k: l[k] for k in ("id", "start", "end", "track", "speaker", "text", "flags")}
        view["name"], view["at"], view["masked"] = names.get(l["speaker"], l["speaker"]), mmss(l["start"]), health.masked(l)
        if masked_text and view["masked"]:
            view["text"] = health.MASK.get(lang, health.MASK["en"])
        lines.append(view)
    ts = turns([{**l, "flags": l["flags"]} for l in lines])
    for t in ts:
        t["name"] = names.get(t["speaker"], t["speaker"])
    return {"lines": lines, "turns": ts, "speakers": names}


# --------------------------------------------------------------------------
# the summary, the package
# --------------------------------------------------------------------------

KIND_TITLES = {"fr": {"decision": "Décisions", "action": "Actions", "fact": "Faits", "question": "Questions ouvertes",
                      "person": "Personnes citées"},
               "en": {"decision": "Decisions", "action": "Actions", "fact": "Facts", "question": "Open questions",
                      "person": "People mentioned"}}


def write_summary(d: Path) -> str:
    """summary.md: the context the model wrote, then the validated items by kind with their times; the items not
    reviewed yet apart; rejected ones left out."""
    m, data = load(d / "meeting.json"), load(d / "proposals.json") or {"items": [], "context": ""}
    lang = "fr" if m["language"] == "fr" else "en"
    titles = KIND_TITLES[lang]
    names = {s["id"]: s["name"] or s["id"] for s in (load(d / "speakers.json") or {"speakers": []})["speakers"]}
    when = m.get("started", "")[:16].replace("T", " ")
    people = ", ".join(n for n in names.values())
    out = [f"# {m['title']}", "", f"{when} · {mmss(m.get('duration') or 0)} · {people}", ""]
    if m.get("description"):
        out += [m["description"], ""]
    if data.get("context"):
        out += [data["context"], ""]

    def item_line(i):
        bits = [i["text"]]
        if i.get("who"):
            bits.append(f"({i['who']}" + (f", {i['due']})" if i.get("due") else ")"))
        elif i.get("due"):
            bits.append(f"({i['due']})")
        at = ", ".join(c["at"] for c in i["cites"][:3] if c.get("at"))
        return f"- {' '.join(bits)}" + (f" [{at}]" if at else "")

    for status, heading in (("validated", None), ("proposed", "À relire" if lang == "fr" else "Not yet reviewed")):
        chosen = [i for i in data["items"] if i["status"] == status]
        if not chosen:
            continue
        if heading:
            out += [f"## {heading}", ""]
        for kind in ("decision", "action", "fact", "question", "person"):
            of = [i for i in chosen if i["kind"] == kind]
            if of:
                out += [f"{'###' if heading else '##'} {titles[kind]}", ""] + [item_line(i) for i in of] + [""]
    text = "\n".join(out).rstrip() + "\n"
    (d / "summary.md").write_text(text)
    return text


def package_name(m: dict) -> str:
    return re.sub(r"[^\w\- ]+", "", f"{m['started'][:10]} {m['title']}", flags=re.UNICODE).strip()[:80]


def export(work: Path, slug: str, target: Path | None = None) -> dict:
    """The meeting package (format 1, docs/MEETING-PACKAGE.md) written to <export folder>/Meetings/<date> <title>/,
    or `target`: the tracks as AAC, transcript.json, speakers.json (names only, no voiceprint), proposals.json,
    summary.md, and a README. Exporting again overwrites the same package; the ids do not change.

    It is written into `<name>.partial/` beside it and renamed to `<name>/` only once every file is there, so a reader
    watching the folder never sees half a package (MEETING-PACKAGE.md: readers ignore `*.partial`). A package being
    replaced is first renamed `<name>.old.partial` and deleted once the new one is in place; a failed export removes
    its `.partial` and leaves the package before it as it was."""
    from .settings import export_root
    d = folder(slug, work)
    m = load(d / "meeting.json")
    transcript_data, speakers = load(d / "transcript.json"), load(d / "speakers.json")
    if not transcript_data:
        raise Refused("transcribe the meeting before exporting it")
    final = Path(target) if target else export_root(work) / "Meetings" / package_name(m)
    out = final.with_name(final.name + PARTIAL)
    shutil.rmtree(out, ignore_errors=True)  # a crashed export's
    (out / "audio").mkdir(parents=True)
    try:
        _write_package(d, m, transcript_data, speakers, final, out)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    if not m["tracks"]:  # a note: no sound, no audio folder
        shutil.rmtree(out / "audio", ignore_errors=True)
    old = final.with_name(final.name + ".old" + PARTIAL)
    if final.exists():
        shutil.rmtree(old, ignore_errors=True)
        final.rename(old)
    out.rename(final)
    shutil.rmtree(old, ignore_errors=True)
    pr = load(d / "proposals.json")
    items = pr["items"] if pr else []
    record = {"folder": str(final), "at": now_iso(), "items": len(items),
              "validated": sum(1 for i in items if i["status"] == "validated")}
    write(d / "exported.json", record)
    return record


PARTIAL = ".partial"  # a package being written: readers ignore a folder named so


def _write_package(d: Path, m: dict, transcript_data: dict, speakers: dict, final: Path, out: Path) -> None:
    """Every file of the package into `out`; the sound from the meeting's WAVs, or, once they are cleaned up, from the
    package already exported at `final`."""
    tracks = []
    for t in m["tracks"]:
        dst = out / "audio" / f"{t['id']}.m4a"
        src = d / "audio" / t["file"]
        before = final / "audio" / dst.name
        if src.exists():
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1", "-c:a", "aac",
                            "-b:a", AUDIO_BITRATE, str(dst)], check=True)
        elif before.exists():
            shutil.copy2(before, dst)
        else:
            raise Refused(f"the {t['id']} track is gone from the meeting (cleaned up?) and not in {final}")
        tracks.append({"id": t["id"], "file": f"audio/{dst.name}", "offset": t["offset"]})
    meta = {k: m[k] for k in ("id", "title", "description", "language", "started", "duration", "mode", "consent")}
    meta.update({k: m[k] for k in ("excerpt", "project") if m.get(k)})
    meta["made_by"] = {**m.get("made_by", {}), "exported": now_iso()}
    pr = load(d / "proposals.json")
    if pr:
        meta["made_by"]["proposer"] = pr.get("written_by")
    write(out / "meeting.json", {"format": FORMAT, **meta, "tracks": tracks})
    write(out / "transcript.json", {"format": "spark-transcript/1", "meeting": m["id"], "lines": [
        {**{k: l[k] for k in ("id", "start", "end", "track", "speaker", "text", "words")},
         "flags": l["flags"] + (["masked"] if health.masked(l) and "health" not in l["flags"] else [])}
        for l in transcript_data["lines"]]})
    write(out / "speakers.json", {"format": "spark-speakers/1", "meeting": m["id"], "speakers": [
        {k: s[k] for k in ("id", "name", "kind", "track", "seconds")} for s in speakers["speakers"]]})
    items = pr["items"] if pr else []
    write(out / "proposals.json", {"format": "spark-proposals/1", "meeting": m["id"],
                                   "written_by": pr.get("written_by") if pr else None,
                                   "model": pr.get("model") if pr else None, "items": items})
    (out / "summary.md").write_text(write_summary(d) if pr else (d / "summary.md").read_text()
                                    if (d / "summary.md").exists() else f"# {m['title']}\n")
    if (d / "notes.md").exists():
        shutil.copy2(d / "notes.md", out / "notes.md")
    (out / "README.md").write_text(README)


README = """# A meeting package (spark-meeting/1)

Made by Spark, on the computer it was recorded or imported on. Every JSON file says its format and version.

- meeting.json: the meeting (title, when, how long, the tracks, whether everyone was told it was recorded)
- audio/: the tracks, AAC. On a call, mic.m4a is our side and system.m4a the other side
- transcript.json: the lines, seconds from the meeting's start, each with its speaker and track. A line flagged
  "health" ties a person to their health or a disability: keep it out of anything shared
- speakers.json: the voices and the names a person gave them (no voiceprint)
- proposals.json: facts, decisions, actions, questions and people a model proposed, each citing its lines. Only
  items whose status is "validated" were checked by a person: treat the rest as unverified
- summary.md: for people
- notes.md (a note, mode "notes"): the text as it was written or dictated. A note has no audio, and its lines have no
  times (start, end and a cite's at are null)

The format: https://github.com/digital-bricks/spark/blob/main/docs/MEETING-PACKAGE.md
"""


def clean(work: Path, slug: str) -> dict:
    """Once exported: the WAVs and the voiceprints deleted (the package has the sound as AAC), the JSON kept."""
    d = folder(slug, work)
    if not (d / "exported.json").exists():
        raise Refused("export the meeting before cleaning it up")
    gone = []
    for p in list((d / "audio").glob("*.wav")) + list(d.glob("21-prints-*.json")) + list(d.glob("*-16k.wav")):
        gone.append(p.name)
        p.unlink()
    x = load(d / "exported.json")
    x["cleaned"] = now_iso()
    write(d / "exported.json", x)
    return {"deleted": gone}


def main_propose(slug: str) -> None:
    from . import propose
    propose.run(gemini.WORK, slug)


if __name__ == "__main__":
    sys.exit("python3 -m engine meeting …")
