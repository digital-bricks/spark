# The meeting package, format 1

A folder that holds one meeting: its sound, what was said and by whom, and what a person checked of what a model
proposed. Spark writes it; anything may read it: a person, a script, a searchable
"brain" of facts and decisions, a mail app. Nothing about it needs Spark. This page is the contract; the JSON
Schemas in `docs/schemas/` say the same, and Spark's tests check every package it exports against them.

```
2026-11-17 Appel Hugo/
  meeting.json        spark-meeting/1
  audio/mic.m4a       a call: our side (the microphone)
  audio/system.m4a    a call: the other side (what the computer played)
  audio/import.m4a    an imported file, or a meeting recorded in the room: one track (mic.m4a then)
  transcript.json     spark-transcript/1
  speakers.json       spark-speakers/1
  proposals.json      spark-proposals/1
  summary.md          for people
  notes.md            notes (mode "notes"): the text as written or dictated; then there is no audio/
  README.md           a pointer to this page
```

## The rules

1. **Every JSON file says its format and version** (`"format": "spark-transcript/1"`). A field added keeps
   version 1, and a reader ignores fields it does not know. A field removed, renamed or changed in meaning is version
   2, and a reader that knows only 1 says so rather than guess.
2. **Ids never change once exported.** The meeting's `id` is a UUID; lines are `L1`, `L2`… in time order, voices
   `S1`, `S2`…, items `P1`, `P2`…. Exporting the same meeting again overwrites the same folder with the same ids, so a
   reader can tell what it has already seen.
3. **Times are seconds from the meeting's start** (floats), the same clock for every track: a track's `offset` is
   when its first sample was recorded on that clock. An item's cites also carry `at` as `m:ss` for people. Notes
   (`mode: "notes"`) have no clock: their times are `null`, and their lines keep the note's order.
4. **Only `validated` items were checked by a person.** A `proposed` item is a model's reading, unchecked; a
   `rejected` one was read and refused. **A reader treats only validated items as true**, and never presents a proposed
   one as decided.
5. **Health and disability.** A line flagged `health` ties a person to their health or a disability (by rules, on the
   computer that made the package: wrong both ways sometimes). An item marked `sensitive` cites such a line. Keep
   both out of anything shared or indexed for others. The flags mark; they never remove (the audio holds the words
   anyway).
6. **No voiceprint ever.** `speakers.json` holds the names a person gave the voices and nothing that could recognise a
   voice. Biometric data (GDPR art. 9) stays out of the package.
7. Nothing is pushed anywhere. Spark writes packages into `<export folder>/Meetings/`; whatever wants them reads
   that folder.
8. **A package appears whole or not at all.** Spark writes it into `<name>.partial/` and renames that to `<name>/`
   only once every file is written. **A reader ignores any folder whose name ends in `.partial`** (a re-export also
   parks the package it replaces as `<name>.old.partial` for the moment of the swap, so during it `<name>/` may be
   briefly absent). A folder named `<name>/` is complete; one that disappears and comes back is a re-export with the
   same ids (rule 2).

## meeting.json

| field | |
|---|---|
| `format` | `"spark-meeting/1"` |
| `id` | UUID |
| `title`, `description` | as the user wrote them |
| `language` | `fr`, `en`, or `auto` |
| `started` | ISO 8601 with its zone; for an imported file, the file's own date less its length |
| `duration` | seconds |
| `mode` | `call` (two tracks: mic and system, recorded from the Mac or by a Spark call), `room` (the mic alone: a meeting in a room, a phone on speakerphone), `import`, or `notes` (added 2026-12-11, still format 1): written or dictated after a call that was not recorded. Notes have no sound: `tracks` is `[]`, `duration` and `consent` are `null`, every line's `start`, `end` and `track` are `null`, its one speaker is the writer (`W1`, `seconds` null), a cite's `at` is `null`, and `made_by.notes` says `typed`, `dictated` or `typed and dictated` (the sound of a dictation is never kept) |
| `consent` | `{told_everyone, at}`: the user's "I have told everyone it is recorded" before Start; `null` for an import. A reminder recorded, not a proof. A Spark call (added 2026-11-20, still format 1) adds `notice`: the guest's call page said before they joined that the call may be recorded, and showed it while it was; `told_everyone` is then that notice, not a tick |
| `tracks` | `[{id, file, offset}]`: `id` is `mic`, `system` or `import`; `file` relative to the package |
| `excerpt` | optional, added 2026-11-20 (still format 1): `{start, end, of}` when only a part of an imported file was kept, in seconds of that file. The rest never entered the app; every time in the package counts from `start`, and `started` is already moved on by it |
| `project` | optional, added 2026-11-20: `{name, id?}`, the project the meeting belongs to. A reader that keeps knowledge by project files what the package says under this project and no other; `id`, when there is one, is the project's id in a task manager. No `project`: the reader decides, or asks |
| `made_by` | `{app, transcriber, proposer, exported}`, and `recorder` for a Spark call ("Spark call (WebRTC)"): the two tracks came from the call itself, not the Mac's microphone and sound |

## transcript.json

`{format, meeting, lines: [...]}`, a line being:

| field | |
|---|---|
| `id` | `L1`… in time order |
| `start`, `end` | seconds |
| `track` | the track it was heard on: on a call, `mic` is us and `system` them |
| `speaker` | `S1`…: the voice (speakers.json) |
| `text` | what was said, as Whisper heard it |
| `words` | `[{word, start, end}]`, Whisper's word times (optional) |
| `flags` | `health` (see rule 5), `echo` (our mic hearing the other side through the speakers: the same words are on the system track), `masked` (kept from the model by hand) |

A line is short (a sentence, or less where the voice changed): to read it as a conversation, join consecutive lines
of one speaker.

## speakers.json

`{format, meeting, speakers: [{id, name, kind, track, seconds}]}`: `kind` is `team` (the user's own people),
`guest`, or `unknown`; `name` is empty when nobody named the voice; `seconds` of talking. A voice is on one track only.

## proposals.json

`{format, meeting, written_by, model, items: [...]}`: `written_by` is `local` (a model on the computer, `model`
naming it), `claude`, or `null` when no proposal was made. An item:

| field | |
|---|---|
| `id` | `P1`… |
| `kind` | `fact`, `decision`, `action`, `person` (someone mentioned who was not there), `question` (left open) |
| `text` | one sentence, in the meeting's language |
| `who`, `due` | an action's owner and date, as said (free text) |
| `firmness` | `agreed` (both sides said yes), `stated`, `suggested`. Only `agreed` may be a decision: a decision not agreed is made a question, and `downgraded` says so |
| `cites` | `[{line, at}]`: the lines it rests on; never empty |
| `status` | `proposed`, `validated`, `rejected` (rule 4) |
| `sensitive` | cites a line flagged `health` (rule 5) |
| `edited_from` | what the model wrote, when a person corrected it |
| `decided_at` | when a person validated or rejected it |
| `written_by` | `person` for an item a person added |

## summary.md

For people: the context the model wrote, then the validated items by kind with their times, then the items not
reviewed yet under their own heading. Rejected items are left out. A reader that wants the facts reads
proposals.json, not this.
