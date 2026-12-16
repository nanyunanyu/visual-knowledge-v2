import test from "node:test";
import assert from "node:assert/strict";
import { MAX_FRAME_BYTES, parseFrame, Peer } from "../src/protocol.js";

test("protocol rejects unsupported and malformed frames", () => {
  assert.throws(() => parseFrame(JSON.stringify({ v: 2, type: "run", id: "x", payload: {} })));
  assert.throws(() => parseFrame(JSON.stringify({ v: 1, type: "run", id: "x", payload: [] })));
  assert.throws(() => parseFrame("x".repeat(MAX_FRAME_BYTES + 1)));
  assert.deepEqual(parseFrame(JSON.stringify({ v: 1, type: "run", id: "x", payload: {} })).payload, {});
});

test("peer correlates replies and rejects outstanding calls on close", async () => {
  const sent: string[] = [];
  const socket: any = { readyState: 1, send: (s: string) => sent.push(s) };
  const peer = new Peer(socket);
  const pending = peer.request("model", { model: "m" });
  const call = JSON.parse(sent[0]);
  peer.accept(parseFrame(JSON.stringify({ v: 1, type: "reply", id: call.id, payload: { result: { ok: true } } })));
  assert.deepEqual(await pending, { ok: true });
  const abandoned = peer.request("tool", {});
  peer.close();
  await assert.rejects(abandoned, /connection closed/);
});
