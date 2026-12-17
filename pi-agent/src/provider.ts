import {
  createAssistantMessageEventStream, getCurrentSystemPrompt, getCurrentTools, contentText,
  type AssistantMessage, type Model, type Api, type TranscriptContext, type SimpleStreamOptions,
} from "@earendil-works/pi-ai";
import type { Peer } from "./protocol.js";
import { compactMappingProbes } from "./probe-context.js";

// Only this adapter knows the Python Responses-compatible transport. Pi owns the
// transcript, tool loop and warming. Python owns credentials, endpoint fallback and billing.
export function createProvider(peer: Peer, sessionKey: string, schema: Record<string, any>, schemaName: string, thinkingLevel = "high", modelTimeoutMs?: number) {
  const nativeOutputs = new Map<string, any[]>();
  const streamSimple = (model: Model<Api>, context: TranscriptContext, options?: SimpleStreamOptions) => {
    const stream = createAssistantMessageEventStream();
    const warm = options?.maxTokens === 1;
    const message: AssistantMessage = {
      role: "assistant", content: [], api: model.api, provider: model.provider, model: model.id,
      stopReason: "stop", timestamp: Date.now(),
      usage: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
        cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } },
    };
    void (async () => {
      try {
        stream.push({ type: "start", partial: message });
        const input: any[] = [];
        const system = getCurrentSystemPrompt(context.messages);
        const tools = getCurrentTools(context.messages);
        const isCompaction = tools.length === 0 && system.toLowerCase().includes("summarization assistant");
        if (system) input.push({ role: "system", content: system });
        for (const m of context.messages) {
          if (m.role === "system") continue;
          if (m.role === "user") input.push({ role: "user", content: contentText(m.content) });
          if (m.role === "toolResult") input.push({ type: "function_call_output", call_id: m.toolCallId, output: contentText(m.content) });
          if (m.role === "assistant") {
            const original = m.responseId && nativeOutputs.get(m.responseId);
            if (original) input.push(...original);
            else for (const part of m.content) {
              if (part.type === "text") input.push({ role: "assistant", content: part.text });
              if (part.type === "toolCall") input.push({ type: "function_call", call_id: part.id, name: part.name, arguments: JSON.stringify(part.arguments) });
            }
          }
        }
        if (schemaName === "site_manifest" || schemaName === "script_author") compactMappingProbes(input, model.contextWindow);
        const body = {
          model: model.id, input,
          tools: isCompaction ? [] : tools.map(t => ({ type: "function", name: t.name, description: t.description, parameters: t.parameters, strict: false })),
          tool_choice: isCompaction ? "none" : "auto", store: false, max_output_tokens: warm ? 1 : model.maxTokens,
          reasoning: { effort: thinkingLevel },
          ...(isCompaction ? {} : { text: { format: { type: "json_schema", name: schemaName, strict: true, schema } } }),
        };
        const result = await peer.request("model", { session_key: sessionKey, warm, body }, options?.signal, modelTimeoutMs);
        const output = result.output ?? [];
        message.responseId = result.id || crypto.randomUUID();
        // Preserve provider-native reasoning and signatures verbatim when replaying.
        // Warming outputs never enter the transcript or this map.
        if (!warm) nativeOutputs.set(message.responseId!, output);
        for (const item of output) {
          if (item.type === "function_call") {
            let args: Record<string, any> = {};
            let argumentsError: string | undefined;
            try { args = JSON.parse(item.arguments || "{}"); if (!args || Array.isArray(args) || typeof args !== "object") throw new Error(); }
            catch { argumentsError = "tool arguments must be a JSON object"; }
            message.content.push({ type: "toolCall", id: item.call_id, name: item.name, arguments: args, argumentsError });
          }
          if (item.type === "message") for (const part of item.content ?? []) {
            if (typeof part.text === "string") message.content.push({ type: "text", text: part.text });
          }
        }
        message.usage = result.pi_usage ?? message.usage;
        message.stopReason = result.status === "incomplete" ? "length" :
          message.content.some(p => p.type === "toolCall") ? "toolUse" : "stop";
        if (result.status === "failed" || result.status === "cancelled") throw new Error("provider request did not complete");
        stream.push({ type: "done", reason: message.stopReason as "stop" | "length" | "toolUse", message });
      } catch (e) {
        message.stopReason = options?.signal?.aborted ? "aborted" : "error";
        message.errorMessage = (e as Error).message;
        stream.push({ type: "error", reason: message.stopReason, error: message });
      }
    })();
    return stream;
  };
  return streamSimple;
}
