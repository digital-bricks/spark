/**
 * `npm run tokens` (in shell/): one look for every page Spark draws (the redesign's phase 1, "one look").
 *
 * The window's design tokens (ui/nodegx.project.json, metadata.designTokens: the NodeGX project is where they are
 * changed) are written into the web pages that NodeGX does not draw: the call, the webinar, its replay, and the lesson
 * room (trainer, learner, the pack's replay). Each page carries its own copy, between two marker comments, as plain
 * CSS custom properties under its own names. Inline rather than one shared file because these pages are served from
 * three places (Spark's app://call, the relay's /call, /w and /web, and a pack's folder opened offline) and a learner's
 * or a pack's page has to stand on its own.
 *
 *   node scripts/tokens.mjs           write the blocks
 *   node scripts/tokens.mjs --check   exit 1 if any page's block is not what the tokens say (npm run check runs this)
 */
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const START = '/* spark-tokens: written by shell/scripts/tokens.mjs from ui/nodegx.project.json; change them there */';
const END = '/* /spark-tokens */';

const project = JSON.parse(readFileSync(join(root, 'ui', 'nodegx.project.json'), 'utf8'));
const tokens = Object.fromEntries(project.metadata.designTokens.customTokens.map((t) => [t.name, t.value]));
const tok = (name) => {
  if (!(name in tokens)) throw new Error(`no design token ${name} in ui/nodegx.project.json`);
  return tokens[name];
};

/** The call's, the webinar's and the webinar replay's names: page variable <- window token. */
const CALL = {
  '--bg': '--background',
  '--surface': '--surface',
  '--raised': '--surface-raised',
  '--tile': '--surface-raised',
  '--line': '--border-strong',
  '--fg': '--foreground',
  '--muted': '--muted-foreground',
  '--faint': '--faint-foreground',
  '--accent': '--primary',
  '--accent-hover': '--primary-hover',
  '--accent-fg': '--primary-foreground',
  '--red': '--destructive',
  '--red-fg': '--destructive-foreground',
  '--ok': '--live',
  '--screen': '--screen',
  '--serif': '--font-serif',
};

/** The lesson room's names (room/web/room.css): its chrome in the family's dark; what a tab shows keeps its own look. */
const ROOM = {
  '--ink': '--foreground',
  '--muted': '--muted-foreground',
  '--line': '--border-strong',
  '--panel': '--background',
  '--bg': '--surface',
  '--raised': '--surface-raised',
  '--accent': '--primary',
  '--accent-fg': '--primary-foreground',
  '--navy': '--primary',
  '--ok': '--live',
  '--ok-bg': '--chip-done',
  '--warn': '--chip-ready-foreground',
  '--warn-bg': '--chip-ready',
  '--no': '--destructive',
  '--serif': '--font-serif',
};

const PAGES = [
  { file: 'calls/call.html', names: CALL, indent: '\t\t' },
  { file: 'calls/webinar.html', names: CALL, indent: '\t\t' },
  { file: 'calls/webinar-replay.html', names: CALL, indent: '\t\t' },
  { file: 'room/web/room.css', names: ROOM, indent: '  ' },
];

function block(names, indent) {
  const lines = Object.entries(names).map(([page, window]) => `${indent}${page}: ${tok(window)};`);
  return [START, ...lines, `${indent}${END}`].join('\n');
}

const check = process.argv.includes('--check');
let stale = 0;
for (const { file, names, indent } of PAGES) {
  const path = join(root, file);
  const text = readFileSync(path, 'utf8');
  const a = text.indexOf(START);
  const b = text.indexOf(END);
  if (a < 0 || b < a) throw new Error(`${file}: no spark-tokens block (the two marker comments) to write into`);
  const out = text.slice(0, a) + block(names, indent) + text.slice(b + END.length);
  if (out === text) continue;
  if (check) {
    console.log(`stale  ${file}: its tokens are not the window's (npm run tokens)`);
    stale++;
  } else {
    writeFileSync(path, out);
    console.log(`wrote  ${file}`);
  }
}
if (check) {
  console.log(stale ? `${stale} page(s) out of step with ui/nodegx.project.json` : 'ok     every page has the window\'s tokens');
  process.exit(stale ? 1 : 0);
}
