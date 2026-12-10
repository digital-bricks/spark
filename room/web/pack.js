/* A lesson's pack, shared through the relay after the lesson. One file for both ends: the
 * learner's browser opens it (/p/<room>, yours.js) and Spark seals it (room/relay/share.mjs, in Node, which runs this
 * same file). The relay keeps only what this seals: it cannot read a byte of it.
 *
 * The key comes from the link's secret, as the lesson's frames' key does (common.js), with its own HKDF label ("pack"),
 * so the pack's key is not the live frames' key. Each part (the manifest, the replay's data, a track of the call's
 * sound) is sealed on its own: [12-byte IV][AES-GCM], its additional data naming the room, the upload and the part, so
 * a relay cannot pass one part off as another, nor an older upload's part as this one's.
 *
 * A classic script (window.SparkPack): the learner's page allows its own scripts only. In Node: new Function('window',
 * source)(target) puts SparkPack on `target` (Node 18+ has crypto.subtle, CompressionStream, Response).
 */
(function (root) {
  'use strict';
  var enc = new TextEncoder(), dec = new TextDecoder();
  var FORMAT = 'spark-pack/1';
  var PART_NAME = /^[a-z0-9-]{1,24}$/, GEN = /^[A-Za-z0-9_-]{8,32}$/;

  function unb64u(s) {
    s = String(s).replace(/-/g, '+').replace(/_/g, '/');
    while (s.length % 4) s += '=';
    var b = atob(s), out = new Uint8Array(b.length);
    for (var i = 0; i < b.length; i++) out[i] = b.charCodeAt(i);
    return out;
  }
  function b64u(bytes) {
    var s = '';
    for (var i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
    return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  async function base(secret) { return crypto.subtle.importKey('raw', unb64u(secret), 'HKDF', false, ['deriveBits', 'deriveKey']); }
  function salt(room) { return enc.encode('spark-room/1 ' + room); }

  /** The pack's key, from the link's secret: AES-GCM, never shown to the relay. */
  async function packKey(secret, room) {
    return crypto.subtle.deriveKey({ name: 'HKDF', hash: 'SHA-256', salt: salt(room), info: enc.encode('pack') }, await base(secret), { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
  }
  /** What the learner shows the relay to read the pack: the same password the lesson's hello uses (common.js keys). */
  async function learnerAuth(secret, room) {
    return b64u(new Uint8Array(await crypto.subtle.deriveBits({ name: 'HKDF', hash: 'SHA-256', salt: salt(room), info: enc.encode('auth') }, await base(secret), 256)));
  }

  function aad(room, gen, part) { return enc.encode(FORMAT + ' ' + room + ' ' + gen + ' ' + part); }
  function check(gen, part) {
    if (!GEN.test(gen)) throw new Error('a pack upload id is 8–32 letters, digits, - or _');
    if (!PART_NAME.test(part)) throw new Error('a pack part is named in a–z, 0–9 and -');
  }

  async function seal(key, room, gen, part, bytes) {
    check(gen, part);
    var iv = crypto.getRandomValues(new Uint8Array(12));
    var ct = new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv: iv, additionalData: aad(room, gen, part) }, key, bytes));
    var out = new Uint8Array(12 + ct.length);
    out.set(iv); out.set(ct, 12);
    return out;
  }
  async function open(key, room, gen, part, sealed) {
    check(gen, part);
    var u8 = sealed instanceof Uint8Array ? sealed : new Uint8Array(sealed);
    if (u8.length < 28) throw new Error('this part of the pack is cut short');
    return new Uint8Array(await crypto.subtle.decrypt({ name: 'AES-GCM', iv: u8.subarray(0, 12), additionalData: aad(room, gen, part) }, key, u8.subarray(12)));
  }

  async function squeeze(bytes, how) {
    var s = new Blob([bytes]).stream().pipeThrough(how === 'in' ? new DecompressionStream('deflate-raw') : new CompressionStream('deflate-raw'));
    return new Uint8Array(await new Response(s).arrayBuffer());
  }
  /** A JSON value, deflated, then sealed; and back. */
  async function sealJSON(key, room, gen, part, value) { return seal(key, room, gen, part, await squeeze(enc.encode(JSON.stringify(value)), 'out')); }
  async function openJSON(key, room, gen, part, sealed) { return JSON.parse(dec.decode(await squeeze(await open(key, room, gen, part, sealed), 'in'))); }

  function newGen() { return b64u(crypto.getRandomValues(new Uint8Array(12))); }

  root.SparkPack = { FORMAT: FORMAT, PART_NAME: PART_NAME, GEN: GEN, packKey: packKey, learnerAuth: learnerAuth, seal: seal, open: open, sealJSON: sealJSON, openJSON: openJSON, newGen: newGen, b64u: b64u, unb64u: unb64u };
})(typeof window !== 'undefined' ? window : globalThis);
