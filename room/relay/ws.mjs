/**
 * A WebSocket server endpoint (RFC 6455) on Node's own http server, no dependency (the project adds no npm packages
 * for what the standard library can do). Enough for the room's relay: text and binary messages, fragmented or not,
 * 64-bit lengths (an rrweb full snapshot can be megabytes), ping/pong, close. No extensions (no permessage-deflate):
 * the browsers fall back to plain frames when the server offers none.
 *
 *   server.on('upgrade', (req, socket, head) => { const ws = accept(req, socket, head); if (ws) ws.on('message', …) })
 *
 * A connection is an EventEmitter: 'message' (data: string | Buffer, binary: boolean), 'close' (code), 'error'.
 * send(data) takes a string (a text frame) or a Buffer/Uint8Array (a binary frame).
 */
import { createHash } from 'node:crypto';
import { EventEmitter } from 'node:events';

const GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11';
export const MAX_MESSAGE = 32 * 1024 * 1024; // a message larger than this closes the connection (1009)

/** Answers the upgrade, or refuses it (400) and returns null. */
export function accept(req, socket, head) {
  const key = req.headers['sec-websocket-key'];
  if (req.headers.upgrade?.toLowerCase() !== 'websocket' || !key || req.headers['sec-websocket-version'] !== '13') {
    socket.end('HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n');
    return null;
  }
  const answer = createHash('sha1').update(key + GUID).digest('base64');
  socket.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${answer}\r\n\r\n`);
  socket.setNoDelay(true); // a click's events are small: Nagle would hold them back up to 40 ms
  return new Connection(socket, head);
}

export class Connection extends EventEmitter {
  constructor(socket, head) {
    super();
    this.socket = socket;
    this.buf = head && head.length ? Buffer.from(head) : Buffer.alloc(0);
    this.parts = []; // a fragmented message's pieces so far
    this.partsType = 0;
    this.closed = false;
    this.bytesIn = 0;
    this.bytesOut = 0;
    socket.on('data', (d) => { this.buf = this.buf.length ? Buffer.concat([this.buf, d]) : d; this.read(); });
    socket.on('close', () => this.gone(1006));
    socket.on('error', (e) => { this.emit('error', e); this.gone(1006); });
    if (this.buf.length) queueMicrotask(() => this.read());
  }

  read() {
    for (;;) {
      const b = this.buf;
      if (b.length < 2) return;
      const fin = (b[0] & 0x80) !== 0;
      const op = b[0] & 0x0f;
      const masked = (b[1] & 0x80) !== 0;
      let len = b[1] & 0x7f;
      let at = 2;
      if (len === 126) { if (b.length < 4) return; len = b.readUInt16BE(2); at = 4; }
      else if (len === 127) { if (b.length < 10) return; len = Number(b.readBigUInt64BE(2)); at = 10; }
      if (len > MAX_MESSAGE) return this.close(1009, 'message too big');
      if (!masked) return this.close(1002, 'a client must mask'); // RFC 6455 5.1
      if (b.length < at + 4 + len) return;
      const mask = b.subarray(at, at + 4);
      const data = Buffer.from(b.subarray(at + 4, at + 4 + len));
      for (let i = 0; i < data.length; i++) data[i] ^= mask[i & 3];
      this.buf = b.subarray(at + 4 + len);
      this.bytesIn += at + 4 + len;
      this.frame(fin, op, data);
      if (this.closed) return;
    }
  }

  frame(fin, op, data) {
    if (op === 0x8) { // close: answer it, then end
      const code = data.length >= 2 ? data.readUInt16BE(0) : 1005;
      this.write(0x8, data.length >= 2 ? data.subarray(0, 2) : Buffer.alloc(0));
      this.socket.end();
      return this.gone(code);
    }
    if (op === 0x9) return this.write(0xa, data); // ping → pong
    if (op === 0xa) return; // pong
    if (op === 0x1 || op === 0x2) { this.parts = [data]; this.partsType = op; }
    else if (op === 0x0) this.parts.push(data);
    else return this.close(1002, `opcode ${op}`);
    if (!fin) {
      if (this.parts.reduce((n, p) => n + p.length, 0) > MAX_MESSAGE) this.close(1009, 'message too big');
      return;
    }
    const whole = this.parts.length === 1 ? this.parts[0] : Buffer.concat(this.parts);
    this.parts = [];
    if (this.partsType === 0x1) this.emit('message', whole.toString('utf8'), false);
    else this.emit('message', whole, true);
  }

  write(op, payload) {
    if (this.closed && op !== 0x8) return;
    const len = payload.length;
    const head = len < 126 ? Buffer.alloc(2) : len < 65536 ? Buffer.alloc(4) : Buffer.alloc(10);
    head[0] = 0x80 | op;
    if (len < 126) head[1] = len;
    else if (len < 65536) { head[1] = 126; head.writeUInt16BE(len, 2); }
    else { head[1] = 127; head.writeBigUInt64BE(BigInt(len), 2); }
    this.bytesOut += head.length + len;
    try {
      this.socket.write(head);
      this.socket.write(payload);
    } catch { /* the socket went: 'close' follows */ }
  }

  send(data) {
    if (typeof data === 'string') this.write(0x1, Buffer.from(data, 'utf8'));
    else this.write(0x2, Buffer.isBuffer(data) ? data : Buffer.from(data.buffer, data.byteOffset, data.byteLength));
  }

  close(code = 1000, reason = '') {
    if (this.closed) return;
    const r = Buffer.from(reason, 'utf8').subarray(0, 120);
    const p = Buffer.alloc(2 + r.length);
    p.writeUInt16BE(code, 0);
    r.copy(p, 2);
    this.write(0x8, p);
    this.socket.end();
    this.gone(code);
  }

  gone(code) {
    if (this.closed) return;
    this.closed = true;
    this.emit('close', code);
  }
}
