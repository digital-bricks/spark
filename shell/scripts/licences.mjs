/**
 * The no-GPL check: nothing GPL ships in the app besides the app itself. Spark's own code is
 * GPL-3.0-or-later since 2026-12-10 (its package.json says so, and that one file is allowed to); everything it
 * carries stays as before: NodeGX's MIT runtime, an LGPL ffmpeg, no NodeGX tool, nothing else GPL.
 * Run after a package (`npm run package` / `dist` do); exits 1 and names what it found.
 *
 * What it reads:
 *   - ui-dist/, the deployed window: exactly the files the deploy says it wrote (.nodegx-deploy.json, state complete),
 *     NODEGX-LICENSE.txt among them saying the runtime is MIT, and no other file naming the GPL;
 *   - each packaged app under dist/ (app.asar or app/, and the engine in its resources): no package of NodeGX's tools
 *     (@nodegx/*, noodl-preview, noodl-mcp), no package.json whose licence is GPL, nothing naming the GPL outside
 *     ui-dist's NODEGX-LICENSE.txt. Electron's own files are not read: they are Chromium's, not ours.
 *   - what the app carries besides (scripts/vendor.mjs), which is not ours and is read for what it is:
 *     bin/ holds ffmpeg and ffprobe and nothing unknown (whisper-cli, MIT, is known); every ffmpeg library and program
 *     was configured without --enable-gpl or --enable-nonfree (the configuration is in each of them as text, so this
 *     reads a Windows build too), and the programs, run, say "configuration:" without them and that their licence is the
 *     Lesser GPL; on the Mac nothing in bin/, lib/ or the Python links anything but macOS's own and the app's lib/;
 *     the Python has no _dbm or _gdbm (GNU gdbm, GPL-3) and its readline is editline (BSD), not GNU readline;
 *     licences/ has the LGPL's text and where the source is; bin/spark-rec is Spark's own; pylib/ has no
 *     OpenBLAS (numpy/.dylibs: libgfortran, GPL-3 with the GCC exception) and links nothing but macOS's own.
 *
 *   node scripts/licences.mjs [<app folder or .app>...]   (default: every unpacked app under dist/)
 */
import { spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const shell = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const GPL = /\bGPL\b|GNU (Affero |Lesser )?General Public License/i;
// The engine's own Python talks about ffmpeg's licence (extras.py, 2026-10-24: "eq and boxblur need a GPL ffmpeg"), so
// there the word alone is not enough: a GPL file brought in says so in a notice or an SPDX line.
const GPL_NOTICE = /GNU (Affero |Lesser )?General Public License|SPDX-License-Identifier:[^\n]*\b(A|L)?GPL/i;
const TOOLS = /(^|[\\/])(@nodegx[\\/]|noodl-preview|noodl-mcp|nodegx-export|project-contract)/;
const problems = [];

// What the app carries besides (vendor/, read in carried()), by name: anything new has to be added here, with its
// licence, before it can ship.
const FFMPEG_PROGRAMS = /^(ffmpeg|ffprobe)(\.exe)?$/;
const FFMPEG_LIBRARIES = /^(lib)?(avcodec|avdevice|avfilter|avformat|avutil|swresample|swscale)[-.\d]*\.(dylib|dll|so[.\d]*)$/;
const WHISPER = /^(whisper-cli(\.exe)?|(lib)?(whisper|ggml[-\w]*)[-.\d]*\.(dylib|dll|so[.\d]*|metal))$/; // whisper.cpp, MIT
const OURS = /^spark-rec$/; // the meetings' recorder, Spark's own (shell/rec)
const NOT_LGPL = /--enable-(gpl|nonfree)\b/;

function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p, out);
    else out.push(p);
  }
  return out;
}

/** One file, by its path in the app and its content. */
function look(where, file, read) {
  if (TOOLS.test(file)) problems.push(`${where}: ${file} is a NodeGX tool (GPL)`);
  const notice = file.endsWith(`ui-dist${sep}NODEGX-LICENSE.txt`) || file.endsWith('ui-dist/NODEGX-LICENSE.txt');
  if (!/\.(js|cjs|mjs|json|txt|md|html|css|py)$/.test(file) || notice) return;
  const text = read();
  if (file.endsWith('package.json')) {
    try {
      const licence = JSON.parse(text).license;
      if (licence && GPL.test(String(licence)) && file !== 'package.json') problems.push(`${where}: ${file} is ${licence}`); // the app's own: GPL-3.0-or-later
    } catch {}
  } else if ((file.endsWith('.py') ? GPL_NOTICE : GPL).test(text)) {
    problems.push(`${where}: ${file} ${file.endsWith('.py') ? 'carries a GPL notice' : 'names the GPL'}`);
  }
}

// 1. The deployed window.
const ui = join(shell, 'ui-dist');
const manifestFile = join(ui, '.nodegx-deploy.json');
if (!existsSync(manifestFile)) {
  problems.push('ui-dist: no .nodegx-deploy.json (npm run ui)');
} else {
  const manifest = JSON.parse(readFileSync(manifestFile, 'utf8'));
  if (manifest.state !== 'complete') problems.push(`ui-dist: the deploy is ${manifest.state}, not complete`);
  const listed = new Set(manifest.entries);
  const there = walk(ui).map((p) => relative(ui, p).split(sep).join('/')).filter((p) => p !== '.nodegx-deploy.json');
  for (const p of there) if (!listed.has(p)) problems.push(`ui-dist: ${p} is not one of the deploy's files`);
  const notice = join(ui, 'NODEGX-LICENSE.txt');
  if (!existsSync(notice) || !readFileSync(notice, 'utf8').includes('MIT License')) problems.push('ui-dist: NODEGX-LICENSE.txt is missing or does not say MIT');
  for (const p of there) look('ui-dist', join('ui-dist', p), () => readFileSync(join(ui, p), 'utf8'));
}

// 2. The packaged apps.
function resourcesOf(app) {
  if (app.endsWith('.app')) return join(app, 'Contents', 'Resources');
  return join(app, 'resources');
}
let apps = process.argv.slice(2).map((a) => resolve(a));
if (!apps.length && existsSync(join(shell, 'dist'))) {
  for (const d of readdirSync(join(shell, 'dist'))) {
    const p = join(shell, 'dist', d);
    if (!statSync(p).isDirectory()) continue;
    if (d.endsWith('-unpacked')) apps.push(p);
    else for (const a of readdirSync(p)) if (a.endsWith('.app')) apps.push(join(p, a));
  }
}
const asar = createRequire(import.meta.url)('@electron/asar');
for (const app of apps) {
  const res = resourcesOf(app);
  const where = relative(shell, app);
  const packed = join(res, 'app.asar');
  if (existsSync(packed)) {
    for (const f of asar.listPackage(packed, { isPack: false })) {
      const file = f.replace(/^[\\/]/, '');
      let isFile = false;
      try {
        isFile = !asar.statFile(packed, file).files;
      } catch {}
      if (isFile) look(where, file, () => asar.extractFile(packed, file).toString('utf8'));
    }
  } else if (existsSync(join(res, 'app'))) {
    for (const p of walk(join(res, 'app'))) look(where, relative(join(res, 'app'), p), () => readFileSync(p, 'utf8'));
  } else {
    problems.push(`${where}: no app.asar or app/ in ${res}`);
  }
  if (!existsSync(join(res, 'engine', '__main__.py'))) problems.push(`${where}: the engine is not in its resources`);
  else for (const p of walk(join(res, 'engine'))) look(where, relative(res, p), () => readFileSync(p, 'utf8'));
  carried(where, res);
}

// 3. What the app carries besides (vendor/).
function machO(file) {
  return spawnSync('otool', ['-L', file], { encoding: 'utf8' }).stdout.split('\n').slice(1).map((l) => l.trim().split(' (')[0]).filter(Boolean);
}

function carried(where, res) {
  const bin = join(res, 'bin');
  const lib = join(res, 'lib');
  const python = join(res, 'python');
  const mac = process.platform === 'darwin' && where.endsWith('.app');
  if (!existsSync(bin) || !existsSync(python)) return problems.push(`${where}: no bin/ or python/ in its resources (scripts/vendor.mjs)`);
  const programs = readdirSync(bin).filter((n) => n !== '.DS_Store');
  for (const name of ['ffmpeg', 'ffprobe']) if (!programs.some((n) => n.replace(/\.exe$/, '') === name)) problems.push(`${where}: bin/${name} is missing`);
  const files = [...programs.map((n) => join(bin, n)), ...(existsSync(lib) ? readdirSync(lib).map((n) => join(lib, n)) : [])];
  for (const file of files) {
    const name = file.slice(file.lastIndexOf(sep) + 1);
    const ffmpeg = FFMPEG_PROGRAMS.test(name) || FFMPEG_LIBRARIES.test(name);
    if (!ffmpeg && !WHISPER.test(name) && !OURS.test(name)) problems.push(`${where}: ${relative(res, file)} is not something the app is known to carry`);
    if (ffmpeg) {
      const text = readFileSync(file).toString('latin1');
      const found = text.match(NOT_LGPL);
      if (found) problems.push(`${where}: ${relative(res, file)} was configured with ${found[0]}`);
      if (!text.includes('--disable-gpl')) problems.push(`${where}: ${relative(res, file)} has no --disable-gpl in the configuration it carries`);
    }
    if (mac) for (const dep of machO(file)) {
      if (!/^(@rpath\/|\/usr\/lib\/|\/System\/Library\/)/.test(dep)) problems.push(`${where}: ${relative(res, file)} links ${dep}`);
    }
  }
  const host = (process.platform === 'darwin') === where.endsWith('.app'); // the programs run here
  if (host) for (const name of programs.filter((n) => FFMPEG_PROGRAMS.test(n))) {
    const version = spawnSync(join(bin, name), ['-hide_banner', '-version'], { encoding: 'utf8', env: { PATH: '/usr/bin:/bin' } });
    const configuration = (version.stdout || '').split('\n').find((l) => l.startsWith('configuration:'));
    if (!configuration) problems.push(`${where}: bin/${name} -version did not run (${version.status ?? version.error?.message})`);
    else if (NOT_LGPL.test(configuration)) problems.push(`${where}: bin/${name} says ${configuration.match(NOT_LGPL)[0]}`);
    const licence = spawnSync(join(bin, name), ['-hide_banner', '-L'], { encoding: 'utf8', env: { PATH: '/usr/bin:/bin' } }).stdout || '';
    if (!licence.includes('GNU Lesser General Public')) problems.push(`${where}: bin/${name} -L does not say the Lesser GPL`);
  }
  // The Python: python-build-standalone builds _dbm on GNU gdbm (GPL-3); vendor.mjs takes it out.
  const stdlib = existsSync(join(python, 'lib')) ? readdirSync(join(python, 'lib')).find((n) => /^python3\.\d+$/.test(n)) : null;
  const dynload = stdlib ? join(python, 'lib', stdlib, 'lib-dynload') : join(python, 'DLLs');
  if (existsSync(dynload)) for (const name of readdirSync(dynload)) {
    if (/^_(g?dbm)\b/.test(name)) problems.push(`${where}: python carries ${name} (GNU gdbm, GPL-3)`);
  }
  if (host && mac) {
    const exe = join(python, 'bin', 'python3');
    const said = spawnSync(exe, ['-I', '-B', '-c', 'import readline; print(readline.backend)'], { encoding: 'utf8', env: { PATH: '/usr/bin:/bin' } });
    if (said.stdout.trim() !== 'editline') problems.push(`${where}: python's readline is ${said.stdout.trim() || said.stderr.trim().split('\n').pop()}, not editline`);
    for (const file of [exe, ...walk(python).filter((p) => /\.(so|dylib)$/.test(p))]) {
      for (const dep of machO(file)) if (!/^(@rpath\/|@loader_path\/|\/usr\/lib\/|\/System\/Library\/)/.test(dep) && !dep.endsWith(':')) problems.push(`${where}: ${relative(res, file)} links ${dep}`);
    }
  }
  // pylib/, the meeting voices' numpy and sherpa-onnx: numpy's macOS 14 wheel, on Accelerate. Its other wheels
  // carry OpenBLAS in numpy/.dylibs, with libgfortran inside (GPL-3 with the GCC runtime exception), which R2 keeps out.
  // numpy's LICENSE.txt describes those bundled libraries whichever wheel it comes in, so the text is not read: the
  // libraries are, for what is actually there.
  const pylib = join(res, 'pylib');
  if (existsSync(pylib)) {
    if (existsSync(join(pylib, 'numpy', '.dylibs'))) problems.push(`${where}: pylib/numpy/.dylibs is there (OpenBLAS and libgfortran): use numpy's macosx_14_0 wheel`);
    if (mac) for (const file of walk(pylib).filter((p) => /\.(so|dylib)$/.test(p))) {
      for (const dep of machO(file)) if (!/^(@rpath\/|@loader_path\/|\/usr\/lib\/|\/System\/Library\/)/.test(dep) && !dep.endsWith(':')) problems.push(`${where}: ${relative(res, file)} links ${dep}`);
    }
  }
  const notices = join(res, 'licences');
  if (!existsSync(join(notices, 'README.txt')) || !existsSync(join(notices, 'ffmpeg-COPYING.LGPLv2.1.txt'))) {
    problems.push(`${where}: licences/ has no README.txt or ffmpeg-COPYING.LGPLv2.1.txt (the LGPL's text and where the source is)`);
  }
}

if (problems.length) {
  console.error(`licences: ${problems.length} problem(s)\n  ${problems.join('\n  ')}`);
  process.exit(1);
}
console.log(`licences: no GPL in ui-dist${apps.length ? ` or ${apps.map((a) => relative(shell, a)).join(', ')}` : ' (no packaged app to read: npm run package)'}`);
