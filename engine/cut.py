"""cut: the cut list edited by operations, the transcript seen through it, and frames.

The AI chat app edits work/<slug>/04-edit.json through the MCP, one list of
operations at a time, all or nothing. Pieces are numbered from 0 as the list
stands when each operation runs, so a list reads in order: after a drop, the
pieces behind it move up one. Times are seconds of the recording (source time),
as the transcript and a draft's burned-in clock give them.

  {"op": "trim", "piece": 3, "start": 61.2, "end": 70.0}   either edge, or both
  {"op": "drop", "piece": 3}
  {"op": "split", "piece": 3, "at": 65.0}                  two pieces, cut at 65 s
  {"op": "move", "piece": 3, "to": 0}
  {"op": "insert", "start": 12.0, "end": 15.5}             after the last piece that starts before it, or
                                                           "at": a place in the list; "source": screen
                                                           (default) or camera
  {"op": "zoom", "piece": 3, "zoom": 1.08}                 1 (none) to 3, into the middle of the picture
  {"op": "source", "piece": 3, "source": "camera"}
  {"op": "speed", "piece": 3, "speed": 1.5}               1 (none) to 2, the sound kept at its pitch

A trim or a drop may say why ("why": "says it again at 2:10"): kept in the cut list's
"reasons" for the stretch it takes out, and shown to the creator beside it (`removed`).

The draft and the final are rendered again on their next run when the cut has
changed (yt.stage_render compares the filter graph it would use).
"""

import json
import math
import subprocess
from pathlib import Path

from .codewords import VOCABULARY
from .publish import length, teaser_length
from .yt import FONT, gaps, merge, subtract

MAX_ZOOM = 3.0
MAX_SPEED = 2.0       # 2026-10-23's; a voice at 2× still reads, and atempo does it in one pass
MAX_WHY = 200         # characters: a few words the creator reads beside the stretch
MAX_SHEET = 30        # frames on one contact sheet
SHEET_COLUMNS = 5
SHEET_WIDTH = 384     # pixels per frame on a contact sheet
SOURCES = ("screen", "camera")


class BadEdit(ValueError):
    pass


def seconds(op: dict, key: str, required: bool = True) -> float | None:
    value = op.get(key)
    if value is None and not required:
        return None
    if type(value) not in (int, float) or not math.isfinite(value):
        raise BadEdit(f"{key} must be a number of seconds")
    return round(float(value), 3)


def place(op: dict, key: str, n: int) -> int:
    value = op.get(key)
    if type(value) is not int or not 0 <= value < n:
        raise BadEdit(f"{key} must be a piece number, 0 to {n - 1}")
    return value


def stats(pieces: list[dict]) -> dict:
    return {"result": round(sum(length(p) for p in pieces), 1),
            "cuts": sum(1 for p, q in zip(pieces, pieces[1:]) if abs(q["start"] - p["end"]) > 1e-6)}


def apply(edit: dict, signals: dict, ops: list) -> dict:
    """The cut list after `ops`, every piece checked; raises BadEdit naming the operation that failed."""
    duration = min(signals["until"] or signals["duration"], signals["duration"])
    shortest = 2 / signals["fps"]
    has_camera = signals["layout"]["camera"] is not None

    def check(p: dict) -> dict:
        if not 0 <= p["start"] < p["end"] <= duration + 1e-6:
            raise BadEdit(f"{p['start']}–{p['end']} s is not inside the recording (0–{duration:g} s)")
        if p["end"] - p["start"] < shortest:
            raise BadEdit(f"{p['start']}–{p['end']} s is shorter than two frames")
        if p["source"] not in SOURCES:
            raise BadEdit(f"source must be one of {', '.join(SOURCES)}")
        if p["source"] == "camera" and not has_camera:
            raise BadEdit("this recording has no camera")
        if type(p["zoom"]) not in (int, float) or not 1 <= p["zoom"] <= MAX_ZOOM:
            raise BadEdit(f"zoom must be 1 to {MAX_ZOOM:g}")
        speed = p.get("speed", 1.0)
        if type(speed) not in (int, float) or not 1 <= speed <= MAX_SPEED:
            raise BadEdit(f"speed must be 1 to {MAX_SPEED:g}")
        return p

    if not isinstance(ops, list) or not ops:
        raise BadEdit("ops must be a list of operations")
    pieces = [dict(p) for p in edit["pieces"]]
    reasons = [dict(r) for r in edit.get("reasons", [])]

    def taken_out(a: float, b: float, why: str | None) -> None:
        if why and b > a:
            reasons.append({"start": a, "end": b, "why": why})

    for k, op in enumerate(ops):
        name = op.get("op") if isinstance(op, dict) else None
        try:
            if name is None:
                raise BadEdit('each operation is an object with an "op"')
            why = op.get("why")
            if why is not None and (type(why) is not str or not why.strip() or len(why) > MAX_WHY):
                raise BadEdit(f"why must be a few words, at most {MAX_WHY} characters")
            why = why.strip() if why else None
            n = len(pieces)
            if name == "trim":
                i = place(op, "piece", n)
                start, end = seconds(op, "start", False), seconds(op, "end", False)
                if start is None and end is None:
                    raise BadEdit("trim needs a start, an end, or both")
                p = dict(pieces[i])
                p["start"] = p["start"] if start is None else start
                p["end"] = p["end"] if end is None else end
                old, pieces[i] = pieces[i], check(p)
                taken_out(old["start"], p["start"], why)
                taken_out(p["end"], old["end"], why)
            elif name == "drop":
                p = pieces.pop(place(op, "piece", n))
                taken_out(p["start"], p["end"], why)
            elif name == "split":
                i = place(op, "piece", n)
                at = seconds(op, "at")
                p = pieces[i]
                if not p["start"] < at < p["end"]:
                    raise BadEdit(f"{at} s is not inside piece {i} ({p['start']}–{p['end']} s)")
                pieces[i:i + 1] = [check({**p, "end": at}), check({**p, "start": at})]
            elif name == "move":
                p = pieces.pop(place(op, "piece", n))
                pieces.insert(place(op, "to", n), p)
            elif name == "insert":
                p = check({"start": seconds(op, "start"), "end": seconds(op, "end"),
                           "source": op.get("source", "screen"), "zoom": 1.0})
                # By default after the last piece that starts before it, so a piece moved to the front
                # (a cold open) doesn't pull it there too.
                at = (place(op, "at", n + 1) if "at" in op
                      else next((j + 1 for j in reversed(range(n)) if pieces[j]["start"] < p["start"]), 0))
                pieces.insert(at, p)
                # A stretch brought back is no longer out, whatever was said when it was taken out.
                reasons = [{**r, "start": a, "end": b} for r in reasons
                           for a, b in subtract([[r["start"], r["end"]]], [[p["start"], p["end"]]])]
            elif name == "zoom":
                i = place(op, "piece", n)
                pieces[i] = check({**pieces[i], "zoom": op.get("zoom")})
            elif name == "source":
                i = place(op, "piece", n)
                pieces[i] = check({**pieces[i], "source": op.get("source")})
            elif name == "speed":
                i = place(op, "piece", n)
                p = check({**pieces[i], "speed": op.get("speed")})
                # Kept only when it is not 1, so a cut list nobody sped up reads as it always has.
                p["speed"] = round(float(p.pop("speed")), 3)
                pieces[i] = p if p["speed"] != 1 else {k: v for k, v in p.items() if k != "speed"}
            else:
                raise BadEdit("not an operation: trim, drop, split, move, insert, zoom, source or speed")
        except BadEdit as exc:
            raise BadEdit(f"operation {k} ({name}): {exc}") from None
    if not pieces:
        raise BadEdit("that leaves nothing of the video")
    out = {k: v for k, v in edit.items() if k != "reasons"}
    return {**out, "pieces": pieces, "stats": {**edit["stats"], **stats(pieces)}, **({"reasons": reasons} if reasons else {})}


# --------------------------------------------------------------------------
# the transcript, through the cut
# --------------------------------------------------------------------------

def out_time(pieces: list[dict], t: float) -> float | None:
    """Where a moment of the recording falls in the cut video, or None when it is cut."""
    at = 0.0
    for p in pieces:
        if p["start"] <= t < p["end"]:
            return round(at + (t - p["start"]) / p.get("speed", 1.0), 2)
        at += length(p)
    return None


TAKES = {"off the record": "Off the record",
         "cut that": "You said \u201cCut that.\u201d after it",
         "say again": "A take you said again (\u201cSay that again.\u201d)"}
SHORTEST_GAP = 0.05   # seconds: a cut this short is the join between two pieces, not a stretch taken out
HEARD = 0.1           # seconds of sound inside a stretch taken out before it counts as something heard


def counts(s: dict, a: float, b: float) -> bool:
    """Without the measured sounds: whether a segment is in a stretch taken out, not just trimmed at its
    edge by the air around a cut."""
    inside = min(b, s["end"]) - max(a, s["start"])
    return inside > 0 and inside >= min(0.5, (s["end"] - s["start"]) / 2)


def removed(segments: list[dict], edit: dict, duration: float, lead: float = 0.0,
            sounds: list[list[float]] | None = None) -> list[dict]:
    """Each stretch of the recording the cut leaves out, in the recording's time, with the segments heard in
    it and why, the biggest reason first: words taken out in an edit (with the edit's why when it gave one),
    a take the code words cut, a code word, a sound with no words, a pause. What was heard is the measured
    sounds (01-signals.json) when given: a transcript's segment times are a second or two loose, and a long
    segment spans its own pauses. `out` is where the cut video goes on from (after the teaser), None after
    the last piece."""
    pieces = edit["pieces"]
    found = []
    for a, b in gaps(merge([[p["start"], p["end"]] for p in pieces]), 0.0, duration):
        if b - a < SHORTEST_GAP:
            continue
        if sounds is None:
            heard, mine = None, [s for s in segments if counts(s, a, b)]
        else:
            heard = [[max(x, a), min(y, b)] for x, y in sounds if min(y, b) - max(x, a) >= HEARD]
            mine = [s for s in segments if any(s["start"] < y and s["end"] > x for x, y in heard)]
        role = {s.get("role", "learner") for s in mine}
        whys = list(dict.fromkeys(r["why"] for r in edit.get("reasons", []) if r["start"] < b and r["end"] > a))
        if "learner" in role:
            kind, reason = "edit", "; ".join(whys) or "Words taken out, no reason given"
        elif "cut" in role:
            kind = "take"
            reason = "; ".join(dict.fromkeys(TAKES.get(s["why"], s["why"]) for s in mine if s.get("role") == "cut"))
        elif "code" in role:
            kind = "code"
            said = [VOCABULARY.get(s.get("code"), s.get("code") or "") for s in mine if s.get("role") == "code"]
            reason = "Code word: " + ", ".join(f"\u201c{c}\u201d" for c in dict.fromkeys(said))
        elif heard or (heard is None and any(x["start"] < b and x["end"] > a for x in edit.get("dropped", []))):
            kind, reason = "sound", "A sound with no words"
        else:
            kind = "pause"
            reason = "Silence before you start" if a == 0 else "Silence after you finish" if b >= duration else "A pause"
        if whys and kind != "edit":
            reason += "; " + "; ".join(whys)
        after = out_time(pieces, b)
        found.append({"start": round(a, 3), "end": round(b, 3), "kind": kind, "reason": reason,
                      "segments": [s["id"] for s in mine if "id" in s],
                      "out": None if after is None else round(lead + after, 2)})
    return found


def transcript(d: Path, start: float | None = None, end: float | None = None) -> dict:
    """Each segment with its role and how much of it the cut keeps, and where (`out`, in the cut video's
    time, after the teaser when there is one: what chapters are written in). Code words applied when that
    stage is done. With a cut list, the stretches it takes out and why (`removed`)."""
    codes = next((d / n for n in ("03-codewords.json", "03-ingest.json") if (d / n).exists()), None)
    if codes:
        found = json.loads(codes.read_text())
    elif (d / "02-transcript.json").exists():
        found = {"segments": json.loads((d / "02-transcript.json").read_text()), "notes": [], "markers": [],
                 "flags": []}
    else:
        raise FileNotFoundError("no transcript yet")
    edit = d / "04-edit.json"
    found_edit = json.loads(edit.read_text()) if edit.exists() else None
    pieces = found_edit["pieces"] if found_edit else None
    lead = teaser_length(found_edit) if found_edit else 0.0  # the final video plays the teaser first (extras.py)
    a, b = start if start is not None else -math.inf, end if end is not None else math.inf
    segments = []
    for s in found["segments"]:
        if s["end"] <= a or s["start"] >= b:
            continue
        row = {k: s[k] for k in ("id", "start", "end", "text") if k in s}
        row["role"] = s.get("role", "learner")
        for k in ("why", "code"):
            if k in s:
                row[k] = s[k]
        if pieces is not None:
            inside = [(max(p["start"], s["start"]), min(p["end"], s["end"])) for p in pieces
                      if p["start"] < s["end"] and p["end"] > s["start"]]
            said = s["end"] - s["start"]
            row["kept"] = round(min(sum(y - x for x, y in inside) / said, 1.0), 2) if said > 0 else 0.0
            row["out"] = round(lead + out_time(pieces, min(x for x, _ in inside)), 2) if inside else None
        segments.append(row)
    within = lambda x: a <= x["at"] < b
    out = {"segments": segments, "notes": list(filter(within, found["notes"])),
           "markers": list(filter(within, found["markers"])), "flags": found["flags"]}
    if found_edit is not None:
        signals = d / "01-signals.json"
        if signals.exists():
            sig = json.loads(signals.read_text())
            duration, sounds = min(sig["until"] or sig["duration"], sig["duration"]), sig.get("sounds")
        else:
            duration, sounds = max([s["end"] for s in found["segments"]] + [p["end"] for p in pieces]), None
        out["removed"] = [r for r in removed(found["segments"], found_edit, duration, lead, sounds)
                          if r["end"] > a and r["start"] < b]
    return out


# --------------------------------------------------------------------------
# frames
# --------------------------------------------------------------------------

def picture(signals: dict, source: str, crop: list[int] | None) -> list[int]:
    """x, y, w, h in the recording's frame: the screen or the camera, or a region of it."""
    if source == "full":
        box = [0, 0, signals["width"], signals["height"]]
    elif source in SOURCES and signals["layout"][source]:
        box = signals["layout"][source]
    else:
        raise BadEdit(f"no {source} in this recording")
    if crop is None:
        return box
    x, y, w, h = crop
    if min(crop) < 0 or w < 16 or h < 16 or x + w > box[2] or y + h > box[3]:
        raise BadEdit(f"crop {crop} is not inside the {source} ({box[2]}×{box[3]})")
    return [box[0] + x, box[1] + y, w, h]


def check_time(signals: dict, t: float) -> None:
    if not 0 <= t < signals["duration"]:
        raise BadEdit(f"{t} s is not inside the recording (0–{signals['duration']:g} s)")


def frame(signals: dict, t: float, source: str = "screen", crop: list[int] | None = None,
          width: int | None = None) -> bytes:
    """One frame as a JPEG, the picture's own size unless `width` is given."""
    check_time(signals, t)
    x, y, w, h = picture(signals, source, crop)
    width = min(width or w, w)
    return subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", signals["video"],
                           "-frames:v", "1", "-vf", f"crop={w}:{h}:{x}:{y},scale={width}:-2",
                           "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe", "-"],
                          capture_output=True, check=True).stdout


def contact_sheet(signals: dict, times: list[float], source: str = "screen") -> bytes:
    """Many frames on one JPEG, each with its time, so the AI looks at a stretch of video for one
    image's worth of tokens."""
    if not 1 <= len(times) <= MAX_SHEET:
        raise BadEdit(f"1 to {MAX_SHEET} times on one sheet")
    for t in times:
        check_time(signals, t)
    x, y, w, h = picture(signals, source, None)
    tw, th = SHEET_WIDTH, round(h * SHEET_WIDTH / w / 2) * 2
    inputs, lines = [], []
    for i, t in enumerate(times):
        inputs += ["-ss", f"{t:.3f}", "-i", signals["video"]]
        label = f"{int(t) // 60}\\:{t % 60:04.1f}"
        lines.append(f"[{i}:v]trim=end_frame=1,crop={w}:{h}:{x}:{y},scale={tw}:{th},setsar=1,"
                     f"drawtext=fontfile={FONT}:text='{label}':fontsize=20:fontcolor=white"
                     f":box=1:boxcolor=black@0.6:boxborderw=4:x=6:y=6[f{i}]")
    cols = min(len(times), SHEET_COLUMNS)
    if len(times) == 1:
        out = "[f0]"
    else:
        layout = "|".join(f"{(i % cols) * tw}_{(i // cols) * th}" for i in range(len(times)))
        lines.append("".join(f"[f{i}]" for i in range(len(times)))
                     + f"xstack=inputs={len(times)}:layout={layout}:fill=black[sheet]")
        out = "[sheet]"
    return subprocess.run(["ffmpeg", "-loglevel", "error", *inputs, "-filter_complex", ";".join(lines),
                           "-map", out, "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "4", "-f", "image2pipe", "-"],
                          capture_output=True, check=True).stdout
