/**
 * The lesson room's relay on Cloudflare: a Worker for the HTTP routes and one Durable Object per room, both
 * speaking core.mjs's protocol unchanged, so this and node.mjs cannot drift apart. Run locally (no account, no login):
 *
 *   wrangler dev --local --port 8787 --config room/relay/wrangler.toml      (room/test/worker.mjs does this and tests it)
 *
 *   GET  /r/<room>          the learner's page, with node.mjs's LEARNER_CSP (test/worker.mjs checks the two are equal)
 *   GET  /web/<file>        learner.js, common.js, ink.js, room.css;  /vendor/rrweb.js, /vendor/rrweb.css: rrweb 2.2.0
 *   GET  /health            {ok}
 *   WS   /ws/<room>         the room: the Durable Object named by the room id
 *
 * The static files are bundled into the Worker as text modules (wrangler.toml's [[rules]]), so nothing is fetched at
 * run time and `wrangler dev --local` works offline. /vendor/* needs `npm ci` in room/ first (node_modules/rrweb).
 */
import { lessonRoute, send, RoomObject } from './lesson.mjs';

export { RoomObject };

export default {
  async fetch(request, env) {
    if (request.method !== 'GET') return send(405, 'GET only');
    const parts = new URL(request.url).pathname.split('/').filter(Boolean);
    if (parts[0] === 'health' && parts.length === 1) return send(200, JSON.stringify({ ok: true }), 'application/json');
    return (await lessonRoute(request, env)) || send(404, 'not here');
  },
};
