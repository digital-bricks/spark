"""Minimal Gemini REST client, ported from an earlier dubbing
tool by the same author, with only the project root changed.

Stdlib only (urllib) so the tool runs with no pip install. Reads GEMINI_KEY
from the project .env, or from the environment if already exported.
"""

import json
import mimetypes
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

API_ROOT = "https://generativelanguage.googleapis.com"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
MAX_WAIT = 900  # seconds; longest pause between retries, whatever the API suggests


def has_key() -> bool:
    """Whether there is a key to call Gemini with (without one, transcription is local)."""
    try:
        return bool(api_key())
    except SystemExit:
        return False


def api_key() -> str:
    key = os.environ.get("GEMINI_KEY") or os.environ.get("GEMINI_API_KEY")
    if key:
        return key
    env = PROJECT_ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, _, value = line.partition("=")
            if name.strip() in ("GEMINI_KEY", "GEMINI_API_KEY"):
                return value.strip().strip("'\"")
    raise SystemExit("GEMINI_KEY not found in environment or .env")


def _request(url: str, *, method="GET", data=None, headers=None, timeout=600):
    req = urllib.request.Request(url, data=data, method=method)
    for name, value in (headers or {}).items():
        req.add_header(name, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        if exc.code == 402:
            raise OutOfCredit(body[:500]) from None
        raise RuntimeError(f"HTTP {exc.code} from {url.split('?')[0]}\n{body[:2000]}") from None


def upload_file(path: Path, display_name: str | None = None) -> str:
    """Upload via the resumable Files API. Returns the file URI."""
    key = api_key()
    size = path.stat().st_size
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if path.suffix == ".wav":
        mime = "audio/wav"

    start_body = json.dumps({"file": {"display_name": display_name or path.name}}).encode()
    _, headers, _ = _request(
        f"{API_ROOT}/upload/v1beta/files?key={key}",
        method="POST",
        data=start_body,
        headers={
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(size),
            "X-Goog-Upload-Header-Content-Type": mime,
            "Content-Type": "application/json",
        },
    )
    upload_url = headers.get("X-Goog-Upload-URL") or headers.get("x-goog-upload-url")
    if not upload_url:
        raise RuntimeError("Files API did not return an upload URL")

    _, _, body = _request(
        upload_url,
        method="POST",
        data=path.read_bytes(),
        headers={
            "Content-Length": str(size),
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-Command": "upload, finalize",
        },
    )
    info = json.loads(body)["file"]

    # ACTIVE is required before the file can be referenced in generateContent.
    name, state = info["name"], info.get("state")
    for _ in range(60):
        if state == "ACTIVE":
            return info["uri"]
        if state == "FAILED":
            raise RuntimeError(f"Files API processing failed for {path.name}")
        time.sleep(2)
        _, _, body = _request(f"{API_ROOT}/v1beta/{name}?key={key}")
        info = json.loads(body)
        state = info.get("state")
    raise RuntimeError(f"File {name} never became ACTIVE")


class OutOfCredit(Exception):
    """HTTP 402: the prepaid balance is spent. Deliberately not a RuntimeError, which
    the stages catch to skip or retry one item: on 19 October slides.py met a 402 on
    every re-read, carried on, and left 113 blocks in English as "not the slide font"."""


class DailyQuota(Exception):
    """The model's requests-per-day cap is reached. Not retried: refused attempts
    appear to count against the same rolling 24-hour window (three processes
    asking every 15 minutes let one request through in 13 hours)."""


# Gemini can't be reached, for a caller with another way to do the work (local Whisper): no network
# or a timeout (OSError, after generate's retries), an HTTP error retrying did not clear (RuntimeError), the
# prepaid credit or the day's quota spent.
UNREACHABLE = (OSError, RuntimeError, OutOfCredit, DailyQuota)


def generate(model: str, parts: list[dict], *, config=None, system=None, timeout=900,
             fallback: str | None = None, retries: int = 3) -> dict:
    """Call generateContent, retrying on rate limits and falling back a tier.

    The free tier throttles aggressively on large inputs, so a 429 is expected
    rather than exceptional; `fallback` lets a cheaper model finish the job.
    """
    last: Exception | None = None
    for model_name in [model] + ([fallback] if fallback else []):
        for attempt in range(retries):
            try:
                return _generate_once(model_name, parts, config=config,
                                      system=system, timeout=timeout)
            except OSError as exc:
                # Timeouts and dropped connections: the TTS preview has been seen to
                # hang without answering, and a retry usually comes straight back.
                last = exc
                print(f"    {model_name}: {exc.__class__.__name__} ({exc}), retrying…")
                continue
            except RuntimeError as exc:
                last = exc
                if "HTTP 429" not in str(exc) and "HTTP 503" not in str(exc):
                    raise
                if "PerDay" in str(exc):
                    raise DailyQuota(model_name) from None
                if attempt < retries - 1:
                    # The API names its own wait ("retryDelay": "40s"); honour it.
                    # TTS on this key allows 10 requests a minute, shared by every
                    # video being spoken at once.
                    # Capped: on the daily quota it answered "86399s" while capacity came
                    # back hours sooner, and the batch slept through it. A refused
                    # request costs nothing, so asking again every 15 minutes is free.
                    hint = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', str(exc))
                    wait = min(float(hint.group(1)) + 2 if hint else 20 * (attempt + 1), MAX_WAIT)
                    print(f"    rate-limited on {model_name}, retrying in {wait:.0f}s…")
                    time.sleep(wait)
        if fallback and model_name == model:
            print(f"    {model} still rate-limited — falling back to {fallback}")
    raise last  # type: ignore[misc]


def _generate_once(model: str, parts: list[dict], *, config=None, system=None, timeout=900) -> dict:
    payload: dict = {"contents": [{"role": "user", "parts": parts}]}
    if config:
        payload["generationConfig"] = config
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    _, _, body = _request(
        f"{API_ROOT}/v1beta/models/{model}:generateContent?key={api_key()}",
        method="POST",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        timeout=timeout,
    )
    resp = json.loads(body)
    log_usage(model, resp.get("usageMetadata") or {})
    return resp


# $ per 1M tokens (input, output incl. thinking), Developer API standard tier, read
# 19 Oct 2026. gemini-3.5-flash is now served by gemini-3.6-flash. Models not listed
# (TTS) are logged with their token counts and no price.
PRICES = {
    "gemini-3.5-flash": (1.50, 7.50),
    "gemini-3.6-flash": (1.50, 7.50),
    "gemini-3.1-pro-preview": (2.00, 12.00),
}
# Spark: the work folder is the repo's work/ unless SPARK_WORK names another.
WORK = Path(os.environ.get("SPARK_WORK") or PROJECT_ROOT / "work").expanduser().resolve()
USAGE_LOG = WORK / "_usage.jsonl"


def log_usage(model: str, usage: dict) -> None:
    """One line per call in work/_usage.jsonl, so a run's cost is read, not guessed.
    `python3 -m engine usage [since-ISO-time]` sums it."""
    import sys

    tin = usage.get("promptTokenCount", 0)
    tout = usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
    price = PRICES.get(model)
    row = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "model": model, "in": tin, "out": tout,
           "thoughts": usage.get("thoughtsTokenCount", 0),
           "usd": round((tin * price[0] + tout * price[1]) / 1e6, 5) if price else None,
           "cmd": " ".join(Path(a).name if "/" in a else a for a in sys.argv[:3])}
    try:
        with USAGE_LOG.open("a") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError:
        pass


def usage_report(since: str = "") -> None:
    rows = [json.loads(x) for x in USAGE_LOG.read_text().splitlines()] if USAGE_LOG.exists() else []
    rows = [r for r in rows if r["t"] >= since]
    by: dict = {}
    for r in rows:
        k = by.setdefault(r["model"], [0, 0, 0, 0.0])
        k[0] += 1; k[1] += r["in"]; k[2] += r["out"]; k[3] += r["usd"] or 0
    for m, (n, i, o, usd) in sorted(by.items()):
        print(f"{m:28} {n:5} calls  {i:>10,} in  {o:>10,} out  ${usd:7.2f}")
    print(f"{'total':28} {len(rows):5} calls  ${sum(v[3] for v in by.values()):.2f} (unpriced models excluded)")


if __name__ == "__main__":
    import sys

    if sys.argv[1:2] == ["usage"]:
        usage_report(sys.argv[2] if len(sys.argv) > 2 else "")


def first_text(response: dict) -> str:
    for cand in response.get("candidates", []):
        for part in cand.get("content", {}).get("parts", []):
            if "text" in part:
                return part["text"]
    raise RuntimeError(f"No text in response: {json.dumps(response)[:1500]}")


def first_audio(response: dict) -> bytes:
    import base64

    for cand in response.get("candidates", []):
        for part in cand.get("content", {}).get("parts", []):
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and "data" in inline:
                return base64.b64decode(inline["data"])
    raise RuntimeError(f"No audio in response: {json.dumps(response)[:1500]}")


def parse_json(text: str):
    """Tolerate models that wrap JSON in a markdown fence."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0]
    return json.loads(text)
