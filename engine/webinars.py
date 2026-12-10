"""Webinars, planned with Claude: 21 to about 1,000 people on Spark Calls' relay.

As a planned call (plans.py): the engine says what it wants (`ask`), the shell, which holds the relay's key and looks
every 2 s while Spark is open, does it and says what came of it. Here: `link` makes the webinar on the relay (its join
link, the panel's), `start` opens the host's window. While it runs, the host's window posts what is going on every
2 s (live.json, what get_webinar_live reads) and what happened since (events.jsonl); when it ends, the registrations
(names, and emails only when the host asked for them) come once, and the relay forgets them.

    work/_webinars/<id>/webinar.json   {id, title, starts, email, record, created, ask, link, panel_link, expires,
                                        relay, rid, host_key, error, started, ended, meeting, pack, share}
    work/_webinars/<id>/live.json      the host page's last word
    work/_webinars/<id>/events.jsonl   chat, deletions, Q&A, polls and their results, the stage, the presented page
    work/_webinars/<id>/registrants.json  who registered (personal data: kept here, never in the pack)
    work/_webinars/<id>/pack/          the webinar's pack: replay.html (offline), data.json, chat.md, qa.json,
                                        polls.json, and the stage's recording (stage.webm, sound.m4a) once in Meetings

The host key (the webinar's own, not the relay's HOST_KEY) is kept here as a lesson's trainer key is (rooms.py): it
lets Spark share and revoke the webinar's replay. Nothing here talks to an AI or sends anything to anyone; sharing
the replay goes to Spark Calls' own relay, sealed (room/relay/share.mjs).
"""

from __future__ import annotations

import json
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from . import meetings, rooms

FOLDER = "_webinars"
ASKS = ("link", "start")
FORMAT = "spark-webinar/1"
REPLAY = Path(__file__).resolve().parent.parent / "calls" / "webinar-replay.html"
EVENT_KINDS = {"chat", "del", "qa", "poll", "poll-close", "results", "snap", "stage", "state", "settings"}
MAX_EVENTS = 2000  # in one post: the host page sends every 2 s
MAX_SNAPS = 200    # pages presented, as the pack keeps them (each change, 10 s apart at least)
SHARE_DAYS = (7, 30, 90)
SHARE_MAX = 100 * 1024 * 1024
_lock = threading.Lock()


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def root(work: Path) -> Path:
    return work / FOLDER


def folder(work: Path, wid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9]{12}", wid or ""):
        raise Refused(404, f"no webinar {wid!r}")
    d = root(work) / wid
    if not (d / "webinar.json").is_file():
        raise Refused(404, f"no webinar {wid!r}")
    return d


def _load(d: Path) -> dict:
    return json.loads((d / "webinar.json").read_text())


def _write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1))
    tmp.replace(path)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


PUBLIC = ("id", "title", "starts", "email", "record", "created", "ask", "link", "panel_link", "expires", "error",
          "started", "ended", "meeting")


def view(w: dict) -> dict:
    """A webinar as Claude and the window see it: never its keys."""
    out = {k: w.get(k) for k in PUBLIC}
    out["pack"] = bool(w.get("pack"))
    share = w.get("share")
    out["shared"] = share if share and not share.get("revoked") and share.get("expires", 0) > time.time() * 1000 else None
    return out


def create(work: Path, title: str, starts: str = "", email: bool = False, record: bool = True) -> dict:
    title = " ".join(str(title or "").split())[:120]
    if not title:
        raise Refused(400, 'title: what the webinar is ("Since or for: the webinar")')
    if not isinstance(email, bool) or not isinstance(record, bool):
        raise Refused(400, "email and record: true or false")
    when = ""
    if starts:
        try:
            when = datetime.fromisoformat(str(starts).replace("Z", "+00:00")).astimezone().isoformat(timespec="minutes")
        except ValueError:
            raise Refused(400, "starts: a date and time (2026-12-10T18:00)") from None
    if not rooms.calls_relay():
        raise Refused(409, "Spark Calls is not set up (Settings, Calls: the relay and its key)")
    w = {"id": secrets.token_hex(6), "title": title, "starts": when or None, "email": email, "record": record,
         "created": _now(), "ask": "link", "link": None, "panel_link": None, "expires": None, "error": None,
         "started": None, "ended": None, "meeting": None}
    with _lock:
        _write(root(work) / w["id"] / "webinar.json", w)
    return w


def listing(work: Path) -> list[dict]:
    out = []
    if root(work).is_dir():
        for d in sorted(root(work).iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                out.append(_load(d))
            except (OSError, ValueError):
                continue
    return out


def get(work: Path, wid: str) -> dict:
    return _load(folder(work, wid))


def asks(work: Path) -> list[dict]:
    """What the shell is to do, with what it needs (its keys only for a window it opens)."""
    out = []
    for w in listing(work):
        if w.get("ask") == "link":
            out.append({k: w.get(k) for k in ("id", "title", "starts", "email", "record", "ask")})
        elif w.get("ask") == "start":
            out.append({**{k: w.get(k) for k in ("id", "title", "ask", "relay", "rid")}})
    return out


def start(work: Path, wid: str) -> dict:
    with _lock:
        d = folder(work, wid)
        w = _load(d)
        if not w.get("link"):
            raise Refused(409, w.get("error") or "its link is not made yet: Spark makes it while it is open")
        if w.get("ended"):
            raise Refused(409, "this webinar has ended")
        w["ask"], w["error"] = "start", None
        _write(d / "webinar.json", w)
    return w


def answer(work: Path, wid: str, body: dict) -> dict:
    """The shell's answer: {link, panel_link, expires, relay, rid, host_key} made, {started: true}, or {error}."""
    with _lock:
        d = folder(work, wid)
        w = _load(d)
        if isinstance(body.get("error"), str):
            w["error"], w["ask"] = body["error"][:300], None
        link = body.get("link")
        if isinstance(link, str) and re.fullmatch(r"https?://[\w.:-]+/w/[\w-]{22}", link):
            rid = link.rsplit("/", 1)[1]
            panel = body.get("panel_link")
            key = body.get("host_key")
            if not (isinstance(panel, str) and panel.startswith(link + "#panel=") and isinstance(key, str) and re.fullmatch(r"[\w-]{20,64}", key)):
                raise Refused(400, "a webinar's link comes with its panel link and its host key")
            w.update({"link": link, "panel_link": panel, "rid": rid, "relay": link.split("/w/")[0], "host_key": key,
                      "expires": str(body.get("expires") or "")[:40] or None, "error": None})
            if w.get("ask") == "link":
                w["ask"] = None
        if body.get("started") is True:
            w["started"], w["ask"] = w.get("started") or _now(), None
        _write(d / "webinar.json", w)
    return w


# ------------------------------------------------------------------------------------------------ while it runs

def _clean_event(e) -> dict | None:
    if not isinstance(e, dict) or e.get("k") not in EVENT_KINDS or not isinstance(e.get("t"), (int, float)):
        return None
    out = json.loads(json.dumps(e))  # a plain copy
    if out["k"] == "snap" and isinstance(out.get("html"), str) and len(out["html"]) > 300_000:
        return None
    if out["k"] == "chat":
        out["text"] = str(out.get("text", ""))[:500]
        out["name"] = str(out.get("name", ""))[:60]
    return out


def post_live(work: Path, wid: str, body: dict) -> dict:
    """What the host's window posts every 2 s: the live view, the events since; at the end, the registrations."""
    d = folder(work, wid)
    live = body.get("live")
    if not isinstance(live, dict):
        raise Refused(400, "live: what is going on")
    events = body.get("events") or []
    if not isinstance(events, list) or len(events) > MAX_EVENTS:
        raise Refused(400, f"events: a list, {MAX_EVENTS} at most")
    with _lock:
        _write(d / "live.json", {"at": _now(), **live})
        kept = [x for x in (_clean_event(e) for e in events) if x]
        if kept:
            with (d / "events.jsonl").open("a") as f:
                for e in kept:
                    f.write(json.dumps(e, ensure_ascii=False) + "\n")
        w = _load(d)
        if live.get("state") == "live" and not w.get("started"):
            w["started"] = _now()
        rec = live.get("recording") or {}
        # a meeting's slug is its folder's name ("2026-12-08 18-34 Since or for the webinar"), spaces and all
        if isinstance(rec, dict) and isinstance(rec.get("slug"), str) and len(rec["slug"]) <= 200 and meetings.is_slug(rec["slug"]):
            w["meeting"] = rec["slug"]
        if body.get("final") is True:
            w["ended"] = w.get("ended") or _now()
            regs = body.get("registrants") or []
            if isinstance(regs, list):
                clean = [{"name": str(r.get("name", ""))[:60], **({"email": str(r["email"])[:254]} if w.get("email") and r.get("email") else {}),
                          "at": str(r.get("at", ""))[:40]} for r in regs[:5000] if isinstance(r, dict)]
                _write(d / "registrants.json", {"email_asked": bool(w.get("email")), "list": clean})
        _write(d / "webinar.json", w)
    if body.get("final") is True:
        threading.Thread(target=lambda: _pack_quietly(work, wid), daemon=True).start()
    return {"ok": True, "events": len(kept)}


def live_view(work: Path, wid: str) -> dict:
    d = folder(work, wid)
    w = _load(d)
    live = rooms.load(d / "live.json")
    if not live:
        return {"webinar": view(w), "live": None,
                "said": "Nothing from the webinar's window yet: it is not running (Start, on its row in Meet, opens it)."}
    age = None
    try:
        age = round(time.time() - datetime.strptime(live["at"], "%Y-%m-%dT%H:%M:%S%z").timestamp())
    except (KeyError, ValueError):
        pass
    return {"webinar": view(w), "seconds_ago": age, **{k: v for k, v in live.items() if k != "at"}}


def read_events(d: Path) -> list[dict]:
    return rooms.read_jsonl(d / "events.jsonl")


# ------------------------------------------------------------------------------------------------ the pack

def _pack_quietly(work: Path, wid: str) -> None:
    time.sleep(1)
    try:
        build_pack(work, wid)
    except Exception as exc:  # noqa: BLE001  kept for the window and Claude to see
        try:
            with _lock:
                d = folder(work, wid)
                w = _load(d)
                w["error"] = f"the pack could not be written: {exc}"[:300]
                _write(d / "webinar.json", w)
        except Refused:
            pass


def _epoch(value) -> float | None:
    if isinstance(value, (int, float)):
        return float(value) / (1000 if value > 1e11 else 1)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def build_pack(work: Path, wid: str) -> dict:
    """The webinar's pack, from its events: the chat (without what was taken down), the Q&A as it ended, the polls
    and their last results, each page presented (when it changed), the stage's recording once it is in Meetings, and
    replay.html to play it offline. Never the registrations, nor anyone's email."""
    d = folder(work, wid)
    w = _load(d)
    live = rooms.load(d / "live.json") or {}
    events = read_events(d)
    t0 = _epoch(live.get("started")) or (min((e["t"] for e in events), default=time.time() * 1000) / 1000)
    t1 = max((e["t"] for e in events), default=t0 * 1000) / 1000
    gone = {m for e in events if e["k"] == "del" for m in e.get("mids", [])}
    timeline, snaps, last_html = [], 0, None
    qa, polls = {}, {}
    for e in events:
        t = round(max(0.0, e["t"] / 1000 - t0), 1)
        k = e["k"]
        if k == "chat" and e.get("mid") not in gone:
            timeline.append({"t": t, "k": k, "mid": e.get("mid"), "name": e.get("name", ""), "role": e.get("role"), "text": e.get("text", "")})
        elif k == "snap":
            html = e.get("html")
            if e.get("off"):
                timeline.append({"t": t, "k": k, "off": True})
                last_html = None
            elif isinstance(html, str) and html != last_html and snaps < MAX_SNAPS:
                snaps += 1
                last_html = html
                timeline.append({"t": t, "k": k, "html": html, "sy": e.get("sy", 0), "title": e.get("title", "")})
        elif k in ("poll", "results") and isinstance(e.get("poll"), dict):
            p = e["poll"]
            polls[p.get("pid")] = {**polls.get(p.get("pid"), {}), **p}
            timeline.append({"t": t, "k": k, "poll": p})
        elif k == "qa" and isinstance(e.get("q"), dict):
            q = e["q"]
            qa[q.get("qid")] = {kk: q.get(kk) for kk in ("qid", "text", "name", "votes", "answered", "gone", "at")}
        elif k in ("state", "stage", "settings", "poll-close"):
            timeline.append({"t": t, "k": k, **{kk: v for kk, v in e.items() if kk not in ("t", "k")}})
    out = d / "pack"
    tmp = d / "pack.partial"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    data = {"format": FORMAT, "title": w["title"], "started": live.get("started") or w.get("started"),
            "ended": w.get("ended"), "duration": round(max(0.0, t1 - t0), 1), "peak": live.get("peak"),
            "stage": live.get("stage", []), "events": timeline,
            "qa": [q for q in qa.values() if not q.get("gone")], "polls": list(polls.values()), "video": None,
            "sound": None, "offset": 0, "meeting": w.get("meeting")}
    # the stage's recording, from Meetings (where the shell put it): its picture and its sound beside the replay
    if w.get("meeting"):
        try:
            md = meetings.folder(w["meeting"], work)
            m = meetings.load(md / "meeting.json")
            vid = md / "video" / "speaker.webm"
            snd = md / "audio" / "mic.m4a"
            if vid.is_file():
                shutil.copyfile(vid, tmp / "stage.webm")
                data["video"] = "stage.webm"
            if snd.is_file():
                shutil.copyfile(snd, tmp / "sound.m4a")
                data["sound"] = "sound.m4a"
            began = _epoch(m.get("started"))
            if began:
                data["offset"] = round(max(0.0, began - t0), 1)
        except (meetings.Refused, OSError, ValueError, KeyError):
            pass
    chat = [e for e in timeline if e["k"] == "chat"]
    _write(tmp / "data.json", data)
    _write(tmp / "qa.json", data["qa"])
    _write(tmp / "polls.json", data["polls"])
    (tmp / "chat.md").write_text(f"# {w['title']}: the chat\n\n" + "\n".join(
        f"- {int(e['t'] // 60)}:{int(e['t'] % 60):02d} **{e['name']}**: {e['text']}" for e in chat) + "\n")
    page = REPLAY.read_text().replace("<script>\n'use strict';", '<script src="data.js"></script>\n<script>\n\'use strict\';', 1)
    (tmp / "data.js").write_text("window.WEBINAR_DATA = " + json.dumps(data, ensure_ascii=False) + ";\n")
    (tmp / "replay.html").write_text(page)
    (tmp / "README.md").write_text(README)
    with _lock:
        shutil.rmtree(out, ignore_errors=True)
        tmp.replace(out)
        w = _load(d)
        w["pack"] = {"folder": str(out), "at": _now()}
        _write(d / "webinar.json", w)
    return pack_summary(work, wid)


def pack_summary(work: Path, wid: str) -> dict:
    d = folder(work, wid)
    w = _load(d)
    if not w.get("pack"):
        raise Refused(409, "no pack yet: it is written when the webinar ends")
    data = json.loads((d / "pack" / "data.json").read_text())
    chat = [e for e in data["events"] if e["k"] == "chat"]
    regs = rooms.load(d / "registrants.json") or {}
    return {"webinar": view(w), "folder": w["pack"]["folder"], "replay": str(Path(w["pack"]["folder"]) / "replay.html"),
            "duration_s": data["duration"], "peak_watching": data.get("peak"), "registered": len(regs.get("list", [])),
            "stage": data.get("stage"), "chat_count": len(chat),
            "chat": [{"t": e["t"], "name": e["name"], "text": e["text"]} for e in chat[-500:]],
            "qa": sorted(data["qa"], key=lambda q: -(q.get("votes") or 0)), "polls": data["polls"],
            "pages_presented": sorted({e.get("title") or "a page" for e in data["events"] if e["k"] == "snap" and not e.get("off")}),
            "recording": {"meeting": w.get("meeting"), "video": bool(data.get("video")), "sound": bool(data.get("sound"))}}


# ------------------------------------------------------------------------------------------------ the replay, shared

def share(work: Path, wid: str, days=30, sound=False) -> dict:
    """The replay sealed with a key of its own and put on the relay, under the webinar, until `days` from now: its link
    (/wr/<id>#k=…) opens it in any browser, the relay never able to read it. What goes: the chat, the Q&A, the polls,
    the pages presented; the stage's sound only with `sound`. Never the registrations."""
    if days not in SHARE_DAYS:
        raise Refused(400, f"days: one of {', '.join(map(str, SHARE_DAYS))}")
    if not isinstance(sound, bool):
        raise Refused(400, "sound: true or false")
    d = folder(work, wid)
    w = _load(d)
    if not w.get("pack"):
        raise Refused(409, "no pack to share: it is written when the webinar ends")
    if not w.get("host_key") or not w.get("rid"):
        raise Refused(409, "this webinar was never made on the relay")
    out = Path(w["pack"]["folder"])
    data = json.loads((out / "data.json").read_text())
    data = {**data, "video": None, "sound": None}
    parts = [{"name": "data", "json": data}]
    listed = [{"name": "data", "kind": "data"}]
    if sound and (out / "sound.m4a").is_file():
        parts.append({"name": "sound", "path": str(out / "sound.m4a")})
        listed.append({"name": "sound", "kind": "sound", "label": "The stage", "type": "audio/mp4"})
    weight = len(json.dumps(data)) + sum(Path(p["path"]).stat().st_size for p in parts if "path" in p)
    if weight > SHARE_MAX:
        raise Refused(413, f"the replay with its sound is {weight // 1048576} MB; {SHARE_MAX // 1048576} MB at most: share it without the sound")
    secret = w.get("share_secret") or secrets.token_urlsafe(32)
    expires = int(time.time() * 1000) + days * 86400 * 1000
    job = {"relay": w["relay"], "room": w["rid"], "secret": secret, "trainer_key": w["host_key"], "expires": expires,
           "base": f"/webinars/{w['rid']}/pack", "viewer": True,
           "manifest": {"format": "spark-pack/1", "title": w["title"], "parts": listed, "shared_at": _now()}, "parts": parts}
    cmd, env = rooms._share_node()
    run = subprocess.run(cmd + [str(rooms.ROOM_DIR / "relay" / "share.mjs")], input=json.dumps(job).encode(),
                         capture_output=True, env=env, timeout=30 * 60)
    if run.returncode != 0:
        raise Refused(502, "the replay could not be shared: " + (run.stderr.decode(errors="replace").strip()[-300:] or f"exit {run.returncode}"))
    done = json.loads(run.stdout.decode().strip().splitlines()[-1])
    st = {"shared_at": _now(), "expires": done["expires"], "days": days, "sound": "sound" in done["parts"], "bytes": done["bytes"]}
    with _lock:
        w = _load(d)
        w["share_secret"], w["share"] = secret, st
        _write(d / "webinar.json", w)
    return {"webinar": wid, "link": f"{w['relay']}/wr/{w['rid']}#k={secret}", **st}


def unshare(work: Path, wid: str) -> dict:
    d = folder(work, wid)
    w = _load(d)
    if not w.get("host_key"):
        raise Refused(409, "nothing was shared")
    req = urllib.request.Request(f"{w['relay']}/webinars/{w['rid']}/pack", method="DELETE",
                                 headers={"Authorization": f"Bearer {w['host_key']}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            res.read()
    except urllib.error.HTTPError as exc:
        if exc.code != 409:
            raise Refused(502, f"the relay said {exc.code}: the replay may still be shared") from None
    except OSError as exc:
        raise Refused(502, f"the relay could not be reached ({exc}): the replay may still be shared") from None
    with _lock:
        w = _load(d)
        st = w.get("share") or {}
        st["revoked"] = _now()
        w["share"] = st
        _write(d / "webinar.json", w)
    return {"webinar": wid, "revoked": st["revoked"]}


README = """# A webinar's pack (spark-webinar/1)

Made by Spark when the webinar ended, on the host's computer. Open **replay.html** (it works offline, from this
folder): the stage's recording when there is one, and beside it, as they were at each moment, the chat, the polls and
the page presented; the Q&A as it ended.

- data.json: everything the replay shows (times in seconds from the start)
- chat.md: the chat, without what the host took down
- qa.json: the questions, their votes, answered or not
- polls.json: each poll and its last results (combined: never who answered what)
- stage.webm, sound.m4a: the stage's recording (from Spark's Meetings), when it was recorded

Who registered is not in the pack: Spark keeps it beside it, for the host alone.
The format: this file, and docs/MEETING-PACKAGE.md for the recording's meeting package.
"""
