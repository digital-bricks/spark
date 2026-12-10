// Where the drives find playwright-core. It is a test's tool, never a dependency of the app, so nothing installs it
// here; the drives drive the Google Chrome already on the machine. In this order:
//   1. PLAYWRIGHT_FROM: a package.json (or a folder) whose node_modules has playwright-core;
//   2. node_modules in this checkout or any folder above it (`npm i --no-save playwright-core` at the repo's root);
//   3. a project beside one of those folders, inside the home folder, that has it installed (the newest version found
//      at the nearest level), so a checkout in a folder of projects borrows it without installing anything.
import { createRequire } from 'node:module';
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import path from 'node:path';

const has = (dir) => existsSync(path.join(dir, 'node_modules', 'playwright-core', 'package.json'));
const version = (dir) => {
	try { return JSON.parse(readFileSync(path.join(dir, 'node_modules', 'playwright-core', 'package.json'), 'utf8')).version.split('.').map(Number); }
	catch { return [0]; }
};
const newer = (a, b) => { for (let i = 0; i < Math.max(a.length, b.length); i++) if ((a[i] || 0) !== (b[i] || 0)) return (a[i] || 0) > (b[i] || 0); return false; };

function find() {
	const given = process.env.PLAYWRIGHT_FROM;
	if (given) return given.endsWith('.json') ? given : path.join(given, 'package.json');
	const home = homedir();
	for (let d = import.meta.dirname; d !== path.dirname(d); d = path.dirname(d)) if (has(d)) return path.join(d, 'package.json');
	for (let d = import.meta.dirname; d.startsWith(home + path.sep); d = path.dirname(d)) {
		let best = null;
		let entries = [];
		try { entries = readdirSync(d, { withFileTypes: true }); } catch {}
		for (const e of entries) {
			if (!e.isDirectory() || e.name.startsWith('.')) continue;
			const c = path.join(d, e.name);
			if (has(c) && (!best || newer(version(c), version(best)))) best = c;
		}
		if (best) return path.join(best, 'package.json');
	}
	throw new Error('playwright-core was not found: run `npm i --no-save playwright-core` at the repo\'s root, or set PLAYWRIGHT_FROM');
}

export const require = createRequire(find());
