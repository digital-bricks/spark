# Code words — keyboard shortcuts for the creator's voice

Spoken in a recording, found by `ingest`, stripped from every learner-facing clip. Each one is a phrase he can say
naturally. Matching is loose (the transcript may spell it differently); each entry says what the engine does and what it
needs around it. This list grows with use; add a row before adding a behaviour. `engine/tests/test_codewords.py` fails when
this table and `engine/codewords.py` disagree.

Say each one as a sentence of its own, with a short pause either side. Gemini is asked to give every code word a
segment of its own; local Whisper does it in code, by the pauses and punctuation either side
(`engine/whisper.py`). One that could not be separated from the sentence around it is flagged in `03-ingest.json`,
because the learner would hear it.

| phrase (say it plainly) | what the engine does |
|---|---|
| **"Ok, starting the screencast now please."** | Everything before this is the preamble, for Claude only, cut before anything leaves the Mac. Required once per recording. |
| **"Claude, note: …"** | An aside to the engine, not to the learner. Stripped from the clip; kept in the thread's notes for the creator. |
| **"Off the record."** / **"Back on the record."** | The stretch between the two is cut from every clip and transcript export. Sessions get personal. |
| **"This is the bit people get wrong."** | The next stretch is a trap. The bubble gets the creator's own words as its line and the clip starts here. |
| **"Ask them here."** | A question message follows this clip, with a real Skip button. The question is the one the creator asks on the recording, never invented. |
| **"Paste point."** | The learner is asked to paste something at this message; the text to paste is what the creator shows on screen. |
| **"A choice: … or …"** | An inconsequential, personal choice (puppy or kitten). The two or three options the creator names become taps. Never a branch by platform or level. |
| **"New conversation from here."** | What follows becomes a separate, linked conversation (the "before next time" assignment after a session). |
| **"Cut that."** | The previous stretch, back to the last pause, is dropped. |
| **"Say that again."** | Take two: the previous sentence or stretch is replaced by what follows. |
| **"Slow down here."** | The clip for this stretch is not sped up and gets no cut inside it. |
| **"That's the ninety-second version."** | The stretch is marked as the short cut that opens the thread. |
| **"Dub this one."** / **"Keep my voice."** | Overrides the conversation's dubbing switch for this recording. |
| **"Claude, presentation mode."** | `yt` only: from here the camera, not the screen share. Everything from the start of this to your first word to the camera is cut (the chair going back). |
| **"Claude, back to the screen."** | `yt` only: back to the screen share. Everything from your last word to the camera to the end of this is cut (the chair coming forward). |
| **"Claude, end presentation mode."** | The same as "Claude, back to the screen": the way it comes out unscripted (YT-tutorial-draft-1, 2026-10-22, said twice). |

In a YouTube tutorial (`python3 -m engine yt`, Spark's import) these do something: the three above, "Claude,
note", off and back on the record, "Cut that" and "Say that again". Any other one is cut from the video like every code word, and does
nothing else there. There is no start phrase: the whole recording is the tutorial.

Recording 001 (2026-10-21), read from a script: trap, Claude note, cut that, a choice, paste point, say that again,
off and back on the record, ask them here, new conversation from here. All ten found as written. Still owed: the forms
he uses unscripted, and the four never said yet (slow down, ninety-second version, dub this one, keep my voice).
