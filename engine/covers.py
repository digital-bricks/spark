"""covers: the video's covers (YouTube's thumbnails), drawn by the window's own Cover component.

    python3 -m engine cover <slug>
    python3 -m engine short-cover <slug> --file short-….mp4

POST /projects/<slug>/cover checks what the AI (or the composer in the chat) asks for and saves it as cover.json, then
queues this, which writes in work/<slug>/:

  cover/        each cover as the renderer draws it (cover-N.json) and the frames it shows (screen-….jpg, face-….jpg)
  cover-N.png   1280×720, N from 1: up to 3, what YouTube's Test & Compare takes; cover-N.jpg instead when the PNG
                would pass YouTube's 2 MB
  <short>.cover.png  a Short's cover, 1080×1920, the Short's own shape, from the cover asked for in its record
                (<short>.json, POST …/shorts/<file>/cover); the template `short`, the card's look stood up

A cover is a template (card: 2026-10-23's cover, the screen on a tilted card; full: the screen filling the frame), its
three lines of text (*a word* lit up), a frame of the screen, the face (a crop of the camera, found about where the
camera picture moves unless given) and where each of those five parts sits: `layout`, in pixels of the 1280×720 cover,
each part's place from the template unless the cover moves it. The parts are drawn by `Cover/Cover` in ui/, the
same component the composer in the chat shows the creator, so what they compose is what is drawn: the window's deploy
opened on `cover.html` by the app run again as a renderer (shell/render.cjs), its command line in $SPARK_RENDERER,
which the app sets for its engine; from the checkout, shell/'s Electron.
"""

import json
import os
import re
import subprocess
from hashlib import sha256
from pathlib import Path

from . import publish
from .cut import BadEdit, check_time, frame, picture
from .extras import SHORT_FILE, final_range, find_person, fit
from .ingest import ROOT, WORK, load, rel

SIZE = (1280, 720)
MAX_BYTES = 2 * 1024 * 1024   # YouTube Help, "Add video thumbnails": 1280×720, JPG, PNG or GIF, under 2 MB
MAX_COVERS = 3                # YouTube's Test & Compare tries up to 3
TEXT = {"top": 60, "bottom": 40, "pill": 30}  # characters; a line too wide is made smaller by the page itself
FACE_ASPECT = 760 / 960       # 2026-10-23's face.png; the templates' face boxes are near it
FACE_AROUND = 5.0             # seconds either side of the face's moment looked at to find the creator
RENDER_TIMEOUT = 120          # seconds for all the covers
TEMPLATES = ("card", "full")
# A Short's cover. YouTube takes a custom one for a Short since 2026-07-24 (Partner Program creators, from Studio
# on a computer) and shows it 9:16 in the Shorts feed; it gives no size of its own, so a Short's cover is the Short's.
SHORT_SIZE = (1080, 1920)
SHORT_TEMPLATE = "short"
# Each part's place on the cover, and what may be set of it: x, y the top left; w, h the box (a line's h is its size);
# size a line's or the pill's text, in pixels; rotate in degrees. A line too wide for its w is drawn smaller.
PARTS = {"screen": ("x", "y", "w", "h", "rotate"), "face": ("x", "y", "w", "h"),
         "top": ("x", "y", "w", "size"), "bottom": ("x", "y", "w", "size"), "pill": ("x", "y", "size", "rotate")}
def limits(size: tuple[int, int]) -> dict:
    """What each of a part's numbers may be, on a cover of `size`: off it by its own width at most, half as big again."""
    w, h = size
    return {"x": (-w, w), "y": (-h, h), "w": (40, w * 3 // 2), "h": (40, h * 3 // 2), "size": (12, 240),
            "rotate": (-30, 30)}


LIMITS = limits(SIZE)


def templates() -> list[str]:
    return list(TEMPLATES)


def size_of(template: str) -> tuple[int, int]:
    return SHORT_SIZE if template == SHORT_TEMPLATE else SIZE


def places(template: str, face: bool) -> dict:
    """Where the template puts each part (2026-10-23's card, full, and a Short's), with the face or without it."""
    if template == SHORT_TEMPLATE:  # the lines at the top, the screen on its card below them, the face under it
        return {"top": {"x": 60, "y": 120, "w": 960, "size": 80},
                "bottom": {"x": 40, "y": 222, "w": 1000, "size": 150},
                "pill": {"x": 96, "y": 476, "size": 34, "rotate": -3} if face else {"x": 76, "y": 596, "size": 34, "rotate": -2},
                "screen": {"x": 60, "y": 520, "w": 960, "h": 560, "rotate": -3} if face else
                {"x": 40, "y": 640, "w": 1000, "h": 720, "rotate": -2},
                "face": {"x": 160, "y": 960, "w": 760, "h": 960}}  # FACE_ASPECT, to the bottom edge
    if template == "card":
        return {"screen": {"x": 46, "y": 140, "w": 610, "h": 420, "rotate": -4} if face else
                {"x": 160, "y": 132, "w": 960, "h": 440, "rotate": -2},
                "face": {"x": 734, "y": 30, "w": 546, "h": 690},
                "pill": {"x": 70, "y": 120, "size": 26, "rotate": -4} if face else {"x": 184, "y": 112, "size": 26, "rotate": -2},
                "top": {"x": 24, "y": 18, "w": 1232, "size": 64},
                "bottom": {"x": 24, "y": 597, "w": 1232, "size": 96}}  # 22 px off the bottom, at line height 1.05
    w = 792 if face else 1184  # clear of the face, or 48 px off the right
    return {"screen": {"x": 0, "y": 0, "w": 1280, "h": 720, "rotate": 0},
            "face": {"x": 806, "y": 120, "w": 474, "h": 600},
            "pill": {"x": 48, "y": 40, "size": 28, "rotate": 0},
            "top": {"x": 48, "y": 500, "w": w, "size": 54},
            "bottom": {"x": 48, "y": 555, "w": w, "size": 132}}  # 30 px off the bottom, at line height 1.02


def check_layout(value, k: int, template: str, face: bool) -> dict:
    """The parts' places: the template's, with what the cover moves (any part, any of its numbers)."""
    out, bounds = places(template, face), limits(size_of(template))
    if value is None:
        return out
    if not isinstance(value, dict) or set(value) - set(PARTS):
        raise BadEdit(f"cover {k}: layout places the parts {', '.join(PARTS)}")
    for part, given in value.items():
        if not isinstance(given, dict) or set(given) - set(PARTS[part]):
            raise BadEdit(f"cover {k}: layout.{part} takes {', '.join(PARTS[part])}")
        for name, v in given.items():
            low, high = bounds[name]
            if type(v) not in (int, float) or not low <= v <= high:
                raise BadEdit(f"cover {k}: layout.{part}.{name} must be a number from {low} to {high}")
            out[part][name] = round(float(v), 1) if v != int(v) else int(v)
    return out


def moment(value, name: str, signals: dict, source: str) -> dict:
    """{t, crop?}: a frame of the screen or the camera, checked."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = {"t": value}
    if not isinstance(value, dict) or set(value) - {"t", "crop"}:
        raise BadEdit(f"{name} must be {{t, crop?}}: a moment of the recording, and a region of the {source}")
    t = value.get("t")
    if type(t) not in (int, float):
        raise BadEdit(f"{name}'s t must be seconds of the recording")
    check_time(signals, t)
    crop = value.get("crop")
    if crop is not None:
        if not isinstance(crop, list) or len(crop) != 4 or not all(type(v) is int for v in crop):
            raise BadEdit(f"{name}'s crop must be four whole numbers: x, y, width, height")
        picture(signals, source, crop)  # inside it, or BadEdit says why
    return {"t": round(float(t), 3), "crop": crop}


def check_one(c: dict, signals: dict, k: int, short: bool = False) -> dict:
    """One cover, its every field checked; a Short's (`short`) has the template of its own."""
    if unknown := set(c) - {"template", "screen", "face", "layout", *TEXT}:
        raise BadEdit(f"cover {k}: no {', '.join(sorted(unknown))}: template, top, bottom, pill, screen, face, layout")
    template = c.get("template", SHORT_TEMPLATE if short else "card")
    allowed = [SHORT_TEMPLATE] if short else templates()
    if template not in allowed:
        raise BadEdit(f"cover {k}: template must be one of {', '.join(allowed)}")
    out = {"template": template}
    for name, most in TEXT.items():
        value = c.get(name, "")
        if not isinstance(value, str) or "\n" in value or len(value.strip()) > most:
            raise BadEdit(f"cover {k}: {name} must be one line of {most} characters at most")
        out[name] = value.strip()
    if "screen" not in c:
        raise BadEdit(f"cover {k}: screen is needed: {{t, crop?}}, the frame of the screen it shows")
    out["screen"] = moment(c["screen"], "screen", signals, "screen")
    has_camera = signals["layout"]["camera"] is not None
    face = c.get("face", {"t": out["screen"]["t"]} if has_camera else None)
    if face is not None and not has_camera:
        raise BadEdit(f"cover {k}: this recording has no camera, so no face: leave face out")
    out["face"] = moment(face, "face", signals, "camera") if face is not None else None
    out["layout"] = check_layout(c.get("layout"), k, template, out["face"] is not None)
    return out


def check_cover(spec: dict, signals: dict) -> list[dict]:
    """The covers asked for: the fields every one shares, and `variants`, 1 to 3 sets of fields each cover changes
    (none: one cover)."""
    if not isinstance(spec, dict):
        raise BadEdit("the cover must be an object")
    variants = spec.get("variants") or [{}]
    if not isinstance(variants, list) or not 1 <= len(variants) <= MAX_COVERS or not all(isinstance(v, dict) for v in variants):
        raise BadEdit(f"variants must be a list of 1 to {MAX_COVERS} objects (YouTube's Test & Compare tries 3)")
    shared = {k: v for k, v in spec.items() if k != "variants"}
    return [check_one({**shared, **v}, signals, k) for k, v in enumerate(variants, 1)]


def grab(signals: dict, folder: Path, kind: str, source: str, at: dict) -> str:
    """A frame saved in the cover's folder, named after what it is, so a frame two covers share is taken once."""
    key = sha256(json.dumps([signals["video"], source, at["t"], at["crop"]]).encode()).hexdigest()[:10]
    name = f"{kind}-{key}.jpg"
    if not (folder / name).exists():
        part = folder / f"{name}.part"
        part.write_bytes(frame(signals, at["t"], source, at["crop"]))
        part.replace(folder / name)
    return name


def face_crop(signals: dict, at: dict) -> list[int]:
    """The face's region of the camera, at the face's shape: about the crop given, or where the picture moves around
    its moment, or the middle."""
    box = [0, 0, *signals["layout"]["camera"][2:]]
    if at["crop"]:
        return fit(box, at["crop"], FACE_ASPECT)
    a = max(at["t"] - FACE_AROUND, 0.0)
    b = min(at["t"] + FACE_AROUND, signals["duration"])
    person = find_person(signals, [{"start": a, "end": b}])
    return fit(box, person or [box[2] // 2 - 1, 0, 2, box[3]], FACE_ASPECT)


def spec(c: dict, screen: str, face: str | None) -> dict:
    """What Cover/Cover draws: the cover's text and places, its frames by their names beside the spec."""
    return {"template": c["template"], "size": list(size_of(c["template"])), **{name: c[name] for name in TEXT},
            "layout": c["layout"], "screen": screen, "face": face}


def resolved(d: Path, signals: dict) -> dict:
    """GET …/cover, for the composer: the covers in cover.json, each face's crop as it is drawn, the ones drawn, and a
    blank one to start from; and what the composer needs of the recording."""
    found = check_cover(load(d / "cover.json"), signals) if (d / "cover.json").exists() else []
    for c in found:
        if c["face"]:
            c["face"]["crop"] = face_crop(signals, c["face"])
    has_camera = signals["layout"]["camera"] is not None
    blank = check_one({"screen": {"t": round(signals["duration"] * 0.3, 1)}}, signals, 1)
    if blank["face"]:
        blank["face"]["crop"] = face_crop(signals, blank["face"])
    drawn = sorted([p.name for p in d.glob("cover-*.png")] + [p.name for p in d.glob("cover-*.jpg")])
    return {"covers": found, "blank": blank, "drawn": drawn, "duration": signals["duration"], "camera": has_camera,
            "places": {t: {"face": places(t, True), "alone": places(t, False)} for t in TEMPLATES},
            "limits": {"text": TEXT, "layout": LIMITS, "covers": MAX_COVERS}}


def renderer() -> list[str]:
    """The command line that draws pages: the app's (it sets $SPARK_RENDERER), else the checkout's Electron."""
    if found := os.environ.get("SPARK_RENDERER"):
        return json.loads(found)
    electron = ROOT / "shell" / "node_modules" / "electron"
    if (electron / "path.txt").exists():
        return [str(electron / "dist" / (electron / "path.txt").read_text().strip()), str(ROOT / "shell"), "--render"]
    raise SystemExit("No renderer for the covers: they are drawn by the Spark app (from the checkout: "
                     "cd shell && npm install).")


def draw(pairs: list[tuple[Path, Path]]) -> None:
    """Each spec drawn to its picture: `<renderer> <cover-1.json> <cover-1.png> …`."""
    env = {k: v for k, v in os.environ.items() if k != "ELECTRON_RUN_AS_NODE"}  # set in VS Code's terminal: no app
    done = subprocess.run([*renderer(), *[str(p) for pair in pairs for p in pair]], env=env, capture_output=True,
                          text=True, timeout=RENDER_TIMEOUT)
    if done.returncode != 0:
        said = (done.stderr or done.stdout).strip().splitlines()
        raise SystemExit(f"The covers could not be drawn: {said[-1] if said else f'exit {done.returncode}'}")


def png_size(path: Path) -> tuple[int, int]:
    head = path.read_bytes()[:24]
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def prepare(c: dict, signals: dict, folder: Path, name: str) -> tuple[Path, Path]:
    """A cover's frames taken and its spec written for the renderer: <name>.json, to be drawn to <name>.png."""
    screen = grab(signals, folder, "screen", "screen", c["screen"])
    face = None
    if c["face"]:
        crop = face_crop(signals, c["face"])
        face = grab(signals, folder, "face", "camera", {**c["face"], "crop": crop})
    (folder / f"{name}.json").write_text(json.dumps(spec(c, screen, face), indent=1))
    (folder / f"{name}.png").unlink(missing_ok=True)
    return folder / f"{name}.json", folder / f"{name}.png"


def check_drawn(drawn: Path, size: tuple[int, int], what: str) -> None:
    if not drawn.exists():
        raise SystemExit(f"{what} was not drawn (the renderer stopped before it)")
    if png_size(drawn) != size:
        raise SystemExit(f"{what} was drawn {png_size(drawn)}, not {size}")


def place(drawn: Path, dest: Path) -> Path:
    """The PNG drawn moved to `dest`; a JPEG beside it instead when the PNG passes YouTube's 2 MB (a busy screen)."""
    if drawn.stat().st_size > MAX_BYTES:
        dest = dest.with_suffix(".jpg")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(drawn), "-q:v", "2", str(dest)], check=True)
        drawn.unlink()
    else:
        drawn.replace(dest)
    return dest


def cover(slug: str) -> None:
    d = WORK / slug
    signals = load(d / "01-signals.json")
    try:
        covers = check_cover(load(d / "cover.json"), signals)
    except BadEdit as exc:
        raise SystemExit(str(exc))
    except FileNotFoundError:
        raise SystemExit("No covers asked for yet: compose the covers first.")
    folder = d / "cover"
    folder.mkdir(exist_ok=True)
    print(f"cover {slug} -> {rel(d)}/")
    count = f"{len(covers)} cover{'s' if len(covers) > 1 else ''}"
    print(f"[frames] {count}")
    pairs = [prepare(c, signals, folder, f"cover-{n}") for n, c in enumerate(covers, 1)]
    print(f"[render] {count}, 1280×720")
    for old in folder.glob("cover-*.html"):  # before HC-045 a cover was an HTML page of its own
        old.unlink()
    draw(pairs)
    for n, (_, drawn) in enumerate(pairs, 1):
        check_drawn(drawn, SIZE, f"cover {n}")
    for old in d.glob("cover-*.*"):  # the covers made before, all of them: there may be fewer now
        old.unlink()
    for n, (_, drawn) in enumerate(pairs, 1):
        print(f"  -> {rel(place(drawn, d / f'cover-{n}.png'))}")


# --------------------------------------------------------------------------
# a Short's cover
# --------------------------------------------------------------------------

def short_middle(signals: dict, edit: dict | None, name: str) -> float | None:
    """The moment of the recording at the middle of a Short, from its file's name (extras.short_file): where its
    cover's screen is taken from unless told. None when the cut no longer has that stretch."""
    found = SHORT_FILE.fullmatch(name)
    if not found:
        return None
    a, b = float(found["start"]), float(found["end"])
    if found["source"]:
        return round((a + b) / 2, 2)
    try:
        pieces = final_range(edit or {"pieces": []}, signals["fps"], a, b)
    except (BadEdit, KeyError):
        return None
    at = sum(p["end"] - p["start"] for p in pieces) / 2
    for p in pieces:
        if at <= p["end"] - p["start"]:
            return round(p["start"] + at, 2)
        at -= p["end"] - p["start"]
    return None


def check_short_cover(given, signals: dict, edit: dict | None, name: str) -> tuple[dict, dict]:
    """A Short's cover as asked (top, bottom, pill, screen?, face?, layout?), checked: what to keep in its record (the
    screen's moment the Short's middle unless given), and the cover resolved."""
    if not isinstance(given, dict):
        raise BadEdit("the cover must be an object")
    keep = dict(given)
    if "screen" not in keep:
        t = short_middle(signals, edit, name)
        if t is None:
            raise BadEdit("the cut no longer has this Short's stretch: give screen, {t, crop?}, a moment of the recording")
        keep["screen"] = {"t": t}
    return keep, check_one(keep, signals, 1, short=True)


def short_cover(slug: str, name: str) -> None:
    d = WORK / slug
    signals = load(d / "01-signals.json")
    try:
        short = publish.short_named(d, name)
        c = check_one(publish.short_record(short)["cover"], signals, 1, short=True)
    except (BadEdit, publish.Invalid, FileNotFoundError) as exc:
        raise SystemExit(str(exc))
    except KeyError:
        raise SystemExit(f"No cover asked for {name}: draw the Short's cover first.")
    folder = d / "cover"
    folder.mkdir(exist_ok=True)
    print(f"short-cover {slug} {name} -> {rel(d)}/")
    print("[frames] 1 cover")
    pair = prepare(c, signals, folder, short.stem)
    print(f"[render] 1 cover, {SHORT_SIZE[0]}×{SHORT_SIZE[1]}")
    draw([pair])
    check_drawn(pair[1], SHORT_SIZE, f"the cover of {name}")
    if old := publish.short_cover(short):
        old.unlink()
    print(f"  -> {rel(place(pair[1], d / f'{short.stem}.cover.png'))}")


def small(picture: Path) -> bytes:
    """A Short's cover at half its size, a JPEG: what the AI looks at."""
    return subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(picture), "-vf", "scale=540:-2", "-frames:v", "1",
                           "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe", "-"], capture_output=True, check=True).stdout


def sheet(d: Path) -> bytes:
    """The covers side by side, 640 wide each, on one JPEG: what the AI looks at."""
    found = sorted(d.glob("cover-*.png")) + sorted(d.glob("cover-*.jpg"))
    found.sort(key=lambda p: p.stem)
    if not found:
        raise FileNotFoundError("no covers yet")
    inputs = [x for p in found for x in ("-i", str(p))]
    scale = "".join(f"[{i}:v]scale=640:360[c{i}];" for i in range(len(found)))
    joined = "".join(f"[c{i}]" for i in range(len(found)))
    graph = scale + (f"{joined}hstack=inputs={len(found)}[out]" if len(found) > 1 else f"{joined}null[out]")
    return subprocess.run(["ffmpeg", "-loglevel", "error", *inputs, "-filter_complex", graph, "-map", "[out]",
                           "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe", "-"],
                          capture_output=True, check=True).stdout
