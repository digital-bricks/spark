/**
 * `npm run ui`: deploys `../ui` (the NodeGX project) into `ui-dist/`, which is what the app shows and ships. The deploy
 * is the MIT runtime and the app's own files, with NODEGX-LICENSE.txt saying which is which; the tool that writes
 * it, `nodegx deploy` (@nodegx/export), is GPL and runs here only, never in the app.
 *
 *   NODEGX_CLI   the `nodegx` command line to use (a cli.mjs). Default: the OpenNoodl checkout beside this repo if
 *                there is one, else @nodegx/export from npm, at the version below (which cannot deploy: "This build
 *                of nodegx cannot deploy"). "Beside this repo" is found from a git worktree too (.claude/worktrees/…,
 *                a worktrees folder…): each folder above this one is tried, then the main checkout's (git's common
 *                dir), so a worktree's `npm run package` finds an OpenNoodl checkout beside the repo without NODEGX_CLI.
 */
import { spawnSync } from 'node:child_process';
import { existsSync, rmSync, renameSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const VERSION = '0.2.5'; // ui/nodegx.project.json's nodegxVersion
const shell = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const project = join(shell, '..', 'ui');
const out = join(shell, 'ui-dist');
const CLI = join('OpenNoodl', 'packages', 'nodegx-export', 'dist', 'cli.mjs');

/** OpenNoodl's cli.mjs in a folder above `from` (its parent's, its grandparent's…), or null. */
function above(from) {
  for (let dir = resolve(from, '..'); ; dir = dirname(dir)) {
    if (existsSync(join(dir, CLI))) return join(dir, CLI);
    if (dirname(dir) === dir) return null;
  }
}

/** The main checkout of this repo when this is a git worktree (git's common dir is <main>/.git), else null. */
function mainCheckout() {
  const git = spawnSync('git', ['rev-parse', '--path-format=absolute', '--git-common-dir'], { cwd: shell, encoding: 'utf8' });
  return git.status === 0 && git.stdout.trim() ? dirname(git.stdout.trim()) : null;
}

const main = mainCheckout();
const sibling = above(join(shell, '..')) || (main && above(main));
const cli = process.env.NODEGX_CLI || sibling || null;

// The bundles are named by their hash, so a deploy over an old one would leave the old ones beside it: deploy into a
// fresh folder and put it in place only when it is whole. (Until 2026-12-08 the old one was deleted first, so a refused
// deploy, a development viewer, left the app with no window at all.)
const fresh = out + '.new';
rmSync(fresh, { recursive: true, force: true });
const [command, args] = cli
  ? [process.execPath, [cli, 'deploy', project, fresh, ...process.argv.slice(2)]]
  : ['npx', ['--yes', `@nodegx/export@${VERSION}`, 'deploy', project, fresh, ...process.argv.slice(2)]];
// (anything after `npm run ui --` goes to the deploy: --allow-development-engine for a build that stays on this Mac, spark.sh)
const run = spawnSync(command, args, { stdio: 'inherit', shell: process.platform === 'win32' && !cli });
if (run.status !== 0) { rmSync(fresh, { recursive: true, force: true }); console.error(`ui: ${out} is left as it was`); process.exit(run.status ?? 1); }
if (!existsSync(join(fresh, 'index.html'))) {
  rmSync(fresh, { recursive: true, force: true });
  console.error(`ui: the deploy wrote no index.html; ${out} is left as it was`);
  process.exit(1);
}
rmSync(out, { recursive: true, force: true });
renameSync(fresh, out);
