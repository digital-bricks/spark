/**
 * `npm run vendor`: what the packaged app carries so it needs nothing on the creator's computer: a
 * Python to run the engine with, and ffmpeg and ffprobe. `npm run package` / `dist` run it first; electron-builder copies
 * what it made (`vendor/<os>-<arch>/`) into the app's resources (package.json, mac.extraResources):
 *
 *   python/      python-build-standalone's install_only build, pruned (below); the engine is standard library only
 *   bin/         ffmpeg, ffprobe, whisper-cli (whisper.cpp, MIT, static); main.cjs puts this folder first on
 *                the engine's PATH
 *   lib/         ffmpeg's libraries (libavcodec…), which bin/ finds through @executable_path/../lib
 *   licences/    the notices and the source of what is in bin/ and lib/ (LGPL, so the source is offered)
 *   bin/spark-rec  the meetings' recorder, built from shell/rec/
 *   pylib/       numpy and sherpa-onnx, for telling a meeting's voices apart (engine/voices.py)
 *
 * Downloads are kept in vendor/downloads/ and checked against the sha256 pinned below; builds are made in vendor/build/.
 * vendor/ is not in git. A part is made again only when its pin changes or its files are missing (vendor/<os>-<arch>/
 * VERSIONS.json says what is there).
 *
 * ffmpeg is BUILT, not downloaded: on 2026-10-24 every ready-made Mac build was GPL (R2 rules GPL out of the app):
 * evermeet.cx 9.0.2 links x264, x265 and xvid; ffmpeg.martin-riedl.de 9.0.2 (arm64) says `--enable-gpl` in its
 * configuration; osxexperts.net 8.0 (the one in ~/.local/bin) says `--enable-gpl --enable-libx264 --enable-libx265`.
 * So it is FFmpeg's own release tarball (signed; the signature was checked on 2026-10-24, the sha256 below is that
 * file's), configured with `--disable-gpl --disable-nonfree` and only macOS's own frameworks and libraries, plus
 * FreeType (FTL) and HarfBuzz (MIT), which drawtext needs (the draft's burned-in source time, the contact sheet's
 * labels, the on-screen texts). Shared libraries rather than one static binary each: ffmpeg and ffprobe share them
 * (about half the size), and the LGPL's "replace the library" is then literally a file.
 *
 * Needs: Xcode's command line tools, and pkg-config (ffmpeg's configure finds FreeType and HarfBuzz with it; it is
 * pointed at the build's own folder only, so nothing of Homebrew's gets in). About five minutes on an M-series Mac.
 *
 *   node scripts/vendor.mjs [--force]     --force: make everything again, the downloads aside
 */
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { cpSync, createReadStream, existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, writeFileSync, copyFileSync, chmodSync } from 'node:fs';
import { cpus } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

export const PINS = {
  // python-build-standalone 20261021 (astral-sh), CPython 3.14.9: the sha256 is the release's SHA256SUMS line.
  python: {
    version: '3.14.9+20261021',
    url: 'https://github.com/astral-sh/python-build-standalone/releases/download/20261021/cpython-3.14.9%2B20261021-aarch64-apple-darwin-install_only.tar.gz',
    file: 'cpython-3.14.9+20261021-aarch64-apple-darwin-install_only.tar.gz',
    sha256: '226d696642a8a53d03b4d5b255b1c319b1575a6d44bd723a953c9f507755e36a'
  },
  // FFmpeg 8.1.3, the last of the 8.x line (dev machines run 8.0; 9.0 is new). Signed with the FFmpeg release key
  // (FCF986EA15E6E293A5644F10B4322F04D67658D8), checked 2026-10-24.
  ffmpeg: {
    version: '8.1.3',
    url: 'https://ffmpeg.org/releases/ffmpeg-8.1.3.tar.xz',
    file: 'ffmpeg-8.1.3.tar.xz',
    sha256: '7138d28c96d9d3e3af4ee3d8cad72741f8ffb40da90c1112235dea3ecd3178a3'
  },
  // FreeType 2.14.3, signed by Werner Lemberg (E30674707856409FF1948010BE6C3AAC63AD8E3F), checked 2026-10-24.
  freetype: {
    version: '2.14.3',
    url: 'https://download.savannah.gnu.org/releases/freetype/freetype-2.14.3.tar.xz',
    file: 'freetype-2.14.3.tar.xz',
    sha256: '36bc4f1cc413335368ee656c42afca65c5a3987e8768cc28cf11ba775e785a5f'
  },
  // HarfBuzz 15.0.0: the sha256 is the digest GitHub gives for the release's asset.
  harfbuzz: {
    version: '15.0.0',
    url: 'https://github.com/harfbuzz/harfbuzz/releases/download/15.0.0/harfbuzz-15.0.0.tar.xz',
    file: 'harfbuzz-15.0.0.tar.xz',
    sha256: '968536e9abd782f07f7954044c0c4020199fcdd39b41d221ec42d2a3be4a44df'
  },
  // whisper.cpp 1.9.5 (MIT; ggml-org, 2026-10-06), the engine's local transcriber. The sha256 is of GitHub's
  // archive of the tag, taken 2026-10-25: GitHub has kept these stable since 2023, but if it ever changes, check the tag.
  whisper: {
    version: '1.9.5',
    url: 'https://github.com/ggml-org/whisper.cpp/archive/refs/tags/v1.9.5.tar.gz',
    file: 'whisper.cpp-1.9.5.tar.gz',
    sha256: 'ff1a9053feb509ff9d7729703355541ae9690073a6b1c40eb692c962e0dc1720'
  }
};

/** The meeting voices' Python libraries (engine/voices.py), as PyPI's wheels for CPython 3.14 on arm64 Macs; the
 *  sha256 is PyPI's digest, taken 2026-11-17. numpy's macosx_14_0 wheel, on Apple's Accelerate: its macosx_11_0 one
 *  carries OpenBLAS with libgfortran inside (GPL-3 with the GCC runtime exception), which R2 keeps out (licences.mjs
 *  checks). So on macOS 12 and 13 numpy does not load and every track is one voice (voices.available says why); the
 *  recorder needs 14.2 anyway. sherpa-onnx (Apache-2.0) brings ONNX Runtime (MIT) in
 *  sherpa_onnx_core. The voiceprint model itself (wespeaker, VoxCeleb) is not carried: it is downloaded on first use,
 *  pinned in voices.MODEL, and its licence for a product sold is still to check. */
export const WHEELS = [
  { name: 'numpy', version: '2.5.5', file: 'numpy-2.5.5-cp314-cp314-macosx_14_0_arm64.whl',
    url: 'https://files.pythonhosted.org/packages/4c/e1/016c3d9c9c6e5a457d615cfbcf6bcd01a4cabde82c639776be23365186c1/numpy-2.5.5-cp314-cp314-macosx_14_0_arm64.whl',
    sha256: '229743571f901a082f031f511dc4f926b4b4a714075d98b1ff2af62d836365ac' },
  { name: 'sherpa-onnx', version: '2.0.1', file: 'sherpa_onnx-2.0.1-cp314-cp314-macosx_11_0_arm64.whl',
    url: 'https://files.pythonhosted.org/packages/29/e8/fbaffc8f1965e68812137c9ddade41ee9951c1547d21b3084b42d46da822/sherpa_onnx-2.0.1-cp314-cp314-macosx_11_0_arm64.whl',
    sha256: '26ba1d3e9ddd43853fb021999fe83648358fc6d61cd48f8150beb8c3bbc0ed10' },
  { name: 'sherpa-onnx-core', version: '2.0.1', file: 'sherpa_onnx_core-2.0.1-py3-none-macosx_11_0_arm64.whl',
    url: 'https://files.pythonhosted.org/packages/ec/81/5d7f89b4c3dc64e9100590609d5c168448fc379d89a08c6498aad46b6feb/sherpa_onnx_core-2.0.1-py3-none-macosx_11_0_arm64.whl',
    sha256: '82ab505a835e616f568ba6804555969e1b5699341d2b18eb27f0083b068b61ff' }
];

/** spark-rec (shell/rec/main.swift) is built for this macOS and later: the Core Audio process tap is 14.2's. On an
 *  older Mac it does not start, and the engine says so; importing a file still works. */
export const REC_MACOS_MIN = '14.2';

/** What whisper.cpp is built with: one static whisper-cli, Metal's shaders inside it, and no -mcpu=native (a build on an
 *  M4 must run on an M1). */
export const WHISPER_CMAKE = [
  '-DCMAKE_BUILD_TYPE=Release', '-DBUILD_SHARED_LIBS=OFF', '-DGGML_METAL=ON', '-DGGML_METAL_EMBED_LIBRARY=ON',
  '-DGGML_NATIVE=OFF', '-DWHISPER_BUILD_TESTS=OFF', '-DWHISPER_BUILD_SERVER=OFF', '-DWHISPER_SDL2=OFF', '-DWHISPER_CURL=OFF'
];

/** What ffmpeg is configured with, after the prefix and the paths. The licence is in the first line; licences.mjs
 *  reads the result back from the built binaries' `-version`. */
export const FFMPEG_CONFIGURE = [
  '--disable-gpl', '--disable-nonfree', '--disable-version3', // LGPL 2.1 or later
  '--disable-autodetect', // nothing found by chance (Homebrew's libraries); what is used is named:
  '--enable-videotoolbox', '--enable-audiotoolbox', // h264_videotoolbox, -hwaccel videotoolbox
  '--enable-zlib', '--enable-bzlib', // macOS's own (/usr/lib); not iconv, which is libiconv there and only converts subtitles
  '--enable-libfreetype', '--enable-libharfbuzz', // drawtext
  '--enable-shared', '--disable-static', '--install-name-dir=@rpath',
  '--disable-network', '--disable-ffplay', '--disable-doc', '--disable-debug',
  '--disable-indevs', '--enable-indev=lavfi', '--disable-outdevs' // lavfi: test pictures and silence, nothing captured
];

const MACOS_MIN = '12.0'; // Electron 43's own minimum
const shell = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const vendor = join(shell, 'vendor');
const downloads = join(vendor, 'downloads');
const build = join(vendor, 'build');
const prefix = join(build, 'prefix');
const target = `${process.platform === 'darwin' ? 'mac' : process.platform === 'win32' ? 'win' : process.platform}-${process.arch}`;
const out = join(vendor, target);
const force = process.argv.includes('--force');
const jobs = String(cpus().length);

function sh(command, args, options = {}) {
  const run = spawnSync(command, args, { stdio: 'inherit', ...options });
  if (run.status !== 0) {
    console.error(`vendor: ${command} ${args.join(' ')} failed (${run.status ?? run.error?.message})`);
    process.exit(1);
  }
}

function sha256(file) {
  return new Promise((ok, fail) => {
    const hash = createHash('sha256');
    createReadStream(file).on('data', (d) => hash.update(d)).on('end', () => ok(hash.digest('hex'))).on('error', fail);
  });
}

/** The pinned file, downloaded once, and refused if its sha256 is not the pin's. */
async function fetchPinned(pin) {
  mkdirSync(downloads, { recursive: true });
  const file = join(downloads, pin.file);
  if (!existsSync(file)) {
    console.log(`vendor: downloading ${pin.url}`);
    sh('curl', ['-fL', '--retry', '3', '-o', `${file}.part`, pin.url]);
    renameSync(`${file}.part`, file);
  }
  const got = await sha256(file);
  if (got !== pin.sha256) {
    rmSync(file);
    console.error(`vendor: ${pin.file} has sha256 ${got}, not the pinned ${pin.sha256}; deleted it`);
    process.exit(1);
  }
  return file;
}

/** A source tarball unpacked fresh into vendor/build/. */
function unpack(file, name) {
  const dir = join(build, name);
  rmSync(dir, { recursive: true, force: true });
  mkdirSync(build, { recursive: true });
  sh('tar', ['xf', file, '-C', build]);
  return dir;
}

const versionsFile = join(out, 'VERSIONS.json');
const versions = existsSync(versionsFile) ? JSON.parse(readFileSync(versionsFile, 'utf8')) : {};
const saveVersions = () => writeFileSync(versionsFile, JSON.stringify(versions, null, 2) + '\n');

// --------------------------------------------------------------------------------------------------------------------
// Python
// --------------------------------------------------------------------------------------------------------------------

/** What the engine never uses, out of the install_only build (70 MB to about 30): the copy of libpython kept for
 *  programs that embed Python (bin/python3.14 has its own), Tk and IDLE, pip, the headers. And _dbm: it is built on
 *  GNU gdbm's ndbm layer (`_dbm.library` says "GNU gdbm"), which is GPL-3; dbm falls back to dbm.sqlite3. */
const PYTHON_PRUNE = [
  'lib/libpython3.14.dylib', 'lib/libtcl9.0.dylib', 'lib/libtcl9tk9.0.dylib', 'lib/itcl4.3.8', 'lib/tcl9', 'lib/tcl9.0',
  'lib/thread3.0.6', 'lib/tk9.0', 'lib/pkgconfig', 'include', 'share',
  'lib/python3.14/idlelib', 'lib/python3.14/tkinter', 'lib/python3.14/turtledemo', 'lib/python3.14/turtle.py',
  'lib/python3.14/ensurepip', 'lib/python3.14/site-packages/pip', 'lib/python3.14/site-packages/pip-26.2.2.dist-info',
  'lib/python3.14/lib-dynload/_tkinter.cpython-314-darwin.so', 'lib/python3.14/lib-dynload/_dbm.cpython-314-darwin.so',
  'bin/idle3', 'bin/idle3.14', 'bin/pip', 'bin/pip3', 'bin/pip3.14', 'bin/pydoc3', 'bin/pydoc3.14', 'bin/python3-config',
  'bin/python3.14-config'
];

async function python() {
  const dest = join(out, 'python');
  if (!force && versions.python === PINS.python.version && existsSync(join(dest, 'bin', 'python3'))) return;
  const file = await fetchPinned(PINS.python);
  const tmp = join(build, 'python-unpack');
  rmSync(tmp, { recursive: true, force: true });
  mkdirSync(tmp, { recursive: true });
  sh('tar', ['xzf', file, '-C', tmp]);
  const root = join(tmp, 'python');
  for (const p of PYTHON_PRUNE) rmSync(join(root, p), { recursive: true, force: true });
  // The standard library compiled once here, so a launch reads .pyc instead of compiling (the bundle is read-only: the
  // engine runs with PYTHONDONTWRITEBYTECODE). unchecked-hash: valid whatever the copy does to the files' times (with
  // timestamps, electron-builder's copy made them stale and a run rewrote them, breaking the app's signature). -B and -f:
  // the modules compileall itself imports would otherwise be written first, with timestamps, and then kept.
  sh(join(root, 'bin', 'python3'), ['-I', '-B', '-m', 'compileall', '-q', '-f', '-j', '0', '--invalidation-mode', 'unchecked-hash', join(root, 'lib', 'python3.14')]);
  rmSync(dest, { recursive: true, force: true });
  mkdirSync(out, { recursive: true });
  renameSync(root, dest);
  rmSync(tmp, { recursive: true, force: true });
  versions.python = PINS.python.version;
  saveVersions();
  console.log(`vendor: python ${PINS.python.version} in ${dest}`);
}

// --------------------------------------------------------------------------------------------------------------------
// ffmpeg (macOS)
// --------------------------------------------------------------------------------------------------------------------

const cflags = `-O2 -fPIC -mmacosx-version-min=${MACOS_MIN}`;
const buildEnv = () => {
  const env = { ...process.env, PKG_CONFIG_LIBDIR: join(prefix, 'lib', 'pkgconfig'), MACOSX_DEPLOYMENT_TARGET: MACOS_MIN };
  // A profile's own flags (here: Homebrew libffi's) are not this build's.
  for (const name of ['PKG_CONFIG_PATH', 'CFLAGS', 'CXXFLAGS', 'CPPFLAGS', 'LDFLAGS', 'CPATH', 'LIBRARY_PATH']) delete env[name];
  // Apple's compilers and tools first: a Homebrew llvm or binutils on the PATH would make a different build.
  env.PATH = ['/usr/bin', '/bin', '/usr/sbin', '/sbin', dirname(pkgConfig())].join(':');
  return env;
};

function pkgConfig() {
  for (const p of ['/opt/homebrew/bin/pkg-config', '/usr/local/bin/pkg-config', '/opt/homebrew/bin/pkgconf']) if (existsSync(p)) return p;
  const which = spawnSync('which', ['pkg-config'], { encoding: 'utf8' });
  if (which.status === 0) return which.stdout.trim();
  console.error('vendor: ffmpeg is built with pkg-config, and there is none (brew install pkgconf)');
  process.exit(1);
}

async function freetype() {
  const src = unpack(await fetchPinned(PINS.freetype), `freetype-${PINS.freetype.version}`);
  const env = { ...buildEnv(), CC: '/usr/bin/clang', CFLAGS: cflags };
  // No zlib, PNG, bzip2, Brotli or HarfBuzz inside FreeType: drawtext reads plain TrueType/OpenType fonts.
  sh('./configure', ['--prefix=' + prefix, '--enable-static', '--disable-shared', '--without-zlib', '--without-bzip2',
    '--without-png', '--without-harfbuzz', '--without-brotli'], { cwd: src, env });
  sh('make', ['-j', jobs], { cwd: src, env });
  sh('make', ['install'], { cwd: src, env });
}

/** HarfBuzz from its amalgamated source (one file, its BUILD.md's "building without a build system"), so the build
 *  needs no meson; the headers and harfbuzz.pc written as its meson install would. */
async function harfbuzz() {
  const src = unpack(await fetchPinned(PINS.harfbuzz), `harfbuzz-${PINS.harfbuzz.version}`);
  const env = buildEnv();
  sh('/usr/bin/clang++', [...cflags.split(' '), '-std=c++17', '-fno-exceptions', '-fno-rtti', '-fvisibility-inlines-hidden',
    '-DHAVE_FREETYPE=1', `-I${join(prefix, 'include', 'freetype2')}`, '-Isrc', '-c', 'src/harfbuzz.cc', '-o', 'harfbuzz.o'], { cwd: src, env });
  mkdirSync(join(prefix, 'lib', 'pkgconfig'), { recursive: true });
  rmSync(join(prefix, 'lib', 'libharfbuzz.a'), { force: true });
  sh('/usr/bin/ar', ['rcs', join(prefix, 'lib', 'libharfbuzz.a'), 'harfbuzz.o'], { cwd: src, env });
  const include = join(prefix, 'include', 'harfbuzz');
  rmSync(include, { recursive: true, force: true });
  mkdirSync(include, { recursive: true });
  // The public headers: hb.h, hb-ft.h and what they include (not the hb-*.hh internals, not the other backends').
  const skip = /^hb-(coretext|directwrite|gdi|glib|gobject|graphite2|icu|uniscribe|cairo|wasm|subset|raster|vector|gpu)/;
  for (const name of readdirSync(join(src, 'src'))) {
    if (/^hb(-[a-z0-9-]+)?\.h$/.test(name) && !skip.test(name)) copyFileSync(join(src, 'src', name), join(include, name));
  }
  const features = readFileSync(join(src, 'src', 'hb-features.h.in'), 'utf8')
    .replace(/#mesondefine (\w+)/g, (_, name) => (name === 'HB_HAS_FREETYPE' ? `#define ${name} 1` : `/* #undef ${name} */`));
  writeFileSync(join(include, 'hb-features.h'), features);
  writeFileSync(join(prefix, 'lib', 'pkgconfig', 'harfbuzz.pc'), [
    `prefix=${prefix}`, 'libdir=${prefix}/lib', 'includedir=${prefix}/include', '',
    'Name: harfbuzz', 'Description: HarfBuzz text shaping library', `Version: ${PINS.harfbuzz.version}`,
    'Requires.private: freetype2', 'Libs: -L${libdir} -lharfbuzz -lc++', 'Cflags: -I${includedir}/harfbuzz', ''
  ].join('\n'));
}

function ffmpegConfiguration() {
  // --prefix is only what the binaries say they were built for (they find their libraries through the rpath); the
  // install goes to vendor/build/ffmpeg-install (DESTDIR), so no path of this computer is written into them.
  return ['--prefix=/usr/local', '--cc=clang', '--pkg-config=pkg-config', '--pkg-config-flags=--static',
    `--extra-cflags=-mmacosx-version-min=${MACOS_MIN}`, `--extra-ldflags=-mmacosx-version-min=${MACOS_MIN}`,
    '--extra-ldexeflags=-Wl,-rpath,@executable_path/../lib', '--extra-version=spark', ...FFMPEG_CONFIGURE];
}

/** The libraries a Mach-O file names as @rpath/…, and every other library it names. */
function linked(file) {
  const run = spawnSync('otool', ['-L', file], { encoding: 'utf8' });
  return run.stdout.split('\n').slice(1).map((l) => l.trim().split(' (')[0]).filter(Boolean);
}

async function ffmpeg() {
  const stamp = [PINS.ffmpeg.version, PINS.freetype.version, PINS.harfbuzz.version, ffmpegConfiguration().join(' ')].join(' | ');
  if (!force && versions.ffmpeg === stamp && existsSync(join(out, 'bin', 'ffmpeg')) && existsSync(join(out, 'bin', 'ffprobe'))) return;
  if (process.platform !== 'darwin') {
    console.error(`vendor: ffmpeg for ${target} is not made here yet (the Windows half of HC-006)`);
    process.exit(1);
  }
  rmSync(prefix, { recursive: true, force: true });
  await freetype();
  await harfbuzz();
  const src = unpack(await fetchPinned(PINS.ffmpeg), `ffmpeg-${PINS.ffmpeg.version}`);
  const env = buildEnv();
  sh('./configure', ffmpegConfiguration(), { cwd: src, env });
  sh('make', ['-j', jobs], { cwd: src, env });
  const installed = join(build, 'ffmpeg-install');
  rmSync(installed, { recursive: true, force: true });
  sh('make', ['install', `DESTDIR=${installed}`], { cwd: src, env });

  // bin/ffmpeg, bin/ffprobe, and the libraries they name (each under the name it is asked for: no symlinks).
  const bin = join(out, 'bin');
  const lib = join(out, 'lib');
  mkdirSync(bin, { recursive: true });
  rmSync(lib, { recursive: true, force: true });
  mkdirSync(lib, { recursive: true });
  const todo = [];
  for (const name of ['ffmpeg', 'ffprobe']) {
    copyFileSync(join(installed, 'usr', 'local', 'bin', name), join(bin, name));
    chmodSync(join(bin, name), 0o755);
    todo.push(join(bin, name));
  }
  const strange = [];
  while (todo.length) {
    for (const dep of linked(todo.pop())) {
      if (dep.startsWith('@rpath/')) {
        const name = dep.slice('@rpath/'.length);
        if (existsSync(join(lib, name))) continue;
        copyFileSync(join(installed, 'usr', 'local', 'lib', name), join(lib, name));
        todo.push(join(lib, name));
      } else if (!dep.startsWith('/usr/lib/') && !dep.startsWith('/System/Library/')) {
        strange.push(dep);
      }
    }
  }
  if (strange.length) {
    console.error(`vendor: ffmpeg links outside macOS: ${[...new Set(strange)].join(', ')}`);
    process.exit(1);
  }

  // The notices, and where the source is: LGPL 2.1 §6 is met by offering the exact source and how it was built.
  const licences = join(out, 'licences');
  mkdirSync(licences, { recursive: true });
  copyFileSync(join(src, 'COPYING.LGPLv2.1'), join(licences, 'ffmpeg-COPYING.LGPLv2.1.txt'));
  copyFileSync(join(build, `freetype-${PINS.freetype.version}`, 'docs', 'FTL.TXT'), join(licences, 'freetype-FTL.txt'));
  copyFileSync(join(build, `harfbuzz-${PINS.harfbuzz.version}`, 'COPYING'), join(licences, 'harfbuzz-COPYING.txt'));
  versions.ffmpeg = stamp;
  saveVersions();
  console.log(`vendor: ffmpeg ${PINS.ffmpeg.version} in ${bin}`);
}

// --------------------------------------------------------------------------------------------------------------------
// whisper.cpp (macOS)
// --------------------------------------------------------------------------------------------------------------------

/** cmake: the one on the PATH, or a pinned one through uv (`uvx`), so a Mac without Homebrew's cmake still builds. */
function cmake() {
  const which = spawnSync('which', ['cmake'], { encoding: 'utf8' });
  if (which.status === 0) return [which.stdout.trim()];
  for (const uvx of [join(process.env.HOME || '', '.local', 'bin', 'uvx'), '/opt/homebrew/bin/uvx']) {
    if (existsSync(uvx)) return [uvx, '--from', 'cmake==4.4.4', 'cmake'];
  }
  console.error('vendor: whisper.cpp is built with cmake, and there is none (brew install cmake, or install uv)');
  process.exit(1);
}

async function whisper() {
  const stamp = [PINS.whisper.version, WHISPER_CMAKE.join(' ')].join(' | ');
  if (!force && versions.whisper === stamp && existsSync(join(out, 'bin', 'whisper-cli'))) return;
  if (process.platform !== 'darwin') {
    console.error(`vendor: whisper-cli for ${target} is not made here yet (the Windows half of HC-006)`);
    process.exit(1);
  }
  const src = unpack(await fetchPinned(PINS.whisper), `whisper.cpp-${PINS.whisper.version}`);
  const env = { ...buildEnv(), MACOSX_DEPLOYMENT_TARGET: MACOS_MIN };
  const [cm, ...cmArgs] = cmake();
  sh(cm, [...cmArgs, '-B', 'build', ...WHISPER_CMAKE, `-DCMAKE_OSX_DEPLOYMENT_TARGET=${MACOS_MIN}`], { cwd: src, env });
  sh(cm, [...cmArgs, '--build', 'build', '-j', jobs, '--target', 'whisper-cli'], { cwd: src, env });
  const bin = join(out, 'bin');
  mkdirSync(bin, { recursive: true });
  copyFileSync(join(src, 'build', 'bin', 'whisper-cli'), join(bin, 'whisper-cli'));
  chmodSync(join(bin, 'whisper-cli'), 0o755);
  const strange = linked(join(bin, 'whisper-cli')).filter((d) => !d.startsWith('/usr/lib/') && !d.startsWith('/System/Library/'));
  if (strange.length) {
    console.error(`vendor: whisper-cli links outside macOS: ${strange.join(', ')}`);
    process.exit(1);
  }
  const licences = join(out, 'licences');
  mkdirSync(licences, { recursive: true });
  copyFileSync(join(src, 'LICENSE'), join(licences, 'whisper.cpp-LICENSE.txt'));
  versions.whisper = stamp;
  saveVersions();
  console.log(`vendor: whisper-cli ${PINS.whisper.version} in ${bin}`);
}

// --------------------------------------------------------------------------------------------------------------------
// The meetings: spark-rec and the voices' Python libraries
// --------------------------------------------------------------------------------------------------------------------

/** bin/spark-rec, built from shell/rec/main.swift with its Info.plist inside (the usage strings macOS shows when
 *  it asks for the microphone and the system's sound). */
async function rec() {
  const src = join(shell, 'rec');
  const stamp = [REC_MACOS_MIN, (await sha256(join(src, 'main.swift'))).slice(0, 16), (await sha256(join(src, 'Info.plist'))).slice(0, 16)].join(' | ');
  if (!force && versions.rec === stamp && existsSync(join(out, 'bin', 'spark-rec'))) return;
  if (process.platform !== 'darwin') {
    console.error(`vendor: spark-rec is a Mac program; ${target} has no recorder yet (import a file instead)`);
    return;
  }
  const bin = join(out, 'bin');
  mkdirSync(bin, { recursive: true });
  const arch = process.arch === 'arm64' ? 'arm64' : 'x86_64';
  sh('/usr/bin/xcrun', ['swiftc', '-O', '-target', `${arch}-apple-macos${REC_MACOS_MIN}`, join(src, 'main.swift'),
    '-Xlinker', '-sectcreate', '-Xlinker', '__TEXT', '-Xlinker', '__info_plist', '-Xlinker', join(src, 'Info.plist'),
    '-o', join(bin, 'spark-rec')], { env: { ...process.env, PATH: '/usr/bin:/bin:/usr/sbin:/sbin' } });
  const strange = linked(join(bin, 'spark-rec')).filter((d) => !d.startsWith('/usr/lib/') && !d.startsWith('/System/Library/'));
  if (strange.length) {
    console.error(`vendor: spark-rec links outside macOS: ${strange.join(', ')}`);
    process.exit(1);
  }
  versions.rec = stamp;
  saveVersions();
  console.log(`vendor: spark-rec (macOS ${REC_MACOS_MIN}+) in ${bin}`);
}

/** pylib/: the wheels unpacked (a wheel is a zip of what goes in site-packages), without their tests, scripts and C
 *  headers; compiled to .pyc by the app's Python as the standard library is (the bundle is read-only). The engine finds
 *  it beside itself (voices.pylib: resources/pylib packaged, shell/vendor/<os>-<arch>/pylib in development). */
async function pylib() {
  const stamp = WHEELS.map((w) => w.file).join(' | ');
  const dest = join(out, 'pylib');
  if (!force && versions.pylib === stamp && existsSync(join(dest, 'sherpa_onnx'))) return;
  if (target !== 'mac-arm64') {
    console.error(`vendor: the voices' libraries for ${target} are not pinned yet: every track will be one voice`);
    return;
  }
  const tmp = join(build, 'pylib');
  rmSync(tmp, { recursive: true, force: true });
  mkdirSync(tmp, { recursive: true });
  for (const w of WHEELS) sh('unzip', ['-q', '-o', await fetchPinned(w), '-d', tmp]);
  rmSync(join(tmp, 'bin'), { recursive: true, force: true });
  rmSync(join(tmp, 'sherpa_onnx', 'include'), { recursive: true, force: true });
  sh('find', [tmp, '-type', 'd', '(', '-name', 'tests', '-o', '-name', '__pycache__', ')', '-prune', '-exec', 'rm', '-rf', '{}', '+']);
  const py = join(out, 'python', 'bin', 'python3');
  if (existsSync(py)) {
    sh(py, ['-I', '-B', '-m', 'compileall', '-q', '-f', '-j', '0', '--invalidation-mode', 'unchecked-hash', tmp]);
  } else {
    console.log('vendor: no python/ yet, so pylib/ is not compiled to .pyc (a full `npm run vendor` does it)');
  }
  const licences = join(out, 'licences');
  mkdirSync(licences, { recursive: true });
  copyFileSync(join(tmp, 'numpy-2.5.5.dist-info', 'licenses', 'LICENSE.txt'), join(licences, 'numpy-LICENSE.txt'));
  copyFileSync(join(tmp, 'sherpa_onnx-2.0.1.dist-info', 'licenses', 'LICENSE'), join(licences, 'sherpa-onnx-LICENSE.txt'));
  rmSync(dest, { recursive: true, force: true });
  renameSync(tmp, dest);
  versions.pylib = stamp;
  saveVersions();
  console.log(`vendor: the voices' libraries in ${dest}`);
}

/** licences/README.txt: what is in the resources, its licence, and where its exact source is. */
function notices() {
  const licences = join(out, 'licences');
  mkdirSync(licences, { recursive: true });
  const configuration = spawnSync(join(out, 'bin', 'ffmpeg'), ['-hide_banner', '-buildconf'], { encoding: 'utf8' }).stdout
    .split('\n').filter((l) => l.trim() && !l.startsWith('Exiting')).join('\n');
  writeFileSync(join(licences, 'README.txt'), [
    'Spark carries these programs and libraries, unmodified, in its resources:',
    '',
    `bin/ffmpeg, bin/ffprobe and lib/ (libavcodec, libavformat, libavfilter, libavutil, libswscale, libswresample,`,
    `libavdevice): FFmpeg ${PINS.ffmpeg.version}, under the GNU Lesser General Public License 2.1 or later`,
    '(ffmpeg-COPYING.LGPLv2.1.txt). Built without any GPL or non-free part. The libraries are shared: replace them with',
    'your own build of the same version to change them.',
    `  source: ${PINS.ffmpeg.url}`,
    `  sha256: ${PINS.ffmpeg.sha256}`,
    '  built by: shell/scripts/vendor.mjs in Spark; Digital Bricks (digitalbricks.io) sends this source on request',
    '',
    '  ' + configuration.split('\n').join('\n  '),
    '',
    `Inside libavfilter: FreeType ${PINS.freetype.version} (freetype-FTL.txt; portions of this software are copyright`,
    `(c) The FreeType Project, www.freetype.org; all rights reserved) and HarfBuzz ${PINS.harfbuzz.version} (harfbuzz-COPYING.txt, MIT).`,
    `  ${PINS.freetype.url}`,
    `  ${PINS.harfbuzz.url}`,
    '',
    `python/: CPython ${PINS.python.version.split('+')[0]} from python-build-standalone ${PINS.python.version.split('+')[1]}, under the`,
    'Python Software Foundation License (python/lib/python3.14/LICENSE.txt).',
    `  ${PINS.python.url}`,
    '',
    `bin/whisper-cli: whisper.cpp ${PINS.whisper.version} with ggml, under the MIT License (whisper.cpp-LICENSE.txt).`,
    `  ${PINS.whisper.url}`,
    `  cmake ${WHISPER_CMAKE.join(' ')}`,
    '',
    'bin/spark-rec: Spark\'s own (shell/rec/main.swift), built with Apple\'s Swift compiler.',
    '',
    `pylib/: ${WHEELS.map((w) => `${w.name} ${w.version}`).join(', ')}, as published on PyPI, unmodified (tests left out).`,
    'numpy under the BSD 3-Clause License (numpy-LICENSE.txt; this wheel uses Apple\'s Accelerate, so none of the',
    'bundled libraries that file goes on to describe is in it); sherpa-onnx under the Apache License 2.0',
    '(sherpa-onnx-LICENSE.txt), with ONNX Runtime (MIT).',
    ...WHEELS.map((w) => `  ${w.url}`),
    ''
  ].join('\n'));

}

// `node scripts/vendor.mjs rec pylib`: only those parts (no notices). With no part named, all of them.
const PARTS = { python, ffmpeg, whisper, rec, pylib };
const only = process.argv.slice(2).filter((a) => !a.startsWith('--'));
for (const name of only) if (!PARTS[name]) { console.error(`vendor: no part ${name} (${Object.keys(PARTS).join(', ')})`); process.exit(1); }
mkdirSync(out, { recursive: true });
for (const [name, make] of Object.entries(PARTS)) if (!only.length || only.includes(name)) await make();
if (!only.length) notices();
console.log(`vendor: ${target} ready (${Object.keys(versions).join(', ')})`);
