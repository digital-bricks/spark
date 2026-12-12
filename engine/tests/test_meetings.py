"""meetings: consent, a recording's tracks lined up, the lines, echo and health flags, the voices named and
merged, the proposals checked and reviewed, the package exported against its schemas, the clean-up, the API."""

import http.client
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from engine import meetings, propose
from engine.api import Engine, Refused, command

SCHEMAS = Path(__file__).resolve().parents[2] / "docs" / "schemas"


def valid(value, schema, where="$"):
    """The few JSON Schema keywords the package's schemas use: a list of what is wrong, empty when nothing is."""
    errors = []
    types = schema.get("type")
    if types:
        names = types if isinstance(types, list) else [types]
        ok = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}
        if not any((t == "number" and type(value) in (int, float)) or (t in ok and type(value) is ok[t]) for t in names):
            return [f"{where}: {type(value).__name__} is not {types}"]
    if "const" in schema and value != schema["const"]:
        errors.append(f"{where}: {value!r} is not {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{where}: {value!r} is not one of {schema['enum']}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            errors.append(f"{where}: too short")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{where}: {value!r} does not match {schema['pattern']}")
    if type(value) in (int, float) and "minimum" in schema and value < schema["minimum"]:
        errors.append(f"{where}: {value} < {schema['minimum']}")
    if isinstance(value, dict):
        for k in schema.get("required", []):
            if k not in value:
                errors.append(f"{where}: no {k!r}")
        props = schema.get("properties", {})
        for k, v in value.items():
            if k in props:
                errors += valid(v, props[k], f"{where}.{k}")
            elif schema.get("additionalProperties") is False:
                errors.append(f"{where}: {k!r} is not allowed")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{where}: fewer than {schema['minItems']} items")
        for i, v in enumerate(value):
            errors += valid(v, schema.get("items", {}), f"{where}[{i}]")
    return errors


def tone(path: Path, seconds: float, freq: int = 440) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}",
                    "-ac", "1", "-ar", "48000", str(path)], check=True)


def words(text: str, start: float, step: float = 0.3) -> list[dict]:
    out = []
    for i, w in enumerate(text.split()):
        out.append({"word": " " + w, "start": round(start + i * step, 3), "end": round(start + i * step + step * 0.9, 3)})
    return out


def piece(text, start, voice, segment=0):
    ws = words(text, start)
    return {"segment": segment, "start": ws[0]["start"], "end": ws[-1]["end"], "words": ws, "voice": voice}


class Meeting(unittest.TestCase):
    """A two-track call made by hand: what the transcription and the voices would have written."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        (self.work / "_settings.json").write_text(json.dumps({"team": ["Hugo", "Alex"]}))
        self.slug = meetings.create(self.work, "Appel test", "un essai", "fr", "call", told_everyone=True)
        self.d = meetings.folder(self.slug, self.work)
        tone(self.d / "audio" / "mic.wav", 6)
        tone(self.d / "audio" / "system.wav", 6, 660)
        (self.d / "audio" / "rec.json").write_text(json.dumps({"format": "spark-rec/1", "mode": "call", "tracks": {
            "mic": {"file": "mic.wav", "rate": 48000, "samples": 288000, "seconds": 6.0, "first_host_time": 100.25,
                    "heard": True},
            "system": {"file": "system.wav", "rate": 48000, "samples": 288000, "seconds": 6.0, "first_host_time": 100.0,
                       "heard": True}}}))
        self.m = meetings.recorded(self.work, self.slug)
        for track, pieces in {
            "mic": [piece("Bonjour Léo, tu vas bien ?", 0.0, 0), piece("On part sur la version deux.", 2.5, 0),
                    piece("Je suis malade depuis lundi.", 4.0, 0)],
            "system": [piece("Oui très bien merci.", 1.2, 0), piece("D'accord, la version deux.", 3.6, 0),
                       piece("Je m'occupe du devis vendredi.", 4.6, 1)],
        }.items():
            (self.d / f"20-voices-{track}.json").write_text(json.dumps({"pieces": pieces, "how": {"k": 1}}))
            (self.d / f"21-prints-{track}.json").write_text("{}")
        meetings.stage_lines(self.d, self.m, ["Hugo", "Alex"])

    def tearDown(self):
        self.tmp.cleanup()

    def lines(self):
        return meetings.load(self.d / "transcript.json")["lines"]

    def test_consent_before_a_recording(self):
        with self.assertRaises(meetings.Refused) as caught:
            meetings.create(self.work, "Sans prévenir", mode="call")
        self.assertIn("226-1", str(caught.exception))
        meetings.create(self.work, "Un fichier", mode="import")  # an import says nothing of a recording

    def test_tracks_lined_up_on_one_clock(self):
        self.assertEqual({t["id"]: t["offset"] for t in self.m["tracks"]}, {"mic": 0.25, "system": 0.0})
        self.assertEqual(self.m["duration"], 6.25)
        first_mic = next(l for l in self.lines() if l["track"] == "mic")
        self.assertEqual(first_mic["start"], 0.25)

    def test_lines_in_time_order_and_voices_numbered_as_they_first_speak(self):
        lines = self.lines()
        self.assertEqual([l["id"] for l in lines], [f"L{i}" for i in range(1, 7)])
        self.assertEqual([l["start"] for l in lines], sorted(l["start"] for l in lines))
        self.assertEqual([l["speaker"] for l in lines], ["S1", "S2", "S1", "S2", "S1", "S3"])
        sp = meetings.load(self.d / "speakers.json")["speakers"]
        self.assertEqual([(s["id"], s["track"]) for s in sp], [("S1", "mic"), ("S2", "system"), ("S3", "system")])
        self.assertTrue(all(s["samples"] and s["seconds"] > 0 for s in sp))

    def test_health_flagged_and_masked_for_the_model(self):
        sick = next(l for l in self.lines() if "malade" in l["text"])
        self.assertEqual(sick["flags"], ["health"])
        view = meetings.transcript(self.work, self.slug, masked_text=True)
        self.assertNotIn("malade", json.dumps(view, ensure_ascii=False))
        self.assertIn("[passage masqué : santé]", json.dumps(view, ensure_ascii=False))
        meetings.edit_lines(self.work, self.slug, [{"op": "unmask", "line": sick["id"]}])
        self.assertIn("malade", json.dumps(meetings.transcript(self.work, self.slug, masked_text=True), ensure_ascii=False))

    def test_echo(self):
        lines = [{"track": "system", "start": 1.0, "end": 3.0, "text": "On se voit jeudi à dix heures.", "flags": []},
                 {"track": "mic", "start": 1.1, "end": 3.1, "text": "On se voit jeudi à dix heures", "flags": []},
                 {"track": "mic", "start": 1.2, "end": 2.0, "text": "D'accord.", "flags": []}]
        self.assertEqual(meetings.flag_echo(lines), 1)
        self.assertEqual([l["flags"] for l in lines], [[], ["echo"], []])

    def test_a_group_calls_voices_named_by_track_and_echo_from_any_guest(self):
        """a guest's own track (with their name) gives its one voice their name; the host's
        microphone hearing any guest through the speakers is echo, not only the first guest."""
        slug = meetings.create(self.work, "Groupe", "", "fr", "call", told_everyone=True)
        d = meetings.folder(slug, self.work)
        m = meetings.load(d / "meeting.json")
        m["tracks"] = [{"id": "mic", "file": "mic.m4a", "offset": 0.0}, {"id": "system", "file": "system.m4a", "offset": 0.0, "name": "Ana"},
                       {"id": "guest2", "file": "guest2.m4a", "offset": 0.0, "name": "Sam"}, {"id": "guest3", "file": "guest3.m4a", "offset": 0.0, "name": "Leo"}]
        for track, pieces in {"mic": [piece("Bonjour à tous.", 0.0, 0), piece("On se voit jeudi à dix heures.", 3.0, 0)],
                              "system": [piece("Bonjour.", 1.0, 0)],
                              "guest2": [piece("On se voit jeudi à dix heures.", 3.0, 0)],
                              "guest3": [piece("Salut.", 1.5, 0), piece("Moi aussi.", 5.0, 1)]}.items():
            (d / f"20-voices-{track}.json").write_text(json.dumps({"pieces": pieces, "how": {"k": 1}}))
            (d / f"21-prints-{track}.json").write_text("{}")
        meetings.stage_lines(d, m, [])
        speakers = {s["track"]: s for s in meetings.load(d / "speakers.json")["speakers"] if s["track"] != "guest3"}
        self.assertEqual((speakers["system"]["name"], speakers["system"]["kind"]), ("Ana", "guest"))
        self.assertEqual((speakers["guest2"]["name"], speakers["guest2"]["kind"]), ("Sam", "guest"))
        self.assertEqual(speakers["mic"]["name"], "")
        two = [s for s in meetings.load(d / "speakers.json")["speakers"] if s["track"] == "guest3"]
        self.assertEqual([s["name"] for s in two], ["", ""], "two voices on one track: left for the user to name")
        lines = meetings.load(d / "transcript.json")["lines"]
        echo = [l for l in lines if "echo" in l["flags"]]
        self.assertEqual([(l["track"], l["text"]) for l in echo], [("mic", "On se voit jeudi à dix heures.")])

    def test_voices_named_merged_moved(self):
        sp = meetings.edit_speakers(self.work, self.slug, [{"op": "name", "speaker": "S1", "name": "Alex"},
                                                           {"op": "name", "speaker": "S2", "name": "Léo"}])
        kinds = {s["id"]: s["kind"] for s in sp["speakers"]}
        self.assertEqual((kinds["S1"], kinds["S2"]), ("team", "guest"))
        with self.assertRaises(meetings.Refused):  # us and them are never one person
            meetings.edit_speakers(self.work, self.slug, [{"op": "merge", "speaker": "S1", "into": "S2"}])
        sp = meetings.edit_speakers(self.work, self.slug, [{"op": "merge", "speaker": "S3", "into": "S2"}])
        self.assertEqual([s["id"] for s in sp["speakers"]], ["S1", "S2"])
        sp = meetings.edit_speakers(self.work, self.slug, [{"op": "move", "line": "L6", "to": "new"}])
        self.assertEqual([s["id"] for s in sp["speakers"]], ["S1", "S2", "S3"])
        with self.assertRaises(meetings.Refused):  # all or none: the second fails, the first is not saved
            meetings.edit_speakers(self.work, self.slug, [{"op": "name", "speaker": "S3", "name": "X"},
                                                          {"op": "move", "line": "L6", "to": "S1"}])
        self.assertEqual(next(s for s in meetings.load(self.d / "speakers.json")["speakers"] if s["id"] == "S3")["name"], "")
        with self.assertRaises(meetings.Refused):  # no voiceprints kept: split says how else
            meetings.edit_speakers(self.work, self.slug, [{"op": "split", "speaker": "S1"}])

    def test_lines_moved_to_new_go_to_one_voice(self):
        """The window moves a turn (several lines) to "someone else" in one call: one new voice, not one per line."""
        track = next(l["track"] for l in self.lines() if l["id"] == "L6")
        moved = [l["id"] for l in self.lines() if l["track"] == track][:2]
        before = len(meetings.load(self.d / "speakers.json")["speakers"])
        sp = meetings.edit_speakers(self.work, self.slug, [{"op": "move", "line": i, "to": "new"} for i in moved])
        self.assertLessEqual(len(sp["speakers"]), before + 1)
        said = {l["id"]: l["speaker"] for l in self.lines()}
        self.assertEqual(len({said[i] for i in moved}), 1)

    def propose_by_hand(self):
        view = meetings.transcript(self.work, self.slug, masked_text=True)
        turns = view["turns"]
        lines = {l["id"]: l for l in self.lines()}
        raw = {"gist": "La version deux.", "items": [
            {"kind": "decision", "firmness": "agreed", "text": "On part sur la version deux.", "turns": [2, 3]},
            {"kind": "decision", "firmness": "suggested", "text": "Faire une version trois.", "turns": [3]},
            {"kind": "action", "firmness": "stated", "text": "Envoyer le devis.", "who": "Léo", "due": "vendredi",
             "turns": [6]},
            {"kind": "fact", "firmness": "stated", "text": "Inventé.", "turns": [99]},
            {"kind": "fact", "firmness": "stated", "text": "Quelqu'un ne va pas bien.", "turns": [5]}]}
        items = propose.merged(propose.checked(raw, turns, 1, lines))
        for i, it in enumerate(items, 1):
            it.update(id=f"P{i}", status="proposed", written_by="local")
        meetings.write(self.d / "proposals.json", {"written_by": "local", "model": "test", "context": "Un appel.",
                                                   "items": items})
        return items, turns

    def test_proposals_checked(self):
        items, turns = self.propose_by_hand()
        self.assertEqual(len(items), 4, items)  # the one citing turn 99 dropped
        self.assertEqual(items[0]["kind"], "decision")
        self.assertEqual((items[1]["kind"], items[1]["downgraded"]), ("question", "a decision not agreed by both sides"))
        self.assertEqual((items[2]["who"], items[2]["due"]), ("Léo", "vendredi"))
        self.assertTrue(items[3].get("sensitive"), "cites the masked line")
        self.assertFalse(items[0].get("sensitive"))
        self.assertTrue(all(c["line"].startswith("L") and ":" in c["at"] for it in items for c in it["cites"]))

    def test_same_item_from_two_parts_is_one(self):
        a = {"kind": "action", "text": "Envoyer le devis à Hugo.", "cites": [{"line": "L2", "at": "0:02"}]}
        b = {"kind": "action", "text": "Envoyer le devis à Hugo", "cites": [{"line": "L9", "at": "1:40"}], "due": "lundi"}
        out = propose.merged([a, b])
        self.assertEqual(len(out), 1)
        self.assertEqual([c["line"] for c in out[0]["cites"]], ["L2", "L9"])
        self.assertEqual(out[0]["due"], "lundi")

    def test_review_and_summary(self):
        self.propose_by_hand()
        data = meetings.edit_proposals(self.work, self.slug, [
            {"op": "validate", "item": "P1"}, {"op": "reject", "item": "P2"},
            {"op": "edit", "item": "P3", "text": "Envoyer le devis signé."}, {"op": "validate", "item": "P3"},
            {"op": "add", "kind": "fact", "text": "Léo était à Lyon.", "cites": ["L2"]}])
        p3 = next(i for i in data["items"] if i["id"] == "P3")
        self.assertEqual(p3["edited_from"]["text"], "Envoyer le devis.")
        self.assertEqual(data["items"][-1]["status"], "validated")
        summary = (self.d / "summary.md").read_text()
        self.assertIn("On part sur la version deux.", summary)
        self.assertNotIn("version trois", summary)  # rejected
        self.assertIn("## À relire", summary)       # P4 not reviewed yet
        with self.assertRaises(meetings.Refused):
            meetings.edit_proposals(self.work, self.slug, [{"op": "add", "kind": "fact", "text": "x", "cites": ["L99"]}])

    def test_export_against_the_schemas_then_clean(self):
        self.propose_by_hand()
        meetings.set_about(self.work, self.slug, {"project": {"name": "Orchard", "id": "p1"}})
        meetings.edit_speakers(self.work, self.slug, [{"op": "name", "speaker": "S1", "name": "Alex"}])
        out = Path(meetings.export(self.work, self.slug, self.work / "out")["folder"])
        for name, schema in (("meeting", "meeting"), ("transcript", "transcript"), ("speakers", "speakers"),
                             ("proposals", "proposals")):
            data = json.loads((out / f"{name}.json").read_text())
            self.assertEqual(valid(data, json.loads((SCHEMAS / f"{schema}.schema.json").read_text())), [], name)
        self.assertEqual(sorted(p.name for p in (out / "audio").iterdir()), ["mic.m4a", "system.m4a"])
        self.assertNotIn("prints", (out / "speakers.json").read_text())
        self.assertEqual(json.loads((out / "meeting.json").read_text())["project"], {"name": "Orchard", "id": "p1"})
        self.assertTrue((out / "summary.md").exists() and (out / "README.md").exists())
        again = meetings.export(self.work, self.slug, self.work / "out")
        self.assertEqual(json.loads((out / "meeting.json").read_text())["id"], self.m["id"])
        self.assertEqual(again["folder"], str(out))
        self.assertEqual(sorted(p.name for p in self.work.iterdir() if p.name.startswith("out")), ["out"])
        gone = meetings.clean(self.work, self.slug)["deleted"]
        self.assertIn("mic.wav", gone)
        self.assertIn("21-prints-mic.json", gone)
        self.assertEqual(meetings.summary(self.d)["stage"], "exported")
        # Cleaned up: exported again in place, the sound comes from the package already there.
        meetings.export(self.work, self.slug, self.work / "out")
        self.assertEqual(sorted(p.name for p in (out / "audio").iterdir()), ["mic.m4a", "system.m4a"])
        with self.assertRaises(meetings.Refused):  # the sound is gone from the meeting and not in a new folder
            meetings.export(self.work, self.slug, self.work / "elsewhere")
        self.assertEqual(sorted(p.name for p in self.work.iterdir() if p.name.startswith(("out", "elsewhere"))), ["out"])

    def test_a_package_appears_whole_or_not_at_all(self):
        """Written into <name>.partial and renamed once complete; a failed export leaves the package before it."""
        self.propose_by_hand()
        out = self.work / "out"
        meetings.export(self.work, self.slug, out)
        before = (out / "meeting.json").read_text()
        real = meetings.write_summary
        seen = []

        def broken(d):
            seen.append(sorted(p.name for p in self.work.iterdir() if p.name.startswith("out")))
            raise RuntimeError("disk full")
        meetings.write_summary = broken
        try:
            with self.assertRaises(RuntimeError):
                meetings.export(self.work, self.slug, out)
        finally:
            meetings.write_summary = real
        self.assertEqual(seen, [["out", "out.partial"]])  # the new one beside, the old one untouched meanwhile
        self.assertEqual(sorted(p.name for p in self.work.iterdir() if p.name.startswith("out")), ["out"])
        self.assertEqual((out / "meeting.json").read_text(), before)

    def test_listing(self):
        found = meetings.listing(self.work)
        self.assertEqual(found[0]["slug"], self.slug)
        self.assertEqual(found[0]["stage"], "transcribed")


FAKE_REC = textwrap.dedent("""\
    #!{python}
    # a stand-in for spark-rec: says it started, a level a second, writes rec.json when stdin closes
    import json, sys, threading, time, wave, pathlib
    out = pathlib.Path(sys.argv[sys.argv.index("--out") + 1]); mode = sys.argv[sys.argv.index("--mode") + 1]
    print(json.dumps({{"started": True, "mode": mode, "voice_processing": mode == "call"}}), flush=True)
    t0 = time.time()
    def levels():
        while True:
            time.sleep(0.2); print(json.dumps({{"t": round(time.time() - t0, 1), "mic": -30, "system": -40}}), flush=True)
    threading.Thread(target=levels, daemon=True).start()
    sys.stdin.read()
    tracks = {{}}
    for name in (["mic", "system"] if mode == "call" else ["mic"]):
        with wave.open(str(out / f"{{name}}.wav"), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b"\\x00\\x10" * 16000)
        tracks[name] = {{"file": f"{{name}}.wav", "rate": 16000, "samples": 16000, "seconds": 1.0,
                        "first_host_time": 50.0, "heard": True}}
    (out / "rec.json").write_text(json.dumps({{"format": "spark-rec/1", "mode": mode, "tracks": tracks}}))
    print(json.dumps({{"stopped": True}}), flush=True)
    """)


def no_job(kind, args, work):
    """Jobs that print and end, so the API's meeting routes queue without Whisper."""
    if kind.startswith("meeting"):
        command(kind, args, work)  # checked as the real one would be
        return [sys.executable, "-c", "print('[transcribe] stand-in')"], args["meeting"], args
    raise Refused(400, f"no job {kind!r}")


class Api(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        rec = self.work / "spark-rec"
        rec.write_text(FAKE_REC.format(python=sys.executable))
        rec.chmod(rec.stat().st_mode | stat.S_IEXEC)
        self.old = os.environ.get("SPARK_REC")
        os.environ["SPARK_REC"] = str(rec)
        self.engine = Engine(0, self.work, "t", make=no_job)
        import threading
        threading.Thread(target=self.engine.serve_forever, daemon=True).start()

    def tearDown(self):
        self.engine.recorder.close()
        self.engine.shutdown()
        self.engine.jobs.close()
        self.engine.server_close()
        if self.old is None:
            os.environ.pop("SPARK_REC", None)
        else:
            os.environ["SPARK_REC"] = self.old
        self.tmp.cleanup()

    def call(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.engine.port, timeout=20)
        from urllib.parse import quote
        c.request(method, quote(path), json.dumps(body) if body is not None else None,
                  {"Authorization": "Bearer t", "Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read()
        c.close()
        if r.getheader("Content-Type", "").startswith("application/json"):
            return r.status, json.loads(data) if data else None
        return r.status, data

    def test_record_without_the_tick_is_refused(self):
        status, body = self.call("POST", "/meetings", {"title": "Appel", "mode": "call"})
        self.assertEqual(status, 400)
        self.assertIn("226-1", body["error"])
        self.assertEqual(meetings.listing(self.work), [])

    def test_record_levels_stop_and_the_transcription_queued(self):
        status, body = self.call("POST", "/meetings", {"title": "Appel", "mode": "call", "told_everyone": True})
        self.assertEqual(status, 201, body)
        slug = body["slug"]
        self.assertEqual(body["stage"], "recording")
        time.sleep(0.6)
        status, body = self.call("GET", f"/meetings/{slug}")
        self.assertEqual((body["recording"]["mic"], body["recording"]["system"]), (-30, -40))
        self.assertEqual(self.call("POST", "/meetings", {"title": "Deux", "mode": "room", "told_everyone": True})[0], 400)
        self.assertEqual(self.call("POST", f"/meetings/{slug}/transcribe")[0], 409)  # still recording
        status, body = self.call("POST", f"/meetings/{slug}/stop")
        self.assertEqual(status, 200, body)
        self.assertEqual([t["id"] for t in body["meeting"]["tracks"]], ["mic", "system"])
        self.assertEqual(body["job"]["kind"], "meeting")
        status, listing = self.call("GET", "/meetings")
        self.assertIsNone(listing["recording"])
        self.assertEqual(listing["meetings"][0]["slug"], slug)

    def test_import(self):
        audio = self.work / "memo.wav"
        tone(audio, 2)
        self.assertEqual(self.call("POST", "/meetings/import", {"path": "memo.wav"})[0], 400)
        status, body = self.call("POST", "/meetings/import", {"path": str(audio), "title": "Mémo"})
        self.assertEqual(status, 201, body)
        self.assertEqual(body["meeting"]["tracks"][0]["id"], "import")
        self.assertEqual(body["meeting"]["consent"], None)
        status, _ = self.call("GET", f"/meetings/{body['slug']}/audio/import")
        self.assertEqual(status, 200)
        self.assertEqual(self.call("GET", f"/meetings/{body['slug']}/transcript")[0], 404)
        self.assertEqual(self.call("GET", "/meetings/nope")[0], 404)

    def test_import_a_part(self):
        """The last part of a call only: the rest is never copied, and the package says which part it was."""
        audio = self.work / "call.m4a"
        tone(audio, 30)
        status, body = self.call("POST", "/meetings/import", {"path": str(audio), "title": "Fin d'appel",
                                                              "start": "0:20", "project": "Orchard"})
        self.assertEqual(status, 201, body)
        m = body["meeting"]
        self.assertEqual(m["excerpt"], {"start": 20.0, "end": 30.0, "of": 30.0})
        self.assertAlmostEqual(m["duration"], 10.0, delta=0.2)
        self.assertEqual(m["project"], {"name": "Orchard"})
        self.assertEqual(body["job"]["kind"], "meeting")
        files = list((meetings.folder(body["slug"], self.work) / "audio").iterdir())
        self.assertEqual([f.name for f in files], ["import.m4a"])
        self.assertEqual(self.call("POST", "/meetings/import", {"path": str(audio), "start": 29})[0], 400)  # under 5 s
        self.assertEqual(self.call("POST", "/meetings/import", {"path": str(audio), "start": "x"})[0], 400)

    def test_import_then_choose_the_part(self):
        audio = self.work / "call.wav"
        tone(audio, 30)
        status, body = self.call("POST", "/meetings/import", {"path": str(audio), "transcribe": False})
        self.assertEqual(status, 201, body)
        self.assertNotIn("job", body)
        self.assertIsNone(body["meeting"].get("excerpt"))
        slug = body["slug"]
        status, job = self.call("POST", f"/meetings/{slug}/transcribe", {"start": 5, "end": "0:15"})
        self.assertEqual(status, 201, job)
        m = meetings.load(meetings.folder(slug, self.work) / "meeting.json")
        self.assertEqual(m["excerpt"], {"start": 5.0, "end": 15.0, "of": 30.0})
        self.assertEqual(m["tracks"][0]["file"], "import.m4a")
        self.assertFalse((meetings.folder(slug, self.work) / "audio" / "import.wav").exists())
        # narrowed again before the transcription: the times stay those of the file
        meetings.part(self.work, slug, 2, 8)
        m = meetings.load(meetings.folder(slug, self.work) / "meeting.json")
        self.assertEqual(m["excerpt"], {"start": 7.0, "end": 13.0, "of": 30.0})
        (meetings.folder(slug, self.work) / "10-whisper-import.json").write_text("{}")
        with self.assertRaises(meetings.Refused):
            meetings.part(self.work, slug, 1, 4)

    def call_recording(self, notice="shown", guest="Ana"):
        """What the shell writes while a Spark call is recorded (calls/call.html): a WebM a track, and rec.json."""
        d = self.work / "call-take"
        d.mkdir(exist_ok=True)
        for name, freq in (("mic", 440), ("system", 660)):
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency={freq}:duration=4",
                            "-c:a", "libopus", "-b:a", "64k", str(d / f"{name}.webm")], check=True)
        (d / "rec.json").write_text(json.dumps({
            "format": "spark-call-rec/1", "started": "2026-11-20T15:00:00.000Z", "route": "relay", "guest": guest,
            "notice": notice, "tracks": {"mic": {"file": "mic.webm", "offset": 0.25, "bytes": 1},
                                         "system": {"file": "system.webm", "offset": 0.0, "bytes": 1}}}))
        return d

    def test_a_spark_call(self):
        """a call's two WebM tracks as a two-track meeting, lined up, the guest's notice as its consent."""
        d = self.call_recording()
        self.assertEqual(self.call("POST", "/meetings/call", {"folder": "call-take"})[0], 400)
        status, body = self.call("POST", "/meetings/call", {"folder": str(d), "project": "Orchard"})
        self.assertEqual(status, 201, body)
        m = body["meeting"]
        self.assertEqual(m["title"], "Call with Ana")
        self.assertEqual(m["mode"], "call")
        self.assertEqual([(t["id"], t["file"], t["offset"]) for t in m["tracks"]],
                         [("mic", "mic.m4a", 0.25), ("system", "system.m4a", 0.0)])
        self.assertAlmostEqual(m["duration"], 4.25, delta=0.15)
        self.assertTrue(m["consent"]["told_everyone"])
        self.assertIn("guest", m["consent"]["notice"])
        self.assertEqual(m["project"], {"name": "Orchard"})
        self.assertEqual(body["job"]["kind"], "meeting")
        saved = meetings.load(meetings.folder(body["slug"], self.work) / "meeting.json")
        self.assertEqual(saved["call"], {"route": "relay", "guest": "Ana"})
        self.assertEqual(saved["made_by"]["recorder"], "Spark call (WebRTC)")
        self.assertEqual(valid(saved, json.loads((SCHEMAS / "meeting.schema.json").read_text())), [])
        self.assertEqual(self.call("GET", f"/meetings/{body['slug']}/audio/system")[0], 200)

    def test_a_group_call(self):
        """a call of four, a track a person: mic the host, system the first guest, guest2 and guest3
        the others, each with their name; the tracks in that order, lined up, named in the meeting."""
        d = self.work / "group-take"
        d.mkdir()
        for name, freq in (("mic", 440), ("system", 660), ("guest2", 770), ("guest3", 880)):
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency={freq}:duration=3",
                            "-c:a", "libopus", "-b:a", "64k", str(d / f"{name}.webm")], check=True)
        (d / "rec.json").write_text(json.dumps({
            "format": "spark-call-rec/1", "started": "2026-12-08T10:00:00.000Z", "route": "direct", "guest": "Ana, Sam, Leo",
            "notice": "shown", "tracks": {"guest3": {"file": "guest3.webm", "offset": 2.0, "bytes": 1, "name": "Leo"},
                                          "mic": {"file": "mic.webm", "offset": 0.0, "bytes": 1, "name": "ignored"},
                                          "system": {"file": "system.webm", "offset": 0.1, "bytes": 1, "name": "Ana"},
                                          "guest2": {"file": "guest2.webm", "offset": 0.5, "bytes": 1, "name": "Sam"},
                                          "guest99": {"file": "guest99.webm", "offset": 0, "bytes": 1}}}))
        status, body = self.call("POST", "/meetings/call", {"folder": str(d)})
        self.assertEqual(status, 201, body)
        m = meetings.load(meetings.folder(body["slug"], self.work) / "meeting.json")
        self.assertEqual(m["title"], "Call with Ana, Sam, Leo")
        self.assertEqual([(t["id"], t.get("name"), t["offset"]) for t in m["tracks"]],
                         [("mic", None, 0.0), ("system", "Ana", 0.1), ("guest2", "Sam", 0.5), ("guest3", "Leo", 2.0)])
        self.assertEqual(valid(m, json.loads((SCHEMAS / "meeting.schema.json").read_text())), [])

    def test_a_call_of_twenty_through_the_sfu(self):
        """guest tracks up to guest19, and the videos of the one speaking and of a shared screen,
        kept as WebM beside the sound, lined up from the first track."""
        d = self.work / "sfu-take"
        d.mkdir()
        for name, freq in (("mic", 440), ("system", 660), ("guest19", 990)):
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency={freq}:duration=3",
                            "-c:a", "libopus", "-b:a", "64k", str(d / f"{name}.webm")], check=True)
        for name in ("speaker", "screen"):
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=10:duration=2",
                            "-c:v", "libvpx", "-b:v", "200k", str(d / f"{name}.webm")], check=True)
        (d / "rec.json").write_text(json.dumps({
            "format": "spark-call-rec/1", "started": "2026-12-08T10:00:00.000Z", "route": "direct", "guest": "Ana, Tam",
            "notice": "shown", "tracks": {"mic": {"file": "mic.webm", "offset": 1.0, "bytes": 1},
                                          "system": {"file": "system.webm", "offset": 1.0, "bytes": 1, "name": "Ana"},
                                          "guest19": {"file": "guest19.webm", "offset": 1.5, "bytes": 1, "name": "Tam"}},
            "videos": {"speaker": {"file": "speaker.webm", "offset": 1.0, "bytes": 1},
                       "screen": {"file": "screen.webm", "offset": 4.0, "bytes": 1},
                       "elsewhere": {"file": "../x.webm", "offset": 0, "bytes": 1}}}))
        status, body = self.call("POST", "/meetings/call", {"folder": str(d)})
        self.assertEqual(status, 201, body)
        folder = meetings.folder(body["slug"], self.work)
        m = meetings.load(folder / "meeting.json")
        self.assertEqual([(t["id"], t.get("name"), t["offset"]) for t in m["tracks"]],
                         [("mic", None, 0.0), ("system", "Ana", 0.0), ("guest19", "Tam", 0.5)])
        self.assertEqual(m["videos"], [{"id": "speaker", "file": "video/speaker.webm", "offset": 0.0},
                                       {"id": "screen", "file": "video/screen.webm", "offset": 3.0}])
        self.assertTrue((folder / "video" / "screen.webm").stat().st_size > 0)
        self.assertEqual(valid(m, json.loads((SCHEMAS / "meeting.schema.json").read_text())), [])

    def test_a_spark_call_with_its_lesson(self):
        """the shell names the lesson given in the call; the meeting and the lesson are linked."""
        from engine import rooms
        lesson = rooms.create(self.work, {"http": "http://127.0.0.1:1", "ws": "ws://127.0.0.1:1", "local": True, "lan": False}, "Since or for")
        status, body = self.call("POST", "/meetings/call", {"folder": str(self.call_recording()), "lesson": lesson})
        self.assertEqual(status, 201, body)
        self.assertEqual(meetings.load(meetings.folder(body["slug"], self.work) / "meeting.json")["call"]["lesson"], lesson)
        self.assertEqual(rooms.load(rooms.folder(self.work, lesson) / "room.json")["meetings"], [body["slug"]])
        status, body = self.call("POST", "/meetings/call", {"folder": str(self.call_recording()), "lesson": "not-a-lesson"})
        self.assertEqual(status, 201, body)
        self.assertNotIn("lesson", meetings.load(meetings.folder(body["slug"], self.work) / "meeting.json")["call"])

    def test_a_take_taken_in_again_is_one_meeting(self):
        """Spark quit (or was stopped) while the engine took a long call in: the half-made meeting is marked, and the
        same take, taken in again when Spark starts, replaces it. A whole one carries no mark."""
        d = self.call_recording()
        half = meetings.create(self.work, "Call with Ana", mode="call", told_everyone=True)
        m = meetings.load(meetings.root(self.work) / half / "meeting.json")
        meetings.write(meetings.root(self.work) / half / "meeting.json", {**m, "importing": d.name})
        other = meetings.create(self.work, "Another", mode="call", told_everyone=True)
        status, body = self.call("POST", "/meetings/call", {"folder": str(d)})
        self.assertEqual(status, 201, body)
        slugs = [x["slug"] for x in meetings.listing(self.work)]
        self.assertEqual(sorted(slugs), sorted([other, body["slug"]]), "the half-made one replaced, nothing else touched")
        whole = meetings.load(meetings.root(self.work) / body["slug"] / "meeting.json")
        self.assertNotIn("importing", whole)
        self.assertGreater(whole["duration"], 3)

    def test_a_spark_call_refused(self):
        self.assertEqual(self.call("POST", "/meetings/call", {"folder": str(self.work / "nope")})[0], 404)
        d = self.call_recording(notice=None)
        status, body = self.call("POST", "/meetings/call", {"folder": str(d)})
        self.assertEqual(status, 400, body)
        self.assertIn("C4", body["error"])
        for f in d.glob("*.webm"):
            f.write_bytes(b"")
        rec = json.loads((d / "rec.json").read_text())
        (d / "rec.json").write_text(json.dumps({**rec, "notice": "shown"}))
        self.assertEqual(self.call("POST", "/meetings/call", {"folder": str(d)})[0], 400)
        self.assertEqual(meetings.listing(self.work), [])

    def test_about_and_project(self):
        slug = meetings.create(self.work, "Un fichier", mode="import")
        status, body = self.call("POST", f"/meetings/{slug}/about", {"project": {"name": " Orchard ", "id": "p1"},
                                                                     "title": "Le point"})
        self.assertEqual(status, 200, body)
        self.assertEqual((body["title"], body["project"]), ("Le point", {"name": "Orchard", "id": "p1"}))
        status, body = self.call("POST", f"/meetings/{slug}/about", {"project": None})
        self.assertIsNone(body["project"])
        self.assertEqual(self.call("POST", f"/meetings/{slug}/about", {"mode": "call"})[0], 400)
        self.assertEqual(self.call("POST", f"/meetings/{slug}/about", {"title": " "})[0], 400)

    NOTE = ("Point with Sam about the orchard.\nWe agreed on the March date.\n\n- Send the quote by Friday\n"
            "- Call Léo\n  about the trees\n\nOpen: who pays for the fence?")

    def test_a_note_is_a_meeting_with_no_sound(self):
        status, body = self.call("POST", "/meetings/notes", {"title": "Point with Sam", "text": self.NOTE,
                                                              "language": "en", "project": "Orchard"})
        self.assertEqual(status, 201, body)
        slug = body["slug"]
        m = body["meeting"]
        self.assertEqual((m["mode"], m["tracks"], m["consent"], m["duration"]), ("notes", [], None, None))
        self.assertEqual((m["made_by"]["notes"], m["project"]), ("typed", {"name": "Orchard"}))
        self.assertEqual(body["stage"], "named")  # one voice, the writer, named: ready for proposals
        self.assertEqual(body["notes"], self.NOTE + "\n")
        self.assertEqual([(s["id"], s["name"], s["seconds"]) for s in body["speakers"]], [("W1", "Me", None)])
        view = meetings.transcript(self.work, slug)
        self.assertEqual([l["text"] for l in view["lines"]], [
            "Point with Sam about the orchard. We agreed on the March date.", "- Send the quote by Friday",
            "- Call Léo about the trees", "Open: who pays for the fence?"])
        self.assertEqual({(l["start"], l["end"], l["at"]) for l in view["lines"]}, {(None, None, None)})
        self.assertEqual(len(view["turns"]), 4)  # one writer, but a note's lines are never joined
        # nothing to transcribe
        self.assertEqual(self.call("POST", f"/meetings/{slug}/transcribe", {})[0], 409)
        # the text changed while there are no proposals; once there are, it stays
        status, body = self.call("POST", f"/meetings/{slug}/notes", {"text": "Only this.", "dictated": True})
        self.assertEqual((status, body["notes"]), (200, "Only this.\n"))
        self.assertEqual(body["meeting"]["made_by"]["notes"], "typed and dictated")
        d = meetings.folder(slug, self.work)
        (d / "proposals.json").write_text(json.dumps({"written_by": "local", "model": "m", "items": [
            {"id": "P1", "kind": "action", "text": "Do it", "firmness": "stated", "status": "validated",
             "cites": [{"line": "L1", "at": None}]}]}))
        self.assertEqual(self.call("POST", f"/meetings/{slug}/notes", {"text": "Again"})[0], 400)
        self.assertEqual(self.call("POST", "/meetings/notes", {"title": "Empty", "text": "  "})[0], 400)
        self.assertEqual(self.call("POST", "/meetings/notes", {"title": "", "text": "x"})[0], 400)

    def test_a_notes_package_has_its_text_and_no_audio(self):
        slug = meetings.create_notes(self.work, "Point with Sam", self.NOTE, "en")
        d = meetings.folder(slug, self.work)
        (d / "proposals.json").write_text(json.dumps({"written_by": "local", "model": "m", "items": [
            {"id": "P1", "kind": "action", "text": "Send the quote", "firmness": "stated", "status": "validated",
             "cites": [{"line": "L2", "at": None}]}]}))
        out = self.work / "pkg"
        out = Path(meetings.export(self.work, slug, out)["folder"])
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["README.md", "meeting.json", "notes.md",
                                                                 "proposals.json", "speakers.json", "summary.md",
                                                                 "transcript.json"])
        meta = json.loads((out / "meeting.json").read_text())
        self.assertEqual((meta["mode"], meta["tracks"], meta["made_by"]["notes"]), ("notes", [], "typed"))
        lines = json.loads((out / "transcript.json").read_text())["lines"]
        self.assertEqual((lines[1]["start"], lines[1]["end"], lines[1]["track"], lines[1]["speaker"]), (None, None, None, "W1"))
        self.assertIn("- Send the quote", (out / "summary.md").read_text())
        self.assertNotIn("[]", (out / "summary.md").read_text())
        self.assertEqual((out / "notes.md").read_text(), self.NOTE + "\n")
        for name in ("meeting", "transcript", "speakers", "proposals"):
            data = json.loads((out / f"{name}.json").read_text())
            self.assertEqual(valid(data, json.loads((SCHEMAS / f"{name}.schema.json").read_text())), [], name)

    def test_dictation_keeps_no_sound(self):
        from unittest import mock
        src = self.work / "said.webm"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=2",
                        "-c:a", "libopus", str(src)], check=True)
        heard = {}

        def fake(wav, meeting, names):
            heard.update(wav=wav, exists=wav.exists(), language=meeting["language"], title=meeting["title"])
            return {"transcription": [{"offsets": {"from": 0, "to": 1500}, "text": " Send the quote.",
                                       "tokens": [{"text": " Send", "offsets": {"from": 0, "to": 500}, "p": 0.9},
                                                  {"text": " the quote.", "offsets": {"from": 500, "to": 1500}, "p": 0.9}]}]}
        with mock.patch.object(meetings, "run_whisper", fake):
            c = http.client.HTTPConnection("127.0.0.1", self.engine.port, timeout=20)
            c.request("POST", "/dictate?language=en&title=Point", src.read_bytes(),
                      {"Authorization": "Bearer t", "Content-Type": "audio/webm"})
            r = c.getresponse()
            body = json.loads(r.read())
            c.close()
        self.assertEqual(r.status, 200, body)
        self.assertTrue(heard["exists"])
        self.assertEqual((heard["language"], heard["title"]), ("en", "Point"))
        self.assertTrue(body["text"].strip())
        self.assertAlmostEqual(body["seconds"], 2.0, delta=0.2)
        self.assertFalse(heard["wav"].exists())
        self.assertEqual(list((self.work / "_dictation").iterdir()), [])  # nothing of the sound left
        c = http.client.HTTPConnection("127.0.0.1", self.engine.port, timeout=20)
        c.request("POST", "/dictate", b"", {"Authorization": "Bearer t"})
        self.assertEqual(c.getresponse().status, 400)
        c.close()

    def test_a_project_named_takes_the_todo_lists_id(self):
        slug = meetings.create(self.work, "Un fichier", mode="import")
        # before Spark has read the todo list: the name alone, and no list of names in the answer
        status, body = self.call("POST", f"/meetings/{slug}/about", {"project": "Orchard"})
        self.assertEqual((status, body["project"], "projects" in body), (200, {"name": "Orchard"}, False))
        (self.work / "_projects.json").write_text(json.dumps({"projects": [
            {"id": "p1", "name": "Orchard Lane", "kind": "earning"}, {"id": "p2", "name": "Tide", "kind": "dormant"}]}))
        # the list's own name and id, case and spaces aside
        status, body = self.call("POST", f"/meetings/{slug}/about", {"project": "  orchard   LANE "})
        self.assertEqual((body["project"], "projects" in body), ({"name": "Orchard Lane", "id": "p1"}, False))
        # a name the list does not have is kept, and the answer gives the names it has
        status, body = self.call("POST", f"/meetings/{slug}/about", {"project": "Orchrd"})
        self.assertEqual((body["project"], body["projects"]), ({"name": "Orchrd"}, ["Orchard Lane", "Tide"]))
        # an id given is never replaced
        status, body = self.call("POST", f"/meetings/{slug}/about", {"project": {"name": "Tide", "id": "x9"}})
        self.assertEqual(body["project"], {"name": "Tide", "id": "x9"})
        self.assertEqual(meetings.project_of("Tide", self.work), {"name": "Tide", "id": "p2"})
        self.assertEqual(meetings.project_of("Tide"), {"name": "Tide"})

    def test_a_meeting_job_names_its_meeting(self):
        slug = meetings.create(self.work, "Un fichier", mode="import")
        argv, s, _ = command("meeting", {"meeting": slug, "again": True}, self.work)
        self.assertEqual(argv[3:], ["engine", "meeting", slug, "--again"])
        with self.assertRaises(Refused):
            command("meeting", {"meeting": "../x"}, self.work)


class Parts(unittest.TestCase):
    def test_clock(self):
        self.assertEqual(meetings.clock("1:00:00"), 3600)
        self.assertEqual(meetings.clock("62:30"), 3750)
        self.assertEqual(meetings.clock("75"), 75)
        self.assertEqual(meetings.clock(12.5), 12.5)
        self.assertIsNone(meetings.clock(""))
        for bad in ("1h", "-3", "1::2", True):
            with self.assertRaises(meetings.Refused):
                meetings.clock(bad)

    def test_part_of(self):
        self.assertIsNone(meetings.part_of(4500, None, None))
        self.assertIsNone(meetings.part_of(4500, 0, 4500))           # all of it
        self.assertEqual(meetings.part_of(4500, "1:00:00", None), (3600.0, 4500.0))
        self.assertEqual(meetings.part_of(4500, None, "10:00"), (0.0, 600.0))
        self.assertEqual(meetings.part_of(4500, 3600, 9999), (3600.0, 4500.0))  # an end past the file is its end
        for s, e in ((4600, None), (100, 102), (200, 100)):
            with self.assertRaises(meetings.Refused):
                meetings.part_of(4500, s, e)


class SegmentTimes(unittest.TestCase):
    """whisper-cli --vad gives a segment's times on the recording and its tokens' on the speech alone (measured on a
    19-minute call: a line at 17:41 had its words at 14:26). The words are put back inside their segment."""

    def tok(self, text, start, end):
        return {"text": text, "offsets": {"from": int(start * 1000), "to": int(end * 1000)}, "p": 0.9}

    def test_words_put_back_in_their_segment(self):
        seg = {"offsets": {"from": 1061000, "to": 1063600},
               "tokens": [self.tok(" Bonjour,", 866.0, 866.4), self.tok(" on", 866.4, 866.6),
                          self.tok(" commence", 866.6, 867.3), self.tok(" maintenant.", 867.3, 867.6)]}
        [s] = meetings.segments_of({"transcription": [seg]})
        self.assertEqual((s["start"], s["end"]), (1061.0, 1063.6))
        self.assertEqual(s["words"][0]["start"], 1061.0)
        self.assertAlmostEqual(s["words"][-1]["end"], 1063.6, places=2)
        self.assertTrue(all(a["start"] <= b["start"] for a, b in zip(s["words"], s["words"][1:])))

    def test_words_that_agree_are_kept(self):
        seg = {"offsets": {"from": 10000, "to": 11000},
               "tokens": [self.tok(" Hello", 10.1, 10.4), self.tok(" there.", 10.4, 11.2)]}
        [s] = meetings.segments_of({"transcription": [seg]})
        self.assertEqual((s["start"], s["end"]), (10.0, 11.2))
        self.assertEqual(s["words"][0]["start"], 10.1)


class Windows(unittest.TestCase):
    def turns(self, *spans):
        return [{"start": a, "end": b, "text": "x" * 100} for a, b in spans]

    def test_a_short_last_part_goes_with_the_one_before(self):
        parts = propose.windows(self.turns((0, 100), (100, 230), (230, 300), (300, 470), (470, 485)))
        self.assertEqual([len(p) for p in parts], [2, 3])

    def test_a_notes_parts_are_cut_by_characters(self):
        turns = [{"start": None, "end": None, "text": "x" * 3000} for _ in range(5)]
        self.assertEqual([len(p) for p in propose.windows(turns)], [2, 2, 1])

    def test_a_long_last_part_is_its_own(self):
        parts = propose.windows(self.turns((0, 100), (100, 230), (230, 350), (350, 460)))
        self.assertEqual([len(p) for p in parts], [2, 2])


if __name__ == "__main__":
    unittest.main()
