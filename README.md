# Spark

A desktop studio for people who teach and explain on screen. Spark helps you **make** videos from your screen
recordings with the help of your AI assistant, **meet** people in calls, lessons and webinars, and keep a **library**
of every recording, transcribed and searchable. Everything runs on your own computer: recordings stay there, and
speech is transcribed there.

![Home](docs/screenshots/home.png)

## What it does

**Make: from an OBS recording to a published video.**
- Drop in a screen recording (the screen alone, or the screen and a camera side by side). Spark transcribes it
  locally with whisper.cpp and splits the two feeds. It also writes a first cut: pauses shortened, retakes and spoken
  "code words" removed.
- Review the draft, where every cut plays with its reason. Cut a line or bring it back, then approve it to render the
  final.
- Add extras: captions, a cold-open teaser, an end screen, vertical Shorts with burned-in words, and YouTube covers
  you compose in the window. You can also write a title, description, tags and chapters, and dub the video into
  another language (English ⇄ French).
- Your AI assistant can do any of these steps for you through Spark's **MCP server**, which works in Claude Desktop
  and any other MCP client. Every tool it has also has a button in the window, so the assistant is optional.

![Review](docs/screenshots/make-review.png)

**Meet: calls, lessons and webinars.**
- One-to-one and group calls in Spark's own window. Guests join from a link in their browser, with no account.
  The call is recorded on the host's computer as two tracks and transcribed afterwards.
- Lessons: the trainer's interactive pages run inside the call as tabs. The learner sees a live mirror, and either
  side can draw on it or hand over control. Replays are kept.
- Webinars: a stage and an audience, with registration, a lobby and a recording notice. They also have chat with
  moderation, Q&A with votes, polls, activities, inviting someone to speak, and a replay you can share and revoke.
- Signalling runs through a small relay you deploy on your own Cloudflare account (a Worker with Durable Objects).
  Media goes peer to peer for small calls, and through Cloudflare's Realtime SFU for larger ones.

**Library: every recording in one place.**
- Calls, lessons, webinars, meetings (recorded from the Mac's microphone and system sound, or imported), the recordings
  behind your videos, and your notes.
- Search runs across every transcript and note. Speakers are found by their voice.
- Meetings get proposals (decisions, actions, facts) from a local model through Ollama, which you tick or reject.
  They export as an open [meeting package](docs/MEETING-PACKAGE.md) with JSON Schemas.

![Library](docs/screenshots/library.png)

## How it is built

| Part | Folder | What it is |
|---|---|---|
| Engine | `engine/` | Python, almost all standard library (numpy and sherpa-onnx for voices). Does the video, audio and transcript work behind a local HTTP API |
| Desktop app | `shell/` | Electron around the window and the engine. Ships its own Python, an LGPL FFmpeg and whisper.cpp (`shell/scripts/vendor.mjs`) |
| Window | `ui/` | A [NodeGX](https://github.com/The-Low-Code-Foundation/NodeGX) project (a visual, node-graph app builder), deployed to static files the app loads |
| MCP server | `mcp/` | Node. Gives an AI assistant Spark's tools, plus a Claude Desktop extension (`.mcpb`) |
| Calls and webinars | `calls/` | The call and webinar pages, and the relay as a Cloudflare Worker |
| Lesson room | `room/` | The trainer's and learner's pages, page mirroring (rrweb), the room's relay |
| Meeting recorder | `shell/rec/` | Swift, Core Audio process tap: microphone and system sound on two tracks |

Testing leans on **drives**: scripts that run the real app, real browsers and a local relay end to end and read every
check from the screen. Examples are `calls/drive-make.mjs`, `calls/drive-webinar.mjs` (an audience of 100) and
`calls/drive-sfu.mjs`. Mutation runs (`room/test/mutants.py`) check that the drives catch what they claim to.

## Status

- **macOS on Apple silicon** is what is built and tested. The system-sound recorder needs macOS 14.2 or later.
  Windows parts exist in the code but are untested.
- **No accounts.** There is nothing to sign in to: recordings, transcripts and settings stay on your computer.
- Packaged builds are ad-hoc signed, not notarised. macOS will ask you to allow the app.
- Some code comments carry ids from the project's own task board (`HC-045` and the like). The board is not public;
  the comments around them say what was done.

## Running from source

You need Node 22 or later, Python 3 (3.14 tested), ffmpeg on the PATH for development, and Google Chrome for the drives.

```bash
(cd room && npm install && npm test)     # the lesson room (the engine uses its rrweb too)
python3 -B -m unittest discover -s engine/tests -t .
SPARK_WORK=/tmp/spark-work python3 -B -m engine serve --port 47911 --token dev
```

The window is built with NodeGX's deploy tool. Clone [NodeGX](https://github.com/The-Low-Code-Foundation/NodeGX)
beside this repository and build its `packages/nodegx-export`, or point `NODEGX_CLI` at its `dist/cli.mjs`. Then:

```bash
cd shell
npm install
npm run ui              # builds the window into shell/ui-dist
npm start               # the app from source
npm run package:adhoc   # a packaged, ad-hoc signed app; the first run builds FFmpeg and whisper.cpp (~10 min)
npm run check           # checks the packaged app
cd ../mcp && npm install && npm test   # the MCP server; its covers test draws with the built window
```

**Calls** need a relay. Deploy your own from `calls/` and put its address and key in Spark's Settings, Calls:

```bash
cd calls
npx wrangler@4 login
npx wrangler@4 deploy
openssl rand -hex 32 | npx wrangler@4 secret put HOST_KEY
```

TURN (`TURN_KEY_ID`, `TURN_KEY_API_TOKEN`) and the Realtime SFU (`REALTIME_APP_ID`, `REALTIME_APP_TOKEN`) are
optional secrets on the same Worker, needed for calls across strict networks and for calls of more than a few people.
Locally, `npx wrangler@4 dev` and `node calls/sfu-standin.mjs` stand in for both (see the top of each drive). The
local relay takes its key from `calls/.dev.vars`, which git ignores; the drives use a fixed test key:

```bash
printf 'HOST_KEY=dev-host-key-for-local-tests-only\n' > calls/.dev.vars
```

The **dub** and some transcript passes use Google's Gemini API with your own key (`GEMINI_KEY`). Meeting proposals use
[Ollama](https://ollama.com) locally.

## Licence

Spark is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License
as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version.
See [`LICENSE`](LICENSE). Third-party parts keep their own licences: [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md).

Copyright © 2026 Digital Bricks.
