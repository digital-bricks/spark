"""rooms: the lesson room. A trainer shows HTML pages (Claude's activities, slides, a word list)
to a learner during a call held elsewhere (Zoom, Meet, Teams); the learner sees them live in a plain browser, gets
control, draws on them; when the lesson ends, a pack for the learner is written: every tab as a replay with its final
state and answers, the notes, and the call's transcript when Meetings recorded it.

The pages run only in the trainer's browser (room/web/trainer.js); the learner gets a mirror (rrweb live mode) through
a relay (room/relay/: on this Mac for now, a Cloudflare Worker later). This module is the engine's half: the rooms'
folders, the tabs' pages (served with room/web/shim.js on top), the log the trainer's page sends, the pack.

A room lives in work/_rooms/<slug>/:

  room.json            title, the relay, the keys (readable by this user only), the tabs, when it started and ended
  tabs/<n>/page.html   a tab's page as given, its local images, sounds, styles and scripts put inside it
  tabs/<n>/events.jsonl  its rrweb events, one a line, as the trainer's page recorded them (epoch ms)
  log.jsonl            everything else, one record a line: {t, k, …} (k: tab, tabs, control, peer, ink, sound, state,
                       note, result, notes, final, input, ask, mic, open, end)
  pack.json            where the pack went
  share.json           when the pack was shared with the learner through the relay, until when, what was in it

The keys: `secret` is the learner's (in the link's #fragment; for an end-to-end room the browsers derive from it the
relay's password and the AES key, so the relay never sees it), `trainer_key` the trainer's password at the relay,
`tab_key` the tabs' pages' (a page is served to "localhost" only, never to the trainer page's origin), `pack_key` the
pack's preview.
"""

import base64
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from . import meetings
from .ingest import write

FOLDER = "_rooms"
FORMAT = "spark-room/1"
PARTIAL = ".partial"
HERE = Path(__file__).resolve().parent
ROOM_DIR = Path(os.environ.get("SPARK_ROOM_DIR") or HERE.parent / "room")
WEB = ROOM_DIR / "web"
RRWEB = ROOM_DIR / "node_modules" / "rrweb" / "dist"
MAX_PAGE = 15 * 1024 * 1024  # a tab's page with what is put inside it, as the activities skill's own limit
KINDS = {"tab", "tabs", "control", "peer", "ink", "sound", "state", "note", "result", "notes", "final", "input", "ask",
         "mic", "open", "end", "chat", "yt", "view", "nav", "video", "look",
         "inkwho", "own"}  # a class: who may draw; Everyone does it on or off for a tab
NOTE_FIELDS = ("notes", "homework", "links", "learner")
KEEP_DAYS = 30  # a room's own folder (its raw log) after its pack is written, unless the settings say otherwise
                # (room_keep_days); the pack itself is the learner's
_lock = threading.Lock()


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def root(work: Path) -> Path:
    return work / FOLDER


def folder(work: Path, slug: str) -> Path:
    if not re.fullmatch(r"[\w-]{1,80}", slug or ""):
        raise Refused(400, f"no room {slug!r}")
    d = root(work) / slug
    if not (d / "room.json").exists():
        raise Refused(404, f"no room {slug!r}")
    return d


def load(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def save(d: Path, room: dict) -> None:
    write(d / "room.json", room)
    os.chmod(d / "room.json", 0o600)  # the keys


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def slug_for(work: Path, title: str) -> str:
    base = re.sub(r"[^\w]+", "-", title.lower(), flags=re.ASCII).strip("-")[:40] or "lesson"
    base = f"{datetime.now():%Y-%m-%d}-{base}"
    slug, i = base, 2
    while (root(work) / slug).exists():
        slug, i = f"{base}-{i}", i + 1
    return slug


# --------------------------------------------------------------------------
# 1. the relay: a remote one (a Worker, once deployed), or the local one, started by the engine
# --------------------------------------------------------------------------

def lan_address() -> str:
    """This Mac's address on its network (the route a packet would take; nothing is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))  # TEST-NET-1: a route lookup only
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class Relay:
    """The local relay (room/relay/node.mjs) as the engine's child, started when the first room needs it and stopped
    with the engine. `lan`: listening on the network, for a learner on the same Wi-Fi."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.port = 0
        self.lan = False

    def node(self) -> str:
        found = os.environ.get("SPARK_NODE") or shutil.which("node")
        if not found:
            raise Refused(409, "the lesson room's relay needs Node.js on this computer (SPARK_NODE, or node on the PATH)")
        return found

    def ensure(self, lan: bool) -> dict:
        if self.proc and self.proc.poll() is None and self.lan == lan:
            return self.view()
        self.close()
        if not (RRWEB / "rrweb.umd.min.cjs").exists():
            raise Refused(409, "the lesson room is not installed: run `npm ci` in room/")
        argv = [self.node(), str(ROOM_DIR / "relay" / "node.mjs"), "--port", "0", "--print", "--stop-with-stdin"]
        if lan:
            argv.append("--lan")
        if extra := os.environ.get("SPARK_ROOM_RELAY_ARGS"):  # a test's: --delay <ms> (an internet's latency), --stats
            argv += extra.split()
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        line = self.proc.stdout.readline().decode()
        try:
            self.port = json.loads(line)["port"]
        except (ValueError, KeyError):
            self.close()
            raise Refused(500, f"the relay did not start: {line.strip()!r}")
        self.lan = lan
        return self.view()

    def view(self) -> dict:
        host = lan_address() if self.lan else "127.0.0.1"
        return {"http": f"http://{host}:{self.port}", "ws": f"ws://{host}:{self.port}", "local": True, "lan": self.lan}

    def close(self) -> None:
        if self.proc:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()
            self.proc = None


def calls_relay() -> str | None:
    """Spark Calls' relay, as the app's Settings, Calls has it (one relay for calls and lessons).
    The shell names its file in SPARK_CALLS_CONFIG; only the address is read, never the key beside it."""
    f = os.environ.get("SPARK_CALLS_CONFIG")
    try:
        relay = json.loads(Path(f).read_text()).get("relay") if f else None
    except (OSError, ValueError, AttributeError):
        return None
    return relay if isinstance(relay, str) and relay else None


def remote_relay(url: str) -> dict:
    """A relay elsewhere: https, or http on this computer (wrangler dev, a drive): a browser counts both as secure, so
    the frames are still sealed end to end."""
    url = url.rstrip("/")
    if re.fullmatch(r"https://[\w.-]+(:\d+)?(/[\w./-]*)?", url):
        return {"http": url, "ws": "wss://" + url.removeprefix("https://"), "local": False, "lan": False}
    if re.fullmatch(r"http://(127\.0\.0\.1|localhost)(:\d+)?", url):
        return {"http": url, "ws": "ws://" + url.removeprefix("http://"), "local": False, "lan": False}
    raise Refused(400, "a relay is an https:// address")


# --------------------------------------------------------------------------
# 2. rooms and tabs
# --------------------------------------------------------------------------

def create(work: Path, relay: dict, title: str, learner: str = "") -> str:
    title = (title or "").strip()[:120] or "Lesson"
    root(work).mkdir(parents=True, exist_ok=True)
    slug = slug_for(work, title)
    d = root(work) / slug
    (d / "tabs").mkdir(parents=True)
    d.chmod(0o700)  # the keys, the log: this user's alone, even in the moment a save replaces room.json
    # e2e needs WebCrypto in the learner's browser: https, or this computer. A learner on the LAN is on plain http.
    e2e = not relay["lan"]
    room = {"slug": slug, "id": str(uuid.uuid4()), "room": secrets.token_urlsafe(16), "title": title,
            "learner": (learner or "").strip()[:80], "created": now_iso(), "created_ms": int(time.time() * 1000),
            "ended": None, "relay": relay, "e2e": e2e,
            "secret": secrets.token_urlsafe(16), "trainer_key": secrets.token_urlsafe(24),
            "tab_key": secrets.token_urlsafe(16), "pack_key": secrets.token_urlsafe(16),
            "consent": {"learner_notice": True, "at": now_iso()},
            "notes": {f: "" for f in NOTE_FIELDS},
            "tabs": [{"n": 1, "title": "Notes", "kind": "notes", "added": time.time(), "show": False}], "next": 2}
    save(d, room)
    return slug


def learner_link(room: dict) -> str:
    return f"{room['relay']['http']}/r/{room['room']}#k={room['secret']}" + ("&e=1" if room["e2e"] else "")


def tab_url(room: dict, port: int, n: int) -> str:
    return f"http://localhost:{port}/rooms/{room['slug']}/t/{room['tab_key']}/{n}/page.html"


def ordered(tabs: list[dict]) -> list[dict]:
    return sorted(tabs, key=lambda t: (t["kind"] == "notes", t["n"]))


def detail(work: Path, slug: str, port: int, trainer: bool = False) -> dict:
    """The room as Claude and the window see it; with `trainer`, the keys its page needs too."""
    d = folder(work, slug)
    room = load(d / "room.json")
    out = {k: room[k] for k in ("slug", "title", "learner", "created", "ended", "e2e")}
    out["learner_link"] = learner_link(room)
    out["trainer_url"] = f"http://127.0.0.1:{port}/rooms/{slug}/trainer"
    out["relay"] = {k: room["relay"][k] for k in ("http", "local", "lan")}
    out["tabs"] = [{**{k: t[k] for k in ("n", "title", "kind", "added", "show")},
                    **{k: t[k] for k in ("source", "pages", "video", "start", "site") if k in t},
                    **({"url": tab_url(room, port, t["n"])} if t["kind"] == "page" and trainer else {})}
                   for t in ordered(room["tabs"])]
    out["pack"] = load(d / "pack.json")
    if trainer:
        out.update({k: room[k] for k in ("room", "secret", "trainer_key", "notes", "consent")})
        out["relay_ws"] = room["relay"]["ws"]
    return out


def listing(work: Path) -> list[dict]:
    sweep(work)
    found = []
    for d in sorted(root(work).glob("*/room.json")) if root(work).exists() else []:
        r = load(d)
        if r:
            found.append({"slug": r["slug"], "title": r["title"], "learner": r.get("learner", ""), "created": r["created"],
                          "ended": r["ended"], "tabs": len(r["tabs"]), "pack": (load(d.parent / "pack.json") or {}).get("folder")})
    return sorted(found, key=lambda r: r["created"], reverse=True)


def sweep(work: Path, days: int | None = None) -> list[str]:
    """A room's own folder goes `days` after its pack was written (the creator's room_keep_days, 30 unless they
    chose otherwise): the pack is what is kept."""
    if days is None:
        from . import settings  # settings reads dub, which reads publish
        days = settings.saved(work).get("room_keep_days")
        days = days if days in settings.ROOM_KEEP_DAYS else KEEP_DAYS  # a file written by hand is not trusted
    gone = []
    for p in root(work).glob("*/pack.json") if root(work).exists() else []:
        made = load(p) or {}
        if made.get("at_ms") and time.time() * 1000 - made["at_ms"] > days * 86400e3:
            shutil.rmtree(p.parent, ignore_errors=True)
            gone.append(p.parent.name)
    return gone


# an attribute's value, quoted or bare: <img src="a.png">, <img src=a.png>
VALUE = r"""(?:(?P<q>["'])(?P<qv>[^"']+)(?P=q)|(?P<bv>[^\s"'>]+))"""
ASSET = re.compile(r"""(?P<pre><(?:img|audio|video|source|script|link|input)\b[^>]*?\s(?:src|href)\s*=\s*)""" + VALUE, re.I)


def value(m) -> str:
    return m.group("qv") or m.group("bv")


def inline_assets(html: str, base: Path) -> tuple[str, list[str]]:
    """A page from a file, with what it loads from beside it put inside it (data: URLs, <style>, <script>), so the
    learner's mirror can show it: the learner's browser cannot reach this computer. Addresses on the web are left."""
    missing, base = [], base.resolve()

    def local(ref: str) -> Path | None:
        if re.match(r"^(?:[a-z][\w+.-]*:|//|#)", ref, re.I):
            return None
        p = (base / ref.split("#")[0].split("?")[0]).resolve()
        if not p.is_relative_to(base) or not p.is_file():
            missing.append(ref)
            return None
        return p

    def link(m):
        p = local(value(m))
        if not p:
            return m.group(0)
        return f'{m.group("pre")}"{data_url(p)}"'

    def script(m):
        p = local(value(m))
        if not p:
            return m.group(0)
        body = p.read_text(errors="replace").replace("</script", "<\\/script")
        return f"<script{m.group('a')}{m.group('b')}>{body}</script>"

    def data_url(p: Path) -> str:
        return f"data:{mimetypes.guess_type(p.name)[0] or 'application/octet-stream'};base64,{base64.b64encode(p.read_bytes()).decode()}"

    def css(text: str, folder: Path) -> str:  # url(font.woff2), url(img.png) in a stylesheet: relative to it
        def one(m):
            ref = m.group(2)
            if re.match(r"^(?:[a-z][\w+.-]*:|//|#)", ref, re.I):
                return m.group(0)
            p = (folder / ref.split("#")[0].split("?")[0]).resolve()
            if not p.is_relative_to(base) or not p.is_file():
                missing.append(ref)
                return m.group(0)
            return f"url({data_url(p)})"
        return re.sub(r"""url\(\s*(["']?)([^"')]+)\1\s*\)""", one, text)

    def style(m):
        p = local(value(m))
        return f"<style>{css(p.read_text(errors='replace'), p.parent)}</style>" if p else m.group(0)

    html = re.sub(r"""<script\b(?P<a>[^>]*?)\s+src\s*=\s*""" + VALUE + r"""(?P<b>[^>]*)>\s*</script>""", script, html, flags=re.I)
    html = re.sub(r"""<link\b(?=[^>]*rel\s*=\s*["']?stylesheet)[^>]*?href\s*=\s*""" + VALUE + r"""[^>]*>""", style, html,
                  flags=re.I)
    html = re.sub(r"(<style\b[^>]*>)(.*?)(</style>)", lambda m: m.group(1) + css(m.group(2), base) + m.group(3), html,
                  flags=re.I | re.S)
    html = ASSET.sub(link, html)
    return html, sorted(set(missing))


# what a tab can be made from (the trainer's Add a tab menu): each becomes a page the mirror carries
IMAGE = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif"}
AUDIO = {".mp3", ".m4a", ".aac", ".wav", ".ogg", ".oga", ".opus", ".flac"}
VIDEO = {".mp4", ".m4v", ".webm", ".mov"}
PDF_WIDTH, PDF_PAGES = 1400, 60
MAX_FILE = MAX_PAGE * 3 // 4 - 64 * 1024  # a file inside a page grows by a third (base64): about 11 MB
YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def source_of(name: str) -> str | None:
    ext = Path(name).suffix.lower()
    return ("page" if ext in (".html", ".htm") else "image" if ext in IMAGE else "audio" if ext in AUDIO
            else "video" if ext in VIDEO else "pdf" if ext == ".pdf" else None)


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _data(name: str, data: bytes) -> str:
    kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
    if name.lower().endswith(".m4a"):
        kind = "audio/mp4"
    return f"data:{kind};base64,{base64.b64encode(data).decode()}"


# The pages made from a file: dark, as Spark Calls is, and marked (meta spark-tab) so the shim does not draw their
# pictures again into the mirror (rrweb's inlineImages would turn each into a second, larger copy).
_HEAD = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,'
         'initial-scale=1"><meta name="spark-tab" content="{kind}"><title>{title}</title><style>html,body{{margin:0;'
         'height:100%;background:#1b1a17;color:#f2ead8;font:500 18px system-ui,-apple-system,sans-serif}}{css}</style>'
         '</head><body>')
_PDF_SCRIPT = """<script>(function(){var imgs=document.querySelectorAll('#pg img'),i=0,at=document.getElementById('at'),
prev=document.getElementById('prev'),next=document.getElementById('next');
function paint(){at.textContent='Page '+(i+1)+' of '+imgs.length;prev.disabled=i===0;next.disabled=i===imgs.length-1;
dispatchEvent(new CustomEvent('spark-view',{detail:{pg:i+1}}));}
function go(k){k=Math.max(0,Math.min(imgs.length-1,k));if(k===i)return;imgs[i].className='';i=k;imgs[i].className='on';paint();}
prev.onclick=function(){go(i-1)};next.onclick=function(){go(i+1)};
addEventListener('keydown',function(e){if(/^(ArrowRight|ArrowDown|PageDown| )$/.test(e.key)){e.preventDefault();go(i+1)}
else if(/^(ArrowLeft|ArrowUp|PageUp)$/.test(e.key)){e.preventDefault();go(i-1)}});
if(document.readyState==='complete')paint();else addEventListener('load',paint);})();</script>"""


def pdf_pages(data: bytes) -> list[bytes]:
    """A PDF's pages as JPEGs, by macOS's PDFKit (engine/pdfpages.js): PDF_PAGES at most."""
    if sys.platform != "darwin":
        raise Refused(415, "a PDF tab needs a Mac for now: add its pages as pictures")
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "in.pdf"
        f.write_bytes(data)
        run = subprocess.run(["osascript", "-l", "JavaScript", str(HERE / "pdfpages.js"), str(f), tmp, str(PDF_WIDTH),
                              str(PDF_PAGES)], capture_output=True, text=True, timeout=120)
        try:
            said = json.loads(run.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise Refused(422, f"the PDF could not be read ({(run.stderr or 'no answer').strip().splitlines()[-1][:200]})")
        if said.get("error"):
            raise Refused(422, f"the PDF could not be read: {said['error']}")
        return [Path(o["f"]).read_bytes() for o in said["out"]]


def file_page(name: str, data: bytes, title: str) -> tuple[str, str, int]:
    """A tab's page made from a file: (html, source, pages). An activity as it is; a picture, a sound, a film or a
    PDF inside a page of its own, so the learner's browser gets it once, inside the mirror, and never reaches here."""
    source = source_of(name)
    t = _esc(title)
    if source is None:
        raise Refused(415, f"{name!r}: Spark adds an activity (.html), a picture, a PDF, a sound or a film as a tab")
    if source == "page":
        return data.decode("utf-8", errors="replace"), source, 0
    if source != "pdf" and len(data) > MAX_FILE:
        raise Refused(413, f"{name!r} is {len(data) / 1e6:.0f} MB: a tab takes {MAX_FILE / 1e6:.0f} MB at most. "
                           "Share a longer one with Present (the Mac's sound on)")
    if source == "image":
        css = "body{display:flex;align-items:center;justify-content:center}img{max-width:100%;max-height:100%;display:block}"
        return _HEAD.format(kind=source, title=t, css=css) + f'<img src="{_data(name, data)}" alt="{t}"></body></html>', source, 0
    if source == "audio":
        css = ("body{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:28px;padding:24px;"
               "box-sizing:border-box;text-align:center}.name{font-size:26px;font-weight:600}audio{width:min(640px,100%)}")
        return (_HEAD.format(kind=source, title=t, css=css) + f'<div class="name">{t}</div><audio controls preload="auto" '
                f'src="{_data(name, data)}"></audio></body></html>'), source, 0
    if source == "video":
        css = ("body{background:#000;display:flex;align-items:center;justify-content:center}"
               "video{max-width:100%;max-height:100%;display:block}")
        return (_HEAD.format(kind=source, title=t, css=css) + f'<video controls playsinline preload="auto" '
                f'src="{_data(name, data)}"></video></body></html>'), source, 0
    pages = pdf_pages(data)
    if not pages:
        raise Refused(422, "the PDF has no pages")
    css = ("html,body{overflow:hidden}#pg{position:absolute;inset:0 0 60px 0;display:flex;align-items:center;"
           "justify-content:center}#pg img{max-width:100%;max-height:100%;display:none;background:#fff}#pg img.on{display:block}"
           ".bar{position:absolute;left:0;right:0;bottom:0;height:60px;display:flex;align-items:center;justify-content:center;"
           "gap:16px;font-size:16px}.bar button{min-width:44px;min-height:44px;border-radius:22px;border:1px solid #5b4a2c;"
           "background:#2a2620;color:#f2ead8;font:inherit;padding:0 18px;cursor:pointer}.bar button:disabled{opacity:.4;cursor:default}")
    on = ' class="on"'
    imgs = "".join(f'<img{on if i == 0 else ""} src="data:image/jpeg;base64,{base64.b64encode(b).decode()}" '
                   f'alt="Page {i + 1}">' for i, b in enumerate(pages))
    html = (_HEAD.format(kind=source, title=t, css=css) + f'<div id="pg">{imgs}</div><div class="bar"><button id="prev" '
            f'type="button" disabled>‹ Previous</button><span id="at">Page 1 of {len(pages)}</span><button id="next" '
            f'type="button"{" disabled" if len(pages) == 1 else ""}>Next ›</button></div>{_PDF_SCRIPT}</body></html>')
    return html, source, len(pages)


def youtube_id(url: str) -> tuple[str, int]:
    """A YouTube video's id and start (seconds) from its link: watch?v=, youtu.be/, /shorts/, /embed/, /live/."""
    m = re.match(r"^\s*(?:https?://)?(?:www\.|m\.|music\.)?(?:youtube\.com|youtube-nocookie\.com|youtu\.be)(/[^\s]*)\s*$",
                 url or "", re.I)
    if not m:
        raise Refused(400, "youtube: a YouTube video's link (youtube.com/watch?v=…, youtu.be/…)")
    from urllib.parse import parse_qs, urlsplit
    u = urlsplit("https://x" + m.group(1))
    q = parse_qs(u.query)
    parts = [p for p in u.path.split("/") if p]
    vid = (q.get("v") or [""])[0] if parts[:1] == ["watch"] else parts[1] if len(parts) > 1 and parts[0] in (
        "shorts", "embed", "live", "v") else parts[0] if parts and "youtu.be" in url.lower() else ""
    if not YOUTUBE_ID.fullmatch(vid or ""):
        raise Refused(400, "youtube: no video in that link")
    t = (q.get("t") or q.get("start") or ["0"])[0]
    hms = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?", t) if t else None
    start = (int(hms.group(1) or 0) * 3600 + int(hms.group(2) or 0) * 60 + int(hms.group(3) or 0)) if hms else 0
    return vid, start


def web_address(given: str) -> str:
    """A web page's address for a web tab: http(s) only, "example.com/x" taken as https. Nothing on this computer or
    its network: a web tab is the trainer's browser for the internet, not a way into the Mac's own servers."""
    s = str(given or "").strip()
    if not s or len(s) > 2000 or re.search(r"\s", s):
        raise Refused(400, "web: a web page's address (https://…)")
    scheme = re.match(r"^([a-z][a-z0-9+-]*):", s, re.I)  # javascript:, file:, mailto: (a host has a dot or a port)
    if scheme and scheme.group(1).lower() not in ("http", "https") and not re.match(r"^[^/:]+:\d+(/|$)", s):
        raise Refused(400, "web: an http or https address")
    if not re.match(r"^https?://", s, re.I):
        s = "https://" + s
    u = urlsplit(s)
    try:
        u.port  # noqa: B018 (a port that is not a number raises)
    except ValueError:
        raise Refused(400, "web: that address has no valid port")
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise Refused(400, "web: an http or https address, with no name or password in it")
    host = u.hostname.lower()
    if os.environ.get("SPARK_WEB_TAB_LOCAL") != "1" and (host in ("localhost", "0.0.0.0") or host.endswith((".localhost", ".local"))
                                                         or re.match(r"^(127|10|192\.168|169\.254)\.", host)
                                                         or re.match(r"^172\.(1[6-9]|2\d|3[01])\.", host) or ":" in host):
        raise Refused(400, "web: an address on the internet, not this computer or its network")
    return u.geturl()


def youtube_title(vid: str) -> str:
    """The video's own title, from YouTube's public oEmbed (no key, no account): the tab's name when none is given.
    Empty when YouTube does not answer in a few seconds; the trainer's page then says "YouTube video"."""
    import urllib.parse
    import urllib.request
    url = "https://www.youtube.com/oembed?" + urllib.parse.urlencode({"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"})
    try:
        with urllib.request.urlopen(url, timeout=4) as r:
            return str(json.loads(r.read(65536)).get("title") or "")
    except Exception:  # offline, refused, not embeddable: the link is still a tab
        return ""


def add_tab(work: Path, slug: str, title: str = "", html: str | None = None, path: str | None = None,
            show: bool = True, file: dict | None = None, youtube: str | None = None, web: str | None = None) -> dict:
    """A tab: a page (html, or path to an .html file), a file (path to, or file {name, data: base64}: an activity, a
    picture, a sound, a film, a PDF), a YouTube video (youtube: its link), which each side plays from YouTube, or a
    web page (web: its address), which Spark's call window opens and mirrors."""
    d = folder(work, slug)
    missing: list[str] = []
    stem, source, pages, extra = "", "page", 0, {}
    if web is not None:
        site = web_address(web)
        extra = {"kind": "web", "site": site}
        title = (title or re.sub(r"^www\.", "", urlsplit(site).hostname or "") or "Web page").strip()[:80]
        html = None
    elif youtube is not None:
        vid, start = youtube_id(youtube)
        extra = {"kind": "youtube", "video": vid, "start": start}
        title = (title or youtube_title(vid) or "YouTube video").strip()[:80]  # asked before the room is locked
        html = None
    elif file is not None:
        if not isinstance(file, dict) or not isinstance(file.get("name"), str) or not isinstance(file.get("data"), str):
            raise Refused(400, "file: {name, data: the file in base64}")
        try:
            raw = base64.b64decode(file["data"], validate=True)
        except ValueError:
            raise Refused(400, "file.data is not base64")
        stem = Path(file["name"]).stem
        html, source, pages = file_page(file["name"], raw, (title or stem)[:80])
    elif path:
        p = Path(path).expanduser()
        if not p.is_absolute() or not p.is_file():
            raise Refused(400, f"path: a file's full path ({path!r} is not a file)")
        stem = p.stem
        if source_of(p.name) in (None, "page"):
            html, missing = inline_assets(p.read_text(errors="replace"), p.parent)
        else:
            html, source, pages = file_page(p.name, p.read_bytes(), (title or stem)[:80])
    if not extra:
        if not isinstance(html, str) or not html.strip():
            raise Refused(400, "a tab needs its page: html (the page itself), path or file (an activity, a picture, a "
                               "sound, a film or a PDF), or youtube (a video's link)")
        if len(html.encode()) > MAX_PAGE:
            raise Refused(413, f"the page is {len(html.encode()) // 1024 // 1024} MB with what it loads: 15 MB at most")
    with _lock:
        room = load(d / "room.json")
        if room["ended"]:
            raise Refused(409, "this lesson has ended: start a new room")
        n = room["next"]
        if extra:
            tab = {"n": n, "title": title, **extra, "added": time.time(), "show": bool(show)}
            if extra["kind"] == "web":  # no page of its own: its recording only (events.jsonl), as a page tab's
                (d / "tabs" / str(n)).mkdir(parents=True, exist_ok=True)
        else:
            (d / "tabs" / str(n)).mkdir(parents=True, exist_ok=True)
            (d / "tabs" / str(n) / "page.html").write_text(html)
            title = (title or (re.search(r"<title[^>]*>([^<]*)</title>", html, re.I) or [None, ""])[1] or stem or f"Tab {n}").strip()[:80]
            tab = {"n": n, "title": title, "kind": "page", "added": time.time(), "show": bool(show)}
            if source != "page":
                tab["source"] = source
            if pages:
                tab["pages"] = pages
        room["tabs"].append(tab)
        room["next"] = n + 1
        save(d, room)
    return {**tab, "missing": missing}


def shim_bundle() -> bytes:
    """rrweb's recorder and room/web/shim.js, as one script for the top of a tab's page. A page with an AMD loader
    would take rrweb's UMD for a module: `define` is hidden while it runs (as tutorials/capture.mjs does)."""
    rr = (RRWEB / "rrweb.umd.min.cjs").read_text()
    return (";(function(){var d=window.define;window.define=undefined;try{\n" + rr + "\n}finally{window.define=d}})();\n"
            + (WEB / "shim.js").read_text()).encode()


def tab_page(work: Path, slug: str, key: str, n: str) -> bytes:
    d = folder(work, slug)
    room = load(d / "room.json")
    if not secrets.compare_digest(key, room["tab_key"]) or not n.isdigit():
        raise Refused(404, "no such page")
    page = d / "tabs" / n / "page.html"
    if not page.exists():
        raise Refused(404, "no such page")
    html = page.read_text(errors="replace")
    tag = '<script src="/room/shim.js"></script>'
    if m := re.search(r"<head\b[^>]*>", html, re.I):
        html = html[:m.end()] + tag + html[m.end():]
    elif m := re.search(r"<html\b[^>]*>", html, re.I):
        html = html[:m.end()] + "<head>" + tag + "</head>" + html[m.end():]
    else:
        html = tag + html
    return html.encode()


# --------------------------------------------------------------------------
# 3. the log the trainer's page sends
# --------------------------------------------------------------------------

def append_log(work: Path, slug: str, records) -> dict:
    if not isinstance(records, list) or len(records) > 5000:
        raise Refused(400, "records: a list (at most 5000 a call)")
    d = folder(work, slug)
    events, other = {}, []
    for r in records:
        if not isinstance(r, dict) or not isinstance(r.get("t"), (int, float)):
            raise Refused(400, "a record is {t: epoch ms, k: kind, …}")
        if r.get("k") == "events":
            n = r.get("tab")
            if not isinstance(n, int) or not isinstance(r.get("e"), list):
                raise Refused(400, "events: {tab, e: [rrweb events]}")
            events.setdefault(n, []).extend(r["e"])
        elif r.get("k") in KINDS:
            other.append(r)
        else:
            raise Refused(400, f"no record kind {r.get('k')!r}")
    with _lock:
        room = load(d / "room.json")
        known = {t["n"] for t in room["tabs"]}
        for n, evs in events.items():
            if n not in known:
                raise Refused(400, f"no tab {n}")
            with open(d / "tabs" / str(n) / "events.jsonl", "a") as f:
                f.write("".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n" for e in evs))
        if other:
            with open(d / "log.jsonl", "a") as f:
                f.write("".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in other))
            changed = False
            for r in other:  # the notes as they stand, so a reloaded trainer page has them
                if r["k"] == "notes" and r.get("field") in NOTE_FIELDS:
                    room["notes"][r["field"]] = str(r.get("text", ""))[:20000]
                    changed = True
            if changed:
                save(d, room)
    return {"events": sum(len(e) for e in events.values()), "records": len(other)}


def read_jsonl(path: Path) -> list:
    out = []
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass  # a line cut by a crash mid-write
    return out


# --------------------------------------------------------------------------
# 4. the pack
# --------------------------------------------------------------------------

def find_meeting(work: Path, start_ms: int, end_ms: int) -> tuple[str, float] | None:
    """The meeting recorded over the lesson (the most overlap), and how long after its start the lesson began."""
    best = None
    for m in meetings.listing(work):
        if not m.get("started") or not m.get("duration"):
            continue
        try:
            ms = datetime.fromisoformat(m["started"]).timestamp() * 1000
        except ValueError:
            continue
        overlap = min(end_ms, ms + m["duration"] * 1000) - max(start_ms, ms)
        if overlap > 0 and (not best or overlap > best[0]):
            best = (overlap, m["slug"], (start_ms - ms) / 1000)
    return (best[1], best[2]) if best else None


def link_meeting(work: Path, slug: str, mslug: str) -> None:
    """A recording of the call the lesson was given in: the pack takes it, not the
    meeting found by its times, once it is transcribed."""
    d = folder(work, slug)
    with _lock:
        room = load(d / "room.json")
        linked = room.setdefault("meetings", [])
        if mslug not in linked:
            linked.append(mslug)
            save(d, room)


def _linked_meeting(work: Path, room: dict, start_ms: int, end_ms: int) -> tuple[str, float] | None:
    """Of the call's recordings linked to the lesson, the one over most of it (a call recorded twice), or the last."""
    best, last = None, None
    for mslug in room.get("meetings") or []:
        m = meetings.load(meetings.root(work) / mslug / "meeting.json") if meetings.is_slug(mslug) else None
        if not m or not m.get("started") or not m.get("duration"):
            continue
        try:
            ms = datetime.fromisoformat(m["started"]).timestamp() * 1000
        except ValueError:
            continue
        last = (mslug, (start_ms - ms) / 1000)
        overlap = min(end_ms, ms + m["duration"] * 1000) - max(start_ms, ms)
        if overlap > 0 and (not best or overlap > best[0]):
            best = (overlap, mslug, (start_ms - ms) / 1000)
    return (best[1], best[2]) if best else last


def repack_for_meeting(work: Path, mslug: str) -> dict | None:
    """The meeting is transcribed: the lesson recorded in it (its `call.lesson`), if it has ended, gets its pack
    written again with the call in it. None when there is no such lesson, or it is still going (its End does it)."""
    m = meetings.load(meetings.root(work) / mslug / "meeting.json") if meetings.is_slug(mslug) else None
    slug = ((m or {}).get("call") or {}).get("lesson")
    if not slug:
        return None
    try:
        room = load(folder(work, slug) / "room.json")
    except Refused:
        return None
    if not room.get("ended"):
        return None
    return build_pack(work, slug, meeting=mslug)


def live(work: Path, slug: str) -> dict:
    """The lesson so far, from its log as the trainer's page saved it (every 2 s): what Claude reads during a call
    (get_call_live) to suggest what comes next. Only what the pack will hold: answers, notes, the tab
    shown, who has control."""
    d = folder(work, slug)
    room = load(d / "room.json")
    recs = sorted(read_jsonl(d / "log.jsonl"), key=lambda r: r["t"])
    titles = {t["n"]: t["title"] for t in room["tabs"]}
    t0 = recs[0]["t"] if recs else room["created_ms"]
    at = lambda t: round((t - t0) / 1000, 1)  # noqa: E731
    answers = [{"at": at(r["t"]), "tab": r.get("tab"), "tab_title": titles.get(r.get("tab"), ""), **(r.get("r") or {}),
                **({"by": r["by"]} if r.get("by") else {})} for r in recs if r["k"] == "result"]
    shown = next((r.get("tab") for r in reversed(recs) if r["k"] == "tab"), None)
    ctl = next((r for r in reversed(recs) if r["k"] == "control"), None)
    return {"lesson": slug, "title": room["title"], "learner": room.get("learner", ""), "ended": room["ended"],
            "seconds": at(recs[-1]["t"]) if recs else 0,
            "tabs": [{"n": t["n"], "title": t["title"], "kind": t["kind"]} for t in ordered(room["tabs"])],
            "shown": {"n": shown, "title": titles.get(shown, "")} if shown else None,
            "control": (ctl.get("name") or "the learner") if ctl and ctl.get("to") else "the trainer",
            "answers": answers[-200:], "right": sum(1 for a in answers if a.get("ok")),
            "mistakes": [a for a in answers if a.get("ok") is False][-100:],
            "learners": by_learner(answers), "here": here(recs), "class": class_view(answers, here(recs)),
            "notes": [{"at": at(r["t"]), "tab": r.get("tab"), "text": r.get("text", "")} for r in recs if r["k"] == "note"][-100:]}


def by_learner(answers: list[dict]) -> dict:
    """Several learners: each one's answers counted, and their mistakes, by name. An answer is the
    learner's who had control when the page gave it; the trainer's own (a demonstration) are under "trainer"."""
    out = {}
    for a in answers:
        who = a.get("by") or "trainer"
        b = out.setdefault(who, {"answers": 0, "right": 0, "mistakes": []})
        b["answers"] += 1
        b["right"] += 1 if a.get("ok") else 0
        if a.get("ok") is False:
            b["mistakes"].append({k: a.get(k) for k in ("at", "tab_title", "id", "prompt", "given", "expected", "explain") if a.get(k) is not None})
    for b in out.values():
        b["mistakes"] = b["mistakes"][-50:]
    return out


def class_view(answers: list[dict], present: list[str]) -> dict:
    """A class: for each tab, each item, who is right, who is stuck (their last answer to it wrong)
    and who here has not answered it yet, with a line to say it ("Item 4: 7 stuck, 9 right, 3 not yet"). The trainer's
    own answers (a demonstration) are not the class's."""
    tabs = {}
    for a in answers:
        who = a.get("by")
        if not who or who == "trainer":
            continue
        item = str(a.get("id") or a.get("prompt") or "?")[:80]
        tabs.setdefault(a.get("tab_title") or str(a.get("tab")), {}).setdefault(item, {})[who] = "right" if a.get("ok") else "stuck"
    out = {}
    for tab, items in tabs.items():
        out[tab] = {}
        for item, cell in list(items.items())[:100]:
            right = sorted(n for n, v in cell.items() if v == "right")
            stuck = sorted(n for n, v in cell.items() if v == "stuck")
            waiting = [n for n in present if n not in cell]
            label = f"Item {item}" if item.isdigit() else item
            out[tab][item] = {"right": right, "stuck": stuck, "waiting": waiting,
                              "say": f"{label}: {len(stuck)} stuck, {len(right)} right, {len(waiting)} not yet"}
    return out


def here(recs: list[dict]) -> list[str]:
    """The learners in the lesson now, by name, from its joined and left records."""
    names = {}
    for r in recs:
        if r["k"] == "peer" and r.get("role", "learner") == "learner":
            if r.get("op") == "joined":
                names[r.get("id")] = r.get("name") or "the learner"
            elif r.get("op") == "left":
                names.pop(r.get("id"), None)
    return list(names.values())


ANALYSIS_MAX = 20000  # characters a part: a page of notes, not a book
LEARNERS_MAX = 19     # per-learner notes: a lesson in a call of 20 has 19 learners at most


def save_analysis(work: Path, slug: str, learner=None, trainer=None, language=None, learners=None) -> dict:
    """Claude's notes on the lesson (save_lesson_notes): `learner`, for the learner (with several, for
    the group), goes into their pack (the replay's Lesson notes, notes.md); `learners`, with several learners, a note
    each by name ({"Sam": "…"}), shown in the pack under their name: the pack is the group's, so
    each sees the others' too; `trainer`, for the trainer only, is kept in the room's folder and written beside the
    pack, never in it. The pack is written again if it was. Spark sends none of it anywhere."""
    d = folder(work, slug)
    parts = {}
    if learners is not None:
        if not isinstance(learners, dict) or len(learners) > LEARNERS_MAX or not all(
                isinstance(k, str) and 0 < len(k.strip()) <= 80 and isinstance(v, str) and len(v) <= ANALYSIS_MAX
                for k, v in learners.items()):
            raise Refused(400, f"learners: {{name: Markdown}}, {LEARNERS_MAX} learners and {ANALYSIS_MAX} characters each at most")
        parts["learners"] = {k.strip(): v.strip() for k, v in learners.items() if v.strip()}
    for name, value in (("learner", learner), ("trainer", trainer)):
        if value is None:
            continue
        if not isinstance(value, str) or len(value) > ANALYSIS_MAX:
            raise Refused(400, f"{name}: Markdown, {ANALYSIS_MAX} characters at most")
        parts[name] = value.strip()
    if not parts:
        raise Refused(400, "learner, learners, trainer, or several: the notes, in Markdown")
    if language is not None and not (isinstance(language, str) and re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?", language)):
        raise Refused(400, "language: a code such as fr or en-GB")
    with _lock:
        kept = load(d / "analysis.json", {}) or {}
        kept.update(parts)
        if language:
            kept["language"] = language
        kept["at"] = now_iso()
        write(d / "analysis.json", kept)
    out = {"lesson": slug, "saved": sorted(parts), "pack": None}
    made = load(d / "pack.json")
    if made:
        made = build_pack(work, slug, meeting="auto")
        out["pack"] = made["folder"]
        out["trainer_file"] = made.get("trainer_file")
    return out


def pack_name(room: dict) -> str:
    return re.sub(r"[^\w\- ]+", "", f"{room['created'][:10]} {room['title']}", flags=re.UNICODE).strip()[:80]


def tab_dir_name(t: dict) -> str:
    return f"{t['n']:02d}-" + (re.sub(r"[^\w]+", "-", t["title"].lower(), flags=re.ASCII).strip("-")[:40] or "tab")


def build_pack(work: Path, slug: str, target: Path | None = None, meeting: str | None = "auto",
               audio: bool = True, export_root: Path | None = None) -> dict:
    """The learner's pack: written into `<name>.partial/` and renamed once whole (MEETING-PACKAGE.md rule 8)."""
    d = folder(work, slug)
    room = load(d / "room.json")
    recs = sorted(read_jsonl(d / "log.jsonl"), key=lambda r: r["t"])
    events = {t["n"]: read_jsonl(d / "tabs" / str(t["n"]) / "events.jsonl") for t in room["tabs"] if t["kind"] in ("page", "web")}
    times = [r["t"] for r in recs] + [e["timestamp"] for evs in events.values() for e in evs if "timestamp" in e]
    t0 = min(times) if times else room["created_ms"]
    t1 = max(times) if times else t0
    at = lambda t: round((t - t0) / 1000, 3)

    if target is None:
        from .settings import export_root as default_root
        target = (export_root or default_root(work)) / "Rooms" / pack_name(room)
    out = target.with_name(target.name + PARTIAL)
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    try:
        info = _write_pack(work, d, room, recs, events, t0, t1, at, out, meeting, audio)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    old = target.with_name(target.name + ".old" + PARTIAL)
    if target.exists():
        shutil.rmtree(old, ignore_errors=True)
        target.rename(old)
    out.rename(target)
    shutil.rmtree(old, ignore_errors=True)
    made = {"folder": str(target), "at": now_iso(), "at_ms": int(time.time() * 1000), **info}
    # Claude's notes for the trainer (save_lesson_notes): beside the pack, never in it, so the pack can be sent whole
    trainer_notes = (load(d / "analysis.json", {}) or {}).get("trainer")
    beside = target.with_name(target.name + " - for the trainer.md")
    if trainer_notes:
        beside.write_text(f"# {room['title']}: for the trainer\n\n{trainer_notes}\n")
        made["trainer_file"] = str(beside)
    elif beside.exists():
        beside.unlink()
    write(d / "pack.json", made)
    reshare(work, slug)
    return made


def _write_pack(work, d, room, recs, events, t0, t1, at, out, meeting, audio) -> dict:
    tabs_out, data_tabs = [], []
    # a stroke's tab is on its start; its points, its end and the eraser name it too, but logs made before they did
    # (until 2026-12) kept only the start, so a stroke's tab is also found by its id
    begun = {o.get("id"): o.get("tab") for r in recs if r["k"] == "ink" for o in [r.get("op") or {}] if o.get("op") == "begin"}
    ink_tab = lambda o: o.get("tab", begun.get(o.get("id")))  # noqa: E731
    for t in ordered(room["tabs"]):
        if t["kind"] not in ("page", "web"):
            continue
        n, name = t["n"], tab_dir_name(t)
        td = out / "tabs" / name
        td.mkdir(parents=True)
        if t["kind"] == "page":  # a web tab has no page of its own: its recording, and where it went (the timeline)
            shutil.copy2(d / "tabs" / str(n) / "page.html", td / "page.html")
        evs = events.get(n, [])
        finals = [r for r in recs if r["k"] == "final" and r.get("tab") == n]
        states = [r for r in recs if r["k"] == "state" and r.get("tab") == n]
        final = {"format": "spark-room-final/1", "tab": n, "at": at(finals[-1]["t"]) if finals else None,
                 "fields": finals[-1].get("fields", []) if finals else [],
                 "state": (finals[-1].get("state") if finals else None) or (states[-1]["s"] if states else None),
                 "title": finals[-1].get("title") if finals else t["title"]}
        results = [{"at": at(r["t"]), **(r.get("r") or {}), **({"by": r["by"]} if r.get("by") else {})}
                   for r in recs if r["k"] == "result" and r.get("tab") == n]
        ink = [{"at": at(r["t"]), **r["op"]} for r in recs if r["k"] == "ink" and ink_tab(r.get("op") or {}) == n]
        notes = [{"at": at(r["t"]), "text": r.get("text", "")} for r in recs if r["k"] == "note" and r.get("tab") == n]
        write(td / "events.json", {"format": "spark-room-events/1", "tab": n, "rrweb": "2.2.0", "events": evs})
        write(td / "final.json", final)
        write(td / "results.json", {"format": "spark-room-results/1", "tab": n, "results": results, "notes": notes})
        write(td / "annotations.json", {"format": "spark-room-ink/1", "tab": n, "ops": ink})
        entry = {"n": n, "title": t["title"], "folder": f"tabs/{name}", "events": len(evs), "results": len(results),
                 "right": sum(1 for r in results if r.get("ok")), "contract": bool(results or states),
                 **{k: t[k] for k in ("source", "pages", "site") if k in t}}
        tabs_out.append(entry)
        data_tabs.append({**entry, "events": evs, "final": final, "results": results, "ink": ink, "notes": notes})

    timeline = []
    for r in recs:
        k = r["k"]
        if k in ("tab", "control", "peer", "note", "result", "ask", "mic", "end", "sound", "yt", "view", "nav", "video", "look"):
            item = {"at": at(r["t"]), "kind": k}
            item.update({x: r[x] for x in ("tab", "to", "name", "op", "text", "what", "s", "playing", "pos", "rate", "pg", "url", "on") if x in r})
            if k == "peer":
                item.pop("op", None)
                item["event"] = r.get("op")
            if k == "result":
                item["r"] = r.get("r")
                if r.get("by"):
                    item["by"] = r["by"]
            timeline.append(item)
    notes = {f: "" for f in NOTE_FIELDS}
    notes.update(room.get("notes") or {})
    mine = {}  # several learners: each one's own notes, by name
    for r in recs:
        if r["k"] == "notes" and r.get("field") in NOTE_FIELDS:
            notes[r["field"]] = r.get("text", "")
            if r["field"] == "learner" and r.get("name"):
                mine[r["name"]] = r.get("text", "")
    if len(mine) > 1:
        notes["learner"] = "\n\n".join(f"{n}:\n{t.strip()}" for n, t in mine.items() if t.strip())
    write(out / "timeline.json", {"format": "spark-room-timeline/1", "items": timeline})
    # the call's chat, each line once, and the YouTube videos shown (each side played them from YouTube)
    seen, chat = set(), []
    for r in recs:
        if r["k"] == "chat" and r.get("id") not in seen:
            seen.add(r.get("id"))
            chat.append({"at": at(r["t"]), "by": r.get("by"), "name": r.get("name", ""), "text": r.get("text", "")})
    videos = [{"n": t["n"], "title": t["title"], "url": f"https://youtu.be/{t['video']}" + (f"?t={t['start']}" if t.get("start") else "")}
              for t in ordered(room["tabs"]) if t["kind"] == "youtube"]
    if chat:
        write(out / "chat.json", {"format": "spark-room-chat/1", "lines": chat})
    analysis = load(d / "analysis.json", {}) or {}
    learner_notes = {"learner": analysis.get("learner", ""), "learners": analysis.get("learners") or {}, "language": analysis.get("language")} \
        if analysis.get("learner") or analysis.get("learners") else None
    (out / "notes.md").write_text(notes_md(room, notes, chat, videos, learner_notes))

    # the call, when Meetings recorded it: the pack is then a meeting package too (docs/MEETING-PACKAGE.md)
    link, transcript = None, []
    found = (_linked_meeting(work, room, t0, t1) or find_meeting(work, t0, t1)) if meeting == "auto" else (meeting, None) if meeting else None
    if found:
        mslug, offset = found
        mdir = meetings.folder(mslug, work)
        m = meetings.load(mdir / "meeting.json")
        if offset is None:
            offset = (t0 - datetime.fromisoformat(m["started"]).timestamp() * 1000) / 1000
        if meetings.load(mdir / "transcript.json"):
            transcript = _meeting_into(work, mslug, out, audio)
            link = {"id": m["id"], "title": m["title"], "offset": round(offset, 3), "audio": audio}
    room_json = {"format": FORMAT, "id": room["id"], "title": room["title"], "learner": room.get("learner", ""),
                 "started": datetime.fromtimestamp(t0 / 1000, timezone.utc).astimezone().isoformat(timespec="seconds"),
                 "started_ms": t0, "duration": round((t1 - t0) / 1000, 3), "tabs": tabs_out, "videos": videos,
                 "chat": len(chat), "meeting": link, "lesson_notes": bool(learner_notes),
                 "consent": room.get("consent"), "made_by": {"app": "Spark", "exported": now_iso()}}
    write(out / "room.json", room_json)
    (out / "README.md").write_text(README)
    _write_replay(out, room_json, data_tabs, timeline, notes, transcript, link, chat, videos, learner_notes)
    return {"tabs": len(tabs_out), "duration": room_json["duration"], "meeting": link["title"] if link else None}


def notes_md(room: dict, notes: dict, chat: list | None = None, videos: list | None = None,
             analysis: dict | None = None) -> str:
    parts = [f"# {room['title']}", ""]
    if analysis and analysis.get("learner"):
        parts += ["## Lesson notes", "", analysis["learner"].strip(), ""]
    for name, text in ((analysis or {}).get("learners") or {}).items():
        parts += [f"## Lesson notes for {name}", "", text.strip(), ""]
    for field, head in (("notes", "Notes"), ("homework", "Homework"), ("links", "Links"), ("learner", "My notes")):
        if notes.get(field, "").strip():
            parts += [f"## {head}", "", notes[field].strip(), ""]
    if videos:
        parts += ["## Videos", ""] + [f"- [{v['title']}]({v['url']})" for v in videos] + [""]
    if chat:
        parts += ["## The chat", ""] + [f"- {int(c['at'] // 60)}:{int(c['at'] % 60):02d} **{c['name'] or c['by']}**: {c['text']}"
                                        for c in chat] + [""]
    return "\n".join(parts) + "\n"


def _meeting_into(work: Path, mslug: str, out: Path, audio: bool) -> list:
    """The meeting's package files beside the room's: lines about health masked, only the items a person validated
    and nothing marked sensitive (a learner's pack is shared with the learner: rule 5).

    Written by the meeting package's own writer, not meetings.export: an export records itself in the meeting's folder
    (exported.json), and this copy is not the meeting's export. Without the sound, the package's tracks are left out."""
    d = meetings.folder(mslug, work)
    m = meetings.load(d / "meeting.json")
    tr = meetings.load(d / "transcript.json")
    sp = meetings.load(d / "speakers.json") or {"speakers": []}
    tmp = out / ".meeting"
    (tmp / "audio").mkdir(parents=True)
    meetings._write_package(d, m if audio else {**m, "tracks": []}, tr, sp, tmp, tmp)
    tr = meetings.load(tmp / "transcript.json")
    for line in tr["lines"]:
        if {"health", "masked"} & set(line.get("flags", [])):
            line["text"] = "…"
            line.pop("words", None)
    write(out / "transcript.json", tr)
    pr = meetings.load(tmp / "proposals.json") or {"items": []}
    pr["items"] = [i for i in pr.get("items", []) if i.get("status") == "validated" and not i.get("sensitive")]
    write(out / "proposals.json", pr)
    # with its sound the pack is a meeting package too; without, meeting.json would have no track, which no reader
    # of a package expects (its schema wants one): the call is then named by room.json's "meeting" alone
    for f in ("meeting.json", "speakers.json") if audio else ("speakers.json",):
        shutil.copy2(tmp / f, out / f)
    if any((tmp / "audio").iterdir()):
        shutil.copytree(tmp / "audio", out / "audio")
    summary = [f"# {meetings.load(tmp / 'meeting.json')['title']}", "", "What we agreed or noted in the call (checked by your trainer):", ""]
    summary += [f"- {i['text']}" for i in pr["items"]] or ["- (nothing checked yet)"]
    (out / "summary.md").write_text("\n".join(summary) + "\n")
    shutil.rmtree(tmp, ignore_errors=True)
    names = {s["id"]: s.get("name") or s["id"] for s in (meetings.load(out / "speakers.json") or {}).get("speakers", [])}
    return [{"start": l["start"], "end": l["end"], "who": names.get(l.get("speaker"), ""), "text": l["text"]} for l in tr["lines"]]


def _write_replay(out: Path, room_json: dict, tabs: list, timeline: list, notes: dict, transcript: list, link,
                  chat: list | None = None, videos: list | None = None, analysis: dict | None = None) -> None:
    """replay.html and replay/: the pack played offline, from the folder (a page opened from disk cannot fetch its
    JSON, so the data is a script, replay/data.js, beside the JSON files it copies)."""
    r = out / "replay"
    r.mkdir()
    shutil.copy2(WEB / "replay.html", out / "replay.html")
    for f in ("replay.js", "ink.js", "room.css"):
        shutil.copy2(WEB / f, r / f)
    shutil.copy2(RRWEB / "rrweb.umd.min.cjs", r / "rrweb.js")
    shutil.copy2(RRWEB / "style.min.css", r / "rrweb.css")
    offset = link["offset"] if link else 0
    data = {"room": room_json, "tabs": tabs, "timeline": timeline, "notes": notes, "chat": chat or [], "videos": videos or [],
            "analysis": analysis,
            "transcript": [{**l, "at": round(l["start"] - offset, 3)} for l in transcript]}
    (r / "data.js").write_text("window.SPARK_PACK = " + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                               .replace("</", "<\\/") + ";\n")


def pack_file(work: Path, slug: str, key: str, rel: list[str]) -> Path:
    d = folder(work, slug)
    room, made = load(d / "room.json"), load(d / "pack.json")
    if not made or not secrets.compare_digest(key, room["pack_key"]):
        raise Refused(404, "no such pack")
    base = Path(made["folder"]).resolve()
    p = (base / "/".join(rel)).resolve()
    if not p.is_relative_to(base) or not p.is_file():
        raise Refused(404, "no such file in the pack")
    return p


def pack_summary(work: Path, slug: str, port: int) -> dict:
    """The pack as Claude reads it: each tab's answers (what the learner gave, what was expected, right or not), its
    final state, the notes, the call it is lined up with. Read from the pack's folder, as the learner will have it."""
    d = folder(work, slug)
    room, made = load(d / "room.json"), load(d / "pack.json")
    if not made or not Path(made["folder"]).is_dir():
        raise Refused(409, "no pack yet: it is written when the trainer ends the lesson" if not room["ended"]
                      else "the pack is not where it was written: write it again (rewrite)")
    out = Path(made["folder"])
    pr = load(out / "room.json")
    tabs = []
    for t in pr["tabs"]:
        td = out / t["folder"]
        res = load(td / "results.json") or {}
        fin = load(td / "final.json") or {}
        ink = (load(td / "annotations.json") or {}).get("ops", [])
        tabs.append({"n": t["n"], "title": t["title"], "contract": t["contract"],
                     "results": [{k: r.get(k) for k in ("at", "id", "type", "prompt", "given", "expected", "ok", "attempt", "explain", "by") if r.get(k) is not None}
                                 for r in res.get("results", [])],
                     "notes": res.get("notes", []), "state": fin.get("state"), "fields": fin.get("fields", []),
                     "strokes": sum(1 for o in ink if o.get("op") == "begin")})
    every = [{**r, "tab_title": t["title"]} for t in tabs for r in t["results"]]
    return {"folder": str(out), "view": pack_view(room, port), "written": made.get("at"), "title": pr["title"],
            "learners": by_learner(every),
            "started": pr["started"], "duration": pr["duration"], "meeting": pr.get("meeting"), "tabs": tabs,
            "notes": (out / "notes.md").read_text() if (out / "notes.md").exists() else "",
            "summary": (out / "summary.md").read_text() if (out / "summary.md").exists() else None}


def pack_view(room: dict, port: int) -> str:
    return f"http://127.0.0.1:{port}/rooms/{room['slug']}/p/{room['pack_key']}/replay.html"


def end(work: Path, slug: str, port: int, meeting: str | None = "auto", audio: bool = True) -> dict:
    d = folder(work, slug)
    with _lock:
        room = load(d / "room.json")
        if not room["ended"]:
            room["ended"] = now_iso()
            save(d, room)
    made = build_pack(work, slug, meeting=meeting, audio=audio)
    return {"ended": room["ended"], "pack": {**made, "view": pack_view(room, port)}}


# --------------------------------------------------------------------------
# the pack shared through the relay

SHARE_DAYS = (7, 30, 90)
SHARE_MAX = 100 * 1024 * 1024  # room/relay/lesson.mjs PACK_MAX: the whole pack, the call's sound included
SOUND_LABELS = {"mic": "Your trainer's side", "system": "Your side"}  # a Spark call: mic is the host, system the guest
_sharing = threading.Lock()


def _share_node() -> tuple[list[str], dict]:
    """A Node.js to run room/relay/share.mjs: SPARK_NODE, a node on the PATH, or (the packaged app, started from the
    Finder, has none) Spark's own Electron as Node, the one the shell names for its covers (SPARK_RENDERER)."""
    env = {k: v for k, v in os.environ.items() if k != "ELECTRON_RUN_AS_NODE"}
    if found := os.environ.get("SPARK_NODE") or shutil.which("node"):
        return [found], env
    try:
        exe = json.loads(os.environ.get("SPARK_RENDERER") or "[]")[0]
    except (ValueError, IndexError, TypeError):
        exe = None
    if exe and Path(exe).exists():
        return [exe], {**env, "ELECTRON_RUN_AS_NODE": "1"}
    raise Refused(409, "sharing a pack needs Node.js on this computer (SPARK_NODE, or node on the PATH)")


def _pack_data(out: Path) -> dict:
    """The replay's data, as the pack folder has it (replay/data.js: one JSON object behind its first `=`)."""
    text = (out / "replay" / "data.js").read_text()
    return json.loads(text[text.index("=") + 1:].strip().rstrip(";"))


def _sounds(out: Path) -> list[Path]:
    return sorted(p for p in (out / "audio").glob("*.m4a") if p.is_file()) if (out / "audio").is_dir() else []


def _active(st: dict | None) -> dict | None:
    return st if st and not st.get("revoked") and st.get("expires", 0) > time.time() * 1000 else None


def share_status(work: Path, slug: str) -> dict:
    """What the call window's Share asks first: is there a pack, may it go to the relay, what would the sound weigh,
    and is it shared now (until when, with what)."""
    d = folder(work, slug)
    room, made = load(d / "room.json"), load(d / "pack.json")
    out = Path(made["folder"]) if made else None
    ready = bool(out and out.is_dir())
    sounds = _sounds(out) if ready else []
    return {"lesson": slug, "title": room["title"], "learner": room.get("learner", ""), "ended": room["ended"],
            "pack": ready, "relay": room["relay"]["http"], "can_share": not room["relay"]["local"] and room["e2e"],
            "link": learner_link(room), "days": list(SHARE_DAYS),
            "sound_bytes": sum(p.stat().st_size for p in sounds), "sound_max": SHARE_MAX,
            "shared": _active(load(d / "share.json"))}


def share(work: Path, slug: str, days=30, sound=False, expires_ms: int | None = None) -> dict:
    """Seals the lesson's pack with the link's key and puts it on the lesson's relay, for its learner (the same link
    opens it, /p/<room>), until `days` from now. What goes: the replay's data (every tab as it was used, the answers,
    the notes, the chat, the transcript, the learner's Lesson notes); the call's sound only with `sound`. Never the
    trainer's notes (they are not in the pack). Sharing again replaces what was shared."""
    if days not in SHARE_DAYS:
        raise Refused(400, f"days: one of {', '.join(map(str, SHARE_DAYS))}")
    if not isinstance(sound, bool):
        raise Refused(400, "sound: true or false")
    d = folder(work, slug)
    room, made = load(d / "room.json"), load(d / "pack.json")
    if not room["ended"]:
        raise Refused(409, "the lesson has not ended: its pack is shared after it")
    if not made or not Path(made["folder"]).is_dir():
        raise Refused(409, "no pack to share: it is written when the lesson ends")
    if room["relay"]["local"] or not room["e2e"]:
        raise Refused(409, "this lesson was on this Mac's own relay: a pack is shared through Spark Calls' relay (https)")
    out = Path(made["folder"])
    data = _pack_data(out)
    parts = [{"name": "data", "json": data}]
    listed = [{"name": "data", "kind": "data"}]
    if sound:
        # on a group call each guest's track has their name: the pack goes to the whole group, so
        # each track is labelled by whose voice it is, never "Your side"
        named = {t.get("id"): t.get("name") for t in (load(out / "meeting.json") or {}).get("tracks", [])} \
            if (out / "meeting.json").is_file() else {}
        group = sum(1 for k in named if k != "mic") > 1
        for f in _sounds(out):
            name = "sound-" + re.sub(r"[^a-z0-9-]+", "-", f.stem.lower())[:18]
            parts.append({"name": name, "path": str(f)})
            label = named.get(f.stem) if group and named.get(f.stem) else \
                ("The trainer" if group and f.stem == "mic" else SOUND_LABELS.get(f.stem, f.stem))
            listed.append({"name": name, "kind": "sound", "label": label, "type": "audio/mp4"})
    weight = len(json.dumps(data)) + sum(Path(p["path"]).stat().st_size for p in parts if "path" in p)
    if weight > SHARE_MAX:
        raise Refused(413, f"the pack with its sound is {weight // 1048576} MB; {SHARE_MAX // 1048576} MB at most: share it without the sound")
    expires = expires_ms or int(time.time() * 1000) + days * 86400 * 1000
    manifest = {"format": "spark-pack/1", "title": room["title"], "learner": room.get("learner", ""),
                "started": data.get("room", {}).get("started"), "parts": listed, "shared_at": now_iso()}
    job = {"relay": room["relay"]["http"], "room": room["room"], "secret": room["secret"],
           "trainer_key": room["trainer_key"], "expires": expires, "manifest": manifest, "parts": parts}
    cmd, env = _share_node()
    with _sharing:
        run = subprocess.run(cmd + [str(ROOM_DIR / "relay" / "share.mjs")], input=json.dumps(job).encode(),
                             capture_output=True, env=env, timeout=30 * 60)
    if run.returncode != 0:
        raise Refused(502, "the pack could not be shared: " + (run.stderr.decode(errors="replace").strip()[-300:] or f"exit {run.returncode}"))
    done = json.loads(run.stdout.decode().strip().splitlines()[-1])
    st = {"shared_at": now_iso(), "expires": done["expires"], "days": days, "sound": sound, "bytes": done["bytes"],
          "parts": done["parts"], "gen": done["gen"], "pack_at": made.get("at")}
    write(d / "share.json", st)
    return {"lesson": slug, "link": learner_link(room), **st}


def unshare(work: Path, slug: str) -> dict:
    """Revoke: every byte of the shared pack deleted on the relay; the learner's link then says nothing is shared."""
    d = folder(work, slug)
    room = load(d / "room.json")
    if room["relay"]["local"]:
        raise Refused(409, "this lesson's relay was this Mac's own: nothing was shared")
    req = urllib.request.Request(f"{room['relay']['http']}/pack/{room['room']}", method="DELETE",
                                 headers={"Authorization": f"Bearer {room['trainer_key']}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            res.read()
    except urllib.error.HTTPError as exc:
        if exc.code != 409:  # 409: the lesson never ended there, so nothing was shared
            raise Refused(502, f"the relay said {exc.code}: the pack may still be shared") from None
    except OSError as exc:
        raise Refused(502, f"the relay could not be reached ({exc}): the pack may still be shared") from None
    st = load(d / "share.json") or {}
    st["revoked"] = now_iso()
    write(d / "share.json", st)
    return {"lesson": slug, "revoked": st["revoked"]}


def reshare(work: Path, slug: str) -> None:
    """The pack was written again (the call transcribed, Claude's notes saved) while it is shared: the learner gets the
    new one, as the trainer chose it (its sound or not, its expiry). In the background: the trainer's ask is answered
    first. A failure is kept in share.json for the window to show."""
    d = folder(work, slug)
    st = _active(load(d / "share.json"))
    if not st:
        return

    def run():
        try:
            share(work, slug, st["days"], st["sound"], expires_ms=st["expires"])
        except Exception as exc:  # noqa: BLE001  kept for the trainer, never raised into the pack's writer
            cur = load(d / "share.json") or {}
            cur["update_failed"] = f"{now_iso()}: {exc}"
            write(d / "share.json", cur)
    threading.Thread(target=run, daemon=True).start()


def delete(work: Path, slug: str, pack: bool = False) -> dict:
    """The room's own folder (its log and keys), and its pack too when asked: what a learner who asks to be forgotten
    needs. The relay holds nothing to delete once the room is closed."""
    d = folder(work, slug)
    made = load(d / "pack.json")
    if _active(load(d / "share.json")):
        unshare(work, slug)  # what was shared goes first: if the relay cannot be reached, nothing here is deleted
    gone = [str(d)]
    if pack and made and Path(made["folder"]).is_dir():
        shutil.rmtree(made["folder"])
        gone.append(made["folder"])
    shutil.rmtree(d)
    return {"deleted": gone}


README = """# A lesson's pack (spark-room/1)

Made by Spark at the end of a lesson, on the trainer's computer. Open **replay.html** (it works offline, from this
folder): the lesson's timeline, each page as it was used, the ink, your answers, the notes, and what was said when the
call was recorded.

- room.json: the lesson (title, when, how long, the tabs, the call it goes with)
- timeline.json: what happened when (seconds from the start): tabs shown, control handed over, answers, notes
- notes.md: the notes, the homework, the links, and your own notes
- tabs/<nn-name>/page.html: the page itself, to do again on your own
- tabs/<nn-name>/events.json: the page as it was used (rrweb 2.2.0 events), played by replay.html
- tabs/<nn-name>/final.json: how the page was left: its fields, and the state the activity reported
- tabs/<nn-name>/results.json: each answer checked, when the activity reports them
- tabs/<nn-name>/annotations.json: the ink, stroke by stroke
- with a recorded call: meeting.json, transcript.json, speakers.json, proposals.json (only what the trainer checked),
  summary.md and audio/: a meeting package (spark-meeting/1); lines about health are masked

The meeting package's format: docs/MEETING-PACKAGE.md in Spark's repository.
"""
