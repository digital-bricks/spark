"""Calls planned ahead, with Claude: "make a for/since activity and put it in
tomorrow's call with Sam".

A plan is a Spark call that does not exist yet, and its lesson, which does: the lesson room is made at once (on Spark
Calls' relay, as a call's lesson is), so tabs can be put in it the day before. The call's link is made by the shell,
which alone holds the relay's key (HOST_KEY, encrypted in its own settings): the engine says what it wants (`ask`),
the shell, which looks every 2 s while Spark is open, does it and says what came of it. Nothing here talks to a
relay, an AI or anyone.

    work/_calls/<id>.json   {id, title, learner, lesson, starts, created, ask: link|start|None, link, expires,
                             error, started}

A plan made in the window's New session sheet (the redesign's phase 3) can be a plain call (lesson None: no lesson
room) and can say when it starts (starts: a local date and time, at most a week ahead, as its link lives a week).

`ask` link: the shell makes the call's room (its link lives a week) and keeps the host's key for it; start: the shell
opens the call's window, the lesson already in it. The learner's link is the trainer's to send: the MCP returns it,
it never sends it.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import rooms

FOLDER = "_calls"
ASKS = ("link", "start")
_lock = threading.Lock()


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def root(work: Path) -> Path:
    return work / FOLDER


def _file(work: Path, cid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9]{12}", cid or ""):
        raise Refused(404, f"no planned call {cid!r}")
    f = root(work) / f"{cid}.json"
    if not f.exists():
        raise Refused(404, f"no planned call {cid!r}")
    return f


def _load(f: Path) -> dict:
    return json.loads(f.read_text())


def _save(work: Path, plan: dict) -> None:
    root(work).mkdir(parents=True, exist_ok=True)
    f = root(work) / f"{plan['id']}.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=1))
    tmp.replace(f)


def view(work: Path, plan: dict, port: int | None = None) -> dict:
    out = {k: plan.get(k) for k in ("id", "title", "learner", "lesson", "starts", "created", "ask", "link", "expires",
                                    "error", "started")}
    out["kind"] = "lesson" if plan.get("lesson") else "call"
    if not plan.get("lesson"):
        out["tabs"], out["ended"] = [], None
        return out
    try:
        room = rooms.detail(work, plan["lesson"], port or 0)
        out["tabs"] = [{"n": t["n"], "title": t["title"], "kind": t["kind"]} for t in room.get("tabs", [])]
        out["ended"] = room.get("ended")
    except rooms.Refused:
        out["tabs"], out["ended"] = [], None
    return out


def when(starts) -> str | None:
    """A start time as given (2026-12-10T18:00, the Mac's own time unless it says another), at most a week ahead: the
    call's link lives a week from when it is made. None when none is given."""
    if not starts:
        return None
    try:
        at = datetime.fromisoformat(str(starts).replace("Z", "+00:00")).astimezone()
    except ValueError:
        raise Refused(400, "starts: a date and time (2026-12-10T18:00)") from None
    if at > datetime.now().astimezone() + timedelta(days=7):
        raise Refused(400, "starts: at most a week from now (a call's link lives a week): plan it nearer the day")
    return at.isoformat(timespec="minutes")


def create(work: Path, title: str, learner: str = "", starts: str | None = None, lesson: bool = True) -> dict:
    """A planned call and, unless lesson is False, its lesson. The link comes when the shell has made it (`ask`
    link)."""
    title = " ".join(str(title or "").split())[:120]
    learner = " ".join(str(learner or "").split())[:80]
    if not title:
        raise Refused(400, "title: what the call is (\"Since or for, with Sam\")")
    if not isinstance(lesson, bool):
        raise Refused(400, "lesson: true or false")
    at = when(starts)
    relay = rooms.calls_relay()
    if not relay:
        raise Refused(409, "Spark Calls is not set up (Settings, Calls: the relay and its key)")
    slug = rooms.create(work, rooms.remote_relay(relay), title, learner) if lesson else None
    plan = {"id": secrets.token_hex(6), "title": title, "learner": learner, "lesson": slug, "starts": at,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "ask": "link", "link": None, "expires": None,
            "error": None, "started": None}
    with _lock:
        _save(work, plan)
    return plan


def listing(work: Path) -> list[dict]:
    out = []
    for f in sorted(root(work).glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True) if root(work).exists() else []:
        try:
            out.append(_load(f))
        except (OSError, ValueError):
            continue
    return out


def get(work: Path, cid: str) -> dict:
    return _load(_file(work, cid))


WAIT_MAX = 30  # seconds a GET may wait for the shell to make a link


def waited(work: Path, cid: str, seconds: float) -> dict:
    """The plan once the shell has answered its ask for a link (a link or an error), or as it is after `seconds`:
    another app on this Mac (a mail app planning an invite) asks once rather than every second."""
    end = time.monotonic() + seconds
    while True:
        plan = get(work, cid)
        if plan.get("link") or plan.get("error") or plan.get("ask") != "link" or time.monotonic() >= end:
            return plan
        time.sleep(0.25)


def asks(work: Path) -> list[dict]:
    """What the shell is to do: each plan with an ask, and what it needs for it."""
    return [{k: p.get(k) for k in ("id", "title", "learner", "lesson", "ask")} for p in listing(work) if p.get("ask") in ASKS]


def start(work: Path, cid: str) -> dict:
    with _lock:
        f = _file(work, cid)
        plan = _load(f)
        if not plan.get("link"):
            raise Refused(409, plan.get("error") or "its link is not made yet: Spark makes it while it is open")
        plan["ask"], plan["error"] = "start", None
        _save(work, plan)
    return plan


def answer(work: Path, cid: str, body: dict) -> dict:
    """The shell's answer to an ask: {link, expires} made, {started: true}, or {error}."""
    with _lock:
        f = _file(work, cid)
        plan = _load(f)
        if isinstance(body.get("error"), str):
            plan["error"], plan["ask"] = body["error"][:300], None
        if isinstance(body.get("link"), str) and re.fullmatch(r"https?://[\w.:-]+/call#room=[\w-]{16,64}", body["link"]):
            plan["link"], plan["error"] = body["link"], None
            plan["expires"] = str(body.get("expires") or "")[:40] or None
            if plan.get("ask") == "link":
                plan["ask"] = None
        if body.get("started") is True:
            plan["started"], plan["ask"] = time.strftime("%Y-%m-%dT%H:%M:%S%z"), None
        _save(work, plan)
    return plan


def delete(work: Path, cid: str) -> dict:
    """A past session taken off Meet's list: the plan and its lesson room (rooms.delete, which stops sharing it first).
    The lesson's pack, written to the export folder, is kept: it is the record, deleted by hand or with
    POST /rooms/<slug>/delete {"pack": true}. A lesson that has not ended is refused."""
    with _lock:
        f = _file(work, cid)
        plan = _load(f)
        kept = None
        if plan.get("lesson"):
            try:
                room = rooms.detail(work, plan["lesson"], 0)
            except rooms.Refused:
                room = None  # its room is gone already
            if room is not None:
                if not room.get("ended"):
                    raise Refused(409, "its lesson has not ended: end it first, from its window")
                kept = (rooms.load(rooms.folder(work, plan["lesson"]) / "pack.json") or {}).get("folder")
                rooms.delete(work, plan["lesson"], pack=False)
        f.unlink()
    return {"deleted": cid, "kept": kept}
