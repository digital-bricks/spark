"""Try the lesson room with a phone, in one command: room/try.sh.

1. Finds Spark's engine on the work folder (~/Spark, or $SPARK_WORK), or starts this checkout's engine there.
2. Makes a room on the relay in Spark's settings (room_relay: Cloudflare), or on this Mac's Wi-Fi with --wifi, and
   puts an activity in it (the for/since one unless --tab names another page).
3. Opens the trainer's page in the default browser.
4. Prints the learner's link and its QR code, to scan with the phone.

When it started the engine itself, it stays in front: Ctrl-C ends the engine (and the lesson with it, if still open).
Standard library only.
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import qr  # noqa: E402


def call(port, token, method, path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None


# what the engine serves for a lesson: an engine started before the newest of these changed serves an older room
# (2026-12-07: one started before the call had no /room/web/call.js, and an older pack writer)
SERVED = ("engine/*.py", "room/web/*", "room/relay/*.mjs")


def newest(repo=REPO):
    """The most recently changed file the engine serves or runs: (path, mtime)."""
    return max(((f, f.stat().st_mtime) for g in SERVED for f in repo.glob(g) if f.is_file()), key=lambda x: x[1])


def started_at(pid):
    """When a process started (epoch seconds), from ps; None if it cannot be told."""
    r = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True)
    try:
        return time.mktime(time.strptime(" ".join(r.stdout.split()), "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return None


def cwd_of(pid):
    """A process's working folder (lsof), or None: an engine this script started runs in the checkout."""
    r = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True)
    names = [line[1:] for line in r.stdout.splitlines() if line.startswith("n")]
    return Path(names[0]).resolve() if names else None


def stale(pid, repo=REPO):
    """None, or why the engine with this pid runs older code than the checkout: it started before a file changed."""
    at = started_at(pid)
    path, mtime = newest(repo)
    if at is None or mtime <= at + 1:  # ps gives whole seconds
        return None
    return (f"it started at {time.strftime('%H:%M:%S', time.localtime(at))}, before "
            f"{path.relative_to(repo)} changed ({time.strftime('%H:%M:%S', time.localtime(mtime))})")


def stop(pid, wait=10.0):
    """SIGTERM, then wait for it to go: gone, or a zombie (dead, its port let go, only not yet reaped)."""
    os.kill(pid, signal.SIGTERM)
    end = time.time() + wait
    while time.time() < end:
        st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        if not st or st.startswith("Z"):
            return True
        time.sleep(0.1)
    return False


def running(work, repo=REPO):
    """The engine already on this work folder: (port, token), or None. Exits when it is one without rooms.
    An engine started from this checkout before its code changed is stopped (a new one is then started); one from
    elsewhere (the Spark app, another checkout) is left alone, and this says what to do."""
    try:
        found = json.loads((work / "_engine.json").read_text())
        os.kill(found["pid"], 0)
    except (OSError, ValueError, KeyError):
        return None
    why = stale(found["pid"], repo)
    if why:
        if cwd_of(found["pid"]) == repo.resolve():
            print(f"Spark's engine on {work} (port {found['port']}) is older than this checkout: {why}. Stopping it.")
            if not stop(found["pid"]):
                sys.exit(f"It did not stop: end it yourself (kill {found['pid']}), then run this again.")
            return None
        sys.exit(f"Spark's engine on {work} (port {found['port']}, pid {found['pid']}) runs older code: {why}.\n"
                 "It was not started from this checkout (the Spark app, or another folder), so it is left alone: "
                 "quit Spark or stop that engine (Ctrl-C in its window), then run this again.")
    try:
        status, _ = call(found["port"], found["token"], "GET", "/rooms")
    except (OSError, urllib.error.URLError):
        return None
    if status == 404:
        sys.exit("Spark is open, and the Spark app has no lesson rooms yet (it is built from main).\n"
                 "Quit Spark, then run this again: it starts the engine from this branch on the same folder.")
    if status != 200:
        sys.exit(f"Spark's engine answered {status} to /rooms: is it this version?")
    return found["port"], found["token"]


def start(work):
    log = open(work / "_try-engine.log", "ab")
    proc = subprocess.Popen([sys.executable, "-m", "engine", "serve", "--port", "0"], cwd=REPO,
                            env={**os.environ, "SPARK_WORK": str(work), "PYTHONUNBUFFERED": "1"},
                            stdout=subprocess.PIPE, stderr=log, start_new_session=True)
    line = proc.stdout.readline()
    try:
        found = json.loads(line)
    except ValueError:
        proc.kill()
        sys.exit(f"the engine did not start: see {work / '_try-engine.log'}")
    return proc, found["port"], found["token"]


def main():
    ap = argparse.ArgumentParser(description="A lesson room to try with a phone: the trainer's page opens here, the "
                                             "learner's link is printed as a QR code.")
    ap.add_argument("--learner", default="", help="the learner's first name, for the pack")
    ap.add_argument("--title", default="Try the lesson room")
    ap.add_argument("--tab", default=str(REPO / "room" / "fixtures" / "for-since-contract.html"),
                    help="an activity's .html to put in the room (its pictures and sounds beside it come along)")
    ap.add_argument("--wifi", action="store_true", help="the phone is on this Mac's Wi-Fi: the relay on this Mac")
    ap.add_argument("--no-open", action="store_true", help="print the trainer's page, do not open it")
    a = ap.parse_args()

    work = Path(os.environ.get("SPARK_WORK") or "~/Spark").expanduser()
    if not work.is_dir():
        work = Path("~/Spark").expanduser()
    work.mkdir(parents=True, exist_ok=True)
    relay = None
    try:
        relay = json.loads((work / "_settings.json").read_text()).get("room_relay")
    except (OSError, ValueError):
        pass
    if not a.wifi and not relay:
        sys.exit(f"No relay on the internet in Spark's settings ({work / '_settings.json'}: room_relay).\n"
                 "Use --wifi for a phone on this Mac's Wi-Fi, or set room_relay.")

    proc = None
    found = running(work)
    if found:
        port, token = found
        print(f"Using Spark's engine, already running (port {port}).")
    else:
        proc, port, token = start(work)
        print(f"Started Spark's engine from {REPO} on {work} (port {port}).")

    try:
        status, room = call(port, token, "POST", "/rooms", {"title": a.title, "learner": a.learner, "lan": a.wifi})
        if status != 201:
            raise SystemExit(f"the room was not made: {room}")
        tab = Path(a.tab).expanduser().resolve()
        status, got = call(port, token, "POST", f"/rooms/{room['slug']}/tabs", {"path": str(tab), "show": True})
        if status not in (200, 201):
            raise SystemExit(f"the activity was not added: {got}")
        trainer = f"{room['trainer_url']}?token={token}"
        if a.no_open:
            print(f"\nYour page: {trainer}")
        else:
            webbrowser.open(trainer)
            print("\nYour page is open in the browser.")
        link = room["learner_link"]
        print(qr.terminal(qr.encode(link)))
        print(f"\nThe learner's link ({'this Wi-Fi' if a.wifi else relay}):\n{link}\n")
        if a.wifi:
            print("On the phone: on this Mac's Wi-Fi, scan the code with the camera, type a first name, Join.")
        else:
            print("On the phone: Wi-Fi off (4G), scan the code with the camera, type a first name, Join.")
        print("Then, on your page: give control, draw, write the homework, and End lesson (twice) to make the pack.")
    except BaseException:
        if proc:
            os.killpg(proc.pid, signal.SIGTERM)
        raise
    if not proc:
        return
    print("\nLeave this window open during the lesson. Ctrl-C stops the engine when you are done.")

    def interrupted(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)  # a kill, and the terminal's window closed, end the engine too
    signal.signal(signal.SIGHUP, interrupted)
    try:
        proc.wait()
    except KeyboardInterrupt:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait()
        print("\nThe engine has stopped.")


if __name__ == "__main__":
    main()
