"""api: the engine over HTTP on 127.0.0.1, for the app's window and the MCP.

    python3 -m engine serve [--port 0] [--stop-with-stdin]

On start it prints one line of JSON, {"port", "token", "pid"}, for the shell that
launched it, and writes the same to work/_engine.json (readable by this user
only) for the MCP, which Claude Desktop starts and which has no other way to
find it. Every request carries the token, new at each launch: as
`Authorization: Bearer <token>`, or as `?token=` where no header can be set
(a <video src>). A Host other than 127.0.0.1 or localhost is refused, so a web
page cannot reach the engine by pointing a domain name at this machine.

A job is one CLI command (`yt`, `ingest`, `render`) run as a child process, so the CLI and
the API cannot disagree; what it is not told and the creator chose in the settings (the transcriber,
the pauses) is added to its command line, and cancelling stops everything the job started, ffmpeg
included. One job runs at a time, the others wait in order: the encoder and the
Gemini allowance are not things to share. Every stage writes a file and is
skipped when the file exists, so a cancelled or failed job is run again, and
picks up at the first stage not done.

  GET  /status                        when the MCP last called (it says so in X-Spark-Client: mcp)
  GET  /activity?item=                what Claude changed through the MCP, latest first, in plain words ("Claude made
                                      a Short"), all of it or one item's (activity.py)
  GET  /settings                      the transcriber, the Whisper model, the pauses, the export folder, and the
                                      choices for each (settings.py)
  POST /settings {name: value…}       some of them changed, all or none; null puts one back to its default
  GET  /projects                      the folders in work/, with the stages done and their numbers
  GET  /projects/<slug>               one, with its numbers, its Shorts (each with its text and cover) and its jobs
  GET  /projects/<slug>/files/<name>  a file of the project (Range, for video)
  GET  /projects/<slug>/transcript    segments with roles, how much the cut keeps (?start=&end=, seconds)
  GET  /projects/<slug>/cut           the cut list, 04-edit.json
  POST /projects/<slug>/cut {"ops"}   edit it: the operations of cut.py, all or nothing
  GET  /projects/<slug>/frame?t=      a JPEG (&source=screen|camera|full, &crop=x,y,w,h, &width=)
  GET  /projects/<slug>/sheet         a contact sheet: ?times=1,2,3, or ?every=30&start=&end=; &source=
  POST /projects/<slug>/captions {"lang"?}  SRT and VTT from the transcript, retimed to the cut (publish.py)
  GET  /projects/<slug>/metadata      the title, description, tags and chapters saved, and whether the cut changed since
  POST /projects/<slug>/metadata {"title", "description", "tags", "chapters"}  checked against YouTube's rules, saved
  POST /projects/<slug>/teaser {"ranges", "speed"?, "zoom"?, "source"?, "label"?}  the cold open saved in the cut list
                                      (the final plays it first) and teaser.mp4 queued: 201, the teaser and the job;
                                      {"remove": true} takes it out (extras.py)
  POST /projects/<slug>/short {"start", "end", "of"?, "layout"?, "crop"?, "camera"?, "captions"?}  a 1080×1920 Short
                                      checked and queued: 201, what it is made of and the job; {"remove": "<file>"}
                                      deletes one (its video, its record, a part left by a render stopped), refused
                                      while a job makes it: 200, the Shorts left
  GET  /projects/<slug>/shorts        each Short, its title, description and tags, the cover asked for and
                                      the one drawn
  POST /projects/<slug>/shorts/<file> {"title", "description"?, "tags"?}  a Short's text checked against YouTube's
                                      rules and saved in its record, <short>.json (publish.py)
  POST /projects/<slug>/shorts/<file>/cover {"top"?, "bottom"?, "pill"?, "screen"?, "face"?, "layout"?}  a Short's
                                      cover, 1080×1920, checked, saved in its record and drawn by a job: 201, the cover
                                      (each part's place resolved), its file and the job (covers.py)
  GET  /projects/<slug>/shorts/<file>/cover  the Short's cover drawn, 540×960, as a JPEG
  POST /projects/<slug>/end-screen {"label"?, "length"?}  the end screen saved in the cut list (the final plays it
                                      over its last seconds) and end-screen.mp4 queued: 201, the end screen and the
                                      job; {"remove": true} takes it out
  POST /projects/<slug>/cover {fields…, "layout"?, "variants"?}  1 to 3 covers checked, saved as cover.json, and drawn
                                      by a job: 201, the covers (each part's place resolved) and the job (covers.py)
  GET  /projects/<slug>/cover         for the composer: the covers as cover.json has them, each part's place
                                      and the face's crop resolved, the ones drawn, a blank one, the limits
  GET  /projects/<slug>/covers        the covers drawn, side by side on one JPEG
  POST /projects/<slug>/export {"folder"?}  the final, its captions, description, title, tags and Shorts (each with
                                      its text, <short>.txt, and its cover) copied to a
                                      folder (default <slug> in the settings' export folder); refused when the final or the
                                      chapters are not of the cut as it stands (publish.py)
  POST /projects/<slug>/clean         once exported, its video, sound and pictures deleted, its JSON and text
                                      kept; refused while a job of it waits or runs, or what was exported is not in
                                      the export's folder as it was copied (publish.clean)
  POST /projects/<slug>/dub {"lang"?, "until"?, "again"?}  the final's script in another language (the
                                      settings' dub_lang unless told), timed on its sound and translated, then a stop
                                      for review: 201 and the job (dub.py)
  GET  /projects/<slug>/dub/<lang>    the dub: its script line by line, the lines over budget or still to voice, its
                                      voice, whether the final changed since, its files
  POST /projects/<slug>/dub/<lang> {"lines": [{"id", "dub"?, "keep"?, "mute"?}]}  the script corrected, all or none
  POST /projects/<slug>/dub/<lang>/speak {"voice"?, "revoice"?, "subtitled"?}  voiced, assembled and put on the
                                      final (subtitled: its captions drawn on a copy too): 201, the job
  POST /projects/<slug>/screen {"lang"?, "again"?}  the text on the final's slides found, measured, timed and
                                      translated (the settings' dub_lang unless told), then a stop for review: 201
                                      and the job (screen.py)
  GET  /projects/<slug>/screen/<lang> the screen text: each block, what it says, its translation, whether it is
                                      translated (if not, why), when it shows, whether it must shrink; the stills
                                      and when they were made (stills_made: a still made again keeps its name)
  POST /projects/<slug>/screen/<lang> {"blocks": [{"id", "translation"?, "translate"?, "weight"?}]}  corrected, all
                                      or none, and kept on the block's text so a detect made again keeps them
  POST /projects/<slug>/screen/<lang>/render {"stills"?}  drawn on the final (<slug>.<lang>.screen.mp4, with the
                                      dub's sound when there is one of this final), or one still a block's
                                      appearance (stills: true): 201, the job
  GET  /projects/<slug>/screen/<lang>/stills/<file>  one of those stills (JPEG)
  meetings (meetings.py), in work/_meetings/:
  GET  /meetings                      the meetings, newest first, and the recording if one is running
  GET  /meetings/status               what a meeting can use here: the recorder, the voice tools, the local model
  POST /meetings {"title", "description"?, "language"?, "mode": call|room, "told_everyone": true}  a meeting made
                                      and its recording started (the tick is required: Code pénal art. 226-1): 201
  POST /meetings/import {"path", "title"?, "description"?, "language"?, "start"?, "end"?, "project"?, "transcribe"?}
                                      an audio file copied in and transcribed on this Mac: 201, the meeting and the
                                      job. start/end (seconds or "1:02:30"): only that part is copied, the rest never
                                      enters Spark. "transcribe": false copies it and waits (the window's "Which part?")
  POST /meetings/call {"folder", "title"?, "description"?, "language"?, "project"?}  a Spark call's recording (the
                                      shell's folder: rec.json, mic.webm, system.webm) as a two-track
                                      meeting, mode call, its transcription queued: 201 and the job
  POST /meetings/notes {"title", "text", "language"?, "description"?, "project"?, "dictated"?: true|"partly"}  a meeting from notes
                                      written or dictated after a call that was not recorded (mode notes, no sound):
                                      its lines are the text's paragraphs and list items, with no time; 201
  POST /meetings/<slug>/notes {"text", "dictated"?}  a note's text changed (409-like refusal once it has proposals)
  POST /dictate?language=fr&title=    the body a few minutes of sound (WebM, any type ffmpeg reads): {"text", "seconds",
                                      "language"} by whisper on this computer; the sound is deleted at once
  GET  /meetings/<slug>               one: its tracks, voices, stage, items, jobs, the recording's levels
  POST /meetings/<slug>/stop          the recording stopped, its tracks lined up, the transcription queued: 200 and the job
  POST /meetings/<slug>/transcribe {"again"?, "start"?, "end"?}  transcribe (again): the job. With start/end, an
                                      imported file not yet transcribed is first cut to that part (meetings.part)
  POST /meetings/<slug>/about {"title"?, "description"?, "project"?}  what a person may change at any time; project
                                      is {"name", "id"?} (id: the project's id in a task manager, when it has one), or null; a name
                                      alone takes the todo list's id for that name (<work>/_projects.json, written by the
                                      shell); a name it does not know is kept, and the answer lists the names it knows
  GET  /meetings/<slug>/transcript    lines and turns (?start=&end=, ?speaker=, ?masked=1: what a model may read)
  POST /meetings/<slug>/speakers {"ops"}  the voices named, merged, split, a line moved (meetings.edit_speakers)
  POST /meetings/<slug>/lines {"ops"}     a line masked or unmasked for the model (health.py)
  POST /meetings/<slug>/propose       the summary and proposals by the local model: the job (409 without Ollama)
  GET  /meetings/<slug>/proposals     the items and the summary
  POST /meetings/<slug>/proposals {"ops"}  validated, edited, rejected, added (meetings.edit_proposals)
  GET  /meetings/<slug>/audio/<track> a track as recorded (Range), for "Who was this?"
  POST /meetings/<slug>/export {"folder"?}  the meeting package (docs/MEETING-PACKAGE.md)
  POST /meetings/<slug>/clean         once exported: the WAVs and the voiceprints deleted
  The redesign's phase 5, the Library (library.py):
  GET  /library?kind=                 every recording and note in one list, newest first: session (a Spark call,
                                      lesson or webinar), meeting, import (audio, or a Make project's recording), note
  GET  /library/search?q=             every word of q, accents and case aside, in every transcript and note: each hit's
                                      item, its second and its line
  GET  /notes                         the notes; POST /notes {"title"?, "text"} one made: 201
  POST /notes/<id> {"title"?, "text"?}  changed; POST /notes/<id>/delete  deleted
  the lesson room (rooms.py), in work/_rooms/:
  GET  /rooms                         the rooms, newest first
  POST /rooms {"title", "learner"?, "lan"?, "relay"?}  a room made (the relay started if it is this Mac's): 201, its learner's
                                      link and its trainer page (open that in a browser, with ?token=)
  GET  /rooms/<slug>                  one: its tabs, its learner's link, its pack once written
  GET  /rooms/<slug>/trainer.json     what the trainer's page needs, the keys included
  GET  /rooms/<slug>/share            whether its pack can be shared with the learner, and whether it is
  POST /rooms/<slug>/share {"days"?: 7|30|90, "sound"?}  the pack sealed and put on the lesson's relay for its learner:
                                      the same link opens it; the call's sound only with sound: true
  POST /rooms/<slug>/unshare          revoke: the shared pack deleted on the relay
  POST /rooms/<slug>/tabs {"title"?, "html" | "path" | "file" | "youtube", "show"?}  a tab: a page (from a file: what
                                      it loads from beside it put inside it), or a picture, a sound, a film or a PDF
                                      (path, or file {name, data: base64}) in a page of its own, or a YouTube video
                                      (youtube: its link); the trainer's page opens it within 2 s, and shows it unless
                                      show is false: 201, the tab
  POST /rooms/<slug>/log {"records"}  the trainer's page's log (rrweb events and the rest), appended
  POST /rooms/<slug>/end {"meeting"?, "audio"?}  the lesson ended and its pack written (meeting: a meeting's slug,
                                      "auto" (the default: the one recorded over the lesson) or null; audio: the
                                      call's sound in the pack, default true): the pack's folder and its preview
  GET  /rooms/<slug>/pack             the pack as it was written: each tab's answers, final state and ink, the notes
  POST /rooms/<slug>/pack {"meeting"?, "audio"?}  the pack written again (a meeting recorded since, say)
  POST /rooms/<slug>/delete {"pack"?} the room's folder deleted, its pack too when pack is true
  GET  /rooms/<slug>/live             the lesson so far (its log as saved): answers by tab, the mistakes, notes,
                                      the tab shown, who has control; with several learners, each one's answers
                                      and mistakes by name (learners) and who is here
  POST /rooms/<slug>/analysis {"learner"?, "learners"?, "trainer"?, "language"?}  Claude's notes on the lesson
                                      (Markdown): the learner's (the group's) go into the pack (its Lesson notes), each
                                      of learners' ({name: notes}) under that name, the trainer's beside it; the pack
                                      written again if it was
  calls planned with Claude (plans.py), in work/_calls/:
  POST /calls {"title", "learner"?, "starts"?, "lesson"?}  a planned call and its lesson (on Spark Calls' relay; none
                                      with lesson: false), starting at starts (at most a week ahead): 201; its link
                                      comes when the shell has made it (it asks GET /calls/asks every 2 s)
  GET  /calls                         the planned calls, newest first; GET /calls/<id> one, with its lesson's tabs;
                                      ?wait=<s> (at most 30) waits for its link or the shell's error (another app)
  POST /calls/<id>/start              the shell opens its window, its lesson ready
  POST /calls/<id>/delete             a past one off the list: the plan and its lesson room (its pack is kept)
  GET  /calls/asks, POST /calls/<id> {"link", "expires"} | {"started": true} | {"error"}  the shell's side
  Webinars (webinars.py), in work/_webinars/:
  POST /webinars {"title", "starts"?, "email"?, "record"?}  a webinar: 201; its links come when the shell has made it
  GET  /webinars, GET /webinars/<id>  planned and past webinars (never their keys)
  POST /webinars/<id>/start           the shell opens the host's window
  GET  /webinars/<id>/live            what is going on (the host's window posts it every 2 s)
  GET  /webinars/<id>/pack, POST /webinars/<id>/pack  its pack (written again with POST)
  POST /webinars/<id>/share {"days", "sound"?}, POST /webinars/<id>/unshare  the replay, sealed, on the relay
  GET  /webinars/asks, POST /webinars/<id> {"link", "panel_link", "expires", "host_key"} | {"started"} | {"error"},
  POST /webinars/<id>/live {"live", "events", "final"?, "registrants"?}   the shell's side
  Without the token (each checks its own key, and the Host: the trainer's page is 127.0.0.1's, a tab's localhost's):
  GET  /rooms/<slug>/trainer          the trainer's page (it reads the token from ?token= and keeps it for the tab)
  GET  /rooms/<slug>/t/<tab_key>/<n>/page.html  a tab's page, room/web/shim.js on top (localhost only)
  GET  /rooms/<slug>/p/<pack_key>/<file>        the pack's files, to preview replay.html (127.0.0.1 only)
  GET  /room/web/<file>, /room/shim.js          the room's own scripts
  POST /jobs {"kind", "args"}         queue a job: 201 and the job
  GET  /jobs                          this launch's jobs, without their logs
  GET  /jobs/<id>[?since=n]           one job and its log from line n
  POST /jobs/<id>/cancel              stop it, queued or running

A job: {id, kind, args, slug, state (queued, running, done, failed, cancelled),
stage (from the CLI's "[signals]", "[transcribe]"… lines), progress (0–1 while a
render runs or a stage goes part by part, otherwise null), line (the last thing it said), outputs (the files
it wrote, from its "-> path" lines), error, created, started, ended}, plus {log, next} when one job is asked for: poll with
?since=<next> for the lines not seen yet. Jobs last as long as the server; the
files in work/ are what lasts.
"""

import hmac
import json
import math
import mimetypes
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import activity, covers, cut, dub, extras, gemini, library, meetings, plans, propose, publish, recorder, rooms, screen, settings, voices, webinars, yt
from .ingest import ROOT, write  # ROOT: where `python3 -m engine` is run from

STOP_GRACE = 5.0      # seconds between asking a job to stop and killing it
LOG_LINES = 2000      # lines kept per job; ffmpeg's progress lines are not kept, only the last one
MAX_BODY = 1 << 20    # bytes
DICTATE_MAX = 60_000_000  # bytes of a dictation's sound: about half an hour of Opus
MAX_TAB_BODY = 21 << 20  # a lesson tab's file in base64 (rooms.MAX_FILE), or a page of 15 MB with its JSON escapes
CHUNK = 1 << 16       # bytes per read, from a job and from a file being served


def dictated_of(body: dict) -> bool | str:
    """A note's "dictated": true (all of it), "partly" (some typed too), else not."""
    d = body.get("dictated")
    return "partly" if d == "partly" else d is True


# What a job may ask of the CLI: each command's first argument (a video, or a project), then its options.
KINDS = {
    "yt": ("video", {"slug": str, "model": str, "until": float, "camera_left": bool, "draft": bool,
                     "max_pause": float, "keep_pause": float, "no_render": bool, "transcriber": str,
                     "whisper_model": str}),
    "ingest": ("video", {"slug": str, "whisper_model": str, "model": str, "start_at": float, "until": float,
                         "transcriber": str}),
    "render": ("slug", {"draft": bool, "start": float, "end": float}),
    # extras.py: the teaser and the end screen are saved in the cut list first (POST …/teaser, …/end-screen), a Short
    # is checked first (POST …/short), so the AI hears what is wrong before a job is queued.
    "teaser": ("slug", {}),
    "short": ("slug", {"start": float, "end": float, "of": str, "layout": str, "crop": str, "camera": str,
                       "no_captions": bool}),
    "end-screen": ("slug", {}),
    "cover": ("slug", {}),  # covers.py: cover.json saved first (POST …/cover)
    "short-cover": ("slug", {"file": str}),  # covers.py: the Short's record has its cover first (POST …/shorts/<file>/cover)
    "dub": ("slug", {"lang": str, "until": float, "again": bool}),  # dub.py; the language and voice from the settings
    "dub-speak": ("slug", {"lang": str, "voice": str, "revoice": bool, "subtitled": bool}),
    "screen": ("slug", {"lang": str, "again": bool}),  # screen.py; the language from the settings
    "screen-render": ("slug", {"lang": str, "stills": bool, "until": float}),
    # meetings.py, propose.py: a meeting is made (POST /meetings, /meetings/import) before its job is queued
    "meeting": ("meeting", {"again": bool}),
    "meeting-propose": ("meeting", {}),
}
# Each stage and the file that says it is done (yt.py, ingest.py); the final video is <slug>.mp4.
STAGES = {"preamble": "01-preamble.json", "signals": "01-signals.json", "transcript": "02-transcript.json",
          "codewords": "03-codewords.json", "ingest": "03-ingest.json", "edit": "04-edit.json", "draft": "draft.mp4"}

STAGE_LINE = re.compile(r"^\[([\w-]+)\]")
FFMPEG_TIME = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")
RENDER_LENGTH = re.compile(r", ([\d.]+) s$")  # "[render] draft.mp4, 24 pieces, 610.2 s"
OUTPUT = re.compile(r"^\s+-> (.+)$")
PART = re.compile(r"^\s+part (\d+) of (\d+)\b")  # "  part 2 of 3: …": a stage without ffmpeg's clock


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def is_name(name: str) -> bool:
    """One file or folder name in work/: never a path, never hidden, never the engine's own (_usage.jsonl)."""
    return bool(name) and not name.startswith((".", "_")) and not any(c in name for c in "/\\\0")


def typed(name: str, value, want: type):
    if want is float and type(value) in (int, float):
        if not math.isfinite(value) or value < 0:
            raise Refused(400, f"{name} must be a number of seconds, 0 or more")
        return float(value)
    if type(value) is want:
        return value
    raise Refused(400, f"{name} must be {dict(str='text', bool='true or false', float='a number')[want.__name__]}")


def command(kind: str, args: dict, work: Path) -> tuple[list[str], str, dict]:
    """The CLI line for a job, its project and its arguments, checked. Values go as `--name=value`,
    so none is ever read as a flag of its own."""
    if kind not in KINDS:
        raise Refused(400, f"no job {kind!r}: one of {', '.join(KINDS)}")
    if not isinstance(args, dict):
        raise Refused(400, "args must be an object")
    first, options = KINDS[kind]
    spec = {first: str, **options}
    clean = {}
    for name, value in args.items():
        if name not in spec:
            raise Refused(400, f"{kind} takes no {name!r}: {', '.join(spec)}")
        clean[name] = typed(name, value, spec[name])
    for name, value in settings.saved(work).items():
        if name in options and name not in clean:
            clean[name] = value
    if clean.get("keep_pause", yt.KEEP_PAUSE) > clean.get("max_pause", yt.MAX_PAUSE):
        raise Refused(400, "keep_pause must not be longer than max_pause")
    if first not in clean:
        raise Refused(400, f"{kind} needs a {first}")
    if first == "meeting":
        if not meetings.is_slug(clean["meeting"]) or not (meetings.root(work) / clean["meeting"] / "meeting.json").exists():
            raise Refused(404, f"no meeting {clean['meeting']!r}")
        argv = [sys.executable, "-u", "-m", "engine", kind, clean["meeting"]] + (["--again"] if clean.get("again") else [])
        return argv, clean["meeting"], clean
    if first == "video":
        video = Path(clean["video"]).expanduser()
        if not video.is_absolute():
            raise Refused(400, "video must be an absolute path")
        if not video.is_file():
            raise Refused(400, f"no such file: {video}")
        clean["video"] = str(video.resolve())
        clean["slug"] = clean.get("slug") or video.stem
    if not is_name(clean["slug"]):
        raise Refused(400, f"slug {clean['slug']!r} is not a folder name")
    if first == "slug" and not (work / clean["slug"] / "04-edit.json").exists():
        raise Refused(404, f"no cut list in {clean['slug']!r} yet")
    argv = [sys.executable, "-u", "-m", "engine", kind, clean[first]]
    for name, value in clean.items():
        if name == first or value is False:
            continue
        flag = "--" + name.replace("_", "-")
        argv.append(flag if value is True else f"{flag}={value}")
    return argv, clean["slug"], clean


def stop(proc: subprocess.Popen) -> None:
    """The job's whole process group asked to stop (ffmpeg with it), then made to."""
    if proc.poll() is not None:
        return
    if os.name == "nt":  # untested until HC-007c: /T takes the tree, as the process group does below
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        proc.wait()
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(STOP_GRACE)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    except ProcessLookupError:
        pass


# --------------------------------------------------------------------------
# 1. the jobs
# --------------------------------------------------------------------------

class Job:
    def __init__(self, kind: str, args: dict, slug: str, argv: list[str]):
        self.id = secrets.token_hex(4)
        self.kind, self.args, self.slug, self.argv = kind, args, slug, argv
        self.state = "queued"
        self.stage = self.progress = self.error = self.started = self.ended = None
        self.line = ""
        self.log: list[str] = []
        self.dropped = 0          # lines let go from the front of the log
        self.length = None        # seconds the render will last, for its progress
        self.outputs: list[str] = []
        self.created = time.time()
        self.proc: subprocess.Popen | None = None

    def view(self, since: int | None = None) -> dict:
        out = {k: getattr(self, k) for k in ("id", "kind", "args", "slug", "state", "stage", "progress", "line",
                                             "outputs", "error", "created", "started", "ended")}
        if since is not None:
            out["log"] = self.log[max(since - self.dropped, 0):]
            out["next"] = self.dropped + len(self.log)
        return out

    def hear(self, line: str) -> None:
        """One line from the job: a stage starting, ffmpeg's progress, or something to keep."""
        line = line.rstrip()
        if not line.strip():
            return
        self.line = line
        if line.startswith(("frame=", "size=")):
            if self.length and (m := FFMPEG_TIME.search(line)):
                h, m_, s = m.groups()
                self.progress = round(min((int(h) * 3600 + int(m_) * 60 + float(s)) / self.length, 1.0), 3)
            return
        if m := STAGE_LINE.match(line):
            self.stage, self.progress = m.group(1), None
            if self.stage == "render" and (n := RENDER_LENGTH.search(line)):
                self.length = float(n.group(1)) or None
                self.progress = 0.0 if self.length else None
        if (m := PART.match(line)) and int(m.group(2)):
            self.progress = round((int(m.group(1)) - 1) / int(m.group(2)), 3)
        if m := OUTPUT.match(line):
            path = Path(m.group(1))
            self.outputs.append(str(path if path.is_absolute() else ROOT / path))
        self.log.append(line)
        if len(self.log) > LOG_LINES:
            n = len(self.log) - LOG_LINES // 2
            del self.log[:n]
            self.dropped += n

    def pump(self) -> None:
        """The job's output, line by line as it comes; ffmpeg ends its progress lines with \\r."""
        buf = b""
        while chunk := self.proc.stdout.read1(CHUNK):
            *lines, buf = re.split(rb"[\r\n]", buf + chunk)
            for raw in lines:
                self.hear(raw.decode("utf-8", "replace"))
        self.hear(buf.decode("utf-8", "replace"))


class Jobs:
    """The queue: jobs in the order they came, one at a time, each a child process."""

    def __init__(self, work: Path, make=command):
        self.work, self.make = work, make
        self.jobs: dict[str, Job] = {}
        self.cond = threading.Condition()
        self.closed = False
        threading.Thread(target=self.worker, name="jobs", daemon=True).start()

    def add(self, kind: str, args: dict) -> Job:
        argv, slug, clean = self.make(kind, args, self.work)
        job = Job(kind, clean, slug, argv)
        with self.cond:
            self.jobs[job.id] = job
            self.cond.notify()
        return job

    def get(self, job_id: str) -> Job:
        if job_id not in self.jobs:
            raise Refused(404, f"no job {job_id!r}")
        return self.jobs[job_id]

    def queued(self) -> Job | None:
        return next((j for j in self.jobs.values() if j.state == "queued"), None)

    def worker(self) -> None:
        while True:
            with self.cond:
                while not self.closed and not (job := self.queued()):
                    self.cond.wait()
                if self.closed:
                    return
                job.state, job.started = "running", time.time()
                try:  # under the lock, so a cancel sees either a queued job or a running one with its process
                    job.proc = self.spawn(job)
                except OSError as exc:
                    job.state, job.error, job.ended = "failed", str(exc), time.time()
                    continue
            job.pump()
            job.proc.stdout.close()
            code = job.proc.wait()
            with self.cond:
                job.ended = time.time()
                if job.state == "running":
                    job.state = "done" if code == 0 else "failed"
                    if code:
                        job.error = job.log[-1] if job.log else f"exit {code}"

    def spawn(self, job: Job) -> subprocess.Popen:
        env = {**os.environ, "SPARK_WORK": str(self.work), "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        return subprocess.Popen(job.argv, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, **group)

    def cancel(self, job_id: str) -> Job:
        job = self.get(job_id)
        with self.cond:
            if job.state not in ("queued", "running"):
                return job
            was, job.state = job.state, "cancelled"
            if was == "queued":
                job.ended = time.time()
                return job
        stop(job.proc)
        return job

    def close(self) -> None:
        """No more jobs; the running one stopped, so nothing outlives the engine."""
        with self.cond:
            self.closed = True
            self.cond.notify()
            running = [j for j in self.jobs.values() if j.state == "running"]
        for job in running:
            job.state = "cancelled"
            stop(job.proc)


# --------------------------------------------------------------------------
# 2. the projects
# --------------------------------------------------------------------------

def project(d: Path) -> dict:
    files = sorted(p.name for p in d.iterdir() if p.is_file() and is_name(p.name))
    stages = {stage: name in files for stage, name in STAGES.items()}
    stages["final"] = f"{d.name}.mp4" in files
    modified = max([d.stat().st_mtime] + [(d / f).stat().st_mtime for f in files])
    return {"slug": d.name, "stages": stages, "files": files, "modified": modified}


def summary(d: Path) -> dict:
    """The numbers the app shows before anything is opened: the recording, the transcript, the cut."""
    out = {}
    try:
        if (p := d / "01-signals.json").exists():
            s = json.loads(p.read_text())
            out["recording"] = {**{k: s[k] for k in ("duration", "fps", "width", "height")},
                                "camera": s["layout"]["camera"] is not None}
        if (p := d / "02-transcript.json").exists():
            segments = json.loads(p.read_text())
            # Who transcribed it: "gemini", "whisper", or both when Gemini was lost part way;
            # a transcript from before HC-016 has no "by", and only Gemini wrote those.
            out["segments"] = len(segments)
            out["transcriber"] = "+".join(sorted({s.get("by", "gemini") for s in segments}))
        if (p := d / "04-edit.json").exists():
            e = json.loads(p.read_text())
            out["edit"] = {**e["stats"], "pieces": len(e["pieces"]), "flags": e["flags"]}
            try:  # the final's length, teaser and all (the panel's Short is placed on it)
                out["edit"]["length"] = round(publish.final_length(publish.timeline(e)), 2)
            except (KeyError, TypeError, ValueError):
                pass
            # Whether draft.mp4 is this cut: it was rendered from the graph written beside it (yt.stage_render).
            graph = d / "draft-filter.txt"
            if (d / "draft.mp4").exists() and graph.exists() and (q := d / "01-signals.json").exists():
                try:
                    out["draft"] = {"current": graph.read_text() == yt.whole_graph(json.loads(q.read_text()), e, True)}
                except (KeyError, TypeError, ValueError):
                    pass  # a cut list the renderer would refuse: the window says nothing rather than hide the rest
        if (p := d / publish.EXPORTED).exists():
            x = json.loads(p.read_text())
            out["exported"] = {k: x[k] for k in ("folder", "at", "cleaned") if k in x}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        out["unreadable"] = str(exc)  # a file being edited by hand
    # The dubs: each language begun, how far it got, and whether it is of the final as it stands; said
    # whatever else could not be read.
    try:
        dubs = {lang: {"script": (dub.folder(d, lang) / "02-script.json").exists(),
                       "dubbed": (d / f"{d.name}.{lang}.mp4").exists(), "stale": dub.stale(d, lang)}
                for lang in dub.LANGUAGES if (dub.folder(d, lang) / "00-source.json").exists()}
        if dubs:
            out["dubs"] = dubs
        # The screen text, likewise.
        screens = {lang: {"review": (screen.folder(d, lang) / "10-slides.json").exists(),
                          "rendered": (d / f"{d.name}.{lang}.screen.mp4").exists(), "stale": screen.stale(d, lang)}
                   for lang in dub.LANGUAGES if (screen.folder(d, lang) / "00-source.json").exists()}
        if screens:
            out["screens"] = screens
    except (OSError, ValueError, KeyError) as exc:
        out["unreadable"] = str(exc)
    return out


def projects(work: Path) -> list[dict]:
    if not work.is_dir():
        return []
    found = [{**project(d), "summary": summary(d)} for d in work.iterdir() if d.is_dir() and is_name(d.name)]
    return sorted(found, key=lambda p: p["modified"], reverse=True)


def number(query: dict, key: str) -> float | None:
    if key not in query:
        return None
    try:
        value = float(query[key][0])
    except ValueError:
        raise Refused(400, f"{key} must be a number")
    if not math.isfinite(value) or value < 0:
        raise Refused(400, f"{key} must be 0 or more")
    return value


def whole_numbers(query: dict, key: str, count: int) -> list[int] | None:
    if key not in query:
        return None
    parts = query[key][0].split(",")
    if len(parts) != count or not all(p.strip().isdigit() for p in parts):
        raise Refused(400, f"{key} must be {count} whole numbers, separated by commas")
    return [int(p) for p in parts]


def sheet_times(query: dict, signals: dict) -> list[float]:
    """?times=1,2.5,30, or ?every=30 from ?start= (0) to ?end= (the end), at most cut.MAX_SHEET of them."""
    if "times" in query:
        try:
            return [float(t) for t in query["times"][0].split(",")]
        except ValueError:
            raise Refused(400, "times must be seconds, separated by commas")
    every = number(query, "every")
    if not every:
        raise Refused(400, "times=…, or every=… seconds")
    start, end = number(query, "start") or 0.0, number(query, "end") or signals["duration"]
    count = int((min(end, signals["duration"]) - start) / every - 1e-9) + 1
    if count > cut.MAX_SHEET:
        raise Refused(400, f"{count} frames: at most {cut.MAX_SHEET} on a sheet; take a longer `every` or a shorter stretch")
    return [round(start + i * every, 3) for i in range(max(count, 1))]


# --------------------------------------------------------------------------
# 3. the server
# --------------------------------------------------------------------------

class Engine(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, work: Path, token: str = "", make=command):
        super().__init__(("127.0.0.1", port), Handler)
        self.work = work
        self.token = token or secrets.token_urlsafe(32)
        self.jobs = Jobs(work, make)
        self.recorder = recorder.Recorder(work)
        self.relay = rooms.Relay()  # the lesson room's relay on this Mac, started by the first room
        self.editing = threading.Lock()  # one change to a cut list at a time
        self.mcp_seen: float | None = None  # so the window can say whether the AI chat app is connected

    @property
    def port(self) -> int:
        return self.server_address[1]


class Handler(BaseHTTPRequestHandler):
    server: Engine
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # quiet: the jobs' logs are what matter
        pass

    def do_OPTIONS(self):
        # A browser's preflight carries no token; the request that follows must.
        self.send_response(204)
        self.cors()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, Range")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def route(self, method: str) -> None:
        self.body_read = False
        self.from_mcp, self.json_body = False, None
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        parts = [unquote(p) for p in url.path.split("/") if p]
        self.parts = parts
        work, jobs = self.server.work, self.server.jobs
        try:
            if self.open_route(method, parts):
                return
            self.check(query)
            match method, parts:
                case "GET", ["activity"]:
                    self.send_json({"activity": activity.read(work, query.get("item", [None])[0])})
                case "GET", ["status"]:
                    self.send_json({"mcp_last_seen": self.server.mcp_seen, "now": time.time()})
                case "GET", ["settings"]:
                    self.send_json(settings.read(work))
                case "POST", ["settings"]:
                    body = self.read_json()
                    with self.server.editing:
                        self.send_json(settings.update(work, body))
                case "GET", ["projects"]:
                    self.send_json(projects(work))
                case "GET", ["projects", slug]:
                    d = self.folder(slug)
                    self.send_json({**project(d), "summary": summary(d),
                                    "shorts": [publish.read_short(p) for p in publish.shorts_of(d)],
                                    "jobs": [j.view() for j in jobs.jobs.values() if j.slug == slug]})
                case "GET", ["projects", slug, "files", name]:
                    path = self.folder(slug) / name
                    if not is_name(name) or not path.is_file():
                        raise Refused(404, f"no file {name!r} in {slug}")
                    self.send_file(path)
                case "GET", ["projects", slug, "recording"]:
                    # The recording itself, where it was imported from: the review plays a stretch the cut
                    # takes out from it, since no draft has it.
                    path = Path(self.stage(slug, "01-signals.json")["video"])
                    if not path.is_file():
                        raise Refused(404, f"the recording of {slug!r} is no longer at {path}")
                    self.send_file(path)
                case "GET", ["projects", slug, "transcript"]:
                    try:
                        self.send_json(cut.transcript(self.folder(slug), number(query, "start"), number(query, "end")))
                    except FileNotFoundError:
                        raise Refused(404, f"no transcript in {slug!r} yet")
                case "GET", ["projects", slug, "cut"]:
                    self.send_json(self.stage(slug, "04-edit.json"))
                case "POST", ["projects", slug, "cut"]:
                    body = self.read_json()
                    with self.server.editing:
                        edit = cut.apply(self.stage(slug, "04-edit.json"), self.stage(slug, "01-signals.json"),
                                         body.get("ops"))
                        write(self.folder(slug) / "04-edit.json", edit)
                    self.send_json(edit)
                case "GET", ["projects", slug, "frame"]:
                    t = number(query, "t")
                    if t is None:
                        raise Refused(400, "t, the time of the frame in seconds, is needed")
                    width = number(query, "width")
                    image = cut.frame(self.stage(slug, "01-signals.json"), t, query.get("source", ["screen"])[0],
                                      whole_numbers(query, "crop", 4), int(width) if width else None)
                    self.send_bytes(image, "image/jpeg")
                case "GET", ["projects", slug, "sheet"]:
                    signals = self.stage(slug, "01-signals.json")
                    self.send_bytes(cut.contact_sheet(signals, sheet_times(query, signals),
                                                      query.get("source", ["screen"])[0]), "image/jpeg")
                case "POST", ["projects", slug, "captions"]:
                    lang = self.read_json().get("lang") if self.headers.get("Content-Length", "0") != "0" else None
                    with self.server.editing:
                        try:
                            self.send_json(publish.export_captions(self.folder(slug),
                                                                   self.stage(slug, "04-edit.json"), lang))
                        except FileNotFoundError:
                            raise Refused(404, f"no transcript in {slug!r} yet")
                case "GET", ["projects", slug, "metadata"]:
                    d = self.folder(slug)
                    try:
                        self.send_json(publish.read_metadata(d, self.stage(slug, "04-edit.json")
                                                             if (d / "04-edit.json").exists() else None))
                    except FileNotFoundError:
                        raise Refused(404, f"no metadata in {slug!r} yet")
                case "POST", ["projects", slug, "metadata"]:
                    body = self.read_json()
                    with self.server.editing:
                        self.send_json(publish.write_metadata(
                            self.folder(slug), self.stage(slug, "04-edit.json"), body.get("title"),
                            body.get("description", ""), body.get("tags", []), body.get("chapters", [])))
                case "POST", ["projects", slug, "teaser"]:
                    body = self.read_json()
                    with self.server.editing:
                        edit, signals = self.stage(slug, "04-edit.json"), self.stage(slug, "01-signals.json")
                        if body.get("remove") is True:
                            edit.pop("teaser", None)
                            write(self.folder(slug) / "04-edit.json", edit)
                            self.send_json({"teaser": None, "length": round(publish.final_length(edit["pieces"]), 1)})
                            return
                        edit["teaser"] = extras.check_teaser({k: v for k, v in body.items() if k != "remove"}, signals)
                        write(self.folder(slug) / "04-edit.json", edit)
                    job = jobs.add("teaser", {"slug": slug})
                    self.send_json({"teaser": edit["teaser"],
                                    "teaser_length": round(extras.teaser_length(edit["teaser"], signals["fps"]), 2),
                                    "length": round(publish.final_length(publish.timeline(edit)), 1),
                                    "job": job.view(0)}, 201)
                case "POST", ["projects", slug, "short"]:
                    body = self.read_json()
                    if "remove" in body:
                        self.send_json(self.remove_short(slug, body["remove"]))
                        return
                    captions = body.get("captions", True)
                    if type(captions) is not bool:
                        raise Refused(400, "captions must be true or false")
                    plan = extras.check_short(self.stage(slug, "01-signals.json"), self.stage(slug, "04-edit.json"),
                                              body.get("start"), body.get("end"), body.get("of", "final"),
                                              body.get("layout", "stack"), body.get("crop"), body.get("camera"))
                    args = {"slug": slug, "start": body["start"], "end": body["end"], "of": body.get("of", "final"),
                            "layout": plan["layout"], "no_captions": not captions}
                    for name in ("crop", "camera"):
                        if plan[name]:
                            args[name] = ",".join(map(str, plan[name]))
                    job = jobs.add("short", args)
                    self.send_json({"short": {k: plan[k] for k in ("file", "length", "layout", "crop", "camera", "pieces")},
                                    "job": job.view(0)}, 201)
                case "GET", ["projects", slug, "shorts"]:
                    self.send_json({"shorts": [publish.read_short(p) for p in publish.shorts_of(self.folder(slug))]})
                case "POST", ["projects", slug, "shorts", name]:
                    body = self.read_json()
                    if unknown := set(body) - {"title", "description", "tags"}:
                        raise Refused(400, f"a Short's text is title, description and tags, not {', '.join(sorted(unknown))}")
                    with self.server.editing:
                        short = self.short(slug, name)
                        self.send_json(publish.write_short_text(short, body.get("title"), body.get("description"),
                                                                body.get("tags")))
                case "GET", ["projects", slug, "shorts", name, "cover"]:
                    drawn = publish.short_cover(self.short(slug, name))
                    if drawn is None:
                        raise Refused(404, f"no cover of {name} yet: draw its cover first")
                    self.send_bytes(covers.small(drawn), "image/jpeg")
                case "POST", ["projects", slug, "shorts", name, "cover"]:
                    body = self.read_json()
                    with self.server.editing:
                        short = self.short(slug, name)
                        keep, found = covers.check_short_cover(body, self.stage(slug, "01-signals.json"),
                                                               self.stage(slug, "04-edit.json"), name)
                        write(short.with_suffix(".json"), {**publish.short_record(short), "cover": keep})
                    job = jobs.add("short-cover", {"slug": slug, "file": name})
                    self.send_json({"cover": found, "file": f"{short.stem}.cover.png", "job": job.view(0)}, 201)
                case "POST", ["projects", slug, "end-screen"]:
                    body = self.read_json() if self.headers.get("Content-Length", "0") != "0" else {}
                    with self.server.editing:
                        edit = self.stage(slug, "04-edit.json")
                        if body.get("remove") is True:
                            edit.pop("end_screen", None)
                            write(self.folder(slug) / "04-edit.json", edit)
                            self.send_json({"end_screen": None})
                            return
                        edit["end_screen"] = extras.check_end_screen({k: v for k, v in body.items() if k != "remove"}, edit)
                        write(self.folder(slug) / "04-edit.json", edit)
                    job = jobs.add("end-screen", {"slug": slug})
                    length = publish.final_length(publish.timeline(edit))
                    self.send_json({"end_screen": edit["end_screen"], "from": round(length - edit["end_screen"]["length"], 1),
                                    "length": round(length, 1), "file": "end-screen.mp4", "job": job.view(0)}, 201)
                case "POST", ["projects", slug, "cover"]:
                    body = self.read_json()
                    found = covers.check_cover(body, self.stage(slug, "01-signals.json"))
                    write(self.folder(slug) / "cover.json", body)
                    job = jobs.add("cover", {"slug": slug})
                    self.send_json({"covers": found, "files": [f"cover-{n}.png" for n in range(1, len(found) + 1)],
                                    "job": job.view(0)}, 201)
                case "GET", ["projects", slug, "cover"]:
                    self.send_json(covers.resolved(self.folder(slug), self.stage(slug, "01-signals.json")))
                case "GET", ["projects", slug, "covers"]:
                    try:
                        self.send_bytes(covers.sheet(self.folder(slug)), "image/jpeg")
                    except FileNotFoundError:
                        raise Refused(404, f"no covers in {slug!r} yet: compose the covers first")
                case "POST", ["projects", slug, "export"]:
                    folder = self.read_json().get("folder") if self.headers.get("Content-Length", "0") != "0" else None
                    with self.server.editing:
                        self.send_json(publish.export(self.folder(slug), self.stage(slug, "01-signals.json"),
                                                      self.stage(slug, "04-edit.json"), folder))
                case "POST", ["projects", slug, "clean"]:
                    d = self.folder(slug)
                    with self.server.editing:
                        if any(j.slug == slug and j.state in ("queued", "running") for j in jobs.jobs.values()):
                            raise Refused(409, f"a job of {slug!r} is waiting or running: let it finish, or cancel it")
                        signals = d / "01-signals.json"
                        recording = Path(json.loads(signals.read_text())["video"]) if signals.exists() else None
                        self.send_json(publish.clean(d, recording))
                case "POST", ["projects", slug, "dub"]:
                    body = self.read_json() if self.headers.get("Content-Length", "0") != "0" else {}
                    d = self.folder(slug)
                    if unknown := set(body) - {"lang", "until", "again"}:
                        raise Refused(400, f"a dub takes lang, until and again, not {', '.join(sorted(unknown))}")
                    lang = body.get("lang") or settings.saved(work).get("dub_lang") or "fr"
                    if lang not in dub.LANGUAGES:
                        raise Refused(400, f"no dub into {lang!r} yet: one of {', '.join(dub.LANGUAGES)}")
                    try:
                        dub.check_final(d)
                    except SystemExit as exc:
                        raise Refused(409, str(exc))
                    if (why := dub.stale(d, lang)) and body.get("again") is not True:
                        raise Refused(409, f"the {lang} dub was made from another final ({why}): again: true starts "
                                           f"it over (its script and its voice go)")
                    self.idle(slug, "a dub")
                    job = jobs.add("dub", {"slug": slug, "lang": lang, **{k: body[k] for k in ("until", "again") if k in body}})
                    self.send_json(job.view(0), 201)
                case "GET", ["projects", slug, "dub", lang]:
                    try:
                        self.send_json(dub.status(self.folder(slug), lang))
                    except FileNotFoundError:
                        raise Refused(404, f"no {lang!r} dub of {slug!r} yet: dub first")
                case "POST", ["projects", slug, "dub", lang]:
                    body = self.read_json()
                    with self.server.editing:
                        self.idle(slug, "the script")
                        try:
                            self.send_json(dub.edit(self.folder(slug), lang, body.get("lines")))
                        except FileNotFoundError:
                            raise Refused(404, f"no {lang!r} script of {slug!r} yet: dub first, and let it finish")
                case "POST", ["projects", slug, "dub", lang, "speak"]:
                    body = self.read_json() if self.headers.get("Content-Length", "0") != "0" else {}
                    d = self.folder(slug)
                    if unknown := set(body) - {"voice", "revoice", "subtitled"}:
                        raise Refused(400, f"speak takes voice, revoice and subtitled, not {', '.join(sorted(unknown))}")
                    if not (dub.folder(d, lang) / "02-script.json").exists():
                        raise Refused(404, f"no {lang!r} script of {slug!r} yet: dub first, and let it finish")
                    if body.get("voice") is not None and body["voice"] not in dub.VOICES:
                        raise Refused(400, f"no voice {body['voice']!r}: one of {', '.join(dub.VOICES)}")
                    self.idle(slug, "a dub")
                    job = jobs.add("dub-speak", {"slug": slug, "lang": lang,
                                                 **{k: body[k] for k in ("voice", "revoice", "subtitled") if k in body}})
                    self.send_json(job.view(0), 201)
                case "POST", ["projects", slug, "screen"]:
                    body = self.read_json() if self.headers.get("Content-Length", "0") != "0" else {}
                    d = self.folder(slug)
                    if unknown := set(body) - {"lang", "again"}:
                        raise Refused(400, f"screen text takes lang and again, not {', '.join(sorted(unknown))}")
                    lang = body.get("lang") or settings.saved(work).get("dub_lang") or "fr"
                    if lang not in dub.LANGUAGES:
                        raise Refused(400, f"no screen text into {lang!r} yet: one of {', '.join(dub.LANGUAGES)}")
                    try:
                        dub.check_final(d)
                    except SystemExit as exc:
                        raise Refused(409, str(exc))
                    if (why := screen.stale(d, lang)) and body.get("again") is not True:
                        raise Refused(409, f"the {lang} screen text was made from another final ({why}): again: true "
                                           f"starts it over (the creator's corrections are kept)")
                    self.idle(slug, "screen text")
                    job = jobs.add("screen", {"slug": slug, "lang": lang, **({"again": True} if body.get("again") else {})})
                    self.send_json(job.view(0), 201)
                case "GET", ["projects", slug, "screen", lang]:
                    try:
                        self.send_json(screen.status(self.folder(slug), lang))
                    except FileNotFoundError:
                        raise Refused(404, f"no {lang!r} screen text of {slug!r} yet: start it first")
                case "POST", ["projects", slug, "screen", lang]:
                    body = self.read_json()
                    with self.server.editing:
                        self.idle(slug, "a correction")
                        try:
                            self.send_json(screen.edit(self.folder(slug), lang, body.get("blocks")))
                        except FileNotFoundError:
                            raise Refused(404, f"no {lang!r} screen text of {slug!r} yet: start it, and let it finish")
                case "POST", ["projects", slug, "screen", lang, "render"]:
                    body = self.read_json() if self.headers.get("Content-Length", "0") != "0" else {}
                    d = self.folder(slug)
                    if unknown := set(body) - {"stills", "until"}:
                        raise Refused(400, f"render takes stills and until, not {', '.join(sorted(unknown))}")
                    if not (screen.folder(d, lang) / "10-slides.json").exists():
                        raise Refused(404, f"no {lang!r} screen text of {slug!r} yet: start it, and let it finish")
                    if why := screen.stale(d, lang):
                        raise Refused(409, f"the {lang} screen text was made from another final ({why}): start it "
                                           f"again (again: true)")
                    self.idle(slug, "screen text")
                    job = jobs.add("screen-render", {"slug": slug, "lang": lang,
                                                     **{k: body[k] for k in ("stills", "until") if k in body}})
                    self.send_json(job.view(0), 201)
                case "GET", ["projects", slug, "screen", lang, "stills", name]:
                    if not re.fullmatch(r"\d{4}\.\d{2}\.jpg", name):
                        raise Refused(400, "a still is named by its time, e.g. 0012.50.jpg")
                    path = screen.folder(self.folder(slug), lang) / "stills" / name
                    if not path.is_file():
                        raise Refused(404, f"no still {name}: render the stills first")
                    self.send_file(path)
                case "GET", ["meetings"]:
                    rec = self.server.recorder.view()
                    self.send_json({"meetings": meetings.listing(work, rec and rec["slug"]), "recording": rec})
                case "GET", ["meetings", "status"]:
                    self.send_json({"recorder": bool(recorder.binary()), "voice_tools": voices.available() or "ready",
                                    "proposer": propose.status(work), "recording": self.server.recorder.view(),
                                    "team": settings.saved(work).get("team", []),
                                    "language": settings.saved(work).get("meeting_language", "fr")})
                case "POST", ["meetings"]:
                    body = self.read_json()
                    mode = body.get("mode", "call")
                    if mode not in ("call", "room"):
                        raise Refused(400, "mode: call (the mic and the computer's sound) or room (the mic alone); "
                                           "a file is POST /meetings/import")
                    if not recorder.binary():
                        raise Refused(409, "this Spark has no recorder (spark-rec): import an audio file instead")
                    slug = meetings.create(work, body.get("title", ""), body.get("description", ""),
                                           body.get("language") or settings.saved(work).get("meeting_language", "fr"),
                                           mode, body.get("told_everyone") is True)
                    try:
                        rec = self.server.recorder.start(slug, mode)
                    except meetings.Refused:
                        shutil.rmtree(meetings.folder(slug, work), ignore_errors=True)
                        raise
                    self.send_json({**meetings.detail(work, slug, True), "recording": rec}, 201)
                case "POST", ["meetings", "import"]:
                    body = self.read_json()
                    path = body.get("path")
                    if not isinstance(path, str) or not Path(path).expanduser().is_absolute():
                        raise Refused(400, "path: the audio file's full path")
                    slug = meetings.import_file(work, Path(path), body.get("title", ""), body.get("description", ""),
                                                body.get("language") or settings.saved(work).get("meeting_language", "fr"),
                                                body.get("start"), body.get("end"), body.get("project"))
                    if body.get("transcribe") is False:  # the window: a part chosen first, then …/transcribe
                        self.send_json(meetings.detail(work, slug), 201)
                    else:
                        job = jobs.add("meeting", {"meeting": slug})
                        self.send_json({**meetings.detail(work, slug), "job": job.view(0)}, 201)
                case "POST", ["meetings", "notes"]:
                    body = self.read_json()
                    with self.server.editing:
                        slug = meetings.create_notes(work, body.get("title", ""), body.get("text", ""),
                                                     body.get("language") or settings.saved(work).get("meeting_language", "fr"),
                                                     body.get("description", ""), body.get("project"),
                                                     dictated_of(body))
                    self.send_json(meetings.detail(work, slug), 201)
                case "POST", ["meetings", slug, "notes"]:
                    body = self.read_json()
                    with self.server.editing:
                        self.send_json(meetings.set_notes(work, slug, body.get("text", ""), dictated_of(body)))
                case "POST", ["dictate"]:
                    # a few minutes of the user's microphone (the window's Dictate), as text; the sound is not kept
                    size = int(self.headers.get("Content-Length") or 0)
                    if size > DICTATE_MAX:
                        raise Refused(413, "dictate at most about half an hour at a time")
                    self.body_read = True
                    audio = self.rfile.read(size) if size > 0 else b""
                    self.send_json(meetings.dictate(work, audio, query.get("language", [""])[0]
                                                    or settings.saved(work).get("meeting_language", "fr"),
                                                    query.get("title", [""])[0]))
                case "POST", ["meetings", "call"]:
                    body = self.read_json()
                    path = body.get("folder")
                    if not isinstance(path, str) or not Path(path).expanduser().is_absolute():
                        raise Refused(400, "folder: the full path of the call's recording (rec.json and its tracks)")
                    lesson = body.get("lesson") if isinstance(body.get("lesson"), str) else None
                    try:
                        if lesson:
                            rooms.folder(work, lesson)  # a lesson of this Mac's, or none
                    except rooms.Refused:
                        lesson = None
                    slug = meetings.import_call(work, Path(path), body.get("title", ""), body.get("description", ""),
                                                body.get("language") or settings.saved(work).get("meeting_language", "fr"),
                                                body.get("project"), lesson)
                    if lesson:  # one pack, the lesson and its call
                        rooms.link_meeting(work, lesson, slug)
                    job = jobs.add("meeting", {"meeting": slug})
                    self.send_json({**meetings.detail(work, slug), "job": job.view(0)}, 201)
                case "GET", ["meetings", slug]:
                    rec = self.server.recorder.view()
                    here = bool(rec and rec["slug"] == slug)
                    self.send_json({**meetings.detail(work, slug, here), "recording": rec if here else None,
                                    "jobs": [j.view() for j in jobs.jobs.values() if j.slug == slug]})
                case "POST", ["meetings", slug, "stop"]:
                    rec = self.server.recorder.view()
                    if not rec or rec["slug"] != slug:
                        raise Refused(409, f"{slug!r} is not being recorded")
                    self.server.recorder.stop()
                    job = jobs.add("meeting", {"meeting": slug})
                    self.send_json({**meetings.detail(work, slug), "job": job.view(0)})
                case "POST", ["meetings", slug, "about"]:
                    body = self.read_json()
                    with self.server.editing:
                        out = meetings.set_about(work, slug, body)
                    # a project named that is not one of the todo list's (when Spark has read it): its names, to pick from
                    known = meetings.known_projects(work)
                    if isinstance(body, dict) and body.get("project") and known and not (out.get("project") or {}).get("id"):
                        out = {**out, "projects": [p["name"] for p in known]}
                    self.send_json(out)
                case "POST", ["meetings", slug, "transcribe"]:
                    body = self.read_json() if self.headers.get("Content-Length", "0") != "0" else {}
                    if (meetings.load(meetings.folder(slug, work) / "meeting.json") or {}).get("mode") == "notes":
                        raise Refused(409, "a note has no sound to transcribe: its lines are its text")
                    self.meeting_idle(slug)
                    if body.get("start") not in (None, "") or body.get("end") not in (None, ""):
                        with self.server.editing:
                            meetings.part(work, slug, body.get("start"), body.get("end"))
                    job = jobs.add("meeting", {"meeting": slug, **({"again": True} if body.get("again") is True else {})})
                    self.send_json(job.view(0), 201)
                case "GET", ["meetings", slug, "transcript"]:
                    self.send_json(meetings.transcript(work, slug, number(query, "start"), number(query, "end"),
                                                       query.get("speaker", [None])[0],
                                                       query.get("masked", ["0"])[0] in ("1", "true")))
                case "POST", ["meetings", slug, "speakers"]:
                    body = self.read_json()
                    with self.server.editing:
                        self.meeting_idle(slug)
                        self.send_json(meetings.edit_speakers(work, slug, body.get("ops")))
                case "POST", ["meetings", slug, "lines"]:
                    body = self.read_json()
                    with self.server.editing:
                        self.send_json(meetings.edit_lines(work, slug, body.get("ops")))
                case "POST", ["meetings", slug, "propose"]:
                    if not (meetings.folder(slug, work) / "transcript.json").exists():
                        raise Refused(409, "transcribe the meeting first")
                    if not (ready := propose.status(work))["ready"]:
                        raise Refused(409, ready["why"])
                    self.meeting_idle(slug)
                    self.send_json(jobs.add("meeting-propose", {"meeting": slug}).view(0), 201)
                case "GET", ["meetings", slug, "proposals"]:
                    d = meetings.folder(slug, work)
                    data = meetings.load(d / "proposals.json")
                    if not data:
                        raise Refused(404, f"no proposals in {slug!r} yet")
                    self.send_json({**data, "summary": (d / "summary.md").read_text() if (d / "summary.md").exists() else ""})
                case "POST", ["meetings", slug, "proposals"]:
                    body = self.read_json()
                    with self.server.editing:
                        self.meeting_idle(slug)
                        self.send_json(meetings.edit_proposals(work, slug, body.get("ops")))
                case "GET", ["meetings", slug, "audio", track]:
                    m = meetings.load(meetings.folder(slug, work) / "meeting.json") or {}
                    found = next((t for t in m.get("tracks", []) if t["id"] == track), None)
                    path = found and meetings.folder(slug, work) / "audio" / found["file"]
                    if not path or not path.is_file():
                        raise Refused(404, f"no {track!r} track in {slug!r}")
                    self.send_file(path)
                case "POST", ["meetings", slug, "export"]:
                    body = self.read_json() if self.headers.get("Content-Length", "0") != "0" else {}
                    folder = body.get("folder")
                    if folder is not None and (not isinstance(folder, str) or not Path(folder).expanduser().is_absolute()):
                        raise Refused(400, "folder: a full path")
                    self.meeting_idle(slug)
                    self.send_json(meetings.export(work, slug, Path(folder).expanduser() if folder else None))
                case "POST", ["meetings", slug, "clean"]:
                    self.meeting_idle(slug)
                    self.send_json(meetings.clean(work, slug))
                case "GET", ["rooms"]:
                    self.send_json(rooms.listing(work))
                case "POST", ["rooms"]:
                    body = self.read_json()
                    saved = settings.saved(work)
                    lan = body.get("lan", saved.get("room_lan", False))
                    if not isinstance(lan, bool):
                        raise Refused(400, "lan must be true or false")
                    # relay: the one a Spark call's window names (its own relay); else, unless the
                    # learner is on this Wi-Fi, Spark Calls' (one relay), then the settings', then the one on this Mac
                    if body.get("relay") is not None:
                        if not isinstance(body["relay"], str):
                            raise Refused(400, "relay is an address")
                        relay = rooms.remote_relay(body["relay"])
                    elif not lan and (remote := rooms.calls_relay() or saved.get("room_relay")):
                        relay = rooms.remote_relay(remote)
                    else:
                        relay = self.server.relay.ensure(lan)
                    slug = rooms.create(work, relay, body.get("title", ""), body.get("learner", ""))
                    self.send_json(rooms.detail(work, slug, self.server.port), 201)
                case "GET", ["rooms", slug]:
                    self.send_json(rooms.detail(work, slug, self.server.port))
                case "GET", ["rooms", slug, "pack"]:
                    self.send_json(rooms.pack_summary(work, slug, self.server.port))
                case "GET", ["rooms", slug, "trainer.json"]:
                    self.send_json(rooms.detail(work, slug, self.server.port, trainer=True))
                case "POST", ["rooms", slug, "tabs"]:
                    body = self.read_json(MAX_TAB_BODY)  # a file inside it, in base64 (rooms.MAX_FILE)
                    if unknown := set(body) - {"title", "html", "path", "show", "file", "youtube", "web"}:
                        raise Refused(400, f"a tab takes title, html, path, file, youtube, web and show, not {', '.join(sorted(unknown))}")
                    self.send_json(rooms.add_tab(work, slug, body.get("title", ""), body.get("html"), body.get("path"),
                                                 body.get("show", True) is not False, body.get("file"),
                                                 body.get("youtube"), body.get("web")), 201)
                case "POST", ["rooms", slug, "log"]:
                    self.send_json(rooms.append_log(work, slug, self.read_json().get("records")))
                case "POST", ["rooms", slug, "end"] | ["rooms", slug, "pack"]:
                    body = self.read_json() if self.headers.get("Content-Length", "0") != "0" else {}
                    meeting = body.get("meeting", "auto")
                    if meeting is not None and not isinstance(meeting, str):
                        raise Refused(400, "meeting: a meeting's slug, \"auto\" or null")
                    if meeting not in (None, "auto"):
                        meetings.folder(meeting, work)  # no such meeting: 404 before anything is written
                    if parts[2] == "end":
                        self.send_json(rooms.end(work, slug, self.server.port, meeting, body.get("audio", True) is not False))
                    else:
                        made = rooms.build_pack(work, slug, meeting=meeting, audio=body.get("audio", True) is not False)
                        room = rooms.load(rooms.folder(work, slug) / "room.json")
                        self.send_json({**made, "view": rooms.pack_view(room, self.server.port)})
                case "GET", ["rooms", slug, "live"]:
                    self.send_json(rooms.live(work, slug))
                case "POST", ["rooms", slug, "analysis"]:
                    body = self.read_json()
                    self.send_json(rooms.save_analysis(work, slug, body.get("learner"), body.get("trainer"),
                                                       body.get("language"), body.get("learners")))
                case "GET", ["rooms", slug, "share"]:
                    self.send_json(rooms.share_status(work, slug))
                case "POST", ["rooms", slug, "share"]:
                    body = self.read_json() if self.headers.get("Content-Length", "0") != "0" else {}
                    if unknown := set(body) - {"days", "sound"}:
                        raise Refused(400, f"a share takes days and sound, not {', '.join(sorted(unknown))}")
                    self.send_json(rooms.share(work, slug, body.get("days", 30), body.get("sound", False)))
                case "POST", ["rooms", slug, "unshare"]:
                    self.send_json(rooms.unshare(work, slug))
                case "GET", ["library"]:
                    self.send_json({"items": library.listing(work, query.get("kind", [None])[0] or None)})
                case "GET", ["library", "search"]:
                    self.send_json(library.search(work, query.get("q", [""])[0]))
                case "GET", ["notes"]:
                    self.send_json({"notes": library.notes(work)})
                case "POST", ["notes"]:
                    body = self.read_json()
                    self.send_json(library.create_note(work, body.get("title"), body.get("text")), 201)
                case "POST", ["notes", nid]:
                    body = self.read_json()
                    self.send_json(library.update_note(work, nid, body.get("title"), body.get("text")))
                case "POST", ["notes", nid, "delete"]:
                    self.send_json(library.delete_note(work, nid))
                case "GET", ["calls"]:
                    self.send_json({"calls": [plans.view(work, p, self.server.port) for p in plans.listing(work)]})
                case "POST", ["calls"]:
                    body = self.read_json()
                    made = plans.create(work, body.get("title", ""), body.get("learner", ""), body.get("starts"),
                                        body.get("lesson", True))
                    self.send_json(plans.view(work, made, self.server.port), 201)
                case "GET", ["calls", "asks"]:
                    self.send_json({"asks": plans.asks(work)})
                case "GET", ["calls", cid]:
                    wait = query.get("wait", ["0"])[0]
                    try:
                        wait = float(wait)
                    except ValueError:
                        wait = -1
                    if not 0 <= wait <= plans.WAIT_MAX:
                        raise Refused(400, f"wait: seconds, at most {plans.WAIT_MAX}")
                    self.send_json(plans.view(work, plans.waited(work, cid, wait) if wait else plans.get(work, cid),
                                              self.server.port))
                case "POST", ["calls", cid, "delete"]:
                    self.send_json(plans.delete(work, cid))
                case "POST", ["calls", cid, "start"]:
                    self.send_json(plans.view(work, plans.start(work, cid), self.server.port))
                case "POST", ["calls", cid]:
                    self.send_json(plans.view(work, plans.answer(work, cid, self.read_json()), self.server.port))
                case "GET", ["webinars"]:
                    self.send_json({"webinars": [webinars.view(w) for w in webinars.listing(work)]})
                case "POST", ["webinars"]:
                    body = self.read_json()
                    made = webinars.create(work, body.get("title", ""), body.get("starts") or "",
                                           body.get("email", False), body.get("record", True))
                    self.send_json(webinars.view(made), 201)
                case "GET", ["webinars", "asks"]:
                    self.send_json({"asks": webinars.asks(work)})
                case "GET", ["webinars", wid]:
                    self.send_json(webinars.view(webinars.get(work, wid)))
                case "POST", ["webinars", wid, "start"]:
                    self.send_json(webinars.view(webinars.start(work, wid)))
                case "POST", ["webinars", wid, "live"]:
                    # a page presented (300 KB a snapshot) and, at the end, who registered: more than a usual body
                    self.send_json(webinars.post_live(work, wid, self.read_json(8 << 20)))
                case "GET", ["webinars", wid, "live"]:
                    self.send_json(webinars.live_view(work, wid))
                case "GET", ["webinars", wid, "pack"]:
                    self.send_json(webinars.pack_summary(work, wid))
                case "POST", ["webinars", wid, "pack"]:
                    self.send_json(webinars.build_pack(work, wid))
                case "POST", ["webinars", wid, "share"]:
                    body = self.read_json() if self.headers.get("Content-Length", "0") != "0" else {}
                    if unknown := set(body) - {"days", "sound"}:
                        raise Refused(400, f"a share takes days and sound, not {', '.join(sorted(unknown))}")
                    self.send_json(webinars.share(work, wid, body.get("days", 30), body.get("sound", False)))
                case "POST", ["webinars", wid, "unshare"]:
                    self.send_json(webinars.unshare(work, wid))
                case "POST", ["webinars", wid]:
                    self.send_json(webinars.view(webinars.answer(work, wid, self.read_json())))
                case "POST", ["rooms", slug, "delete"]:
                    body = self.read_json() if self.headers.get("Content-Length", "0") != "0" else {}
                    self.send_json(rooms.delete(work, slug, body.get("pack") is True))
                case "POST", ["jobs"]:
                    body = self.read_json()
                    self.send_json(jobs.add(body.get("kind"), body.get("args", {})).view(0), 201)
                case "GET", ["jobs"]:
                    self.send_json([j.view() for j in jobs.jobs.values()])
                case "GET", ["jobs", job_id]:
                    since = query.get("since", ["0"])[0]
                    if not since.isdigit():
                        raise Refused(400, "since must be a line number")
                    self.send_json(jobs.get(job_id).view(int(since)))
                case "POST", ["jobs", job_id, "cancel"]:
                    self.send_json(jobs.cancel(job_id).view())
                case _:
                    raise Refused(404, f"no {method} {url.path}")
        except (Refused, rooms.Refused, plans.Refused, webinars.Refused, library.Refused) as exc:
            self.close_connection = True  # a body not read must not be taken for the next request
            self.send_json({"error": str(exc)}, exc.status)
        except (cut.BadEdit, publish.Invalid, settings.Invalid) as exc:
            self.send_json({"error": str(exc)}, 400)
        except meetings.Refused as exc:
            self.close_connection = True
            self.send_json({"error": str(exc)}, 404 if str(exc).startswith("no ") else 400)
        except subprocess.CalledProcessError as exc:
            said = (exc.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            self.send_json({"error": "ffmpeg: " + (said[-1] if said else f"exit {exc.returncode}")}, 500)

    def open_route(self, method: str, parts: list[str]) -> bool:
        """what the lesson room serves without the token, each part to its own origin and with its own key.
        The trainer's page is 127.0.0.1's; a tab's page is localhost's, another origin, so a page from anywhere,
        running in a tab, can never read the token the trainer's page holds."""
        port = self.server.port
        host = self.headers.get("Host", "")
        ours, tabs = f"127.0.0.1:{port}", f"localhost:{port}"
        if method != "GET" or not parts or parts[0] not in ("room", "rooms"):
            return False
        match parts:
            case ["room", "web", name] if name in ("common.js", "ink.js", "trainer.js", "room.css", "replay.js"):
                self.send_bytes((rooms.WEB / name).read_bytes(), mimetypes.guess_type(name)[0] or "text/plain")
            case ["room", "shim.js"] if host == tabs:
                self.send_bytes(rooms.shim_bundle(), "text/javascript; charset=utf-8")
            case ["rooms", slug, "trainer"] if host == ours:
                rooms.folder(self.server.work, slug)
                self.send_bytes((rooms.WEB / "trainer.html").read_bytes(), "text/html; charset=utf-8")
            case ["rooms", slug, "t", key, n, "page.html"] if host == tabs:
                self.send_bytes(rooms.tab_page(self.server.work, slug, key, n), "text/html; charset=utf-8")
            case ["rooms", slug, "p", key, *rel] if host == ours and rel:
                self.send_file(rooms.pack_file(self.server.work, slug, key, rel))
            case _:
                return False
        return True

    def check(self, query: dict) -> None:
        port = self.server.port
        if self.headers.get("Host", "") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            raise Refused(403, "the engine answers on 127.0.0.1 only")
        given = self.headers.get("Authorization", "").removeprefix("Bearer ") or query.get("token", [""])[0]
        if not hmac.compare_digest(given.encode(), self.server.token.encode()):
            raise Refused(401, "no token, or not this launch's")
        if self.headers.get("X-Spark-Client") == "mcp":
            self.server.mcp_seen = time.time()
            self.from_mcp = True

    def meeting_idle(self, slug: str) -> None:
        """Refused while the meeting is being recorded, or a job of it waits or runs: they write its files."""
        rec = self.server.recorder.view()
        if rec and rec["slug"] == slug:
            raise Refused(409, f"{slug!r} is being recorded: stop it first")
        if any(j.slug == slug and j.kind.startswith("meeting") and j.state in ("queued", "running")
               for j in self.server.jobs.jobs.values()):
            raise Refused(409, f"{slug!r} is being transcribed or read: wait until its job is done")

    def idle(self, slug: str, what: str) -> None:
        """Refused while a dub or the screen text of the project waits or runs: they write the script, the clips,
        the blocks."""
        if any(j.slug == slug and j.kind in ("dub", "dub-speak", "screen", "screen-render")
               and j.state in ("queued", "running") for j in self.server.jobs.jobs.values()):
            raise Refused(409, f"a dub or the screen text of {slug!r} is waiting or running: {what} waits until it "
                               f"is done")

    def remove_short(self, slug: str, name) -> dict:
        """A Short the creator does not want, deleted so export does not copy it: its video, the record of the graph
        it was made from, and what a render stopped part way left. Refused while a job of the project makes it."""
        d = self.folder(slug)
        if not isinstance(name, str) or not re.fullmatch(r"short-[\w.-]+\.mp4", name) or name.endswith(".part.mp4"):
            raise Refused(400, "remove takes the file of a Short, e.g. short-stack-20-50.mp4")
        with self.server.editing:
            if any(j.slug == slug and j.state in ("queued", "running") and (
                    j.kind == "short" and extras.short_file(j.args["layout"], j.args["start"], j.args["end"], j.args["of"]) == name
                    or j.kind == "short-cover" and j.args["file"] == name) for j in self.server.jobs.jobs.values()):
                raise Refused(409, f"{name} is being made: cancel its job first, or let it finish")
            shorts = sorted(p.name for p in d.glob("short-*.mp4") if not p.name.endswith(".part.mp4"))
            if name not in shorts:
                raise Refused(404, f"no {name} in {slug!r}: its Shorts are {', '.join(shorts) or 'none'}")
            stem = name.removesuffix(".mp4")
            for leftover in (name, f"{stem}-filter.txt", f"{stem}.part.mp4", f"{stem}-filter.part.txt",
                             f"{stem}.json", f"{stem}.cover.png", f"{stem}.cover.jpg",  # its text and cover
                             f"cover/{stem}.json", f"cover/{stem}.png"):
                (d / leftover).unlink(missing_ok=True)
            return {"removed": name, "shorts": [s for s in shorts if s != name]}

    def short(self, slug: str, name: str) -> Path:
        try:
            return publish.short_named(self.folder(slug), name)
        except FileNotFoundError as exc:
            raise Refused(404, str(exc))

    def folder(self, slug: str) -> Path:
        d = self.server.work / slug
        if not is_name(slug) or not d.is_dir():
            raise Refused(404, f"no project {slug!r}")
        return d

    def stage(self, slug: str, name: str) -> dict:
        path = self.folder(slug) / name
        if not path.exists():
            raise Refused(404, f"no {name} in {slug!r} yet")
        return json.loads(path.read_text())

    def read_json(self, most: int = 0) -> dict:
        size = int(self.headers.get("Content-Length") or 0)
        if size > (most or MAX_BODY):
            raise Refused(413, f"the body is {size // (1 << 20)} MB: {(most or MAX_BODY) // (1 << 20)} MB at most")
        if not 0 < size:
            raise Refused(400, "a JSON body is needed")
        self.body_read = True
        try:
            body = json.loads(self.rfile.read(size))
        except ValueError:
            raise Refused(400, "the body is not JSON")
        if not isinstance(body, dict):
            raise Refused(400, "the body must be an object")
        self.json_body = body
        return body

    def cors(self) -> None:
        # Any origin: the token is what lets a request in, and no browser sends it on its own.
        self.send_header("Access-Control-Allow-Origin", "*")

    def send_json(self, data, status: int = 200) -> None:
        if getattr(self, "from_mcp", False) and self.command == "POST" and status < 300:
            try:  # what Claude did, in plain words (activity.py); never in the way of the answer
                activity.record(self.server.work, self.parts, self.json_body)
            except OSError:
                pass
        self.send_bytes(json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", status)

    def send_bytes(self, body: bytes, kind: str, status: int = 200) -> None:
        self.send_response(status)
        self.cors()
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        if self.headers.get("Content-Length", "0") != "0" and not getattr(self, "body_read", True):
            # a body this route did not read would be taken for the kept-alive connection's next request
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path: Path) -> None:
        """Whole, or the one range asked for: a player seeks by asking for the bytes it needs."""
        size = path.stat().st_size
        start, end, status = 0, size - 1, 200
        if asked := self.headers.get("Range"):
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", asked.strip())
            if not m or m.groups() == ("", ""):
                raise Refused(416, f"one range of bytes, not {asked!r}")
            a, b = m.groups()
            if a:
                start, end = int(a), min(int(b), size - 1) if b else size - 1
            else:
                start = size - int(b)  # the last b bytes
            if start < 0 or start > end:
                raise Refused(416, f"{asked} is outside the file's {size} bytes")
            status = 206
        kind = "application/json" if path.suffix == ".json" else mimetypes.guess_type(path.name)[0]
        self.send_response(status)
        self.cors()
        self.send_header("Content-Type", kind or "application/octet-stream")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        left = end - start + 1
        try:
            with path.open("rb") as f:
                f.seek(start)
                while left > 0 and (chunk := f.read(min(CHUNK, left))):
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True  # a player that seeks drops the request it no longer needs


def serve(port: int = 0, token: str = "", stop_with_stdin: bool = False) -> None:
    """stop_with_stdin: stop when stdin closes. The app's shell holds the other end, so the engine stops however
    the app ends, a crash or a force quit included, and on Windows, which has no SIGTERM to send."""
    work = gemini.WORK
    work.mkdir(parents=True, exist_ok=True)
    engine = Engine(port, work, token)
    found = {"port": engine.port, "token": engine.token, "pid": os.getpid()}
    where = work / "_engine.json"
    fd = os.open(where, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(found, f)
    os.chmod(where, 0o600)  # in case it was there before, with other permissions
    print(json.dumps(found), flush=True)

    def stopped(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stopped)
    if stop_with_stdin:
        def watch():
            while sys.stdin.buffer.read(CHUNK):
                pass
            engine.shutdown()  # serve_forever returns, and the finally below runs as for SIGTERM
        threading.Thread(target=watch, daemon=True).start()
    try:
        engine.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        engine.recorder.close()
        engine.relay.close()
        engine.jobs.close()
        engine.server_close()
        try:
            if json.loads(where.read_text()).get("pid") == os.getpid():  # not another engine's, started since
                where.unlink()
        except (OSError, ValueError):
            pass
