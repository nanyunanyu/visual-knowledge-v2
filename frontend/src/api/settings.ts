import { api } from "../api";

export interface CollectorSettings {
  policy: "open" | "strict";
  allow_private_hosts: boolean;
  resolution_mode: "any" | "720p" | "1080p" | "custom";
  max_image_mib: number;
  max_pages_per_run: number;
  custom_long_edge: number;
  custom_short_edge: number;
  prepare_timeout_minutes: number;
  prepare_model_timeout_seconds: number;
  prepare_max_repairs: number;
  verify_scope_target: number;
  verify_scope_limit: number;
  prepare_probe_limit: number;
  prepare_mapping_probe_limit: number;
  prepare_author_probe_limit: number;
  prepare_turn_limit: number;
  prepare_turns_per_loop: number;
  prepare_trial_limit: number;
}

export interface PromptTemplate {
  key: string;
  group: "vision" | "agent";
  title: string;
  description: string;
  value: string;
  is_custom: boolean;
}

export interface PromptSettings {
  items: PromptTemplate[];
  max_length: number;
}

interface Settings {
  collector: CollectorSettings;
  prompts: PromptSettings;
  sandbox: { available: boolean };
}

function post<T>(path: string, body: object) {
  return api<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export const getSettings = () => api<Settings>("/settings");
export const saveCollectorSettings = (settings: CollectorSettings) =>
  post<CollectorSettings>("/settings/collector", settings);
export const savePromptSettings = (prompts: Record<string, string>) =>
  post<PromptSettings>("/settings/prompts", { prompts });
export const resetPromptSettings = (key: string) =>
  post<PromptSettings>("/settings/prompts/reset", { key });
