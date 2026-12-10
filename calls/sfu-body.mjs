// What the relay sends Cloudflare's Realtime SFU, made from what a page asked (§2j).
//
// Cloudflare validates each body against its schema (developers.cloudflare.com/realtime/static/calls-api-2024-05-21.yaml).
// Found live on 2026-12-08: sessions/new with the body {} is refused ("Body JSON validation error: sessionDescription"),
// though the schema reads as if it were allowed; the operation is documented without a body. So sessions/new with
// nothing to say goes with no body at all, and every operation passes on only the fields its schema has, in their
// types: nothing a page adds (or an older page sends) can be refused there. Pages already installed send {} on
// sessions/new: this is why the fix is the relay's, not theirs.
//
//   sfuBody(kind, body) -> { body: string } | { body: undefined } (send none) | { error } (refused here, 400)
//   sfuAnswer(kind, text) -> the SFU's answer as the pages read it
//   kind: 'sessions/new' | 'tracks/new' | 'tracks/update' | 'tracks/close' | 'renegotiate'
//
// The second live run (2026-12-08) found two more:
// - The layer a pull asks for (simulcast.preferredRid) was not what came: a phone asking q got 720 and 480 lines. The
//   pages send priorityOrdering 'asciibetical', which Cloudflare reads as "a is most desirable" (its simulcast guide):
//   with rids f, h, q that is f, sent whenever the bandwidth allows, whatever was asked. A pull's priorityOrdering is
//   'none' here ("keep sending the layer selected by preferredRid"); ridNotAvailable stays 'asciibetical' (the next
//   layer when the one asked is not sent), and a layer change (tracks/update) says both, as Cloudflare's example does.
// - A track pulled before its publisher's media is there comes back with errorCode on the track (flat, Cloudflare's
//   form), which the pages do not read: they look for `error`, and take the track as pulled, so that person was never
//   heard. The relay gives such a track `error` and no mid (the pages then ask again in 1.5 s).

const ORDER = new Set(['none', 'asciibetical']);

/** {type, sdp}, or nothing. */
function sd(d) {
	return d && typeof d === 'object' && (d.type === 'offer' || d.type === 'answer') && typeof d.sdp === 'string' ? { type: d.type, sdp: d.sdp } : undefined;
}
/** A TrackObject as the schema has it: location, mid, sessionId, trackName, kind, bidirectionalMediaStream, simulcast. */
function track(t) {
	if (!t || typeof t !== 'object') return null;
	const pulled = t.location === 'remote';
	const out = {};
	if (t.location === 'local' || t.location === 'remote') out.location = t.location;
	for (const k of ['mid', 'sessionId', 'trackName', 'kind']) if (typeof t[k] === 'string' && t[k]) out[k] = t[k];
	if (typeof t.mid === 'number') out.mid = String(t.mid);
	if (typeof t.bidirectionalMediaStream === 'boolean') out.bidirectionalMediaStream = t.bidirectionalMediaStream;
	const s = t.simulcast;
	if (s && typeof s === 'object') {
		const sim = {};
		if (typeof s.preferredRid === 'string' && s.preferredRid) sim.preferredRid = s.preferredRid;
		if (ORDER.has(s.priorityOrdering)) sim.priorityOrdering = s.priorityOrdering;
		if (ORDER.has(s.ridNotAvailable)) sim.ridNotAvailable = s.ridNotAvailable;
		// a pull gets the layer it asks for: never 'asciibetical' priority (f first, whatever was asked)
		if (pulled && sim.preferredRid) { sim.priorityOrdering = 'none'; sim.ridNotAvailable = sim.ridNotAvailable || 'asciibetical'; }
		if (Object.keys(sim).length) out.simulcast = sim;
	}
	return out;
}

export function sfuBody(kind, body) {
	const b = body && typeof body === 'object' && !Array.isArray(body) ? body : {};
	const desc = sd(b.sessionDescription);
	const tracks = Array.isArray(b.tracks) ? b.tracks.map(track).filter(Boolean) : null;
	const out = {};
	switch (kind) {
		case 'sessions/new':
			// with an offer, a session and its connection at once; without, a session alone: no body
			return desc ? { body: JSON.stringify({ sessionDescription: desc }) } : { body: undefined };
		case 'tracks/new':
		case 'tracks/update':
			if (desc) out.sessionDescription = desc;
			if (tracks) out.tracks = tracks;
			if (kind === 'tracks/new' && typeof b.autoDiscover === 'boolean') out.autoDiscover = b.autoDiscover;
			return { body: JSON.stringify(out) };
		case 'renegotiate':
			if (!desc) return { error: 'renegotiate: the answer (sessionDescription)' };
			return { body: JSON.stringify({ sessionDescription: desc }) };
		case 'tracks/close': {
			// required: tracks (at least one, each with its mid) and force
			const mids = (tracks || []).filter((t) => t.mid).map((t) => ({ mid: t.mid }));
			if (!mids.length) return { error: 'tracks/close: the tracks to close, each with its mid' };
			return { body: JSON.stringify({ tracks: mids, force: b.force === true, ...(desc ? { sessionDescription: desc } : {}) }) };
		}
		default:
			return { error: 'not an operation of the SFU this relay passes on' };
	}
}

/** The SFU's answer, as the pages read it: a track Cloudflare could not add or change carries errorCode on itself; the
 *  pages look for `error` (and a mid means "pulled"), so such a track is given `error` and loses its mid. */
export function sfuAnswer(kind, text) {
	if (kind !== 'tracks/new' && kind !== 'tracks/update') return text;
	let out;
	try { out = JSON.parse(text); } catch { return text; }
	if (!out || !Array.isArray(out.tracks)) return text;
	let changed = false;
	for (const t of out.tracks) {
		if (!t || typeof t !== 'object' || !t.errorCode || t.error) continue;
		t.error = { errorCode: t.errorCode, errorDescription: t.errorDescription || '' };
		delete t.mid;
		changed = true;
	}
	return changed ? JSON.stringify(out) : text;
}
