"""The engine's CLI: one command per stage. See README.md."""

import argparse

from . import gemini


def main() -> None:
    p = argparse.ArgumentParser(prog="python3 -m engine", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    i = sub.add_parser("ingest", help="preamble (local), transcript (Gemini), code words")
    i.add_argument("video")
    i.add_argument("--slug", default="")
    i.add_argument("--whisper-model", default="small")
    i.add_argument("--model", default="gemini-3.1-pro-preview")
    i.add_argument("--start-at", type=float, default=None,
                   help="seconds where the screencast starts, if the start phrase is not found (0: no preamble)")
    i.add_argument("--until", type=float, default=0.0, help="transcribe only up to here (a cheap test)")
    i.add_argument("--transcriber", choices=("auto", "gemini", "whisper"), default="auto",
                   help="who transcribes the screencast: auto is Gemini, or whisper.cpp on this Mac without it")

    m = sub.add_parser("measure-stt", help="word error of each engine on reference sentences")
    m.add_argument("slug")
    m.add_argument("reference", help="a text file, one sentence per line")
    m.add_argument("--whisper-model", default="small")

    y = sub.add_parser("yt", help="a YouTube tutorial: screen and camera cut together, pauses shortened")
    y.add_argument("video", help="one OBS recording: the screen and the camera side by side")
    y.add_argument("--slug", default="")
    y.add_argument("--model", default="gemini-3.1-pro-preview")
    y.add_argument("--until", type=float, default=0.0, help="only up to here (a cheap test)")
    y.add_argument("--camera-left", action="store_true", help="the camera is the left half, not the right")
    y.add_argument("--draft", action="store_true", help="draft.mp4: small, the source time on screen")
    y.add_argument("--max-pause", type=float, default=0.7, help="a pause longer than this is shortened")
    y.add_argument("--keep-pause", type=float, default=0.3, help="to this")
    y.add_argument("--no-render", action="store_true", help="stop at the cut list (04-edit.json)")
    y.add_argument("--transcriber", choices=("auto", "gemini", "whisper"), default="auto",
                   help="auto: Gemini, or whisper.cpp on this Mac when there is no key or no network")
    y.add_argument("--whisper-model", default="small", help="whisper.cpp's model: small or base")

    r = sub.add_parser("render", help="the draft or the final from the cut list as it stands")
    r.add_argument("slug")
    r.add_argument("--draft", action="store_true")
    r.add_argument("--start", type=float, default=None, help="a draft of the cut from here (seconds of the recording)")
    r.add_argument("--end", type=float, default=None, help="to here")

    t = sub.add_parser("teaser", help="teaser.mp4: the cut list's teaser on its own (extras.py)")
    t.add_argument("slug")

    h = sub.add_parser("short", help="a 1080×1920 Short from a stretch of the video, the words burned in")
    h.add_argument("slug")
    h.add_argument("--start", type=float, required=True, help="seconds of the final video (or of the recording: --of source)")
    h.add_argument("--end", type=float, required=True, help="to here; 60 s at most")
    h.add_argument("--of", choices=("final", "source"), default="final")
    h.add_argument("--layout", choices=("stack", "screen"), default="stack",
                   help="stack: the screen above the camera; screen: a region of the screen")
    h.add_argument("--crop", default=None, help="x,y,w,h: the region of the screen, in its pixels")
    h.add_argument("--camera", default=None, help="x,y,w,h: the region of the camera to keep (default: where it moves)")
    h.add_argument("--no-captions", action="store_true")

    e = sub.add_parser("end-screen", help="end-screen.mp4: the cut list's end screen on its own (extras.py)")
    e.add_argument("slug")

    c = sub.add_parser("cover", help="cover-N.png: the covers in cover.json, drawn by the app (covers.py)")
    c.add_argument("slug")
    sc = sub.add_parser("short-cover", help="<short>.cover.png: the cover in a Short's record, 1080×1920 (covers.py)")
    sc.add_argument("slug")
    sc.add_argument("--file", required=True, help="the Short, e.g. short-stack-20-50.mp4")

    db = sub.add_parser("dub", help="the final's script in another language, then a stop for review (dub.py)")
    db.add_argument("slug")
    db.add_argument("--lang", default="", help="the language of the dub: fr or en (default: the settings', else fr)")
    db.add_argument("--until", type=float, default=0.0, help="only the lines before here (a cheap test)")
    db.add_argument("--again", action="store_true", help="start again: the script and the clips go")

    ds = sub.add_parser("dub-speak", help="the reviewed script voiced, assembled and put on the final (dub.py)")
    ds.add_argument("slug")
    ds.add_argument("--lang", default="")
    ds.add_argument("--voice", default="", help="one of Gemini's 30 voices; fixed for a dub once it is voiced")
    ds.add_argument("--revoice", action="store_true", help="voice every line again (with another voice)")
    ds.add_argument("--subtitled", action="store_true", help="also <slug>.<lang>.subtitled.mp4: the captions drawn on")

    sc = sub.add_parser("screen", help="the text on the final's slides found, measured, timed and translated, "
                                       "then a stop for review (screen.py)")
    sc.add_argument("slug")
    sc.add_argument("--lang", default="", help="the language: fr or en (default: the settings' dub language, else fr)")
    sc.add_argument("--again", action="store_true", help="start again: measurements and translations go; the "
                                                         "creator's decisions stay")
    sc.add_argument("--band", type=int, default=0, help=argparse.SUPPRESS)  # a burned-in subtitle band's first row
    sr = sub.add_parser("screen-render", help="the reviewed screen text drawn on the final (screen.py)")
    sr.add_argument("slug")
    sr.add_argument("--lang", default="")
    sr.add_argument("--stills", action="store_true", help="one picture a block's appearance, no video")
    sr.add_argument("--until", type=float, default=0.0, help="only the video before here (a quick look)")

    mt = sub.add_parser("meeting", help="a meeting's tracks transcribed on this Mac, its voices found (meetings.py)")
    mt.add_argument("slug", help="the meeting's folder in work/_meetings")
    mt.add_argument("--again", action="store_true", help="transcribe again: the voices and lines go too")
    mi = sub.add_parser("meeting-import", help="a new meeting from an audio file, then `meeting`")
    mi.add_argument("audio")
    mi.add_argument("--title", default="")
    mi.add_argument("--description", default="")
    mi.add_argument("--language", default="fr", help="fr, en or auto")
    mi.add_argument("--start", default=None, help="only from here (1:00:00, 62:30 or seconds): the rest is never copied")
    mi.add_argument("--end", default=None, help="only up to here")
    mi.add_argument("--project", default="", help="the project it belongs to (its name)")
    mp = sub.add_parser("meeting-propose", help="the summary and proposals, by the local model through Ollama (propose.py)")
    mp.add_argument("slug")

    u = sub.add_parser("usage", help="sum the Gemini calls logged in work/_usage.jsonl")
    u.add_argument("since", nargs="?", default="")

    s = sub.add_parser("serve", help="the engine's HTTP API on 127.0.0.1, for the app and the MCP")
    s.add_argument("--port", type=int, default=0, help="0: a free one, printed with the token")
    s.add_argument("--token", default="", help="this token rather than a new one (development: the UI's preview "
                                               "uses --port 47800 --token dev)")
    s.add_argument("--stop-with-stdin", action="store_true", help="stop when stdin closes (the app holds it open)")

    a = p.parse_args()
    if a.cmd == "ingest":
        from .ingest import ingest
        ingest(a.video, a.slug, a.whisper_model, a.model, a.start_at, a.until, a.transcriber)
    elif a.cmd == "measure-stt":
        from .measure import measure
        measure(a.slug, a.reference, a.whisper_model)
    elif a.cmd == "yt":
        from .yt import yt
        yt(a.video, a.slug, a.model, a.until, a.camera_left, a.draft, a.max_pause, a.keep_pause, a.no_render,
           a.transcriber, a.whisper_model)
    elif a.cmd == "render":
        from .yt import render
        render(a.slug, a.draft, a.start, a.end)
    elif a.cmd == "teaser":
        from .extras import teaser
        teaser(a.slug)
    elif a.cmd == "short":
        from .extras import short
        short(a.slug, a.start, a.end, a.of, a.layout, a.crop, a.camera, a.no_captions)
    elif a.cmd == "end-screen":
        from .extras import end_screen
        end_screen(a.slug)
    elif a.cmd == "cover":
        from .covers import cover
        cover(a.slug)
    elif a.cmd == "short-cover":
        from .covers import short_cover
        short_cover(a.slug, a.file)
    elif a.cmd == "dub":
        from .dub import dub
        dub(a.slug, a.lang, a.until, a.again)
    elif a.cmd == "dub-speak":
        from .dub import speak_dub
        speak_dub(a.slug, a.lang, a.voice, a.revoice, a.subtitled)
    elif a.cmd == "screen":
        from .screen import screen
        screen(a.slug, a.lang, a.again, a.band)
    elif a.cmd == "screen-render":
        from .screen import render
        render(a.slug, a.lang, a.stills, a.until)
    elif a.cmd == "meeting":
        from .meetings import meeting
        meeting(a.slug, a.again)
        # a lesson given in the call: its pack written again, the call's words in it
        from . import gemini
        from .rooms import repack_for_meeting
        try:
            made = repack_for_meeting(gemini.WORK, a.slug)
            if made:
                print(f"  -> the lesson's pack, with the call: {made['folder']}")
        except Exception as exc:  # the meeting is done either way
            print(f"  the lesson's pack could not be written again: {exc}")
    elif a.cmd == "meeting-import":
        from .meetings import Refused, import_and_transcribe
        try:
            import_and_transcribe(a.audio, a.title, a.description, a.language, a.start, a.end, a.project)
        except Refused as exc:
            raise SystemExit(str(exc)) from None
    elif a.cmd == "meeting-propose":
        from .meetings import main_propose
        main_propose(a.slug)
    elif a.cmd == "usage":
        gemini.usage_report(a.since)
    elif a.cmd == "serve":
        from .api import serve
        serve(a.port, a.token, a.stop_with_stdin)


if __name__ == "__main__":
    try:
        main()
    except gemini.OutOfCredit:
        raise SystemExit("Gemini: prepaid credit spent (HTTP 402). Top up and run again; finished stages are kept.")
    except gemini.DailyQuota as exc:
        raise SystemExit(f"Gemini: the day's quota of {exc} is spent (it comes back at midnight Pacific time, 9:00 in "
                         f"Paris). Run it again then; what was done is kept.")
