"""recorder: the engine's side of spark-rec, the Swift helper that records a meeting (shell/rec/main.swift).

A recording is not a job. The engine runs one job at a time (api.Jobs), and a recording must never wait behind a
render, nor a render behind a two-hour meeting: it is its own process beside the queue. One at a time.

spark-rec is $SPARK_REC, else the first on the PATH (the app puts its own bin folder first). It writes the
tracks into the meeting's audio/ folder, says the level of each track once a second on stdout (kept here for the
window's meters), and stops when its stdin closes: that is how Stop works, and how a recording ends if the engine
does, however the engine ends.
"""

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import meetings

START_WAIT = 8.0   # seconds for spark-rec to say it started (the first time, macOS asks for the permissions)
STOP_WAIT = 15.0   # seconds for it to close its files once told to stop


def binary() -> str | None:
    found = os.environ.get("SPARK_REC") or shutil.which("spark-rec")
    return found if found and Path(found).is_file() else None


class Recorder:
    def __init__(self, work: Path):
        self.work = work
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.slug: str | None = None
        self.started: float | None = None
        self.info: dict = {}
        self.level: dict = {}
        self.error: str | None = None
        self.heard = {"mic": False, "system": False}

    def view(self) -> dict | None:
        if not self.proc:
            return None
        return {"slug": self.slug, "seconds": self.level.get("t", 0.0), "mic": self.level.get("mic"),
                "system": self.level.get("system"), "heard": self.heard, "mode": self.info.get("mode"),
                "voice_processing": self.info.get("voice_processing"), "since": self.started}

    def start(self, slug: str, mode: str) -> dict:
        exe = binary()
        if not exe:
            raise meetings.Refused("this Spark has no recorder (spark-rec): import an audio file instead")
        with self.lock:
            if self.proc:
                raise meetings.Refused(f"already recording {self.slug!r}: stop it first")
            audio = meetings.folder(slug, self.work) / "audio"
            ready = threading.Event()
            self.slug, self.info, self.level, self.error = slug, {}, {}, None
            self.heard = {"mic": False, "system": False}
            self.proc = subprocess.Popen([exe, "--out", str(audio), "--mode", mode], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
            self.started = time.time()
            threading.Thread(target=self.pump, args=(self.proc, ready), daemon=True).start()
        if not ready.wait(START_WAIT) or self.error:
            why = self.error or "the recorder did not start (is macOS asking for a permission?)"
            self.abandon()
            raise meetings.Refused(why)
        return self.view()

    def pump(self, proc: subprocess.Popen, ready: threading.Event) -> None:
        for raw in proc.stdout:
            try:
                said = json.loads(raw)
            except ValueError:
                continue
            if "error" in said:
                self.error = said["error"]
                ready.set()
            elif said.get("started"):
                self.info = said
                ready.set()
            elif "t" in said:
                self.level = said
                for k in ("mic", "system"):
                    if said.get(k) is not None:
                        self.heard[k] = True
        ready.set()

    def stop(self) -> dict:
        """Stopped, its files closed, the tracks into meeting.json (meetings.recorded): the meeting, ready to be
        transcribed."""
        with self.lock:
            proc, slug = self.proc, self.slug
            if not proc:
                raise meetings.Refused("nothing is being recorded")
            try:
                proc.stdin.close()
                proc.wait(STOP_WAIT)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(5)
            self.proc = None
        return meetings.recorded(self.work, slug)

    def abandon(self) -> None:
        with self.lock:
            if self.proc:
                try:
                    self.proc.kill()
                    self.proc.wait(5)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            self.proc = None

    def close(self) -> None:
        """The engine is stopping: what was recorded is kept, closed properly."""
        if self.proc:
            try:
                self.stop()
            except (meetings.Refused, OSError, ValueError):
                self.abandon()
