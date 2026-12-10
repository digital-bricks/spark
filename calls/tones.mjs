// The drives' ear: which test tone (440, 660 or 880 Hz) is loudest in each second of a recording, by Goertzel.
import { spawnSync } from 'node:child_process';

/** The loudest of the test tones in each second of a recording. */
export function tones(file) {
	const pcm = spawnSync('ffmpeg', ['-v', 'error', '-i', file, '-ac', '1', '-ar', '8000', '-f', 's16le', '-'], { maxBuffer: 1 << 28 }).stdout;
	const s = new Int16Array(pcm.buffer, pcm.byteOffset, pcm.length >> 1);
	const seconds = [];
	for (let at = 0; at + 8000 <= s.length; at += 8000) {
		let best = '-', bestP = 1e9; // below this it is silence
		for (const f of [440, 660, 880]) {
			const w = (2 * Math.PI * f) / 8000, c = 2 * Math.cos(w);
			let a = 0, b = 0;
			for (let i = at; i < at + 8000; i++) { const n = s[i] + c * a - b; b = a; a = n; }
			const p = a * a + b * b - c * a * b;
			if (p > bestP) { best = String(f); bestP = p; }
		}
		seconds.push(best);
	}
	return seconds.join(' ');
}
