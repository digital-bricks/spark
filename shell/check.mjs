/**
 * `npm run check`: the shell's gate. The app is started for real (`--smoke`, hidden) on an empty work folder of its
 * own, and has to:
 *   1. start the engine and draw the first page, with the engine's port and token in the page, and reach the engine from the
 *      page's origin (app://spark, CORS) with them; the preload's pathForFile and chooseFolder there;
 *   2. open a route by its path (/projects), as a reload there would: the router works on app://;
 *   3. leave nothing behind when it quits: the engine's process gone, its _engine.json removed.
 * Then the no-GPL check (scripts/licences.mjs) over ui-dist and any packaged app, and one look (scripts/tokens.mjs
 * --check): the call, the webinar and the lesson room carry the window's design tokens as they stand.
 *
 * Then the packaged app, when there is one (npm run package), the same way but as the Finder starts it: an environment
 * with nothing in it but HOME and PATH=/usr/bin:/bin:/usr/sbin:/sbin (no Homebrew, no ~/.local/bin, no python3 newer
 * than Apple's 3.9, no ffmpeg at all). On top of 1–3 it has to:
 *   4. run the engine on its own Python, and give it its own ffmpeg and ffprobe (asked of that Python, in the engine's
 *      environment, so it is what the engine's `ffmpeg` is);
 *   5. have in that ffmpeg what the engine uses (the encoders, the filters, VideoToolbox, the containers), and render
 *      with it as the engine does: an MKV like OBS's, cut, cropped, the draft's burned-in time, loudness evened out, to
 *      an MP4 in h264_videotoolbox and AAC; and a contact sheet of two frames;
 *   6. draw a cover: the app's engine runs the app again as its renderer (`Spark --render`, render.cjs).
 *   7. have the lesson room's files (room/web, rrweb) where its engine looks for them, and build a tab's
 *      script from them: without them a lesson in a call is a blank frame and one started on its own is refused.
 *
 *   node check.mjs [<Spark executable>]   only that packaged app (dist/mac-arm64/Spark.app/Contents/MacOS/Spark)
 */
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const SMOKE = ['--smoke', '--route', '/projects', '--expect', 'No projects yet'];
const FINDER_PATH = '/usr/bin:/bin:/usr/sbin:/sbin';
let failed = 0;
let passed = 0;

function step(ok, what) {
  console.log(`${ok ? 'ok    ' : 'NOT OK'} ${what}`);
  if (ok) passed++;
  else failed++;
}

/** Steps 1–3 for one app; what the smoke run saw. */
function smoke(command, args, base) {
  const scratch = mkdtempSync(join(tmpdir(), 'spark-check-'));
  const work = join(scratch, 'work');
  const env = { ...base, SPARK_WORK: work, SPARK_USER_DATA: join(scratch, 'user-data') };
  delete env.ELECTRON_RUN_AS_NODE;
  const run = spawnSync(command, args, { env, encoding: 'utf8', timeout: 120000 });
  const said = (run.stdout || '').split('\n').filter((l) => l.startsWith('smoke: '));
  const seen = said.map((l) => l.slice(7)).find((l) => l.startsWith('{'));
  const result = seen ? JSON.parse(seen) : {};

  step(run.status === 0, `the app said ok and quit with 0 (${run.status ?? run.error?.message})`);
  step(result.firstPage === true, 'it drew its first page (Home, or Welcome on a first run)');
  step(/^http:\/\/127\.0\.0\.1:\d+$/.test(result.engineUrl || '') && result.status === 200, `the page reached the engine with its port and token (${result.engineUrl}, ${result.status})`);
  step(result.pathFor?.endsWith('index.html'), `the preload's pathForFile gave a picked file's path (${result.pathFor})`);
  step(result.chooser === 'function', `the preload offers the Settings page a folder picker (${result.chooser})`);
  step(result.found === true && result.at === '/projects', `the route /projects opened by its path (${result.at})`);
  step(!existsSync(join(work, '_engine.json')), 'the engine removed _engine.json when it stopped');
  let alive = false;
  try {
    process.kill(result.enginePid, 0);
    alive = true;
  } catch {}
  step(result.enginePid && !alive, `the engine's process (${result.enginePid}) is gone`);
  if (failed) {
    console.log(said.join('\n'));
    if (run.stderr) console.log(run.stderr.split('\n').filter((l) => !l.startsWith('[')).slice(-20).join('\n'));
  }
  rmSync(scratch, { recursive: true, force: true });
  return result;
}

/** What the engine asks of ffmpeg (engine/yt.py, cut.py, ingest.py, extras.py, 2026-10-24). Not libx264: GPL. */
const NEEDS = {
  encoders: ['h264_videotoolbox', 'aac', 'mjpeg', 'pcm_s16le', 'rawvideo'],
  decoders: ['h264', 'hevc', 'prores', 'aac', 'opus', 'mp3', 'pcm_s16le', 'pcm_f32le', 'png'], // png: covers.py
  filters: ['crop', 'scale', 'fps', 'format', 'trim', 'atrim', 'setpts', 'asetpts', 'setsar', 'concat', 'drawbox',
    'drawtext', 'freezedetect', 'loudnorm', 'aresample', 'highpass', 'lowpass', 'xstack',
    'overlay', 'fade', 'afade', 'gblur', 'split', 'color', 'atempo', // extras.py (the end screen, the teaser)
    'hstack', 'null'], // covers.py (the covers side by side)
  demuxers: ['matroska', 'mov', 'wav', 'flv', 'image2', 'png_pipe'],
  muxers: ['mp4', 'mov', 'matroska', 'wav', 's16le', 'rawvideo', 'image2pipe', 'null'],
  hwaccels: ['videotoolbox']
};

/** Step 5: the packaged ffmpeg, run as the engine runs it (from the Finder's PATH). */
function ffmpegWorks(bin) {
  const env = { PATH: FINDER_PATH, HOME: process.env.HOME };
  const ffmpeg = (args, encoding = 'utf8') => spawnSync(join(bin, 'ffmpeg'), ['-hide_banner', ...args], { env, encoding, timeout: 120000 });
  const missing = [];
  for (const [kind, names] of Object.entries(NEEDS)) {
    const list = ffmpeg([`-${kind}`]).stdout || '';
    const words = new Set(list.split('\n').flatMap((l) => l.trim().split(/\s+/).slice(0, 2)).flatMap((w) => w.split(',')));
    for (const name of names) if (!words.has(name)) missing.push(`${kind.slice(0, -1)} ${name}`);
  }
  step(!missing.length, `the app's ffmpeg has what the engine uses${missing.length ? ` (missing: ${missing.join(', ')})` : ` (${Object.values(NEEDS).flat().length} things)`}`);

  const scratch = mkdtempSync(join(tmpdir(), 'spark-ffmpeg-'));
  const mkv = join(scratch, 'recording.mkv');
  const mp4 = join(scratch, 'draft.mp4');
  const font = '/System/Library/Fonts/Supplemental/Arial.ttf'; // engine/yt.py FONT
  const record = ffmpeg(['-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=1280x720:rate=30:duration=4',
    '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=4', '-c:v', 'h264_videotoolbox', '-b:v', '4M',
    '-c:a', 'aac', mkv]);
  const graph = [
    '[0:v]trim=start_frame=0:end_frame=30,crop=640:720:0:0,scale=640:720,setsar=1,'
      + `drawtext=fontfile=${font}:text='%{pts\\:hms}':fontsize=28:fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=8:x=16:y=16,setpts=PTS-STARTPTS[v0]`,
    '[0:a]atrim=start_sample=0:end_sample=48000,asetpts=PTS-STARTPTS[a0]',
    '[0:v]trim=start_frame=60:end_frame=90,crop=640:720:640:0,scale=640:720,setsar=1,setpts=PTS-STARTPTS[v1]',
    '[0:a]atrim=start_sample=96000:end_sample=144000,asetpts=PTS-STARTPTS[a1]',
    '[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][joined]',
    '[joined]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[a]'
  ].join(';');
  const render = record.status === 0 && ffmpeg(['-y', '-loglevel', 'error', '-hwaccel', 'videotoolbox', '-i', mkv,
    '-filter_complex', graph, '-map', '[v]', '-map', '[a]', '-c:v', 'h264_videotoolbox', '-b:v', '3M',
    '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', mp4]);
  const probe = spawnSync(join(bin, 'ffprobe'), ['-v', 'error', '-show_entries', 'stream=codec_name:format=duration',
    '-of', 'json', mp4], { env, encoding: 'utf8' });
  let streams = '', duration = 0;
  try {
    const found = JSON.parse(probe.stdout);
    streams = found.streams.map((s) => s.codec_name).join('+');
    duration = Number(found.format.duration);
  } catch {}
  const said = (record.stderr || render?.stderr || probe.stderr || '').trim().split('\n').pop();
  step(streams === 'h264+aac' && Math.abs(duration - 2) < 0.1,
    `it rendered as the engine does: MKV in, cut, cropped, time burned in, loudnorm, MP4 out (${streams || said}, ${duration.toFixed(2)} s)`);
  const sheet = render?.status === 0 && ffmpeg(['-loglevel', 'error', '-ss', '0.5', '-i', mp4, '-ss', '1.5', '-i', mp4,
    '-filter_complex', `[0:v]trim=end_frame=1,scale=320:-2,drawtext=fontfile=${font}:text='0\\:00.5':fontsize=20:fontcolor=white[f0];`
      + '[1:v]trim=end_frame=1,scale=320:-2[f1];[f0][f1]xstack=inputs=2:layout=0_0|320_0:fill=black[sheet]',
    '-map', '[sheet]', '-frames:v', '1', '-c:v', 'mjpeg', '-q:v', '4', '-f', 'image2pipe', '-'], 'buffer');
  const jpeg = sheet?.status === 0 && sheet.stdout[0] === 0xff && sheet.stdout[1] === 0xd8 ? sheet.stdout : null;
  step(jpeg, `and a contact sheet (xstack, mjpeg): ${jpeg ? `a ${jpeg.length}-byte JPEG` : String(sheet?.stderr || '').trim().split('\n').pop()}`);
  rmSync(scratch, { recursive: true, force: true });
}

/** The covers as the app makes them: the app's engine, on the app's Python and ffmpeg, draws one through the
 *  app run again as a renderer (render.cjs), with the fonts and templates inside the app. */
function coverWorks(executable, resources, env) {
  const scratch = mkdtempSync(join(tmpdir(), 'spark-cover-'));
  const d = join(scratch, 'work', 'demo');
  mkdirSync(d, { recursive: true });
  const video = join(d, 'rec.mp4');
  spawnSync(join(resources, 'bin', 'ffmpeg'), ['-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=640x180:rate=30:duration=4',
    '-c:v', 'h264_videotoolbox', '-b:v', '2M', video], { env });
  writeFileSync(join(d, '01-signals.json'), JSON.stringify({ video, duration: 4, until: 0, fps: 30, sample_rate: 48000,
    video_start: 0, audio_start: 0, width: 640, height: 180, layout: { screen: [0, 0, 320, 180], camera: [320, 0, 320, 180] } }));
  writeFileSync(join(d, 'cover.json'), JSON.stringify({ pill: 'Spark', screen: { t: 1 }, bottom: 'A *demo*' }));
  const run = spawnSync(join(resources, 'python', 'bin', 'python3'), ['-m', 'engine', 'cover', 'demo'], {
    cwd: resources, encoding: 'utf8', timeout: 120000,
    env: { ...env, PATH: `${join(resources, 'bin')}:${env.PATH}`, SPARK_WORK: join(scratch, 'work'),
      SPARK_RENDERER: JSON.stringify([executable, '--render']), PYTHONDONTWRITEBYTECODE: '1', PYTHONNOUSERSITE: '1' }
  });
  const png = join(d, 'cover-1.png');
  let size = '';
  if (existsSync(png)) {
    const head = readFileSync(png).subarray(16, 24);
    size = `${head.readUInt32BE(0)}×${head.readUInt32BE(4)}`;
  }
  step(size === '1280×720', `its engine drew a cover with the app as the renderer (${size || (run.stderr || run.stdout || run.error?.message || '').trim().split('\n').pop()})`);
  rmSync(scratch, { recursive: true, force: true });
}

/** Step 7: the lesson room's files, asked of the app's own engine where it looks for them. */
const ROOM_FILES = ['trainer.html', 'trainer.js', 'common.js', 'ink.js', 'room.css', 'shim.js', 'replay.html', 'replay.js'];
// a two-page PDF, made here (offsets and all): a PDF tab's pages are drawn by macOS's PDFKit through the app's
// engine/pdfpages.js
function twoPagePdf() {
  const objs = ['<< /Type /Catalog /Pages 2 0 R >>', '<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 2 >>'];
  for (let i = 0; i < 2; i++) {
    const stream = `BT /F1 48 Tf 72 700 Td (Page ${i + 1}) Tj ET`;
    objs.push(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents ${4 + 2 * i} 0 R /Resources << /Font << /F1 7 0 R >> >> >>`, `<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`);
  }
  objs.push('<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>');
  let out = '%PDF-1.4\n';
  const at = objs.map((o, i) => { const n = out.length; out += `${i + 1} 0 obj\n${o}\nendobj\n`; return n; });
  const xref = out.length;
  out += `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n${at.map((o) => `${String(o).padStart(10, '0')} 00000 n \n`).join('')}trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(out, 'latin1');
}
function roomWorks(resources, env) {
  const pdf = join(mkdtempSync(join(tmpdir(), 'spark-check-pdf-')), 'two.pdf');
  writeFileSync(pdf, twoPagePdf());
  const code = 'import json; from pathlib import Path; from engine import rooms; '
    + `print(json.dumps({"dir": str(rooms.ROOM_DIR), "missing": [f for f in ${JSON.stringify(ROOM_FILES)} if not (rooms.WEB / f).is_file()]`
    + ' + [f for f in ("rrweb.umd.min.cjs", "style.min.css") if not (rooms.RRWEB / f).is_file()], "shim": len(rooms.shim_bundle()),'
    + ` "pdf": len(rooms.pdf_pages(Path(${JSON.stringify(pdf)}).read_bytes()))}))`;
  const run = spawnSync(join(resources, 'python', 'bin', 'python3'), ['-c', code], {
    cwd: resources, encoding: 'utf8', timeout: 60000, env: { ...env, PYTHONDONTWRITEBYTECODE: '1', PYTHONNOUSERSITE: '1' }
  });
  let seen = {};
  try {
    seen = JSON.parse(run.stdout);
  } catch {}
  step(seen.dir === resources + 'room' && seen.missing?.length === 0 && seen.shim > 100000,
    `its engine has the lesson room's pages and rrweb (${seen.dir ? `${seen.dir}, missing: ${seen.missing.join(', ') || 'none'}, a tab's script ${seen.shim} bytes` : (run.stderr || run.error?.message || '').trim().split('\n').pop()})`);
  step(seen.pdf === 2, `its engine draws a PDF tab's pages (${seen.pdf ?? 'no answer'} of 2)`);
  rmSync(dirname(pdf), { recursive: true, force: true });
}

/** Steps 1–7 for the packaged app, from the Finder's environment. */
function packaged(executable) {
  const resources = join(dirname(dirname(executable)), 'Resources') + sep;
  console.log(`\nthe packaged app, from the Finder's PATH (${FINDER_PATH}): ${executable}`);
  const env = { HOME: process.env.HOME, PATH: FINDER_PATH, TMPDIR: process.env.TMPDIR || '/tmp', USER: process.env.USER };
  const result = smoke(executable, SMOKE, env);
  const tools = result.tools || {};
  step(tools.python?.startsWith(resources + 'python' + sep), `the engine ran on the app's Python (${tools.python} ${tools.version || tools.error || ''})`);
  step(tools.ffmpeg === resources + 'bin/ffmpeg' && tools.ffprobe === resources + 'bin/ffprobe', `its ffmpeg and ffprobe are the app's (${tools.ffmpeg}, ${tools.ffprobe})`);
  ffmpegWorks(join(resources, 'bin'));
  coverWorks(executable, resources, env);
  roomWorks(resources, env);
  // The local transcriber: the model is downloaded on first use, so here only that the app's own one is found
  // and starts (a whisper-cli built with -mcpu=native on a newer Mac would die here with an illegal instruction).
  const whisperCli = spawnSync(resources + 'bin/whisper-cli', ['--help'], { encoding: 'utf8', env });
  step(tools['whisper-cli'] === resources + 'bin/whisper-cli' && whisperCli.status === 0,
    `its whisper-cli is the app's and starts (${tools['whisper-cli']}, ${whisperCli.status ?? whisperCli.error?.message})`);
  // Last: nothing the run did wrote into the app (a .pyc beside the engine or the standard library would), which would
  // break its signature, and macOS would refuse a signed app the next time it starts.
  const app = dirname(dirname(dirname(executable)));
  const sealed = spawnSync('codesign', ['--verify', '--deep', '--strict', app], { encoding: 'utf8' });
  step(sealed.status === 0, `its signature still holds after the runs (${sealed.status === 0 ? 'codesign --verify --deep --strict' : sealed.stderr.trim().split('\n').slice(-2).join(' ')})`);
}

const only = process.argv[2] && resolve(process.argv[2]);
if (!only) {
  console.log('this folder\'s app (npm start)');
  smoke(createRequire(import.meta.url)('electron'), [here, ...SMOKE], process.env);
  const licences = spawnSync(process.execPath, [join(here, 'scripts', 'licences.mjs')], { encoding: 'utf8' });
  step(licences.status === 0, (licences.stdout || licences.stderr).trim());
  const tokens = spawnSync(process.execPath, [join(here, 'scripts', 'tokens.mjs'), '--check'], { encoding: 'utf8' });
  step(tokens.status === 0, (tokens.stdout || tokens.stderr).trim().split('\n').pop());
}
const app = only || join(here, 'dist', `mac-${process.arch}`, 'Spark.app', 'Contents', 'MacOS', 'Spark');
if (process.platform === 'darwin' && existsSync(app)) packaged(app);
else if (!only) console.log(`\n(no packaged app at ${app}: npm run package, then this checks it too)`);
else step(false, `there is no ${app}`);

console.log(failed ? `\n${failed} step(s) failed, ${passed} ok` : `\nall ${passed} steps ok`);
process.exit(failed ? 1 : 0);
