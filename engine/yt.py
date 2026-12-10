"""yt: a YouTube tutorial cut from one OBS recording of the screen and the camera side by side.

    python3 -m engine yt ~/Movies/tutorial.mkv [--slug tutorial] [--draft]

OBS records one wide canvas (3840×1080): the screen share in the left half, the
camera in the right (--camera-left for the other way round). One file, so the
two pictures cannot drift apart, and one sound track from the mic. A 16:9
recording is taken as screen only: the same cut, without the camera.

Files in work/<slug>/, each skipped when it exists (delete one to redo it):

  01-signals.json     measured on this Mac: where there is sound (20 ms loudness
                      against the recording's own room noise), and where the
                      screen half is still (ffmpeg freezedetect).
  02-transcript.json  Gemini hears the sound only, in ~5 min windows: segments
                      of speech, every code word in a segment of its own. Or
                      whisper.cpp on this Mac (--transcriber whisper, or "auto"
                      with no key or no network), hearing only the sound found
                      in 01-signals.json; each segment says which wrote it ("by").
  03-codewords.json   the code words applied, as for a screencast ("cut that",
                      "say that again", off the record, notes), plus the switches
                      to and from the camera.
  04-edit.json        the cut list: pieces of the recording in order, each from
                      the screen or the camera. Plain JSON, safe to edit by hand.
  draft.mp4           --draft: small and fast, the source time burned in, for
                      checking the cut list.
  <slug>.mp4          the video for YouTube. Both are rendered again when the cut
                      list has changed since (`render` redoes either, or a
                      stretch of the draft, without the stages before it).

Kept: every word the creator says to the viewer, with a little air either side; a
pause longer than MAX_PAUSE shrinks to KEEP_PAUSE; a silence on the screen share
is kept whole while the screen moves (a build running, a page loading), never on
the camera. Cut: the code words, the takes they drop, and any sound the
transcript has no words for (the chair rolling back, the mic being handled).
The words come from Gemini, the times from the sound: a segment's start and end
are only good to ±0.3 s, the loudness to 20 ms.
"""

import array
import json
import math
import re
import subprocess
from fractions import Fraction
from pathlib import Path

from . import codewords, whisper
from .ingest import WORK, apply_codewords, load, mmss, rel, run, save, stage_transcribe, workdir

TRANSCRIBE_MODEL = "gemini-3.1-pro-preview"
# Sound alone, it thought for 62,911 tokens over 35 s ($0.76, yt-smoke); a screencast's video takes 3–10k.
THINKING = "low"
# The code words that do something here; any other is still cut, and does nothing else.
CODES = ("presentation", "screen", "end_presentation", "note", "off_record", "on_record", "cut_that", "say_again")

FRAME = 0.02             # seconds per loudness reading
FLOOR, LOUD = 10, 95     # percentiles of those readings taken as the room and the voice
RISE = 0.3               # sound is louder than the room by this share of the way to the voice…
MIN_RISE = 8.0           # …and by at least this many dB
INSIDE_SPEECH = 0.2      # a quieter gap shorter than this is between syllables, not a pause
MIN_SOUND = 0.1          # a louder burst shorter than this is a click
SNAP = 0.5               # how far a sound may sit outside a segment and still be its words
MIN_HEARD = 5.0          # less sound than this is not worth sending: on a 3.9 s test with 1.7 s of sound,
                         # Gemini answered twice with the prompt's own examples as speech (24 October)
MAX_PAUSE = 0.7          # a pause longer than this is shortened…
KEEP_PAUSE = 0.3         # …to this
FREEZE_NOISE = "-60dB"   # freezedetect: a cursor moving is still; a line of text appearing is not
FREEZE_MIN = 0.5
GRID = (48, 27)          # cells across and down the screen, looking for a camera overlaid on it
OVERLAY_SAMPLES = 24     # pairs of frames a quarter of a second apart, spread over the recording
OVERLAY_CHANGE = 3       # a cell differing by this much (of 255) between the two has changed…
OVERLAY_BUSY = 0.25      # …and one changed in this share of the pairs is a camera, not the screen: a face
                         # changes in 20–70% of them, a screen in under 10% (12 recordings, 24 October)
OVERLAY_MAX = 0.25       # a busy patch larger than this share of the screen is the screen itself moving
WATCHING = 6.0           # changes this close together are one stretch of something happening: Claude
                         # writing, a page loading. Each is a jump between still frames, 4–6 s apart in 001
                         # (04:54–05:25); 001 cuts to 3:38 at 3 s, 4:26 at 5, 5:06 at 8, 5:37 at 12
MIN_MOVING = 1.0         # a silent screen is kept only when it moves this long (a tooltip popping up is not)
MOVING_PAD = 0.2
PUNCH_IN = 1.08          # every other jump cut on the camera zooms in this much, so it reads as meant
WIDE = 2.5               # a frame wider than this is screen and camera side by side
NOTICE = 0.3             # a dropped sound this long is listed for checking
DRAFT_WIDTH = 960
FONT = "/System/Library/Fonts/Supplemental/Arial.ttf"
CODE_FONT = "/System/Library/Fonts/Menlo.ttc"


def transcribe_prompt() -> str:
    phrases = "\n".join(f'  - "{codewords.VOCABULARY[k]}"' for k in CODES)
    return f"""\
This is the sound of a YouTube tutorial a creator recorded. They talk over their \
screen share and now and then sit back to talk to the camera. They may speak \
English, French or another language, and may switch between them.

Produce a segmented transcript of their speech. Split at natural sentence or \
clause boundaries; each segment should be between 2 and 12 seconds. A segment \
covers speech only: leave silence, breathing, typing and the noise of a chair \
or a microphone being moved out of every segment. Do not overlap segments. \
Start and end each segment as close as you can to the first and last word: \
the video is cut on these times.

The creator gives spoken instructions to their editing software, called code words. Each \
one MUST be a segment of its own: split exactly where the phrase starts and \
where it ends, even when that makes a segment shorter than 2 seconds. Write it \
as said; never drop or tidy one away. A code word ending in "…" keeps the words \
that follow it in its own segment, to the end of that sentence. The code words \
(they may word them a little differently):
{phrases}

Do not tidy away a sentence the creator abandons or says twice: when they say "cut that" \
or "say that again", the take before it must be in the transcript as they said it.

For each segment return:
  - "start": start time in seconds (number, one decimal)
  - "end": end time in seconds (number, one decimal)
  - "text": what the creator says, verbatim, cleaned of filler words ("um", "uh", \
"euh") but otherwise unchanged. Never translated.
  - "lang": the language spoken in this segment, as its two-letter code ("en", "fr")

Return ONLY a JSON array of segment objects."""


# --------------------------------------------------------------------------
# spans: [start, end] in seconds, sorted
# --------------------------------------------------------------------------

def merge(spans: list[list[float]], bridge: float = 0.0) -> list[list[float]]:
    """Overlapping spans joined, and any two closer than `bridge`."""
    out = []
    for a, b in sorted(spans):
        if out and a - out[-1][1] <= bridge:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def subtract(spans: list[list[float]], holes: list[list[float]]) -> list[list[float]]:
    out = []
    holes = merge(holes)
    for a, b in spans:
        for h0, h1 in holes:
            if h1 <= a or h0 >= b:
                continue
            if h0 > a:
                out.append([a, h0])
            a = max(a, h1)
        if a < b:
            out.append([a, b])
    return out


def intersect(spans: list[list[float]], others: list[list[float]]) -> list[list[float]]:
    return [[max(a, c), min(b, d)] for a, b in spans for c, d in others if min(b, d) > max(a, c)]


def changes(freezes: list[list[float]], end: float) -> list[list[float]]:
    """Where the screen moves: between freezes, and the instant one freeze gives way to the next
    (a block of text arriving is one frame), which `gaps` would not count."""
    bounds = [[0.0, 0.0]] + sorted(freezes) + [[end, end]]
    return [[a[1], b[0]] for a, b in zip(bounds, bounds[1:]) if b[0] >= a[1] and 0 < b[0] and a[1] < end]


def gaps(spans: list[list[float]], start: float, end: float) -> list[list[float]]:
    out, t = [], start
    for a, b in sorted(spans):
        if a > t:
            out.append([t, a])
        t = max(t, b)
    if t < end:
        out.append([t, end])
    return out


# --------------------------------------------------------------------------
# 1. the signals, measured locally
# --------------------------------------------------------------------------

def probe(video: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "stream=codec_type,width,height,r_frame_rate,sample_rate,start_time:format=duration,start_time",
                          "-of", "json", str(video)], capture_output=True, text=True, check=True)
    info = json.loads(out.stdout)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next(s for s in info["streams"] if s["codec_type"] == "audio")
    # ffmpeg moves the file's earliest timestamp to 0 (001: the sound starts 44 ms before
    # the picture); every time here is on that timeline, as ffmpeg's filters report them.
    zero = float(info["format"].get("start_time", 0))
    return {"duration": float(info["format"]["duration"]), "fps": float(Fraction(v["r_frame_rate"])),
            "video_start": round(float(v.get("start_time", zero)) - zero, 4),
            "audio_start": round(float(a.get("start_time", zero)) - zero, 4),
            "sample_rate": int(a["sample_rate"]), "width": v["width"], "height": v["height"]}


def layout(width: int, height: int, camera_left: bool) -> dict:
    """Where each picture is in the frame: x, y, w, h."""
    if width / height < WIDE:
        return {"screen": [0, 0, width, height], "camera": None}
    half = width // 2
    left, right = [0, 0, half, height], [half, 0, width - half, height]
    return {"screen": right if camera_left else left, "camera": left if camera_left else right}


def loudness(video: Path, until: float) -> list[float]:
    """dB per FRAME, the voice band only (a rumble or a hiss is not speech)."""
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", *(["-t", str(until)] if until else []), "-i", str(video),
                          "-vn", "-ac", "1", "-ar", "16000", "-af", "highpass=f=100,lowpass=f=4000",
                          "-f", "s16le", "-"], capture_output=True, check=True).stdout
    samples = array.array("h", raw)
    n = int(16000 * FRAME)
    return [round(20 * math.log10(max(sum(map(abs, samples[i:i + n:2])) / (n // 2), 1) / 32768), 1)
            for i in range(0, len(samples) - n + 1, n)]


def find_sounds(db: list[float], t0: float) -> tuple[list[list[float]], float]:
    """Where it is louder than the room: syllables joined into stretches, clicks dropped."""
    q = sorted(db)
    floor, loud = q[len(q) * FLOOR // 100], q[min(len(q) * LOUD // 100, len(q) - 1)]
    threshold = floor + max(MIN_RISE, RISE * (loud - floor))
    runs, start = [], None
    for i, v in enumerate(db + [-999.0]):
        if v >= threshold and start is None:
            start = i
        elif v < threshold and start is not None:
            runs.append([start, i])
            start = None
    joined = merge([[a * FRAME, b * FRAME] for a, b in runs], bridge=INSIDE_SPEECH)
    return [[round(t0 + a, 2), round(t0 + b, 2)] for a, b in joined if b - a >= MIN_SOUND], round(threshold, 1)


def busy_cells(pairs: list[tuple[bytes, bytes]]) -> set[tuple[int, int]]:
    """The cells of the grid that change between nearly every two frames a moment apart."""
    cols, rows = GRID
    count = [0] * (cols * rows)
    for a, b in pairs:
        for i in range(cols * rows):
            count[i] += abs(a[i] - b[i]) >= OVERLAY_CHANGE
    need = max(len(pairs) * OVERLAY_BUSY, 4)
    return {(i % cols, i // cols) for i, c in enumerate(count) if c >= need}


def overlay_box(busy: set[tuple[int, int]]) -> list[int] | None:
    """A camera overlaid on the screen (a picture in picture in OBS): the largest patch of busy cells,
    gaps of a cell bridged, against an edge and small. As cells x, y, w, h, two cells of margin around:
    the still edges of a face are not busy, and hiding a little screen too costs nothing."""
    cols, rows = GRID
    left, patches = set(busy), []
    while left:
        todo, patch = [left.pop()], set()
        while todo:
            x, y = todo.pop()
            patch.add((x, y))
            near = {(x + dx, y + dy) for dx in (-2, -1, 0, 1, 2) for dy in (-2, -1, 0, 1, 2)} & left
            left -= near
            todo += near
        patches.append(patch)
    if not patches:
        return None
    patch = max(patches, key=len)
    xs, ys = [x for x, _ in patch], [y for _, y in patch]
    x0, y0, x1, y1 = max(min(xs) - 2, 0), max(min(ys) - 2, 0), min(max(xs) + 3, cols), min(max(ys) + 3, rows)
    if len(patch) < 6 or (x1 - x0) * (y1 - y0) > OVERLAY_MAX * cols * rows:
        return None
    if not (x0 == 0 or y0 == 0 or x1 == cols or y1 == rows):
        return None
    return [x0, y0, x1 - x0, y1 - y0]


def find_overlay(video: Path, crop: list[int], end: float) -> list[int] | None:
    """Where on the screen a camera is overlaid, in the recording's pixels, or None. Its face moving would
    pass for the screen moving, and no pause would ever be cut (24 October, a corner camera)."""
    cols, rows = GRID
    x, y, w, h = crop
    size = cols * rows
    pairs = []
    for k in range(OVERLAY_SAMPLES):
        raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", f"{end * (k + 0.5) / OVERLAY_SAMPLES:.2f}",
                              "-i", str(video), "-frames:v", "2", "-vf",
                              f"crop={w}:{h}:{x}:{y},fps=4,scale={cols}:{rows}:flags=area,format=gray",
                              "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
        if len(raw) >= 2 * size:
            pairs.append((raw[:size], raw[size:2 * size]))
    box = overlay_box(busy_cells(pairs)) if len(pairs) >= OVERLAY_SAMPLES // 2 else None
    if box is None:
        return None
    bx, by, bw, bh = box
    return [x + bx * w // cols, y + by * h // rows, bw * w // cols, bh * h // rows]


def find_freezes(video: Path, crop: list[int], until: float, duration: float,
                 overlay: list[int] | None = None) -> list[list[float]]:
    x, y, w, h = crop
    hide = "drawbox=x={}:y={}:w={}:h={}:color=black:t=fill,".format(*overlay) if overlay else ""
    err = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-hwaccel", "videotoolbox",
                          *(["-t", str(until)] if until else []), "-i", str(video), "-an", "-vf",
                          f"{hide}crop={w}:{h}:{x}:{y},fps=10,scale=480:-2,freezedetect=n={FREEZE_NOISE}:d={FREEZE_MIN}",
                          "-f", "null", "-"], capture_output=True, text=True, check=True).stderr
    starts = [float(t) for t in re.findall(r"freeze_start: ([\d.]+)", err)]
    ends = [float(t) for t in re.findall(r"freeze_end: ([\d.]+)", err)]
    return [[a, b] for a, b in zip(starts, ends + [until or duration])]


def stage_signals(video: Path, d: Path, camera_left: bool, until: float) -> dict:
    path = d / "01-signals.json"
    if path.exists():
        print("[signals] done already")
        return load(path)
    info = probe(video)
    places = layout(info["width"], info["height"], camera_left)
    print(f"[signals] {info['width']}×{info['height']} at {info['fps']:g} fps, "
          + ("screen and camera" if places["camera"] else "screen only"))
    print("  part 1 of 3: the sound")  # the API's progress (api.PART)
    sounds, threshold = find_sounds(loudness(video, until), info["audio_start"])
    print(f"  {len(sounds)} stretches of sound (louder than {threshold} dB)")
    print("  part 2 of 3: a camera on the screen")
    overlay = None if places["camera"] else find_overlay(video, places["screen"], until or info["duration"])
    if overlay:
        print(f"  a camera overlaid on the screen at {overlay[0]},{overlay[1]} ({overlay[2]}×{overlay[3]}): "
              "not counted as the screen moving")
    print("  part 3 of 3: where the screen is still")
    freezes = find_freezes(video, places["screen"], until, info["duration"], overlay)
    print(f"  screen still for {sum(b - a for a, b in freezes):.0f} s in {len(freezes)} stretches")
    data = {"video": str(video), **info, "until": until, "layout": places, "overlay": overlay, "threshold": threshold,
            "sounds": sounds, "freezes": freezes}
    save(path, data)
    return data


def check_heard(sounds: list[list[float]]) -> None:
    """Refuse before the upload when there is next to nothing to transcribe."""
    heard = sum(b - a for a, b in sounds)
    if heard < MIN_HEARD:
        raise SystemExit(f"Only {heard:.1f} s of sound in the recording: nothing to transcribe "
                         f"(at least {MIN_HEARD:g} s of speech is needed).")


# --------------------------------------------------------------------------
# 2. the code words
# --------------------------------------------------------------------------

def stage_codewords(d: Path, segments: list[dict]) -> dict:
    path = d / "03-codewords.json"
    if path.exists():
        print("[codewords] done already")
        return load(path)
    print("[codewords]")
    result = apply_codewords(segments)
    save(path, result)
    roles = [s["role"] for s in result["segments"]]
    print(f"  {roles.count('learner')} segments kept, {roles.count('code')} code words, {roles.count('cut')} cut")
    for m in result["markers"]:
        print(f"  {mmss(m['at'])}  {m['code']}" + ("" if m["code"] in CODES else " (does nothing in yt)"))
    for n in result["notes"]:
        print(f"  {mmss(n['at'])}  note: {n['text']}")
    for f in result["flags"]:
        print(f"  !! {f}")
    return result


# --------------------------------------------------------------------------
# 3. the cut list
# --------------------------------------------------------------------------

def distance(s: dict, a: float, b: float) -> float:
    return max(s["start"] - b, a - s["end"], 0.0)


def attribute(sounds: list[list[float]], segments: list[dict], flags: list[str]) -> list[dict]:
    """Whose words each sound is: the segments it overlaps (split where one breath runs from
    kept words into cut ones), else the nearest segment within SNAP, else nobody's: a noise."""
    out = []
    for a, b in sounds:
        over = [s for s in segments if s["start"] < b and s["end"] > a]
        if not over:
            near = min(segments, key=lambda s: distance(s, a, b), default=None)
            over = [near] if near is not None and distance(near, a, b) <= SNAP else []
        if not over:
            out.append({"start": a, "end": b, "segment": None})
            continue
        t, group = a, [over[0]]
        for s, nxt in zip(over, over[1:]):
            if (s["role"] == "learner") != (nxt["role"] == "learner"):
                at = round(min(max((s["end"] + nxt["start"]) / 2, t), b), 2)
                flags.append(f"{mmss(at)}: kept and cut words in one breath, cut at the transcript's time: check it")
                out.append({"start": t, "end": at, "segment": most(group, t, at)["id"]})
                t, group = at, []
            group.append(nxt)
        out.append({"start": t, "end": b, "segment": most(group, t, b)["id"]})
    return out


def most(segments: list[dict], a: float, b: float) -> dict:
    return max(segments, key=lambda s: min(s["end"], b) - max(s["start"], a))


def runs(segments: list[dict]) -> list[list[int]]:
    """Consecutive segments the viewer never hears: a take and its "cut that", a stretch off the record."""
    out, current = [], []
    for s in segments:
        if s["role"] == "learner":
            if current:
                out.append(current)
            current = []
        else:
            current.append(s["id"])
    return out + [current] if current else out


def mode_switches(markers: list[dict], starts_at, has_camera: bool, flags: list[str]) -> list[tuple[float, str]]:
    switches, mode = [], "screen"
    for m in sorted((m for m in markers if m["code"] in ("presentation", "screen", "end_presentation")),
                    key=lambda m: m["at"]):
        want = "camera" if m["code"] == "presentation" else "screen"
        if not has_camera:
            flags.append(f"{mmss(m['at'])}: \"{m['code']}\", but this recording has no camera")
        elif want == mode:
            flags.append(f"{mmss(m['at'])}: \"{m['code']}\", but already on the {mode}")
        else:
            switches.append((starts_at(m["segment"]), want))
            mode = want
    if mode == "camera":
        flags.append("presentation mode never closed: the camera to the end")
    return switches


def camera_spans(switches: list[tuple[float, str]], duration: float) -> list[list[float]]:
    out = []
    for t, mode in switches:
        if mode == "camera":
            out.append([t, duration])
        elif out:
            out[-1][1] = t
    return out


def punch_in(pieces: list[dict]) -> None:
    """Every other jump cut on the camera zooms in; the first piece after the screen does not."""
    zoomed = False
    for prev, p in zip([None] + pieces, pieces):
        if p["source"] != "camera":
            zoomed = False
            continue
        if prev and prev["source"] == "camera" and prev["end"] < p["start"]:
            zoomed = not zoomed
        p["zoom"] = PUNCH_IN if zoomed else 1.0


def plan(duration: float, fps: float, sounds: list[list[float]], segments: list[dict], markers: list[dict],
         freezes: list[list[float]], has_camera: bool = True,
         max_pause: float = MAX_PAUSE, keep_pause: float = KEEP_PAUSE) -> dict:
    flags = []
    segments = sorted(segments, key=lambda s: s["start"])
    heard = attribute(sounds, segments, flags)
    role = {s["id"]: s["role"] for s in segments}

    def hull(ids) -> list[float]:
        mine = [h for h in heard if h["segment"] in ids] or [s for s in segments if s["id"] in ids]
        return [min(h["start"] for h in mine), max(h["end"] for h in mine)]

    unheard = merge([hull(r) for r in runs(segments)])
    switches = mode_switches(markers, lambda i: hull([i])[0], has_camera, flags)
    camera = camera_spans(switches, duration)
    pad = keep_pause / 2
    said = [[h["start"] - pad, h["end"] + pad] for h in heard
            if h["segment"] is not None and role[h["segment"]] == "learner"]
    moving = [[a - MOVING_PAD, b + MOVING_PAD] for a, b in merge(changes(freezes, duration), bridge=WATCHING)
              if b - a >= MIN_MOVING]
    kept = merge(said + subtract(moving, camera), bridge=max_pause - keep_pause)
    kept = subtract(intersect(kept, [[0, duration]]), unheard)

    cuts = sorted(t for t, _ in switches)
    pieces = []
    for a, b in kept:
        for t in [t for t in cuts if a < t < b] + [b]:
            if t - a >= 2 / fps:
                mid = (a + t) / 2
                source = "camera" if any(c0 <= mid < c1 for c0, c1 in camera) else "screen"
                pieces.append({"start": round(a, 3), "end": round(t, 3), "source": source, "zoom": 1.0})
            a = t
    punch_in(pieces)

    total = sum(p["end"] - p["start"] for p in pieces)
    dropped = [{"start": h["start"], "end": h["end"]} for h in heard
               if h["segment"] is None and h["end"] - h["start"] >= NOTICE
               and not intersect([[h["start"], h["end"]]], kept + unheard)]
    stats = {"source": round(duration, 1), "result": round(total, 1),
             "cuts": sum(1 for p, q in zip(pieces, pieces[1:]) if q["start"] > p["end"]),
             "unheard": round(sum(b - a for a, b in intersect(unheard, [[0, duration]])), 1),
             "presentations": sum(1 for _, m in switches if m == "camera")}
    return {"pieces": pieces, "dropped": dropped, "flags": flags, "stats": stats}


def stage_edit(d: Path, signals: dict, codes: dict, max_pause: float, keep_pause: float) -> dict:
    path = d / "04-edit.json"
    if path.exists():
        print("[edit] done already (04-edit.json: edit it by hand, or delete it to plan again)")
        return load(path)
    print(f"[edit] pauses over {max_pause} s shortened to {keep_pause} s")
    duration = min(signals["until"] or signals["duration"], signals["duration"])
    edit = plan(duration, signals["fps"], signals["sounds"], codes["segments"], codes["markers"],
                signals["freezes"], signals["layout"]["camera"] is not None, max_pause, keep_pause)
    save(path, edit)
    s = edit["stats"]
    print(f"  {mmss(s['source'])} -> {mmss(s['result'])}: {len(edit['pieces'])} pieces, {s['cuts']} cuts, "
          f"{s['unheard']:.0f} s of code words, dropped takes and the silence around them, {s['presentations']} presentations")
    for x in edit["dropped"]:
        print(f"  dropped a sound with no words at {mmss(x['start'])} ({x['end'] - x['start']:.1f} s)")
    for f in edit["flags"]:
        print(f"  !! {f}")
    return edit


# --------------------------------------------------------------------------
# 4. the render
# --------------------------------------------------------------------------

def escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("'", "’").replace(":", "\\:").replace("%", "\\%")


def on_screen(texts: list[dict], a: float, b: float) -> str:
    """The texts shown during a piece: a panel at the bottom of the picture, a caption over a
    command ("Oops, I meant" / "npx serve ."). From 04-edit.json's "texts", added by hand:
    {"at", "until", "caption", "code"} in source seconds, which is also the piece's clock
    until its setpts."""
    out = ""
    for x in texts:
        if x["until"] <= a or x["at"] >= b:
            continue
        on = f"enable='between(t,{x['at']},{x['until']})'"
        out += (f",drawbox=x=iw*0.35:y=ih*0.8:w=iw*0.3:h=ih*0.15:color=0x12161b@0.92:t=fill:{on}"
                f",drawbox=x=iw*0.35:y=ih*0.8:w=iw*0.006:h=ih*0.15:color=0x4da3ff:t=fill:{on}"
                f",drawtext=fontfile={FONT}:text='{escape(x['caption'])}':fontsize=h*0.03:fontcolor=0xa6b0bb"
                f":x=(w-text_w)/2:y=h*0.823:{on}"
                f",drawtext=fontfile={CODE_FONT}:text='{escape(x['code'])}':fontsize=h*0.054:fontcolor=white"
                f":x=(w-text_w)/2:y=h*0.868:{on}")
    return out


def filter_graph(signals: dict, pieces: list[dict], draft: bool, texts: list[dict] = (),
                 origin: tuple[float, int, int] = (0.0, 0, 0)) -> str:
    """One trim per piece, frame- and sample-exact so the sound never drifts from the picture
    over hundreds of cuts, cropped to its picture, sped up when it has a speed (the picture by
    its clock, the sound by atempo, as extras.teaser_graph does), then joined. The level is evened out:
    a mic held in the hand comes and goes. `origin`: the seconds, frame and sample the input
    is read from when it is seeked (extras.seek), which the trims then count from."""
    fps, rate = signals["fps"], signals["sample_rate"]
    v0, a0 = signals["video_start"], signals["audio_start"]
    sw, sh = signals["layout"]["screen"][2:]
    width = DRAFT_WIDTH if draft else sw
    height = round(sh * width / sw / 2) * 2
    lines, joins = [], ""
    for i, p in enumerate(pieces):
        # A piece from 0 starts before the first frame when the sound leads (001: by 44 ms):
        # the frame is clamped first and the sound follows it, never the other way round.
        f0, f1 = (max(round((p[k] - v0) * fps), 0) for k in ("start", "end"))
        s0, s1 = (round((v0 + f / fps - a0) * rate) - origin[2] for f in (f0, f1))
        f0, f1 = f0 - origin[1], f1 - origin[1]
        x, y, w, h = signals["layout"][p["source"]]
        z = p.get("zoom", 1.0)
        if z != 1.0:
            zw, zh = round(w / z / 2) * 2, round(h / z / 2) * 2
            x, y, w, h = x + (w - zw) // 2, y + (h - zh) // 2, zw, zh
        v = f"[0:v]trim=start_frame={f0}:end_frame={f1},crop={w}:{h}:{x}:{y},scale={width}:{height},setsar=1"
        if draft:
            v += (f",drawtext=fontfile={FONT}:text='%{{pts\\:hms}}':fontsize=28:fontcolor=white"
                  ":box=1:boxcolor=black@0.6:boxborderw=8:x=16:y=16")
        v += on_screen(texts, p["start"], p["end"])
        speed = p.get("speed", 1.0)
        v += f",setpts=(PTS-STARTPTS)/{speed:g},fps={fps:g}" if speed != 1 else ",setpts=PTS-STARTPTS"
        lines += [v + f"[v{i}]",
                  # The rate pinned before counting samples: loudnorm asks for 192 kHz, and on a seeked
                  # input that request can reach back past the atrim (2026-10-25).
                  f"[0:a]aformat=sample_rates={rate},atrim=start_sample={s0}:end_sample={s1},"
                  f"asetpts=PTS-STARTPTS{f',atempo={speed:g}' if speed != 1 else ''}[a{i}]"]
        joins += f"[v{i}][a{i}]"
    lines.append(f"{joins}concat=n={len(pieces)}:v=1:a=1[v][joined]")
    lines.append("[joined]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[a]")
    return ";\n".join(lines)


def whole_graph(signals: dict, edit: dict, draft: bool) -> str:
    """The whole video's graph: the pieces, the teaser played first and the end screen over the last seconds, when
    the cut list has them (extras.py)."""
    from .extras import with_end_screen, with_teaser
    text = filter_graph(signals, edit["pieces"], draft, edit.get("texts", []))
    return with_end_screen(signals, edit, with_teaser(signals, edit, text, draft), draft)


def whole_seeks(signals: dict, edit: dict) -> list[float]:
    """Where whole_graph's inputs are read from: the pieces from the start (input 0), each range of the teaser
    from its own seek (1, 2…, extras.teaser_graph)."""
    from .extras import teaser_seeks
    return [0.0, *teaser_seeks(signals, edit["teaser"])] if edit.get("teaser") else [0.0]


def reading(video: Path, seeks: list[float]) -> list[str]:
    """ffmpeg's inputs: the recording once per place it is read from (0: its start), decoded by the hardware."""
    out = []
    for at in seeks:
        out += ["-hwaccel", "videotoolbox", *(["-ss", f"{at:.3f}"] if at else []), "-i", str(video)]
    return out


def stage_render(video: Path, d: Path, signals: dict, edit: dict, draft: bool, name: str = "") -> None:
    dest = d / (name or ("draft.mp4" if draft else f"{d.name}.mp4"))
    graph = d / f"{dest.stem}-filter.txt"
    # A stretch of the draft has neither the teaser nor the end screen.
    text = filter_graph(signals, edit["pieces"], draft, edit.get("texts", [])) if name else whole_graph(signals, edit, draft)
    # Done when the video exists and was rendered from this very cut: the graph is written beside it
    # only once the render is whole, so a cut edited since (by hand or through the MCP) renders again.
    if dest.exists() and graph.exists() and graph.read_text() == text:
        print(f"[render] {dest.name} done already (delete it to render again)")
        return
    from .publish import final_length, timeline
    # The teaser counted in the whole video, so the API's progress runs to its end.
    length = final_length(edit["pieces"] if name else timeline(edit))
    print(f"[render] {dest.name}, {len(edit['pieces'])} pieces, {length:.1f} s")
    # Rendered beside and renamed when whole: a render stopped half way (a cancelled job)
    # must not pass for done on the next run.
    part, part_graph = dest.with_name(f"{dest.stem}.part.mp4"), graph.with_name(f"{graph.stem}.part.txt")
    part_graph.write_text(text)
    run(["ffmpeg", "-y", "-loglevel", "error", "-stats", *reading(video, [0.0] if name else whole_seeks(signals, edit)),
         "-/filter_complex", str(part_graph), "-map", "[v]", "-map", "[a]",
         "-c:v", "h264_videotoolbox", "-b:v", "3M" if draft else "12M",
         "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(part)])
    part.replace(dest)
    part_graph.replace(graph)
    print(f"  -> {rel(dest)}")


def within(pieces: list[dict], start: float | None, end: float | None, fps: float) -> list[dict]:
    """The pieces of the cut between two moments of the recording, clipped to them."""
    a, b = start if start is not None else 0.0, end if end is not None else float("inf")
    out = [{**p, "start": max(p["start"], a), "end": min(p["end"], b)} for p in pieces]
    return [p for p in out if p["end"] - p["start"] >= 2 / fps]


def render(slug: str, draft: bool = False, start: float | None = None, end: float | None = None) -> None:
    """The draft or the final from the cut list as it stands; a draft of a stretch of it with --start/--end
    (seconds of the recording), named after them, so the AI can check one change cheaply."""
    d = WORK / slug
    signals, edit = load(d / "01-signals.json"), load(d / "04-edit.json")
    name = ""
    if start is not None or end is not None:
        if not draft:
            raise SystemExit("Only a draft takes --start/--end: the final is the whole cut.")
        edit = {**edit, "pieces": within(edit["pieces"], start, end, signals["fps"])}
        if not edit["pieces"]:
            raise SystemExit(f"Nothing of the cut between {mmss(start or 0)} and {mmss(end or signals['duration'])}.")
        name = f"draft-{start or 0:g}-{end if end is not None else signals['duration']:g}.mp4"
    print(f"render {slug} -> {rel(d)}/")
    stage_render(Path(signals["video"]), d, signals, edit, draft, name)


def yt(video: str, slug: str = "", model: str = TRANSCRIBE_MODEL, until: float = 0.0, camera_left: bool = False,
       draft: bool = False, max_pause: float = MAX_PAUSE, keep_pause: float = KEEP_PAUSE,
       no_render: bool = False, transcriber: str = "auto", whisper_model: str = whisper.MODEL) -> None:
    source = Path(video).expanduser().resolve()
    d = workdir(slug or source.stem)
    print(f"yt {source.name} -> {rel(d)}/")
    signals = stage_signals(source, d, camera_left, until)
    if not (d / "02-transcript.json").exists():
        check_heard(signals["sounds"])
    segments = stage_transcribe(source, d, 0.0, model, until, out="02-transcript.json",
                                prompt=transcribe_prompt(), upload="02-upload.wav", thinking=THINKING,
                                transcriber=transcriber, sounds=signals["sounds"], whisper_model=whisper_model)
    codes = stage_codewords(d, segments)
    edit = stage_edit(d, signals, codes, max_pause, keep_pause)
    if not no_render:  # Spark stops at the cut list: the AI renders through the MCP
        stage_render(source, d, signals, edit, draft)
