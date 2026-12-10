"""extras: what is made from the cut besides the video itself: a teaser, Shorts, an end screen.

    python3 -m engine teaser <slug>
    python3 -m engine short <slug> --start S --end S [--of source] [--layout screen] [--crop x,y,w,h] [--no-captions]
    python3 -m engine end-screen <slug>

Files in work/<slug>/, each rendered again only when what it is made from has changed (its -filter.txt beside it,
as yt.stage_render does):

  teaser.mp4                 the cold open on its own, to watch before the final. The teaser itself lives in the
                             cut list (04-edit.json "teaser": the ranges, their speed, the zoom, the label) and the
                             final plays it first, in the same encode (with_teaser); captions and chapters count it.
  short-<layout>-<S>-<E>.mp4 1080×1920 from a stretch of the final video (or of the recording, `-source`), the
                             words burned in a few at a time, the one being said lit up; 60 s at most.
  end-screen.mp4             the end screen on its own, to watch before the final: the video's last 5–20 s, shrunk
                             to the top left, the end screen's element slots left clear (two videos on the right,
                             subscribe at the bottom left). Like the teaser it lives in the cut list (04-edit.json
                             "end_screen": the label, the length) and the final plays it over its last seconds, in
                             the same encode (with_end_screen); it changes no time, so captions and chapters stand.

Text is drawn with drawtext and the font bundled in engine/fonts (Inter Bold, SIL OFL: Inter-OFL.txt), never a
system font: the app ships an LGPL ffmpeg, where drawtext needs only libfreetype. Words are laid out here, from
the font's own advance widths, so the word being said can be drawn over its place in the line.
"""

import math
import re
import struct
import subprocess
from functools import lru_cache
from pathlib import Path

from . import publish
from .cut import MAX_SPEED, BadEdit, picture
from .ingest import WORK, load, rel, run
from .yt import DRAFT_WIDTH, FONT as CLOCK_FONT, GRID, busy_cells, escape, filter_graph, reading

FONT = Path(__file__).resolve().parent / "fonts" / "Inter-Bold.ttf"  # Inter 4.1, rsms/inter's release, 2026-10-24
PANEL = "0x12161b@0.9"    # the colours of yt.on_screen's panel, and of 2026-10-23's teaser label
ACCENT = "0x4da3ff"
LOUDNESS = "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000"  # as yt.filter_graph levels the video

# The teaser. 2026-10-23: 224.5–229.96 s at 1× then 229.96–236.9 s at 2×, a 1300×731 crop of the screen
# (400, 65), 8.95 s in all, "COMING UP…" on a panel at the top left, faded out over its last 0.3 s, prepended.
LABEL = "COMING UP…"
MIN_TEASER = 2.0          # seconds of the final video
MAX_TEASER = 15.0         # a cold open longer than this is a chapter of its own
MAX_LABEL = 40            # characters
FADE = 0.3
# The label at 1080 tall, scaled with the picture: the panel at 56, 56, 96 high, a 10-wide accent bar on its left,
# the text 52 high and 34 in from the panel's edge (2026-10-23's numbers).
LABEL_BOX = (56, 56, 96)
LABEL_BAR = 10
LABEL_SIZE = 52
LABEL_PAD = 34

# Shorts. YouTube takes Shorts up to 3 minutes since 2024-10-15; SCOPE asks for 60 s, the length every
# Shorts feed takes and the one a Short's music claims are counted against.
SHORT = (1080, 1920)
MAX_SHORT = 60.0
MIN_SHORT = 1.0
LAYOUTS = ("stack", "screen")
SHORT_RATE = "8M"         # 1080×1920 at 30 fps; YouTube's own advice for 1080p uploads is 8 Mb/s
# The words: a few at a time, big, white with a black edge, the one being said in yellow; under the screen on a stack
# (over the top of the camera), at 70% of the way down on a screen-only Short, clear of YouTube's buttons on the right
# and its title at the bottom.
CAPTION_SIZE = 84
CAPTION_BORDER = 7
CAPTION_WORDS = 3
CAPTION_MARGIN = 90       # pixels clear on each side
CAPTION_HOLD = 0.6        # a group stays up this long after its last word, unless the next one comes first
CAPTION_LIT = "0xffd60a"
CAPTION_LOW = 0.70
PERSON_SAMPLES = 12       # pairs of frames looked at to find the creator in the camera picture: 001 sits right of
                          # the middle of his (x 1100–1800 of 1920), and a centred crop cut his face in half

# The end screen. YouTube's end screen lasts 5 to 20 s at the end of a video of 25 s or more (YouTube Help,
# "Add end screens to videos"). The layout is YouTube Studio's "2 videos, 1 subscribe": the video playing on in the top
# left, two video elements stacked on the right, the subscribe button (a round channel picture) at the bottom left.
# At 1920×1080, x, y, w, h; the creator lays the elements over the slots in Studio.
END_LENGTH = 20.0         # seconds, the longest YouTube allows, and the default
END_SHORTEST = 5.0
END_VIDEO = 25.0          # the shortest video YouTube shows an end screen on
END_PLAYING = (96, 96, 928, 522)
END_VIDEOS = ((1088, 96, 736, 414), (1088, 570, 736, 414))
END_SUBSCRIBE = (96, 764, 220, 220)
END_SLOT = "black@0.35"   # a video slot, a little darker than the background, so the creator sees where it goes
END_DIM = "black@0.45"    # eq and boxblur need a GPL ffmpeg (its configure: eq_filter_deps="gpl"): gblur and a
END_BLUR = 40             # drawbox do it in the LGPL build
END_FADE = 0.6            # the end screen fades in over the full picture, so it can replace the final's last 20 s
END_SIZE = 56


# --------------------------------------------------------------------------
# text: the font's widths, and drawtext
# --------------------------------------------------------------------------

@lru_cache(maxsize=4)
def metrics(font: Path = FONT) -> dict:
    """The font's units per em, cap height and each character's advance width, read from its head, OS/2, hhea, hmtx
    and cmap tables (a TrueType or OpenType file; cmap format 12 or 4)."""
    data = font.read_bytes()
    u16 = lambda at: struct.unpack_from(">H", data, at)[0]
    tables = {data[12 + 16 * i:16 + 16 * i].decode("latin-1"): struct.unpack_from(">I", data, 20 + 16 * i)[0]
              for i in range(u16(4))}
    upem = u16(tables["head"] + 18)
    cap = struct.unpack_from(">h", data, tables["OS/2"] + 88)[0] if u16(tables["OS/2"]) >= 2 else round(upem * 0.7)
    count = u16(tables["hhea"] + 34)
    widths = [u16(tables["hmtx"] + 4 * i) for i in range(count)]
    cmap, glyphs = tables["cmap"], {}
    records = [struct.unpack_from(">HHI", data, cmap + 4 + 8 * i) for i in range(u16(cmap + 2))]
    for _, _, offset in sorted(records, key=lambda r: u16(cmap + r[2]) != 12):  # format 12 first: all of Unicode
        at = cmap + offset
        if u16(at) == 12:
            for g in range(struct.unpack_from(">I", data, at + 12)[0]):
                first, last, glyph = struct.unpack_from(">III", data, at + 16 + 12 * g)
                for c in range(first, last + 1):
                    glyphs.setdefault(c, glyph + c - first)
        elif u16(at) == 4:
            segments = u16(at + 6) // 2
            ends, starts = at + 14, at + 16 + 2 * segments
            deltas, ranges = starts + 2 * segments, starts + 4 * segments
            for s in range(segments):
                first, last = u16(starts + 2 * s), u16(ends + 2 * s)
                delta, ranged = u16(deltas + 2 * s), u16(ranges + 2 * s)
                for c in range(first, min(last, 0xFFFE) + 1):
                    if ranged:
                        g = u16(ranges + 2 * s + ranged + 2 * (c - first))
                        g = (g + delta) & 0xFFFF if g else 0
                    else:
                        g = (c + delta) & 0xFFFF
                    glyphs.setdefault(c, g)
    advance = {c: widths[min(g, count - 1)] for c, g in glyphs.items()}
    return {"upem": upem, "cap": cap, "advance": advance, "missing": widths[0]}


def text_width(text: str, size: float, font: Path = FONT) -> float:
    """Pixels wide at `size` (drawtext's fontsize: pixels to the em), kerning aside."""
    m = metrics(font)
    return sum(m["advance"].get(ord(c), m["missing"]) for c in text) * size / m["upem"]


def cap_height(size: float, font: Path = FONT) -> float:
    m = metrics(font)
    return m["cap"] * size / m["upem"]


def font_path(font: Path = FONT) -> str:
    """The font's path as a filter option: quoted, with the colon of a Windows drive escaped."""
    return "'" + font.as_posix().replace(":", "\\:").replace("'", "") + "'"


def draw(text: str, x: float, baseline: float, size: float, colour: str = "white", border: int = 0,
         enable: str = "") -> str:
    """One drawtext, placed by its baseline (y_align=baseline, ffmpeg 6.1 and later), so words drawn one by one sit
    on one line whatever letters they have."""
    out = (f"drawtext=fontfile={font_path()}:text='{escape(text)}':fontsize={size:g}:fontcolor={colour}"
           f":x={x:.0f}:y={baseline:.0f}:y_align=baseline")
    if border:
        out += f":borderw={border}:bordercolor=black"
    return out + (f":enable='{enable}'" if enable else "")


def shown(a: float, b: float) -> str:
    """From a to b, b left out, so two things one after the other never share a frame."""
    return f"gte(t,{a:.3f})*lt(t,{b:.3f})"


# --------------------------------------------------------------------------
# pictures and pieces
# --------------------------------------------------------------------------

def even(x: float) -> int:
    return int(round(x / 2)) * 2


def fit(box: list[int], crop: list[int], aspect: float) -> list[int]:
    """`crop` (x, y, w, h inside a picture `box` wide and high) brought to `aspect` (w/h) about its own middle: grown
    where it can, so nothing asked for is lost, shrunk on the other side only where the picture ends; kept inside."""
    bw, bh = box[2], box[3]
    x, y, w, h = crop
    if abs(w / h / aspect - 1) < 0.01:  # 1300×731 is 16:9 (2026-10-23), and 1920×1080 is 1080×608 (607.5)
        nw, nh = w, h
    elif w / h > aspect:
        nw, nh = w, w / aspect
        if nh > bh:
            nh, nw = bh, bh * aspect
    else:
        nw, nh = h * aspect, h
        if nw > bw:
            nw, nh = bw, bw / aspect
    nw, nh = min(even(nw), bw - bw % 2), min(even(nh), bh - bh % 2)
    cx, cy = x + w / 2, y + h / 2
    nx = min(max(round(cx - nw / 2), 0), bw - nw)
    ny = min(max(round(cy - nh / 2), 0), bh - nh)
    return [nx, ny, nw, nh]


def frames(signals: dict, start: float, end: float, origin: tuple[float, int, int] = (0.0, 0, 0)) -> tuple[int, int, int, int]:
    """A stretch of the recording as frames and samples, cut on the same instants (yt.filter_graph's arithmetic: the
    frame is clamped to the first one and the sound follows it); counted from `origin`'s frame and sample when the
    reading starts there (seek)."""
    fps, rate = signals["fps"], signals["sample_rate"]
    v0, a0 = signals["video_start"], signals["audio_start"]
    f0, f1 = (max(round((t - v0) * fps), 0) for t in (start, end))
    s0, s1 = (round((v0 + f / fps - a0) * rate) for f in (f0, f1))
    _, frame, sample = origin
    return f0 - frame, f1 - frame, s0 - sample, s1 - sample


def pin(signals: dict) -> str:
    """The recording's own sample rate, fixed before a cut counted in samples. loudnorm works at 192 kHz, and ffmpeg
    may meet that by resampling before the atrim rather than after it, which then counts 192,000 samples to the
    second: 2026-10-24, read from a seek, 001's teaser came out with 1.4 s of its 5.5 s of sound (the rest silence)."""
    return f"aformat=sample_rates={signals['sample_rate']},"


def seek(signals: dict, starts: list[float]) -> tuple[float, int, int]:
    """Where to start reading the recording for pieces starting at `starts`, so ffmpeg doesn't decode all that comes
    before (2026-10-24, 001's teaser from 224 s: 54 s to render read from 0): half a frame before the first frame
    needed, so that frame is unambiguously the first one read, and the sample at that instant. The seconds, that
    frame, that sample; nothing to skip for a piece in the first second. Checked on that teaser: the same frames
    (framemd5), the sound 8 samples (0.17 ms) off where it was read from 0."""
    fps, rate = signals["fps"], signals["sample_rate"]
    first = min(frames(signals, t, t)[0] for t in starts)
    if first < fps:
        return 0.0, 0, 0
    at = round(signals["video_start"] + (first - 0.5) / fps, 6)
    return at, first, round((at - signals["audio_start"]) * rate)


def size_of(signals: dict, draft: bool) -> tuple[int, int]:
    """The final video's size (yt.filter_graph's): the screen's, or the draft's width."""
    sw, sh = signals["layout"]["screen"][2:]
    width = DRAFT_WIDTH if draft else sw
    return width, round(sh * width / sw / 2) * 2


def duration(signals: dict) -> float:
    return min(signals["until"] or signals["duration"], signals["duration"])


def number(value, name: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise BadEdit(f"{name} must be a number of seconds, 0 or more")
    return float(value)


def stretch(signals: dict, start, end, what: str) -> tuple[float, float]:
    a, b = number(start, f"{what}'s start"), number(end, f"{what}'s end")
    if not a < b <= duration(signals) + 1e-6:
        raise BadEdit(f"{what} {a:g}–{b:g} s is not inside the recording (0–{duration(signals):g} s)")
    if b - a < 2 / signals["fps"]:
        raise BadEdit(f"{what} {a:g}–{b:g} s is shorter than two frames")
    return round(a, 3), round(b, 3)


def crop_of(value) -> list[int] | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = value.split(",")
        try:
            value = [int(v) for v in value]
        except ValueError:
            raise BadEdit("crop must be four whole numbers: x, y, width, height")
    if not isinstance(value, list) or len(value) != 4 or not all(type(v) is int for v in value):
        raise BadEdit("crop must be four whole numbers: x, y, width, height")
    return value


# --------------------------------------------------------------------------
# the teaser
# --------------------------------------------------------------------------

def check_teaser(spec: dict, signals: dict) -> dict:
    """The teaser as it is kept in the cut list, every part checked. `ranges`: [{start, end, speed?}] in the
    recording's time, played in the order given; `speed` for those without one (1 to 2); `zoom`: a region of the
    picture, x, y, w, h in its pixels as get_frame's crop (brought to the video's shape about its middle);
    `source`: screen (default) or camera; `label`: drawn on the teaser, "" for none."""
    if not isinstance(spec, dict):
        raise BadEdit("the teaser must be an object")
    known = {"ranges", "speed", "zoom", "source", "label"}
    if unknown := set(spec) - known:
        raise BadEdit(f"a teaser takes no {', '.join(sorted(unknown))}: {', '.join(sorted(known))}")
    default = spec.get("speed", 1.0)
    if type(default) not in (int, float) or not 1 <= default <= MAX_SPEED:
        raise BadEdit(f"speed must be 1 to {MAX_SPEED:g}")
    given = spec.get("ranges")
    if not isinstance(given, list) or not given:
        raise BadEdit("ranges must be a list of {start, end, speed?}, seconds of the recording")
    ranges = []
    for k, r in enumerate(given, 1):
        if isinstance(r, list) and len(r) == 2:
            r = {"start": r[0], "end": r[1]}
        if not isinstance(r, dict):
            raise BadEdit(f"range {k} must be {{start, end, speed?}}")
        start, end = stretch(signals, r.get("start"), r.get("end"), f"range {k}")
        speed = r.get("speed", default)
        if type(speed) not in (int, float) or not 1 <= speed <= MAX_SPEED:
            raise BadEdit(f"range {k}: speed must be 1 to {MAX_SPEED:g}")
        ranges.append({"start": start, "end": end, "speed": round(float(speed), 3)})
    source = spec.get("source", "screen")
    if source not in ("screen", "camera"):
        raise BadEdit("source must be screen or camera")
    box = picture(signals, source, None)
    zoom = crop_of(spec.get("zoom"))
    if zoom is not None:
        picture(signals, source, zoom)  # inside the picture, or BadEdit says why
        width, height = size_of(signals, False)
        zoom = fit(box, zoom, width / height)
    label = spec.get("label", LABEL)
    if not isinstance(label, str) or "\n" in label or len(label.strip()) > MAX_LABEL:
        raise BadEdit(f"label must be one line of {MAX_LABEL} characters at most, or \"\" for none")
    teaser = {"ranges": ranges, "source": source, "zoom": zoom, "label": label.strip()}
    length = teaser_length(teaser, signals["fps"])
    if not MIN_TEASER <= length <= MAX_TEASER:
        raise BadEdit(f"the teaser lasts {length:.1f} s: {MIN_TEASER:g} to {MAX_TEASER:g} s (a range at speed 2 "
                      f"lasts half as long)")
    return teaser


def teaser_length(teaser: dict, fps: float) -> float:
    return sum(round((r["end"] - r["start"]) * fps) / fps / r["speed"] for r in teaser["ranges"])


def label_filters(label: str, height: int) -> str:
    """2026-10-23's label, scaled to the picture: a dark panel at the top left with a blue bar, the text in it."""
    if not label:
        return ""
    k = height / 1080
    x, y, h = (v * k for v in LABEL_BOX)
    size, pad, bar = LABEL_SIZE * k, LABEL_PAD * k, max(round(LABEL_BAR * k), 2)
    w = pad + text_width(label, size) + pad
    baseline = y + h / 2 + cap_height(size) / 2
    return (f",drawbox=x={x:.0f}:y={y:.0f}:w={w:.0f}:h={h:.0f}:color={PANEL}:t=fill"
            f",drawbox=x={x:.0f}:y={y:.0f}:w={bar}:h={h:.0f}:color={ACCENT}:t=fill,"
            + draw(label, x + pad, baseline, round(size)))


def teaser_seeks(signals: dict, teaser: dict) -> list[float]:
    """Where teaser_graph reads each of its ranges from: the recording once per range, each from a seek to it."""
    return [seek(signals, [r["start"]])[0] for r in teaser["ranges"]]


def teaser_graph(signals: dict, teaser: dict, draft: bool = False, first: int = 0) -> list[str]:
    """The teaser's lines of a filter graph, ending in [tv] and [ta]: each range cut frame- and sample-exact from
    an input of its own (`first`, then the next…, read from teaser_seeks), cropped, sped up (the picture by its clock,
    the sound by atempo), joined, labelled, levelled and faded out. One input per range: one input shared with the
    pieces made the final keep every frame of them read before the teaser's last range waiting for it (2026-10-27,
    a teaser from 34 to 55 min of a 57 min recording: ffmpeg killed for its memory), and ranges far apart in one
    input decoded all that lies between (the same teaser on its own: 5 min for 15 s)."""
    fps = signals["fps"]
    width, height = size_of(signals, draft)
    x, y, w, h = picture(signals, teaser["source"], teaser["zoom"])
    lines, joins = [], ""
    for i, r in enumerate(teaser["ranges"]):
        f0, f1, s0, s1 = frames(signals, r["start"], r["end"], seek(signals, [r["start"]]))
        speed = r["speed"]
        v = f"[{first + i}:v]trim=start_frame={f0}:end_frame={f1},crop={w}:{h}:{x}:{y},scale={width}:{height}:flags=lanczos,setsar=1"
        if draft:
            v += (f",drawtext=fontfile={CLOCK_FONT}:text='%{{pts\\:hms}}':fontsize=28:fontcolor=white"
                  ":box=1:boxcolor=black@0.6:boxborderw=8:x=w-tw-16:y=16")  # the label is top left
        v += f",setpts=(PTS-STARTPTS)/{speed:g},fps={fps:g}" if speed != 1 else ",setpts=PTS-STARTPTS"
        a = f"[{first + i}:a]{pin(signals)}atrim=start_sample={s0}:end_sample={s1},asetpts=PTS-STARTPTS"
        if speed != 1:
            a += f",atempo={speed:g}"
        lines += [v + f"[tv{i}]", a + f"[ta{i}]"]
        joins += f"[tv{i}][ta{i}]"
    length = teaser_length(teaser, fps)
    out = max(length - FADE, 0)
    lines.append(f"{joins}concat=n={len(teaser['ranges'])}:v=1:a=1[tc][tac]")
    lines.append(f"[tc]{label_filters(teaser['label'], height).lstrip(',')}{',' if teaser['label'] else ''}"
                 f"fade=t=out:st={out:.3f}:d={FADE},format=yuv420p[tv]")
    lines.append(f"[tac]{LOUDNESS},afade=t=out:st={out:.3f}:d={FADE}[ta]")
    return lines


def with_teaser(signals: dict, edit: dict, graph: str, draft: bool) -> str:
    """yt.filter_graph's graph with the cut list's teaser played first, in the same encode (2026-10-23's
    with-teaser render); the graph as it was when there is none. Its outputs stay [v] and [a]. The teaser reads
    inputs 1, 2… (yt.whole_seeks)."""
    teaser = edit.get("teaser")
    if not teaser:
        return graph
    lines = graph.split(";\n")
    if not (lines[-2].endswith("[v][joined]") and lines[-1].endswith("[a]")):
        raise ValueError("not yt.filter_graph's graph: it ends in [v][joined] and [a]")
    lines[-2] = lines[-2].removesuffix("[v][joined]") + "[mv][joined]"
    lines[-1] = lines[-1].removesuffix("[a]") + "[ma]"
    return ";\n".join(lines + teaser_graph(signals, teaser, draft, first=1) + ["[tv][ta][mv][ma]concat=n=2:v=1:a=1[v][a]"])


# --------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------

def encode(source: Path, dest: Path, graph: str, length: float, what: str, rate: str = "12M",
           seek: float | list[float] = 0.0, made_from: str = "") -> None:
    """Rendered as yt.stage_render renders: skipped when the file was made from this very graph (and `made_from`,
    anything else it depends on), else beside it and renamed when whole, the record written next to it only then.
    The "[render]" line gives the API its progress. `seek`: where the recording is read from, or a list, one input
    per place (teaser_seeks)."""
    record = dest.with_name(f"{dest.stem}-filter.txt")
    said = graph + (f"\n\n{made_from}\n" if made_from else "")
    if dest.exists() and record.exists() and record.read_text() == said:
        print(f"[render] {dest.name} done already (delete it to render again)")
        print(f"  -> {rel(dest)}")
        return
    print(f"[render] {dest.name}, {what}, {length:.1f} s")
    part, part_graph = dest.with_name(f"{dest.stem}.part.mp4"), record.with_name(f"{record.stem}.part.txt")
    part_graph.write_text(graph)
    run(["ffmpeg", "-y", "-loglevel", "error", "-stats", *reading(source, seek if isinstance(seek, list) else [seek]),
         "-/filter_complex", str(part_graph), "-map", "[v]", "-map", "[a]",
         "-c:v", "h264_videotoolbox", "-b:v", rate, "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
         str(part)])
    part.replace(dest)
    part_graph.write_text(said)
    part_graph.replace(record)
    print(f"  -> {rel(dest)}")


def teaser(slug: str) -> None:
    """teaser.mp4: the cut list's teaser on its own, full size."""
    d = WORK / slug
    signals, edit = load(d / "01-signals.json"), load(d / "04-edit.json")
    if not edit.get("teaser"):
        raise SystemExit("No teaser in the cut list: add a teaser first.")
    found = check_teaser(edit["teaser"], signals)
    lines = teaser_graph(signals, found)
    lines[-2] = lines[-2].removesuffix("[tv]") + "[v]"
    lines[-1] = lines[-1].removesuffix("[ta]") + "[a]"
    print(f"teaser {slug} -> {rel(d)}/")
    encode(Path(signals["video"]), d / "teaser.mp4", ";\n".join(lines), teaser_length(found, signals["fps"]),
           f"{len(found['ranges'])} ranges", seek=teaser_seeks(signals, found))


# --------------------------------------------------------------------------
# Shorts
# --------------------------------------------------------------------------

def final_range(edit: dict, fps: float, start: float, end: float) -> list[dict]:
    """The pieces of the recording a stretch of the final video is made of, clipped to it. The teaser played first is
    left out: a Short starts after it."""
    lead = publish.teaser_length(edit)
    if start < lead - 1e-6:
        raise BadEdit(f"the final video's first {lead:.1f} s are the teaser: start at {math.ceil(lead * 10) / 10:g} s "
                      f"or later")
    out, at = [], lead
    for p in edit["pieces"]:
        n, speed = publish.length(p), p.get("speed", 1.0)
        a, b = max(start, at), min(end, at + n)
        if b - a >= 2 / fps:
            out.append({**p, "start": round(p["start"] + (a - at) * speed, 3),
                        "end": round(p["start"] + (b - at) * speed, 3)})
        at += n
    return out


def stack_boxes(signals: dict, crop: list[int] | None, person: list[int] | None = None) -> tuple[list[int], list[int], int]:
    """A stack: the screen (or the region of it asked for) across the top, as tall as its shape asks, from 16:9 up to
    square; the camera, cut to the shape left, below, about `person` (a region of the camera; its middle without
    one). The two boxes in the recording's pixels, and the top's height."""
    if not signals["layout"]["camera"]:
        raise BadEdit("a stack needs the camera beside the screen, and this recording has none: take layout screen")
    w, h = SHORT
    screen = signals["layout"]["screen"]
    region = crop or [0, 0, screen[2], screen[3]]
    top = min(max(even(w * region[3] / region[2]), even(w * 9 / 16)), w)
    sx, sy, sw, sh = fit(screen, region, w / top)
    camera = signals["layout"]["camera"]
    cx, cy, cw, ch = fit(camera, person or [0, 0, camera[2], camera[3]], w / (h - top))
    return [screen[0] + sx, screen[1] + sy, sw, sh], [camera[0] + cx, camera[1] + cy, cw, ch], top


def screen_box(signals: dict, source: str, crop: list[int] | None, person: list[int] | None = None) -> list[int]:
    """A screen-only Short: the region asked for (the middle of the picture without one) at 9:16; a camera piece
    about `person`."""
    box = signals["layout"][source]
    region = (crop if source == "screen" else person) or [0, 0, box[2], box[3]]
    x, y, w, h = fit(box, region, SHORT[0] / SHORT[1])
    return [box[0] + x, box[1] + y, w, h]


def find_person(signals: dict, pieces: list[dict]) -> list[int] | None:
    """Where the creator is in the camera picture, as a region of it a pixel wide at the middle of what moves: the
    cells that change between frames a quarter of a second apart (yt.busy_cells, which finds a camera overlaid on a
    screen the same way), in pairs spread over the pieces; None when nothing does."""
    if not signals["layout"]["camera"]:
        return None
    cols, rows = GRID
    x, y, w, h = signals["layout"]["camera"]
    total = sum(p["end"] - p["start"] for p in pieces)
    pairs = []
    for k in range(PERSON_SAMPLES):
        at, t = total * (k + 0.5) / PERSON_SAMPLES, None
        for p in pieces:
            if at < p["end"] - p["start"]:
                t = p["start"] + at
                break
            at -= p["end"] - p["start"]
        raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", f"{t if t is not None else pieces[0]['start']:.2f}",
                              "-i", signals["video"], "-frames:v", "2", "-vf",
                              f"crop={w}:{h}:{x}:{y},fps=4,scale={cols}:{rows}:flags=area,format=gray",
                              "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
        if len(raw) >= 2 * cols * rows:
            pairs.append((raw[:cols * rows], raw[cols * rows:2 * cols * rows]))
    busy = busy_cells(pairs) if len(pairs) >= PERSON_SAMPLES // 2 else set()
    if not busy:
        return None
    middle = sum(c + 0.5 for c, _ in busy) / len(busy) * w / cols
    return [max(round(middle) - 1, 0), 0, 2, h]


def check_short(signals: dict, edit: dict, start, end, of: str = "final", layout: str = "stack",
                crop=None, camera=None) -> dict:
    """What a Short would be made of, checked: its pieces of the recording, its length, its file. `crop`: a region of
    the screen; `camera`: a region of the camera to keep (found from what moves in it when not given)."""
    if of not in ("final", "source"):
        raise BadEdit("of must be final (seconds of the final video) or source (seconds of the recording)")
    if layout not in LAYOUTS:
        raise BadEdit(f"layout must be one of {', '.join(LAYOUTS)}")
    a, b = number(start, "start"), number(end, "end")
    if not a < b:
        raise BadEdit("end must come after start")
    if b - a > MAX_SHORT + 1e-6:
        raise BadEdit(f"{b - a:.1f} s: a Short is {MAX_SHORT:g} s at most")
    crop, camera = crop_of(crop), crop_of(camera)
    if crop is not None:
        picture(signals, "screen", crop)
    if camera is not None:
        picture(signals, "camera", camera)
    if of == "source":
        a, b = stretch(signals, a, b, "the Short")
        pieces = [{"start": a, "end": b, "source": "screen", "zoom": 1.0}]
    else:
        total = publish.final_length(publish.timeline(edit))
        if b > total + 1e-6:
            raise BadEdit(f"{a:g}–{b:g} s is not inside the final video (0–{total:.1f} s)")
        pieces = final_range(edit, signals["fps"], a, b)
    length = publish.final_length(pieces)
    if length < MIN_SHORT:
        raise BadEdit(f"that keeps {length:.1f} s: a Short is {MIN_SHORT:g} s at least")
    if layout == "stack":
        stack_boxes(signals, crop)  # a camera, or BadEdit says why
    return {"pieces": pieces, "length": round(length, 2), "layout": layout, "crop": crop, "camera": camera,
            "file": short_file(layout, a, b, of)}


def short_file(layout: str, start: float, end: float, of: str = "final") -> str:
    """A Short's file, named after what it is taken from: making the same one again replaces it."""
    return f"short-{layout}-{start:g}-{end:g}{'-source' if of == 'source' else ''}.mp4"


SHORT_FILE = re.compile(r"short-(?P<layout>[a-z]+)-(?P<start>\d+(?:\.\d+)?)-(?P<end>\d+(?:\.\d+)?)(?P<source>-source)?\.mp4")


def caption_groups(words: list[dict], size: float = CAPTION_SIZE, room: float = SHORT[0] - 2 * CAPTION_MARGIN) -> list[list[dict]]:
    """The words a few at a time: up to CAPTION_WORDS, on one line, ended early by a cut, a pause, or punctuation."""
    groups, cur = [], []
    space = text_width(" ", size)
    for w in words:
        wide = sum(text_width(x["text"], size) for x in cur + [w]) + space * len(cur)
        if cur and (w["run"] != cur[-1]["run"] or w["start"] - cur[-1]["end"] >= publish.PAUSE
                    or len(cur) >= CAPTION_WORDS or wide > room):
            groups.append(cur)
            cur = []
        cur.append(w)
        if w["text"][-1] in ".?!,;:…":
            groups.append(cur)
            cur = []
    return groups + [cur] if cur else groups


def caption_filters(words: list[dict], total: float, baseline: float) -> str:
    """Each group of words centred on one line, each word drawn on its own at its place in the line: white while the
    group is up, yellow over itself while it is being said."""
    out = ""
    groups = caption_groups(words)
    room = SHORT[0] - 2 * CAPTION_MARGIN
    for i, g in enumerate(groups):
        g0 = g[0]["start"]
        g1 = min(groups[i + 1][0]["start"] if i + 1 < len(groups) else total, g[-1]["end"] + CAPTION_HOLD, total)
        if g1 - g0 < 0.04:
            continue
        size = CAPTION_SIZE
        wide = sum(text_width(w["text"], size) for w in g) + text_width(" ", size) * (len(g) - 1)
        if wide > room:  # one long word
            size, wide = CAPTION_SIZE * room / wide, room
        x = (SHORT[0] - wide) / 2
        for j, w in enumerate(g):
            lit_until = g[j + 1]["start"] if j + 1 < len(g) else g1
            out += "," + draw(w["text"], x, baseline, round(size), "white", CAPTION_BORDER, shown(g0, g1))
            out += "," + draw(w["text"], x, baseline, round(size), CAPTION_LIT, CAPTION_BORDER,
                              shown(max(w["start"], g0), max(lit_until, w["start"])))
            x += text_width(w["text"] + " ", size)
    return out


def short_graph(signals: dict, plan: dict, words: list[dict] | None, origin: tuple = (0.0, 0, 0)) -> str:
    """The Short's filter graph on input 0, the recording: each piece cut as yt cuts it (at its speed), framed by the
    layout, joined, the words burned in, the sound levelled."""
    w, h = SHORT
    lines, joins = [], ""
    if plan["layout"] == "stack":
        screen, camera, top = stack_boxes(signals, plan["crop"], plan["camera"])
    for i, p in enumerate(plan["pieces"]):
        f0, f1, s0, s1 = frames(signals, p["start"], p["end"], origin)
        speed = p.get("speed", 1.0)
        cut = f"[0:v]trim=start_frame={f0}:end_frame={f1}," + (f"setpts=(PTS-STARTPTS)/{speed:g},fps={signals['fps']:g}"
                                                               if speed != 1 else "setpts=PTS-STARTPTS")
        if plan["layout"] == "stack":
            lines += [cut + f",split[s{i}][c{i}]",
                      f"[s{i}]crop={screen[2]}:{screen[3]}:{screen[0]}:{screen[1]},scale={w}:{top}:flags=lanczos,setsar=1[top{i}]",
                      f"[c{i}]crop={camera[2]}:{camera[3]}:{camera[0]}:{camera[1]},scale={w}:{h - top}:flags=lanczos,setsar=1[bottom{i}]",
                      f"[top{i}][bottom{i}]vstack[v{i}]"]
        else:
            source = p["source"] if signals["layout"].get(p["source"]) else "screen"
            x, y, bw, bh = screen_box(signals, source, plan["crop"], plan["camera"])
            lines.append(cut + f",crop={bw}:{bh}:{x}:{y},scale={w}:{h}:flags=lanczos,setsar=1[v{i}]")
        lines.append(f"[0:a]{pin(signals)}atrim=start_sample={s0}:end_sample={s1},asetpts=PTS-STARTPTS"
                     f"{f',atempo={speed:g}' if speed != 1 else ''}[a{i}]")
        joins += f"[v{i}][a{i}]"
    lines.append(f"{joins}concat=n={len(plan['pieces'])}:v=1:a=1[joined][sound]")
    if plan["layout"] == "stack":
        baseline = top + 60 + cap_height(CAPTION_SIZE)
    else:
        baseline = h * CAPTION_LOW
    text = caption_filters(words, plan["length"], baseline) if words else ""
    lines.append(f"[joined]format=yuv420p{text}[v]")
    lines.append(f"[sound]{LOUDNESS}[a]")
    return ";\n".join(lines)


def short(slug: str, start: float, end: float, of: str = "final", layout: str = "stack", crop: str | None = None,
          camera: str | None = None, no_captions: bool = False) -> None:
    d = WORK / slug
    signals, edit = load(d / "01-signals.json"), load(d / "04-edit.json")
    try:
        plan = check_short(signals, edit, start, end, of, layout, crop, camera)
    except BadEdit as exc:
        raise SystemExit(str(exc))
    print(f"short {slug} -> {rel(d)}/")
    if plan["camera"] is None and (layout == "stack" or any(p["source"] == "camera" for p in plan["pieces"])):
        plan["camera"] = find_person(signals, plan["pieces"])
        print(f"  the camera kept about x = {plan['camera'][0] + 1}, where it moves" if plan["camera"]
              else "  nothing moves in the camera: its middle kept")
    words = None
    if not no_captions:
        try:
            words = publish.kept_words(publish.segments(d), plan["pieces"])
        except FileNotFoundError:
            print("  no transcript: the Short has no captions")
    origin = seek(signals, [p["start"] for p in plan["pieces"]])
    encode(Path(signals["video"]), d / plan["file"], short_graph(signals, plan, words, origin), plan["length"],
           f"{layout}, {len(plan['pieces'])} pieces", SHORT_RATE, seek=origin[0])


# --------------------------------------------------------------------------
# the end screen
# --------------------------------------------------------------------------

def check_end_screen(spec: dict, edit: dict) -> dict:
    """The end screen as it is kept in the cut list, checked against the cut: `label`, a line beside the subscribe
    slot ("" for none); `length`, 5 to 20 s, all of it over the pieces (never over the teaser)."""
    if not isinstance(spec, dict):
        raise BadEdit("the end screen must be an object")
    known = {"label", "length"}
    if unknown := set(spec) - known:
        raise BadEdit(f"an end screen takes no {', '.join(sorted(unknown))}: {', '.join(sorted(known))}")
    label = spec.get("label", "")
    if not isinstance(label, str) or "\n" in label or len(label.strip()) > MAX_LABEL:
        raise BadEdit(f"label must be one line of {MAX_LABEL} characters at most, or \"\" for none")
    length = spec.get("length", END_LENGTH)
    if type(length) not in (int, float) or not END_SHORTEST <= length <= END_LENGTH:
        raise BadEdit(f"length must be {END_SHORTEST:g} to {END_LENGTH:g} s")
    total, body = publish.final_length(publish.timeline(edit)), publish.final_length(edit["pieces"])
    if total < END_VIDEO:
        raise BadEdit(f"the video lasts {total:.1f} s: YouTube shows an end screen on a video of {END_VIDEO:g} s or more")
    if length > body + 1e-6:
        raise BadEdit(f"the end screen would cover the teaser: the pieces last {body:.1f} s, make it {math.floor(body):g} s "
                      f"or less")
    return {"label": label.strip(), "length": round(float(length), 3)}


def end_screen_lines(width: int, height: int, label: str, into: str, out: str) -> list[str]:
    """The end screen made from the picture `into`, its clock from 0: the picture blurred and dimmed to fill the
    frame, the video playing on in the top left, the two video slots a little darker, the subscribe slot left as it
    is, an optional line beside it; faded in over the full picture. Its labels start with "es" (the graphs it is
    added to use none such)."""
    k = width / 1920
    box = lambda b: tuple(round(v * k) for v in b)
    px, py, pw, ph = box(END_PLAYING)
    pw, ph = even(pw), even(ph)
    slots = "".join(f",drawbox=x={x}:y={y}:w={w}:h={h}:color={END_SLOT}:t=fill" for x, y, w, h in map(box, END_VIDEOS))
    text = ""
    if label:
        sx, sy, sw, sh = box(END_SUBSCRIBE)
        size = round(END_SIZE * k)
        text = "," + draw(label, sx + sw + round(40 * k), sy + sh / 2 + cap_height(size) / 2, size)
    return [
        f"{into}setpts=PTS-STARTPTS,scale={width}:{height},setsar=1,split=3[esfull][esback][esfront]",
        f"[esback]gblur=sigma={END_BLUR * k:g},drawbox=x=0:y=0:w=iw:h=ih:color={END_DIM}:t=fill{slots}[esbackdrop]",
        f"[esfront]scale={pw}:{ph}:flags=lanczos[essmall]",
        f"[esbackdrop][essmall]overlay=x={px}:y={py}{text},format=yuva420p,fade=t=in:st=0:d={END_FADE}:alpha=1[esscreen]",
        f"[esfull][esscreen]overlay=x=0:y=0:shortest=1,format=yuv420p{out}",
    ]


def end_screen_graph(width: int, height: int, length: float, label: str = "") -> str:
    """The end screen on input 0 from its start, the sound faded out over its last second: what the preview of a
    video already cut to its last seconds would be."""
    return ";\n".join(end_screen_lines(width, height, label, "[0:v]", "[v]")
                       + [f"[0:a]asetpts=PTS-STARTPTS,afade=t=out:st={max(length - 1.0, 0):.3f}:d=1[a]"])


def outputs_renamed(graph: str, v: str, a: str) -> str:
    """A whole video's graph with its outputs [v] and [a] renamed: they are named last (filter_graph, with_teaser),
    after any text drawn in the pieces."""
    head, found_v, tail = graph.rpartition("[v]")
    head, found_a, rest = (head + v + tail).rpartition("[a]")
    if not found_v or not found_a:
        raise ValueError("not a whole video's graph: it ends in [v] and [a]")
    return head + a + rest


def with_end_screen(signals: dict, edit: dict, graph: str, draft: bool) -> str:
    """A whole video's graph (outputs [v] and [a]) with the cut list's end screen over its last seconds, in the same
    encode: the picture split where the end screen starts, the end screen made from the second part, the two joined
    again; the sound faded out over the last second. The graph as it was when there is none, and when the cut has
    become too short for it since it was saved (said on the way)."""
    spec = edit.get("end_screen")
    if not spec:
        return graph
    try:
        spec = check_end_screen(spec, edit)
    except BadEdit as exc:
        print(f"  !! the end screen left out: {exc}")
        return graph
    total = publish.final_length(publish.timeline(edit))
    at = total - spec["length"]
    width, height = size_of(signals, draft)
    return ";\n".join([outputs_renamed(graph, "[esv]", "[esa]"),
                        "[esv]split=2[esbody][esend]",
                        f"[esbody]trim=end={at:.3f}[eshead]",
                        *end_screen_lines(width, height, spec["label"], f"[esend]trim=start={at:.3f},", "[estail]"),
                        "[eshead][estail]concat=n=2:v=1:a=0[v]",
                        f"[esa]afade=t=out:st={total - 1.0:.3f}:d=1[a]"])


def end_screen(slug: str) -> None:
    """end-screen.mp4: the cut list's end screen over the cut's last seconds, read from the recording (the final
    need not be rendered), to watch before the final, which plays it in the same place."""
    d = WORK / slug
    signals, edit = load(d / "01-signals.json"), load(d / "04-edit.json")
    if not edit.get("end_screen"):
        raise SystemExit("No end screen in the cut list: add an end screen first.")
    try:
        spec = check_end_screen(edit["end_screen"], edit)
    except BadEdit as exc:
        raise SystemExit(str(exc))
    total = publish.final_length(publish.timeline(edit))
    pieces = final_range(edit, signals["fps"], total - spec["length"], total)
    origin = seek(signals, [p["start"] for p in pieces])
    width, height = size_of(signals, False)
    graph = filter_graph(signals, pieces, False, edit.get("texts", []), origin)
    lines = [outputs_renamed(graph, "[esv]", "[esa]"), *end_screen_lines(width, height, spec["label"], "[esv]", "[v]"),
             f"[esa]afade=t=out:st={max(spec['length'] - 1.0, 0):.3f}:d=1[a]"]
    print(f"end-screen {slug} -> {rel(d)}/")
    encode(Path(signals["video"]), d / "end-screen.mp4", ";\n".join(lines), spec["length"],
           f"the last {spec['length']:g} s of {len(pieces)} pieces", seek=origin[0])
