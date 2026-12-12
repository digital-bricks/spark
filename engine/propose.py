"""propose: a meeting's summary and proposed facts, decisions, actions, questions and people, written on the Mac by
a local model through Ollama (ruling M1).

AI summaries overstate. So nothing the model writes is a fact until a person says so: every item is "proposed",
cites the turns it rests on, and is validated, edited or rejected in the window (meetings.edit_proposals). The
method is the one of the `local-llm-shortlist-picker` and `local-llm-enum-choice-confidence` prefabs: a small model
chooses better than it composes, so it reads the transcript in windows of a few minutes, each turn labelled with a
short number, and answers in Ollama's JSON-schema format; code checks every answer:

  - an item citing no turn of its window, or only turns that do not exist, is dropped;
  - only what both sides agreed can be a decision: a decision said "stated" or "suggested" arrives as an open
    question (a remark never becomes a decision on its own);
  - an item citing a masked line (health.py), or whose own words are about a person's health, is marked sensitive
    and starts unticked in the window;
  - the same item from two windows is one, citing both.

Masked lines reach the model as "[passage masqué : santé]". Ollama runs on this Mac (http://127.0.0.1:11434 unless
$SPARK_OLLAMA says otherwise); nothing leaves it.
"""

import difflib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import health
from .ingest import mmss, write
from .meetings import Refused

KINDS = ("fact", "decision", "action", "person", "question")
FIRMNESS = ("agreed", "stated", "suggested")
MODEL = "gemma4:12b-it-qat"
WINDOW = 240.0        # seconds of the meeting a call reads
MAX_CHARS = 7000      # …and at most this much of its text
TAIL = 60.0           # a last part shorter than this goes with the one before
NUM_CTX = 8192
TIMEOUT = 600         # seconds for one call: the 12b model on an M1 takes one to two minutes a window
SAME_ITEM = 0.75      # two items of one kind this alike are one


def ollama_url() -> str:
    return os.environ.get("SPARK_OLLAMA", "http://127.0.0.1:11434").rstrip("/")


def model_of(work: Path) -> str:
    from .settings import saved
    return saved(work).get("ollama_model") or MODEL


def status(work: Path) -> dict:
    """Whether the local model can be used: Ollama answering, and the model pulled."""
    try:
        with urllib.request.urlopen(ollama_url() + "/api/tags", timeout=3) as resp:
            names = [m["name"] for m in json.load(resp).get("models", [])]
    except (OSError, ValueError):
        return {"ready": False, "why": "Ollama is not running on this Mac (ollama.com, then `ollama serve`)",
                "model": model_of(work)}
    model = model_of(work)
    if model not in names:
        return {"ready": False, "why": f"the model {model} is not pulled: `ollama pull {model}`", "model": model,
                "models": names}
    return {"ready": True, "model": model, "models": names}


SCHEMA = {
    "type": "object",
    "properties": {
        "gist": {"type": "string"},
        "items": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": list(KINDS)},
                "firmness": {"type": "string", "enum": list(FIRMNESS)},
                "text": {"type": "string"},
                "who": {"type": "string"},
                "due": {"type": "string"},
                "turns": {"type": "array", "items": {"type": "integer"}},
            },
            "required": ["kind", "firmness", "text", "turns"],
        }},
    },
    "required": ["gist", "items"],
}

PROMPT = {
    "fr": """Tu lis un extrait d'une réunion, tour de parole par tour de parole. Chaque tour commence par son numéro entre crochets, son heure et qui parle.

Relève ce qui compte, et seulement ce qui a été dit :
- fact : un fait donné (un chiffre, une date, un état des choses) ;
- decision : une décision que les deux côtés ont acceptée explicitement ;
- action : quelqu'un fera quelque chose ; who = qui, due = pour quand, seulement si c'est dit ;
- person : une personne ou une organisation citée qui n'est pas dans la réunion (text = son nom et qui elle est) ;
- question : une question restée ouverte.

firmness : agreed si les deux côtés ont dit oui ; stated si une personne l'affirme ; suggested si c'est une idée, une possibilité, « on pourrait ».
turns : les numéros des tours où c'est dit. Jamais d'élément sans tour.
text : une phrase courte, en français, sans inventer ni arrondir.
Rien sur la santé ou le handicap de personne. Ignore les passages masqués.
Au plus 8 éléments ; aucun si rien ne compte. gist : une phrase sur ce dont parle l'extrait.

{context}

L'extrait :
{turns}""",
    "en": """You are reading part of a meeting, turn by turn. Each turn starts with its number in brackets, its time and who is speaking.

Note what matters, and only what was said:
- fact: something stated (a number, a date, how things are);
- decision: a decision both sides explicitly accepted;
- action: someone will do something; who = who, due = by when, only if said;
- person: a person or organisation mentioned who is not in the meeting (text = their name and who they are);
- question: a question left open.

firmness: agreed if both sides said yes; stated if one person asserts it; suggested if it is an idea, a possibility, "we could".
turns: the numbers of the turns where it is said. Never an item without a turn.
text: one short sentence, in English, inventing and rounding nothing.
Nothing about anyone's health or disability. Ignore masked passages.
At most 8 items; none if nothing matters. gist: one sentence on what this part is about.

{context}

The part:
{turns}""",
}
# A note (mode notes): written or dictated after a call that was not recorded, by one person. Its lines are "turns"
# to the model all the same, so the rest of PROMPT holds.
NOTES_INTRO = {
    "fr": ("Tu lis un extrait d'une réunion, tour de parole par tour de parole. Chaque tour commence par son numéro entre crochets, son heure et qui parle.",
           "Tu lis des notes qu'une personne a écrites ou dictées après une réunion qui n'a pas été enregistrée, ligne par ligne. Chaque ligne (un « tour ») commence par son numéro entre crochets et qui l'a écrite. « Nous », « on » : l'auteur et les autres personnes de la réunion. Une décision est agreed seulement si les notes disent qu'elle a été acceptée."),
    "en": ("You are reading part of a meeting, turn by turn. Each turn starts with its number in brackets, its time and who is speaking.",
           "You are reading notes one person wrote or dictated after a meeting that was not recorded, line by line. Each line (a \"turn\") starts with its number in brackets and who wrote it. \"We\": the writer and the others in the meeting. A decision is agreed only if the notes say it was accepted."),
}


def prompt_for(lang: str, mode: str | None) -> str:
    if mode != "notes":
        return PROMPT[lang]
    was, now = NOTES_INTRO[lang]
    return PROMPT[lang].replace(was, now)


CONTEXT_PROMPT = {
    "fr": """Voici, dans l'ordre, une phrase sur chaque partie d'une réunion « {title} » ({description}). Écris en 2 à 4 phrases, en français, de quoi la réunion a parlé, sans rien ajouter. Rien sur la santé ou le handicap de personne.

{gists}""",
    "en": """Here, in order, is one sentence on each part of a meeting "{title}" ({description}). Write in 2 to 4 sentences, in English, what the meeting was about, adding nothing. Nothing about anyone's health or disability.

{gists}""",
}


def chat(model: str, prompt: str, schema: dict) -> dict:
    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "format": schema, "stream": False,
            "think": False, "keep_alive": "5m", "options": {"temperature": 0.2, "num_ctx": NUM_CTX}}
    req = urllib.request.Request(ollama_url() + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            answer = json.load(resp)
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"Ollama refused: {exc.read().decode(errors='replace')[:300]}") from None
    except OSError as exc:
        raise SystemExit(f"Ollama did not answer ({exc}): is it running?") from None
    content = answer.get("message", {}).get("content", "")
    try:
        found = json.loads(content)
    except ValueError:
        found = {"items": [], "gist": "", "unreadable": content[:500]}
    found["_seconds"] = round(answer.get("total_duration", 0) / 1e9, 1)
    found["_tokens"] = [answer.get("prompt_eval_count"), answer.get("eval_count")]
    return found


def windows(turns: list[dict]) -> list[list[dict]]:
    out, cur = [], []
    for t in turns:
        # a note's turns have no time (mode notes): its parts are cut by characters alone
        timed = t["end"] is not None and cur and cur[0]["start"] is not None
        if cur and (timed and t["end"] - cur[0]["start"] > WINDOW or sum(len(x["text"]) for x in cur) + len(t["text"]) > MAX_CHARS):
            out.append(cur)
            cur = []
        cur.append(t)
    if cur:
        out.append(cur)
    # A last part of a few seconds is a whole call for a goodbye (17 Nov call: 19:14–19:29): it goes with the part
    # before when the two still fit, a little over MAX_CHARS being well inside NUM_CTX.
    if len(out) > 1 and out[-1][-1]["end"] is not None and out[-1][0]["start"] is not None \
            and out[-1][-1]["end"] - out[-1][0]["start"] < TAIL \
            and sum(len(x["text"]) for x in out[-2] + out[-1]) <= MAX_CHARS * 1.25:
        out[-2:] = [out[-2] + out[-1]]
    return out


def checked(raw: dict, window: list[dict], first: int, lines: dict) -> list[dict]:
    """One window's answer, checked: items with turns of the window only, their cites as lines, the decisions
    not agreed made questions, the sensitive marked."""
    out = []
    for it in raw.get("items", []) if isinstance(raw.get("items"), list) else []:
        if not isinstance(it, dict) or it.get("kind") not in KINDS or not str(it.get("text", "")).strip():
            continue
        turns = [n for n in it.get("turns", []) if isinstance(n, int) and first <= n < first + len(window)]
        if not turns:
            continue
        cited = [window[n - first] for n in sorted(set(turns))]
        item = {"kind": it["kind"], "text": str(it["text"]).strip(), "firmness": it.get("firmness", "stated"),
                "cites": [{"line": t["lines"][0], "at": t["at"]} for t in cited]}
        if item["firmness"] not in FIRMNESS:
            item["firmness"] = "stated"
        for k in ("who", "due"):
            if str(it.get(k, "")).strip():
                item[k] = str(it[k]).strip()
        if item["kind"] == "decision" and item["firmness"] != "agreed":
            item["kind"], item["downgraded"] = "question", "a decision not agreed by both sides"
        if any(health.masked(lines[i]) for t in cited for i in t["lines"] if i in lines) or \
                health.terms_in(item["text"], "fr") and item["kind"] != "person":
            item["sensitive"] = True
        out.append(item)
    return out


def merged(items: list[dict]) -> list[dict]:
    out = []
    for it in items:
        same = next((o for o in out if o["kind"] == it["kind"] and difflib.SequenceMatcher(
            None, o["text"].lower(), it["text"].lower()).ratio() >= SAME_ITEM), None)
        if same:
            have = {c["line"] for c in same["cites"]}
            same["cites"] += [c for c in it["cites"] if c["line"] not in have]
            same["sensitive"] = same.get("sensitive", False) or it.get("sensitive", False)
            for k in ("who", "due"):
                if k in it and k not in same:
                    same[k] = it[k]
        else:
            out.append(dict(it))
    return out


def checked_item(op: dict, lines: dict, item_id: str) -> dict:
    """An item a person adds (meetings.edit_proposals' "add"): its kind, text and the lines it rests on."""
    if op.get("kind") not in KINDS:
        raise Refused(f"kind must be one of {', '.join(KINDS)}")
    text = op.get("text")
    if not isinstance(text, str) or not text.strip():
        raise Refused("text: the item, as text")
    cites = op.get("cites") or []
    if not isinstance(cites, list) or not cites or any(c not in lines for c in cites):
        raise Refused("cites: the ids of the lines it rests on (L12…)")
    item = {"id": item_id, "kind": op["kind"], "text": text.strip(), "firmness": "stated",
            "cites": [{"line": c, "at": mmss(lines[c]["start"])} for c in cites]}
    for k in ("who", "due"):
        if isinstance(op.get(k), str) and op[k].strip():
            item[k] = op[k].strip()
    return item


def run(work: Path, slug: str) -> dict:
    """The CLI's `meeting-propose`: proposals.json and summary.md. Proposals already reviewed are kept: the new ones
    replace only the items still proposed."""
    from . import meetings
    d = meetings.folder(slug, work)
    m = meetings.load(d / "meeting.json")
    ready = status(work)
    if not ready["ready"]:
        raise SystemExit(ready["why"])
    model = ready["model"]
    view = meetings.transcript(work, slug, masked_text=True)
    lines = {l["id"]: l for l in meetings.load(d / "transcript.json")["lines"]}
    turns = view["turns"]
    if not turns:
        raise SystemExit("nothing was said in this meeting")
    lang = "fr" if m["language"] == "fr" else "en"
    context = (("Réunion : " if lang == "fr" else "Meeting: ") + m["title"]
               + (f" — {m['description']}" if m.get("description") else "")
               + ("\nParticipants : " if lang == "fr" else "\nPeople: ") + ", ".join(view["speakers"].values()))
    parts = windows(turns)
    print(f"[propose] {len(turns)} turns in {len(parts)} parts, {model} on this Mac", flush=True)
    raws, items, gists, started, n = [], [], [], time.time(), 1
    for k, window in enumerate(parts, 1):
        text = "\n".join(f"[{n + i}] " + (f"{t['at']} " if t["at"] else "") + f"{t['name']}: {t['text']}"
                         for i, t in enumerate(window))
        span = f"{window[0]['at']}–{mmss(window[-1]['end'])}" if window[0]["at"] else f"lines {n}–{n + len(window) - 1}"
        print(f"  part {k} of {len(parts) + 1}: {span}", flush=True)
        raw = chat(model, prompt_for(lang, m.get("mode")).replace("{context}", context).replace("{turns}", text), SCHEMA)
        raws.append({"part": k, "first": n, **raw})
        items += checked(raw, window, n, lines)
        if isinstance(raw.get("gist"), str) and raw["gist"].strip():
            gists.append(raw["gist"].strip())
        n += len(window)
    print(f"  part {len(parts) + 1} of {len(parts) + 1}: the context", flush=True)
    ctx = chat(model, CONTEXT_PROMPT[lang].format(title=m["title"], description=m.get("description") or "—",
                                                  gists="\n".join(f"- {g}" for g in gists)),
               {"type": "object", "properties": {"context": {"type": "string"}}, "required": ["context"]})
    raws.append({"part": "context", **ctx})
    new = merged(items)
    old = meetings.load(d / "proposals.json") or {"items": []}
    kept = [i for i in old["items"] if i["status"] != "proposed"]
    for i, it in enumerate(new):
        it.update(status="proposed", written_by="local")
    all_items = kept + new
    for i, it in enumerate(all_items, 1):
        it["id"] = f"P{i}"
    data = {"written_by": "local", "model": model, "made": meetings.now_iso(),
            "seconds": round(time.time() - started, 1), "parts": len(parts),
            "context": str(ctx.get("context", "")).strip(), "items": all_items}
    write(d / "30-propose-raw.json", raws)
    write(d / "proposals.json", data)
    meetings.write_summary(d)
    dropped = sum(len(r.get("items", [])) for r in raws if isinstance(r.get("items"), list)) - len(items)
    print(f"  {len(new)} proposed ({dropped} dropped: no turn of their part), {len(kept)} reviewed kept, "
          f"{data['seconds']:.0f} s", flush=True)
    print(f"  -> {d / 'proposals.json'}")
    return data
