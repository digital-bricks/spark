# Third-party notices

Spark's own code is licensed under the GNU General Public License, version 3 or (at your option) any later version
(`LICENSE`). It includes, or downloads when it is built or first used, the works below. Each stays under its own
licence.

## In this repository

| What | Where | Licence |
|---|---|---|
| MediaPipe Tasks Vision 0.10.21 (background blur in calls) and Google's selfie segmenter model | `calls/assets/mediapipe/` | Apache-2.0 (`calls/assets/mediapipe/LICENSE`) |
| Inter | `engine/fonts/`, `ui/noodl_modules/inter/` | SIL Open Font License 1.1 (`Inter-OFL.txt`, `LICENSE.txt`) |
| Anton | `engine/fonts/`, `ui/noodl_modules/cover-look/`, `room/fixtures/breakers/` | SIL Open Font License 1.1 (`Anton-OFL.txt`) |
| Lucide icons (icon font) | `ui/noodl_modules/lucide-icons/` | ISC |
| Starter photographs from Wikimedia Commons | `ui/noodl_modules/starter-imagery/` | CC0 or public domain, recorded file by file in `LICENCES.json` |

## Installed by npm

| Package | Used by | Licence |
|---|---|---|
| Electron | the desktop app (`shell/`) | MIT |
| electron-builder | packaging (`shell/`, build only) | MIT |
| @modelcontextprotocol/sdk, zod, @anthropic-ai/mcpb | the MCP server (`mcp/`) | MIT |
| rrweb 2.2.0 | the lesson room's page mirroring (`room/`) | MIT |

## Built or downloaded by `shell/scripts/vendor.mjs` into the packaged app

| What | Licence |
|---|---|
| FFmpeg, configured **without** `--enable-gpl` or `--enable-nonfree`, with FreeType and HarfBuzz | LGPL-2.1-or-later (FFmpeg); FreeType License; MIT (HarfBuzz). The LGPL's text and where the source is go into the app's `licences/` folder |
| whisper.cpp | MIT |
| Python (python-build-standalone), without `_dbm`/`_gdbm`, with editline | PSF License 2.0 |
| numpy | BSD-3-Clause |
| sherpa-onnx | Apache-2.0 |

`npm run check:licences` (in `shell/`) checks a packaged app against this list: an LGPL FFmpeg, no NodeGX tooling, and
nothing else GPL except the app itself.

## Downloaded on first use, not distributed

| What | Licence |
|---|---|
| The speaker-embedding model `wespeaker_en_voxceleb_resnet34_LM.onnx` (WeSpeaker, trained on VoxCeleb) | WeSpeaker: Apache-2.0. Check the VoxCeleb dataset's terms before any commercial use |
| whisper.cpp speech models (ggml) | MIT |

## Used to build the window, not shipped

The window (`ui/`) is a [NodeGX](https://github.com/The-Low-Code-Foundation/NodeGX) project. NodeGX's deploy tool,
which is GPL-3.0, turns it into `shell/ui-dist/`. What ships in the app is NodeGX's runtime, which is MIT
(`NODEGX-LICENSE.txt` in the deployed window).
