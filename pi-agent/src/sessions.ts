import {
  createAgentSession, ModelRuntime, SessionManager, SettingsManager,
  type AgentSession, type ToolDefinition,
} from "@earendil-works/pi-coding-agent";
import { InMemoryCredentialStore, InMemoryModelsStore, contentText, uuidv7 } from "@earendil-works/pi-ai";
import { createProvider } from "./provider.js";
import { memoryResources } from "./resources.js";
import type { Peer } from "./protocol.js";
import { unsafe } from "@earendil-works/pi-schema";

export const MAX_AGE_MS = 30 * 60 * 1000;
export const MAX_IDLE = 8;

export function contextBudget(window: number) {
  const maxTokens = Math.max(1, Math.min(16000, Math.floor(window / 4)));
  const reserveTokens = Math.max(maxTokens, Math.min(16384, Math.floor(window / 3)));
  const keepRecentTokens = Math.max(1, Math.min(20000, Math.floor((window - reserveTokens) / 2)));
  return { maxTokens, reserveTokens, keepRecentTokens };
}

interface Entry { session: AgentSession; owner: Peer; born: number; used: number; busy: boolean; fingerprint: string }
export class SessionPool {
  private entries = new Map<string, Entry>();
  constructor(private now = Date.now) {}
  async run(peer: Peer, p: Record<string, any>) {
    if (typeof p.session_key !== "string" || !p.session_key || typeof p.prompt !== "string" ||
        typeof p.fingerprint !== "string" || !Array.isArray(p.tools) || !p.schema || !p.model) throw new Error("invalid run");
    this.sweep();
    let entry = this.entries.get(p.session_key);
    if (entry && entry.owner !== peer) throw new Error("session belongs to another task");
    if (entry?.busy) throw new Error("session busy");
    if (entry && entry.fingerprint !== p.fingerprint) { this.drop(p.session_key); entry = undefined; }
    if (!entry) {
      const contextWindow = p.model.context_window;
      if (!Number.isSafeInteger(contextWindow) || contextWindow < 2) throw new Error("invalid context window");
      const { maxTokens, reserveTokens, keepRecentTokens } = contextBudget(contextWindow);
      const modelRuntime = await ModelRuntime.create({
        credentials: new InMemoryCredentialStore(), modelsStore: new InMemoryModelsStore(),
        modelsPath: null, refreshOnCreate: false, allowModelNetwork: false,
      });
      modelRuntime.registerProvider("workbench", {
        api: "openai-responses", apiKey: "python-managed", baseUrl: "http://python-transport.invalid/v1",
        streamSimple: createProvider(peer, p.session_key, p.schema, p.schema_name, p.thinking_level, p.model_rpc_timeout_ms),
        models: [{ id: p.model.id, name: p.model.id, reasoning: true, input: ["text"],
          contextWindow, maxTokens,
          cost: p.model.cost, promptCache: p.model.prompt_cache }],
      });
      const customTools: ToolDefinition[] = p.tools.map((t: any) => ({
        name: t.name, label: t.name, description: t.description, parameters: unsafe(t.parameters),
        executionMode: "sequential",
        execute: async (_id: string, args: any, signal: AbortSignal | undefined) => {
          try {
            const result = await peer.request("tool", { session_key: p.session_key, name: t.name, args }, signal);
            return { content: [{ type: "text" as const, text: JSON.stringify(result) }], details: result };
          } catch (error) {
            const result = { error: error instanceof Error ? error.message : "tool failed" };
            return { content: [{ type: "text" as const, text: JSON.stringify(result) }], details: result, isError: true };
          }
        },
      }));
      const { session } = await createAgentSession({
        cwd: process.cwd(), agentDir: "/tmp/pi-disabled", modelRuntime,
        model: modelRuntime.getModel("workbench", p.model.id)!, thinkingLevel: p.thinking_level,
        noTools: "builtin", tools: customTools.map(t => t.name), customTools,
        resourceLoader: memoryResources(p.system_prompt), sessionManager: SessionManager.inMemory(),
        settingsManager: SettingsManager.inMemory({ cacheWarming: p.model.prompt_cache ? "idle" : "off",
          compaction: { enabled: true, reserveTokens, keepRecentTokens },
          retry: { enabled: false, provider: { maxRetries: 0 } } }),
      });
      entry = { session, owner: peer, born: this.now(), used: this.now(), busy: false, fingerprint: p.fingerprint };
      this.entries.set(p.session_key, entry);
    }
    entry.busy = true;
    try {
      let turns = 0;
      const unsubscribe = entry.session.subscribe(event => {
        if (event.type === "turn_start") {
          turns++;
          try { peer.send("event", uuidv7(), { session_key: p.session_key, turn: turns, max_turns: Math.min(Number(p.max_turns) || 22, 120) }); } catch {}
          if (turns > Math.min(Number(p.max_turns) || 22, 120)) void entry!.session.abort();
        }
      });
      try { await entry.session.prompt(p.prompt, { expandPromptTemplates: false }); }
      finally { unsubscribe(); }
      const message = entry.session.agent.state.messages.filter(m => m.role === "assistant").at(-1);
      if (!message || message.role !== "assistant" || ["error", "aborted", "length"].includes(message.stopReason)) {
        throw new Error(message?.role === "assistant" ? message.errorMessage || message.stopReason : "no assistant result");
      }
      return { text: contentText(message.content), warming: entry.session.cacheWarmingStatus };
    } finally { entry.busy = false; entry.used = this.now(); this.sweep(); }
  }
  drop(key: string) {
    const e = this.entries.get(key);
    if (!e) return;
    this.entries.delete(key);
    void e.session.abort().catch(() => {});
    e.session.dispose();
  }
  close(peer: Peer) { for (const [key, e] of this.entries) if (e.owner === peer) this.drop(key); }
  cancel(peer: Peer, key: string) { const e = this.entries.get(key); if (e?.owner === peer) void e.session.abort(); }
  invalidate(peer: Peer, key: string) { const e = this.entries.get(key); if (e?.owner === peer) this.drop(key); }
  sweep() {
    const idle = [...this.entries].filter(([, e]) => !e.busy).sort((a, b) => a[1].used - b[1].used);
    for (const [key, e] of idle) if (this.now() - e.born >= MAX_AGE_MS) this.drop(key);
    const remaining = idle.filter(([key]) => this.entries.has(key));
    for (const [key] of remaining.slice(0, Math.max(0, remaining.length - MAX_IDLE))) this.drop(key);
  }
  dispose() { for (const key of this.entries.keys()) this.drop(key); }
}
