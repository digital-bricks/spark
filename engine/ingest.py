"""ingest: a recording in, the preamble and a code-worded transcript out.

    python3 -m engine ingest ~/Movies/scheduled-tasks.mov [--slug scheduled-tasks]

Three files in work/<slug>/, each skipped when it exists (delete one to redo it):

  01-preamble.json    found on this Mac by whisper.cpp: everything before
                      "Ok, starting the screencast now please", and where it ends.
                      The preamble's sound and picture never leave the Mac; its
                      text goes to Claude in `thread`, through the alias table.
  02-transcript.json  Gemini reads the screencast part only, in ~5 min windows:
                      2-12 s segments of speech plus the on-screen text they refer
                      to. Times are on the recording's own timeline. Without Gemini
                      (no key, no network, --transcriber whisper), whisper.cpp
                      on this Mac, sound only (whisper.py); each segment says
                      which wrote it ("by").
  03-ingest.json      the code words applied: each segment's role (learner, code,
                      cut), the creator's notes, the markers `thread` builds on, and
                      the flags to check by eye.

The windowing, the quiet cut points and the retries come from an earlier dubbing
tool's stage 1, ported with the prompt rewritten for a screencast.
"""

import array
import json
import subprocess
from pathlib import Path

from . import codewords, gemini, whisper

ROOT = Path(__file__).resolve().parents[1]
WORK = gemini.WORK  # the repo's work/, or $SPARK_WORK

TRANSCRIBE_MODEL = "gemini-3.1-pro-preview"
WHISPER_MODEL = whisper.MODEL
WHISPER_CHUNK = 120.0        # seconds per local pass while looking for the start phrase (whisper.cpp small: ~6 s each on an M1)
WHISPER_OVERLAP = 15.0       # so a start phrase never straddles two passes
START_MARGIN = 0.3           # seconds after the start phrase's last word: Whisper's word times are ±0.2 s
WINDOW = 300.0               # seconds of video per transcription call
WINDOW_SLACK = 20.0          # how far from each mark to look for a quiet cut point
UPLOAD_WIDTH = 1920          # retina screencasts are scaled to this before upload
TRANSCRIBERS = ("auto", "gemini", "whisper")  # auto: Gemini when there is a key and it answers, else whisper.cpp


def run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True)


def probe_duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def mmss(seconds) -> str:
    s = int(float(seconds))
    return f"{s // 60:02d}:{s % 60:02d}"


def rel(path: Path) -> Path:
    """A path as printed: from the repo root, or whole when $SPARK_WORK is outside it."""
    return path.relative_to(ROOT) if path.is_relative_to(ROOT) else path


def workdir(slug: str) -> Path:
    d = WORK / slug
    d.mkdir(parents=True, exist_ok=True)
    return d


def load(path: Path):
    if not path.exists():
        raise SystemExit(f"Missing {rel(path)}: run the stage before it first.")
    return json.loads(path.read_text())


def write(path: Path, data) -> None:
    # Written beside and moved into place: a stage is "done" when its file exists, so a job
    # cancelled mid-write must never leave half a file behind.
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    part.replace(path)


def save(path: Path, data) -> None:
    write(path, data)
    print(f"  -> {rel(path)}")


# --------------------------------------------------------------------------
# 1. the preamble, found locally
# --------------------------------------------------------------------------

def whisper_words(video: Path, d: Path, start: float, length: float, model: str,
                  language: str = "") -> tuple[list[dict], str]:
    """whisper.cpp over one stretch: its words, times on the recording's timeline."""
    return whisper.words(video, start, length, model, language=language, folder=d)


def start_phrase_end(words: list[dict]) -> float | None:
    """When the start phrase's last word ends, or None if it is not said."""
    tokens, owner = [], []
    for i, w in enumerate(words):
        for t in codewords.words(w["word"]):
            tokens.append(t)
            owner.append(i)
    hit = codewords.find(codewords.words(codewords.VOCABULARY["start"]), tokens)
    return words[owner[hit[1] - 1]]["end"] if hit else None


def stage_preamble(video: Path, d: Path, model: str, start_at: float | None) -> dict:
    path = d / "01-preamble.json"
    if path.exists():
        print("[preamble] done already")
        return load(path)
    if start_at is None or start_at > 1:
        whisper.ensure_model(model)
    print(f"[preamble] local Whisper ({model}), looking for the start phrase")
    duration = probe_duration(video)
    if start_at is not None:
        words, language = whisper_words(video, d, 0, start_at, model) if start_at > 1 else ([], "")
        end = start_at
    else:
        words, language, end, t = [], "", None, 0.0
        while t < duration and end is None:
            chunk, language = whisper_words(video, d, t, WHISPER_CHUNK, model)
            # Drop the words the previous pass already heard.
            words += [w for w in chunk if not words or w["start"] > words[-1]["end"] - 0.05]
            found = start_phrase_end(words)
            if found is not None:
                end = round(found + START_MARGIN, 2)
            t += WHISPER_CHUNK - WHISPER_OVERLAP
            print(f"  heard up to {mmss(min(t + WHISPER_OVERLAP, duration))}"
                  + (f", start phrase ends at {mmss(found)}" if found is not None else ""))
        if end is None:
            raise SystemExit("No start phrase in the whole recording. Say it, or pass --start-at SECONDS "
                             "(0 when the recording has no preamble).")
    pre = [w for w in words if w["end"] <= end]
    data = {"video": str(video), "duration": duration, "start_at": end, "language": language,
            "whisper_model": model, "text": "".join(w["word"] for w in pre).strip(), "words": pre}
    save(path, data)
    print(f"  preamble {mmss(end)} long, {len(data['text'].split())} words: "
          f"{data['text'][:120]}{'…' if len(data['text']) > 120 else ''}")
    return data


# --------------------------------------------------------------------------
# 2. the screencast, transcribed by Gemini
# --------------------------------------------------------------------------

def transcribe_prompt() -> str:
    phrases = "\n".join(f'  - "{p}"' for p in codewords.VOCABULARY.values() if p != codewords.VOCABULARY["start"])
    return f"""\
This is a screencast a trainer recorded for one learner. They may speak English, \
French or another language, and show their screen: apps, websites, a terminal, \
sometimes their face.

Produce a segmented transcript. Split at natural sentence or clause boundaries; \
each segment should be between 2 and 12 seconds. Do not leave gaps in coverage \
and do not overlap segments.

The trainer gives spoken instructions to their editing software, called code words. Each \
one MUST be a segment of its own: split exactly where the phrase starts and \
where it ends, even when that makes a segment shorter than 2 seconds. Write it \
as said; never drop or tidy one away. A code word ending in "…" keeps the words \
that follow it in its own segment, to the end of that sentence. The code words \
(they may word them a little differently):
{phrases}

Do not tidy away a sentence the trainer abandons or says twice: when they say "cut that" \
or "say that again", the take before it must be in the transcript as they said it.

For each segment return:
  - "start": start time in seconds (number, one decimal)
  - "end": end time in seconds (number, one decimal)
  - "text": what the trainer says, verbatim, cleaned of filler words ("um", "uh", \
"euh") but otherwise unchanged. Never translated.
  - "lang": the language spoken in this segment, as its two-letter code ("en", "fr")
  - "onscreen": the text on screen that matters to what is said in this \
segment: the button, menu item, field, message or code they point at, click, \
type, paste or read out, and any text typed or pasted, in full. Exactly as \
written, in its own language. Empty string if none.
  - "keep": true when what is heard is DEMONSTRATION AUDIO rather than the trainer \
narrating: generated speech or any recording played back on screen, or a live \
spoken conversation with an AI voice assistant, including the trainer's own \
turns in it. false for the trainer's narration. Never mix the two in one segment.

Return ONLY a JSON array of segment objects."""


def normalise_times(segments: list[dict], duration: float) -> None:
    """Repair timestamps written as run-together minutes and seconds (1:07 as 107),
    seen on a real lesson recording. Anything else that overruns is refused."""
    if max(float(s["end"]) for s in segments) <= duration + 2:
        return
    values = [float(s[k]) for s in segments for k in ("start", "end")]
    if not all(int(v) % 100 < 60 for v in values):
        raise SystemExit("Transcript runs past the end of the window and the timestamps are not M:SS either.")
    for s in segments:
        for k in ("start", "end"):
            v = float(s[k])
            s[k] = round(int(v) // 100 * 60 + int(v) % 100 + (v - int(v)), 1)
    if max(float(s["end"]) for s in segments) > duration + 2:
        raise SystemExit("Timestamps still overrun the window.")


class BadTranscript(Exception):
    pass


def loudness_profile(video: Path) -> list[int]:
    """Audio energy per 0.1 s, for finding quiet places to cut."""
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1",
                          "-ar", "8000", "-f", "s16le", "-"], capture_output=True, check=True).stdout
    samples = array.array("h", raw)
    frame = 800
    return [sum(abs(v) for v in samples[i:i + frame:4]) for i in range(0, len(samples), frame)]


def quiet_point(energy: list[int], mark: float, slack: float) -> float:
    """Middle of the quietest second within `slack` of `mark`."""
    lo, hi = int((mark - slack) * 10), int((mark + slack) * 10)
    best = min(range(max(lo, 0), min(hi, len(energy) - 10)), key=lambda k: sum(energy[k:k + 10]))
    return round(best / 10 + 0.5, 1)


def window_bounds(energy: list[int], start: float, duration: float) -> list[float]:
    bounds = [start]
    while duration - bounds[-1] > WINDOW * 1.3:
        bounds.append(quiet_point(energy, bounds[-1] + WINDOW, WINDOW_SLACK))
    return bounds + [duration]


def cut_clip(video: Path, dest: Path, start: float, until: float) -> Path:
    if dest.suffix == ".wav":
        # Sound only (yt): a tenth of the tokens of a video, and nothing on screen is needed.
        run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(start), "-to", str(until),
             "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(dest)])
        return dest
    # Re-encoded, not stream-copied: a copy cuts on keyframes and shifts every
    # timestamp in the window. Scaled down: Gemini reads frames at low resolution
    # anyway, and a retina screencast is four times the upload. The Mac's own encoder, as yt.py's render:
    # the app's ffmpeg is LGPL, without libx264.
    run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(start), "-to", str(until),
         "-i", str(video), "-map", "0:v:0", "-map", "0:a:0",
         "-vf", f"scale='min({UPLOAD_WIDTH},iw)':-2", "-c:v", "h264_videotoolbox", "-b:v", "1M",
         "-c:a", "aac", str(dest)])
    return dest


def transcribe_clip(clip: Path, offset: float, model: str, temperature: float, prompt: str,
                    thinking: str = "") -> list[dict]:
    uri = gemini.upload_file(clip)
    length = probe_duration(clip)
    print(f"  {mmss(offset)}–{mmss(offset + length)} uploaded, asking {model}"
          + (f" (temperature {temperature})" if temperature else "") + "…")
    resp = gemini.generate(
        model,
        [{"fileData": {"fileUri": uri, "mimeType": "audio/wav" if clip.suffix == ".wav" else "video/mp4"}},
         {"text": prompt}],
        config={"responseMimeType": "application/json", "temperature": temperature,
                **({"thinkingConfig": {"thinkingLevel": thinking}} if thinking else {})},
    )
    text = gemini.first_text(resp)
    (clip.parent / f"{clip.stem.split('-')[0]}-raw-{int(offset):04d}.json").write_text(text)  # kept for diagnosis
    try:
        segments = [s for s in gemini.parse_json(text) if s.get("text", "").strip()]
        normalise_times(segments, length)
    except (ValueError, KeyError, TypeError, SystemExit) as exc:
        raise BadTranscript(str(exc).splitlines()[0][:120]) from None
    for s in segments:
        s["keep"] = s.get("keep") is True
        s["lang"] = s.get("lang") or ""
        s["onscreen"] = s.get("onscreen") or ""
        s["start"] = round(float(s["start"]) + offset, 1)
        s["end"] = round(min(float(s["end"]), length) + offset, 1)
    return segments


def transcribe_span(video: Path, d: Path, a: float, b: float, model: str, energy: list[int],
                    prompt: str, upload: str, thinking: str = "") -> list[dict]:
    """A stretch of the video, asked again with some temperature and then halved
    when the answer is unusable (drifting timestamps, JSON cut off: a real lesson recording,
    lesson4part3)."""
    clip = cut_clip(video, d / upload, a, b)
    for temperature in (0, 0.4):
        try:
            return transcribe_clip(clip, a, model, temperature, prompt, thinking)
        except BadTranscript as exc:
            print(f"  !! {mmss(a)}–{mmss(b)} unusable: {exc}")
    if b - a < 60:
        raise SystemExit(f"{mmss(a)}–{mmss(b)} still unusable at {b - a:.0f}s.")
    mid = quiet_point(energy, (a + b) / 2, (b - a) / 6)
    print(f"  splitting at {mmss(mid)}")
    return (transcribe_span(video, d, a, mid, model, energy, prompt, upload, thinking)
            + transcribe_span(video, d, mid, b, model, energy, prompt, upload, thinking))


def transcriber_for(asked: str) -> str:
    """Which engine transcribes: the one asked for, or for "auto" Gemini when there is a key."""
    if asked not in TRANSCRIBERS:
        raise SystemExit(f"No transcriber {asked!r}: one of {', '.join(TRANSCRIBERS)}.")
    if asked == "auto":
        return "gemini" if gemini.has_key() else "whisper"
    return asked


def stage_transcribe(video: Path, d: Path, start_at: float, model: str, until: float,
                     out: str = "02-transcript.json", prompt: str = "", upload: str = "02-upload.mp4",
                     thinking: str = "", transcriber: str = "auto", sounds: list[list[float]] | None = None,
                     whisper_model: str = whisper.MODEL) -> list[dict]:
    """The screencast's transcript; `yt` passes its own file names, prompt and thinking level, a .wav
    upload, and the sound it measured (whisper.cpp hears only that). With "auto", a window Gemini can't
    be reached for, and every one after it, goes to whisper.cpp; each segment says which wrote it."""
    path = d / out
    if path.exists():
        print("[transcribe] done already")
        return load(path)
    duration = probe_duration(video)
    end = min(until or duration, duration)
    engine = transcriber_for(transcriber)
    if engine == "whisper":
        whisper.binary()
        whisper.ensure_model(whisper_model)
    by = model if engine == "gemini" else f"whisper.cpp {whisper_model}, on this Mac"
    print(f"[transcribe] {mmss(start_at)}–{mmss(end)} with {by}")
    if transcriber == "auto" and engine == "whisper":
        print("  no Gemini key: transcribed on this Mac")
    energy = loudness_profile(video)
    bounds = window_bounds(energy, start_at, end)
    if len(bounds) > 2:
        print(f"  {len(bounds) - 1} windows, cut at " + ", ".join(mmss(b) for b in bounds[1:-1]))
    segments = []
    for i, (a, b) in enumerate(zip(bounds, bounds[1:])):
        print(f"  part {i + 1} of {len(bounds) - 1}: {mmss(a)}–{mmss(b)}")  # the API's progress (api.PART)
        if engine == "gemini":
            try:
                got = transcribe_span(video, d, a, b, model, energy, prompt or transcribe_prompt(), upload, thinking)
                segments += [{**s, "by": "gemini"} for s in got]
                continue
            except gemini.UNREACHABLE as exc:
                if transcriber != "auto":
                    raise
                why = (str(exc).splitlines() or [type(exc).__name__])[0][:100]
                print(f"  !! Gemini can't be reached ({why}): "
                      f"whisper.cpp on this Mac from {mmss(a)}")
                engine = "whisper"
                whisper.binary()
                if whisper.ensure_model(whisper_model):
                    print(f"[transcribe] {mmss(a)}–{mmss(end)} with whisper.cpp {whisper_model}, on this Mac")
        if sounds is None:
            sounds = whisper.find_sounds(video, end)
        segments += whisper.transcribe(video, a, b, sounds, d, whisper_model)
    (d / upload).unlink(missing_ok=True)
    for i, s in enumerate(segments):
        s["id"] = i
    save(path, segments)
    print(f"  {len(segments)} segments, {sum(len(s['text']) for s in segments)} characters, transcribed by "
          + " and ".join(sorted({s['by'] for s in segments})) if segments else "  no speech heard")
    return segments


# --------------------------------------------------------------------------
# 3. the code words
# --------------------------------------------------------------------------

def apply_codewords(segments: list[dict]) -> dict:
    """Each segment gets a role: "learner" (may reach the learner), "code" (a code
    word, never shown) or "cut" (with the reason). Segment-sized: "cut that" and
    "say that again" drop the one learner segment before them."""
    out, notes, markers, flags = [], [], [], []
    off_since = None
    for s in segments:
        s = dict(s, role="learner")
        found = codewords.spot(s["text"])
        code = found["code"] if found else None
        at = f"#{s['id']} {mmss(s['start'])}"
        if found:
            s["role"], s["code"] = "code", code
            if found["before"] or found["rest"]:
                flags.append(f"{at}: \"{code}\" is not in a segment of its own, so its clip boundary is the "
                             f"segment's: check that the learner never hears it")
        if off_since is not None:
            if code == "on_record":
                off_since = None
            elif s["role"] == "learner":
                s["role"], s["why"] = "cut", "off the record"
            out.append(s)
            continue
        if code == "off_record":
            off_since = s["start"]
        elif code == "on_record":
            flags.append(f"{at}: \"back on the record\" without \"off the record\" before it")
        elif code in ("cut_that", "say_again"):
            before = next((p for p in reversed(out) if p["role"] == "learner"), None)
            if before:
                before["role"], before["why"] = "cut", code.replace("_", " ")
            else:
                flags.append(f"{at}: \"{code}\" with nothing before it to drop")
        elif code == "note":
            notes.append({"at": s["start"], "text": found["payload"]})
        elif code:
            marker = {"at": s["start"], "code": code, "segment": s["id"]}
            if found.get("payload"):
                marker["payload"] = found["payload"]
            markers.append(marker)
        out.append(s)
    if off_since is not None:
        flags.append(f"\"off the record\" at {mmss(off_since)} never closed: everything after it is cut")
    return {"segments": out, "notes": notes, "markers": markers, "flags": flags}


def stage_codewords(d: Path, segments: list[dict], start_at: float) -> dict:
    path = d / "03-ingest.json"
    if path.exists():
        print("[codewords] done already")
        return load(path)
    print("[codewords]")
    result = {"start_at": start_at, **apply_codewords(segments)}
    save(path, result)
    roles = [s["role"] for s in result["segments"]]
    print(f"  {roles.count('learner')} learner segments, {roles.count('code')} code words, {roles.count('cut')} cut")
    for m in result["markers"]:
        print(f"  {mmss(m['at'])}  {m['code']}" + (f": {m['payload']}" if m.get("payload") else ""))
    for n in result["notes"]:
        print(f"  {mmss(n['at'])}  note: {n['text']}")
    for f in result["flags"]:
        print(f"  !! {f}")
    return result


def ingest(video: str, slug: str = "", whisper_model: str = WHISPER_MODEL, model: str = TRANSCRIBE_MODEL,
           start_at: float | None = None, until: float = 0.0, transcriber: str = "auto") -> None:
    if start_at is None or start_at > 1:
        whisper.binary()  # the preamble is always heard on this Mac
    source = Path(video).expanduser().resolve()
    d = workdir(slug or source.stem)
    print(f"ingest {source.name} -> {rel(d)}/")
    pre = stage_preamble(source, d, whisper_model, start_at)
    segments = stage_transcribe(source, d, pre["start_at"], model, until, transcriber=transcriber,
                                whisper_model=whisper_model)
    stage_codewords(d, segments, pre["start_at"])
