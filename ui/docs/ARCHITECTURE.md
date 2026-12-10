# Architecture

## Page map

- **Projects** (`Pages/Projects`) — The creator's projects as cards (a cover or a frame, the name, the state chip: Working / Cut list ready / Exported, the recording's length and the cut's, screen only or screen + camera), a drop zone for a new OBS recording, and whether Claude Desktop is connected.
- **Project** (`Pages/Project`) — One project: its numbers (recording, now, pieces, cuts, unheard sound cut, presentations), three tabs (Transcript with roles: camera/screen, code words, cut with why; Cut list as a table; Outputs: what was made, each video played or cover looked at in a preview, then the work files), and a side panel of what Claude is doing (its tool calls) and the flags to check. Review the draft; export to a folder.
- **Review** (`Pages/Review`) — The review player for a draft Claude sent: the video with the source time and the picture (screen or camera) shown, play/pause, the cut video's timeline coloured by picture with chapter ticks, the recording's timeline with what was cut in grey, chapters to jump to, 'Copy this moment for Claude', and 'Approve this draft' (then Claude can render the final).
- **Two more roots, not pages** (`decisions/009-panels-in-the-chat.md`): the same deploy opened on
  `Panel/App` is Spark's panel inside Claude Desktop (the covers composer, a Short, the YouTube text, a video;
  `mcp/panel.js`), and on `Cover/Render` it is what the app's renderer draws a cover's PNG from (`shell/render.cjs`).
  `Cover/Cover` is the one cover component all three use, the window's Outputs (Compose the covers) included.
- **Settings** (`Pages/Settings`) — from the Projects page's top bar: who transcribes (Automatic, Gemini only, this Mac only) and Whisper's model; the first cut's pauses; the export folder (Choose… in the app). Each saves as it is made, to the engine's `/settings`, for recordings imported from now on.

## Data model

### Project

One recording being made into a video; a folder in the engine's work folder

Fields:
- slug
- stages (signals, transcript, codewords, edit, draft, final)
- files
- modified
- summary (recording length, size, camera; the cut's numbers and flags)

Relationships:
- has many Jobs
- has one cut list
- has one transcript

### Job

A long piece of engine work (import, render) with progress

Fields:
- id
- kind
- slug
- state
- stage
- progress
- line
- outputs
- error

Relationships:
- belongs to a Project

### Piece

One piece of the cut list: a stretch of the recording in the video

Fields:
- start
- end
- source (screen/camera)
- zoom

Relationships:
- belongs to a Project's cut list

### Segment

One segment of the transcript

Fields:
- start
- end
- text
- role (learner/code/cut)
- why
- kept
- out

Relationships:
- belongs to a Project's transcript

## Backend contracts

One, not stored in this project: the engine, Spark's Python engine on 127.0.0.1, a per-launch port and token, its routes in engine/api.py (GET /projects, /projects/<slug>, /transcript, /cut, /frame, /sheet, /files/<name> with Range for video, /settings; POST /jobs, /jobs/<id>/cancel, /settings). Everything about a project comes from there. There is no account server: Spark has no accounts, and nothing leaves the computer except calls through the user's own relay.

## Decisions

Considered during scoping and deliberately not done:

- **Shipping @nodegx/preview (or any GPL NodeGX tool) inside the app** — the app ships only the deployed folder (deployToFolder) and a build check keeps GPL packages out
- **A cloud app the creator uploads videos to** — ruled out on 2026-10-23: an hour of OBS is ~11 GB, 25-50 min to upload before anything happens
- **A NodeGX backend for the project data** — The projects live in the engine's work folder on the creator's machine; the engine's own HTTP API serves them. There is no NodeGX backend: Spark has no accounts
- **Polling the engine faster than about once a second** — A job's progress changes at the speed of a render; the engine is on the same machine as the encoder

Left open:

- **How the window learns the engine's port and token** (decided 2026-10-24): the shell opens it on `app://spark/?engine=<port>&token=<token>`; without them (NodeGX's preview) it talks to the development engine, `--port 47800 --token dev`. In the app, `window.spark.pathForFile(file)` gives a dropped file's path.
> TODO: 'Claude Desktop connected': how the window knows (the MCP could report its last call to the engine); shown as unknown until decided
> TODO: The video player: frame-accurate seeking and markers on a scrubber is one of the things NodeGX has to prove here

