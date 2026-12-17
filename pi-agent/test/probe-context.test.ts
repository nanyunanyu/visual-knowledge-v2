import assert from "node:assert/strict";
import test from "node:test";
import { compactMappingProbes } from "../src/probe-context.js";

test("appending probes preserves the previous request prefix between batched compactions", () => {
  const transcript = [];
  let previous: string[] = [];
  let rewrites = 0;
  for (let i = 0; i < 36; i++) {
    const probe = {
      status: 200, evidence_id: "receipt-" + i, url: "https://example.org/" + i,
      links: Array.from({ length: 80 }, (_, j) => ({ url: "https://example.org/chapter/" + j, text: "chapter".repeat(8) })),
      images: Array(32).fill({ alt: "art".repeat(80) }), html_digest: "x".repeat(12000),
      extracted: { count: 32, items: [{ record_id: "id" }], next_urls: ["?page=2"] },
    };
    transcript.push({ type: "function_call_output", call_id: String(i), output: JSON.stringify(probe) });
    // As in the provider, rebuild the request from the original transcript on every turn.
    const request = structuredClone(transcript);
    compactMappingProbes(request, 272000);
    const outputs = request.map(item => item.output);
    if (previous.some((output, j) => output !== outputs[j])) rewrites++;
    assert.ok(outputs.reduce((sum, output) => sum + Buffer.byteLength(output), 0) <= 128 * 1024);
    assert.deepEqual(JSON.parse(outputs.at(-1)!).extracted.next_urls, ["?page=2"]);
    assert.equal(JSON.parse(outputs[0]).image_count, 32);
    previous = outputs;
  }
  assert.ok(rewrites <= 3, `rewrote the prefix on ${rewrites} turns`);
});

test("mapping retains evidence and recent pagination while bounding large probe histories", () => {
  const probes = Array.from({ length: 27 }, (_, i) => ({
    type: "function_call_output", call_id: String(i),
    output: JSON.stringify({
      evidence_id: "receipt-" + i, status: 200, probes_remaining: 40 - i,
      url: "https://example.org/" + i, html_digest: "教材".repeat(9000),
      links: [...Array(80).fill({ text: "chapter" }), { url: "?page=2" }],
      extracted: { count: 500, next_urls: ["?page=2"], items: Array(500).fill({ record_id: "id" }) },
    }),
  }));
  const native = { type: "function_call", call_id: "0", arguments: "{}" };
  const error = { type: "function_call_output", call_id: "failed", output: '{"error":"unavailable"}' };
  compactMappingProbes([native, ...probes, error], 272000);
  assert.ok(probes.reduce((size, p) => size + Buffer.byteLength(p.output), 0) <= 128 * 1024);
  probes.forEach((p, i) => {
    const result = JSON.parse(p.output);
    assert.equal(p.call_id, String(i));
    assert.equal(result.evidence_id, "receipt-" + i);
    assert.equal(result.status, 200);
    assert.equal(result.extracted_count, 500);
  });
  const recent = JSON.parse(probes.at(-1)!.output);
  assert.equal(recent.links.at(-1).url, "?page=2");
  assert.deepEqual(recent.extracted.next_urls, ["?page=2"]);
  assert.equal(recent.probes_remaining, 14);
  assert.equal(native.arguments, "{}");
  assert.equal(error.output, '{"error":"unavailable"}');
});
