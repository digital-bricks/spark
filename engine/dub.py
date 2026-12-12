"""dub: the final video in another language, ported from an earlier
dubbing tool by the same author.

    python3 -m engine dub <slug> [--lang fr] [--until 60] [--again]
        the script: what the viewer hears, in the final's time, timed again on the final's own sound and
        translated; then it STOPS, for the creator (and Claude) to read and correct the lines
    python3 -m engine dub-speak <slug> [--lang fr] [--voice Charon] [--revoice]
        the script voiced, assembled into one track on the final's timeline, and put on the final

What differs from that tool:
  - No transcription of its own. The project's transcript (ingest.py) already says what is narration and what is
    demonstration audio ("keep") and what is on screen ("onscreen"), so the script is that transcript through the
    cut, as the captions are (publish.kept_words): no second call to Gemini, no video uploaded.
  - It dubs the final, the video the creator approved, not the recording: the final's own sound is what the lines
    are timed on (retime, splitwaits, speech_starts) and what demonstration audio is kept from.
  - French is no longer wired in: the language pair is the transcript's language and `--lang` (LANGUAGES: English
    and French both ways first), and the prompts, the length budget and the narrator's style follow it.
  - A changed line is voiced again by itself: tts/spoken.json keeps the text each clip was made from, so there is
    no `--only`. The `export` of Markdown transcripts and `mux --from/--until` are not ported.
  - The narrator: one voice per creator (the settings' dub_voice), recorded per project and language at the first
    `dub-speak` (tts/voice.json); another is refused unless `--revoice` drops the clips.

In the project, dub-<lang>/ (a folder, so the project's file list keeps to what was made):
  00-source.json   the final it was made from (size and time) and the cut's print: a final made again is another dub
  01-lines.json    what the viewer hears, line by line, in the final's time: the transcript through the cut
  01-original.wav  the final's sound, mono 24 kHz, as the voice comes back
  01-timing.json   the final's sound cut at its pauses and each phrase transcribed (retime)
  02-script.json   THE REVIEW STOP: each line's time, what is heard ("heard"), what the voice says ("dub"), its
                   budget in characters, "keep" (demonstration audio: the final's own sound) and "mute" (silence)
  tts/             one clip per line (seg-NNN.wav), the voice (voice.json), the text each clip says (spoken.json)
  03-audio.wav     the dubbed track, the final's length; 03-placed.json where each line went and at what speed
and beside the final: <slug>.<lang>.mp4 (the final with the dubbed sound), <slug>.<lang>.m4a (the sound alone, for
YouTube's audio tracks), <slug>.<lang>.srt and .vtt (captions of what the voice says, where it says it, written to
be read: subs.py's repair), and with --burn <slug>.<lang>.subtitled.mp4 (those captions drawn on the picture,
for where captions can't be uploaded).
"""

import array
import base64
import concurrent.futures
import difflib
import io
import json
import re
import shutil
import subprocess
import wave
from pathlib import Path

from . import gemini, publish
from .ingest import WORK, load, mmss, rel, save, write

TRANSLATE_MODEL = "gemini-3.1-pro-preview"
TTS_MODEL = "gemini-3.1-flash-tts-preview"
ALIGN_MODEL = "gemini-3.5-flash"   # places and checks the cuts in a grouped TTS take; times the final's phrases

# The languages a dub goes between, EN↔FR first. Each: its name in a prompt, its ISO 639-2 code (an
# MP4's audio track), and the pace of clear narration in characters a second (French measured on LangueXpert's 35
# Transfer videos; English assumed at ~150 words a minute, not measured).
LANGUAGES = {"en": ("English", "eng", 15.0), "fr": ("French", "fra", 14.5)}
# How much longer the target runs than the same source: English → French measured at ~25% (the earlier tool); French → English
# assumed shorter, not measured.
EXPANSION = {("en", "fr"): 1.25, ("fr", "en"): 0.85}
# Gemini's 30 prebuilt voices (AI Studio's speech page, 2026-10-09).
VOICES = ("Zephyr", "Puck", "Charon", "Kore", "Fenrir", "Leda", "Orus", "Aoede", "Callirrhoe", "Autonoe", "Enceladus",
          "Iapetus", "Umbriel", "Algieba", "Despina", "Erinome", "Algenib", "Rasalgethi", "Laomedeia", "Achernar",
          "Alnilam", "Schedar", "Gacrux", "Pulcherrima", "Achird", "Zubenelgenubi", "Vindemiatrix", "Sadachbia",
          "Sadaltager", "Sulafat")
VOICE = "Charon"
STYLE = ("Read this {language} text in a warm, steady voice, like a trainer walking someone through their screen: "
         "a clear pace, friendly, never over-emphatic.")

SAMPLE_RATE = 24000          # Gemini TTS output rate
MAX_TEMPO = 1.30             # beyond this, sped-up speech stops sounding natural
SPEECH_FLOOR = 0.12          # share of loud-speech level above which the recording counts as speaking
MAX_DELAY = 2.0              # seconds a line may start after its moment before it is flagged
SEGMENT_GAP = 0.08           # seconds of breathing room kept between lines
KEEP_FADE = 0.03             # fade at each edge of a clip or of kept audio pasted into the dub
MAX_GAIN = 4.0               # at most +12 dB when levelling a clip
SILENCE_FLOOR = 300          # samples below this are pauses, left out of level matching
VERIFY_MATCH = 0.75          # each split piece, and its first and last words, must match its line this well
GROUP_SIZE = 16              # lines voiced per TTS request (~100 s), then split at the pauses
TTS_SPACING = 7.0            # seconds between speech requests: stays under 10 a minute
MAX_SPLIT_FAILURES = 8       # per run: wasted takes (no usable piece) before stopping to save the quota
WAIT = 2.5                   # seconds of silence inside a line that make it two (splitwaits)
TRANSLATE_BATCH = 25         # lines per translation call
NARRATION_LEVEL = 32768 * 10 ** (-18 / 20)  # −18 dBFS speech RMS, for every clip of every video


def folder(d: Path, lang: str) -> Path:
    return d / f"dub-{lang}"


def language(code: str) -> str:
    return LANGUAGES[code][0]


def run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed:\n{proc.stderr[-2000:]}")


def budget_for(heard: str, slot: float, pair: tuple[str, str]) -> int:
    """Characters of the dub a line can carry: the tighter of the time slot at the target's pace and the natural
    expansion from the source, with a floor so short lines stay translatable (the earlier tool: budget_for)."""
    natural = len(heard) * EXPANSION.get(pair, 1.15)
    timed = slot * LANGUAGES[pair[1]][2]
    return max(int(len(heard) * 0.95), int(min(natural, timed)))


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", " ", text.lower()).strip()


def _match(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def wav_bytes(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def write_wav(path: Path, pcm: bytes) -> None:
    part = path.with_name(path.name + ".part")
    part.write_bytes(wav_bytes(pcm))
    part.replace(path)


def read_wav(path: Path) -> bytes:
    with wave.open(str(path), "rb") as w:
        assert w.getframerate() == SAMPLE_RATE and w.getnchannels() == 1
        return w.readframes(w.getnframes())


def heard_text(pcm: bytes, prompt: str) -> str:
    """What a model hears in a stretch of sound; "" when it can't say."""
    try:
        resp = gemini.generate(ALIGN_MODEL, [
            {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wav_bytes(pcm)).decode()}},
            {"text": prompt}], config={"temperature": 0}, timeout=120)  # a hung answer is retried, not waited on
        text = gemini.first_text(resp).strip()
        # It sometimes prefixes its answer with a stray "thought" line.
        return text.split("\n", 1)[1] if text.lower().startswith("thought\n") else text
    except RuntimeError:
        return ""


def energy_of(samples: array.array) -> list[float]:
    """Loudness per 0.1 s."""
    step = SAMPLE_RATE // 10
    return [sum(abs(v) for v in samples[i:i + step:8]) / (step / 8) for i in range(0, len(samples) - step, step)]


# --------------------------------------------------------------------------
# 1. the script: what the viewer hears, through the cut, in the final's time
# --------------------------------------------------------------------------

def lines_of(found: list[dict], pieces: list[dict]) -> list[dict]:
    """The transcript's lines as the final plays them: each segment the viewer hears (code words and cut takes
    left out), from its first word the cut keeps to its last, in the final video's time. A segment the cut goes
    through becomes a line on each side of the cut; one played twice (the teaser) is dubbed twice. Words are
    placed as the captions place them (publish.kept_words)."""
    heard, at, run_ = [], 0.0, 0
    for i, p in enumerate(pieces):
        if i and abs(p["start"] - pieces[i - 1]["end"]) > publish.SAME:
            run_ += 1
        speed = p.get("speed", 1.0)
        for s in found:
            if s.get("role", "learner") != "learner":
                continue
            for w in publish.words(s):
                if p["start"] <= (w["start"] + w["end"]) / 2 < p["end"]:
                    heard.append((s, run_, at + (max(w["start"], p["start"]) - p["start"]) / speed,
                                  at + (min(w["end"], p["end"]) - p["start"]) / speed, w["text"]))
        at += publish.length(p)
    out = []
    for s, r, a, b, text in heard:
        if out and out[-1]["segment"] == s.get("id") and out[-1]["run"] == r:
            out[-1]["end"] = round(b, 2)
            out[-1]["heard"] += " " + text
        else:
            out.append({"id": len(out), "segment": s.get("id"), "run": r, "start": round(a, 2), "end": round(b, 2),
                        "heard": text, "lang": s.get("lang", ""), "keep": s.get("keep") is True,
                        "onscreen": s.get("onscreen", "")})
    return out


def source_language(lines: list[dict]) -> str:
    said = [x["lang"] for x in lines if not x["keep"] and x["lang"]]
    return max(set(said), key=said.count) if said else ""


def final_print(final: Path) -> dict:
    found = final.stat()
    return {"size": found.st_size, "mtime": int(found.st_mtime)}


def check_final(d: Path) -> tuple[dict, dict, Path]:
    """The project's signals, cut list and final, refused unless the final is of the cut as it stands."""
    from .yt import whole_graph
    signals, edit = load(d / "01-signals.json"), load(d / "04-edit.json")
    final, record = d / f"{d.name}.mp4", d / f"{d.name}-filter.txt"
    if not final.exists():
        raise SystemExit("No final video yet: a dub is made from the final (made after the creator's yes to the draft).")
    if not record.exists() or record.read_text() != whole_graph(signals, edit, False):
        raise SystemExit("The cut list has changed since the final was rendered: render the final again first.")
    return signals, edit, final


def stale(d: Path, lang: str) -> str | None:
    """Why the dub in dub-<lang>/ is not of the final as it stands, or None."""
    src = folder(d, lang) / "00-source.json"
    final = d / f"{d.name}.mp4"
    if not src.exists():
        return None
    if not final.exists():
        return "the final it was made from is gone"
    if json.loads(src.read_text())["final"] != final_print(final):
        return "the final has been rendered again since"
    return None


def original_audio(dd: Path, final: Path) -> bytes:
    """The final's own sound, on the dub's sample format."""
    path = dd / "01-original.wav"
    if not path.exists():
        part = path.with_name("01-original.part.wav")
        run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(final), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE),
             "-c:a", "pcm_s16le", str(part)])
        part.replace(path)
    return read_wav(path)


# --------------------------------------------------------------------------
# 2. retime: every line given the time its first words are said in the final
# --------------------------------------------------------------------------

def phrase_chunks(energy: list[float], floor: float) -> list[tuple[float, float]]:
    """Stretches of speech, cut at real pauses, about 2–8 s each, in seconds. Times come from the waveform, not
    from a model."""
    regions, k = [], 0
    while k < len(energy):
        if energy[k] > floor:
            j = k
            quiet = 0
            while j < len(energy) and quiet < 4:  # a pause of 0.4 s ends a region
                quiet = quiet + 1 if energy[j] <= floor else 0
                j += 1
            regions.append([k, j - quiet])
            k = j
        else:
            k += 1
    chunks = []
    for r0, r1 in regions:
        if chunks and r1 - chunks[-1][0] <= 80 and r0 - chunks[-1][1] < 15:
            chunks[-1][1] = r1  # merge short neighbours up to 8 s
        else:
            chunks.append([r0, r1])
    out = []
    for c0, c1 in chunks:
        while c1 - c0 > 100:  # continuous speech: cut at the quietest frame mid-way
            mid = min(range(c0 + 40, c1 - 40), key=lambda f: energy[f])
            out.append((c0 / 10, mid / 10))
            c0 = mid
        out.append((c0 / 10, c1 / 10))
    return [(a, b) for a, b in out if b - a >= 0.3]


def fine_timing(original: bytes) -> list[dict]:
    """Speech with times measured on the sound itself. Model timestamps drift (up to 6% over five-minute windows,
    the earlier tool), so the sound is cut at its real pauses into short phrases, whose times are exact, and each phrase is
    transcribed on its own; transcribed together, words drift between neighbouring clips."""
    energy = energy_of(array.array("h", original))
    if not energy:
        return []
    floor = sorted(energy)[int(len(energy) * 0.9)] * SPEECH_FLOOR
    chunks = phrase_chunks(energy, floor)
    prompt = "Transcribe this audio verbatim, in the language spoken. Output only the words spoken, or nothing."
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        texts = list(pool.map(lambda c: heard_text(original[int(c[0] * SAMPLE_RATE) * 2:int(c[1] * SAMPLE_RATE) * 2],
                                                   prompt), chunks))
    return [{"start": a, "end": b, "text": t} for (a, b), t in zip(chunks, texts) if t.strip()]


def retime(lines: list[dict], timing: list[dict], duration: float) -> list[dict]:
    """Each line moved to the time its first words are said (the earlier tool: stage_retime). Both transcripts are matched word
    by word; a match that breaks the order is dropped, and a line without one is placed between its anchored
    neighbours in proportion to the words said in between. Only the times move."""
    words, times = [], []
    for seg in timing:
        w = _norm(seg["text"]).split()
        for k, word in enumerate(w):
            words.append(word)
            times.append(seg["start"] + (seg["end"] - seg["start"]) * k / max(len(w), 1))
    line_words, first_word = [], {}
    for s in lines:
        w = _norm(s["heard"]).split()
        if w:
            first_word[s["id"]] = len(line_words)
        line_words += w
    where = {}
    for blk in difflib.SequenceMatcher(None, line_words, words, autojunk=False).get_matching_blocks():
        for k in range(blk.size):
            where[blk.a + k] = blk.b + k
    found, shifts = {}, []
    for s in lines:
        i = first_word.get(s["id"])
        # the line's first word, or failing that one of its next few words
        k = next((j for j in range(i, i + 4) if j in where), None) if i is not None else None
        if k is None:
            continue
        t = max(0.0, times[where[k]] - (k - i) * 0.35)  # back up ~0.35 s per word skipped
        found[s["id"]] = round(t, 2)
        shifts.append(t - s["start"])
    anchors, last = {}, -1.0
    for s in lines:
        t = found.get(s["id"])
        if t is not None and t > last + 0.3:
            anchors[s["id"]] = last = t
    if not anchors:
        print("  retime: nothing matched; the lines keep the cut's times")
        return lines
    sizes = [max(len(_norm(s["heard"]).split()), 1) for s in lines]
    starts, k = {}, 0
    while k < len(lines):
        if lines[k]["id"] in anchors:
            starts[lines[k]["id"]] = anchors[lines[k]["id"]]
            k += 1
            continue
        j = k
        while j < len(lines) and lines[j]["id"] not in anchors:
            j += 1
        t0 = starts[lines[k - 1]["id"]] if k else 0.0
        w0 = sizes[k - 1] if k else 0
        t1 = anchors[lines[j]["id"]] if j < len(lines) else duration
        span, done = sum(sizes[k:j]) + w0, w0
        for m in range(k, j):
            starts[lines[m]["id"]] = round(t0 + (t1 - t0) * done / span, 2)
            done += sizes[m]
        k = j
    order = [starts[s["id"]] for s in lines] + [duration]
    big = sorted(shifts, key=abs)
    print(f"  retime: {len(anchors)} of {len(lines)} lines matched on the final's sound; shift median "
          f"{big[len(big) // 2]:+.1f} s, largest {max(shifts, key=abs):+.1f} s")
    out = []
    for s, start, nxt in zip(lines, order, order[1:]):
        out.append({**s, "start": start,
                    "end": round(max(start + 0.5, min(nxt, start + max(s["end"] - s["start"], 0.5))), 2)})
    return out


# --------------------------------------------------------------------------
# 3. translate
# --------------------------------------------------------------------------

TRANSLATE_SYSTEM = """\
You translate the narration of a screencast tutorial from {source} into {target}, for a dub: a voice in {target} \
replaces the creator's on the same video. The creator shows their screen and talks the viewer through it.

Register and terminology:
- Keep the creator's register: as direct and as warm as they are, a person talking to the viewer, not marketing \
copy. {address}
- Keep the names of products, apps, websites and features as they are said.
- What is on the screen stays as it is written there: a button, menu item, field, message, file name, command or \
code the creator points at, clicks, types or reads out is said exactly as it appears. When a line carries \
"onscreen", that is the screen's wording: use it, never a translation of it.
- Never invent content. Translate what was said; do not add examples, caveats or explanations of your own.

This is a DUB. Each line replaces the original voice in a fixed time slot, so length is a hard constraint, not a \
preference:
- Respect each line's "budget" (maximum characters). Compress by choosing tighter phrasing, not by dropping meaning.
- Write for the ear: no abbreviations, no parentheses, no bullet syntax. Numbers and symbols spelled as they are \
spoken."""

ADDRESS = {"fr": "Address the viewer as « vous ».", "en": "Address the viewer as \"you\"."}


def translate(lines: list[dict], pair: tuple[str, str], until: float = 0.0) -> list[dict]:
    source, target = pair
    system = TRANSLATE_SYSTEM.format(source=language(source), target=language(target), address=ADDRESS.get(target, ""))
    out = []
    todo = [s for s in lines if not until or s["start"] < until]
    for i in range(0, len(todo), TRANSLATE_BATCH):
        chunk = todo[i:i + TRANSLATE_BATCH]
        payload = [{"id": s["id"], "heard": s["heard"], "seconds": round(max(0.8, s["end"] - s["start"]), 1),
                    "budget": budget_for(s["heard"], max(0.8, s["end"] - s["start"]), pair),
                    "onscreen": s["onscreen"]} for s in chunk if not s["keep"]]
        by_id = {}
        if payload:
            prompt = (f"Translate each line into {language(target)} for dubbing.\n"
                      'Return ONLY a JSON array of {"id": <int>, "dub": "<the line>"}.\n\n'
                      + json.dumps(payload, ensure_ascii=False, indent=2))
            resp = gemini.generate(TRANSLATE_MODEL, [{"text": prompt}], system=system,
                                   config={"responseMimeType": "application/json", "temperature": 0.2},
                                   fallback="gemini-3.5-flash")
            by_id = {r["id"]: r.get("dub", "") for r in gemini.parse_json(gemini.first_text(resp))}
        for s in chunk:
            dub = "" if s["keep"] else str(by_id.get(s["id"], "")).strip()
            if not dub and not s["keep"]:
                print(f"  !! line {s['id']} came back empty: left for a hand to fill")
            slot = max(0.8, s["end"] - s["start"])
            out.append({"id": s["id"], "start": s["start"], "end": s["end"], "heard": s["heard"], "dub": dub,
                        "onscreen": s["onscreen"], "keep": s["keep"], "mute": False,
                        "budget": budget_for(s["heard"], slot, pair), "chars": len(dub)})
        print(f"  lines {chunk[0]['id']}–{chunk[-1]['id']} translated")
    return out


def over_budget(script: list[dict]) -> list[dict]:
    return [s for s in script if not s["keep"] and not s.get("mute") and s["chars"] > s["budget"] * 1.15]


def chosen(name: str, default: str) -> str:
    """A dub setting the creator saved (settings.py: dub_lang, dub_voice), else the default."""
    from .settings import saved
    return saved(WORK).get(name) or default


def dub(slug: str, lang: str = "", until: float = 0.0, again: bool = False) -> None:
    """The script, up to the review stop."""
    lang = lang or chosen("dub_lang", "fr")
    d = WORK / slug
    dd = folder(d, lang)
    if lang not in LANGUAGES:
        raise SystemExit(f"No dub into {lang!r} yet: one of {', '.join(LANGUAGES)}.")
    signals, edit, final = check_final(d)
    if again and dd.exists():
        shutil.rmtree(dd)
        print(f"[dub] started again: dub-{lang}/ cleared")
    if why := stale(d, lang):
        raise SystemExit(f"This {language(lang)} dub was made from another final ({why}): start it again "
                         f"(--again; its script and clips go).")
    dd.mkdir(exist_ok=True)
    pieces = publish.timeline(edit)
    duration = publish.final_length(pieces)
    if not (dd / "00-source.json").exists():
        save(dd / "00-source.json", {"final": final_print(final), "cut": publish.fingerprint(pieces),
                                     "duration": round(duration, 3), "lang": lang})
    if (dd / "01-lines.json").exists():
        lines = load(dd / "01-lines.json")
    else:
        lines = lines_of(publish.segments(d), pieces)
        if not lines:
            raise SystemExit("The cut keeps nothing the viewer hears: nothing to dub.")
        save(dd / "01-lines.json", lines)
    pair = (source_language(lines), lang)
    if pair[0] == lang:
        raise SystemExit(f"The video is in {language(lang)} already.")
    if pair[0] not in LANGUAGES:
        raise SystemExit(f"The video is in {pair[0]!r}: a dub goes between {' and '.join(map(language, LANGUAGES))} "
                         f"for now.")
    print(f"[dub] {language(pair[0])} → {language(lang)}: {len(lines)} lines, "
          f"{sum(s['keep'] for s in lines)} kept as heard (demonstration audio)")
    if (dd / "02-script.json").exists():
        print("[dub] the script is written already: read it and correct it, then dub-speak")
        return
    original = original_audio(dd, final)
    if not (dd / "01-timing.json").exists():
        print("[retime] the final's sound cut at its pauses, each phrase transcribed…")
        # A test dub (--until) times only what it translates, and a little after for the last line's words.
        heard = original[:int((until + 30) * SAMPLE_RATE) * 2] if until else original
        save(dd / "01-timing.json", fine_timing(heard))
    timed = retime(lines, load(dd / "01-timing.json"), duration)
    print(f"[translate] {len(timed)} lines" + (f", those before {mmss(until)}" if until else ""))
    script = translate(timed, pair, until)
    save(dd / "02-script.json", script)
    over = over_budget(script)
    print(f"[review] the script waits for a read: dub-{lang}/02-script.json, then dub-speak")
    for s in over[:10]:
        print(f"  #{s['id']:<3} {s['chars']}/{s['budget']} characters, well over its budget: {s['dub'][:70]}")


# --------------------------------------------------------------------------
# 4. splitwaits: a line that spans a wait becomes two lines
# --------------------------------------------------------------------------

SPLIT_PROMPT = """\
A presenter's narration was dubbed into {target} as one line, but in the recording the presenter pauses partway \
through (waiting for something to appear on screen). Divide the {target} line at the point that matches the pause.

Said before the pause: {a}
Said after the pause: {b}
{target} line: {dub}

Return ONLY JSON: {{"before": "...", "after": "..."}}. Use the {target} words exactly as given, in order, every \
word in one part or the other; fix only the capital letter at the start of "after". If everything belongs before \
the pause, "after" is ""."""


def speech_starts(script: list[dict], original: bytes) -> list[dict]:
    """Each line moved later to where the speech actually starts, past half a second of real silence (the earlier tool: a
    transcript folds a silence into the start of the next line, and the dub announced what was not on screen
    yet). Lines only ever move later, inside their own span."""
    energy = energy_of(array.array("h", original))
    if not energy:
        return script
    floor = sorted(energy)[int(len(energy) * 0.9)] * SPEECH_FLOOR
    out, moved = [], []
    for s in script:
        if s["keep"] or s.get("mute"):
            out.append(s)
            continue
        k, stop = int(s["start"] * 10), min(int(s["end"] * 10), len(energy) - 5)
        while k < stop - 5 and not (energy[k] > floor and sum(v > floor for v in energy[k:k + 5]) >= 3):
            k += 1
        shift = k / 10 - s["start"]
        if shift >= 0.5 and k < stop - 5:
            s = {**s, "start": round(k / 10, 2)}
            moved.append(shift)
        out.append(s)
    if moved:
        print(f"  {len(moved)} lines moved to where the speech begins "
              f"(median {sorted(moved)[len(moved) // 2]:.1f} s, largest {max(moved):.1f} s)")
    return out


def internal_waits(script: list[dict], original: bytes, minimum: float) -> list[tuple[dict, float, float]]:
    """(line, wait start, speech resumes) for each dubbed line whose sound holds a silence of at least `minimum`
    seconds between two bits of speech."""
    energy = energy_of(array.array("h", original))
    if not energy:
        return []
    floor = sorted(energy)[int(len(energy) * 0.9)] * SPEECH_FLOOR
    found = []
    for s, nxt in zip(script, script[1:] + [None]):
        if s["keep"] or s.get("mute") or s.get("waits") == s["dub"]:
            continue
        a, b = int(s["start"] * 10), int(min(s["end"], nxt["start"] if nxt else s["end"]) * 10)
        best, at, quiet, spoke = 0, None, 0, False
        for k in range(a, min(b, len(energy))):
            if energy[k] > floor:
                if spoke and quiet > best:
                    best, at = quiet, k - quiet
                spoke, quiet = True, 0
            else:
                quiet += 1
        if best / 10 >= minimum:
            found.append((s, at / 10, (at + best) / 10))
    return found


def splitwaits(dd: Path, script: list[dict], original: bytes, target: str) -> list[dict]:
    """Every line that spans a wait split in two at it, each half starting where the presenter speaks: one line
    over "let's send that prompt … so Claude has made the texts" announced what was not on screen yet (the earlier tool). The
    halves of what is heard are transcribed from the final, a model divides the dub to match, and a clip already
    made is cut with the same checked splitter as a grouped take. A line looked at keeps "waits" (its dub then),
    so it is not asked about again."""
    waits = internal_waits(speech_starts(script, original), original, WAIT)
    if not waits:
        return script
    print(f"[splitwaits] {len(waits)} line(s) span a wait of {WAIT:g} s or more")
    by_id = {s["id"]: s for s in script}
    next_id = max(s["id"] for s in script) + 1
    prompt = "Transcribe this audio verbatim, in the language spoken. Output only the words spoken."
    for line, t1, t2 in waits:
        s = by_id[line["id"]]
        s["waits"] = s["dub"]
        nxt = next((x["start"] for x in script if x["start"] > line["start"]), s["end"])
        a = heard_text(original[int(line["start"] * SAMPLE_RATE) * 2:int(t1 * SAMPLE_RATE) * 2], prompt)
        b = heard_text(original[int(t2 * SAMPLE_RATE) * 2:int(max(t2 + 0.5, min(s["end"], nxt)) * SAMPLE_RATE) * 2],
                       prompt)
        try:
            resp = gemini.generate(ALIGN_MODEL, [{"text": SPLIT_PROMPT.format(target=language(target), a=a, b=b,
                                                                              dub=s["dub"])}],
                                   config={"responseMimeType": "application/json", "temperature": 0}, timeout=120)
            parts = gemini.parse_json(gemini.first_text(resp))
            before, after = parts["before"].strip(), parts["after"].strip()
        except (RuntimeError, ValueError, KeyError, AttributeError, TypeError):
            print(f"  #{s['id']}: could not divide the line: left as it is")
            continue
        if not after:
            continue
        if not before:
            s.update({"start": round(t2, 2), "heard": b})  # the sound before the wait was not this line
            print(f"  #{s['id']}: all of it comes after the wait: moved to {mmss(t2)}")
            continue
        if _match(_norm(before + " " + after), _norm(s["dub"])) < 0.95:
            print(f"  #{s['id']}: the divided line no longer matches it: left as it is")
            continue
        new = {**s, "id": next_id, "start": round(t2, 2), "heard": b, "dub": after, "chars": len(after),
               "waits": after}
        s.update({"end": round(t1, 2), "heard": a, "dub": before, "chars": len(before), "waits": before})
        script.insert(script.index(s) + 1, new)
        clip = dd / "tts" / f"seg-{s['id']:03d}.wav"
        pieces = split_at_pauses(read_wav(clip), [before, after], target) if clip.exists() else None
        spoken = spoken_record(dd)
        if pieces and all(pieces):
            for seg, pcm, said in zip((s["id"], next_id), pieces, (before, after)):
                write_wav(dd / "tts" / f"seg-{seg:03d}.wav", pcm)
                spoken[str(seg)] = said
            print(f"  #{s['id']} split at {mmss(t1)}–{mmss(t2)}, its clip cut in two")
        else:
            clip.unlink(missing_ok=True)
            spoken.pop(str(s["id"]), None)
            print(f"  #{s['id']} split at {mmss(t1)}–{mmss(t2)}, both halves to voice")
        if (dd / "tts").exists():
            write(dd / "tts" / "spoken.json", spoken)
        print(f"      before: {before}\n      after: {after}")
        next_id += 1
    return script


# --------------------------------------------------------------------------
# 5. speak: the script voiced, several lines a request, split and checked
# --------------------------------------------------------------------------

def spoken_record(dd: Path) -> dict:
    path = dd / "tts" / "spoken.json"
    return json.loads(path.read_text()) if path.exists() else {}


_last_tts = 0.0


def tts_request(text: str, voice: str, style: str) -> bytes:
    # Paced under the 10-a-minute limit: a refused request seems to count against the daily cap too (the earlier tool).
    import time
    global _last_tts
    time.sleep(max(0.0, _last_tts + TTS_SPACING - time.monotonic()))
    _last_tts = time.monotonic()
    resp = gemini.generate(TTS_MODEL, [{"text": f"{style}\n\n{text}"}], config={
        "responseModalities": ["AUDIO"],
        "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
    }, timeout=180, retries=8)  # hangs retried; the day's quota stops the job (gemini.DailyQuota)
    return gemini.first_audio(resp)


def silences_in(samples: array.array, frame: int) -> tuple[list[tuple[int, int]], float]:
    """Silent stretches (start, end) in frames, inside the recording, and the loudness floor used to find them."""
    energy = [sum(abs(v) for v in samples[i:i + frame:4]) / (frame / 4)
              for i in range(0, len(samples) - frame + 1, frame)]
    floor = sorted(energy)[int(len(energy) * 0.9)] * 0.06 if energy else 0
    found, k = [], 0
    while k < len(energy):
        if energy[k] < floor:
            j = k
            while j < len(energy) and energy[j] < floor:
                j += 1
            if k > 0 and j < len(energy):  # leading and trailing silence are not joins
                found.append((k, j))
            k = j
        else:
            k += 1
    return found, floor


ALIGN_PROMPT = """\
This {language} recording reads the numbered lines below, in order, with a pause between lines. For each pair of \
consecutive lines, give the time in seconds at which the narrator finishes the earlier line and the time at which \
they start the next one, to one decimal place. Return ONLY a JSON array of [end, start] pairs, one per join, in \
order: {joins} pairs.

"""


def choose_joins(gaps: list[tuple[float, float]], expected: list[float], span: float) -> list[float] | None:
    """One pause per join, in order, all chosen together: each scores for its length and loses for its distance
    from where its join is expected, so one wrong cut does not drag the rest after it (the earlier tool)."""
    n, m = len(expected), len(gaps)
    if m < n:
        return None
    reach = max(2.5, span / (n + 1) * 0.6)
    neg = float("-inf")
    best = [[neg] * m for _ in range(n)]
    back = [[-1] * m for _ in range(n)]
    for k in range(n):
        for g, (g0, g1) in enumerate(gaps):
            dist = abs((g0 + g1) / 2 - expected[k])
            if dist > reach:
                continue
            gain = (g1 - g0) - 0.25 * dist
            if k == 0:
                best[k][g] = gain
            else:
                prev = max(((best[k - 1][h], h) for h in range(g) if best[k - 1][h] > neg), default=None)
                if prev:
                    best[k][g], back[k][g] = prev[0] + gain, prev[1]
    end = max(range(m), key=lambda g: best[n - 1][g])
    if best[n - 1][end] == neg:
        return None
    picks, g = [], end
    for k in range(n - 1, -1, -1):
        picks.append(g)
        g = back[k][g]
    return [(gaps[g][0] + gaps[g][1]) / 2 for g in reversed(picks)]


def trim_silence(samples: array.array, floor: float, frame: int) -> array.array:
    """Silence dropped at both ends, 60 ms kept so the speech does not start abruptly."""
    def loud(i):
        chunk = samples[i:i + frame:4]
        return chunk and sum(abs(v) for v in chunk) / len(chunk) >= floor
    first = next((i for i in range(0, len(samples), frame) if loud(i)), 0)
    last = next((i for i in range(len(samples) - frame, -1, -frame) if loud(i)), len(samples))
    pad = int(0.06 * SAMPLE_RATE)
    return samples[max(0, first - pad):min(len(samples), last + frame + pad)]


def split_at_pauses(pcm: bytes, texts: list[str], target: str) -> list[bytes | None] | None:
    """One recording of several lines cut back into one clip per line (the earlier tool). Where each join should fall comes
    from the narrator's steady pace and from an audio model asked where each line ends, averaged; the cuts go in
    the real pauses that best fit both, chosen together; and nothing is kept until a transcription of each piece
    matches its own line, its first and last words included. Returns a clip per line (None for a line to voice
    again), or None when no set of pauses fits."""
    samples = array.array("h", pcm)
    frame = SAMPLE_RATE // 50  # 20 ms
    found, floor = silences_in(samples, frame)
    if not found:
        print("    split refused: no pauses found")
        return None
    gaps = [(k * 0.02, j * 0.02) for k, j in found if (j - k) * 0.02 >= 0.2]
    stop = len(samples) / SAMPLE_RATE
    total, run_, paced = sum(len(t) for t in texts), 0, []
    for t in texts[:-1]:
        run_ += len(t)
        paced.append(stop * run_ / total)
    expected = paced
    try:
        resp = gemini.generate(ALIGN_MODEL, [
            {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wav_bytes(pcm)).decode()}},
            {"text": ALIGN_PROMPT.format(language=language(target), joins=len(texts) - 1)
                     + "\n".join(f"{n + 1}. {t}" for n, t in enumerate(texts))}],
            config={"responseMimeType": "application/json", "temperature": 0}, timeout=120)
        joins = [(float(e) + float(s)) / 2 for e, s in gemini.parse_json(gemini.first_text(resp))]
        if len(joins) == len(paced):
            expected = [(a + b) / 2 for a, b in zip(paced, joins)]
    except (RuntimeError, ValueError, TypeError):
        pass  # the pace alone still places the cuts
    cut_times = choose_joins(gaps, expected, stop)
    if cut_times is None:
        print("    split refused: no set of pauses fits the lines")
        return None
    cuts = [0] + [int(t * SAMPLE_RATE) for t in cut_times] + [len(samples)]
    pieces = [trim_silence(samples[c0:c1], floor, frame) for c0, c1 in zip(cuts, cuts[1:])]
    prompt = f"Transcribe this {language(target)} audio verbatim. Output only the words spoken."
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        heard = list(pool.map(lambda p: heard_text(p.tobytes(), prompt), pieces))
    clips = []
    for n, (t, h, p) in enumerate(zip(texts, heard, pieces)):
        t, h = _norm(t), _norm(h)
        scores = (_match(t, h), _match(t[:20], h[:20]), _match(t[-20:], h[-20:]))
        if min(scores) < VERIFY_MATCH:
            print(f"    piece {n + 1} rejected: matched its line at {scores[0]:.2f} "
                  f"(start {scores[1]:.2f}, end {scores[2]:.2f})")
            clips.append(None)
        else:
            clips.append(p.tobytes())
    return clips


class Speaker:
    """One run of dub-speak: the voice, and how many takes were wasted."""

    def __init__(self, dd: Path, voice: str, style: str, target: str):
        self.tts, self.voice, self.style, self.target = dd / "tts", voice, style, target
        self.failures = 0
        self.spoken = spoken_record(dd)

    def keep(self, s: dict, pcm: bytes) -> None:
        write_wav(self.tts / f"seg-{s['id']:03d}.wav", pcm)
        self.spoken[str(s["id"])] = s["dub"]
        write(self.tts / "spoken.json", self.spoken)
        got, slot = len(pcm) / 2 / SAMPLE_RATE, s["end"] - s["start"]
        print(f"  #{s['id']:<3} {got:5.1f} s / slot {slot:4.1f} s" + ("  OVER" if got > slot * MAX_TEMPO else ""))

    def group(self, group: list[dict]) -> None:
        """Several consecutive lines voiced in one request and split apart (the earlier tool: one request a line hit the
        TTS model's 100-a-day cap; lines said together also share one delivery). Pieces that pass the check
        are kept, lines whose pieces fail are voiced again, and a group with no usable piece is halved."""
        texts = [s["dub"].strip() for s in group]
        try:
            pcm = tts_request(" [long pause] ".join(texts), self.voice, self.style)
            clips = split_at_pauses(pcm, texts, self.target) if len(group) > 1 else [pcm]
        except RuntimeError as exc:  # the preview sometimes answers with text, not audio
            if len(group) == 1 and "blockReason" in str(exc):
                print(f"  !! #{group[0]['id']} refused by Google's safety filter: reword it, then dub-speak again")
                return
            if len(group) == 1:
                raise
            print(f"  #{group[0]['id']}–{group[-1]['id']}: {str(exc).splitlines()[0][:80]}")
            clips = None
        if clips is None or not any(clips):  # a whole request wasted
            self.failures += 1
            if self.failures > MAX_SPLIT_FAILURES:
                raise SystemExit(f"{self.failures} takes gave no usable line: stopping before the day's speech "
                                 "quota goes on retries. The reasons are above.")
            half = len(group) // 2
            print(f"  #{group[0]['id']}–{group[-1]['id']} could not be split, halving")
            self.group(group[:half])
            self.group(group[half:])
            return
        redo = []
        for s, pcm in zip(group, clips):
            if pcm is None:
                redo.append(s)
            else:
                self.keep(s, pcm)
        run_ = []
        for s in redo + [None]:  # consecutive lines voiced again together
            if run_ and (s is None or s["id"] != run_[-1]["id"] + 1):
                print(f"  #{run_[0]['id']}–{run_[-1]['id']} voiced again")
                self.group(run_)
                run_ = []
            if s is not None:
                run_.append(s)


def speak(dd: Path, script: list[dict], voice: str, revoice: bool, target: str) -> None:
    tts = dd / "tts"
    record = tts / "voice.json"
    if revoice and tts.exists():
        shutil.rmtree(tts)
    tts.mkdir(exist_ok=True)
    # One voice for a video: the first run records it, and later runs (a line redone weeks later included) use it.
    if record.exists():
        used = json.loads(record.read_text())
        if voice and voice != used["voice"] and any(tts.glob("seg-*.wav")):
            raise SystemExit(f"This dub was voiced by {used['voice']}; {voice} for some lines only is refused. "
                             f"To voice it all again, revoice (its clips go).")
        voice, style = used["voice"], used["style"]
    else:
        voice = voice or chosen("dub_voice", VOICE)
        if voice not in VOICES:
            raise SystemExit(f"No voice {voice!r}: one of {', '.join(VOICES)}.")
        style = STYLE.format(language=language(target))
        write(record, {"voice": voice, "style": style})
    speaker = Speaker(dd, voice, style, target)
    # A line is voiced when it has no clip of what it says now: never voiced, or changed since.
    todo = lambda s: (s["dub"].strip() and not s["keep"] and not s.get("mute")
                      and not ((tts / f"seg-{s['id']:03d}.wav").exists() and speaker.spoken.get(str(s["id"])) == s["dub"]))
    runs, cur = [], []
    for s in script:
        if todo(s):
            cur.append(s)
        elif cur:
            runs.append(cur)
            cur = []
    runs.append(cur)
    count = sum(map(len, runs))
    print(f"[speak] {voice}: {count} line(s) to voice" + ("" if count else ", all voiced already"))
    groups = [cur[i:i + GROUP_SIZE] for cur in runs for i in range(0, len(cur), GROUP_SIZE)]
    for n, group in enumerate(groups, 1):  # a kept or muted line ends a run: a group never spans demonstration audio
        print(f"  part {n} of {len(groups)}: #{group[0]['id']}–{group[-1]['id']}")  # the API's progress (api.PART)
        speaker.group(group)


# --------------------------------------------------------------------------
# 6. assemble: one track on the final's timeline
# --------------------------------------------------------------------------

def fit(src: Path, dest: Path, tempo: float) -> None:
    """A clip sped up with ffmpeg's atempo, chained past its 2.0 cap."""
    filters, remaining = [], tempo
    while remaining > 2.0:
        filters.append("atempo=2.0")
        remaining /= 2.0
    filters.append(f"atempo={remaining:.4f}")
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-filter:a", ",".join(filters),
         "-ar", str(SAMPLE_RATE), "-ac", "1", str(dest)])


def speech_level(pcm: bytes | bytearray) -> float:
    """RMS of the audible samples only, so pauses do not drag it down; every 8th sample is plenty."""
    loud = [v for v in array.array("h", bytes(pcm))[::8] if abs(v) > SILENCE_FLOOR]
    return (sum(v * v for v in loud) / len(loud)) ** 0.5 if loud else 0.0


def leveled(pcm: bytes, target: float = NARRATION_LEVEL) -> bytes:
    """A clip brought to the narration level, short of clipping, with a short fade at both ends so a paste does
    not click: every TTS call comes back at its own loudness (−16 to −21 dBFS within one video, the earlier tool)."""
    samples = array.array("h", pcm)
    level, peak = speech_level(pcm), max(map(abs, samples), default=0)
    gain = target / level if level else 1.0
    gain = min(gain, MAX_GAIN, 32000 / peak if peak else gain)
    samples = array.array("h", (int(v * gain) for v in samples))
    n = min(int(KEEP_FADE * SAMPLE_RATE), len(samples) // 2)
    for k in range(n):
        samples[k] = int(samples[k] * k / n)
        samples[-1 - k] = int(samples[-1 - k] * k / n)
    return samples.tobytes()


def assemble(dd: Path, script: list[dict], original: bytes, duration: float) -> tuple[bytes, list[dict], list[str]]:
    """The track, where each line went, and what to look at (the earlier tool: stage_assemble). Each line starts where the
    speech starts, at the earliest; its slot runs to the next line, so a pause absorbs a longer dub; past that it
    is sped up to MAX_TEMPO at most, and a line still too long pushes the next one later rather than being cut.
    Demonstration audio ("keep") is the final's own sound, to the next line, put in last so it wins; "mute" is
    silence."""
    script = speech_starts(script, original)
    total = int(duration * SAMPLE_RATE)
    track = bytearray(total * 2)
    starts = [s["start"] for s in script]
    fitted = dd / "fitted"
    fitted.mkdir(exist_ok=True)
    warnings, spans, late, placed = [], [], [], []
    cursor = 0.0
    for i, s in enumerate(script):
        nxt = starts[i + 1] if i + 1 < len(starts) else duration
        if s.get("mute"):
            cursor = max(cursor, nxt)
            continue
        if s["keep"]:
            a = int(s["start"] * SAMPLE_RATE) * 2
            b = min(int(nxt * SAMPLE_RATE) * 2, total * 2, len(original))
            if b > a:
                spans.append((a, b))
                if cursor > a / 2 / SAMPLE_RATE + 0.05:
                    warnings.append(f"#{s['id']}: the audio kept here cuts off the last "
                                    f"{cursor - a / 2 / SAMPLE_RATE:.1f} s of the line before; shorten that line")
                cursor = max(cursor, b / 2 / SAMPLE_RATE)
            continue
        clip = dd / "tts" / f"seg-{s['id']:03d}.wav"
        if not s["dub"].strip():
            continue
        if not clip.exists():
            warnings.append(f"#{s['id']} has no voice yet: silent")
            continue
        place = max(s["start"], cursor + SEGMENT_GAP)
        slot = max(0.5, nxt - SEGMENT_GAP - place)
        pcm = read_wav(clip)
        tempo = 1.0
        if len(pcm) / 2 / SAMPLE_RATE > slot:
            tempo = min(len(pcm) / 2 / SAMPLE_RATE / slot, MAX_TEMPO)
            fit(clip, fitted / clip.name, tempo)
            pcm = read_wav(fitted / clip.name)
        pcm = leveled(pcm)
        offset = int(place * SAMPLE_RATE) * 2
        end = min(offset + len(pcm), total * 2)
        track[offset:end] = pcm[:end - offset]
        cursor = end / 2 / SAMPLE_RATE
        placed.append({"id": s["id"], "start": round(place, 3), "end": round(cursor, 3), "tempo": round(tempo, 3)})
        if place - s["start"] > 0.05:
            late.append(place - s["start"])
            if place - s["start"] > MAX_DELAY:
                warnings.append(f"#{s['id']} starts {place - s['start']:.1f} s after its moment (the lines before "
                                f"it run long): shorten them")
    if late:
        print(f"  {len(late)} lines start late to make room for the one before "
              f"(median {sorted(late)[len(late) // 2]:.1f} s, worst {max(late):.1f} s)")
    for a, b in spans:
        track[a:b] = leveled(original[a:b])
    return bytes(track), placed, warnings


# --------------------------------------------------------------------------
# 7. the dubbed final, its sound alone, and its captions
# --------------------------------------------------------------------------

# French numbers in words (the earlier tool's subs.py): what the voice needed, which reads better as digits.
UNITS = {"zéro": 0, "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "sept": 7,
         "huit": 8, "neuf": 9, "dix": 10, "onze": 11, "douze": 12, "treize": 13, "quatorze": 14, "quinze": 15,
         "seize": 16, "vingt": 20, "vingts": 20, "trente": 30, "quarante": 40, "cinquante": 50, "soixante": 60}
NUMBER = re.compile(r"\b(?:(?:%s|cents?|mille|et)(?:[ -]|\b))+" % "|".join(sorted(UNITS, key=len, reverse=True)),
                    re.IGNORECASE)


def value(words: list[str]) -> int | None:
    """French number words to their value: « quatre-vingt-dix-neuf » 99, « mille neuf cent cinquante-quatre » 1954.
    None when the words are not one number."""
    total, part = 0, 0
    for w in words:
        if w == "et":
            continue
        if w == "mille":
            total, part = total + max(part, 1) * 1000, 0
        elif w in ("cent", "cents"):
            part = max(part, 1) * 100
        elif w in UNITS:
            n = UNITS[w]
            if w.startswith("vingt") and part % 100 == 4:  # quatre-vingt
                part = part - 4 + 80
            elif part % 100 in (60, 80) and 10 <= n <= 19 or part % 10 == 0 and part % 100 and n < 10 \
                    or part % 100 == 0 and n < 100:
                part += n
            elif part % 100 == 60 and n < 10 or part % 100 == 80 and n < 10:
                part += n
            else:
                return None  # « deux trois » is two numbers
        else:
            return None
    return total + part


def digits(text: str) -> str:
    """French numbers the voice needed as words, as digits: « trente pour cent » 30 %, « en mille neuf cent
    cinquante-quatre » 1954. Under ten stays a word, as does a lone round word (« mille fois », « Quatre sur
    vingt »)."""
    def number(raw: str, end: int) -> str:
        lead = re.match(r"(?i)(?:et[ -])+", raw)  # « minutes et cinquante-neuf »: not the number's « et »
        if lead:
            return lead[0] + number(raw[lead.end():], end)
        body = raw.rstrip(" -")
        trail = re.search(r"(?i)(?:[ -]et)+$", body)  # « vingt et » before a word that is not a number
        if trail:
            body = body[:trail.start()]
        words = [w for w in re.split(r"[ -]", body.lower()) if w]
        n = value(words) if words else None
        percent = text[end:end + 10].startswith("pour cent")
        if n is None or n < 10 and not percent or len(words) == 1 and not percent and n % 10 == 0:
            return raw
        is_year = 1000 < n < 2100 and words[0] in ("mille", "deux")
        shown = str(n) if is_year or n < 1000 else f"{n:,}".replace(",", "\u202f")
        return shown + raw[len(body):]

    out = NUMBER.sub(lambda m: number(m[0], m.end()), text)
    out = re.sub(r"(\d) pour cent\b", "\\1\u00a0%", out)
    # A range or a score reads one way: « 10 à 20 % », « 19 sur 20 ».
    word = "|".join(k for k in UNITS if UNITS[k] >= 10)
    out = re.sub(rf"(?i)\b({word}) (à|sur) (?=\d)", lambda m: f"{UNITS[m[1].lower()]} {m[2]} ", out)
    return re.sub(rf"(?i)(\d) (à|sur) ({word})\b", lambda m: f"{m[1]} {m[2]} {UNITS[m[3].lower()]}", out)


# English numbers in words, the same way (HC-033's rest, 2026-12-12): "thirty percent" 30%, "nineteen fifty-four"
# 1954, "twelve thousand" 12,000; under ten and a lone round word stay words, as in French.
UNITS_EN = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
            "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
            "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
            "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
SCALES_EN = {"hundred": 100, "thousand": 1000, "million": 1_000_000}
NUMBER_EN = re.compile(r"\b(?:(?:%s|hundred|thousand|million|and|a(?=[ -](?:hundred|thousand|million)\b))(?:[ -]|\b))+"
                       % "|".join(sorted(UNITS_EN, key=len, reverse=True)), re.IGNORECASE)


def value_en(words: list[str]) -> int | None:
    """English number words to their value: "ninety-nine" 99, "two thousand and twenty-six" 2026, "nineteen
    fifty-four" 1954 (a year said in pairs). None when the words are not one number."""
    total, part = 0, 0
    for w in words:
        if w == "and":
            continue
        if w == "a":
            part = 1 if part == 0 else -1
        elif w == "hundred":
            part = max(part, 1) * 100 if 0 <= part < 10 else -1
        elif w in ("thousand", "million"):
            total, part = total + max(part, 1) * SCALES_EN[w], 0
        elif w in UNITS_EN:
            n = UNITS_EN[w]
            if part % 100 == 0 or n < 10 and part % 10 == 0 and part % 100 >= 20:
                part += n
            else:
                part = -1
        else:
            return None
        if part < 0:
            break
    if part >= 0:
        return total + part
    # A year said in pairs: "nineteen fifty-four", "twenty twenty-six", "nineteen hundred".
    for k in range(1, len(words)):
        a, b = value_en(words[:k]), (100 if words[k:] == ["hundred"] else value_en(words[k:]))
        if a is not None and b is not None and 15 <= a <= 20 and 10 <= b <= 100:
            year = a * 100 + (0 if b == 100 else b)
            if 1500 <= year < 2100:
                return year
    return None


def digits_en(text: str) -> str:
    """English numbers the voice needed as words, as digits: "thirty percent" 30%, "in nineteen fifty-four" 1954,
    "twelve thousand" 12,000. Under ten stays a word, as does a lone round word ("a hundred times", "four out of
    twenty")."""
    def number(raw: str, end: int | None) -> str:
        lead = re.match(r"(?i)(?:and[ -])+", raw)  # "bread and twenty": not the number's "and"
        if lead:
            return lead[0] + number(raw[lead.end():], end)
        body = raw.rstrip(" -")
        trail = re.search(r"(?i)(?:[ -]and)+$", body)
        if trail:
            body = body[:trail.start()]
        words = [w for w in re.split(r"[ -]", body.lower()) if w]
        n = value_en(words) if words else None
        if n is None and (two := re.search(r"(?i)[ -]and[ -]", body)):  # "forty-two and nine": two numbers
            return number(raw[:two.start()], None) + raw[two.start():two.end()] + number(raw[two.end():], end)
        percent = end is not None and \
            re.match(r"(?i)\s*per ?cent\b", text[end - (len(raw) - len(raw.rstrip(" -"))):]) is not None
        counted = [w for w in words if w not in ("a", "and")]
        if n is None or n < 10 and not percent or len(counted) <= 1 and not percent and n % 10 == 0:
            return raw
        if not percent and len(counted) == 2 and counted[1] in SCALES_EN:
            return raw  # "a hundred", "two thousand": a lone round number, as in French
        paired = 1500 <= n < 2100 and words[0] in UNITS_EN and 15 <= UNITS_EN[words[0]] <= 20 \
            and (len(words) < 2 or words[1] != "thousand")
        is_year = paired or 2000 < n < 2100 and words[:2] == ["two", "thousand"]
        shown = str(n) if is_year or n < 1000 else f"{n:,}"
        return shown + raw[len(body):]

    out = NUMBER_EN.sub(lambda m: number(m[0], m.end()), text)
    out = re.sub(r"(?i)(\d) ?per ?cent\b", "\\1%", out)
    # A decade: "the nineteen eighties" 1980s.
    decades = {w[:-1] + "ies": n for w, n in UNITS_EN.items() if n >= 20 and n % 10 == 0}
    out = re.sub(rf"(?i)\b(1[5-9]|20) ({'|'.join(decades)})\b", lambda m: f"{m[1]}{decades[m[2].lower()]}s", out)
    # A range or a score reads one way: "10 to 20%", "19 out of 20".
    word = "|".join(k for k in UNITS_EN if UNITS_EN[k] >= 10)
    out = re.sub(rf"(?i)\b({word}) (to|out of) (?=\d)", lambda m: f"{UNITS_EN[m[1].lower()]} {m[2]} ", out)
    return re.sub(rf"(?i)(\d) (to|out of) ({word})\b", lambda m: f"{m[1]} {m[2]} {UNITS_EN[m[3].lower()]}", out)


def readable(text: str, lang: str) -> str:
    """What the voice was given, written for a reader (the earlier tool's subs.py): letters spelled for the voice joined
    ("R G P D" → "RGPD"); numbers in words as digits; in French the non-breaking space before ? ! : ; »."""
    text = re.sub(r"\b[A-Z](?: [A-Z]\b)+", lambda m: m[0].replace(" ", ""), " ".join(text.split()))
    if lang == "fr":
        text = re.sub(r" ([?!:;»])", "\u00a0\\1", digits(text)).replace("« ", "«\u00a0")
    elif lang == "en":
        text = digits_en(text)
    return text


def captions(script: list[dict], placed: list[dict], duration: float, lang: str) -> list[dict]:
    """Captions of what the voice says, where it says it, written to be read: each line's words shared over the time
    it plays, then grouped as the recording's captions are (publish.cues)."""
    by_id = {s["id"]: s for s in script}
    # A non-breaking space is whitespace to str.split (publish.words): carried through as a character that is not.
    held = "\u2060"
    heard = [{"text": w["text"], "start": w["start"], "end": w["end"], "run": 0}
             for p in placed for w in publish.words({"text": readable(by_id[p["id"]]["dub"], lang).replace("\u00a0", held),
                                                     "start": p["start"], "end": p["end"]})]
    return [{**c, "lines": [x.replace(held, "\u00a0") for x in c["lines"]]} for c in publish.cues(heard, duration)]


SUB_SIZE = 0.046      # of the picture's height: 50 px at 1080, as broadcast subtitles are
SUB_BOTTOM = 0.075    # the last line's baseline, this share of the height above the bottom
SUB_BORDER = 0.006


def burned(found: list[dict], width: int, height: int) -> str:
    """The captions as drawtext filters (extras.draw: the bundled Inter Bold, white with a black border), each line
    centred, the last one near the bottom, shown from its cue's start to its end."""
    from .extras import draw, shown, text_width
    size, border = round(height * SUB_SIZE), max(2, round(height * SUB_BORDER))
    out = []
    for c in found:
        for k, row in enumerate(c["lines"]):
            baseline = height * (1 - SUB_BOTTOM) - (len(c["lines"]) - 1 - k) * size * 1.3
            out.append(draw(row, (width - text_width(row, size)) / 2, baseline, size, "white", border,
                            shown(c["start"], c["end"])))
    return ",".join(out)


def burn(d: Path, final: Path, audio: Path, found: list[dict], lang: str, duration: float) -> Path:
    """<slug>.<lang>.subtitled.mp4: the final's picture with the dub's captions drawn on it, and the dub's sound."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                          "-of", "csv=p=0", str(final)], capture_output=True, text=True, check=True).stdout
    width, height = map(int, out.strip().split(",")[:2])
    dest = d / f"{d.name}.{lang}.subtitled.mp4"
    part, graph = d / f"{d.name}.{lang}.subtitled.part.mp4", folder(d, lang) / "04-subtitles-filter.txt"
    graph.write_text(f"[0:v]{burned(found, width, height) or 'null'}[v]")
    print(f"[render] {dest.name}, {len(found)} captions, {duration:.1f} s")  # the API's progress (api.RENDER_LENGTH)
    run(["ffmpeg", "-y", "-loglevel", "error", "-stats", "-hwaccel", "videotoolbox", "-i", str(final), "-i", str(audio),
         "-/filter_complex", str(graph), "-map", "[v]", "-map", "1:a:0", "-c:v", "h264_videotoolbox", "-b:v", "12M",
         "-c:a", "aac", "-b:a", "192k", "-metadata:s:a:0", f"language={LANGUAGES[lang][1]}", "-shortest",
         "-movflags", "+faststart", str(part)])
    part.replace(dest)
    return dest


def speak_dub(slug: str, lang: str = "", voice: str = "", revoice: bool = False, subtitled: bool = False) -> None:
    """From the reviewed script to the dubbed final."""
    lang = lang or chosen("dub_lang", "fr")
    d = WORK / slug
    dd = folder(d, lang)
    _, _, final = check_final(d)
    if why := stale(d, lang):
        raise SystemExit(f"This {language(lang)} dub was made from another final ({why}): start it again (dub --again).")
    source = load(dd / "00-source.json")
    path = dd / "02-script.json"
    script = load(path)
    original = original_audio(dd, final)
    script = splitwaits(dd, script, original, lang)
    write(path, script)
    speak(dd, script, voice, revoice, lang)
    print(f"[assemble] {source['duration']:.1f} s, {len(script)} lines")
    track, placed, warnings = assemble(dd, script, original, source["duration"])
    write_wav(dd / "03-audio.wav", track)
    save(dd / "03-placed.json", placed)
    for line in warnings:
        print(f"  !! {line}")
    print(f"[mux] the final with the {language(lang)} voice")
    out = d / f"{slug}.{lang}.mp4"
    part = d / f"{slug}.{lang}.part.mp4"
    tag = ["-metadata:s:a:0", f"language={LANGUAGES[lang][1]}"]
    # The picture is copied, not encoded again: no encoder is involved, and the dub is the final frame for frame.
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(final), "-i", str(dd / "03-audio.wav"), "-map", "0:v:0",
         "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", *tag, "-shortest", "-movflags", "+faststart",
         str(part)])
    part.replace(out)
    print(f"  -> {rel(out)}")
    sound, part = d / f"{slug}.{lang}.m4a", d / f"{slug}.{lang}.part.m4a"
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(dd / "03-audio.wav"), "-c:a", "aac", "-b:a", "192k", *tag,
         str(part)])
    part.replace(sound)
    print(f"  -> {rel(sound)}")
    written = captions(script, placed, source["duration"], lang)
    if written:
        publish.put(d / f"{slug}.{lang}.srt", publish.srt(written))
        publish.put(d / f"{slug}.{lang}.vtt", publish.vtt(written, lang))
        print(f"  -> {rel(d / f'{slug}.{lang}.srt')}\n  -> {rel(d / f'{slug}.{lang}.vtt')}")
    if subtitled:
        print(f"  -> {rel(burn(d, final, dd / '03-audio.wav', written, lang, source['duration']))}")


# --------------------------------------------------------------------------
# the review stop, over the API (api.py, the MCP's get_dub and update_dub)
# --------------------------------------------------------------------------

def status(d: Path, lang: str) -> dict:
    """A dub as it stands: its script, which lines are over their budget or still to voice, its voice, whether it
    is of the final as it stands, and the files made."""
    dd = folder(d, lang)
    if lang not in LANGUAGES or not (dd / "00-source.json").exists():
        raise FileNotFoundError(f"no {lang} dub")
    script = json.loads((dd / "02-script.json").read_text()) if (dd / "02-script.json").exists() else None
    spoken = spoken_record(dd)
    voice = json.loads((dd / "tts" / "voice.json").read_text())["voice"] if (dd / "tts" / "voice.json").exists() else None
    voiced = lambda s: (dd / "tts" / f"seg-{s['id']:03d}.wav").exists() and spoken.get(str(s["id"])) == s["dub"]
    made = [f.name for f in sorted(d.iterdir()) if f.is_file() and f.name.startswith(f"{d.name}.{lang}.")
            and ".part." not in f.name]
    return {"lang": lang, "language": language(lang), "stale": stale(d, lang), "voice": voice,
            "stage": "dubbed" if f"{d.name}.{lang}.mp4" in made else "voicing" if spoken else
                     "review" if script is not None else "scripting",
            "lines": script, "over_budget": [s["id"] for s in over_budget(script or [])],
            "to_voice": [s["id"] for s in script or [] if s["dub"].strip() and not s["keep"] and not s.get("mute")
                         and not voiced(s)],
            "files": made}


def edit(d: Path, lang: str, changes) -> dict:
    """Lines of the script changed, all or none: {"id", "dub"?, "keep"?, "mute"?}. A line whose words change is
    voiced again at the next dub-speak; its budget stays what the slot allows."""
    path = folder(d, lang) / "02-script.json"
    if not path.exists():
        raise FileNotFoundError(f"no {lang} script yet")
    if not isinstance(changes, list) or not changes:
        raise publish.Invalid('lines must be a list of {"id", "dub"?, "keep"?, "mute"?}')
    script = json.loads(path.read_text())
    by_id = {s["id"]: s for s in script}
    for k, c in enumerate(changes, 1):
        if not isinstance(c, dict) or c.get("id") not in by_id:
            raise publish.Invalid(f"change {k}: id must be one of the script's lines (0–{max(by_id)})")
        if unknown := set(c) - {"id", "dub", "keep", "mute"}:
            raise publish.Invalid(f"change {k}: only dub, keep and mute can change, not {', '.join(sorted(unknown))}")
        if "dub" in c and not isinstance(c["dub"], str):
            raise publish.Invalid(f"change {k}: dub must be the line's words")
        if "dub" in c and "\n" in c["dub"]:
            raise publish.Invalid(f"change {k}: dub must be one line")
        for flag in ("keep", "mute"):
            if flag in c and type(c[flag]) is not bool:
                raise publish.Invalid(f"change {k}: {flag} must be true or false")
    for c in changes:
        s = by_id[c["id"]]
        if "dub" in c:
            s["dub"] = " ".join(c["dub"].split())
            s["chars"] = len(s["dub"])
        for flag in ("keep", "mute"):
            if flag in c:
                s[flag] = c[flag]
        if s["keep"] and s["mute"]:
            raise publish.Invalid(f"line {s['id']} can't be kept (its own sound) and muted (silence) at once")
    write(path, script)
    return status(d, lang)
