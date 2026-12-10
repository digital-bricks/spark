// What the relay sends Cloudflare's SFU (calls/sfu-body.mjs): the bodies its schema takes, and none on a bare sessions/new
// (Cloudflare refused {} there live, 2026-12-08). node --test room/test/sfu-body.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { sfuBody, sfuAnswer } from '../../calls/sfu-body.mjs';

const offer = { type: 'offer', sdp: 'v=0\r\n' };

test('sessions/new: no body unless it carries an offer', () => {
	assert.deepEqual(sfuBody('sessions/new', {}), { body: undefined }, 'what installed pages send: {}');
	assert.deepEqual(sfuBody('sessions/new', null), { body: undefined });
	assert.deepEqual(sfuBody('sessions/new', { sessionDescription: null, x: 1 }), { body: undefined });
	assert.deepEqual(JSON.parse(sfuBody('sessions/new', { sessionDescription: offer }).body), { sessionDescription: offer });
});

test('tracks/new: local with its offer, remote without, the schema fields only', () => {
	const local = JSON.parse(sfuBody('tracks/new', { sessionDescription: offer, tracks: [{ location: 'local', mid: '0', trackName: 'mic-1', extra: 1 }] }).body);
	assert.deepEqual(local, { sessionDescription: offer, tracks: [{ location: 'local', mid: '0', trackName: 'mic-1' }] });
	const remote = JSON.parse(sfuBody('tracks/new', { tracks: [{ location: 'remote', sessionId: 's1', trackName: 'cam-2', simulcast: { preferredRid: 'h', priorityOrdering: 'asciibetical', ridNotAvailable: 'asciibetical' } }] }).body);
	assert.deepEqual(remote, { tracks: [{ location: 'remote', sessionId: 's1', trackName: 'cam-2', simulcast: { preferredRid: 'h', priorityOrdering: 'none', ridNotAvailable: 'asciibetical' } }] },
		"a pull's priority is the layer it asks for: 'asciibetical' would make f the most desirable (live, 2026-12-08)");
	assert.equal('sessionDescription' in remote, false, 'pulling only: no offer of ours');
	const odd = JSON.parse(sfuBody('tracks/new', { tracks: [{ location: 'remote', sessionId: 's1', trackName: 'x', simulcast: { priorityOrdering: 'whatever' } }] }).body);
	assert.equal('simulcast' in odd.tracks[0], false, 'a value outside the enum is not sent');
});

test('tracks/update and renegotiate', () => {
	assert.deepEqual(JSON.parse(sfuBody('tracks/update', { tracks: [{ location: 'remote', sessionId: 's1', trackName: 'cam-2', mid: '3', simulcast: { preferredRid: 'q' } }] }).body),
		{ tracks: [{ location: 'remote', sessionId: 's1', trackName: 'cam-2', mid: '3', simulcast: { preferredRid: 'q', priorityOrdering: 'none', ridNotAvailable: 'asciibetical' } }] },
		'a layer change says both orderings, as Cloudflare\'s own example');
	const answer = { type: 'answer', sdp: 'v=0\r\n' };
	assert.deepEqual(JSON.parse(sfuBody('renegotiate', { sessionDescription: answer }).body), { sessionDescription: answer });
	assert.ok(sfuBody('renegotiate', {}).error);
});

test('tracks/close: tracks (each its mid) and force, always', () => {
	assert.deepEqual(JSON.parse(sfuBody('tracks/close', { tracks: [{ mid: '4' }], sessionDescription: offer, force: false }).body), { tracks: [{ mid: '4' }], force: false, sessionDescription: offer });
	assert.deepEqual(JSON.parse(sfuBody('tracks/close', { tracks: [{ mid: 5 }] }).body), { tracks: [{ mid: '5' }], force: false }, 'force given even when the page left it out');
	assert.ok(sfuBody('tracks/close', { tracks: [] }).error);
	assert.ok(sfuBody('nonsense', {}).error);
});

test("sfuAnswer: a track's own error, as the pages read it", () => {
	const said = JSON.stringify({ requiresImmediateRenegotiation: true, sessionDescription: offer, tracks: [
		{ trackName: 'mic-1', sessionId: 's1', mid: '2' },
		{ trackName: 'cam-2', sessionId: 's1', mid: '3', errorCode: 'track_not_ready', errorDescription: 'not yet' }] });
	const out = JSON.parse(sfuAnswer('tracks/new', said));
	assert.deepEqual(out.tracks[0], { trackName: 'mic-1', sessionId: 's1', mid: '2' });
	assert.deepEqual(out.tracks[1], { trackName: 'cam-2', sessionId: 's1', errorCode: 'track_not_ready', errorDescription: 'not yet', error: { errorCode: 'track_not_ready', errorDescription: 'not yet' } }, 'error given, mid taken: the page asks again');
	assert.equal(sfuAnswer('tracks/new', '{"tracks":[{"mid":"1"}]}'), '{"tracks":[{"mid":"1"}]}', 'nothing to change: the answer as it came');
	assert.equal(sfuAnswer('renegotiate', 'x'), 'x');
	assert.equal(sfuAnswer('tracks/new', 'not json'), 'not json');
});
