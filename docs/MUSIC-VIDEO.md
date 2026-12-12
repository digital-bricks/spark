# Music videos: a song in, a painted, animated video out (proposed)

**Status (12 Dec 2026):** a method, proved on the first 32 seconds of one song; **no Spark tool carries it yet.** The
work was done by hand with three small scripts (the spike's `musicvideo/` folder, not in the repository) that call
Google's models with the creator's own Gemini key. §1–§8 are the method, as it worked, with its costs, checks, prompts
and failures. §9 proposes the MCP tools that would carry it, and which script each one wraps. §10 is the paragraph
Spark's MCP instructions would gain once they exist.

Left out on purpose: the earlier attempts to *render* the video (a 2D puppet drawn in a page, then a 3D film with a
rigged singer). They took days and are not worth trying again; the 3D film is not even needed as a layout (§8, the
first row). The only thing kept from them is the song analysis (§2).

## 0. The method in one screen

```
the song (mix, lead-vocal stem, lyrics)
  → analyse it: beats, downbeats, sections, every sung word's time                        free, on this computer
  → storyboard: a shot list on the song's sections and lines, and a written bible           free (Claude writes it)
  → reference sheets: the character in each outfit, the prop, one master painting a set    about $0.16 each
  → a key frame per shot, painted from a shot brief + the labelled references              about $0.16 (edits $0.09)
  → CHECK every key frame (a failed one is repainted, never animated)
  → a take per shot: Gemini Omni Flash, image to video, from the checked key frame         about $0.07 a second
  → CHECK every take
  → sung close-ups: Omni sings the exact line; its word times are mapped onto the real vocal (lip sync)
  → cut to the song: each take trimmed to its shot, the song's mix underneath
```

What it cost: the first 32 seconds (12 shots: one painted still, 11 takes) came to **$4.49** the first time through,
**$11.55** with every test and two rounds of fixes. The whole 4:19 song is planned at **98 shots, 24 of them sung, about $38 plus retakes.**

## 1. What the models can and can't do here

| model | id | used for | price we measured |
|---|---|---|---|
| Nano Banana Pro | `gemini-3-pro-image` (generateContent) | reference sheets, sets, every new key frame | about $0.16 an image |
| Gemini 3.1 Flash Image | `gemini-3.1-flash-image` (generateContent) | edits: remove a thing, fix a number or a word | about $0.09 an image |
| Gemini Omni Flash | `gemini-omni-1.2-flash` (Interactions API, `/v1beta/interactions`) | image to video, 3–15 s, at 720p | about $0.07 a second ($0.21 for 3 s, $0.28 for 4 s, $0.42 for 6 s); 25–30 s a call |

- **Uploading video or audio to Omni is refused from the EU and the UK.** So nothing is restyled from footage, and Omni
  never hears the song: each shot goes in as **one painted key frame plus a prompt.** That one limit shapes the whole
  method, the lip sync included (§6).
- Omni takes images in order: one image is the first frame; **two are the first and the last frame** (not used yet;
  it is how a shot could be made to end where the next one starts).
- We ask every image call for 16:9; it returns one image. Every Omni call returns one video, with its own
  sound (which we throw away, except to time a sung line).
- Prices are estimates from each response's token counts (images: input $0.50/M, output up to $120/M; Omni: input
  $1.50/M, video output $12/M, about 5,792 tokens a second at 720p). Not yet compared with Google's bill.

## 2. The song

From the song's files (a mix, and when there is one the lead-vocal stem; Suno exports both, and the lyrics):

- **Words and their times**: Whisper on the lead-vocal stem, word timestamps on. It got nearly every word, but it
  mishears names and homophones and ends held words early, so the real lyrics are laid over Whisper's times, with a
  short corrections file for the words it heard wrong.
- **Beats, downbeats and sections**: from the mix (librosa: beat tracking; downbeats as the bass's loudest phase of
  four; sections by chroma + MFCC, clustered to about one per 20 s and snapped to downbeats, labelled low, mid or high
  by loudness).
- One file, `song.json`: `duration`, `tempo`, `beats`, `downbeats`, `sections` (`start`, `end`, `energy`, `label`),
  and `lines` (each line's `start`, `end` and `words`, each word `w`, `start`, `end`). Everything after this reads it.

## 3. The storyboard (free: decide everything before money is spent)

Two files, written by Claude from `song.json` and the lyrics, read with the creator before a single image is made.

**The shot list** (`shots.json`). One row per shot:

| field | what |
|---|---|
| `n`, `t0`, `t1` | the shot's number and its place in the song (seconds). Cuts land on downbeats; a story beat stays on its word. |
| `kind` | `still` (a painted frame with a slow push-in: free, and right for a fade from black), `motion`, or `lip` (a sung close-up, §6) |
| `camera` | a named camera position (`room.window`, `site.master`…); **few of them, reused** (§4) |
| `refs` | the reference sheets the shot needs, in the order the prompt names them |
| `key` | the key frame's brief, written as a director would: lens, angle, who, where, light, mood |
| `motion` | what moves in the take, and how the camera moves |
| `take` | the Omni take's length: the shortest that covers the shot (3–15 s); a sung line, 1–2 s longer than the line |
| `line`, `words` | for `lip`: the line's start in `song.json` and the exact words sung |

Rough shape for a ballad: a shot every 2–4 s, about one in four a sung close-up, the instrumental stretches on the
performance (the singer at her instrument), the verses on the story.

**The bible** (`bible.json`): the rules every prompt of a location carries, word for word.

- `layout`: the geography, said once and the same every time (what is where, which way things face, seen from where).
- the recurring things: what they look like, which way they point, **how many of them there may be in a frame.**
- `plan`: what is happening in each section ("from 0:16 to 0:32: ship 8 leaves; ship 9 waits; nothing in the sky").
- `style`: the painting style, named against the reference it comes from.

The rules that mattered were the **negative ones**: one ship on the rail, all of them pointing up the rail, nothing in
the sky. A model that is not told how many there are adds more.

## 4. Reference sheets

Painted once with Nano Banana Pro, checked, then attached to every key frame that needs them:

- **The character, once per outfit** (a stage gown; a crew jacket with shirt, tie and headset). Once the crew sheet
  was a reference, the headset sat right in every frame; check it anyway (the failure is a band floating above the hair).
- **The prop or vehicle**, front, side and rear, with its markings.
- **Each set or location as one master painting**, designed from a text brief and a style frame, *not* copied from a
  layout. The master is the location's geography: other shots of the place are painted with it as a reference, the
  windows of an interior are repainted to show exactly the master's view, and **the master itself, animated, is the
  wide shot** (twice, at two moments of the action), so the geography cannot drift.
- Make the master obey the bible by editing it, one change per call: turn the ships up the rail; remove the extra
  ship the edit added; make the waiting ship's engines dark.

## 5. Key frames, checked before any video money

Each key frame is one image call: the shot's brief, the bible's rules for its location, and the references.

**The prompt that worked** (Google's advice: name each image's role):

> Image 1 is the character (her hair, her outfit, the headset: how the band rests on her hair, where the microphone
> sits). Image 2 is the set, its view through the windows and the painterly style. Image 3 is the ship design. Paint a
> single cinematic frame, 16:9, in exactly the style of Image 2, in that room, with that woman. Shot: a
> three-quarter profile close-up, 50mm, from beside the window; *[what she does]*. *[What is seen through the window,
> in the bible's words.]* *[The light.]* She is composed and focused, dry-eyed, a calm professional. No text, no logos.

- New shots and anything with a person: the Pro model. Removals, a wrong number, a word on a board: an edit on the
  flash model ("Edit this image. Change only …; keep everything else exactly the same: *[list it]*").
- Text the picture must carry (a departures board) is spelt out line by line in the prompt; any other lettering is
  forbidden, and checked for.
- A shot that needs no geography (inside a cabin, a hand on a switch, close on a hull) is where the variety goes.

**Check every key frame at full size** (a failed key frame is repainted for cents; a failed take costs tens of cents):

- the composition the brief asked for; nothing important cropped;
- the character: the same face as the sheet, the hair, the right outfit for the scene; props worn right (a headset's
  band on the hair, the cups on the ears, the microphone at the mouth);
- hands: five fingers each, where they should be, no extra hands;
- the bible: how many of each thing, which way they face, where they are; nothing added (an edit added a ship, and
  once our own tower outside the tower's window);
- no made-up lettering, logos or watermarks; numbers right; no extra people or limbs;
- instruments: a painted keyboard gets its black keys wrong (evenly spaced, not in twos and threes): keep it small in
  frame;
- colour and style consistent with the references.

## 6. Takes, and the sung close-ups

Each take is one Omni call: `--generate`, the checked key frame as the only image, the take's length, and a prompt in
three parts.

1. **Keep** (the same in every prompt): "Animate this image. Use it as the first frame; keep this exact painterly
   style and composition, in a single continuous shot with no cuts. Everything keeps its shape and place: *[the
   faces, hands with five fingers, the headset on her head, the ships, the tower, the rail]*. No text, no subtitles."
2. **The motion**, slow and specific: what moves, what stays still ("ship 9 stays perfectly still at its platform"),
   and the camera ("the camera holds still", "pushes in slowly").
3. **The rules**: the bible's, and the ones a take broke before. Every launch prompt ends with "The launch is calm,
   controlled and routine: no explosion, no fireball, no debris, no sparks, no other ships, nothing in the sky."

**A sung close-up** (`kind: lip`). Omni can't hear the song, so it sings the line itself, and the take is retimed onto
the real vocal:

1. The prompt: "She sings softly into her headset microphone, starting at the very first moment, exactly this line
   once: "*[the line]*", with clear, accurate lip movements for every word, finishing before the end. She is composed
   and focused, dry-eyed: a calm professional, the feeling showing only in a slow breath and her steady gaze."
2. The take is **1–2 s longer than the line** (a 3 s line got a 5–6 s take): shorter, and Omni drops words.
3. Whisper, word timestamps on, on the take's own sound: when each word starts in the take.
4. Each of the song's words for that line is matched, in order, to the take's same word (words Whisper missed are
   skipped). Every output frame at song time *t* shows the take's frame from the matching moment of its singing,
   piecewise linear between word starts; after the line, the take runs on at real speed. The song's mix plays
   underneath. The mouth then opens on the real vocal's words.

**Check every take**, from a contact sheet at 4 frames a second and full-size frames at its start, middle and end:

- faces, hair and outfits stay the same; props stay on (the headset); hands keep five fingers;
- things keep their shape and number: nothing appears, melts or multiplies (a second searchlight beam appeared in one);
- the motion is the one asked for, slow enough to read; no cut inside the take; no flicker;
- a sung take: every word sung, in order, the mouth plainly moving; no tears unless asked for.

## 7. Cut to the song

Each take is trimmed to its shot's `t0`–`t1` (from its start; a sung take from its retimed version), the still shots
become slow push-ins, and the shots are joined in order at 30 fps with the song's mix as the only sound. Render the
picture first and put the mix under it as **one input**: several seeked inputs joined with concat and loudness
normalisation garbled the first 3 s once uploaded to YouTube. A draft of a stretch (the opening, a chorus) is made and
watched before the next stretch is painted; a side-by-side of two versions of a stretch shows what a fix changed.

## 8. What went wrong, and the fix that held

| what happened | why | the fix |
|---|---|---|
| Empty, straight-on shots | Key frames copied a bare layout render ("keep the composition exactly") | Design the sets as paintings from a brief; write each shot as a director would; the layout gives timing only |
| The place changed from shot to shot (ships pointing different ways, the tower moving), and the plan was lost (ships waiting, launching and flying at once) | Each shot was invented on its own | The bible in every prompt; one master painting per location; few camera positions, reused; the master itself animated |
| Tears in every sung take | "with quiet sorrow", "her eyes glisten" | "composed and focused, dry-eyed; the feeling only in a slow breath and her steady gaze" |
| A launch became an explosion (fireball, debris, missiles) | "a blinding blaze of engine fire" | "a calm, routine launch" and the no-explosion list, in every launch prompt from the start |
| Extra objects after an edit (a third ship; our own tower outside its own window) | Edits repaint more than they are asked to | One change per edit, "keep everything else exactly the same", and list what to keep; check for additions; remove with a flash edit |
| Made-up lettering on hulls | Image models fill surfaces with text | "No text except …"; remove it with an edit |
| "Glow from a launch" became flames on the subject | The model puts the fire where the light is | Put the source out of frame, and say "nothing on the ship is burning" |
| The wrong number painted on a ship | | A flash edit: "change the number from 9 to 8; change nothing else" ($0.09) |
| A prop worn wrong (a headset's band floating above the hair) | What to check for; once the outfit's sheet was a reference it did not happen | A reference sheet per outfit, with the prop on |
| Black keys evenly spaced | Image models don't know a keyboard | Not fixed: keep keyboards small in frame |
| Sung words dropped | Omni needs time either side of the line | A take 1–2 s longer than the line |

## 9. Proposed: the MCP tools that would carry it

As everywhere in Spark, each tool is a call to the engine's HTTP API, the engine does the work (a new
`engine/musicvideo.py`, standard library only, as the scripts are), and anything slow or paid returns a **job** for
`get_job`. A music video is a project of the Make studio, so its tools come and go with that studio.

**Money.** The creator sets the video's budget in Spark's window, or once when it is created; Claude cannot raise it.
Every paid call is written to the project's ledger before and after (estimate, then the response's own token
count), and a call that would pass the budget is refused with what has been spent and what it would cost. Every paid
tool returns its cost and the running total, so Claude can say what was spent.

**The checks are a gate.** `animate_shot` refuses a shot whose key frame has not been marked passed, and `cut_to_song`
uses only takes marked passed. What Claude looked at and why it passed or failed is kept with the shot.

| tool | what it does | paid? | wraps |
|---|---|---|---|
| `create_music_video` | A project from the song's files (mix, lead-vocal stem if any, lyrics), its budget, then analyses the song: words, beats, sections → `song.json`. Returns a job. | no | `analyse.py`; Whisper as `engine/whisper.py` already runs it |
| `get_music_video` | The project: `song.json`'s sections and lines, the storyboard, every shot's state (planned, key frame painted / passed / failed, take made / passed / failed, lip-synced), the spend, the budget, and the estimate for what is left. | no | new |
| `update_storyboard` | Writes the shot list and the bible (like `update_cut_list`: all or nothing). Refuses gaps or overlaps, a `lip` shot whose words are not that line's, a reference that does not exist, a take outside 3–15 s. Returns the estimated cost of the whole video. | no | `shots.json`, `bible.json` |
| `paint_reference` | A reference sheet (a character in an outfit, a prop, a set's master) from a brief and optional images, on the Pro model; or an edit of one. | yes, ~$0.16 / $0.09 | `gemini_restyle.py` |
| `paint_keyframe` | Shot *n*'s key frame: its brief, its location's bible, its references in order as Image 1, 2, 3. `edit`: change an existing key frame on the flash model, saying only what changes. Keeps every version. | yes, ~$0.16 / $0.09 | `gemini_restyle.py` (as `keyframes.sh` drove it) |
| `look_at_shot` | Claude's eyes: a key frame at full size, or a take as a contact sheet at 4 frames a second plus its first, middle and last frames. | no | the engine's contact sheet |
| `check_shot` | Marks shot *n*'s key frame or take passed or failed, with what was looked at and why. | no | new |
| `animate_shot` | Shot *n*'s take from its passed key frame: the keep sentence, its motion, its bible's rules; a `lip` shot gets the singing prompt and its longer take. | yes, ~$0.07/s | `gemini_remix.py --generate` (as `animate.sh` drove it) |
| `lipsync_shot` | A passed `lip` take: Whisper on its sound, its words mapped onto the song's line, the frames retimed, the mix underneath. | no | `lipwarp.py`; `engine/whisper.py` for the word times |
| `cut_to_song` | The draft (a stretch, `start`–`end`) or the whole video from the passed takes: trimmed, joined, the mix as one input. Then `show` it. | no | new (ffmpeg, as the engine's other renders) |

Also: `show` gains a music-video view (the storyboard as a strip of key frames and takes, each with its state, where
the creator can pass, fail or reorder shots); `export` copies the video and its key frames.

**What carrying it into Spark would take, beyond the tools:**

- `analyse.py` needs librosa (beats, sections), which Spark does not ship. (Its mouth-shape track, and CMUdict with
  it, belonged to the rendered singer and goes.) Either vendor it as the voices' numpy is
  vendored (heavy: numba, scipy), or find beats and sections with what Spark has, or let Claude place sections from
  the lyrics and the creator's marks. **To decide.**
- `lipwarp.py` uses numpy for one interpolation: it becomes a few lines of plain Python.
- The spike used OpenAI's Whisper (`medium.en`); Spark runs whisper.cpp. Not yet tried on singing, either on the stem
  or on a generated take.
- The key: the engine's own `gemini.py` lookup (the creator's key), never printed, never in a URL or a log.
- The region limit (§1) is the creator's: Spark should say plainly that video and audio are never uploaded, and why.

## 10. For the MCP's instructions, once the tools exist

> Music videos, when the creator asks for one from a song (the Make studio): create_music_video with the song's files
> and the budget the creator names (Claude never raises it), then get_job until the song is analysed. Write the
> storyboard with update_storyboard: a shot list on the song's sections and lines (a shot every 2–4 s, cuts on
> downbeats, a story beat on its word, about one shot in four a sung close-up) and a bible per location (where things
> are, which way they face, how many there may be, what happens in each section, the style); read both with the
> creator and say what the whole would cost before anything is painted. paint_reference: the character once per
> outfit, each prop, each location as one master painting. paint_keyframe per shot; look_at_shot at full size and
> check_shot every one (the face, hands with five fingers, the bible's rules, no added objects, no lettering);
> repaint or edit a failed one, never animate it. animate_shot only from a passed key frame; look_at_shot and
> check_shot every take. A sung close-up: lipsync_shot after its take passes. cut_to_song a stretch at a time, show
> it, and ask before painting the next. Say what was spent as you go. Prompts: a calm, routine action, never "sorrow"
> or "glisten" (it gives tears: "composed, dry-eyed"), and for anything that burns, "no explosion, no fireball, no
> debris".
