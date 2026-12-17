import { randomUUID } from "node:crypto";
import type WebSocket from "ws";

export const VERSION = 1;
export const MAX_FRAME_BYTES = 8 * 1024 * 1024;
export interface Frame { v: 1; type: string; id: string; payload: Record<string, any> }
export function parseFrame(raw: string): Frame {
  if (Buffer.byteLength(raw) > MAX_FRAME_BYTES) throw new Error("frame too large");
  const f = JSON.parse(raw);
  if (f?.v !== VERSION || typeof f.type !== "string" || typeof f.id !== "string" ||
      !f.payload || typeof f.payload !== "object" || Array.isArray(f.payload)) {
    throw new Error("invalid protocol frame");
  }
  return f;
}

// Transport owns correlation and cancellation; it has no agent or provider knowledge.
export class Peer {
  private pending = new Map<string, { resolve: (v: any) => void; reject: (e: Error) => void }>();
  constructor(private socket: WebSocket) {}
  send(type: string, id: string, payload: Record<string, any>) {
    if (this.socket.readyState !== 1) throw new Error("connection closed");
    const frame = JSON.stringify({ v: VERSION, type, id, payload });
    if (Buffer.byteLength(frame) > MAX_FRAME_BYTES) throw new Error("frame too large");
    this.socket.send(frame);
  }
  reply(id: string, result: any) { this.send("reply", id, { result }); }
  accept(f: Frame) {
    const p = this.pending.get(f.id);
    if (!p) throw new Error("unknown reply id");
    this.pending.delete(f.id);
    if (f.payload.error) p.reject(new Error(String(f.payload.error)));
    else p.resolve(f.payload.result);
  }
  request(type: string, payload: Record<string, any>, signal?: AbortSignal, timeoutMs = 190_000): Promise<any> {
    if (signal?.aborted) return Promise.reject(new Error("aborted"));
    const id = randomUUID();
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => finish(new Error("request timeout")), timeoutMs);
      const abort = () => finish(new Error("aborted"));
      const cleanup = () => { clearTimeout(timer); signal?.removeEventListener("abort", abort); };
      const finish = (e: Error) => { this.pending.delete(id); cleanup(); reject(e); };
      this.pending.set(id, { resolve: v => { cleanup(); resolve(v); }, reject: e => { cleanup(); reject(e); } });
      signal?.addEventListener("abort", abort, { once: true });
      try { this.send(type, id, payload); } catch (e) { finish(e as Error); }
    });
  }
  close() {
    for (const p of this.pending.values()) p.reject(new Error("connection closed"));
    this.pending.clear();
  }
}
