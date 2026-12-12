"""The Library as one list (the redesign's phase 5, docs: the design doc's "A recording in the Library").

Every recording Spark holds, whatever made it, in one list the window can filter and search:

  session   a Spark call, lesson or webinar, recorded (a meeting made by meetings.import_call, or a webinar's)
  meeting   a meeting recorded on this Mac (a call in another app, or a room), meetings.create; or the notes of one
            that was not recorded, typed or dictated (meetings.create_notes)
  import    an audio file imported (meetings.import_file), or an OBS recording a Make project was made from
  note      a note the creator typed in the Library: work/_notes/<id>.json {id, title, text, created, modified}

`search` looks through every transcript (a meeting's lines, a project's segments) and every note for all the words
asked, accents and case aside, and says where each was said. Nothing here leaves this Mac or reaches a model: the
window shows the creator their own words.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from . import meetings, webinars

NOTES = "_notes"
KINDS = ("session", "meeting", "import", "note")
MAX_NOTE = 100_000      # characters of a note's text
MAX_TITLE = 200
HITS_PER_ITEM = 5
_lock = threading.Lock()


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _read(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def mmss(t: float) -> str:
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


# --------------------------------------------------------------------------
# notes
# --------------------------------------------------------------------------

def _note_file(work: Path, nid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9]{12}", nid or ""):
        raise Refused(404, f"no note {nid!r}")
    f = work / NOTES / f"{nid}.json"
    if not f.exists():
        raise Refused(404, f"no note {nid!r}")
    return f


def _clean(title, text) -> tuple[str | None, str | None]:
    if title is not None and not isinstance(title, str):
        raise Refused(400, "a note's title must be some text")
    if text is not None and not isinstance(text, str):
        raise Refused(400, "a note's text must be some text")
    if title is not None and len(title) > MAX_TITLE:
        raise Refused(400, f"a note's title is {MAX_TITLE} characters at most")
    if text is not None and len(text) > MAX_NOTE:
        raise Refused(400, f"a note is {MAX_NOTE:,} characters at most")
    return (title.strip() if title is not None else None), text


def _title_of(note: dict) -> str:
    """A note's title, or its first line when it has none."""
    if note.get("title"):
        return note["title"]
    first = next((l.strip() for l in (note.get("text") or "").splitlines() if l.strip()), "")
    return (first[:60] + "…") if len(first) > 60 else first or "A note"


def create_note(work: Path, title: str | None = "", text: str | None = "") -> dict:
    title, text = _clean(title or "", text or "")
    if not title and not (text or "").strip():
        raise Refused(400, "a note needs a title or some text")
    note = {"id": secrets.token_hex(6), "title": title, "text": text, "created": _now(), "modified": _now()}
    with _lock:
        (work / NOTES).mkdir(parents=True, exist_ok=True)
        (work / NOTES / f"{note['id']}.json").write_text(json.dumps(note, ensure_ascii=False, indent=1))
    return note


def update_note(work: Path, nid: str, title: str | None = None, text: str | None = None) -> dict:
    title, text = _clean(title, text)
    with _lock:
        f = _note_file(work, nid)
        note = _read(f) or {}
        if title is not None:
            note["title"] = title
        if text is not None:
            note["text"] = text
        if not note.get("title") and not (note.get("text") or "").strip():
            raise Refused(400, "a note needs a title or some text: delete it instead")
        note["modified"] = _now()
        f.write_text(json.dumps(note, ensure_ascii=False, indent=1))
    return note


def delete_note(work: Path, nid: str) -> dict:
    with _lock:
        _note_file(work, nid).unlink()
    return {"deleted": nid}


def notes(work: Path) -> list[dict]:
    d = work / NOTES
    found = [n for f in d.glob("*.json") if (n := _read(f)) and n.get("id")] if d.is_dir() else []
    return sorted(found, key=lambda n: n.get("modified") or "", reverse=True)


# --------------------------------------------------------------------------
# the list
# --------------------------------------------------------------------------

def _webinar_meetings(work: Path) -> dict[str, str]:
    """Each meeting a webinar recorded into, and the webinar's title."""
    out = {}
    for w in webinars.listing(work):
        if w.get("meeting"):
            out[w["meeting"]] = w.get("title") or ""
    return out


def source_of(m: dict, webinar: str | None = None) -> tuple[str, str]:
    """A meeting's kind in the Library and where it came from, in plain words."""
    if webinar is not None:
        return "session", "Spark webinar"
    call = m.get("call")
    if isinstance(call, dict):
        guest = call.get("guest")
        if call.get("lesson"):
            return "session", "Spark lesson" + (f" with {guest}" if guest else "")
        return "session", "Spark call" + (f" with {guest}" if guest else "")
    mode = m.get("mode")
    if mode == "notes":  # written or dictated after a call that was not recorded (meetings.create_notes)
        how = (m.get("made_by") or {}).get("notes") or "typed"
        return "meeting", "Notes of a meeting" + (", dictated" if "dictated" in how else "")
    if mode == "import":
        return "import", "Imported audio"
    if mode == "room":
        return "meeting", "Recorded in the room"
    return "meeting", "Recorded call"


def _project_items(work: Path) -> list[dict]:
    out = []
    for d in work.iterdir() if work.is_dir() else []:
        if not d.is_dir() or d.name.startswith((".", "_")) or not (d / "01-signals.json").exists():
            continue
        signals = _read(d / "01-signals.json") or {}
        when = datetime.fromtimestamp(d.stat().st_mtime, timezone.utc).astimezone().isoformat(timespec="seconds")
        out.append({"kind": "import", "id": d.name, "title": d.name, "source": "OBS recording · a Make project",
                    "when": when, "duration": signals.get("duration"), "route": f"/project/{d.name}", "stage": None,
                    "excerpt": None})
    return out


def listing(work: Path, kind: str | None = None) -> list[dict]:
    """Every recording and note, newest first; only those of `kind` when given."""
    if kind is not None and kind not in KINDS:
        raise Refused(400, f"kind must be one of {', '.join(KINDS)}")
    items = []
    wm = _webinar_meetings(work)
    for s in meetings.listing(work):
        m = _read(meetings.folder(s["slug"], work) / "meeting.json") or {}
        k, said = source_of(m, wm.get(s["slug"]))
        items.append({"kind": k, "id": s["slug"], "title": s.get("title") or s["slug"], "source": said,
                      "when": s.get("started"), "duration": s.get("duration"), "route": f"/meeting/{s['slug']}",
                      "stage": s.get("stage"), "excerpt": s.get("excerpt")})
    items += _project_items(work)
    for n in notes(work):
        text = (n.get("text") or "").strip()
        items.append({"kind": "note", "id": n["id"], "title": _title_of(n), "source": "Note", "when": n.get("modified"),
                      "duration": None, "route": None, "stage": None, "excerpt": text[:160] + ("…" if len(text) > 160 else ""),
                      "text": n.get("text") or "", "note_title": n.get("title") or ""})
    if kind:
        items = [i for i in items if i["kind"] == kind]
    return sorted(items, key=lambda i: i.get("when") or "", reverse=True)


# --------------------------------------------------------------------------
# search
# --------------------------------------------------------------------------

def fold(text: str) -> str:
    """Lower case, accents off: "Été" finds "ete"."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))


def snippet(text: str, word: str, width: int = 160) -> str:
    """The text around the first word found, at most `width` characters."""
    text = " ".join(text.split())
    if len(text) <= width:
        return text
    at = max(0, fold(text).find(word) - width // 3)
    piece = text[at:at + width]
    return ("…" if at else "") + piece + ("…" if at + width < len(text) else "")


def search(work: Path, q: str, limit: int = 60) -> dict:
    """Where every word of `q` was said or written: each hit's item, its second (None for a note) and the line."""
    if not isinstance(q, str) or not q.strip():
        raise Refused(400, "say what to look for")
    words = [w for w in fold(q).split() if w][:8]
    found = lambda text: all(w in fold(text) for w in words)
    hits, items = [], 0

    def take(item: dict, lines):
        nonlocal items
        n = 0
        for at, text in lines:
            if n >= HITS_PER_ITEM or len(hits) >= limit:
                break
            if text and found(text):
                hits.append({**item, "at": at, "clock": mmss(at) if at is not None else None,
                             "text": snippet(text, words[0])})
                n += 1
        items += bool(n)

    for i in listing(work):
        if len(hits) >= limit:
            break
        base = {k: i[k] for k in ("kind", "id", "title", "source", "when", "route")}
        if i["kind"] == "note":
            n = _read(work / NOTES / f"{i['id']}.json") or {}
            lines = [(None, n.get("title") or "")] + [(None, l) for l in (n.get("text") or "").splitlines()]
            take(base, lines)
        elif i["route"].startswith("/meeting/"):
            t = _read(meetings.folder(i["id"], work) / "transcript.json") or {}
            take(base, [(l.get("start"), l.get("text") or "") for l in t.get("lines", [])])
        else:
            segs = _read(work / i["id"] / "02-transcript.json") or []
            take(base, [(s.get("start"), s.get("text") or "") for s in segs if isinstance(s, dict)])
    return {"q": q.strip(), "hits": hits, "items": items, "more": len(hits) >= limit}
