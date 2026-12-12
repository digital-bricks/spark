"""settings: what the creator chooses once for every project, kept in work/_settings.json.

  transcriber     auto (Gemini, or whisper.cpp on this Mac without it), gemini, or whisper
  whisper_model   whisper.cpp's model: small, or base (smaller and quicker, more words wrong)
  max_pause       a pause longer than this (seconds) is shortened…
  keep_pause      …to this, in the first cut list of a new project
  export_folder   where export puts a project's folder when it is given none; null: Spark in Movies
  dub_lang        the language a dub goes into: fr, or en for a video in French
  dub_voice       the dub's narrator, one of Gemini's 30 voices (dub.VOICES); a dub keeps the voice it began with
  screen_font     the font of the creator's slides, a folder holding its files (its light, regular and bold
                  weights, found by name), so their screen text is redrawn in it; null: Roboto Condensed, bundled
  meeting_language  the language a new meeting is in, unless told (fr, en, auto)
  team            the names of the user's own people: Whisper is told them, "Who was this?" suggests them (names
                  only: no voiceprint)
  ollama_model    the local model that writes a meeting's proposals (propose.py), as Ollama names it
  room_relay      the lesson room's relay on the internet (https://…, a Cloudflare Worker), used only when
                  Spark Calls has no relay set (one relay); null: the relay on this Mac (rooms.py)
  room_lan        the relay on this Mac listens on the network, for a learner on the same Wi-Fi (plain http:
                  such a room is not end-to-end encrypted)
  room_keep_days  how long a lesson room's own folder (its keys, its raw log) stays on this Mac after its
                  pack is written: 7, 30, 90 or 365 days. The pack is not touched by it
  studios         the redesign's phase 2: which of Spark's two studios are on, a list of make (videos) and meet (calls,
                  lessons, webinars); [] keeps both off (recordings and their transcripts only). null: not chosen yet,
                  so the window asks on its first run and shows both until then. Switching one off hides it; nothing
                  is deleted

The window reads and changes them (GET and POST /settings); a job queued through the API without one of them
takes it from here (api.command), so a recording dropped on the window and one Claude imports are cut alike. Only
what the creator saved is passed on: an engine with no _settings.json runs every command with the CLI's own
defaults, and the CLI run by hand never reads this file, but for a dub's language and voice, which dub.py reads when it runs.
"""

import json
import os
import sys
from pathlib import Path

from . import whisper
from .ingest import TRANSCRIBERS, write
from .yt import KEEP_PAUSE, MAX_PAUSE

FILE = "_settings.json"  # the underscore keeps it out of the project list
DEFAULTS = {"transcriber": "auto", "whisper_model": whisper.MODEL, "max_pause": MAX_PAUSE, "keep_pause": KEEP_PAUSE,
            "export_folder": None, "dub_lang": "fr", "dub_voice": "Charon", "screen_font": None, "meeting_language": "fr", "team": [],
            "ollama_model": "gemma4:12b-it-qat", "room_relay": None, "room_lan": False, "room_keep_days": 30,
            "studios": None}
ROOM_KEEP_DAYS = (7, 30, 90, 365)  # the choices the window offers for a lesson room's own log
STUDIOS = ("make", "meet")  # in the order the window shows them
LONGEST_PAUSE = 5.0  # seconds: a "pause" longer than this is a stretch to cut by hand, not a setting


class Invalid(ValueError):
    pass


def saved(work: Path) -> dict:
    """What the creator chose, without the defaults; {} when nothing was, or the file is not one of ours."""
    try:
        found = json.loads((work / FILE).read_text())
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in found.items() if k in DEFAULTS} if isinstance(found, dict) else {}


def default_export() -> Path:
    """Spark in the user's videos folder (Movies on a Mac, Videos on Windows)."""
    return Path.home() / ("Videos" if sys.platform == "win32" else "Movies") / "Spark"


def export_root(work: Path) -> Path:
    """Where export puts a project's folder when it is given none: $SPARK_EXPORT (a scratch engine's, so a test
    never writes into the creator's own folder), else the setting, else Spark in the videos folder."""
    if found := os.environ.get("SPARK_EXPORT"):
        return Path(found).expanduser()
    if found := saved(work).get("export_folder"):
        return Path(found)
    return default_export()


def read(work: Path) -> dict:
    """The settings as they stand, each with its default where none was saved, and what the window needs to
    offer the choices: the transcribers, the Whisper models (whether each is downloaded), where export goes, the
    dub's languages and voices."""
    from . import dub  # dub reads publish, which reads this
    chosen = saved(work)
    return {"settings": {**DEFAULTS, **chosen}, "saved": sorted(chosen), "defaults": DEFAULTS,
            "transcribers": list(TRANSCRIBERS),
            "whisper_models": {name: {"mb": round(size / 1e6), "downloaded": whisper.model_path(name).exists()}
                               for name, (size, _) in whisper.MODELS.items() if name in whisper.RECORDING_MODELS},
            "export_root": str(export_root(work)), "export_default": str(default_export()),
            "room_keep_days": list(ROOM_KEEP_DAYS),
            "dub_languages": {code: name for code, (name, *_) in dub.LANGUAGES.items()}, "dub_voices": list(dub.VOICES)}


def seconds(name: str, value) -> float:
    if type(value) not in (int, float) or not 0 <= value <= LONGEST_PAUSE:
        raise Invalid(f"{name} must be a number of seconds from 0 to {LONGEST_PAUSE:g}")
    return round(float(value), 2)


def check(name: str, value, work: Path):
    """One setting as it will be saved; None puts it back to its default."""
    if value is None:
        return None
    match name:
        case "transcriber":
            if value not in TRANSCRIBERS:
                raise Invalid(f"transcriber must be one of {', '.join(TRANSCRIBERS)}")
        case "whisper_model":
            if value not in whisper.RECORDING_MODELS:
                raise Invalid(f"whisper_model must be one of {', '.join(whisper.RECORDING_MODELS)}")
        case "max_pause" | "keep_pause":
            return seconds(name, value)
        case "dub_lang":
            from .dub import LANGUAGES  # dub reads publish, which reads this
            if value not in LANGUAGES:
                raise Invalid(f"dub_lang must be one of {', '.join(LANGUAGES)}")
        case "dub_voice":
            from .dub import VOICES
            if value not in VOICES:
                raise Invalid(f"dub_voice must be one of Gemini's voices: {', '.join(VOICES)}")
        case "meeting_language":
            if value not in ("fr", "en", "auto"):
                raise Invalid("meeting_language must be one of fr, en, auto")
        case "team":
            if not isinstance(value, list) or not all(isinstance(n, str) for n in value):
                raise Invalid("team must be a list of names")
            names = []
            for n in value:
                if n.strip() and n.strip() not in names:
                    names.append(n.strip()[:80])
            if len(names) > 50:
                raise Invalid("team: at most 50 names")
            return names
        case "ollama_model":
            if not isinstance(value, str) or not value.strip() or len(value) > 100 or any(c.isspace() for c in value.strip()):
                raise Invalid("ollama_model must be a model's name as Ollama gives it (gemma4:12b-it-qat)")
            return value.strip()
        case "room_relay":
            import re
            if not isinstance(value, str) or not re.fullmatch(r"https://[\w.-]+(:\d+)?(/[\w./-]*)?", value.strip()):
                raise Invalid("room_relay must be an https:// address (the relay's), or null for the one on this Mac")
            return value.strip().rstrip("/")
        case "room_lan":
            if not isinstance(value, bool):
                raise Invalid("room_lan must be true or false")
        case "room_keep_days":
            if type(value) is not int or value not in ROOM_KEEP_DAYS:
                raise Invalid(f"room_keep_days must be one of {', '.join(map(str, ROOM_KEEP_DAYS))}")
        case "studios":
            if not isinstance(value, list) or not all(v in STUDIOS for v in value):
                raise Invalid(f"studios must be a list of {' and '.join(STUDIOS)} ([] for neither)")
            return [v for v in STUDIOS if v in value]
        case "screen_font":
            if not isinstance(value, str):
                raise Invalid("screen_font must be the path of a folder holding the slides' font")
            if not value.strip():
                return None
            folder = Path(value.strip()).expanduser()
            if not folder.is_absolute() or not folder.is_dir():
                raise Invalid(f"screen_font must be the full path of a folder, not {value!r}")
            from .screen import font_files  # screen reads the settings
            try:
                font_files(folder)
            except SystemExit as exc:
                raise Invalid(str(exc)) from None
            return str(folder.resolve())
        case "export_folder":
            if not isinstance(value, str):
                raise Invalid("export_folder must be a path")
            if not value.strip():
                return None
            folder = Path(value.strip()).expanduser()
            if not folder.is_absolute():
                raise Invalid(f"export_folder must be a full path, not {value!r}")
            folder = folder.resolve()
            if folder.is_relative_to(work.resolve()):
                raise Invalid("export_folder must be outside Spark's work folder")
            if folder.exists() and not folder.is_dir():
                raise Invalid(f"{folder} is a file, not a folder")
            return str(folder)
        case _:
            raise Invalid(f"no setting {name!r}: {', '.join(DEFAULTS)}")
    return value


def update(work: Path, changes) -> dict:
    """Some settings changed, all or none: null puts one back to its default. Returns read()."""
    if not isinstance(changes, dict) or not changes:
        raise Invalid("the settings to change, as an object: " + ", ".join(DEFAULTS))
    chosen = saved(work)
    for name, value in changes.items():
        if (value := check(name, value, work)) is None:
            chosen.pop(name, None)
        else:
            chosen[name] = value
    pauses = {**DEFAULTS, **chosen}
    if pauses["keep_pause"] > pauses["max_pause"]:
        raise Invalid(f"keep_pause ({pauses['keep_pause']:g} s) must not be longer than max_pause "
                      f"({pauses['max_pause']:g} s): a pause is shortened to it, never lengthened")
    write(work / FILE, chosen)
    return read(work)
