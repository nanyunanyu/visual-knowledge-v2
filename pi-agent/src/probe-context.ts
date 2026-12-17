// Summarize outgoing probe results. Keep the transcript and the
// original probe receipts intact for later verification.
export function compactMappingProbes(input: Record<string, any>[], contextWindow: number) {
  const budget = Math.min(128 * 1024, contextWindow * 2);
  const limit = Math.max(512, Math.min(8192, Math.floor(budget / 4)));
  const history: { item: Record<string, any>; probe: Record<string, any> }[] = [];
  let used = 0;
  let oldest = 0;
  // Replay in chronological order. Later results must not change the byte
  // allowance of earlier ones, or each turn invalidates the cached prefix.
  for (const item of input) {
    if (item.type !== "function_call_output" || typeof item.output !== "string") continue;
    let probe;
    try { probe = JSON.parse(item.output); } catch { probe = null; }
    if (probe?.evidence_id && Buffer.byteLength(item.output) > 512) {
      history.push({ item, probe });
      if (Buffer.byteLength(item.output) > limit) item.output = summarizeProbe(probe, limit);
    }
    used += Buffer.byteLength(item.output);
    if (used <= budget) continue;

    // Make room for several future turns at once. Always summarize the original
    // probe so counts and evidence are preserved even after a second reduction.
    while (used > budget / 2 && oldest < history.length) {
      const entry = history[oldest++];
      const summary = summarizeProbe(entry.probe, 512);
      if (Buffer.byteLength(summary) >= Buffer.byteLength(entry.item.output)) continue;
      used -= Buffer.byteLength(entry.item.output) - Buffer.byteLength(summary);
      entry.item.output = summary;
    }
  }
}

function summarizeProbe(probe: Record<string, any>, limit: number) {
  const { evidence_id, status, probes_remaining, content_type, cached, images, links, extracted } = probe;
  const summary: Record<string, any> = {
    evidence_id, status, probes_remaining, content_type, cached, sampled: true,
    image_count: images?.length, link_count: links?.length, extracted_count: extracted?.count,
  };
  // Omit oversized fields whole so an incomplete URL cannot be reused as evidence.
  function include(key: string, value: unknown) {
    if (value === undefined) return;
    summary[key] = value;
    if (Buffer.byteLength(JSON.stringify(summary)) > limit) delete summary[key];
  }
  include("guidance", probe.guidance);
  include("url", probe.url);
  include("error", probe.error);
  if (extracted) {
    const { items, ...facts } = extracted;
    include("extracted", facts);
    if (items?.length) include("item_samples", items.slice(0, 3));
  }
  for (const key of ["title", "final_url", "image_info", "canonical_url", "license_url", "total_hints", "actions"]) {
    include(key, probe[key]);
  }
  for (const key of ["json_preview", "html_digest", "bodyDigest", "text_preview"]) {
    include(key, probe[key]?.slice(0, Math.min(2400, Math.floor(limit / 5))));
  }
  for (const key of ["images", "links", "controls", "xhr_requests", "meta_images", "embedded_scripts", "embeddedScripts"]) {
    const rows = probe[key];
    if (!Array.isArray(rows) || !rows.length) continue;
    // Pagination and end-of-list controls are often the last links on a page.
    for (let count = key === "links" ? 16 : 3; count >= 1; count = Math.floor(count / 2)) {
      include(key, rows.length > count * 2 ? [...rows.slice(0, count), ...rows.slice(-count)] : rows);
      if (summary[key]) break;
    }
    if (!summary[key]) include(key, rows.slice(-1));
  }
  include("json_shape", probe.json_shape);
  return JSON.stringify(summary);
}
