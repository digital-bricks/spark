"""whisper: transcription on this Mac with whisper.cpp (SCOPE R6).

Used when there is no Gemini key, when Gemini can't be reached or its allowance is
spent, and when the creator asks for it (`--transcriber whisper`). Nothing leaves
the Mac. The transcript says which engine wrote each segment ("by").

whisper-cli is $SPARK_WHISPER, else the first on the PATH (the app puts its own
bin folder first). The model, one ggml file, is downloaded on first use into
$SPARK_MODELS, else work/_models (the underscore keeps it out of the project
list), checked against its SHA-256, and moved into place only when whole.

Segments come back in the shape the Gemini path gives (start, end, text, lang,
keep, onscreen, on the recording's timeline). Whisper is told nothing about code
words, so its words are regrouped here instead:

  - Only the sound is heard: the stretches `yt`'s signals found, a little air
    either side, joined with a short silence between them. Whisper writes
    "Thank you." over a long silence; it gets none to write over.
  - A segment is a sentence (Whisper's own punctuation), never across a
    silence between two of those stretches, and at most MAX_SEGMENT long.
  - A code word set off by a pause or a punctuation mark on both sides (one
    word either side may come with it: "No, cut that.") becomes a segment of
    its own; one ending in "…" keeps the rest of its sentence. A code word in
    the middle of a sentence is left there, and `apply_codewords` flags it, as
    it flags one Gemini could not separate.
"""

import array
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
import wave
from pathlib import Path

from . import codewords, gemini

# small rather than base, on an M1 with Metal (whisper.cpp v1.9.5, 25 October 2026): on 001's 42 script sentences
# small 22.7% word error, 21 perfect, all 10 code words; base 31.9%, 13 perfect, 9 (and "Paste point" missed in
# yt-001). small hears 9-11x faster than real time (yt-001's 10:09, 316 s of sound: 30 s), base ~1.6x faster than
# that. openai-whisper small on the CPU took 1235 s for the same 8 min (LEARNINGS §3).
MODEL = "small"
# ggml models from whisper.cpp's own Hugging Face repo: bytes and SHA-256 (the SHA-1 in whisper.cpp
# v1.9.5's models/README.md agrees), read 24 October 2026. Both multilingual: Spark's creators speak English and French first.
MODELS = {
    "base": (147951465, "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe"),
    "small": (487601967, "1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b"),
    # meetings: French spoken by people, on a phone or a call. Measured 17 November 2026 on an M1: a
    # 19.5-min French phone call in 918 s (0.78x real time), mostly on Metal. SHA-256 of the copy downloaded that day.
    "large-v3-turbo-q5_0": (574041195, "394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2"),
}
MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-{}.bin"
RECORDING_MODELS = ("base", "small")  # the Settings' choice for recordings; meetings take MEETING_MODEL
MEETING_MODEL = "large-v3-turbo-q5_0"
# --dtw takes the model's family, not its file name (whisper.cpp's presets).
DTW = {"base": "base", "small": "small", "large-v3-turbo-q5_0": "large.v3.turbo"}
# Silero's voice detector for whisper.cpp (--vad): meetings only. A meeting has no room noise to measure a
# threshold against, as a recording's signals do, and Whisper writes words over the silences it is given.
VAD = ("ggml-silero-v5.1.2.bin", 885098, "29940d98d42b91fbd05ce489f3ecf7c72f0a42f027e4875919a28fb4c04ea2cf",
       "https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-v5.1.2.bin")
CACHE = Path.home() / ".cache" / "whisper.cpp"  # whisper.cpp's own download folder: used when a model is there
DOWNLOAD_PARTS = 20      # progress lines while downloading the model, one per 5%
RATE = 16000             # whisper.cpp hears 16 kHz mono
PAD = 0.25               # seconds of air either side of a stretch of sound: a soft first consonant is quieter
                         # than the room threshold
BRIDGE = 0.5             # stretches closer than this (after the padding: a silence under 1 s) are one
GAP = 0.5                # seconds of silence put between two stretches when they are joined for Whisper
PAUSE = 0.25             # a gap between two words this long sets a code word off from the sentence around it
MAX_SEGMENT = 12.0       # a longer sentence is split at its longest pause: "cut that" drops one segment
THREADS = 4
# Names Whisper gets wrong without a hint: 001-anna-en's preamble came back with "Cloud" for Claude.
GLOSSARY = "Claude, Claude Code, Anthropic, NodeGX, VS Code, npm, Gemini, ChatGPT."
SENTENCE_END = re.compile(r"[.?!…][\"')\]]*$")
SOFT_END = re.compile(r"[,;:.?!…][\"')\]]*$")
ASIDE_END = re.compile(r"[,;:][\"')\]]*$")  # "No," before "cut that"; "deploy." is the end of the viewer's sentence
# Code words whose payload runs to the next silence, not the end of the sentence: a note is an aside of
# any length (yt-001 at 6:14, two sentences, the second heard by the viewer when the note stopped at the first).
TO_THE_PAUSE = {"note"}
# "Claude" addressing a code word said inside a sentence, as Whisper writes it ("Claud": claude-nodegx-mcp-test
# at 10:43 and 11:00; "Cloud": 001-anna-en's preamble).
CLAUDE = (["claude"], ["claud"], ["cloud"])


# --------------------------------------------------------------------------
# the binary and the model
# --------------------------------------------------------------------------

def binary() -> str:
    found = os.environ.get("SPARK_WHISPER") or shutil.which("whisper-cli")
    if not found or not Path(found).is_file():
        raise SystemExit("whisper.cpp's whisper-cli is not on the PATH (the app bundles it; for development "
                         "build it, or brew install whisper-cpp, or point SPARK_WHISPER at it).")
    return found


def models_dir() -> Path:
    return Path(os.environ.get("SPARK_MODELS") or gemini.WORK / "_models").expanduser()


def model_path(name: str = MODEL) -> Path:
    if name not in MODELS:
        raise SystemExit(f"No Whisper model {name!r}: one of {', '.join(MODELS)}.")
    return found_or_ours(f"ggml-{name}.bin", MODELS[name][0])


def found_or_ours(file: str, size: int) -> Path:
    """Ours (the models folder), or whisper.cpp's own cache when the file is there whole and ours is not."""
    ours, theirs = models_dir() / file, CACHE / file
    if not ours.exists() and theirs.is_file() and theirs.stat().st_size == size:
        return theirs
    return ours


def ensure_model(name: str = MODEL) -> bool:
    """The model on disk, downloaded and checked if it is not there yet. True when it was downloaded,
    so the caller can say again which stage it is in (a download is a stage line of its own)."""
    path = model_path(name)
    if path.exists():
        return False
    size, sha = MODELS[name]
    return fetch(MODEL_URL.format(name), path, size, sha, f"Whisper {name}")


def vad_path() -> Path:
    return found_or_ours(VAD[0], VAD[1])


def ensure_vad() -> bool:
    path = vad_path()
    if path.exists():
        return False
    _, size, sha, url = VAD
    return fetch(url, path, size, sha, "the voice detector")


def fetch(url: str, path: Path, size: int, sha: str, label: str) -> bool:
    """One model downloaded into place, checked against its size and SHA-256, moved there only when whole."""
    print(f"[model] downloading {label} ({size / 1e6:.0f} MB), once")
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    digest, done, shown = hashlib.sha256(), 0, 0
    try:
        with urllib.request.urlopen(url, timeout=60) as resp, part.open("wb") as out:
            while chunk := resp.read(1 << 20):
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                while shown < DOWNLOAD_PARTS and done >= shown * size / DOWNLOAD_PARTS:
                    shown += 1
                    print(f"  part {shown} of {DOWNLOAD_PARTS}: {done / 1e6:.0f} of {size / 1e6:.0f} MB")
    except OSError as exc:
        part.unlink(missing_ok=True)
        raise SystemExit(f"Could not download {label} ({exc}): it needs the internet once.") from None
    if done != size or digest.hexdigest() != sha:
        part.unlink(missing_ok=True)
        raise SystemExit(f"{label} downloaded wrong ({done} bytes, SHA-256 {digest.hexdigest()[:12]}…): "
                         "run again.")
    part.replace(path)
    print(f"  saved in {path.parent}")  # not "  -> ": the model is not one of the job's outputs (api.OUTPUT)
    return True


# --------------------------------------------------------------------------
# the sound in, whisper-cli, words out
# --------------------------------------------------------------------------

def extract(video: Path, start: float, end: float) -> array.array:
    """The sound between two moments of the recording, 16 kHz mono samples."""
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", str(start), "-to", str(end), "-i", str(video),
                          "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    return array.array("h", raw[:len(raw) // 2 * 2])


def heard(sounds: list[list[float]], start: float, end: float) -> list[list[float]]:
    """The stretches to hear between two moments: the sounds, padded, joined when close."""
    out = []
    for a, b in sorted(sounds):
        a, b = max(a - PAD, start), min(b + PAD, end)
        if b <= a:
            continue
        if out and a - out[-1][1] <= BRIDGE:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [[round(a, 3), round(b, 3)] for a, b in out]


def join(samples: array.array, start: float, spans: list[list[float]]) -> tuple[array.array, list[tuple]]:
    """The spans of `samples` (which begin at `start`) one after another, GAP of silence between,
    and where each landed: (time in the joined sound, time in the recording, length)."""
    out, places, silence = array.array("h"), [], array.array("h", bytes(int(GAP * RATE) * 2))
    for a, b in spans:
        if places:
            out += silence
        i, j = round((a - start) * RATE), round((b - start) * RATE)
        places.append((len(out) / RATE, a, (j - i) / RATE))
        out += samples[i:j]
    return out, places


def to_recording(t: float, places: list[tuple], side: str) -> tuple[float, int]:
    """A time in the joined sound as a time in the recording, and which span it fell in. One in the
    silence between two spans goes to the next span's start (`side` "start") or the last one's end."""
    for k, (at, orig, length) in enumerate(places):
        nxt = places[k + 1][0] if k + 1 < len(places) else float("inf")
        if t < nxt:
            if t <= at + length:
                return orig + max(t - at, 0.0), k
            if side == "start" and k + 1 < len(places):
                return places[k + 1][1], k + 1
            return orig + length, k
    return places[-1][1] + places[-1][2], len(places) - 1


def write_wav(path: Path, samples: array.array) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(samples.tobytes())


def run_cli(wav: Path, model: str, prompt: str = "", language: str = "", vad: bool = False) -> dict:
    """whisper-cli over one file: its full JSON (every token with its times and probability). With `vad`, Silero
    finds the speech first and Whisper hears only that; the times come back on the file's own timeline."""
    out = wav.with_suffix("")
    # --dtw: each token's time aligned to the sound, not guessed from the segment's (it needs flash attention
    # off, and costs a quarter more: 274 s heard in 25 s rather than 20). Without it the first word after a
    # silence lands in the stretch before (YT-tutorial-draft-1 at 1:36, "Claude presentation | Mode").
    cmd = [binary(), "-m", str(model_path(model)), "-f", str(wav), "-l", language or "auto", "-t", str(THREADS),
           "-ojf", "-of", str(out), "-np", "-sns", "-nfa", "--dtw", DTW.get(model, model)]
    if vad:
        cmd += ["--vad", "-vm", str(vad_path())]
    if prompt:
        cmd += ["--prompt", prompt, "--carry-initial-prompt"]
    subprocess.run(cmd, check=True, capture_output=True)
    path = out.with_suffix(".json")
    # A token can be half of a UTF-8 character (an accent split across two), written as raw bytes:
    # kept as surrogates here, joined into whole words below.
    data = json.loads(path.read_bytes().decode("utf-8", "surrogateescape"))
    path.unlink()
    return data


def words_of(result: dict) -> list[dict]:
    """Whisper's tokens joined into words: a word starts at a token beginning with a space.
    Times in seconds of the file Whisper heard; [_BEG_], [_TT_…] and the like dropped. A word
    starts at its first token's aligned time (t_dtw, hundredths) when there is one, and lasts
    as long as Whisper's own times say, but never into the next word."""
    words = []
    for seg in result.get("transcription", []):
        for tok in seg.get("tokens", []):
            text = tok.get("text", "")
            if not text or (text.startswith("[_") and text.endswith("]")):
                continue
            t0, t1 = tok["offsets"]["from"] / 1000, tok["offsets"]["to"] / 1000
            if words and not text.startswith(" ") and not words[-1]["closed"]:
                w = words[-1]
                w["word"] += text
                w["end"], w["p"] = max(w["end"], t1), min(w["p"], tok.get("p", 1.0))
            else:
                words.append({"word": text, "start": t0, "end": t1, "p": tok.get("p", 1.0), "closed": False,
                              "dtw": tok.get("t_dtw", -1)})
        if words:
            words[-1]["closed"] = True  # a segment's last word never runs into the next segment's first
    for w in words:
        if w["dtw"] >= 0:
            w["start"], w["end"] = w["dtw"] / 100, w["dtw"] / 100 + max(w["end"] - w["start"], 0.1)
    for w, nxt in zip(words, words[1:]):
        if nxt["start"] > w["start"]:
            w["end"] = min(w["end"], nxt["start"])
    for w in words:
        del w["closed"], w["dtw"]
        w["word"] = w["word"].encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    return [w for w in words if w["word"].strip()]


def words(video: Path, start: float, length: float, model: str = MODEL, prompt: str = GLOSSARY,
          language: str = "", folder: Path | None = None) -> tuple[list[dict], str]:
    """Whisper over one stretch, whole: its words, times on the recording's timeline, and the language
    it heard. The preamble's pass (ingest), which looks for the start phrase."""
    ensure_model(model)
    folder = folder or models_dir()
    folder.mkdir(parents=True, exist_ok=True)
    wav = folder / f"whisper-{int(start):05d}.wav"
    write_wav(wav, extract(video, start, start + length))
    try:
        result = run_cli(wav, model, prompt, language)
    finally:
        wav.unlink(missing_ok=True)
    found = [{"word": w["word"], "start": round(w["start"] + start, 2), "end": round(w["end"] + start, 2)}
             for w in words_of(result)]
    return found, result.get("result", {}).get("language", "")


# --------------------------------------------------------------------------
# words into segments, every code word on its own
# --------------------------------------------------------------------------

def tokens_of(ws: list[dict]) -> tuple[list[str], list[int]]:
    """The words as codewords.py splits them, and which of `ws` each came from."""
    tokens, owner = [], []
    for i, w in enumerate(ws):
        for t in codewords.words(w["word"]):
            tokens.append(t)
            owner.append(i)
    return tokens, owner


def breaks(ws: list[dict]) -> set[int]:
    """Where a code word may start or end: before word i when a pause or a punctuation mark
    comes between it and the word before; and at both ends."""
    out = {0, len(ws)}
    for i in range(1, len(ws)):
        if ws[i]["start"] - ws[i - 1]["end"] >= PAUSE or SOFT_END.search(ws[i - 1]["word"].strip()):
            out.add(i)
    return out


def find_code(ws: list[dict]) -> tuple[int, int] | None:
    """Where in a stretch of speech a code word stands on its own, as a range of words, or None."""
    tokens, owner = tokens_of(ws)
    if not tokens:
        return None
    cuts, best = breaks(ws), None
    for key, phrase in codewords.VOCABULARY.items():
        if key == "start":
            continue
        hit = codewords.best_window(codewords.lead(phrase), tokens)
        if not hit:
            continue
        a, b, score = hit
        wa, wb = owner[a], owner[b - 1] + 1
        templated = "…" in phrase
        # On its own: a break where the match starts and where it ends. A word said as an aside of its
        # own just before comes with it ("No, cut that."), not the viewer's last word ("…you have to
        # deploy. Claude, presentation mode.", YT-tutorial-draft-1 at 1:36). Nothing is taken on the
        # right: "but that didn't" scored 0.88 against "cut that" (yt-001 at 0:35).
        left = wa if wa in cuts else None
        right = wb if wb in cuts else None
        if left is not None:
            left = aside(ws, cuts, left)
        if templated or left is None or right is None:
            # Run into the sentence ("…deploy Claude presentation mode.", "Claude, cut that from where I
            # said…"): a phrase with a payload, or one heard clearly, is taken from its first word, or the
            # "Claude" addressing it just before, to the end of the sentence (`apply_codewords` flags
            # what follows it). A phrase with a payload is told by two or three words, so it must be as
            # close as inside a sentence (codewords.spot: "and Claude does it" scored 0.82 against
            # "Claude, note").
            if score < codewords.EMBEDDED:
                continue
            if left is None:
                left = next((i for i in range(wa - 1, max(wa - 4, -1), -1)
                             if codewords.words(ws[i]["word"]) in CLAUDE), wa)
                # One word between a break and it comes too: "So Claude, you can cut that…" left "So"
                # for "cut that" to drop instead of the take (YT-tutorial-draft-1 at 7:36).
                if left - 1 in cuts and left > 0:
                    left -= 1
            right = len(ws) if key in TO_THE_PAUSE else next(
                (i + 1 for i in range(wb - 1, len(ws)) if SENTENCE_END.search(ws[i]["word"].strip())), len(ws))
        elif score < codewords.MATCH:
            continue
        if best is None or (score, b - a) > best[0]:
            best = ((score, b - a), left, right)
    return best[1:] if best else None


def aside(ws: list[dict], cuts: set[int], i: int) -> int:
    """Where a code word starting at word i starts, with the one word before it when that word is
    said on its own and ends in a punctuation mark ("No,", "So,")."""
    if i in cuts and i - 1 in cuts and ASIDE_END.search(ws[i - 1]["word"].strip()):
        return i - 1
    return i


def split_codes(ws: list[dict]) -> list[tuple[list[dict], bool]]:
    """A stretch of speech in parts, each with whether it is a code word."""
    found = find_code(ws)
    if not found:
        return [(ws, False)]
    a, b = found
    return ((split_codes(ws[:a]) if a else []) + [(ws[a:b], True)]
            + (split_codes(ws[b:]) if b < len(ws) else []))


def cap(ws: list[dict]) -> list[list[dict]]:
    """A sentence longer than MAX_SEGMENT split at its longest pause, until none is."""
    if len(ws) < 2 or ws[-1]["end"] - ws[0]["start"] <= MAX_SEGMENT:
        return [ws]
    i = max(range(1, len(ws)), key=lambda k: ws[k]["start"] - ws[k - 1]["end"])
    return cap(ws[:i]) + cap(ws[i:])


def runs(ws: list[dict], new) -> list[list[dict]]:
    """Words in runs, a new one wherever `new(word before, word)` says."""
    out = []
    for w in ws:
        if not out or new(out[-1][-1], w):
            out.append([])
        out[-1].append(w)
    return out


def segments_of(ws: list[dict], lang: str) -> list[dict]:
    """Words on the recording's timeline (each with its "span") into segments shaped like Gemini's:
    each stretch of speech between two silences, its code words taken out, then in sentences."""
    out = []
    for stretch in runs(ws, lambda p, w: w["span"] != p["span"]):
        for part, is_code in split_codes(stretch):
            sentences = runs(part, lambda p, w: bool(SENTENCE_END.search(p["word"].strip())))
            for piece in [part] if is_code else [c for s in sentences for c in cap(s)]:
                out.append({"start": round(piece[0]["start"], 2), "end": round(piece[-1]["end"], 2),
                            "text": text(piece), "lang": lang, "keep": False, "onscreen": "", "by": "whisper"})
    return out


def text(ws: list[dict]) -> str:
    return "".join(w["word"] for w in ws).strip()


def prompt() -> str:
    """What Whisper is primed with, in every pass: the names it gets wrong, and the code words as they are
    written. On 001's 42 script sentences, small: 22.7% word error and 21 perfect with the code words, 24.1%
    and 19 without (Gemini: 21.3%, 22), and "Claude, note" heard as "Claude, Node" without (25 October)."""
    return GLOSSARY + " " + " ".join(p.split("…")[0].strip() for k, p in codewords.VOCABULARY.items() if k != "start")


def transcribe(video: Path, start: float, end: float, sounds: list[list[float]], folder: Path,
               model: str = MODEL) -> list[dict]:
    """One stretch of the recording, only where there is sound, as segments."""
    spans = heard(sounds, start, end)
    if not spans:
        return []
    joined, places = join(extract(video, start, end), start, spans)
    wav = folder / f"02-whisper-{int(start):04d}.wav"
    write_wav(wav, joined)
    t = time.time()
    try:
        result = run_cli(wav, model, prompt())
    finally:
        wav.unlink(missing_ok=True)
    print(f"  heard {len(joined) / RATE:.0f} s of sound in {time.time() - t:.0f} s")
    raw = {"language": result.get("result", {}).get("language", ""), "places": places, "words": words_of(result)}
    (folder / f"02-whisper-raw-{int(start):04d}.json").write_text(json.dumps(raw))  # kept for diagnosis
    return from_raw(raw)


def from_raw(raw: dict) -> list[dict]:
    """Segments from Whisper's words as kept in 02-whisper-raw-*.json: the grouping can be re-run without Whisper."""
    return segments_of(on_recording(raw["words"], [tuple(p) for p in raw["places"]]), raw["language"])


def on_recording(ws: list[dict], places: list[tuple]) -> list[dict]:
    """Words timed in the joined sound, timed in the recording, each with the span it was said in."""
    out = []
    for w in ws:
        a, k = to_recording(w["start"], places, "start")
        b, _ = to_recording(w["end"], places, "end")
        at, orig, length = places[k]
        if b <= a:
            # Wholly in the silence between two spans: Whisper's times for the first word after a
            # silence run early (yt-001: "Off", "A choice", "New", lost when these were dropped).
            b = a + max(w["end"] - w["start"], 0.1)
        # Never past its own span: a span's last word can be given until the next one starts
        # (YT-tutorial-draft-1 at 6:22, "node-surf.js." 74 s long).
        b = min(b, orig + length)
        out.append({**w, "start": round(a, 3), "end": round(b, 3), "span": k})
    return out


def find_sounds(video: Path, until: float) -> list[list[float]]:
    """Where there is sound, measured as `yt` measures it, for a caller without signals (ingest)."""
    from .yt import find_sounds as sounds_in, loudness, probe
    return sounds_in(loudness(video, until), probe(video)["audio_start"])[0]
