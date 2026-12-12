#!/usr/bin/env node
/**
 * Spark's MCP server. The creator's AI chat app (Claude Desktop first) works on their recordings
 * through these tools; each one is a call to the engine's HTTP API on 127.0.0.1 (engine/api.py), found
 * through work/_engine.json, which the engine writes when it starts. Nothing here touches a video: the engine
 * does the work, this turns it into tools an AI can use without a shell or files.
 *
 * `show` puts what was made in front of the creator inside the conversation, as a panel they can change it
 * from: the window's own NodeGX app on Panel/App (panel.js), in hosts that draw MCP Apps (Claude Desktop).
 *
 *   SPARK_WORK   the engine's work folder (default: ../work, the repo's, in development)
 *   SPARK_UI     the deploy of ui/ the panel is drawn from (default: ./ui in the .mcpb, ../shell/ui-dist here)
 */

import { spawn } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { existsSync, readFileSync, statSync } from 'node:fs';

import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { z } from 'zod';

import { PANEL_MIME, PANEL_URI, UI_EXTENSION, panelMeta, panelPage, startPanel } from './panel.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const GIVEN = path.resolve((process.env.SPARK_WORK || path.join(HERE, '..', 'work')).replace(/^~(?=$|\/)/, os.homedir()));
const WORK = GIVEN;
const UI = path.resolve(process.env.SPARK_UI || [path.join(HERE, 'ui'), path.join(HERE, '..', 'shell', 'ui-dist')].find((d) => existsSync(d)) || path.join(HERE, 'ui'));
const WAIT_STEP = 500; // ms between looks at a job while waiting for it
const STUDIO_LOOK = Number(process.env.SPARK_STUDIO_LOOK) || 3000; // ms between looks at which studios are on

// The redesign's phase 5: Spark has two studios the creator switches on and off in its window (settings.py `studios`):
// make (videos) and meet (calls, lessons, webinars). The tools of a studio that is off are not offered, so Claude does
// not suggest what the creator chose not to use; the Library's (meetings) and the jobs' are always offered. A studio
// switched back on brings its tools back (tools/list_changed); nothing is deleted either way.
const MEET_TOOLS = new Set(['create_room', 'add_room_tab', 'list_rooms', 'get_room', 'get_room_pack', 'create_call', 'list_calls', 'get_call',
	'start_call', 'add_call_tab', 'get_call_live', 'get_call_pack', 'save_lesson_notes', 'share_call_pack', 'create_webinar', 'list_webinars',
	'start_webinar', 'get_webinar_live', 'get_webinar_pack', 'share_webinar_pack']);
const EVERY_STUDIO = new Set(['get_job', 'cancel_job', 'list_meetings', 'get_meeting', 'get_meeting_transcript', 'get_meeting_summary',
	'import_meeting', 'update_meeting', 'write_notes']);
const studioOf = (name) => (MEET_TOOLS.has(name) ? 'meet' : EVERY_STUDIO.has(name) ? null : 'make');

/** The studios the creator has on, from work/_settings.json (the engine's), or null: not chosen yet, or no file, so all. */
function studiosOn() {
	try {
		const on = JSON.parse(readFileSync(path.join(WORK, '_settings.json'), 'utf8')).studios;
		return Array.isArray(on) ? on : null;
	} catch {
		return null;
	}
}
const FINISHED = ['done', 'failed', 'cancelled'];

const INSTRUCTIONS = `Spark edits the creator's screen recordings (OBS: the screen alone, or the screen and a camera side by side) on their own computer. You work through these tools; you have no other way to see or change a video.

The creator sees your messages, not your tool calls or what they returned. Before you ask them anything, write out in your reply what you found and the choices you see; never point at something you have not written to them ("the points above"). When something is made, show it to them with show, inside the chat, rather than giving them a file name or sending them to a folder.

The work, in order:
1. list_projects, then get_project. A new recording: import_recording, with the file's full path. It transcribes the sound, which takes a few minutes of the computer's time, so be sure of the file first. Then get_job until it is done (a few minutes for a 10-minute recording).
2. get_transcript and get_cut_list. The cut list is the video: pieces of the recording in order, each from the screen or the camera. The first one is automatic (pauses shortened, code words and dropped takes cut); yours is the tight one. The transcript says, per segment, its role (learner: the viewer hears it; code: a code word; cut: dropped, with why), how much of it the cut keeps, and where it lands in the cut video (out).
3. Change the cut with update_cut_list: a list of operations, all applied or none. Look before you cut and after: contact_sheet shows many frames of a stretch on one image, get_frame one frame. Prefer one contact sheet to many frames: every image spends the creator's usage.
4. render_draft (with start and end, just the stretch you changed) and get_job; then show (view video, file draft.mp4) so the creator watches it in the chat, say in a few lines what you cut and why, and ask. A draft has the recording's own time burned in, so the creator can name a moment by it; the panel's Open in Spark opens the review, where every cut stretch plays with its reason, for them to fine-tune.
5. render_final only after the creator has said yes to the draft.
6. For YouTube: write_metadata (title, description, tags, chapters; it refuses what YouTube would, and says why) and export_captions. Find the chapters in the transcript and give each one's segment start as source, or its out as at. Both follow the cut list as it stands: after changing the cut, write them again (get_metadata says stale). Then show (view description): the creator reads and corrects it there.
7. Extras, when the creator asks: make_teaser (a cold open of a few seconds from later in the video; it is saved in the cut list and the final plays it first, so make it before render_final), make_short (a 1080×1920 Short from up to 60 s of the final video, words burned in; remove_short deletes one the creator turns down, and the one a new Short replaces), make_end_screen (YouTube's end-screen slots left clear over the video's last 5–20 s; saved in the cut list like the teaser, so the final plays it: make it before render_final too). Each returns a job: get_job until done, then show it (view short with the file from its outputs; a teaser or end screen: view video). A Short is published on its own, so give each one the creator keeps its own text and cover: describe_short (a title that stands without the video, a few lines of description ending in 3 to 5 hashtags, tags) and make_short_cover (a few big words, a frame of the screen that shows what it is about), then get_covers with its file to look at the cover yourself.
8. Covers, when the creator asks: make_cover (2 or 3 variants for YouTube's Test & Compare: a frame of the screen that shows what the video is about, found with contact_sheet first; the creator's face from the camera; a few big words), get_job, then get_covers to look at them yourself; change and make them again until they work at a small size; then show (view covers). In that composer the creator drags the words, the screen and the face, resizes them, rewords them and picks other moments; when they draw them there, you are told what they made, and make_cover again would replace it, so ask first.
9. A dub, when the creator asks for the video in another language (English and French, both ways): it is made from the final, so after render_final. dub writes the script (what the viewer hears, line by line, translated to fit each line's time), then STOPS: get_job until it is done, then get_dub and read the lines with the creator, the ones over their budget first (the voice would have to speed up), and anything on screen (a button, a menu, code) said as the screen shows it. Correct them with update_dub. Only then speak_dub, which voices the lines (it spends the creator's dub minutes, four times a recorded minute), and puts the voice on the final: <project>.<lang>.mp4, the sound alone as .m4a for YouTube's audio tracks, and captions of what the voice says. A line corrected after voicing is voiced again by the next speak_dub, alone.
10. The slides in another language, when the creator asks (a video that shows slides, title cards or diagrams; never an app's own menus and buttons, which stay as they are): translate_screen_text, after render_final, finds every block of text on the final's slides, measures its font, colour and size from the pixels, times it to the frame and translates it, then STOPS: get_job until done, then get_screen_text and read the blocks with the creator: those that must shrink to fit (to_shorten) first, then the rest; say which blocks stay as they are and why (why_not). Correct them with update_screen_text (a translation that keeps the slide's line breaks and fits max_chars, or translate false). Then render_screen_text with stills: one picture a block's appearance; look at a few with get_screen_still and show the creator what you see. Only then render_screen_text without stills: <project>.<lang>.screen.mp4, with the dub's voice when there is a dub of this final. It is made on this computer and spends no minutes.
11. When the creator has the final they want: export, which copies what they upload (the final, captions, description, title, tags, the Shorts with their text and covers, a dub, the slides in another language) into a folder and says which; tell them where.

Meetings (calls and meetings recorded or imported in Spark's Library, transcribed on this computer): list_meetings, get_meeting, get_meeting_transcript, get_meeting_summary; import_meeting transcribes an audio file the creator names, on this computer (it spends no minutes), all of it or only the part they name (start, end); update_meeting sets its project, so what it says is filed under that project only; write_notes files notes of a call that was not recorded (the creator's words, shown to them first) as a meeting with no sound. A meeting's items are proposals until the creator validates them in Spark: never present a proposed item as decided or done, and say which you are quoting. Lines about someone's health or a disability reach you masked; leave them masked, and never guess what they said. Recording is not a tool: the creator starts it in Spark, after telling everyone.

Lessons in Spark calls (the creator is a trainer; Spark's own video call, with a lesson inside it: tabs both see, ink, the learner's hands on a page when given control, a pack for the learner after). Your part:
- A call can hold up to 20 people (the creator and 19 learners) when the relay has Cloudflare's SFU, 4 without it: one link for the whole group. Before the call: create_call (a title, the learner's first name, or the group's names) makes the call and its lesson, and returns the learner's link for the creator to send (never send it yourself). Make the activities the creator asks for (the activities skill makes them as HTML), then add_call_tab each one (html, or path to a file: a page, a picture, a sound, a film, a PDF; youtube; web for a site). They wait in the lesson until the call. The creator starts the call in Spark, or asks you: start_call.
- During the call: get_call_live gives the answers so far and the mistakes; suggest what to do next from them (another activity, a point to explain), and add it with add_call_tab when the creator says so.
- After the call (the lesson ends with it): get_call_pack. Then write two things from it, never from memory: for the trainer, the mistakes by pattern, what improved, and what to do next lesson; for the learner, a short, kind summary with their homework, in their language if the creator asks. Show both to the creator, then save_lesson_notes: the learner's part goes into their pack (the replay's Lesson notes tab), the trainer's stays beside it. The call's words reach the pack once Spark has transcribed them on this computer (a few minutes after the call); get_call_pack again then. Spark sends nothing to any AI service itself: what you write is the analysis. If the creator wants the learner to have it, share_call_pack (sealed; their lesson link opens it).

Webinars (21 to about 1,000 people, on Spark Calls' relay): create_webinar makes one (a title, when it starts; email: true only when the creator wants attendees' emails, and then they are told why) and returns the join link and the panel link for the creator to send (never send them yourself). Attendees register with a name, wait in a lobby that says it is recorded, then watch: the stage (the creator and up to two panelists, cameras, a screen or a page presented read-only), the chat, the Q&A, the polls; the creator can invite one of them to speak. start_webinar opens the host's window when the creator asks. During it, get_webinar_live: who is watching, the chat's last lines, the questions by votes, each poll's combined results (an activity's by item: how many right, how many not yet, the wrong answers given); suggest what to answer or ask next from it. After it, get_webinar_pack: the chat, the Q&A, the polls, the pages presented, the recording in the Library; share_webinar_pack only when the creator asks (a sealed replay link, which the creator sends). Who registered stays in Spark; never put a name or an email from it anywhere else.

The lesson room (when the creator teaches a learner over Zoom, Meet or Teams): create_room opens it in the creator's browser and gives the learner's link, which the creator sends to the learner (you never send it). add_room_tab puts a page in front of both of them, live: an activity (as the activities skill makes them), slides, a word list, as HTML or a file's full path; the page runs in the creator's browser and the learner sees it and, when the creator hands over control, uses it. Put nothing in a page about the learner that the learner should not see, and no one else's personal data. When the creator ends the lesson, a pack is written for the learner; get_room_pack reads it: each answer the learner gave, what was expected, right or not, the notes and homework. Say which answers were wrong and why from what the pack says, not from memory.

What the creator changes in a panel reaches you as context the next time they write: read it before you change the same thing. Times are seconds of the recording everywhere, except "out" and a chapter's "at" (seconds of the cut video). Ask the creator when a choice is theirs: what to cut, the tone, the title. Never render a final without a yes.

Spark has two studios the creator switches on or off in its window: Make (videos) and Meet (calls, lessons, webinars). The tools of a studio that is off are not offered to you; when the creator asks for something only it does, tell them to switch it on in Spark's Settings.`;

class Problem extends Error {}

const NOT_RUNNING = "Spark isn't running. Ask the creator to open Spark (in development: `python3 -m engine serve` in the repo).";

/** The running engine's port and token, from the file it writes when it starts. */
async function engine() {
	let found;
	try {
		found = JSON.parse(await readFile(path.join(WORK, '_engine.json'), 'utf8'));
	} catch {
		throw new Problem(NOT_RUNNING);
	}
	try {
		process.kill(found.pid, 0);
	} catch (err) {
		if (err.code === 'ESRCH') throw new Problem(NOT_RUNNING); // EPERM: alive, someone else's to signal
	}
	return found;
}

/** One call to the engine: JSON back, or the bytes of an image. */
async function call(method, route, body) {
	const { port, token } = await engine();
	let res;
	try {
		res = await fetch(`http://127.0.0.1:${port}${route}`, {
			method,
			headers: {
				Authorization: `Bearer ${token}`,
				'X-Spark-Client': 'mcp', // the window shows Claude as connected when the engine has heard from us
				...(body ? { 'Content-Type': 'application/json' } : {})
			},
			body: body ? JSON.stringify(body) : undefined
		});
	} catch {
		throw new Problem(NOT_RUNNING);
	}
	const kind = res.headers.get('content-type') || '';
	if (kind.startsWith('image/')) return Buffer.from(await res.arrayBuffer());
	const data = await res.json();
	if (!res.ok) throw new Problem(data.error || `HTTP ${res.status}`);
	return data;
}

const project = (slug) => `/projects/${encodeURIComponent(slug)}`;
const text = (data) => ({ content: [{ type: 'text', text: JSON.stringify(data, null, 1) }] });
const image = (jpeg) => ({ content: [{ type: 'image', data: jpeg.toString('base64'), mimeType: 'image/jpeg' }] });
const query = (params) => {
	const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined).map(([k, v]) => [k, String(v)]));
	return q.size ? `?${q}` : '';
};

/** A job as the AI needs it: its state and what it said since `since`. */
function job(j) {
	const { id, kind, slug, state, stage, progress, outputs, error, log, next } = j;
	return { id, kind, slug, state, stage, progress, outputs, error, log, next };
}

/** The cut list with each piece numbered, its length in the cut video (at its speed), and where it starts there (after the teaser, when there is one). */
function numbered(edit) {
	const played = (p) => (p.end - p.start) / (p.speed ?? 1);
	let out = (edit.teaser?.ranges ?? []).reduce((t, r) => t + played(r), 0);
	const pieces = edit.pieces.map((p, piece) => {
		const row = { piece, ...p, length: +played(p).toFixed(3), out: +out.toFixed(2) };
		out += played(p);
		return row;
	});
	return { pieces, teaser: edit.teaser, end_screen: edit.end_screen, stats: edit.stats, flags: edit.flags, dropped: edit.dropped, texts: edit.texts, reasons: edit.reasons };
}

const seconds = z.number().min(0);
const slug = z.string().describe('the project, as list_projects names it');
const source = z.enum(['screen', 'camera', 'full']).optional().describe('which picture (default: screen; full: the whole recorded frame)');

function createServer(panel) {
	const server = new McpServer({ name: 'spark', version: '0.1.0' }, { instructions: INSTRUCTIONS });

	const registered = new Map();
	const tool = (name, config, handler) => registered.set(name,
		server.registerTool(name, config, async (args) => {
			try {
				return await handler(args);
			} catch (err) {
				return { isError: true, content: [{ type: 'text', text: err instanceof Problem ? err.message : String(err) }] };
			}
		}));

	tool('list_projects', {
		title: 'List projects',
		description: "The creator's projects (recordings imported into Spark), most recent first, with the stages each has done: transcript, codewords, edit (the cut list), draft, final.",
		inputSchema: {},
		annotations: { readOnlyHint: true }
	}, async () => text((await call('GET', '/projects')).map(({ slug, stages, modified }) => ({ slug, stages, modified }))));

	tool('get_project', {
		title: 'Get a project',
		description: "One project: its stages, its files, the recording (length, size, whether there is a camera), the cut list's numbers and flags, and its jobs.",
		inputSchema: { slug },
		annotations: { readOnlyHint: true }
	}, async (a) => text(await call('GET', project(a.slug))));

	tool('import_recording', {
		title: 'Import a recording',
		description: 'Start on a new OBS recording (MKV, MP4, MOV): measure its sound and screen, transcribe it, apply the code words and write the first cut list. Renders nothing. Who transcribes (Gemini, or Whisper on this computer) and how long a pause may be come from Spark\'s settings, which the creator changes in its window. Transcription by Gemini uses the creator\'s own Gemini key. Returns a job: follow it with get_job. Run it again on the same recording to finish one that stopped: done stages are skipped.',
		inputSchema: {
			video: z.string().describe('the full path of the recording on this computer'),
			slug: z.string().optional().describe("the project's name (default: the file's name)"),
			camera_left: z.boolean().optional().describe('the camera is the left half of the frame, not the right')
		}
	}, async (a) => text(job(await call('POST', '/jobs', { kind: 'yt', args: { ...a, no_render: true } }))));

	tool('get_job', {
		title: 'Follow a job',
		description: "A job's state (queued, running, done, failed, cancelled), its stage, its progress while rendering (0–1), the files it wrote (outputs), and its log from line `since`. Waits up to wait_seconds for it to finish first. Pass back `next` as since to see only new lines.",
		inputSchema: {
			job_id: z.string(),
			wait_seconds: z.number().min(0).max(50).optional().describe('wait this long for it to finish (default 20)'),
			since: z.number().int().min(0).optional().describe('log lines from here (default 0)')
		},
		annotations: { readOnlyHint: true }
	}, async (a) => {
		const until = Date.now() + (a.wait_seconds ?? 20) * 1000;
		const route = `/jobs/${encodeURIComponent(a.job_id)}${query({ since: a.since ?? 0 })}`;
		let j = await call('GET', route);
		while (!FINISHED.includes(j.state) && Date.now() < until) {
			await new Promise((r) => setTimeout(r, WAIT_STEP));
			j = await call('GET', route);
		}
		return text(job(j));
	});

	tool('cancel_job', {
		title: 'Cancel a job',
		description: 'Stop a queued or running job. What it finished is kept; running it again picks up from there.',
		inputSchema: { job_id: z.string() }
	}, async (a) => text(job(await call('POST', `/jobs/${encodeURIComponent(a.job_id)}/cancel`))));

	tool('get_transcript', {
		title: 'Read the transcript',
		description: 'The segments of speech with their times (seconds of the recording), their role (learner: the viewer hears it; code: a code word; cut: dropped, with why), how much of each the cut keeps (kept, 0–1) and where it lands in the cut video (out). Also the creator\'s notes, the markers and the flags to check, and with a cut list what it takes out (removed: each stretch, the segments heard in it, and the reason the creator sees beside it in the review). A stretch with start and end.',
		inputSchema: { slug, start: seconds.optional(), end: seconds.optional() },
		annotations: { readOnlyHint: true }
	}, async (a) => text(await call('GET', `${project(a.slug)}/transcript${query({ start: a.start, end: a.end })}`)));

	tool('get_cut_list', {
		title: 'Read the cut list',
		description: 'The video as it stands: pieces of the recording in order, numbered from 0, each with its start and end (seconds of the recording), its picture (screen or camera), its zoom, its speed when not 1, its length in the cut video and where it starts in the cut video (out). Then the numbers (result: the cut video\'s length), the flags, and the sounds with no words that were dropped.',
		inputSchema: { slug },
		annotations: { readOnlyHint: true }
	}, async (a) => text(numbered(await call('GET', `${project(a.slug)}/cut`))));

	tool('update_cut_list', {
		title: 'Change the cut list',
		description: `Apply operations to the cut list, in order, all or none; returns the new cut list. Pieces are numbered as the list stands when each operation runs: after a drop, the ones behind it move up. Times are seconds of the recording.
- {"op":"trim","piece":3,"start":61.2,"end":70}: move either edge, or both
- {"op":"drop","piece":3}
- {"op":"split","piece":3,"at":65}: two pieces, cut at 65 s
- {"op":"move","piece":3,"to":0}: e.g. a cold open
- {"op":"insert","start":12,"end":15.5}: bring back a stretch, after the last piece that starts before it (or "at": a place in the list; "source": "camera")
- {"op":"zoom","piece":3,"zoom":1.08}: 1 (none) to 3, into the middle of the picture
- {"op":"source","piece":3,"source":"camera"}
- {"op":"speed","piece":3,"speed":1.5}: 1 (none) to 2, the voice kept at its pitch: for a stretch of typing or waiting worth showing but not in full
Give every trim and drop that takes out words a why, a few words the creator reads beside that stretch when reviewing ("said again better at 4:10", "off topic", "a false start"): without one the review says "no reason given".
Drafts and the final are rendered again from the new list.`,
		inputSchema: {
			slug,
			ops: z.array(z.object({
				op: z.enum(['trim', 'drop', 'split', 'move', 'insert', 'zoom', 'source', 'speed']),
				piece: z.number().int().optional(),
				start: seconds.optional(),
				end: seconds.optional(),
				at: z.number().optional().describe('split: seconds of the recording; insert: a place in the list'),
				to: z.number().int().optional(),
				zoom: z.number().optional(),
				source: z.enum(['screen', 'camera']).optional(),
				speed: z.number().optional(),
				why: z.string().max(200).optional().describe('trim, drop: why that stretch comes out, a few words for the creator')
			})).min(1)
		}
	}, async (a) => text(numbered(await call('POST', `${project(a.slug)}/cut`, { ops: a.ops }))));

	tool('render_draft', {
		title: 'Render a draft',
		description: "A small draft of the cut, the recording's time burned in, for the creator to watch: the whole cut, or with start and end (seconds of the recording) just that stretch of it, which is much quicker. Returns a job; when it is done its outputs hold the file's path.",
		inputSchema: { slug, start: seconds.optional(), end: seconds.optional() }
	}, async (a) => text(job(await call('POST', '/jobs', { kind: 'render', args: { slug: a.slug, draft: true, start: a.start, end: a.end } }))));

	tool('render_final', {
		title: 'Render the final video',
		description: 'The finished video at full size, from the cut list as it stands. Only after the creator has said yes to a draft. Returns a job.',
		inputSchema: { slug }
	}, async (a) => text(job(await call('POST', '/jobs', { kind: 'render', args: { slug: a.slug } }))));

	tool('get_frame', {
		title: 'Look at one frame',
		description: 'One frame of the recording as an image: the screen (default), the camera, or the whole frame; a region of it with crop. For a stretch of video, contact_sheet costs far less.',
		inputSchema: {
			slug,
			time: seconds.describe('seconds of the recording'),
			source,
			crop: z.array(z.number().int().min(0)).length(4).optional().describe('[x, y, width, height] inside the picture, in its pixels'),
			width: z.number().int().min(64).max(1920).optional().describe('pixels wide (default 1280)')
		},
		annotations: { readOnlyHint: true }
	}, async (a) => image(await call('GET', `${project(a.slug)}/frame${query({
		t: a.time, source: a.source, crop: a.crop?.join(','), width: a.width ?? 1280
	})}`)));

	tool('contact_sheet', {
		title: 'Look at a stretch',
		description: 'Up to 30 frames on one image, each labelled with its time: at the given times, or every N seconds from start to end. The cheap way to see what happens on screen.',
		inputSchema: {
			slug,
			times: z.array(seconds).max(30).optional(),
			every: z.number().positive().optional().describe('seconds between frames'),
			start: seconds.optional(),
			end: seconds.optional(),
			source
		},
		annotations: { readOnlyHint: true }
	}, async (a) => image(await call('GET', `${project(a.slug)}/sheet${query({
		times: a.times?.join(','), every: a.every, start: a.start, end: a.end, source: a.source
	})}`)));

	tool('export_captions', {
		title: 'Export captions',
		description: "Captions for YouTube from the transcript, retimed to the cut list: only the words the viewer hears, code words and dropped takes left out, two lines of 42 characters at most, 1 to 7 seconds each. Writes <slug>.<lang>.srt and .vtt in the project (either uploads to YouTube); returns their paths, how many captions, and the first three. Without word times from the transcript, a word's time inside its segment is estimated, so a cut through a segment may keep or lose a word at its edge.",
		inputSchema: {
			slug,
			lang: z.string().optional().describe("the recording's language code (default: what the transcript says it is); other languages come with translation")
		}
	}, async (a) => text(await call('POST', `${project(a.slug)}/captions`, { lang: a.lang })));

	tool('write_metadata', {
		title: 'Write the title, description, tags and chapters',
		description: `Checks them against YouTube's rules and saves them with the project: metadata.json, and description.txt (the description with the chapters written in, ready to paste). Refuses with the reason: the title over 100 characters, the description over 5000 bytes with the chapters in, the tags over 500 characters as YouTube counts them (commas, and quotes round a tag with a space), < or > anywhere, a timestamp typed into the description, and chapters that break YouTube's rules: 3 or more, the first at 0:00, in order, each 10 s or more, inside the cut video's length (from the cut list). Put {chapters} in the description where the list goes (e.g. under a "Chapters" line); without it the list goes at the end. Returns the chapters as written.`,
		inputSchema: {
			slug,
			title: z.string(),
			description: z.string().optional().describe('the text, links and hashtags; {chapters} where the chapters go'),
			tags: z.array(z.string()).optional(),
			chapters: z.array(z.object({
				title: z.string(),
				at: seconds.optional().describe('seconds of the cut video (a segment\'s out in get_transcript)'),
				source: seconds.optional().describe('or seconds of the recording (a segment\'s start): mapped to the cut video')
			})).optional().describe('none, or 3 or more, the first at 0')
		}
	}, async (a) => text(await call('POST', `${project(a.slug)}/metadata`, {
		title: a.title, description: a.description ?? '', tags: a.tags ?? [], chapters: a.chapters ?? []
	})));

	tool('get_metadata', {
		title: 'Read the title, description, tags and chapters',
		description: 'What write_metadata saved, and stale: true when the cut has changed since (the chapters would point at the wrong moments: write them again).',
		inputSchema: { slug },
		annotations: { readOnlyHint: true }
	}, async (a) => text(await call('GET', `${project(a.slug)}/metadata`)));

	const region = z.array(z.number().int().min(0)).length(4);

	tool('make_teaser', {
		title: 'Make a teaser',
		description: `A cold open: a few seconds from later in the video (2 to 15 s once sped up), played before the rest. It is saved in the cut list, so the final video (and its captions and chapters) starts with it, and it is rendered on its own as teaser.mp4 for the creator to watch: returns the teaser, the video's new length and a job. Making it again replaces it; remove: true takes it out. E.g. a moment worth waiting for, the first part at 1× and the payoff at 2×, zoomed on the part of the screen that matters, "COMING UP…" on it.`,
		inputSchema: {
			slug,
			ranges: z.array(z.object({
				start: seconds, end: seconds,
				speed: z.number().min(1).max(2).optional().describe('1 to 2 (default: speed below)')
			})).optional().describe('stretches of the recording, played in this order'),
			speed: z.number().min(1).max(2).optional().describe('for ranges without their own (default 1)'),
			zoom: region.optional().describe('[x, y, width, height]: a region of the picture, in its pixels as get_frame\'s crop; widened to the video\'s shape about its middle'),
			source: z.enum(['screen', 'camera']).optional().describe('which picture (default screen)'),
			label: z.string().max(40).optional().describe('drawn on it (default "COMING UP…"; "" for none)'),
			remove: z.boolean().optional().describe('take the teaser out of the cut list')
		}
	}, async (a) => {
		if (a.remove) return text(await call('POST', `${project(a.slug)}/teaser`, { remove: true }));
		if (!a.ranges?.length) throw new Problem('ranges: at least one {start, end}, seconds of the recording');
		const body = { ranges: a.ranges };
		for (const k of ['speed', 'zoom', 'source', 'label']) if (a[k] !== undefined) body[k] = a[k];
		const r = await call('POST', `${project(a.slug)}/teaser`, body);
		return text({ ...r, job: job(r.job) });
	});

	tool('make_short', {
		title: 'Make a Short',
		description: 'A YouTube Short, 1080×1920, from up to 60 s of the final video (or of the recording, with of: "source"), the words burned in a few at a time, the one being said lit up. layout "stack": the screen across the top, the camera below (a recording with a camera; the creator is found in the camera picture by what moves, or give camera); "screen": a region of the screen, crop, at 9:16 (the middle without one). Pick a stretch that stands on its own: one idea, a start that hooks. Returns what it is made of, the file, and a job.',
		inputSchema: {
			slug,
			start: seconds.describe('seconds of the final video (a segment\'s out in get_transcript), or of the recording with of: "source"'),
			end: seconds,
			of: z.enum(['final', 'source']).optional().describe('which clock start and end are on (default final)'),
			layout: z.enum(['stack', 'screen']).optional().describe('default stack'),
			crop: region.optional().describe('[x, y, width, height] of the screen, in its pixels: the part to show'),
			camera: region.optional().describe('[x, y, width, height] of the camera picture to keep (default: about where it moves)'),
			captions: z.boolean().optional().describe('burn the words in (default true)')
		}
	}, async (a) => {
		const r = await call('POST', `${project(a.slug)}/short`, { ...a, slug: undefined });
		return text({ ...r, job: job(r.job) });
	});

	tool('remove_short', {
		title: 'Remove a Short',
		description: 'Delete a Short the creator does not want, so it takes no room and export does not copy it: its video and what was left of making it. Making a Short again over another stretch makes a new file and keeps the old one, so remove the one it replaces once the creator prefers the new one. Refused while its job runs (cancel_job first). Returns the Shorts left. Ask before removing one the creator has not turned down.',
		inputSchema: {
			slug,
			file: z.string().describe('the Short\'s file, as make_short returned it, e.g. short-stack-20-50.mp4')
		}
	}, async (a) => text(await call('POST', `${project(a.slug)}/short`, { remove: a.file })));

	tool('describe_short', {
		title: "Write a Short's title and description",
		description: "A Short's own text for YouTube, checked against its rules (the title 100 characters, the description 5000 bytes, neither with < or >, 60 hashtags at most, tags 500 characters as YouTube counts them) and saved with the Short; export writes it beside the Short as <short>.txt, to paste. Write it from what the Short says (get_transcript over its stretch): a viewer of the Shorts feed has not seen the video. Writing it again replaces it; get_project lists each Short with its text.",
		inputSchema: {
			slug,
			file: z.string().describe("the Short's file, as make_short returned it"),
			title: z.string().max(100),
			description: z.string().optional().describe('a few lines; hashtags at the end, the first three are shown with the Short'),
			tags: z.array(z.string()).optional()
		}
	}, async (a) => text(await call('POST', `${project(a.slug)}/shorts/${encodeURIComponent(a.file)}`, {
		title: a.title, description: a.description ?? '', tags: a.tags ?? []
	})));

	tool('make_end_screen', {
		title: 'Make the end screen',
		description: "The end screen over the video's last seconds (20 by default), with YouTube's end-screen elements' places left clear, in the layout of YouTube Studio's \"2 videos, 1 subscribe\" template: the video playing on, smaller, at the top left; two video slots stacked on the right (a little darker); the subscribe button's place at the bottom left, with an optional line beside it. It fades in over the full picture. It is saved in the cut list, so the final video (and the whole draft) ends with it; it changes no time, so captions and chapters stand. It is also rendered on its own as end-screen.mp4 for the creator to watch: returns the end screen, where it starts in the video, and a job. The creator puts YouTube's elements over the slots in Studio, for as long as the end screen lasts. Making it again replaces it; remove: true takes it out. The video must last 25 s or more.",
		inputSchema: {
			slug,
			label: z.string().max(40).optional().describe('a line beside the subscribe slot, e.g. "Thanks for watching"'),
			length: z.number().min(5).max(20).optional().describe('seconds, 5 to 20 (default 20, the longest YouTube allows)'),
			remove: z.boolean().optional().describe('take the end screen out of the cut list')
		}
	}, async (a) => {
		if (a.remove) return text(await call('POST', `${project(a.slug)}/end-screen`, { remove: true }));
		const body = {};
		for (const k of ['label', 'length']) if (a[k] !== undefined) body[k] = a[k];
		const r = await call('POST', `${project(a.slug)}/end-screen`, body);
		return text({ ...r, job: job(r.job) });
	});

	const coverFields = {
		template: z.enum(['card', 'full']).optional().describe('card (default): the screen on a tilted card, the face at the right, a line at the top and a big one at the bottom; full: the screen filling the cover, the face at the bottom right, two lines at the bottom left'),
		top: z.string().max(60).optional().describe('the smaller line'),
		bottom: z.string().max(40).optional().describe('the big line; *a word* is drawn in yellow'),
		pill: z.string().max(30).optional().describe('a small label, e.g. the product names'),
		screen: z.object({ t: seconds, crop: region.optional() }).optional().describe('the frame of the screen it shows: t, seconds of the recording, and crop, the part of the screen (get_frame\'s)'),
		face: z.object({ t: seconds, crop: region.optional() }).nullable().optional().describe('the frame of the camera for the face (default: the screen\'s moment, the creator found where the picture moves); null for none')
	};

	tool('make_cover', {
		title: 'Make covers',
		description: "YouTube covers (thumbnails), 1280×720, drawn from a template: the fields given here are shared, and variants (1 to 3) change some of them per cover, e.g. the bottom line or the template, for YouTube's Test & Compare. screen is needed. Text is drawn in a bold condensed face, upper case; a line too long is drawn smaller, so keep it to a few words. Making them again replaces them all. Returns the covers as they will be drawn and a job; then get_covers to see them.",
		inputSchema: {
			slug,
			...coverFields,
			variants: z.array(z.object(coverFields)).min(1).max(3).optional().describe('each cover\'s own fields (default: one cover)')
		}
	}, async (a) => {
		const r = await call('POST', `${project(a.slug)}/cover`, { ...a, slug: undefined });
		return text({ ...r, job: job(r.job) });
	});

	tool('make_short_cover', {
		title: "Make a Short's cover",
		description: "A Short's cover, 1080×1920 (the Short's own shape, as the Shorts feed shows it): the two lines at the top, the screen on a tilted card below them, the creator's face under it. Saved with the Short, drawn as <short>.cover.png, and exported beside it. screen defaults to the Short's middle moment; a frame that shows what the Short is about is better, found with contact_sheet. YouTube takes a custom cover for a Short from YouTube Studio on a computer (Partner Program channels); without that, the creator picks a frame in the YouTube app. Making it again replaces it. Returns the cover as it will be drawn and a job; then get_covers with the Short's file to see it.",
		inputSchema: {
			slug,
			file: z.string().describe("the Short's file, as make_short returned it"),
			top: coverFields.top,
			bottom: coverFields.bottom,
			pill: coverFields.pill,
			screen: coverFields.screen,
			face: coverFields.face
		}
	}, async (a) => {
		const body = {};
		for (const k of ['top', 'bottom', 'pill', 'screen', 'face']) if (a[k] !== undefined) body[k] = a[k];
		const r = await call('POST', `${project(a.slug)}/shorts/${encodeURIComponent(a.file)}/cover`, body);
		return text({ ...r, job: job(r.job) });
	});

	tool('get_covers', {
		title: 'Look at the covers',
		description: "The video's covers made last, side by side on one image, each at 640×360: about the size a viewer sees them at. With file, a Short's cover instead, at 540×960.",
		inputSchema: { slug, file: z.string().optional().describe("a Short's file: its cover") },
		annotations: { readOnlyHint: true }
	}, async (a) => image(await call('GET', a.file ? `${project(a.slug)}/shorts/${encodeURIComponent(a.file)}/cover` : `${project(a.slug)}/covers`)));

	/** A dub's route: the language asked for, or the one in the settings. */
	const dubbed = async (a) => `${project(a.slug)}/dub/${a.lang ?? (await call('GET', '/settings')).settings.dub_lang}`;
	const lang = z.enum(['fr', 'en']).optional().describe("the dub's language (default: the one in Spark's settings, French unless the creator chose)");

	tool('dub', {
		title: 'Start a dub',
		description: "The final video in another language: its script, what the viewer hears line by line (from the transcript, through the cut), timed on the final's sound and translated to fit each line's time; then it stops for review. Needs a final of the cut as it stands. Returns a job: get_job until done, then get_dub. until: only the lines before it (a cheap first look). again: start over, the script and any voice dropped (needed when the final was rendered again since).",
		inputSchema: {
			slug,
			lang,
			until: seconds.optional().describe('seconds of the final video: only the lines before it'),
			again: z.boolean().optional()
		}
	}, async (a) => text(job(await call('POST', `${project(a.slug)}/dub`, { ...a, slug: undefined }))));

	tool('get_dub', {
		title: 'Read a dub',
		description: "A dub's script: each line's id, its time in the final video (start, end), what is heard (heard), what the voice says (dub), its budget in characters and its length (chars), keep (demonstration audio: the final's own sound is kept there) and mute (silence there). Also: over_budget (lines to shorten first), to_voice (lines speak_dub will voice), the voice, stage (review, voicing, dubbed), stale (why it is not of the final as it stands) and the files made.",
		inputSchema: { slug, lang },
		annotations: { readOnlyHint: true }
	}, async (a) => text(await call('GET', await dubbed(a))));

	tool('update_dub', {
		title: 'Correct a dub',
		description: "Change lines of a dub's script, all or none: dub (what the voice says: within the line's budget, written for the ear, numbers in words, anything on screen as it is written there), keep (true: the final's own sound plays there, e.g. a clip, a generated voice), mute (true: silence there). Returns the dub as get_dub does.",
		inputSchema: {
			slug,
			lang,
			lines: z.array(z.object({
				id: z.number().int().min(0),
				dub: z.string().optional(),
				keep: z.boolean().optional(),
				mute: z.boolean().optional()
			})).min(1)
		}
	}, async (a) => text(await call('POST', await dubbed(a), { lines: a.lines })));

	tool('speak_dub', {
		title: 'Voice a dub',
		description: "Only after the creator has read the script (get_dub, update_dub): the lines voiced (those not voiced yet, or changed since), put on the final's timeline and onto the final. Spends the creator's dub minutes. voice: one of Gemini's 30 voices (default the settings' voice); a dub keeps the voice it began with, unless revoice, which voices every line again. Returns a job; when done, its outputs are the dubbed video, its sound alone (.m4a) and its captions; the job's log names any line that starts late or is cut by kept audio: shorten those and speak_dub again.",
		inputSchema: {
			slug,
			lang,
			voice: z.string().optional(),
			revoice: z.boolean().optional(),
			subtitled: z.boolean().optional().describe('also a copy with its captions drawn on the picture, for where captions cannot be uploaded (a few minutes more)')
		}
	}, async (a) => {
		const body = {};
		for (const k of ['voice', 'revoice', 'subtitled']) if (a[k] !== undefined) body[k] = a[k];
		return text(job(await call('POST', (await dubbed(a)) + '/speak', body)));
	});

	/** The screen text's route: the language asked for, or the dub's in the settings. */
	const screened = async (a) => `${project(a.slug)}/screen/${a.lang ?? (await call('GET', '/settings')).settings.dub_lang}`;
	const screenLang = z.enum(['fr', 'en']).optional().describe("the language (default: the dub's language in Spark's settings, French unless the creator chose)");

	tool('translate_screen_text', {
		title: 'Translate the slides',
		description: "The text on the final video's slides in another language: every block of text found on the final (slides, title cards, diagrams; an app's own menus and buttons, code, names and URLs are left as they are), its font, colour, size and place measured from the pixels, the frames it is on screen, and a translation that fits the room on the slide; then it stops for review. Needs a final of the cut as it stands. Returns a job: get_job until done, then get_screen_text. again: start over (needed when the final was rendered again since); the creator's corrections are kept.",
		inputSchema: { slug, lang: screenLang, again: z.boolean().optional() }
	}, async (a) => text(job(await call('POST', `${project(a.slug)}/screen`, { ...a, slug: undefined }))));

	tool('get_screen_text', {
		title: 'Read the slides\' text',
		description: "The blocks of text on the final's slides: each block's id, what it says (text, lines separated by \\n), its translation, translate (false: left as it is, and why_not says why), spans (when it is on screen, seconds of the final), weight, scale (the share of the original size its translation is drawn at: under 0.72 it is too long, shorten it), max_chars (each line's room at full size) and still (a picture of it translated, once render_screen_text with stills has run). Also: to_shorten, stage (reading, review, rendered), stale (why it is not of the final as it stands), the stills and the files made.",
		inputSchema: { slug, lang: screenLang },
		annotations: { readOnlyHint: true }
	}, async (a) => text(await call('GET', await screened(a))));

	tool('update_screen_text', {
		title: 'Correct the slides\' text',
		description: "Change blocks, all or none: translation (the block's text in the other language, the slide's line breaks kept as \\n, each line within max_chars), translate (false: leave the block as it is; true: translate one that was left), weight (light, regular or bold: when the measure got it wrong). Kept on the block's text, so the same text elsewhere in the video and a new reading follow. Returns the blocks as get_screen_text does.",
		inputSchema: {
			slug,
			lang: screenLang,
			blocks: z.array(z.object({
				id: z.number().int().min(0),
				translation: z.string().optional(),
				translate: z.boolean().optional(),
				weight: z.enum(['light', 'regular', 'bold']).optional()
			})).min(1)
		}
	}, async (a) => text(await call('POST', await screened(a), { blocks: a.blocks })));

	tool('render_screen_text', {
		title: 'Draw the slides in the other language',
		description: "Each translated block hidden (its area rebuilt from what surrounds it) and its translation drawn in the same font, colour, size and place, for the frames it is on screen. stills: true makes one picture a block's appearance instead (quick: look at them with get_screen_still before the video). Without stills: <project>.<lang>.screen.mp4, with the dub's voice when there is a dub of this final, else the final's sound. until: only the video before it. Returns a job; a block whose surroundings move while it shows (text over the presenter) is left as it is, and the job's log says so.",
		inputSchema: { slug, lang: screenLang, stills: z.boolean().optional(), until: seconds.optional() }
	}, async (a) => {
		const body = {};
		for (const k of ['stills', 'until']) if (a[k] !== undefined) body[k] = a[k];
		return text(job(await call('POST', (await screened(a)) + '/render', body)));
	});

	tool('get_screen_still', {
		title: 'Look at a translated slide',
		description: "One still made by render_screen_text with stills: the final at that moment with its slides translated. still: its name, from get_screen_text (a block's still, or one of stills).",
		inputSchema: { slug, lang: screenLang, still: z.string().regex(/^\d{4}\.\d{2}\.jpg$/) },
		annotations: { readOnlyHint: true }
	}, async (a) => image(await call('GET', `${await screened(a)}/stills/${a.still}`)));

	tool('export', {
		title: 'Export the finished files',
		description: "Copy what the creator uploads to YouTube into a folder of theirs: the final video, its captions (SRT and VTT, written again from the cut as it stands), description.txt (the chapters written in), title.txt and tags.txt to paste, the Shorts, the covers, a dub of this final (its video, its sound alone, its captions) and its slides in another language. Default folder: a folder per project in the export folder of Spark's settings (Spark in their Movies folder until the creator chooses another). Refused while the final or the chapters are not of the cut as it stands: render_final or write_metadata again first. Returns the folder, the files, and notes on what is missing. Exporting again replaces the files; it never deletes anything in the folder.",
		inputSchema: {
			slug,
			folder: z.string().optional().describe("a full path, if the creator names one (it is made if missing)")
		}
	}, async (a) => text(await call('POST', `${project(a.slug)}/export`, a.folder ? { folder: a.folder } : undefined)));

	// the panel in the chat. The page is the same whenever it is read (Claude Desktop reads it once, when the
	// conversation opens); what it shows comes in the result of the `show` call that draws it.
	server.registerResource('panel', PANEL_URI, {
		title: 'Spark in the chat',
		description: 'The covers composer, a Short, the YouTube text or a video, drawn by Spark inside the conversation.',
		mimeType: PANEL_MIME,
		_meta: panel ? panelMeta(panel.origin) : {}
	}, async () => ({
		contents: [{
			uri: PANEL_URI, mimeType: PANEL_MIME, _meta: panel ? panelMeta(panel.origin) : {},
			text: panel ? panelPage({ ui: UI, origin: panel.origin, secret: panel.secret })
				: '<!doctype html><meta charset="utf-8"><p>Spark\'s panel could not start on this computer.</p>'
		}]
	}));

	const VIEWS = {
		covers: 'the covers composer',
		short: 'the Short',
		description: 'the title, description, tags and chapters',
		video: 'the video'
	};
	const meeting = (m) => `/meetings/${encodeURIComponent(m)}`;
	const meetingName = z.string().describe('the meeting, as list_meetings names it (its slug)');

	tool('list_meetings', {
		title: 'List meetings',
		description: "The creator's meetings (calls and meetings recorded or imported in Spark's Library), newest first: title, when, length, where each stands (recording, transcribed, named: its voices named, proposed, reviewed, exported), the voices and how many items are proposed, validated, rejected.",
		inputSchema: {},
		annotations: { readOnlyHint: true }
	}, async () => text((await call('GET', '/meetings')).meetings));

	tool('get_meeting', {
		title: 'Get a meeting',
		description: 'One meeting: its description, language, tracks (on a call, mic is the creator\'s side and system the other side), its voices with the names given to them, where it stands, and its jobs.',
		inputSchema: { meeting: meetingName },
		annotations: { readOnlyHint: true }
	}, async (a) => {
		const { slug, title, description, started, duration, mode, language, stage, speakers, items, exported, jobs } = await call('GET', meeting(a.meeting));
		return text({ slug, title, description, started, duration, mode, language, stage, items, exported,
			speakers: (speakers ?? []).map(({ id, name, kind, track, seconds }) => ({ id, name, kind, track, seconds })),
			jobs: (jobs ?? []).map(job) });
	});

	tool('get_meeting_transcript', {
		title: 'Read a meeting',
		description: "What was said, turn by turn: who (the voice's name, or S1… when nobody named it), when (m:ss and seconds from the start), the words, and the ids of its lines (L12…), which proposals cite. Lines about someone's health or a disability come masked. A stretch with start and end (seconds), or one voice with speaker (S1…).",
		inputSchema: { meeting: meetingName, start: seconds.optional(), end: seconds.optional(), speaker: z.string().optional() },
		annotations: { readOnlyHint: true }
	}, async (a) => {
		const t = await call('GET', `${meeting(a.meeting)}/transcript${query({ start: a.start, end: a.end, speaker: a.speaker, masked: 1 })}`);
		return text({ speakers: t.speakers, turns: t.turns.map(({ name, at, start, end, text: said, lines, masked }) => ({ name, at, start, end, text: said, lines, ...(masked ? { masked } : {}) })) });
	});

	tool('get_meeting_summary', {
		title: "Read a meeting's summary",
		description: "The summary and the items proposed by the model on this computer: facts, decisions, actions (who, by when), people mentioned, open questions, each citing its lines and times, each with its status: proposed (unchecked), validated (checked by the creator) or rejected. Only validated items are the creator's. Sensitive items cite a line about someone's health.",
		inputSchema: { meeting: meetingName },
		annotations: { readOnlyHint: true }
	}, async (a) => {
		const { context, items, summary, model, written_by } = await call('GET', `${meeting(a.meeting)}/proposals`);
		return text({ written_by, model, context, summary, items });
	});

	tool('import_meeting', {
		title: 'Import a meeting',
		description: "Start on an audio file of a call or a meeting (a voice memo, an iPhone call recording: m4a, mp3, wav…): copied into Spark's Library and transcribed on this computer (whisper.cpp), its voices told apart. Nothing leaves the computer and it spends no minutes; it takes about half the meeting's length. Returns the meeting and a job: follow it with get_job. The creator then names the voices in Spark (\"Who was this?\") and asks for the proposals there.",
		inputSchema: {
			path: z.string().describe('the full path of the audio file on this computer'),
			title: z.string().optional().describe("the meeting's name (default: the file's name)"),
			description: z.string().optional().describe('a line on what it was about: it helps Whisper spell the names'),
			language: z.enum(['fr', 'en', 'auto']).optional().describe("the language spoken (default: Spark's setting)"),
			start: z.union([z.number(), z.string()]).optional().describe('only from here: seconds, or a time like "1:00:00". The part before is never copied nor transcribed. For "the last 15 minutes", get the length first (or give start as the file\'s length minus 900 once you know it)'),
			end: z.union([z.number(), z.string()]).optional().describe('only up to here (default: the end of the file)'),
			project: z.string().optional().describe("the project the meeting belongs to, by its name as the creator calls it: what is learned in it is filed under that project only")
		}
	}, async (a) => {
		const made = await call('POST', '/meetings/import', a);
		return text({ meeting: made.slug, title: made.title, duration: made.duration, excerpt: made.excerpt ?? null, project: made.project ?? null, job: job(made.job) });
	});

	tool('write_notes', {
		title: 'File notes of a meeting that was not recorded',
		description: "When the creator tells you what was said in a call or a meeting that was not recorded, file it in Spark's Library as notes: a meeting with no sound whose lines are the text (each paragraph and each item of a list a line). Write the text in the creator's own words, as they gave it, without adding anything they did not say; show it to them before you file it. Spark's local model then proposes the facts, decisions and actions from it, which the creator reviews in Spark, as for a recorded call, and the package carries the text (notes.md).",
		inputSchema: {
			title: z.string().describe("the meeting's name, e.g. \"Call with Sam\""),
			text: z.string().describe('the notes: paragraphs separated by a blank line, lists with "- "'),
			language: z.enum(['fr', 'en']).optional().describe("the notes' language (default: Spark's setting)"),
			description: z.string().optional(),
			project: z.string().optional().describe("the project it belongs to, by its name (the todo list's, when Spark is signed in to it)")
		}
	}, async (a) => {
		const made = await call('POST', '/meetings/notes', a);
		return text({ meeting: made.slug, title: made.title, project: made.project ?? null, stage: made.stage, lines: (made.speakers ?? [])[0]?.lines ?? null });
	});

	tool('update_meeting', {
		title: 'Rename a meeting or set its project',
		description: "Change a meeting's title, its description or the project it belongs to (null takes it off). The project goes into the meeting package, so an app reading it files what was said under that project and nowhere else. When Spark is signed in to the creator's todo list, a project's name takes that project's id; a name the list does not have is kept as it is, and the answer gives the list's names (projects): ask the creator which one they meant rather than inventing one.",
		inputSchema: {
			meeting: meetingName,
			title: z.string().optional(),
			description: z.string().optional(),
			project: z.string().nullable().optional().describe("the project's name, or null for none")
		}
	}, async ({ meeting, ...changes }) => {
		const m = await call('POST', `/meetings/${encodeURIComponent(meeting)}/about`, changes);
		return text({ meeting: m.slug, title: m.title, description: m.description, project: m.project ?? null, ...(m.projects ? { projects: m.projects } : {}) });
	});

	// the lesson room
	const room = (r) => `/rooms/${encodeURIComponent(r)}`;
	const roomName = z.string().describe('the room, as create_room or list_rooms names it (its slug)');
	const roomView = ({ slug, title, learner, created, ended, e2e, learner_link, trainer_url, tabs, pack, relay }) =>
		({ room: slug, title, learner, created, ended, encrypted: e2e, learner_link, trainer_url, relay: relay && (relay.lan ? 'this Mac, on the local network' : relay.local ? 'this Mac' : relay.http),
			tabs: (tabs ?? []).map(({ n, title: t, kind, show }) => ({ n, title: t, kind, ...(show === false ? { shown: false } : {}) })), pack: pack ?? null });

	tool('create_room', {
		title: 'Open a lesson room',
		description: "Opens a lesson room for a lesson the creator gives over a call held elsewhere (Zoom, Meet, Teams): the creator's page opens in their browser, and the learner joins from the link returned (a plain browser, nothing to install). Give the link to the creator to send; never send it yourself. Then put pages in it with add_room_tab. lan: true when the learner is on the same Wi-Fi and no relay on the internet is set up (the lesson is then not end-to-end encrypted).",
		inputSchema: {
			title: z.string().describe("the lesson's name, as the learner will see it"),
			learner: z.string().optional().describe("the learner's first name, for the pack (nothing else about them)"),
			lan: z.boolean().optional().describe('the learner is on the same local network (default: the setting)'),
			open: z.boolean().optional().describe("open the trainer's page in the creator's browser (default true)")
		}
	}, async (a) => {
		const made = await call('POST', '/rooms', { title: a.title, ...(a.learner ? { learner: a.learner } : {}), ...(a.lan !== undefined ? { lan: a.lan } : {}) });
		if (a.open !== false) {
			const { token } = await engine();
			openLink(`${made.trainer_url}?token=${encodeURIComponent(token)}`); // the page keeps it for the tab and takes it out of the address
		}
		return text({ ...roomView(made), next: 'Give the creator the learner_link to send to the learner. Add pages with add_room_tab.' });
	});

	tool('add_room_tab', {
		title: 'Put a page in the lesson room',
		description: "Adds a tab to a lesson room, shown to the creator and the learner within 2 s (unless show is false). html: the page itself (a whole HTML document: an activity, slides, a word list); or path: a file on this computer: an .html file, with the pictures, sounds, styles and scripts beside it put inside it (missing says which it could not find), or a picture, a sound, a film (11 MB at most) or a PDF, each shown in a page of its own (a PDF a page at a time); or youtube: a YouTube video's link, which plays on both sides, the learner's following the creator's play, pause and seek. A page that reports through window.sparkRoom (state, note, result) gets its answers into the pack.",
		inputSchema: {
			room: roomName,
			title: z.string().optional().describe("the tab's name (default: the page's <title>)"),
			html: z.string().optional().describe('the page, a whole HTML document'),
			path: z.string().optional().describe('or the full path of a file on this computer: .html, a picture, a sound, a film or a PDF'),
			youtube: z.string().optional().describe("or a YouTube video's link"),
			show: z.boolean().optional().describe('show it at once (default true); false keeps it for later')
		}
	}, async (a) => {
		if ([a.html, a.path, a.youtube].filter(Boolean).length !== 1) throw new Problem('give the tab as html, path or youtube, one of the three');
		const t = await call('POST', `${room(a.room)}/tabs`, { ...(a.title ? { title: a.title } : {}), ...(a.html ? { html: a.html } : a.path ? { path: a.path } : { youtube: a.youtube }), ...(a.show === false ? { show: false } : {}) });
		return text({ n: t.n, title: t.title, shown: t.show, ...(t.missing?.length ? { missing: t.missing } : {}) });
	});

	tool('list_rooms', {
		title: 'List lesson rooms',
		description: 'The lesson rooms, newest first: title, learner, when, ended or not, how many tabs, where the pack is once written.',
		inputSchema: {},
		annotations: { readOnlyHint: true }
	}, async () => text(await call('GET', '/rooms')));

	tool('get_room', {
		title: 'Get a lesson room',
		description: "One lesson room: its tabs, the learner's link, whether it has ended, and its pack once written.",
		inputSchema: { room: roomName },
		annotations: { readOnlyHint: true }
	}, async (a) => text(roomView(await call('GET', room(a.room)))));

	tool('get_room_pack', {
		title: "Read a lesson's pack",
		description: "The pack written for the learner when the lesson ended: per tab, each answer (what the learner gave, what was expected, right or not, the page's explanation), the page's final state, how much ink; the notes, homework and links; the call it is lined up with when Meetings recorded it, and its checked summary. rewrite: true writes it again first (a call transcribed since, say). folder is where it is; view opens its replay on this computer.",
		inputSchema: {
			room: roomName,
			rewrite: z.boolean().optional().describe('write the pack again first (default false)'),
			audio: z.boolean().optional().describe("with rewrite: the call's sound in the pack (default true)")
		},
		annotations: { readOnlyHint: false }
	}, async (a) => {
		if (a.rewrite) await call('POST', `${room(a.room)}/pack`, a.audio === false ? { audio: false } : {});
		return text(await call('GET', `${room(a.room)}/pack`));
	});

	// a Spark call planned with Claude, its lesson prepared, followed and analysed
	const callId = z.string().describe('the call, as create_call or list_calls names it (its id)');
	const lessonOf = async (id) => (await call('GET', `/calls/${encodeURIComponent(id)}`)).lesson;
	const waitLink = async (id) => {
		for (let i = 0; i < 30; i++) {
			const p = await call('GET', `/calls/${encodeURIComponent(id)}`);
			if (p.link || p.error) return p;
			await new Promise((r) => setTimeout(r, WAIT_STEP));
		}
		return call('GET', `/calls/${encodeURIComponent(id)}`);
	};

	tool('create_call', {
		title: 'Plan a Spark call, with its lesson',
		description: "Plans a Spark call (Spark's own video call, in Spark's window and the learner's browser) and, unless lesson is false, makes its lesson at once, so you can put activities in it now for later. Returns the learner's link: give it to the creator to send (never send it yourself); it works for a week. A group (up to 3 learners) shares that one link: each opens it in their own browser. Then add_call_tab for each activity, page, PDF, video or site. The creator starts the call in Spark, or asks you (start_call).",
		inputSchema: {
			title: z.string().describe("the call's name, as the learner sees it (\"Since or for, with Sam\")"),
			learner: z.string().optional().describe("the learner's first name (nothing else about them); for a group, their first names, \"Sam, Ana, Leo\""),
			lesson: z.boolean().optional().describe('false for a plain call with no lesson (a client, a colleague); default true'),
			starts: z.string().optional().describe('when it starts, in the Mac\'s own time (2026-12-10T18:00), at most a week ahead: the link lives a week')
		}
	}, async (a) => {
		const made = await call('POST', '/calls', { title: a.title, ...(a.learner ? { learner: a.learner } : {}), ...(a.lesson === false ? { lesson: false } : {}), ...(a.starts ? { starts: a.starts } : {}) });
		const p = await waitLink(made.id);
		return text({ call: p.id, title: p.title, learner: p.learner, learner_link: p.link, link_expires: p.expires, lesson: p.lesson, starts: p.starts, ...(p.error ? { error: p.error } : {}),
			next: p.link ? 'Give the creator the learner_link to send.' + (p.lesson ? ' Put activities in the lesson with add_call_tab.' : '') : "Spark did not make the call's link yet (is Spark open, with Settings, Calls set up?): get_call later; tabs can be added already." });
	});

	tool('list_calls', {
		title: 'List planned Spark calls',
		description: 'The Spark calls planned with create_call, newest first: title, learner, the learner link, its tabs, started or not, whether its lesson has ended.',
		inputSchema: {},
		annotations: { readOnlyHint: true }
	}, async () => text((await call('GET', '/calls')).calls));

	tool('get_call', {
		title: 'Get a planned Spark call',
		description: "One planned call: the learner's link, its lesson's tabs, started or not, ended or not.",
		inputSchema: { call: callId },
		annotations: { readOnlyHint: true }
	}, async (a) => text(await call('GET', `/calls/${encodeURIComponent(a.call)}`)));

	tool('start_call', {
		title: 'Start a planned Spark call',
		description: "Opens the planned call's window in Spark, its lesson ready (Lesson shows it). Only when the creator asks: the learner joins from the link they were sent.",
		inputSchema: { call: callId }
	}, async (a) => {
		await call('POST', `/calls/${encodeURIComponent(a.call)}/start`, {});
		for (let i = 0; i < 20; i++) {
			const p = await call('GET', `/calls/${encodeURIComponent(a.call)}`);
			if (p.started || p.error) return text({ call: p.id, started: p.started, ...(p.error ? { error: p.error } : {}) });
			await new Promise((r) => setTimeout(r, WAIT_STEP));
		}
		return text({ call: a.call, started: null, said: 'Spark has not opened it yet: is Spark open?' });
	});

	tool('add_call_tab', {
		title: "Put something in a call's lesson",
		description: "Adds a tab to the lesson of a planned call (call) or of any lesson (room), before or during the call: html (a whole HTML document you made, e.g. with the activities skill), path (a file on this computer: .html with what it loads, a picture, a sound, a film up to 11 MB, a PDF), youtube (a video's link: it plays on both sides), or web (a site's address: it opens in Spark's call window and the learner sees it mirrored, private fields masked). During the call it appears within 2 s; before, it is waiting there. show false keeps it in the menu without showing it. A page that reports through window.sparkRoom gets its answers into the pack.",
		inputSchema: {
			call: callId.optional(),
			room: roomName.optional(),
			title: z.string().optional().describe("the tab's name (default: the page's <title>)"),
			html: z.string().optional(),
			path: z.string().optional(),
			youtube: z.string().optional(),
			web: z.string().optional().describe("a web page's address (https://…)"),
			show: z.boolean().optional()
		}
	}, async (a) => {
		if ([a.html, a.path, a.youtube, a.web].filter(Boolean).length !== 1) throw new Problem('give the tab as html, path, youtube or web, one of the four');
		if (!a.call === !a.room) throw new Problem('give call (a planned call) or room (a lesson), one of the two');
		const lesson = a.call ? await lessonOf(a.call) : a.room;
		const what = a.html ? { html: a.html } : a.path ? { path: a.path } : a.youtube ? { youtube: a.youtube } : { web: a.web };
		const t = await call('POST', `${room(lesson)}/tabs`, { ...(a.title ? { title: a.title } : {}), ...what, ...(a.show === false ? { show: false } : {}) });
		return text({ n: t.n, title: t.title, kind: t.kind, shown: t.show, ...(t.missing?.length ? { missing: t.missing } : {}) });
	});

	tool('get_call_live', {
		title: 'How the lesson is going, now',
		description: "During a call: the lesson's answers so far, tab by tab (what the learner gave, what was expected, right or not), the mistakes on their own, the notes the pages made, which tab is shown and who has control. As saved a few seconds ago. With several learners (a group call, up to 19): each answer says by whom (`by`: the learner who had control when the page gave it, or who gave it on their own copy when the trainer set the activity to \"Everyone does it\"; or trainer), `learners` has each one's answers, right ones and mistakes by name, `here` who is in the lesson, and `class`, tab by tab and item by item, who is right, who is stuck (their last answer wrong) and who has not answered yet, with a line to say it (\"Item 4: 7 stuck, 9 right, 3 not yet\"). Use it to suggest what to do next, for the group or for one learner; say what you base it on.",
		inputSchema: { call: callId.optional(), room: roomName.optional() },
		annotations: { readOnlyHint: true }
	}, async (a) => {
		if (!a.call === !a.room) throw new Problem('give call or room, one of the two');
		return text(await call('GET', `${room(a.call ? await lessonOf(a.call) : a.room)}/live`));
	});

	tool('get_call_pack', {
		title: "Read a call's lesson pack",
		description: "After the call: the learner's pack (every answer, right or not and why, the notes, homework, the chat, and the call's transcript once Spark has transcribed it on this computer, health lines masked). With several learners, each answer says by whom (`by`) and `learners` tallies each one by name; on a group call the transcript has a voice a person, named from their own track. Write your analysis from it, then save_lesson_notes. rewrite: true writes it again first.",
		inputSchema: { call: callId.optional(), room: roomName.optional(), rewrite: z.boolean().optional() },
		annotations: { readOnlyHint: false }
	}, async (a) => {
		if (!a.call === !a.room) throw new Problem('give call or room, one of the two');
		const lesson = a.call ? await lessonOf(a.call) : a.room;
		if (a.rewrite) await call('POST', `${room(lesson)}/pack`, {});
		return text(await call('GET', `${room(lesson)}/pack`));
	});

	tool('save_lesson_notes', {
		title: 'Save your analysis of a lesson',
		description: "Saves what you wrote from the pack. learner: for the learner, short and kind (what went well, what to work on, their homework), in their language when the creator asks; it goes INTO their pack, as the replay's Lesson notes tab and in notes.md. With several learners, learner is the group's notes, and learners ({\"Sam\": \"…\", \"Ana\": \"…\"}, by the names get_call_pack gives) a note for each, shown under their name: the pack is the group's, so everyone with the link reads them all; keep each kind and say nothing there you would not say in front of the group. trainer: for the creator only (the mistakes by pattern, what improved, what to do next lesson, per learner when there are several); it is kept beside the pack, never inside it. Markdown. Saving again replaces them. Nothing is sent anywhere.",
		inputSchema: {
			call: callId.optional(),
			room: roomName.optional(),
			learner: z.string().optional().describe("for the learner, in their pack (Markdown); with several learners, the group's"),
			learners: z.record(z.string(), z.string()).optional().describe('several learners: a note each, by name, in the (shared) pack (Markdown)'),
			trainer: z.string().optional().describe('for the creator only, beside the pack (Markdown)'),
			language: z.string().optional().describe("the learner part's language, e.g. fr, en")
		}
	}, async (a) => {
		if (!a.call === !a.room) throw new Problem('give call or room, one of the two');
		if (!a.learner && !a.trainer && !(a.learners && Object.keys(a.learners).length)) throw new Problem('give learner, learners, trainer, or several');
		const lesson = a.call ? await lessonOf(a.call) : a.room;
		return text(await call('POST', `${room(lesson)}/analysis`, { ...(a.learner ? { learner: a.learner } : {}), ...(a.learners ? { learners: a.learners } : {}), ...(a.trainer ? { trainer: a.trainer } : {}), ...(a.language ? { language: a.language } : {}) }));
	});

	tool('share_call_pack', {
		title: "Share a lesson's pack with the learner",
		description: "Only when the creator asks, after the call: Spark seals the lesson's pack with the lesson link's key and puts it on Spark Calls' relay, so the learner's own lesson link opens it (their replay, answers, the notes, the chat, your Lesson notes for them, the transcript once made), until it expires (days: 7, 30 or 90; default 30). sound: true adds the call's sound (ask first: it is large). The trainer's notes are never in it. stop: true revokes it (deleted from the relay). Sharing again replaces it; once shared, a pack written again (the transcript, new notes) is shared again by itself. Returns the learner's link: the creator sends it; you never do.",
		inputSchema: {
			call: callId.optional(),
			room: roomName.optional(),
			days: z.union([z.literal(7), z.literal(30), z.literal(90)]).optional(),
			sound: z.boolean().optional(),
			stop: z.boolean().optional()
		}
	}, async (a) => {
		if (!a.call === !a.room) throw new Problem('give call or room, one of the two');
		const lesson = a.call ? await lessonOf(a.call) : a.room;
		if (a.stop) return text(await call('POST', `${room(lesson)}/unshare`, {}));
		return text(await call('POST', `${room(lesson)}/share`, { days: a.days || 30, sound: Boolean(a.sound) }));
	});

	// webinars, made by the shell on the relay (engine/webinars.py), followed live, packed after
	const webinarId = z.string().describe('the webinar, as create_webinar or list_webinars names it (its id)');
	const wpath = (id) => `/webinars/${encodeURIComponent(id)}`;
	tool('create_webinar', {
		title: 'Plan a webinar',
		description: "Makes a Spark webinar (21 to about 1,000 people, on Spark Calls' relay): attendees register with their name, wait in a lobby that tells them it is recorded, then watch the stage (the creator and up to two panelists), chat, ask and vote in the Q&A, answer polls. Returns the join link (for attendees) and the panel link (for up to two co-presenters): give them to the creator to send; never send them yourself. email: true asks attendees for their email too (only when the creator needs it, e.g. to send the recording); they are told why, and it stays in Spark. starts: when it begins (ISO time), shown in the lobby. The creator starts it in Spark, or asks you (start_webinar).",
		inputSchema: {
			title: z.string().describe("the webinar's name, as attendees see it"),
			starts: z.string().optional().describe('when it starts, e.g. 2026-12-10T18:00'),
			email: z.boolean().optional().describe("ask attendees for their email (default false: a name only)"),
			record: z.boolean().optional().describe('record the stage and the chat on this computer (default true; attendees are told)')
		}
	}, async (a) => {
		const made = await call('POST', '/webinars', { title: a.title, ...(a.starts ? { starts: a.starts } : {}), ...(a.email ? { email: true } : {}), ...(a.record === false ? { record: false } : {}) });
		let w = made;
		for (let i = 0; i < 30 && !w.link && !w.error; i++) { await new Promise((r) => setTimeout(r, WAIT_STEP)); w = await call('GET', wpath(made.id)); }
		return text({ webinar: w.id, title: w.title, starts: w.starts, join_link: w.link, panel_link: w.panel_link, expires: w.expires, email_asked: w.email, ...(w.error ? { error: w.error } : {}),
			next: w.link ? 'Give the creator the join link (attendees) and the panel link (co-presenters) to send.' : 'Spark did not make the webinar yet (is Spark open, with Settings, Calls set up?): get it later with list_webinars.' });
	});
	tool('list_webinars', {
		title: 'List webinars',
		description: 'The webinars made with create_webinar, newest first: title, start, links, started, ended, pack written, replay shared.',
		inputSchema: {},
		annotations: { readOnlyHint: true }
	}, async () => text((await call('GET', '/webinars')).webinars));
	tool('start_webinar', {
		title: 'Open a webinar in Spark',
		description: "Opens the webinar's host window in Spark (the stage: camera, microphone, screen, pages to present, polls). Attendees stay in the lobby until the creator presses Start the webinar there. Only when the creator asks.",
		inputSchema: { webinar: webinarId }
	}, async (a) => {
		await call('POST', `${wpath(a.webinar)}/start`, {});
		for (let i = 0; i < 20; i++) {
			const w = await call('GET', wpath(a.webinar));
			if (w.ask !== 'start' || w.error) return text({ webinar: w.id, opened: !w.error, ...(w.error ? { error: w.error } : {}) });
			await new Promise((r) => setTimeout(r, WAIT_STEP));
		}
		return text({ webinar: a.webinar, opened: null, said: 'Spark has not opened it yet: is Spark open?' });
	});
	tool('get_webinar_live', {
		title: 'How the webinar is going, now',
		description: "During a webinar (as its host window said a few seconds ago): its state, how many are watching (and the peak), who is on the stage, who is speaking, raised hands, the chat's settings and last 30 lines, the questions by votes (answered or not), every poll with its combined results (an activity's item by item: right, not yet, and the wrong answers given), the page presented, the recording. Never who answered what. Use it to suggest what to answer, ask or show next; say what you base it on.",
		inputSchema: { webinar: webinarId },
		annotations: { readOnlyHint: true }
	}, async (a) => text(await call('GET', `${wpath(a.webinar)}/live`)));
	tool('get_webinar_pack', {
		title: "Read a webinar's pack",
		description: "After a webinar: its pack (written when it ended, on this computer): the chat (what the host took down left out), the Q&A by votes, every poll's last results, the pages presented, how many registered and watched, and its recording in the Library (transcribed there like a call). rewrite: true writes it again first (once the recording is in the Library, say). folder is where it is; replay is its offline replay page.",
		inputSchema: { webinar: webinarId, rewrite: z.boolean().optional() },
		annotations: { readOnlyHint: false }
	}, async (a) => {
		if (a.rewrite) await call('POST', `${wpath(a.webinar)}/pack`, {});
		return text(await call('GET', `${wpath(a.webinar)}/pack`));
	});
	tool('share_webinar_pack', {
		title: "Share a webinar's replay",
		description: "Only when the creator asks, after the webinar: Spark seals its replay (the chat, the Q&A, the polls, the pages presented; the stage's sound with sound: true, ask first: it is large) and puts it on Spark Calls' relay until it expires (days: 7, 30 or 90; default 30). Returns the replay link: whoever has it can open it, so the creator decides who gets it and sends it; you never do. Who registered is never in it. stop: true revokes it.",
		inputSchema: { webinar: webinarId, days: z.union([z.literal(7), z.literal(30), z.literal(90)]).optional(), sound: z.boolean().optional(), stop: z.boolean().optional() }
	}, async (a) => {
		if (a.stop) return text(await call('POST', `${wpath(a.webinar)}/unshare`, {}));
		return text(await call('POST', `${wpath(a.webinar)}/share`, { days: a.days || 30, sound: Boolean(a.sound) }));
	});

	tool('show', {
		title: 'Show it in the chat',
		description: "Shows the creator what was made, inside this conversation, with what they need to change it themselves, so they never have to go to a folder: covers (the composer: the 1–3 covers as they will be drawn; the creator drags the words, the pill, the screen and the face, resizes, rewords, picks other moments, and draws them), short (a Short playing; its range, layout and words to change and make again), description (the title, description, tags and chapter titles to correct and save, checked against YouTube's rules), video (a draft, the final, the teaser or the end screen playing; Open in Spark for the review). Call it once a thing is made, as your turn's last call, and say in a line what to look at. What the creator saves there, you are told. In an app that draws no panels, it opens the same page in their browser.",
		inputSchema: {
			slug,
			view: z.enum(['covers', 'short', 'description', 'video']),
			file: z.string().optional().describe('short: which Short (default the last made); video: which file (default draft.mp4; the final is <slug>.mp4, then teaser.mp4, end-screen.mp4)')
		},
		annotations: { readOnlyHint: true },
		_meta: { ui: { resourceUri: PANEL_URI }, 'ui/resourceUri': PANEL_URI }
	}, async (a) => {
		const p = await call('GET', project(a.slug)); // the project exists, and Spark is running
		if (a.file && !p.files.includes(a.file)) throw new Problem(`${a.slug} has no ${a.file}: ${p.files.filter((f) => f.endsWith('.mp4')).join(', ') || 'no videos yet'}`);
		if (!panel) throw new Problem("Spark's panel could not start on this computer, so it cannot be shown here: give the creator the file's name, and say it is in the project's Outputs in Spark.");
		const what = { view: a.view, slug: a.slug, file: a.file || '' };
		const drawn = Boolean(server.server.getClientCapabilities()?.extensions?.[UI_EXTENSION]);
		let said = `Shown in the chat: ${VIEWS[a.view]} of ${a.slug}${a.file ? ` (${a.file})` : ''}. The creator can change it there; what they save, you are told.`;
		if (!drawn) {
			const link = `${panel.origin}/panel.html?${new URLSearchParams({ token: panel.secret, ...what })}`;
			openLink(link);
			said = `This app draws no panels, so ${VIEWS[a.view]} was opened in the creator's browser instead. If it did not open: ${link}`;
		}
		return { content: [{ type: 'text', text: said }], structuredContent: { panel: what } };
	});

	// Each tool offered or not by its studio, now and whenever _settings.json changes (a look every few seconds).
	let seen = '';
	const offer = () => {
		let stamp;
		try { stamp = String(statSync(path.join(WORK, '_settings.json')).mtimeMs); } catch { stamp = 'none'; }
		if (stamp === seen) return;
		seen = stamp;
		const on = studiosOn();
		for (const [name, t] of registered) {
			const studio = studioOf(name);
			const want = !studio || !on || on.includes(studio);
			if (want && !t.enabled) t.enable();
			else if (!want && t.enabled) t.disable();
		}
	};
	offer();
	setInterval(offer, STUDIO_LOOK).unref();

	return server;
}

/** A page opened in the creator's browser, for an app that draws no panels. */
function openLink(link) {
	const [command, args] = process.platform === 'darwin' ? ['open', [link]]
		: process.platform === 'win32' ? ['cmd', ['/c', 'start', '', link]] : ['xdg-open', [link]];
	if (process.env.SPARK_NO_OPEN) return;
	spawn(command, args, { detached: true, stdio: 'ignore' }).unref();
}

let panel = null;
try {
	panel = await startPanel({ work: WORK, ui: UI, engine });
} catch (err) {
	console.error(`spark: the panel did not start: ${err.message}`); // the tools work without it
}
await createServer(panel).connect(new StdioServerTransport());
