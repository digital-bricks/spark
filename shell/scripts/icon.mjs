/**
 * `npm run icon`: build/icon.svg to build/icon.icns (the Mac app, which electron-builder takes from build/) and
 * build/icon.png (1024, for the Windows installer, which electron-builder turns into an .ico). The SVG is drawn by
 * Electron itself (scripts/icon-render.cjs, offscreen, transparent), so nothing else has to be installed; the sizes are
 * made with sips and the .icns with iconutil, both macOS's own. The results are committed: a package needs no renderer.
 */
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const shell = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const svg = join(shell, 'build', 'icon.svg');
const png = join(shell, 'build', 'icon.png');
const icns = join(shell, 'build', 'icon.icns');

function sh(command, args, options = {}) {
  const run = spawnSync(command, args, { stdio: ['ignore', 'ignore', 'inherit'], ...options });
  if (run.status !== 0) {
    console.error(`icon: ${command} ${args.join(' ')} failed (${run.status ?? run.error?.message})`);
    process.exit(1);
  }
}

const env = { ...process.env };
delete env.ELECTRON_RUN_AS_NODE;
sh(createRequire(import.meta.url)('electron'), [join(shell, 'scripts', 'icon-render.cjs'), svg, png], { env, stdio: 'inherit' });

const scratch = mkdtempSync(join(tmpdir(), 'spark-icon-'));
const set = join(scratch, 'icon.iconset');
mkdirSync(set);
for (const size of [16, 32, 128, 256, 512]) {
  sh('sips', ['-z', String(size), String(size), png, '--out', join(set, `icon_${size}x${size}.png`)]);
  sh('sips', ['-z', String(size * 2), String(size * 2), png, '--out', join(set, `icon_${size}x${size}@2x.png`)]);
}
sh('iconutil', ['-c', 'icns', set, '-o', icns]);
rmSync(scratch, { recursive: true, force: true });
console.log(`icon: ${png}, ${icns}`);
