"""screen: the text on the final's slides in another language, redrawn in place, ported from the
earlier dubbing tool's slides.py, built for one training series' slides.

    python3 -m engine screen <slug> [--lang fr] [--again]
        every block of text on the final's slides found and measured from the pixels (where its ink is, its colour,
        weight and size, the frames it is on screen), then translated; then it STOPS, for the creator (and Claude)
        to read and correct the translations
    python3 -m engine screen-render <slug> [--lang fr] [--stills] [--until s]
        each block hidden (its area rebuilt from its border, so a flat yellow box stays flat yellow) and the
        translation drawn in the same font, colour, size and baseline, over the same frames

What differs from that tool:
  - The app's ffmpeg is LGPL: no `delogo` and no libass. A block's text is measured and drawn with `drawtext`
    (the measure is taken from the renderer that will draw, as before), and the cover is delogo's own method done
    here: each pixel of the area interpolated from the area's border, on a frame of that appearance, laid on with
    `overlay` for exactly the frames the block is on screen. A cover therefore holds still: a block whose
    surroundings move while it is shown (text over the presenter) is left as it is and said ("over a moving
    picture"), rather than covered by a patch that freezes.
  - The font is a setting (screen_font: a folder holding the slides' font, its light, regular and bold files);
    by default Roboto Condensed, bundled (SIL OFL). Lettering that does not fit the font is left as it is and said,
    as before: a wrong replacement is worse than the original.
  - The language pair is the transcript's language and `--lang` (dub.LANGUAGES), not English to French; the prompts
    follow it. No lever names, no series to borrow measurements from, no burned-in subtitle band to read: the
    glossary is the dub's script in that language when there is one, else what the video says.
  - App interfaces are not slides (screencast UI text is not v1): the reading says to leave menus,
    buttons, code and file names alone.
  - The review stop is over the API and the MCP (get_screen_text, update_screen_text): a correction is kept in
    10-overrides.json, on the text as shown, so it survives a detect made again.

In the project, screen-<lang>/:
  00-source.json   the final it was made from (size, time, frame size and rate) and the cut's print
  10-reads.json    the model's reading of each keyframe (kept: detecting again costs no call); 10-rereads.json
  10-slides.json   THE REVIEW STOP: each block, its text, its translation, whether it is translated (and if not, why),
                   its measurement and the times it is on screen
  10-overrides.json  the creator's decisions, on the text as shown: {"text": {"translate", "translation", "weight"}}
  patches/         one cover per appearance (a PPM image), 10-filter.txt the whole graph
and beside the final: <slug>.<lang>.screen.mp4 (the final with its slides in <lang>, and the dub's sound when the
dub in <lang> is voiced and of this final), and screen-<lang>/stills/ (one picture a moment, to check).
"""

import base64
import concurrent.futures
import json
import operator
import re
import shutil
import statistics
import subprocess
from functools import lru_cache
from pathlib import Path

from . import gemini, publish
from .dub import LANGUAGES, check_final, final_print, language, lines_of, run, source_language
from .dub import folder as dub_folder
from .dub import stale as dub_stale
from .ingest import WORK, load, rel, save, write
from .yt import escape

READ_MODEL = "gemini-3.5-flash"     # boxes as good as pro's at a sixth of the wait; pixels refine them
TRANSLATE_MODEL = "gemini-3.1-pro-preview"
FALLBACK = "gemini-3.5-flash"
FONTS = Path(__file__).resolve().parent / "fonts"
# The bundled slide font (Roboto Condensed, SIL OFL: RobotoCondensed-OFL.txt); screen_font replaces it.
DEFAULT_FONT = {"light": FONTS / "RobotoCondensed-Light.ttf", "regular": FONTS / "RobotoCondensed-Regular.ttf",
                "bold": FONTS / "RobotoCondensed-Bold.ttf"}
WEIGHTS = ("light", "regular", "bold")

# The picture: set from the final (frame_size); the defaults are the size the thresholds below were measured at.
W, H = 1920, 1080
BAND = 1080            # first row of a burned-in subtitle band, left untouched; the frame's height when there is none
PAD = 10               # background kept around the ink in each cover: an interpolated patch smears ink its border touches
MIN_SCALE = 0.72       # a translation may shrink to this share of the original size before it is flagged
FLOOR_SCALE = 0.55     # and never below this
SHORTEN_BELOW = 0.9    # a translation that would shrink below this is sent back to be shortened
THUMB = (96, 16)       # per-block thumbnail for the presence scan
STRIP = 8              # thumbnail columns per strip: about one character
ON, OFF = 8.0, 22.0    # thumbnail distance: fully on below ON, gone above OFF
MAX_FADE = 0.8         # seconds: a longer change into or out of a block is motion, not a fade
CUT = 25.0             # thumbnail change in one frame that means a cut, not a fade (cuts: 80+)
BAD_FIT = 0.15         # font-fit score past which the model's box is re-read (good ones: < 0.1)
NO_FIT = 0.25          # and past which, after re-reads, the block is not the slide font (soft or
                       # translucent type scores up to ~0.2; handwriting and graphics 0.3 and up)
GOOD_FIT = 0.08        # a fit this good needs no widening
SHAPE_SLACK = 0.04     # ink-spread gap allowed before a measurement is penalised (good: ~0.02)
MOVING = 6.0           # mean luma change of a cover's border across an appearance past which it is not a still picture


def folder(d: Path, lang: str) -> Path:
    return d / f"screen-{lang}"


# --------------------------------------------------------------------------
# the font and the picture
# --------------------------------------------------------------------------

def fonts(work: Path = WORK) -> dict[str, Path]:
    """The slides' font, a file a weight: the settings' screen_font folder (its light, regular and bold files,
    found by name), else the bundled Roboto Condensed."""
    from .settings import saved
    where = saved(work).get("screen_font")
    return font_files(Path(where)) if where else dict(DEFAULT_FONT)


def font_files(where: Path) -> dict[str, Path]:
    """A font folder's light, regular and bold files: by name ("Light", "Bold"), italics and other weights left out;
    a weight not found takes the regular file."""
    found = sorted(p for p in where.iterdir() if p.suffix.lower() in (".ttf", ".otf")) if where.is_dir() else []
    upright = [p for p in found if "italic" not in p.stem.lower() and "oblique" not in p.stem.lower()]
    def named(*words):
        return next((p for p in upright if any(w in p.stem.lower().replace("-", "").replace("_", "") for w in words)),
                    None)
    regular = named("regular", "book") or next((p for p in upright if not re.search(
        r"(thin|light|medium|semibold|bold|black|heavy)", p.stem.lower())), None)
    if not regular:
        raise SystemExit(f"No regular weight in {where}: screen_font must be a folder holding the slides' font "
                         f"(.ttf or .otf files, its regular weight at least).")
    light = named("light") if named("light") and "extralight" not in named("light").stem.lower() else None
    bold = next((p for p in upright if re.search(r"bold$", p.stem.lower().replace("-", "")) and "semi" not in
                 p.stem.lower() and "extra" not in p.stem.lower()), None)
    return {"light": light or regular, "regular": regular, "bold": bold or regular}


FONT = dict(DEFAULT_FONT)  # the weights in use; set by use_font


def use_font(files: dict[str, Path]) -> None:
    FONT.clear()
    FONT.update(files)
    ink.cache_clear()


def font_arg(weight: str) -> str:
    return "'" + FONT[weight].as_posix().replace(":", "\\:").replace("'", "") + "'"


def frame_size(video: Path) -> tuple[int, int]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                          "-of", "csv=p=0", str(video)], capture_output=True, text=True, check=True).stdout
    w, h = map(int, out.strip().split(",")[:2])
    return w, h


def use_picture(w: int, h: int, band: int = 0) -> None:
    """The size every measure below works in (module-wide: one job, one video, one process)."""
    global W, H, BAND
    W, H, BAND = w, h, band or h


def frame_rate(video: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=r_frame_rate", "-of", "default=nw=1:nk=1", str(video)],
                         capture_output=True, text=True, check=True).stdout.strip()
    num, _, den = out.partition("/")
    return float(num) / float(den or 1)


def grab(video: Path, t: float, fmt: str = "rgb24") -> bytes:
    """One full frame at `t`, raw."""
    return subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
                           "-f", "rawvideo", "-pix_fmt", fmt, "-"], capture_output=True, check=True).stdout


def frame_at(frames: dict, video: Path, t: float, rows: int = 0) -> bytes:
    """The frame at t from `frames`, grabbed once (its first `rows` rows: BAND by default)."""
    key = round(t, 3)
    if key not in frames:
        frames[key] = grab(video, t)[:W * (rows or BAND) * 3]
    return frames[key]


def jpeg(video: Path, t: float) -> bytes:
    return subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
                           "-q:v", "3", "-f", "image2", "-c:v", "mjpeg", "-"], capture_output=True, check=True).stdout


def lum(p) -> int:
    return (p[0] * 299 + p[1] * 587 + p[2] * 114) // 1000


# --------------------------------------------------------------------------
# keyframes: one per text state, not one per second
# --------------------------------------------------------------------------

def keyframes(video: Path) -> list[float]:
    """Times worth reading. Shots are split at hard changes; a still shot (a slide)
    gets the last, settled frame of each build state (a frame just after a step
    can catch an element mid-fade, and its colour and reference with it), a
    moving shot (the presenter) a frame every 15 s — its text is a fixed title bug."""
    tw, th, rate = 96, 44, 2
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf",
                          f"crop={W}:{BAND}:0:0,fps={rate},scale={tw}:{th}:flags=area,format=gray",
                          "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    n, size = len(raw) // (tw * th), tw * th
    frames = [raw[i * size:(i + 1) * size] for i in range(n)]
    diff = [0.0] + [sum(map(abs, map(operator.sub, frames[i], frames[i - 1]))) / size for i in range(1, n)]
    cuts = [0] + [i for i in range(1, n) if diff[i] > 20] + [n]
    times: list[float] = []
    for a, b in zip(cuts, cuts[1:]):
        a2, b2 = a + 1, b - 1                        # stay clear of the transition frames
        if b2 <= a2:
            continue
        inner = diff[a2 + 1:b2 + 1]
        if inner and statistics.median(inner) < 0.5:  # still: a slide, maybe with builds
            steps = [i for i in range(a2 + 1, b2 + 1) if diff[i] > 0.3]
            picks = [i - 1 for i in steps if i - 1 > a2] + [b2]
            # and the middle of each state: its last frame can be mid-way out (a wipe
            # that has already taken the last letter).
            ends = [a2] + sorted(set(picks))
            picks += [(x + y) // 2 for x, y in zip(ends, ends[1:]) if y - x >= 4]
        else:
            # From the start of the shot, not its middle: a slide beside the presenter
            # can build up and change while they talk.
            picks = list(range(a2 + 2, b2 + 1, 30)) + [b2]
            picks += builds_beside(frames, a2, b2)
        times += [i / rate for i in picks]
    return sorted(set(round(t, 2) for t in times))


def builds_beside(frames: list[bytes], a: int, b: int) -> list[int]:
    """In a moving shot, the frames where the still part of the picture (a slide
    beside the presenter) changes for good: 2 s after each change, once settled."""
    if b - a < 8:
        return []
    size = len(frames[a])
    moves = [[abs(frames[i][k] - frames[i - 1][k]) for k in range(size)] for i in range(a + 1, b + 1)]
    # Cells that almost never move (95% of frames): the slide, not the presenter,
    # who sits still for long stretches but moves now and then.
    cut = int(len(moves) * 0.95)
    still = [k for k in range(size) if sorted(m[k] for m in moves)[cut] < 2]
    picks, last = [], -99
    for i in range(a + 1, b - 3):
        # A build: still cells that change and stay changed 2 s later (a gesture
        # crossing the slide comes back).
        changed = [k for k in still if abs(frames[i + 4][k] - frames[i - 1][k]) > 12
                   and abs(frames[min(i + 10, b)][k] - frames[i - 1][k]) > 12]
        if len(changed) >= 6 and i - last > 6:
            picks.append(min(i + 4, b))
            last = i
    return picks


# --------------------------------------------------------------------------
# reading: the model says what the text is; the pixels say where it is
# --------------------------------------------------------------------------

READ_PROMPT = """\
This is one frame ({w}x{h}) of a video: slides, a screen recording, or a presenter.{band}

List every block of {source} text in the picture{above}. A block is text that shares
   one style and one background: a title and the body under it are two blocks; a
   two-line label is one block. For each block give:
   - "text": exactly as shown, "\\n" between its visual lines;
   - "box_2d": [ymin, xmin, ymax, xmax] normalised to 0-1000, tight around the ink;
   - "weight": "light", "regular" or "bold";
   - "align": "left", "center" or "right";
   - "translate": true for text made for the viewer to read: a slide's titles and
     body, a diagram's labels, a caption or title card. false for an app's own
     interface (menus, buttons, tabs, an address bar, a file list, a dialog),
     code and terminal output, file names, logos, brand or product names,
     trademarks, URLs, and people's names or citations of them. The video's
     topic or title is not a brand, even as a small title in a corner.

Answer with JSON only: {{"blocks": [...]}}."""


def parse_reply(text: str):
    """The first JSON value in a reply: flash sometimes appends a second copy."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0]
    return json.JSONDecoder().raw_decode(text.strip())[0]


def generate(model: str, parts: list[dict], config: dict) -> dict:
    """Pro's daily request cap is low; past it, flash does the job."""
    try:
        return gemini.generate(model, parts, config=config, fallback=FALLBACK)
    except gemini.DailyQuota:
        if model == FALLBACK:
            raise
        return gemini.generate(FALLBACK, parts, config=config)


def read_prompt(source: str) -> str:
    band = (f" The band across the bottom (below {100 * BAND // H}% of the height) holds burned-in subtitles of "
            f"the speech: leave it out." if BAND < H else "")
    return READ_PROMPT.format(w=W, h=H, band=band, source=language(source) if source in LANGUAGES else "",
                              above=" ABOVE the band" if BAND < H else "")


def read_frame(video: Path, t: float, source: str, model: str = READ_MODEL) -> dict:
    img = base64.b64encode(jpeg(video, t)).decode()
    config = {"responseMimeType": "application/json", "temperature": 0.0}
    if model == READ_MODEL:  # reading type off a frame needs little thought, and thought is billed as output
        config["thinkingConfig"] = {"thinkingLevel": "low"}
    resp = generate(model, [{"inline_data": {"mime_type": "image/jpeg", "data": img}},
                            {"text": read_prompt(source)}], config)
    out = parse_reply(gemini.first_text(resp))
    if isinstance(out, list):  # the blocks without their wrapper
        out = {"blocks": out}
    out["t"] = t
    return out


def _norm(text: str) -> str:
    """Matching key: OCR reads the same closing quote as ”, " or nothing."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s&]", "", text)).strip().lower()


def _iou(a, b) -> float:
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union else 0.0


# --------------------------------------------------------------------------
# the renderer's own ink: drawtext, as it will draw
# --------------------------------------------------------------------------

def drawn(text: str, weight: str, x: float, baseline: float, size: float, colour: str = "white",
          enable: str = "", alpha: str = "") -> str:
    """One line of text, placed by its baseline (y_align=baseline), in the slides' font."""
    out = (f"drawtext=fontfile={font_arg(weight)}:text='{escape(text)}':fontsize={size:.2f}:fontcolor={colour}"
           f":x={x:.1f}:y={baseline:.1f}:y_align=baseline")
    if alpha:
        out += f":alpha='{alpha}'"
    return out + (f":enable='{enable}'" if enable else "")


@lru_cache(maxsize=4096)
def ink(text: str, weight: str, fs: float = 100.0) -> tuple:
    """Ink box of `text` drawn at size `fs` with its pen at (0, baseline 0): (x0, y0, x1, y1, coverage, column
    profile). Measuring the renderer, rather than trusting font metrics, keeps the translation on exactly the
    baseline the original had."""
    fs = round(fs, 2)
    cw = min(16000, int(len(text) * fs) + 200)
    ch = int(fs * 3) + 40
    ox, by = 40, int(fs * 2) + 20
    raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=black:s={cw}x{ch}:d=1", "-vf",
                          drawn(text, weight, ox, by, fs) + ",format=gray", "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, check=True).stdout
    thr = 77  # 30 % coverage: the same rule `measure` applies to the video
    hot = bytes.maketrans(bytes(range(256)), bytes(1 if v > thr else 0 for v in range(256)))
    on = raw.translate(hot)
    rows = [y for y in range(ch) if max(on[y * cw:(y + 1) * cw])]
    if not rows:
        raise RuntimeError(f"drawtext drew nothing for {text!r}")
    y0, y1 = rows[0], rows[-1] + 1
    cols = [x for x in range(cw) if max(on[y0 * cw + x:y1 * cw:cw])]
    x0, x1 = cols[0], cols[-1] + 1
    count = sum(sum(on[y * cw + x0:y * cw + x1]) for y in range(y0, y1))
    # The column profile of the middle of the line only: ascenders, descenders and a
    # neighbouring line stay out of it.
    m0, m1 = y0 + (y1 - y0) // 5, y1 - (y1 - y0) // 5
    columns = [sum(on[m0 * cw + x:m1 * cw:cw]) for x in range(x0, x1)]
    return (x0 - ox, y0 - by, x1 - ox, y1 - by, count / ((x1 - x0) * (y1 - y0)), tuple(bins(columns)))


def bins(columns: list[int], n: int = 100) -> list[float]:
    """A column profile resampled to n bins, so two widths can be compared."""
    w = len(columns)
    return [sum(columns[i * w // n:max(i * w // n + 1, (i + 1) * w // n)]) / max(1, (i + 1) * w // n - i * w // n)
            for i in range(n)]


def spread(a, b) -> float:
    """Largest gap between two profiles' cumulative ink, left to right (0 = same).
    Kerning shifts a letter by a pixel or two and barely moves it; ink that is
    not the text, at either end, moves it a lot."""
    ta, tb = sum(a) or 1, sum(b) or 1
    ca = cb = worst = 0.0
    for x, y in zip(a, b):
        ca, cb = ca + x / ta, cb + y / tb
        worst = max(worst, abs(ca - cb))
    return worst


# --------------------------------------------------------------------------
# measuring a block in a frame
# --------------------------------------------------------------------------

def measure(frame: bytes, block: dict) -> dict | None:
    """Ink, colour, lines, weight and size of one block, from the frame's pixels.
    Two readings of the background, and a wide or a tight margin around the
    model's box (a bright wall behind a translucent panel reads as ink); the
    combination the real font fits best wins."""
    got = [m for m in (measure_with(frame, block, how, e) for how in ("ring", "common") for e in (18, 4)) if m]
    return choose(got, block.get("core") or block["box_2d"])


def suspect(m: dict) -> bool:
    """Ink cut off at the edge of its search area, in a block whose lines then
    disagree on the size: the box was too narrow for the longest line. (Lines of
    one block agree within 0.03 when all of each is measured.)"""
    return (any(m["clipped"]) and len(m["lines"]) > 1
            and isinstance(m["parts"][0], float) and m["parts"][0] > 0.03)


def choose(got: list[dict], core: list) -> dict | None:
    """The best-fitting measurement, preferring one whose ink stays inside the
    model's box: soft or translucent type fits less tightly than junk that runs on
    past it (a bright wall behind a panel) happens to, and the model's box is
    usually right — when it is not, nothing inside it fits at all."""
    if not got:
        return None
    x0, x1 = core[1] * W / 1000 - 10, core[3] * W / 1000 + 10
    # Ink that runs into the edge of its search area may go on: not "inside".
    inside = [m for m in got if m["ink"][0] >= x0 and m["ink"][2] <= x1 and m["score"] <= NO_FIT
              and not suspect(m)]
    return min(inside or got, key=lambda m: m["score"])


def size_of(line: dict, weight: str) -> float:
    r = ink(line["text"], weight)
    return 100 * (line["x1"] - line["x0"]) / (r[2] - r[0])


def measure_with(frame: bytes, block: dict, how: str, e: int = 18) -> dict | None:
    """One measurement, with the background read `how` ("ring" or "common") and
    a search margin of `e` pixels around the model's box."""

    def region(b):
        gx0, gy0, gx1, gy1 = b[1] * W / 1000, b[0] * H / 1000, b[3] * W / 1000, b[2] * H / 1000
        return (gx0, gy0, gx1, gy1, max(1, int(gx0 - e)), max(1, int(gy0 - e)),
                min(W - 1, int(gx1 + e)), min(BAND - 1, int(gy1 + e)))

    # The model's own box (core) sets the background, polarity and contrast; the
    # search box, wider when the core proved too narrow, only bounds the ink.
    cx0, gy0, cx1, gy1, kx0, ky0, kx1, ky1 = region(block.get("core") or block["box_2d"])
    _, _, _, _, rx0, ry0, rx1, ry1 = region(block["box_2d"])
    if rx1 - rx0 < 8 or ry1 - ry0 < 8 or kx1 - kx0 < 8 or ky1 - ky0 < 8:
        return None
    px = lambda x, y: frame[(y * W + x) * 3:(y * W + x) * 3 + 3]  # noqa: E731
    if how == "ring":
        # Text over a photo: the median of a ring around the box.
        ring = ([px(x, y) for x in range(kx0, kx1) for y in (ky0, ky0 + 1, ky1 - 2, ky1 - 1)]
                + [px(x, y) for y in range(ky0, ky1) for x in (kx0, kx0 + 1, kx1 - 2, kx1 - 1)])
        bg = tuple(statistics.median(q[c] for q in ring) for c in range(3))
    else:
        # Text in a box: the commonest colour inside the model's box. Text covers a
        # fifth of it at most; a ring around the box can cross onto a chalkboard.
        inside = [px(x, y) for y in range(ky0 + e, ky1 - e) for x in range(kx0 + e, kx1 - e, 2)] \
            or [px(x, y) for y in range(ky0, ky1) for x in range(kx0, kx1, 2)]
        buckets: dict = {}
        for q in inside:
            buckets.setdefault((q[0] >> 5, q[1] >> 5, q[2] >> 5), []).append(q)
        common = max(buckets.values(), key=len)
        if len(common) < 0.5 * len(inside):  # no flat box here (white letters over a photo would win)
            return None
        bg = tuple(statistics.median(q[c] for q in common) for c in range(3))
    bgl = lum(bg)
    d = {(x, y): lum(px(x, y)) - bgl for y in range(ry0, ry1) for x in range(rx0, rx1)}
    core = [d[(x, y)] for y in range(ky0, ky1) for x in range(kx0, kx1)]
    sign = 1 if sum(v > 40 for v in core) > sum(v < -40 for v in core) else -1
    strong = sorted(sign * v for v in core if sign * v > 20)
    if len(strong) < 30:
        return None
    contrast = strong[int(len(strong) * 0.9)]
    thr = max(25, 0.3 * contrast)
    mask = {k for k, v in d.items() if sign * v > thr}
    # The edge of a box or a change of background crosses the whole search area;
    # a letter never does (the area has margins above and below). Drop those.
    full_x = {x for x in range(rx0, rx1) if sum((x, y) in mask for y in range(ry0, ry1)) > 0.85 * (ry1 - ry0)}
    full_y = {y for y in range(ry0, ry1) if sum((x, y) in mask for x in range(rx0, rx1)) > 0.85 * (rx1 - rx0)}
    # and the anti-aliased pixels beside it (text sits well inside its box)
    full_x = {x + k for x in full_x for k in range(-3, 4)}
    full_y = {y + k for y in full_y for k in range(-3, 4)}
    mask = {(x, y) for x, y in mask if x not in full_x and y not in full_y}

    # Lines: runs of inked rows, keeping only runs centred inside the model's box
    # (a neighbour caught by the margin is dropped), merged down to the line count.
    rowcount = {y: sum((x, y) in mask for x in range(rx0, rx1)) for y in range(ry0, ry1)}
    runs, cur = [], None
    for y in range(ry0, ry1):
        if rowcount[y]:
            cur = [cur[0], y] if cur and y - cur[1] <= 2 else [y, y]
            if not runs or runs[-1][0] != cur[0]:
                runs.append(cur)
            else:
                runs[-1] = cur
    runs = [r for r in runs if gy0 - 4 <= (r[0] + r[1]) / 2 <= gy1 + 4]

    # A line just under the block (the URL under a title bug) can touch its
    # descenders and join its run. Near each edge of the model's box, cut at the
    # least-inked row (the first one, counting from the text): the gap above the
    # URL, or the first empty row when the box was simply drawn a little short.
    def gap_row(rows, r):
        dense = max(rowcount[y] for y in range(r[0], r[1] + 1))
        thin = [y for y in rows if rowcount[y] <= 0.15 * dense]
        return min(thin, key=lambda y: rowcount[y]) if thin else None

    def cut_below(r):
        if r[1] <= gy1 + 8:
            return r
        y = gap_row(range(max(r[0] + 1, int(gy1) - 4), min(r[1], int(gy1) + 24) + 1), r)
        return [r[0], y - 1] if y else [r[0], int(gy1) + 4]  # no gap: the box decides

    def cut_above(r):
        if r[0] >= gy0 - 8:
            return r
        y = gap_row(range(min(r[1] - 1, int(gy0) + 4), max(r[0], int(gy0) - 24) - 1, -1), r)
        return [y + 1, r[1]] if y else [int(gy0) - 4, r[1]]
    runs = [cut_above(cut_below(r)) for r in runs]
    runs = [r for r in runs if r[0] <= r[1]]
    texts = block["text"].split("\n")
    while len(runs) > len(texts):
        gaps = [runs[i + 1][0] - runs[i][1] for i in range(len(runs) - 1)]
        i = gaps.index(min(gaps))
        runs[i:i + 2] = [[runs[i][0], runs[i + 1][1]]]
    if len(runs) < len(texts) and runs:
        # Lines set tight touch (descenders on ascenders): cut at the least-inked
        # row near each expected boundary.
        top, bot, k = runs[0][0], runs[-1][1], len(texts)
        step = (bot - top + 1) / k
        cuts = []
        for i in range(1, k):
            target = top + step * i
            window = range(max(top + 1, int(target - step / 3)), min(bot, int(target + step / 3)) + 1)
            cuts.append(min(window, key=lambda y: (rowcount[y], abs(y - target))) if window else int(target))
        edges = [top] + cuts + [bot + 1]
        runs = [[edges[i], edges[i + 1] - 1] for i in range(k)]
    if not runs:
        return None

    lines = []
    for (ya, yb), text in zip(runs, texts):
        xs = [x for x in range(rx0, rx1) if any((x, y) in mask for y in range(ya, yb + 1))]
        # A lit wall behind a panel reads as ink too, but as a solid block: an
        # unbroken run of inked columns wider than the line is tall, and mostly
        # filled. Letters leave gaps between them and fill a third or so.
        h, solid, run_ = yb - ya + 1, set(), []
        for x in xs + [None]:
            if x is not None and run_ and x == run_[-1] + 1:
                run_.append(x)
                continue
            if len(run_) > h and sum((c, y) in mask for c in run_ for y in range(ya, yb + 1)) > 0.45 * len(run_) * h:
                solid.update(run_)
            run_ = [x] if x is not None else []
        xs = [x for x in xs if x not in solid]
        # A line is columns of ink no further apart than a word space; anything past
        # a wider gap (a balloon, the edge of a panel) is not this text. Keep the
        # clusters that reach into the model's box.
        gap = max(10, 0.45 * (yb - ya))  # a word space is ~0.2 em; a window frame is further
        clusters = []
        for x in xs:
            if clusters and x - clusters[-1][-1] <= gap:
                clusters[-1].append(x)
            else:
                clusters.append([x])
        xs = [x for c in clusters if c[-1] >= cx0 - gap and c[0] <= cx1 + gap for x in c]
        if not xs:
            return None
        ys = [y for y in range(ya, yb + 1) if any((x, y) in mask for x in xs)]
        lx0, lx1, ly0, ly1 = xs[0], xs[-1] + 1, ys[0], ys[-1] + 1
        on = sum((x, y) in mask for y in range(ly0, ly1) for x in range(lx0, lx1))
        lines.append({"text": text.strip(), "x0": lx0, "y0": ly0, "x1": lx1, "y1": ly1,
                      "coverage": on / ((lx1 - lx0) * (ly1 - ly0))})
    if any(not ln["text"] for ln in lines):
        return None
    top = [px(x, y) for ln in lines for y in range(ln["y0"], ln["y1"]) for x in range(ln["x0"], ln["x1"])
           if (x, y) in mask and sign * d[(x, y)] > 0.8 * contrast]
    if not top:  # nothing strongly inked inside the lines: not text we can measure
        return None
    color = tuple(round(sum(p[c] for p in top) / len(top)) for c in range(3))

    # Weight and size: draw the line in each weight; the right one matches the
    # original's proportions and stroke coverage at the size its width implies.
    longest = max(lines, key=lambda ln: ln["x1"] - ln["x0"])
    best = None
    # Shape: where the line's ink lies, left to right, against the text drawn
    # in its place. Ink that is not the text (a window frame, a box edge) shifts it,
    # even when it happens to keep the proportions.
    h5 = (longest["y1"] - longest["y0"]) // 5
    shape = bins([sum((x, y) in mask for y in range(longest["y0"] + h5, longest["y1"] - h5))
                  for x in range(longest["x0"], longest["x1"])])
    for weight in WEIGHTS:
        r = ink(longest["text"], weight)
        fs = 100 * (longest["x1"] - longest["x0"]) / (r[2] - r[0])
        if len(lines) > 1:
            # Several lines: each line's width must give the same size. Heights are
            # not trusted here — tightly set lines lock descenders into ascenders.
            sizes = [size_of(ln, weight) for ln in lines if len(ln["text"]) >= 4]
            fs = statistics.median(sizes) if sizes else fs
            ratio = max(abs(z - fs) / fs for z in sizes) if len(sizes) > 1 else 0.0
        else:
            ratio = abs(fs - 100 * (longest["y1"] - longest["y0"]) / (r[3] - r[1])) / fs
        if not 8 <= fs <= 400:  # not lettering this font could have made
            return None
        shown_ = ink(longest["text"], weight, fs)
        cov = shown_[4]
        score = ratio + abs(cov - longest["coverage"]) + 3 * max(0.0, spread(shape, shown_[5]) - SHAPE_SLACK)
        parts = (round(ratio, 3), round(abs(cov - longest["coverage"]), 3), round(spread(shape, shown_[5]), 3))
        if longest["y1"] >= BAND - 3 and fs <= 130:  # text, not a graphic word like "START"
            # The line runs on under the subtitle band: only its top shows, so its
            # height, stroke and middle band say nothing. Its width still gives the
            # size; the weight is the model's.
            score, parts = 0.1 + (0.0 if block.get("weight") == weight else 0.05), ("under the band",)
        if block.get("weight") == weight:
            score -= 0.03  # the model's eye breaks near-ties
        if best is None or score < best[0]:
            best = (score, weight, fs, parts)
    score, weight, fs, parts = best
    # A list can mix weights: a bold item over regular sub-items. Each line takes the
    # weight whose stroke matches its own ink, kept only if the line widths then
    # agree on one size better than with a single weight (noise does not).
    long_lines = [ln for ln in lines if len(ln["text"].strip()) >= 4]
    # Only lines of a size the font could have made (a line read far too narrow
    # gives a size the renderer does not even draw).
    if not all(8 <= size_of(ln, w) <= 400 for ln in long_lines for w in WEIGHTS):
        long_lines = []
    if len(long_lines) > 1 and parts != ("under the band",):
        each = {id(ln): min(WEIGHTS, key=lambda w: abs(ink(ln["text"], w, size_of(ln, w))[4] - ln["coverage"]))
                for ln in long_lines}
        if len(set(each.values())) > 1:
            spread_of = lambda sizes: max(abs(z - statistics.median(sizes)) for z in sizes) / statistics.median(sizes)  # noqa: E731
            mixed = [size_of(ln, each[id(ln)]) for ln in long_lines]
            single = [size_of(ln, weight) for ln in long_lines]
            if spread_of(mixed) < spread_of(single) - 0.02:
                fs = statistics.median(mixed)
                weight = max(set(each.values()), key=list(each.values()).count)
                for ln in lines:
                    ln["weight"] = each.get(id(ln), weight)
    for ln in lines:
        r = ink(ln["text"], ln.get("weight", weight))
        ln["baseline"] = ln["y0"] - r[1] * fs / 100   # r[1]: the ink's top, above the pen's baseline

    # Room for a longer translation: the run of flat background to either side of the ink.
    ex0, ex1 = min(ln["x0"] for ln in lines), max(ln["x1"] for ln in lines)
    ey0, ey1 = min(ln["y0"] for ln in lines), max(ln["y1"] for ln in lines)
    # Start a few pixels off the glyphs: compression rings around them.
    rows = range(ey0, ey1, 2)
    flat = lambda x: sum(max(abs(a - c) for a, c in zip(px(x, y), bg)) <= 24  # noqa: E731
                         for y in rows) >= 0.9 * len(rows)
    right = ex1 + 5
    while right < W - 2 and flat(right + 1):
        right += 1
    left = ex0 - 5
    while left > 1 and flat(left - 1):
        left -= 1
    panel = [left, right] if right - ex1 > 15 and ex0 - left > 8 else None

    align = block.get("align") or "left"
    if len(lines) > 1:
        if max(ln["x0"] for ln in lines) - ex0 <= 4:
            align = "left"
        elif max(abs((ln["x0"] + ln["x1"]) / 2 - (lines[0]["x0"] + lines[0]["x1"]) / 2) for ln in lines) <= 4:
            align = "center"
    return {"clipped": (ex0 <= rx0 + 1, ex1 >= rx1 - 1), "score": score, "parts": parts, "contrast": contrast,
            "weight": weight, "fs": round(fs, 2), "color": "#%02x%02x%02x" % color, "align": align,
            "lines": [{k: (round(v, 3 if k == "coverage" else 1) if isinstance(v, float) else v) for k, v in ln.items()}
                      for ln in lines],
            "ink": [ex0, ey0, ex1, ey1], "panel": panel,
            "cover": [max(1, ex0 - PAD), max(1, ey0 - PAD), min(W - 2, ex1 + PAD), min(BAND - 2, ey1 + PAD)]}


# --------------------------------------------------------------------------
# timing: when each block is on screen, to the frame
# --------------------------------------------------------------------------

def presence(video: Path, blocks: list[dict], fps: float) -> None:
    """One decode of the video; each block's cover area is shrunk to a 96x16
    thumbnail per frame and compared with its keyframe, strip by strip of about
    one character: the worst strip decides, so "Strategy 1" is not "Strategy 3"
    (an average over the line could not tell them apart). Writes `spans`."""
    tw, th = THUMB
    n = len(blocks)
    parts = [f"[0:v]split={n}" + "".join(f"[s{i}]" for i in range(n))] if n > 1 else []
    for i, b in enumerate(blocks):
        x0, y0, x1, y1 = b["cover"]
        src = f"[s{i}]" if n > 1 else "[0:v]"
        # Transposed, so each strip of columns is one contiguous run of bytes.
        parts.append(f"{src}crop={x1 - x0}:{y1 - y0}:{x0}:{y0},scale={tw}:{th}:flags=area,format=gray,"
                     f"transpose=1[c{i}]")
    parts.append("".join(f"[c{i}]" for i in range(n)) + (f"vstack=inputs={n}[o]" if n > 1 else "null[o]"))
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-filter_complex", ";".join(parts),
                          "-map", "[o]", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    size = tw * th
    count = len(raw) // (size * n)
    for i, b in enumerate(blocks):
        thumbs = [raw[(f * n + i) * size:(f * n + i + 1) * size] for f in range(count)]
        ref = thumbs[min(count - 1, round(b["ref"] * fps))]
        run_ = STRIP * th
        if max(ref) - min(ref) < 30:
            # A reference caught at the very start of a fade is nearly empty, and an
            # empty slide matches it for minutes: a translation over nothing. (Text: 150+.)
            print(f"  ! block {b['id']} {b['text']!r}: hardly any ink at {b['ref']:.1f} s — not timed from there")
            b["spans"] = []
            continue

        def worst(t: bytes) -> float:
            d = list(map(abs, map(operator.sub, ref, t)))
            return max(sum(d[k:k + run_]) for k in range(0, size, run_)) / run_
        dist = [worst(t) for t in thumbs]
        spans = []
        f = 0
        while f < count:
            if dist[f] >= OFF:
                f += 1
                continue
            a = f
            while f < count and dist[f] < OFF:
                f += 1
            # Follow a fade to its very first and last frames, so no faint original shows.
            # Follow a fade back to the level the area had without the text (videos
            # repeat frames mid-fade, so a flat step does not end it). A fade moves
            # up to ~10 units a frame; a cut jumps 80+, and is never crossed.
            before = max(dist[max(0, a - 15):a], default=0) - 0.5
            while a > 0 and -0.3 < dist[a - 1] - dist[a] < CUT and dist[a - 1] < before:
                a -= 1
            after = max(dist[f:f + 15], default=0) - 0.5
            while f < count and -0.3 < dist[f] - dist[f - 1] < CUT and dist[f] < after:
                f += 1
            scanned = f  # the span may end earlier; the scan never goes back over it
            core = [g for g in range(a, f) if dist[g] < ON]
            # A fade lasts at most ~0.7 s here; a longer approach is the text moving
            # into place (a title sliding in), and a translation drawn where it will stop
            # would sit beside the original still on its way. The span then starts, or
            # ends, where the text is settled.
            if core and core[0] - a > MAX_FADE * fps:
                a = core[0]
            if core and f - 1 - core[-1] > MAX_FADE * fps:
                f = core[-1] + 1
            # The first frames of a fade barely change, yet already show faint text.
            # The cover (not the translation) starts up to 0.4 s early and ends as late,
            # but only while the area is still from frame to frame — empty background,
            # where the patch leaves no trace; not a dissolve, not the presenter moving.
            step = lambda g: sum(map(abs, map(operator.sub, thumbs[g], thumbs[g - 1]))) / size  # noqa: E731
            ca, cf = a, f
            if a > 0 and step(a) < CUT:
                while ca > 1 and a - ca < 12 and step(ca - 1) < 2.0:
                    ca -= 1
            if f < count and step(f) < CUT:
                while cf < count and cf - f < 12 and step(cf) < 2.0:
                    cf += 1
            if len(core) >= 5:                       # a flicker is not a slide
                spans.append({"start": round(a / fps, 3), "end": round(f / fps, 3),
                              "cover": [round(ca / fps, 3), round(cf / fps, 3)],
                              "fade_in": round((core[0] - a) / fps, 3), "fade_out": round((f - 1 - core[-1]) / fps, 3)})
            f = max(f, scanned)
        merged = []
        for s in spans:                              # bridge one-frame dropouts
            if merged and s["start"] - merged[-1]["end"] <= 2.5 / fps:
                merged[-1]["end"], merged[-1]["fade_out"] = s["end"], s["fade_out"]
                merged[-1]["cover"][1] = s["cover"][1]
            else:
                merged.append(s)
        b["spans"] = merged


def subtract(spans: list[dict], minus: list[dict]) -> list[dict]:
    """`spans` without the times `minus` covers (covers and fades trimmed alike)."""
    out = []
    for s in spans:
        pieces = [(s["start"], s["end"])]
        for m in minus:
            pieces = [q for a, z in pieces for q in ((a, min(z, m["start"])), (max(a, m["end"]), z)) if q[1] - q[0] > 0.1]
        for a, z in pieces:
            out.append({**s, "start": a, "end": z, "cover": [max(a, s["cover"][0]) if a > s["start"] else s["cover"][0],
                                                             min(z, s["cover"][1]) if z < s["end"] else s["cover"][1]],
                        "fade_in": s["fade_in"] if a == s["start"] else 0.0,
                        "fade_out": s["fade_out"] if z == s["end"] else 0.0})
    return out


# --------------------------------------------------------------------------
# detect: the blocks, measured and timed
# --------------------------------------------------------------------------

def measure_block(video: Path, b: dict, frames: dict) -> tuple[float, dict] | None:
    """Measure a block at each sighting; return (time, measurement) of the settled one."""
    sightings = []
    for t in sorted(set(b["seen"]))[:6] if b["translate"] else b["seen"][:1]:
        frame = frame_at(frames, video, t)
        core = b.get("boxes", {}).get(t, b["box_2d"])  # the model's box for this very frame
        box = list(core)
        got = measure(frame, {"text": b["text"], "box_2d": box, "core": core, **b["hint"]})
        # The model's box is sometimes far too narrow; ink running into the edge
        # of the search area means there may be more. Widen step by step and keep
        # the attempt whose width and height best agree with the real font: a
        # clipped title is too narrow for its height, one that ran on into a
        # balloon too wide (the edge of a yellow box, a chalkboard beside it, is
        # not ink: full-span rows and columns are dropped).
        tries = [got] if got else []
        for _ in range(10):
            if not got or not any(got["clipped"]) or (got["score"] <= GOOD_FIT and not suspect(got)):
                break
            grow = (box[3] - box[1]) // 4 + 5
            before = list(box)
            if got["clipped"][0]:
                box[1] = max(0, box[1] - grow)
            if got["clipped"][1]:
                box[3] = min(1000, box[3] + grow)
            if box == before:
                break
            got = measure(frame, {"text": b["text"], "box_2d": box, "core": core, **b["hint"]})
            tries += [got] if got else []
        if tries:
            sightings.append((t, choose(tries, core)))
    if not sightings:
        return None
    # A build step can be caught mid-fade, or mid-way out: of the well-fitted
    # sightings with all their ink (the widest), the most contrasted is the settled state.
    fit = min(g["score"] for _, g in sightings)
    good = [(t, g) for t, g in sightings if g["score"] <= fit + 0.05]
    # The widest only among readings nearly as good as the best: a wider one that
    # fits worse (a title still sliding in) must not tip the block past NO_FIT.
    near = [(t, g) for t, g in good if g["score"] <= min(fit + 0.02, max(fit, BAD_FIT))]
    widest = max(g["ink"][2] - g["ink"][0] for _, g in near)
    whole = [(t, g) for t, g in near if g["ink"][2] - g["ink"][0] >= 0.98 * widest]
    return max(whole, key=lambda tg: tg[1]["contrast"])


def overrides(dd: Path) -> dict:
    """The creator's decisions, kept across a detect made again: screen-<lang>/10-overrides.json,
    {"text as shown": {"translate": true|false, "translation": "...", "weight": "light"|"regular"|"bold",
    "weights": [one per line], "exact": true?}}, matched on the text as `_norm` reads it ("exact": as written,
    case included)."""
    p = dd / "10-overrides.json"
    if not p.exists():
        return {}
    return {("=" + k if v.get("exact") else _norm(k)): v for k, v in json.loads(p.read_text()).items()}


def override_for(b: dict, ov: dict) -> dict:
    return ov.get("=" + b["text"]) or ov.get(_norm(b["text"])) or {}


def apply_overrides(blocks: list[dict], ov: dict) -> None:
    for b in blocks:
        o = override_for(b, ov)
        if not o:
            continue
        if "translate" in o and o["translate"] != b["translate"]:
            if o["translate"] and "ink" not in b:
                print(f"  ! block {b['id']} {b['text']!r}: the creator says translate, but no ink was measured")
            else:
                b["translate"] = o["translate"]
                b.pop("skip", None)
                b["override"] = True
        if o.get("weight"):
            b["weight"] = o["weight"]
        if o.get("weights"):  # one per line: a bold item over regular bullets
            b["weights"] = o["weights"]
        if o.get("translation"):
            b["translation"] = o["translation"]


def gather(reads: list[dict]) -> list[dict]:
    """The model's readings of every keyframe as blocks: the same text in nearly the same place is one block,
    seen at each of those times."""
    blocks: list[dict] = []
    for r in reads:
        for blk in r.get("blocks", []):
            box = blk.get("box_2d")
            if not blk.get("text") or not isinstance(blk["text"], str) or not box or len(box) != 4 \
                    or (box[0] + box[2]) / 2 > 1000 * BAND / H:
                continue
            for b in blocks:
                if _norm(b["text"]) == _norm(blk["text"]) and _iou(b["box_2d"], box) > 0.4:
                    b["seen"].append(r["t"])
                    b["boxes"][r["t"]] = box
                    b["translate"] = b["translate"] or bool(blk.get("translate", True))
                    break
            else:
                blocks.append({"text": blk["text"], "box_2d": box, "translate": bool(blk.get("translate", True)),
                               "hint": {"weight": blk.get("weight"), "align": blk.get("align")}, "seen": [r["t"]],
                               "boxes": {r["t"]: box}})
    for i, b in enumerate(blocks):  # one text, one decision: a single "translate" sighting wins
        b["id"] = i
        b["translate"] = any(o["translate"] for o in blocks if _norm(o["text"]) == _norm(b["text"]))
    return blocks


def detect(video: Path, dd: Path, source: str, read=read_frame) -> list[dict]:
    """Every block of text on the video's slides, measured and timed: screen-<lang>/10-slides.json. `read` reads one
    frame (the model; a test gives its own)."""
    fps = frame_rate(video)
    times = keyframes(video)
    cache_path = dd / "10-reads.json"                 # re-detecting after a fix costs no API call
    cache = {r["t"]: r for r in json.loads(cache_path.read_text())} if cache_path.exists() else {}
    todo_t = [t for t in times if t not in cache]
    print(f"[detect] {len(times)} keyframes, reading {len(todo_t)}…")

    def read_safely(t: float) -> dict | None:
        # A reply that is not valid JSON (ValueError) is asked once more, then the
        # frame is skipped for this run: not cached, so the next detect asks again.
        for attempt in range(2):
            try:
                return read(video, t, source)
            except ValueError as exc:
                print(f"  ! frame {t:.1f} s: reply not valid JSON ({str(exc).splitlines()[0][:60]})"
                      + (", asking again" if not attempt else ", skipped"))
        return None

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for k, r in enumerate(pool.map(read_safely, todo_t), 1):
            if r:
                cache[r["t"]] = r
                write(cache_path, sorted(cache.values(), key=lambda r: r["t"]))
            print(f"  part {k} of {len(todo_t)}: {todo_t[k - 1]:.1f} s read")
    reads = [cache[t] for t in times if t in cache]
    blocks = gather(reads)

    frames: dict[float, bytes] = {}
    reread_path = dd / "10-rereads.json"
    rereads = json.loads(reread_path.read_text()) if reread_path.exists() else {}
    print(f"[measure] {len(blocks)} blocks")
    for b in blocks:
        got = measure_block(video, b, frames)
        unread = False
        # A box the model got wrong shows as a poor fit; reading the frame again
        # (flash, then pro) usually gives a right one.
        for model in ([READ_MODEL, TRANSLATE_MODEL] if b["translate"] and (not got or got[1]["score"] > BAD_FIT)
                      else []):
            t = got[0] if got else b["seen"][0]
            key = f"{t}|{model}"
            if key not in rereads:  # kept, like the first reads: a re-detect costs no call
                try:
                    rereads[key] = read(video, t, source, model)
                except (RuntimeError, ValueError, OSError) as exc:  # ValueError: a reply that is not valid JSON
                    print(f"  ! block {b['id']}: re-read by {model} failed ({str(exc).splitlines()[0]})")
                    unread = True
                    continue
                write(reread_path, rereads)
            fresh = rereads[key]
            again = [k for k in fresh.get("blocks", []) if isinstance(k.get("text"), str)
                     and _norm(k["text"]) == _norm(b["text"]) and k.get("box_2d")]
            if not again:
                continue
            first = dict(b["boxes"])
            b["boxes"][t] = again[0]["box_2d"]
            retry = measure_block(video, b, frames)
            if retry and (not got or retry[1]["score"] < got[1]["score"]):
                got = retry
                print(f"  ~ block {b['id']} {b['text']!r}: re-read by {model}, fit {retry[1]['score']:.3f}")
            else:
                b["boxes"] = first
            if got and got[1]["score"] <= BAD_FIT:
                break
        if got is None:
            print(f"  ! block {b['id']} {b['text']!r}: no ink found where the model pointed — left as is")
            if b["translate"]:
                b["skip"] = "no ink found where the reading pointed"
            b["translate"] = False
        else:
            b["ref"] = got[0]
            b.update(got[1])
            if b["translate"] and got[1]["score"] > NO_FIT and unread:
                # A failed call (server overloaded) is not a verdict on the lettering:
                # not cached, so the next detect asks again.
                print(f"  ! block {b['id']} {b['text']!r}: re-read failed — left as is; detect again")
                b["translate"], b["skip"] = False, "re-read failed: detect again"
            elif b["translate"] and got[1]["score"] > NO_FIT:
                # Lettering that is not set type (chalk, a logo, handwriting) cannot
                # be matched; a wrong replacement is worse than the original.
                print(f"  ! block {b['id']} {b['text']!r}: does not match the slide font "
                      f"(fit {got[1]['score']:.2f}) — left as is")
                b["translate"], b["skip"] = False, "not set in the slide font"
    ov = overrides(dd)
    apply_overrides(blocks, ov)
    todo = [b for b in blocks if b["translate"] and "ink" in b]
    print(f"[timing] {len(blocks)} blocks ({len(todo)} to translate)")
    if todo:
        presence(video, todo, fps)
        # A reference caught mid-animation (a box still sliding in) matches no other
        # frame and the block gets no span: time it again from a later sighting.
        for _ in range(2):
            moved = []
            for b in todo:
                if any(s["start"] <= b["ref"] < s["end"] for s in b["spans"]):
                    continue
                later = sorted(t for t in set(b["seen"]) if t > b["ref"] + 1)
                if later:
                    b["ref"] = later[len(later) // 2]
                    moved.append(b)
            if not moved:
                break
            print(f"  ~ {len(moved)} block(s) timed again from a later sighting")
            presence(video, moved, fps)
        # Read only while fading in (a flower whose petals appear one by one): the
        # translation would last a second, the original the rest of the slide. If the same
        # text measures as well a few seconds on, in the same place, time it from there.
        settled = []
        for b in todo:
            shown_for = sum(s["end"] - s["start"] for s in b["spans"])
            if shown_for >= 1.5 or not b["spans"]:
                continue
            box = b.get("boxes", {}).get(b["ref"], b["box_2d"])
            for t in (b["spans"][-1]["end"] + k for k in (1.0, 3.0, 6.0)):
                frame = frame_at(frames, video, t)
                if len(frame) < W * BAND * 3:  # past the end
                    break
                got = measure(frame, {"text": b["text"], "box_2d": box, "core": box, **b["hint"]})
                if got and got["score"] <= max(b["score"], BAD_FIT) + 0.05 \
                        and max(abs(p - q) for p, q in zip(got["ink"], b["ink"])) <= 6:
                    b["ref"] = round(t, 2)
                    settled.append(b)
                    break
        if settled:
            print(f"  ~ {len(settled)} block(s) seen only while fading in: timed again once settled")
            presence(video, settled, fps)
        # A slide that comes back later can sit a pixel or two off; its frames do not
        # match the first appearance. Each sighting no span covers is measured and
        # timed as an appearance of its own.
        group = todo
        for _ in range(4):
            extra = []
            for b in group:
                # A sighting just before or after a span is the same appearance fading.
                missed = [t for t in b["seen"] if not any(s["start"] - 1 <= t < s["end"] + 1 for s in b["spans"])]
                if not missed:
                    continue
                b["seen"] = [t for t in b["seen"] if t not in missed]
                nb = {"text": b["text"], "translate": True, "hint": b["hint"], "box_2d": b["box_2d"],
                      "boxes": b["boxes"], "seen": missed,
                      "id": max(o["id"] for o in blocks + extra) + 1}
                got = measure_block(video, nb, frames)
                # (not when cut off by the frame edge: sliding out, it has no anchor)
                if got and got[1]["score"] > BAD_FIT and b["score"] <= BAD_FIT and b.get("lines") \
                        and 2 < got[1]["ink"][0] and got[1]["ink"][2] < W - 3 \
                        and len(got[1]["lines"]) == len(b["lines"]) \
                        and abs((got[1]["ink"][3] - got[1]["ink"][1]) - (b["ink"][3] - b["ink"][1])) \
                        <= 0.1 * (b["ink"][3] - b["ink"][1]):
                    # Measured badly here (a box drawn at half width), well the first
                    # time: the first measurement, moved to where this one starts.
                    dx, dy = got[1]["ink"][0] - b["ink"][0], got[1]["ink"][1] - b["ink"][1]
                    got[1].update({
                        "lines": [{**ln, "x0": ln["x0"] + dx, "x1": ln["x1"] + dx, "y0": ln["y0"] + dy,
                                   "y1": ln["y1"] + dy, "baseline": ln["baseline"] + dy} for ln in b["lines"]],
                        "ink": [b["ink"][0] + dx, b["ink"][1] + dy, b["ink"][2] + dx, b["ink"][3] + dy],
                        "cover": [b["cover"][0] + dx, b["cover"][1] + dy, b["cover"][2] + dx, b["cover"][3] + dy],
                        "panel": None, "fs": b["fs"], "weight": b["weight"], "align": b["align"],
                        "score": b["score"]})
                if got and got[1]["score"] <= NO_FIT:
                    nb["ref"] = got[0]
                    nb.update(got[1])
                    extra.append(nb)
                    print(f"  + block {nb['id']} {b['text']!r}: seen again at {got[0]:.1f} s, off its first place")
            if not extra:
                break
            presence(video, extra, fps)
            # An appearance that does not even match its own frame (mid-animation)
            # is not kept, and not chased again.
            extra = [nb for nb in extra if any(s["start"] <= nb["ref"] < s["end"] for s in nb["spans"])]
            blocks += extra
            todo += extra
            group = extra
    dedupe(todo)
    twins(todo)
    old = {}
    if (dd / "10-slides.json").exists():  # keep reviewed translations across a re-detect
        # Keyed on the exact text: "Transfer Motivation" and "TRANSFER MOTIVATION" are two blocks.
        old = {b["text"]: b.get("translation") for b in json.loads((dd / "10-slides.json").read_text())["blocks"]}
    for b in blocks:
        for k in ("box_2d", "boxes", "hint", "contrast", "clipped"):
            b.pop(k, None)
        if old.get(b["text"]):
            b["translation"] = old[b["text"]]
    apply_overrides(blocks, ov)  # the appearances found since, and the translations it fixes
    for b in blocks:
        where = ", ".join(f"{s['start']:.2f}-{s['end']:.2f}" for s in b.get("spans", []))
        print(f"  {b['id']:>2} {'  ' if b['translate'] else 'KEEP'} {b['text']!r:60.60} {b.get('weight', ''):7} "
              f"fs {b.get('fs', 0):5.1f} fit {b.get('score', 0):.3f}  {where}")
    return blocks


def dedupe(todo: list[dict]) -> None:
    """Two readings of the same pixels at the same moments. The same text (a variant OCR, a box that caught half
    a title): keep the measurement that fits best. A block that is part of another is never what replaces it."""
    for b in sorted(todo, key=lambda b: -b["score"]):
        for o in todo:
            if o is b or not o["translate"] or not b["translate"]:
                continue
            ix = max(0, min(b["ink"][2], o["ink"][2]) - max(b["ink"][0], o["ink"][0]))
            iy = max(0, min(b["ink"][3], o["ink"][3]) - max(b["ink"][1], o["ink"][1]))
            area = lambda k: (k["ink"][2] - k["ink"][0]) * (k["ink"][3] - k["ink"][1])  # noqa: E731
            together = any(min(x["end"], y["end"]) > max(x["start"], y["start"])
                           for x in b["spans"] for y in o["spans"])
            mine, theirs = _norm(b["text"]), _norm(o["text"])
            # Two readings of one text that overlap at all, at the same moments, cannot
            # both be right (one was measured a little off); different texts must
            # share most of their ink to be the same block.
            if not together or ix * iy == 0 or (mine != theirs and ix * iy < 0.5 * min(area(b), area(o))):
                continue
            # A block that is part of another (a list building up, one item of a
            # list read whole): it stands only for the moments the whole is not shown.
            if mine != theirs and mine in theirs:
                b["spans"] = subtract(b["spans"], o["spans"])
                print(f"  < block {b['id']} {b['text']!r}: only while block {o['id']} is not on screen")
                if not b["spans"]:
                    b["translate"], b["duplicate_of"] = False, o["id"]
                    break
            elif o["score"] <= b["score"] and (mine == theirs or theirs not in mine):
                # Only the moments the better reading covers: the rest are still this block's.
                b["spans"] = subtract(b["spans"], o["spans"])
                if not b["spans"]:
                    print(f"  = block {b['id']} {b['text']!r} is block {o['id']} again — dropped")
                    b["translate"], b["duplicate_of"] = False, o["id"]
                    break


def twins(todo: list[dict]) -> None:
    """The same text elsewhere in the video, measured better: a box the model drew at half width gives half the
    size. Take the good measurement, moved to where this one starts (a title that comes back a few pixels off)."""
    for b in todo:
        found = [o for o in todo if o is not b and _norm(o["text"]) == _norm(b["text"]) and o["score"] < b["score"] - 0.05
                 and o.get("lines") and len(o["lines"]) == len(b.get("lines", []))]
        if not found:
            continue
        o = min(found, key=lambda o: o["score"])
        ow, bw = o["ink"][2] - o["ink"][0], b["ink"][2] - b["ink"][0]
        oh, bh = o["ink"][3] - o["ink"][1], b["ink"][3] - b["ink"][1]
        # Only a width gone wrong: the same text at another size (the big title
        # and the corner title) has another height too.
        if abs(ow - bw) < 0.1 * ow or abs(oh - bh) > 0.1 * oh:
            continue
        dx, dy = b["ink"][0] - o["ink"][0], b["ink"][1] - o["ink"][1]
        shift = lambda box: [box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy]  # noqa: E731
        b["lines"] = [{**ln, "x0": ln["x0"] + dx, "x1": ln["x1"] + dx, "y0": ln["y0"] + dy, "y1": ln["y1"] + dy,
                       "baseline": ln["baseline"] + dy} for ln in o["lines"]]
        b["ink"], b["cover"] = shift(o["ink"]), shift(o["cover"])
        b["panel"] = [o["panel"][0] + dx, o["panel"][1] + dx] if o.get("panel") else None
        b["fs"], b["weight"], b["score"] = o["fs"], o["weight"], o["score"]
        print(f"  ~ block {b['id']} {b['text']!r}: measured as block {o['id']} (fs {o['fs']:.1f}), moved {dx:+d},{dy:+d}")


# --------------------------------------------------------------------------
# translate
# --------------------------------------------------------------------------

TRANSLATE_PROMPT = """\
These are the {source} text blocks shown on the slides of a video, "{title}",
which is being made in {target}. Translate each into {target} for the same slide.

- Use the vocabulary of the {target} narration below, which viewers hear at the
  same time: the same term for the same idea, always.{no_narration}
- {casing}
- Keep the register of a slide: short, no added words. Titles stay titles.
- Keep the line structure: the same number of lines, separated by "\\n".
  "max_chars" gives the most characters each line can hold on the slide: stay
  within it, choosing the shorter of two faithful wordings. Keep it correct
  {target}{articles}.
- Mirror the casing: an all-capitals line stays all capitals.{quotes}

- Text already translated on this video's slides is listed below: the same
  {source} (a line, a term) gets the same {target} here.

Already on the slides:
{done}

Narration:
{narration}

Blocks:
{blocks}

Answer with JSON only: [{{"id": 0, "translation": "..."}}, ...]."""

SHORTEN_PROMPT = """\
These {target} slide texts are too long for the room on the slide. Shorten each
so every line stays within its "max_chars", keeping the meaning, the line
structure ("\\n" between lines) and the casing. Prefer a noun to a clause and a
shorter synonym, but keep it correct {target}.

{blocks}

Answer with JSON only: [{{"id": 0, "translation": "..."}}, ...]."""

# What each target language's slides follow (French: the earlier tool's rules, measured on 35 videos).
HOUSE = {
    "fr": {"casing": "Follow French capitalisation: a title that is not in capitals takes sentence case "
                     "(« Motivation au transfert », not « Motivation au Transfert »).",
           "articles": " (articles stay: « Rediriger l'attention », not « Rediriger attention »)",
           "quotes": "\n- Quotes become French quotes « … » with the usual spaces."},
    "en": {"casing": "Follow English capitalisation: a title keeps the case style of the original (title case or "
                     "sentence case).", "articles": "", "quotes": ""},
}


def ask(prompt: str) -> dict:
    resp = generate(TRANSLATE_MODEL, [{"text": prompt}], {"responseMimeType": "application/json", "temperature": 0.2})
    got = parse_reply(gemini.first_text(resp))
    items = got.get("blocks", []) if isinstance(got, dict) else got
    return {o["id"]: o["translation"] for o in items if isinstance(o, dict) and isinstance(o.get("translation"), str)}


def translate_blocks(todo: list[dict], data: dict, pair: tuple[str, str], title: str, narration: list[str]) -> dict:
    """{id: translation} for `todo`, with a second, shortening request for a translation that would still have to
    shrink to fit."""
    house = HOUSE.get(pair[1], HOUSE["en"])
    out = ask(TRANSLATE_PROMPT.format(
        source=language(pair[0]), target=language(pair[1]), title=title, **house,
        no_narration="" if narration else " (No narration in that language yet: the video's own words are below.)",
        narration="\n".join(narration) or "(none)",
        done="\n".join(f"{b['text']!r} → {b['translation']!r}" for b in data["blocks"]
                       if b.get("translation") and b not in todo) or "(none)",
        blocks=json.dumps([{"id": b["id"], "text": b["text"], "max_chars": budgets(b)} for b in todo],
                          ensure_ascii=False, indent=1)))
    # Measured, not trusted: a translation that would still have to shrink goes back once.
    tight = [b for b in todo if b["id"] in out and scale_for(b, out[b["id"]]) < SHORTEN_BELOW]
    if tight:
        shorter = ask(SHORTEN_PROMPT.format(target=language(pair[1]), blocks=json.dumps(
            [{"id": b["id"], "translation": out[b["id"]], "max_chars": budgets(b)} for b in tight],
            ensure_ascii=False, indent=1)))
        for b in tight:
            if b["id"] in shorter and scale_for(b, shorter[b["id"]]) > scale_for(b, out[b["id"]]):
                out[b["id"]] = shorter[b["id"]]
    return out


def tidy(text: str) -> str:
    """No line ends on an elided word (« D' » / « OPPORTUNITÉS »): it moves down."""
    lines = text.split("\n")
    for i in range(len(lines) - 1):
        m = re.search(r"(?:^|\s)(\S+['’])$", lines[i])
        if m:
            lines[i] = lines[i][:m.start(1)].rstrip()
            lines[i + 1] = m.group(1) + lines[i + 1].lstrip()
    return "\n".join(lines)


def same_steps(data: dict) -> None:
    """A list that builds up is several blocks, translated separately: each step
    keeps the translation of the step before it (« Petits pas » must not turn into
    « Baby steps » when a third line comes in). The earliest on screen wins."""
    when = lambda b: min((s["start"] for s in b.get("spans", [])), default=1e9)  # noqa: E731
    done = sorted((b for b in data["blocks"] if b.get("translation") and b.get("translate")), key=when)
    for i, b in enumerate(done):
        src, out = b["text"].split("\n"), b["translation"].split("\n")
        if len(src) != len(out):
            continue
        for o in done[i + 1:]:
            osrc, oout = o["text"].split("\n"), o["translation"].split("\n")
            k = len(src)
            if len(osrc) > k and len(oout) == len(osrc) and [_norm(x) for x in osrc[:k]] == [_norm(x) for x in src]:
                if oout[:k] != out:
                    print(f"  = block {o['id']}: first lines as in block {b['id']} ({' / '.join(out)})")
                    o["translation"] = "\n".join(out + oout[k:])


def finish(data: dict) -> None:
    """The fixes that need no model: line breaks, list steps."""
    same_steps(data)
    for b in data["blocks"]:
        if b.get("translation"):
            b["translation"] = tidy(b["translation"])


def narration(d: Path, lang: str, lines: list[dict]) -> list[str]:
    """What the viewer hears in `lang`: the dub's script when there is one, else the video's own words."""
    script = dub_folder(d, lang) / "02-script.json"
    if script.exists():
        return [s["dub"] for s in json.loads(script.read_text()) if s.get("dub") and not s.get("keep")]
    return [x["heard"] for x in lines if not x["keep"]]


def translate(dd: Path, pair: tuple[str, str], title: str, heard: list[str], redo: bool = False) -> None:
    data = load(dd / "10-slides.json")
    if redo:
        for b in data["blocks"]:
            b.pop("translation", None)
    apply_overrides(data["blocks"], overrides(dd))
    todo = [b for b in data["blocks"] if b["translate"] and b.get("lines") and not b.get("translation")]
    if not todo:
        finish(data)
        write(dd / "10-slides.json", data)
        print("[translate] nothing else to translate")
        return
    print(f"[translate] {len(todo)} blocks, {language(pair[0])} → {language(pair[1])}")
    try:
        out = translate_blocks(todo, data, pair, title, heard)
    except (RuntimeError, OSError, ValueError, gemini.DailyQuota) as exc:
        print(f"  ! translation failed ({str(exc).splitlines()[0]}); {len(todo)} blocks still without a translation")
        out = {}
    for b in todo:
        if b["id"] in out:
            b["translation"] = out[b["id"]]
            same = " (the same: left as is)" if b["translation"].strip() == b["text"].strip() else ""
            print(f"  {b['id']:>2} {b['text']!r}\n     {b['translation']!r}{same}")
    finish(data)
    save(dd / "10-slides.json", data)


# --------------------------------------------------------------------------
# layout: where each translated line goes
# --------------------------------------------------------------------------

def room(b: dict) -> float:
    """Widest a translated line may run, in pixels."""
    ex0, _, ex1, _ = b["ink"]
    # Room to grow: inside a flat panel keep its margins, never more than a third
    # wider than the original (beyond that it meets the next label), never past
    # the frame edge on the side the text grows towards. No panel (a bug over
    # video): stay close to the original width.
    w, cx = ex1 - ex0, (ex0 + ex1) / 2
    if b.get("panel"):
        p0, p1 = b["panel"]
        if b["align"] == "left":
            panel_room = p1 - (ex0 - p0) - ex0
        elif b["align"] == "right":
            panel_room = ex1 - (p0 + (p1 - ex1))
        else:
            panel_room = (p1 - p0) - 2 * min(ex0 - p0, p1 - ex1)
        limit = min(max(panel_room, w * 1.06), w * 1.35)
    else:
        limit = w * 1.06
    edge = 16
    return min(limit, {"left": W - edge - ex0, "right": ex1 - edge}.get(b["align"], 2 * min(cx - edge, W - edge - cx)))


def weight_of(b: dict, i: int) -> str:
    """Line i's weight: the creator's (weights), else its own measured one, else the block's."""
    if i < len(b.get("weights") or []):
        return b["weights"][i]
    lines = b.get("lines") or []
    return lines[min(i, len(lines) - 1)].get("weight", b["weight"]) if lines else b["weight"]


def scale_for(b: dict, text: str) -> float:
    """Share of the original size the translation needs to fit its room (1.0 when it fits).
    An indented line (a sub-item, drawn where its original line starts) has the
    room less its indent."""
    lines = [t.strip() for t in text.split("\n")]
    src = b.get("lines") or []
    indented = b.get("align", "left") == "left" and len(lines) == len(src)
    scale = 1.0
    for i, t in enumerate(lines):
        if not t:
            continue
        r = ink(t, weight_of(b, i))
        width = (r[2] - r[0]) * b["fs"] / 100
        indent = max(0, src[i]["x0"] - b["ink"][0]) if indented else 0
        scale = min(scale, max(1.0, room(b) - indent) / width)
    return scale


def budgets(b: dict) -> list[int]:
    """Characters each line can carry at full size, from the original line's own density."""
    r = room(b)
    return [max(len(ln["text"]), int(len(ln["text"]) * r / max(1, ln["x1"] - ln["x0"]))) for ln in b["lines"]]


def layout(b: dict) -> list[dict]:
    """Where each translated line goes: same weight, colour and baselines as the original,
    the same size unless it has to shrink to fit the room the slide gives it."""
    lines = [t.strip() for t in b["translation"].split("\n")]  # indentation comes from the original line
    src = b["lines"]
    fs = b["fs"]
    ex0, _, ex1, _ = b["ink"]
    scale = max(scale_for(b, b["translation"]), FLOOR_SCALE)  # smaller still, rather than off the slide
    size = fs * scale
    pitch = (src[-1]["baseline"] - src[0]["baseline"]) / (len(src) - 1) if len(src) > 1 else fs * 1.17
    out = []
    for i, text in enumerate(lines):
        ref = src[min(i, len(src) - 1)]
        baseline = ref["baseline"] + max(0, i - len(src) + 1) * pitch
        if len(lines) < len(src):  # fewer lines: keep the block's vertical centre
            baseline += (len(src) - len(lines)) * pitch / 2
        lw = weight_of(b, i)
        r = ink(text, lw) if text else (0, 0, 0, 0, 0)
        w = (r[2] - r[0]) * size / 100
        if b["align"] == "center":
            cx = (ref["x0"] + ref["x1"]) / 2 if len(src) > 1 else (ex0 + ex1) / 2
            left = cx - w / 2
        elif b["align"] == "right":
            left = ex1 - w
        else:
            # Each line where its original line starts: sub-items stay indented.
            left = ref["x0"] if len(lines) == len(src) else ex0
        out.append({"text": text, "x": left - r[0] * size / 100, "baseline": baseline, "fs": size, "weight": lw})
    return out


# --------------------------------------------------------------------------
# covers: the original hidden, delogo's way, as a still patch
# --------------------------------------------------------------------------

def clear_of_neighbours(b: dict, every: list[dict]) -> list[int]:
    """The block's cover, its edges pulled back to stay 2 px clear of any other
    block's ink on screen at the same time (the URL under a corner title, kept
    as it is): a patch rebuilt from its border smears whatever ink the border touches."""
    x0, y0, x1, y1 = b["cover"]
    ex0, ey0, ex1, ey1 = b["ink"]

    def together(o):
        if o.get("spans"):
            return any(min(s["end"], t["end"]) > max(s["start"], t["start"]) for s in b["spans"] for t in o["spans"])
        return any(s["start"] <= t < s["end"] for s in b["spans"] for t in o.get("seen", []))
    for o in every:
        if o is b or not o.get("ink") or not together(o):
            continue
        ox0, oy0, ox1, oy1 = o["ink"]
        if ox1 <= x0 or ox0 >= x1 or oy1 <= y0 or oy0 >= y1:
            continue  # does not reach into the cover
        if oy0 >= ey1:
            y1 = min(y1, oy0 - 2)
        elif oy1 <= ey0:
            y0 = max(y0, oy1 + 2)
        elif ox0 >= ex1:
            x1 = min(x1, ox0 - 2)
        elif ox1 <= ex0:
            x0 = max(x0, ox1 + 2)
    return [x0, y0, max(x1, x0 + 2), max(y1, y0 + 2)]


def clean_border(frame: bytes, b: dict, cover: list[int]) -> list[int]:
    """Each edge of the cover moved, if need be, onto a line of even colour between
    it and the ink: a patch drawn from its border, a border lying on wood grain or a
    box edge, streaks the whole patch. Over a photo no line is even, and the edge stays."""
    lum_at = lambda x, y: lum(frame[(y * W + x) * 3:(y * W + x) * 3 + 3])  # noqa: E731
    even = lambda vals: len(vals) > 1 and statistics.pstdev(vals) < 12  # noqa: E731
    x0, y0, x1, y1 = cover
    ex0, ey0, ex1, ey1 = b["ink"]
    row = lambda y: [lum_at(x, y) for x in range(x0, x1, 2)]  # noqa: E731
    col = lambda x: [lum_at(x, y) for y in range(y0, min(y1, BAND - 1), 2)]  # noqa: E731
    y0 = next((y for y in range(y0, ey0 - 1) if even(row(y - 1))), y0)
    y1 = next((y for y in range(y1, ey1 + 1, -1) if y < BAND - 1 and even(row(y))), y1)
    x0 = next((x for x in range(x0, ex0 - 1) if even(col(x - 1))), x0)
    x1 = next((x for x in range(x1, ex1 + 1, -1) if even(col(x))), x1)
    return [x0, y0, x1, y1]


def rebuild(frame: bytes, cover: list[int]) -> bytes:
    """The cover's area rebuilt from the pixels just outside it, as delogo does: each pixel the blend of the row's
    and the column's linear interpolation between their two border pixels, each weighted by how near its nearer
    border is. Raw RGB, the area's size."""
    x0, y0, x1, y1 = cover
    w, h = x1 - x0, y1 - y0
    px = lambda x, y: frame[(y * W + x) * 3:(y * W + x) * 3 + 3]  # noqa: E731

    def edge(points):  # each border pixel: the mean of it and the two beyond it, against noise
        out = []
        for pts in points:
            q = [px(x, y) for x, y in pts]
            out.append(tuple(sum(p[c] for p in q) / len(q) for c in range(3)))
        return out
    top = edge([[(x, max(0, y0 - 1 - k)) for k in range(3)] for x in range(x0, x1)])
    bottom = edge([[(x, min(H - 1, y1 + k)) for k in range(3)] for x in range(x0, x1)])
    left = edge([[(max(0, x0 - 1 - k), y) for k in range(3)] for y in range(y0, y1)])
    right = edge([[(min(W - 1, x1 + k), y) for k in range(3)] for y in range(y0, y1)])
    out = bytearray(w * h * 3)
    for j in range(h):
        dy0, dy1 = j + 1, h - j
        wv = 1 / min(dy0, dy1)
        for i in range(w):
            dx0, dx1 = i + 1, w - i
            wh = 1 / min(dx0, dx1)
            k = (j * w + i) * 3
            for c in range(3):
                hor = (left[j][c] * dx1 + right[j][c] * dx0) / (dx0 + dx1)
                ver = (top[i][c] * dy1 + bottom[i][c] * dy0) / (dy0 + dy1)
                out[k + c] = min(255, max(0, round((hor * wh + ver * wv) / (wh + wv))))
    return bytes(out)


def ppm(cover: list[int], raw: bytes) -> bytes:
    return f"P6\n{cover[2] - cover[0]} {cover[3] - cover[1]}\n255\n".encode() + raw


def alike(a: bytes, b: bytes) -> bool:
    """Two rebuilt areas the eye can't tell apart (a mean difference under 2.5 levels)."""
    return sum(map(abs, map(operator.sub, a, b))) / max(1, len(a)) < 2.5


def run_of(video: Path, first: int, n: int, fps: float) -> list[bytes]:
    """n frames from frame number `first`, whole, in one decode."""
    if n <= 0:
        return []
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, (first - 0.25) / fps):.4f}", "-i", str(video),
                          "-frames:v", str(n), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    size = W * H * 3
    return [raw[i * size:(i + 1) * size] for i in range(len(raw) // size)]


def sequence(video: Path, s: dict, cover: list[int], settled: bytes, fps: float) -> list[tuple[bytes, int]]:
    """An appearance's cover as pictures and how many frames each holds, from the cover's first frame to its last.
    While the text is settled, one picture: the area rebuilt under it. Over the text's fades, and the still frames
    the cover takes before and after them, each frame's own area rebuilt from that frame's border, as delogo does
    every frame: what is behind the text (a panel, the whole picture in a dissolve) may be fading too."""
    f = lambda t: round(t * fps)  # noqa: E731
    c0, a, z, c1 = f(s["cover"][0]), f(s["start"]), f(s["end"]), f(s["cover"][1])
    n_in, n_out = min(f(s["fade_in"]), z - a), min(f(s["fade_out"]), max(0, z - a - f(s["fade_in"])))
    out: list[tuple[bytes, int]] = []

    def add(img: bytes, frames: int):
        if frames <= 0:
            return
        if img is not settled and alike(img, settled):
            img = settled
        if out and out[-1][0] is img:
            out[-1] = (img, out[-1][1] + frames)
        else:
            out.append((img, frames))
    if c0 < a:
        add(rebuild(run_of(video, c0, 1, fps)[0], cover), a - c0)   # still: one frame says it
    for frame in run_of(video, a, n_in, fps):
        add(rebuild(frame, cover), 1)
    add(settled, (z - n_out) - (a + n_in))
    for frame in run_of(video, z - n_out, n_out, fps):
        add(rebuild(frame, cover), 1)
    if c1 > z:
        add(rebuild(run_of(video, c1 - 1, 1, fps)[0], cover), c1 - z)
    return out


def ring_of(frame: bytes, cover: list[int]) -> list[int]:
    """The luma of the pixels just outside a cover, every other one."""
    x0, y0, x1, y1 = cover
    at = lambda x, y: lum(frame[(y * W + x) * 3:(y * W + x) * 3 + 3])  # noqa: E731
    return ([at(x, max(0, y0 - 2)) for x in range(x0, x1, 2)] + [at(x, min(H - 1, y1 + 1)) for x in range(x0, x1, 2)]
            + [at(max(0, x0 - 2), y) for y in range(y0, y1, 2)] + [at(min(W - 1, x1 + 1), y) for y in range(y0, y1, 2)])


def moves(frames: list[bytes], cover: list[int]) -> float:
    """How much a cover's surroundings change across frames of one appearance (mean luma difference): 0 on a still
    slide; the presenter moving behind a title, a playing video, much more."""
    rings = [ring_of(f, cover) for f in frames]
    return max((sum(abs(a - c) for a, c in zip(rings[0], r)) / max(1, len(r)) for r in rings[1:]), default=0.0)


# --------------------------------------------------------------------------
# render
# --------------------------------------------------------------------------

def ts_alpha(s: dict) -> str:
    """drawtext's alpha over a span: in over fade_in, out over fade_out (the original's own fades)."""
    a, b, fi, fo = s["start"], s["end"], s["fade_in"], s["fade_out"]
    rise = f"min(1,(t-{a:.3f})/{fi:.3f})" if fi > 0.01 else "1"
    fall = f"min(1,({b:.3f}-t)/{fo:.3f})" if fo > 0.01 else "1"
    return f"max(0,min({rise},{fall}))"


def plan(video: Path, dd: Path, data: dict, fps: float) -> tuple[list[dict], list[dict], list[str]]:
    """The covers (each appearance's patch, its place and times) and the text lines to draw, and the blocks left as
    they are with why: the blocks whose surroundings move."""
    blocks = [b for b in data["blocks"] if b["translate"] and b.get("translation") and b.get("spans")
              and b["translation"].strip() != b["text"].strip()]  # nothing to replace
    frames: dict[float, bytes] = {}
    fetch = lambda t: frame_at(frames, video, t, H)  # noqa: E731
    covers, texts, notes = [], [], []
    for b in blocks:
        if b.get("skip") == "over a moving picture":
            b.pop("skip")
        cover = clean_border(fetch(b["ref"]), b, clear_of_neighbours(b, data["blocks"]))
        x0, y0, x1, y1 = cover
        cover = [max(2, x0), max(2, y0), min(W - 3, x1), min(BAND - 2, y1)]  # a border to draw from, inside the frame
        appearances = []
        for s in b["spans"]:
            # Looked at once the text has settled: what is behind it may fade in with it (a panel).
            a, z = s["start"] + s["fade_in"], s["end"] - s["fade_out"]
            times = [min(a + 0.05, z), (a + z) / 2, max(a, z - 0.1)] if z > a else [(s["start"] + s["end"]) / 2] * 3
            looks = [fetch(t) for t in times]
            if moves(looks, cover) > MOVING:
                break
            appearances.append((s, looks[1]))
        else:
            for s, frame in appearances:
                covers.append({"block": b["id"], "cover": cover, "from": s["cover"][0], "to": s["cover"][1],
                               "frames": sequence(video, s, cover, rebuild(frame, cover), fps)})
            r, g, bl = (int(b["color"][i:i + 2], 16) for i in (1, 3, 5))
            colour = f"0x{r:02x}{g:02x}{bl:02x}"
            if (scale := scale_for(b, b["translation"])) < MIN_SCALE:
                notes.append(f"block {b['id']}: its translation is drawn at {max(scale, FLOOR_SCALE):.0%} of the "
                             f"original size to fit: a shorter one would read better")
            for ln in layout(b):
                if ln["text"]:
                    for s in b["spans"]:
                        texts.append({**ln, "colour": colour, "span": s})
            continue
        b["skip"] = "over a moving picture"
        notes.append(f"block {b['id']} {b['text']!r}: its surroundings move while it is shown — left as it is")
    return covers, texts, notes


def graph(covers: list[dict], texts: list[dict], fps: float, first_input: int = 1) -> str:
    """The filter graph: each patch laid over its area for the frames its block is on screen, then each line drawn
    over its span, its fades the original's. Frames run [from, to): the cover's last frame is the one before `to`."""
    chain, last = [], "[0:v]"
    for k, c in enumerate(covers):
        x0, y0 = c["cover"][0], c["cover"][1]
        out = f"[c{k}]"
        chain.append(f"{last}[{first_input + k}:v]overlay=x={x0}:y={y0}:eof_action=pass"
                     f":enable='between(t,{c['from'] - 0.001:.3f},{c['to'] - 1 / fps + 0.001:.3f})'{out}")
        last = out
    draws = [drawn(t["text"], t["weight"], t["x"], t["baseline"], t["fs"], t["colour"],
                   # Half a frame early: the line must be on the first frame of its span and off after its last.
                   enable=f"between(t,{t['span']['start'] - 0.5 / fps:.3f},{t['span']['end'] - 0.5 / fps:.3f})",
                   alpha=ts_alpha(t["span"]))
             for t in texts]
    chain.append(f"{last}{','.join(draws) or 'null'}[v]")
    return ";\n".join(chain)


def write_graph(video: Path, dd: Path, data: dict) -> tuple[list[tuple[Path, float]], list[str], int]:
    """The covers (each appearance a short list of pictures, played by ffmpeg's concat demuxer from the moment
    its cover starts) and 10-filter.txt; the covers' lists and their start times (the graph's inputs 1…), the
    notes, and how many blocks."""
    fps = data["fps"]
    covers, texts, notes = plan(video, dd, data, fps)
    pd = dd / "patches"
    if pd.exists():
        shutil.rmtree(pd)
    pd.mkdir()
    clips = []
    for k, c in enumerate(covers):
        names, lines = {}, ["ffconcat version 1.0"]
        for img, frames in c["frames"]:
            if id(img) not in names:
                names[id(img)] = f"{k:03d}-{len(names):02d}.ppm"
                (pd / names[id(img)]).write_bytes(ppm(c["cover"], img))
            lines += [f"file {names[id(img)]}", f"duration {frames / fps:.6f}"]
        lines.append(f"file {names[id(c['frames'][-1][0])]}")  # the concat demuxer holds the last only when repeated
        clip = pd / f"{k:03d}-block-{c['block']}.ffconcat"
        clip.write_text("\n".join(lines) + "\n")
        clips.append((clip, c["from"]))
    (dd / "10-filter.txt").write_text(graph(covers, texts, fps))
    return clips, notes, len({c["block"] for c in covers})


def inputs(video: Path, clips: list[tuple[Path, float]], seek: float = 0.0) -> list[str]:
    """The final (seeked with its own clock kept, so the graph's times stay the video's) and the covers, each
    starting when its cover does."""
    pre = ["-ss", f"{seek:.3f}", "-copyts"] if seek else []
    return [*pre, "-i", str(video)] + [x for clip, at in clips
                                       for x in ("-itsoffset", f"{at:.6f}", "-f", "concat", "-i", str(clip))]


# --------------------------------------------------------------------------
# the stages, on a project
# --------------------------------------------------------------------------

def setup(d: Path, lang: str, band: int = 0) -> tuple[Path, Path, dict]:
    """The project's final, its screen-<lang>/ and its source record, the picture and font set for them."""
    _, _, final = check_final(d)
    dd = folder(d, lang)
    dd.mkdir(exist_ok=True)
    src = dd / "00-source.json"
    if src.exists():
        source = json.loads(src.read_text())
    else:
        w, h = frame_size(final)
        source = {"final": final_print(final), "width": w, "height": h, "band": band or h, "fps": frame_rate(final),
                  "duration": round(publish_length(final), 3), "lang": lang}
        save(src, source)
    use_picture(source["width"], source["height"], source["band"])
    use_font(fonts(d.parent))
    return final, dd, source


def stale(d: Path, lang: str) -> str | None:
    """Why the screen text in screen-<lang>/ is not of the final as it stands, or None."""
    src = folder(d, lang) / "00-source.json"
    final = d / f"{d.name}.mp4"
    if not src.exists():
        return None
    if not final.exists():
        return "the final it was made from is gone"
    if json.loads(src.read_text())["final"] != final_print(final):
        return "the final has been rendered again since"
    return None


def source_pair(d: Path, lang: str) -> tuple[tuple[str, str], list[dict]]:
    """(the video's language, lang), and what the viewer hears, line by line."""
    edit = load(d / "04-edit.json")
    lines = lines_of(publish.segments(d), publish.timeline(edit))
    pair = (source_language(lines), lang)
    if lang not in LANGUAGES:
        raise SystemExit(f"No screen text into {lang!r} yet: one of {', '.join(LANGUAGES)}.")
    if pair[0] == lang:
        raise SystemExit(f"The video is in {language(lang)} already.")
    if pair[0] not in LANGUAGES:
        raise SystemExit(f"The video is in {pair[0]!r}: screen text goes between "
                         f"{' and '.join(map(language, LANGUAGES))} for now.")
    return pair, lines


def title_of(d: Path) -> str:
    meta = d / "metadata.json"
    if meta.exists():
        try:
            return json.loads(meta.read_text()).get("title") or d.name
        except ValueError:
            pass
    return d.name


def screen(slug: str, lang: str = "", again: bool = False, band: int = 0) -> None:
    """Detect, measure, time and translate: up to the review stop."""
    from .dub import chosen
    lang = lang or chosen("dub_lang", "fr")
    d = WORK / slug
    if again and folder(d, lang).exists():
        # The creator's decisions stay; the readings too while the final is the same (they cost calls, and they
        # read these very frames); the measurements, translations and patches go.
        keep = {"10-overrides.json"} | (set() if stale(d, lang) else {"10-reads.json", "10-rereads.json"})
        for p in folder(d, lang).iterdir():
            if p.name not in keep:
                shutil.rmtree(p) if p.is_dir() else p.unlink()
        print(f"[screen] started again: screen-{lang}/ cleared, the creator's decisions kept")
    if why := stale(d, lang):
        raise SystemExit(f"This screen text was made from another final ({why}): start it again (--again).")
    pair, lines = source_pair(d, lang)
    final, dd, source = setup(d, lang, band)
    if not (dd / "10-slides.json").exists():
        blocks = detect(final, dd, pair[0])
        save(dd / "10-slides.json", {"fps": source["fps"], "blocks": blocks})
    translate(dd, pair, title_of(d), narration(d, lang, lines))
    data = load(dd / "10-slides.json")
    todo = [b for b in data["blocks"] if b["translate"]]
    print(f"[review] {len(todo)} blocks to translate, {len(data['blocks']) - len(todo)} left as they are: "
          f"screen-{lang}/10-slides.json, then screen-render")


def render(slug: str, lang: str = "", stills: bool = False, until: float = 0.0) -> None:
    """The final with its slides in `lang`: <slug>.<lang>.screen.mp4, with the dub's sound when the dub in `lang` is
    voiced and of this final; or, with stills, one picture a block's appearance in screen-<lang>/stills/."""
    from .dub import chosen
    lang = lang or chosen("dub_lang", "fr")
    d = WORK / slug
    if why := stale(d, lang):
        raise SystemExit(f"This screen text was made from another final ({why}): start it again (screen --again).")
    final, dd, source = setup(d, lang)
    data = load(dd / "10-slides.json")
    apply_overrides(data["blocks"], overrides(dd))
    print(f"[covers] {sum(1 for b in data['blocks'] if b['translate'] and b.get('translation'))} blocks")
    files, notes, count = write_graph(final, dd, data)
    write(dd / "10-slides.json", data)  # the blocks found over a moving picture say so
    for n in notes:
        print(f"  !! {n}")
    if stills:
        sd = dd / "stills"
        if sd.exists():
            shutil.rmtree(sd)
        sd.mkdir()
        moments = sorted({round((s["start"] + s["end"]) / 2, 2) for b in data["blocks"] if b["translate"]
                          and b.get("translation") and b.get("spans") and not b.get("skip") for s in b["spans"]})
        for k, t in enumerate(moments, 1):
            still(final, dd, files, t, sd / f"{t:07.2f}.jpg")
            print(f"  part {k} of {len(moments)}: {t:.2f} s")
        print(f"  -> {rel(sd)}")
        return
    dub_audio = dub_folder(d, lang) / "03-audio.wav"
    with_dub = dub_audio.exists() and not dub_stale(d, lang)
    dest = d / f"{slug}.{lang}.screen.mp4"
    part = d / f"{slug}.{lang}.screen.part.mp4"
    length = min(until or 1e9, source["duration"])
    print(f"[render] {dest.name}, {count} blocks, {length:.1f} s")  # the API's progress (api.RENDER_LENGTH)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-stats", *inputs(final, files)]
    amap = ["-map", "0:a:0?", "-c:a", "copy"]
    if with_dub:
        cmd += ["-i", str(dub_audio)]
        amap = ["-map", f"{len(files) + 1}:a:0", "-c:a", "aac", "-b:a", "192k",
                "-metadata:s:a:0", f"language={LANGUAGES[lang][1]}"]
    cmd += ["-/filter_complex", str(dd / "10-filter.txt"), "-map", "[v]", *amap,
            "-c:v", "h264_videotoolbox", "-b:v", "12M", "-pix_fmt", "yuv420p"]
    if until:
        cmd += ["-t", f"{until:.3f}"]
    cmd += ["-movflags", "+faststart", str(part)]
    run(cmd)
    part.replace(dest)
    print(f"  -> {rel(dest)}")


def publish_length(video: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                          "default=nw=1:nk=1", str(video)], capture_output=True, text=True, check=True).stdout
    return float(out.strip() or 0)


def still(video: Path, dd: Path, files: list[tuple[Path, float]], t: float, dest: Path) -> Path:
    """One frame at t (the video's own time) with the screen text drawn, as a JPEG."""
    run(["ffmpeg", "-y", "-loglevel", "error", *inputs(video, files, t), "-/filter_complex",
         str(dd / "10-filter.txt"), "-map", "[v]", "-frames:v", "1", "-q:v", "3", str(dest)])
    return dest


# --------------------------------------------------------------------------
# the review stop, over the API (api.py, the MCP's get_screen_text and update_screen_text)
# --------------------------------------------------------------------------

def status(d: Path, lang: str) -> dict:
    """The screen text as it stands: each block, what it says and its translation, whether it is translated (if
    not, why), when it is on screen, whether its translation must shrink to fit; whether it is of the final as it
    stands, and the files made."""
    dd = folder(d, lang)
    if lang not in LANGUAGES or not (dd / "00-source.json").exists():
        raise FileNotFoundError(f"no {lang} screen text")
    source = json.loads((dd / "00-source.json").read_text())
    data = json.loads((dd / "10-slides.json").read_text()) if (dd / "10-slides.json").exists() else None
    blocks = []
    if data:
        use_picture(source["width"], source["height"], source["band"])
        use_font(fonts(d.parent))
        apply_overrides(data["blocks"], overrides(dd))
        for b in data["blocks"]:
            if b.get("duplicate_of") is not None and not b["translate"]:
                continue  # the same pixels as another block: nothing to decide
            out = {"id": b["id"], "text": b["text"], "translate": b["translate"],
                   "translation": b.get("translation"), "spans": [[s["start"], s["end"]] for s in b.get("spans", [])],
                   "at": b.get("ref"), "weight": b.get("weight"), "fit": round(b["score"], 3) if "score" in b else None}
            if b.get("skip"):
                out["why_not"] = b["skip"]
            elif not b["translate"]:
                out["why_not"] = "the creator said so" if b.get("override") else \
                    "not slide text (an app, a name, a brand, a URL…)" if "ink" in b else "not measured"
            if b["translate"] and b.get("translation") and b.get("lines"):
                out["scale"] = round(scale_for(b, b["translation"]), 2)
                out["max_chars"] = budgets(b)
            blocks.append(out)
    made = [f.name for f in sorted(d.iterdir()) if f.is_file() and f.name.startswith(f"{d.name}.{lang}.screen.")
            and ".part." not in f.name]
    stills = sorted(p.name for p in (dd / "stills").glob("*.jpg")) if (dd / "stills").exists() else []
    at = {p: float(p[:-4]) for p in stills}
    for b in blocks:  # the first still of each block's appearances, for the review to show it
        b["still"] = next((p for p, t in at.items() if any(a <= t < z for a, z in b["spans"])), None)
    return {"lang": lang, "language": language(lang), "stale": stale(d, lang),
            "stage": "rendered" if made else "review" if data else "reading",
            "blocks": blocks, "to_shorten": [b["id"] for b in blocks if b.get("scale", 1) < MIN_SCALE],
            "files": made, "stills": stills,
            # When the stills were last made: a still made again keeps its name (its time in the video), so a page
            # that shows one asks for it with this, and gets the new picture rather than the one it kept.
            "stills_made": max((int((dd / "stills" / p).stat().st_mtime * 1000) for p in stills), default=None)}


def edit(d: Path, lang: str, changes) -> dict:
    """Blocks changed, all or none: {"id", "translation"?, "translate"?, "weight"?}. Kept in 10-overrides.json on
    the block's text, so a detect made again keeps them, and every appearance of the same text follows."""
    dd = folder(d, lang)
    path = dd / "10-slides.json"
    if not path.exists():
        raise FileNotFoundError(f"no {lang} screen text yet")
    if not isinstance(changes, list) or not changes:
        raise publish.Invalid('blocks must be a list of {"id", "translation"?, "translate"?, "weight"?}')
    data = json.loads(path.read_text())
    by_id = {b["id"]: b for b in data["blocks"]}
    for k, c in enumerate(changes, 1):
        if not isinstance(c, dict) or c.get("id") not in by_id:
            raise publish.Invalid(f"change {k}: id must be one of the blocks' ({', '.join(map(str, sorted(by_id)))})")
        if unknown := set(c) - {"id", "translation", "translate", "weight"}:
            raise publish.Invalid(f"change {k}: only translation, translate and weight can change, not "
                                  f"{', '.join(sorted(unknown))}")
        if "translation" in c and (not isinstance(c["translation"], str) or not c["translation"].strip()):
            raise publish.Invalid(f"change {k}: translation must be the text, lines separated by \\n")
        if "translate" in c and type(c["translate"]) is not bool:
            raise publish.Invalid(f"change {k}: translate must be true or false")
        if c.get("translate") and "ink" not in by_id[c["id"]]:
            raise publish.Invalid(f"change {k}: block {c['id']} was not measured (no ink found where it was read): "
                                  f"it can't be redrawn")
        if "weight" in c and c["weight"] not in WEIGHTS:
            raise publish.Invalid(f"change {k}: weight must be one of {', '.join(WEIGHTS)}")
    ov_path = dd / "10-overrides.json"
    ov = json.loads(ov_path.read_text()) if ov_path.exists() else {}
    for c in changes:
        b = by_id[c["id"]]
        o = ov.setdefault(b["text"], {"exact": True})
        if "translation" in c:
            o["translation"] = "\n".join(" ".join(x.split()) for x in c["translation"].strip().split("\n"))
        for name in ("translate", "weight"):
            if name in c:
                o[name] = c[name]
    write(ov_path, ov)
    apply_overrides(data["blocks"], overrides(dd))
    write(path, data)
    return status(d, lang)
