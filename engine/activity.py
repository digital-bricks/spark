"""What Claude did, in plain words (the redesign's phase 5: "Claude's work is visible").

Every change Claude makes goes through the MCP server, which marks its requests (X-Spark-Client: mcp). The
engine turns each one that changed something into one sentence ("Claude made a Short"), never a tool's name or a
route, and keeps the last ones in work/_activity.jsonl: {at, item, kind, said}. The window shows them beside the
item (a project, a meeting, a session) and on Home. Reading (get_…, list_…) is not written down: only what changed.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

FILE = "_activity.jsonl"
KEEP = 500           # lines kept; the oldest go first
_lock = threading.Lock()

JOBS = {
    "yt": "imported a recording and wrote its first cut", "ingest": "imported a recording",
    "teaser": "made a teaser", "short": "made a Short", "end-screen": "made an end screen", "cover": "drew the covers",
    "short-cover": "drew a Short's cover", "dub": "wrote a dub's script", "dub-speak": "voiced the dub",
    "meeting": "transcribed a meeting", "meeting-propose": "wrote a meeting's summary",
}
PROJECT = {
    "cut": "changed the cut", "captions": "made the captions", "metadata": "wrote the title, description and chapters",
    "teaser": "made a teaser", "short": "made a Short", "end-screen": "added an end screen", "cover": "drew the covers",
    "export": "exported the files to upload", "clean": "cleaned up the exported files", "dub": "wrote a dub's script",
}


def sentence(parts: list[str], body: dict | None) -> tuple[str, str, str] | None:
    """(the item's kind, its id, what was done) for a request Claude made that changed something; None to say nothing."""
    body = body or {}
    match parts:
        case ["jobs"]:
            kind, args = body.get("kind"), body.get("args") or {}
            if kind == "render":
                what = "made a draft" if args.get("draft") else "made the final video"
            else:
                what = JOBS.get(kind)
            item = args.get("slug") or Path(str(args.get("video") or "")).stem or ""
            return ("project", item, what) if what else None
        case ["projects", slug, "shorts", _]:
            return "project", slug, "wrote a Short's title and description"
        case ["projects", slug, "shorts", _, "cover"]:
            return "project", slug, "drew a Short's cover"
        case ["projects", slug, "dub", _]:
            return "project", slug, "corrected the dub's script"
        case ["projects", slug, "dub", _, "speak"]:
            return "project", slug, "voiced the dub"
        case ["projects", slug, step] if step in PROJECT:
            return "project", slug, PROJECT[step]
        case ["meetings", "import"]:
            return "meeting", "", "imported a recording into the Library"
        case ["meetings", slug, "about"]:
            return "meeting", slug, "filed a meeting under its project"
        case ["calls"]:
            return "session", "", "planned a call" + (f": {body['title']}" if body.get("title") else "")
        case ["calls", cid, "start"]:
            return "session", cid, "started a call"
        case ["rooms"]:
            return "session", "", "opened a lesson room"
        case ["rooms", slug, "tabs"]:
            return "session", slug, "put a page in the lesson" + (f": {body['title']}" if body.get("title") else "")
        case ["rooms", slug, "analysis"]:
            return "session", slug, "wrote the lesson's notes"
        case ["rooms", slug, "share"]:
            return "session", slug, "shared the lesson's pack with the learner"
        case ["webinars"]:
            return "session", "", "planned a webinar" + (f": {body['title']}" if body.get("title") else "")
        case ["webinars", wid, "start"]:
            return "session", wid, "started a webinar"
        case ["webinars", wid, "share"]:
            return "session", wid, "shared a webinar's replay"
        case ["jobs", _, "cancel"]:
            return "project", "", "stopped a job"
    return None


def record(work: Path, parts: list[str], body: dict | None) -> None:
    said = sentence(parts, body)
    if not said:
        return
    kind, item, what = said
    line = json.dumps({"at": time.time(), "kind": kind, "item": item, "said": "Claude " + what}, ensure_ascii=False)
    with _lock:
        f = work / FILE
        lines = f.read_text().splitlines() if f.exists() else []
        lines = (lines + [line])[-KEEP:]
        f.write_text("\n".join(lines) + "\n")


def read(work: Path, item: str | None = None, limit: int = 20) -> list[dict]:
    """The latest first: all of them, or one item's (a project's slug, a meeting's, a session's id)."""
    f = work / FILE
    if not f.exists():
        return []
    out = []
    for raw in reversed(f.read_text().splitlines()):
        try:
            a = json.loads(raw)
        except ValueError:
            continue
        if item is None or a.get("item") == item:
            out.append(a)
            if len(out) >= limit:
                break
    return out
