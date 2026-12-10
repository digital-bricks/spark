"""voices: who spoke when, within one track of a meeting.

The one module of the engine that needs more than the standard library: sherpa-onnx (Apache-2.0, with onnxruntime,
MIT) for the voiceprints and numpy (BSD) for the sums, installed beside the bundled Python in `pylib/` (the app's
resources; `shell/vendor/<platform>/pylib` in development; $SPARK_PYLIB to point elsewhere) and imported only
when a meeting needs them. Without them, `available()` says why, and a track is one voice the user splits by hand.

Measured 17 November 2026 on a 19.5-min French phone call on speakerphone (one mono track):

  - sherpa-onnx's own diarization (pyannote segmentation 3.0 + 3D-Speaker, threshold 0.5) found ~90 "speakers" in
    14 min of CPU. Not used.
  - One voiceprint per Whisper segment of 1 s or more (wespeaker ResNet34, 66 s for 316 segments), L2-normalised,
    Ward clustering at k=2: silhouette 0.39, ~80% right against what was said. Average linkage on cosine put 948 s in
    one voice and 1 s in the other.
  - The errors were short replies Whisper put in one segment with the other voice's words.

So a segment is first cut into pieces where the words pause (`pieces`), the longest pieces are grouped (`group`:
Ward, k from the silhouette, 1 when no k separates well), and every other piece goes to the nearest voice.

Measured 17 November 2026 on the same call through Spark (whisper.cpp large-v3-turbo with Silero VAD: 330
segments, 537 pieces), against that morning's labels (themselves ~80% right): grouping every piece of 1 s or more
(338) put the two speakers together in one voice, 69% agreement by time; grouping only the 20–30 longest (≥ 3.3 s) and
giving the rest to the nearest voice, 87%, k=2 by a clear margin (0.39 against 0.26 for k=3). Moving the centres
afterwards towards every piece made it worse (79%). One call: the numbers below are to measure on more.

Those runs had Whisper's word times on its speech-only clock (see meetings.segments_of), so many pieces were cut
from the wrong stretch of sound. With the times put back (same call, same settings: 581 pieces), k=2 by 0.38 against
0.26, and 93% agreement by time with the hand-checked labels, against 67% for the run before the fix measured the
same way.

The voiceprints are biometric data (GDPR art. 9) once they are used to recognise someone. They stay in the
meeting's work folder, to group and re-group, and are deleted with its other work files (meetings.clean); they are
never exported.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RATE = 16000
GAP = 0.3          # seconds of silence between two words that may be a change of voice
LONG = 2.0         # a piece this long or more may be one of those grouped…
GROUP_ON = 30      # …the longest this many of them (a quarter of them on a long meeting, at most GROUP_MAX), so a
GROUP_MAX = 80     # quiet voice still has some
SHORT = 0.4        # a piece shorter than this has none worth having: it goes with the piece before it
MAX_VOICES = 6
# The best silhouette over k = 2…6 below this, and the track is one voice. To measure on more meetings: the 17 Nov
# call's two voices scored 0.39 at k=2.
MIN_SILHOUETTE = 0.15
MODEL = ("wespeaker_en_voxceleb_resnet34_LM.onnx", 26530550,
         "e9848563da86f263117134dfd7ad63c92355b37de492b55e325400c9d9c39012",
         "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
         "wespeaker_en_voxceleb_resnet34_LM.onnx")
CACHE = Path.home() / ".cache" / "sherpa-onnx"


def pylib() -> list[Path]:
    if found := os.environ.get("SPARK_PYLIB"):
        return [Path(found)]
    plat = {"darwin": "mac", "win32": "win"}.get(sys.platform, sys.platform)
    import platform
    return [ROOT / "pylib", ROOT / "shell" / "vendor" / f"{plat}-{platform.machine().replace('x86_64', 'x64')}" / "pylib"]


def available() -> str:
    """'' when the voiceprints can be made, else why not."""
    for d in pylib():
        if d.is_dir() and str(d) not in sys.path:
            sys.path.append(str(d))
    try:
        import numpy  # noqa: F401
        import sherpa_onnx  # noqa: F401
    except ImportError as exc:
        return f"the voice tools are not installed ({exc.name}): every track is one voice"
    return ""


def model_path() -> Path:
    from .whisper import models_dir
    name, size, _, _ = MODEL
    ours, theirs = models_dir() / name, CACHE / name
    if not ours.exists() and theirs.is_file() and theirs.stat().st_size == size:
        return theirs
    return ours


def ensure_model() -> Path:
    from .whisper import fetch
    path = model_path()
    if not path.exists():
        name, size, sha, url = MODEL
        fetch(url, path, size, sha, "the voiceprint model")
    return path


# --------------------------------------------------------------------------
# pieces: a segment cut where its words pause
# --------------------------------------------------------------------------

def pieces(segments: list[dict]) -> list[dict]:
    """Each segment's words cut at every pause of GAP or more and after every sentence that ends with a pause at
    all. A piece: {segment, start, end, words}. A segment without words is one piece."""
    out = []
    for k, seg in enumerate(segments):
        ws = seg.get("words") or []
        if not ws:
            out.append({"segment": k, "start": seg["start"], "end": seg["end"], "words": []})
            continue
        cur = [ws[0]]
        for prev, w in zip(ws, ws[1:]):
            gap = w["start"] - prev["end"]
            if gap >= GAP or (gap > 0.05 and prev["word"].rstrip().endswith((".", "?", "!", "…"))):
                out.append({"segment": k, "start": cur[0]["start"], "end": cur[-1]["end"], "words": cur})
                cur = []
            cur.append(w)
        out.append({"segment": k, "start": cur[0]["start"], "end": cur[-1]["end"], "words": cur})
    return out


# --------------------------------------------------------------------------
# voiceprints
# --------------------------------------------------------------------------

def samples(audio: Path):
    """A track as 16 kHz mono float32 samples."""
    import subprocess
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(audio), "-vn", "-ac", "1", "-ar", str(RATE),
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def voiceprints(audio, spans: list[tuple[float, float]], threads: int = 4):
    """One L2-normalised voiceprint per (start, end), as rows of a numpy array."""
    import numpy as np
    import sherpa_onnx
    config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(ensure_model()), num_threads=threads)
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
    rows = []
    for a, b in spans:
        chunk = audio[max(int(a * RATE), 0):max(int(b * RATE), int(a * RATE) + 1)]
        stream = extractor.create_stream()
        stream.accept_waveform(RATE, chunk)
        stream.input_finished()
        rows.append(np.array(extractor.compute(stream), dtype=np.float64))
    if not rows:
        return np.zeros((0, extractor.dim))
    x = np.vstack(rows)
    return x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-9)


# --------------------------------------------------------------------------
# grouping: Ward, the silhouette
# --------------------------------------------------------------------------

def ward(x) -> list[tuple[int, int, float]]:
    """Ward's agglomerative clustering of the rows of x, by the nearest-neighbour chain (O(n²) time, one n×n matrix):
    the n−1 merges as (cluster, cluster, height), in the order of their height. Clusters 0…n−1 are the rows; merge
    i makes cluster n+i."""
    import numpy as np
    n = len(x)
    if n < 2:
        return []
    sq = (x * x).sum(1)
    d = np.maximum(sq[:, None] + sq[None, :] - 2 * x @ x.T, 0.0)  # squared distances: Lance-Williams for Ward
    np.fill_diagonal(d, np.inf)
    size = np.ones(n)
    active = np.ones(n, bool)
    label = list(range(n))
    merges, chain = [], []
    while active.sum() > 1:
        if not chain:
            chain = [int(np.flatnonzero(active)[0])]
        a = chain[-1]
        row = np.where(active, d[a], np.inf)
        row[a] = np.inf
        b = int(np.argmin(row))
        if len(chain) > 1 and row[chain[-2]] <= row[b]:
            b = chain[-2]
        if len(chain) > 1 and b == chain[-2]:
            chain = chain[:-2]
            i, j = min(a, b), max(a, b)
            dij, si, sj = d[i, j], size[i], size[j]
            new = ((size + si) * d[i] + (size + sj) * d[j] - size * dij) / (size + si + sj)
            d[i], d[:, i] = new, new
            d[i, i] = np.inf
            d[j], d[:, j] = np.inf, np.inf
            active[j] = False
            size[i] = si + sj
            merges.append((label[i], label[j], float(np.sqrt(max(dij, 0.0)))))
            label[i] = n + len(merges) - 1
        else:
            chain.append(b)
    # The chain finds merges out of height order; Ward is reducible, so in height order every cluster exists
    # before it is merged (ties kept in the order found). Renumber the clusters to match the new order.
    order = sorted(range(len(merges)), key=lambda m: (merges[m][2], m))
    renumber = {n + m: n + k for k, m in enumerate(order)}
    return [(renumber.get(merges[m][0], merges[m][0]), renumber.get(merges[m][1], merges[m][1]), merges[m][2])
            for m in order]


def cut(merges: list[tuple[int, int, float]], n: int, k: int) -> list[int]:
    """The rows' clusters when the tree is cut into k, numbered 0…k−1 in the order of their first row."""
    parent = list(range(2 * n))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for m, (a, b, _) in enumerate(merges[:max(n - k, 0)]):
        parent[root(a)] = n + m
        parent[root(b)] = n + m
    names: dict[int, int] = {}
    return [names.setdefault(root(i), len(names)) for i in range(n)]


def silhouette(x, labels: list[int]) -> float:
    """The mean silhouette of the rows under these labels, on cosine distance."""
    import numpy as np
    lab = np.array(labels)
    groups = np.unique(lab)
    if len(groups) < 2:
        return 0.0
    dist = 1 - x @ x.T
    counts = np.array([(lab == g).sum() for g in groups])
    sums = np.stack([dist[:, lab == g].sum(1) for g in groups], 1)
    own = np.searchsorted(groups, lab)
    n_own = counts[own]
    a = np.where(n_own > 1, sums[np.arange(len(lab)), own] / np.maximum(n_own - 1, 1), 0.0)
    means = sums / counts
    means[np.arange(len(lab)), own] = np.inf
    b = means.min(1)
    s = np.where(n_own > 1, (b - a) / np.maximum(np.maximum(a, b), 1e-12), 0.0)
    return float(s.mean())


def group(x, k: int | None = None) -> tuple[list[int], dict]:
    """The rows (voiceprints) in k voices, or in the k of 2…MAX_VOICES with the best silhouette (1 when even that
    is below MIN_SILHOUETTE). Returns the labels and how they were chosen."""
    n = len(x)
    if n < 3 or k == 1:
        return [0] * n, {"k": 1, "scores": {}, "chosen": "given" if k == 1 else "too few pieces"}
    merges = ward(x)
    if k:
        labels = cut(merges, n, min(k, n))
        return labels, {"k": min(k, n), "scores": {}, "chosen": "given"}
    scores = {}
    for kk in range(2, min(MAX_VOICES, n - 1) + 1):
        scores[kk] = round(silhouette(x, cut(merges, n, kk)), 3)
    best = max(scores, key=scores.get) if scores else 1
    if not scores or scores[best] < MIN_SILHOUETTE:
        return [0] * n, {"k": 1, "scores": scores, "chosen": "silhouette"}
    return cut(merges, n, best), {"k": best, "scores": scores, "chosen": "silhouette"}


def assign(x, labels: list[int], y) -> list[int]:
    """Rows of y (short pieces) each given the voice whose centre is nearest."""
    import numpy as np
    if len(y) == 0:
        return []
    lab = np.array(labels)
    centres = np.stack([x[lab == g].mean(0) for g in sorted(set(labels))])
    centres /= np.maximum(np.linalg.norm(centres, axis=1, keepdims=True), 1e-9)
    return [int(i) for i in np.argmax(y @ centres.T, 1)]


def split_track(audio: Path, segments: list[dict], k: int | None = None) -> dict:
    """One track's pieces, each with its voice (0…k−1), and how the voices were chosen. The voiceprints of the
    pieces are returned too (`prints`, a list of lists) for the meeting's work folder: merge and split re-group them
    without hearing the track again."""
    ps = pieces(segments)
    if why := available():
        return {"pieces": [{**p, "voice": 0} for p in ps], "how": {"k": 1, "chosen": why}, "prints": []}
    import numpy as np
    sound = samples(audio)
    usable = [i for i, p in enumerate(ps) if p["end"] - p["start"] >= SHORT]
    prints = voiceprints(sound, [(ps[i]["start"], ps[i]["end"]) for i in usable])
    lengths = [ps[i]["end"] - ps[i]["start"] for i in usable]
    candidates = sorted((j for j in range(len(usable)) if lengths[j] >= LONG), key=lambda j: -lengths[j])
    long = sorted(candidates[:max(GROUP_ON, min(GROUP_MAX, len(candidates) // 4))])
    labels, how = group(prints[long], k) if len(long) >= 3 else ([0] * len(long), {"k": 1, "chosen": "too few long pieces"})
    voice = {usable[j]: lab for j, lab in zip(long, labels)}
    rest = [j for j in range(len(usable)) if usable[j] not in voice]
    if rest:
        given = assign(prints[long], labels, prints[rest]) if len(set(labels)) > 1 else [0] * len(rest)
        for j, lab in zip(rest, given):
            voice[usable[j]] = lab
    for i, p in enumerate(ps):
        p["voice"] = voice[i] if i in voice else neighbour(ps, voice, i)
    how["pieces"] = len(ps)
    how["grouped_on"] = len(long)
    return {"pieces": ps, "how": how, "prints": {str(usable[j]): [round(v, 5) for v in prints[j].tolist()]
                                                 for j in range(len(usable))}}


def neighbour(ps: list[dict], voice: dict, i: int) -> int:
    """The voice of a piece too short for a voiceprint ("Oui."): the piece before it in its segment, else the one
    after, else the nearest piece in time that has one."""
    seg = ps[i]["segment"]
    for j in (i - 1, i + 1):
        if 0 <= j < len(ps) and ps[j]["segment"] == seg and j in voice:
            return voice[j]
    if not voice:
        return 0
    return voice[min(voice, key=lambda j: abs(ps[j]["start"] - ps[i]["start"]))]


def regroup(prints: dict, indices: list[int], k: int) -> list[int]:
    """Some pieces' voiceprints grouped again in k (a voice split in two): their labels, 0…k−1."""
    import numpy as np
    have = [i for i in indices if str(i) in prints]
    if len(have) < k:
        return [0] * len(indices)
    x = np.array([prints[str(i)] for i in have])
    labels, _ = group(x, k)
    found = dict(zip(have, labels))
    out, last = [], 0
    for i in indices:
        last = found.get(i, last)
        out.append(last)
    return out

