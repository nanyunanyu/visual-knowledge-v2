import { api } from "../api";
import type { ModelRate, TokenRate } from "./alerts";

export const roles = ["main", "sub", "vision", "audit"] as const;
export type ModelRole = typeof roles[number];
export type Effort = "minimal" | "low" | "medium" | "high" | "xhigh";
export type Modality = "text" | "image";
export type ModelType = "chat" | "image" | "embedding";

export interface ModelDetails {
  upstream_id: string;
  name: string;
  model_type: ModelType;
  input_modalities: Modality[] | null;
  output_modalities: Modality[] | null;
  image_input: boolean | null;
  tools: boolean | null;
  reasoning: boolean | null;
  context_length: number | null;
}

export interface ProviderConnection {
  id: string;
  name: string;
  base_url: string;
  api_key_configured: boolean;
  enabled: boolean;
  models: (ModelDetails & { id: string })[];
}

export interface BindingStatus {
  model_id: string | null;
  provider_id: string | null;
  upstream_id: string;
  reasoning_effort: Effort;
  follows_vision: boolean;
  inherits_effort: boolean;
  legacy: boolean;
  configured: boolean;
  check: {
    checked_at: string;
    ok: boolean;
    protocols: ("responses" | "chat_completions")[];
    message: string;
  } | null;
}

export interface ModelSettings {
  revision: number;
  providers: ProviderConnection[];
  bindings: Record<ModelRole, BindingStatus>;
}

const root = "/settings/llm";

function json(method: string, body?: unknown): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

function providerPath(id: string) {
  return `${root}/providers/${encodeURIComponent(id)}`;
}

export const loadModelSettings = () => api<ModelSettings>(root);
export const saveConnection = (
  id: string | null, revision: number,
  changes: { name?: string; base_url?: string; api_key?: string; clear_api_key?: boolean; enabled?: boolean },
) => api<ModelSettings & { saved_provider_id: string }>(
  id ? providerPath(id) : `${root}/providers`, json(id ? "PATCH" : "POST", { revision, ...changes }),
);
export const removeConnection = (id: string, revision: number) =>
  api<ModelSettings>(providerPath(id), json("DELETE", { revision }));
export const fetchConnectionCatalog = (id: string) =>
  api<{ models: ModelDetails[]; revision: number }>(`${providerPath(id)}/catalog`, json("POST"));
export const saveConnectionModels = (id: string, revision: number, add: ModelDetails[], remove: string[] = []) =>
  api<ModelSettings>(`${providerPath(id)}/models`, json("PUT", { revision, add, remove }));
export const saveTaskBinding = (role: ModelRole, revision: number, model_id: string | null, reasoning_effort: Effort | null) =>
  api<ModelSettings>(`${root}/bindings/${role}`, json("PUT", { revision, model_id, reasoning_effort }));
export const checkTaskModel = (role: ModelRole, revision: number) =>
  api<ModelSettings>(`${root}/checks/${role}`, json("POST", { revision }));

export interface ConnectionRate extends TokenRate {
  provider_id: string;
  provider_name: string;
  model_id: string;
  model: string;
}

export interface ConnectionRateStatus {
  revision: number;
  currency: string;
  source: "connection" | "shared" | "unpriced";
  connection_rate: ConnectionRate | null;
  shared_rate: ModelRate | null;
}

function ratePath(provider: string, model: string) {
  return `${root}/rates/${encodeURIComponent(provider)}/${encodeURIComponent(model)}`;
}

export const listConnectionRates = () =>
  api<{ revision: number; currency: string; rates: (ConnectionRate & { attached: boolean })[] }>(`${root}/rates`);
export const getConnectionRate = (provider: string, model: string) =>
  api<ConnectionRateStatus>(ratePath(provider, model));
export const saveConnectionRate = (provider: string, model: string, revision: number, rate: TokenRate) =>
  api<ConnectionRateStatus>(ratePath(provider, model), json("PUT", { revision, ...rate }));
export const deleteConnectionRate = (provider: string, model: string, revision: number) =>
  api<void>(ratePath(provider, model), json("DELETE", { revision }));
