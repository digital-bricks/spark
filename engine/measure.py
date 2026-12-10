"""measure-stt: which speech-to-text the studio should use.

    python3 -m engine measure-stt <slug> <reference.txt>

reference.txt holds the sentences the speaker said, one per line, as they meant to say
them. Each engine's transcript of the screencast part (after the start phrase)
is searched for each sentence, and the word error rate is the edit distance
between the sentence and the closest stretch of that transcript, over the
sentence's length. Writes work/<slug>/04-stt.md.

Engines: Gemini (02-transcript.json, already paid for by ingest), local Whisper
(whisper.cpp, free, private) and Groq's hosted Whisper when GROQ_API_KEY is in .env.
"""

import json
import os
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from . import codewords, whisper
from .ingest import ROOT, WORK, load, mmss, probe_duration, rel, run, save

GROQ_MODEL = "whisper-large-v3"
GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"


def env(name: str) -> str:
    if os.environ.get(name):
        return os.environ[name]
    path = ROOT / ".env"
    for line in path.read_text().splitlines() if path.exists() else []:
        key, _, value = line.strip().partition("=")
        if key.strip() == name:
            return value.strip().strip("'\"")
    return ""


def edit_distance(a: list[str], b: list[str]) -> int:
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (x != y))
    return row[-1]


def wer(sentence: str, transcript: list[str]) -> tuple[float, str]:
    """The sentence's word error against the closest stretch of the transcript."""
    ref = codewords.words(sentence)
    best, stretch = len(ref), []
    for size in range(max(1, len(ref) - 3), len(ref) + 4):
        for i in range(0, max(len(transcript) - size, 0) + 1):
            d = edit_distance(ref, transcript[i:i + size])
            if d < best:
                best, stretch = d, transcript[i:i + size]
    return best / max(len(ref), 1), " ".join(stretch)


def audio(d: Path, video: str, start_at: float, suffix: str, *args: str) -> Path:
    path = d / f"04-audio{suffix}"
    if not path.exists():
        run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(start_at), "-i", video, "-vn", "-ac", "1",
             "-ar", "16000", *args, str(path)])
    return path


def local_whisper(d: Path, video: str, start_at: float, model: str) -> tuple[str, float]:
    out = d / f"04-whisper-{model}.json"
    if not out.exists():
        whisper.ensure_model(model)
        t = time.time()
        words, _ = whisper.words(Path(video), start_at, probe_duration(Path(video)) - start_at, model, folder=d)
        data = {"text": "".join(w["word"] for w in words).strip(), "seconds": round(time.time() - t, 1)}
        out.write_text(json.dumps(data, ensure_ascii=False))
    data = json.loads(out.read_text())
    return data["text"], data.get("seconds", 0.0)


def groq(d: Path, video: str, start_at: float, key: str) -> tuple[str, float]:
    out = d / "04-groq.json"
    if not out.exists():
        mp3 = audio(d, video, start_at, ".mp3", "-b:a", "64k")
        boundary = uuid.uuid4().hex
        body = b"".join([
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n{GROQ_MODEL}\r\n".encode(),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"response_format\"\r\n\r\njson\r\n".encode(),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.mp3\"\r\n"
            f"Content-Type: audio/mpeg\r\n\r\n".encode(), mp3.read_bytes(), f"\r\n--{boundary}--\r\n".encode()])
        req = urllib.request.Request(GROQ_URL, data=body, method="POST", headers={
            "Authorization": f"Bearer {key}", "Content-Type": f"multipart/form-data; boundary={boundary}"})
        t = time.time()
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            raise SystemExit(f"Groq answered HTTP {exc.code}: {exc.read().decode()[:500]}") from None
        data["seconds"] = round(time.time() - t, 1)
        out.write_text(json.dumps(data, ensure_ascii=False))
    data = json.loads(out.read_text())
    return data["text"], data.get("seconds", 0.0)


def measure(slug: str, reference: str, whisper_model: str = "small") -> None:
    d = WORK / slug
    pre = load(d / "01-preamble.json")
    sentences = [s.strip() for s in Path(reference).read_text().splitlines() if s.strip()]
    engines = {"gemini (video)": (" ".join(s["text"] for s in load(d / "02-transcript.json")), None)}
    print(f"[measure-stt] {len(sentences)} sentences; local Whisper {whisper_model} on the screencast part…")
    engines[f"whisper {whisper_model} (local)"] = local_whisper(d, pre["video"], pre["start_at"], whisper_model)
    key = env("GROQ_API_KEY")
    if key:
        engines[f"groq {GROQ_MODEL}"] = groq(d, pre["video"], pre["start_at"], key)
    else:
        print("  no GROQ_API_KEY in .env: Groq left out")

    lines = [f"# Speech-to-text on {slug}", "",
             f"Screencast part from {mmss(pre['start_at'])}; {len(sentences)} reference sentences. "
             "Word error rate: lower is better.", "",
             "| engine | mean WER | worst | seconds |", "|---|---|---|---|"]
    detail = []
    for name, (text, seconds) in engines.items():
        said = codewords.words(text)
        scores = [wer(s, said) for s in sentences]
        rates = [r for r, _ in scores]
        lines.append(f"| {name} | {sum(rates) / len(rates):.1%} | {max(rates):.0%} | "
                     f"{seconds if seconds is not None else 'n/a'} |")
        detail += ["", f"## {name}", ""] + [f"- {r:.0%} · {s}  \n  heard: {h}" for s, (r, h) in
                                             zip(sentences, scores)]
    report = "\n".join(lines + detail) + "\n"
    (d / "04-stt.md").write_text(report)
    print(report)
    print(f"  -> {rel(d / '04-stt.md')}")
