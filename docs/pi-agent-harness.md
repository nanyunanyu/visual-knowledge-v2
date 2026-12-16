# Pi agent harness migration

The Pi candidate runs as an isolated Node service (`pi-agent`) on the internal `agent_control` network. The Python collector remains authoritative for provider credentials, endpoint fallback, per-request billing, task budgets, lease fencing, evidence receipts, probe execution, and script verification. The Pi process has no database or sandbox-network access. Its only provider/tool path is the versioned WebSocket protocol in `backend/app/llm/pi_runner.py` and `pi-agent/src/protocol.ts`.

Agent sessions, model catalogs, credentials, settings, and resources are memory-only. Sessions are tied to one preparation task and stage, and are dropped on disconnect, provider configuration changes, or after 30 minutes. At most eight idle sessions remain. Built-in filesystem, shell, extension, MCP, and project-resource discovery are disabled. Collection tools are forwarded to Python, where the existing budget and evidence gates still apply.

`AGENT_HARNESS` defaults to `legacy`. Set it to `pi` only for controlled evaluation. Cache warming stays off unless an operator supplies a model-specific `agent.model_cache_ttl.<model>` (seconds), the existing billing catalog has a cache-read price, and `agent.model_cache_write_price.<model>` (per million tokens) is configured. Warm requests go through the ordinary Python provider client and are recorded under the `cache_warm` stage. The TTL and prices must be verified against the configured provider before enabling warming.

## Baseline and promotion gate

The historical 30-day baseline for provider `https://aiberm.com/v1`, model `gpt-6.1-terra`, was:

| Stage | Calls | Tasks | Weighted cache-read rate | Mean task cache-read rate | Task standard deviation |
| --- | ---: | ---: | ---: | ---: | ---: |
| Mapping | 149 | 35 | 51.11% | 43.92% | 20.28 pp |
| Authoring | 254 | 27 | 63.79% | 51.86% | 26.37 pp |

Tasks vary substantially, so compare Pi and legacy on the same task set and model configuration. Keep `legacy` as the default until each stage has at least 20 paired tasks, Pi improves the task-weighted cache-read rate by at least 5 percentage points with a 95% paired-bootstrap confidence interval above zero, total billed cost per completed task does not rise by more than 5%, and completion/verification rates are non-inferior. Include cache-warm tokens and spend in total cost. If provider usage does not report cached tokens or cache-warm charges, the result is inconclusive and the default must remain legacy. Revisit the numeric threshold after the paired baseline dataset is collected; do not infer a win from aggregate prompt-cache counters alone.

Run `npm --prefix pi-agent test`, `npm --prefix pi-agent run check`, and `backend/.venv/bin/python -m pytest -q backend/tests/test_pi_runner.py` for the adapter checks. A provider-backed paired run is required before changing the default.
