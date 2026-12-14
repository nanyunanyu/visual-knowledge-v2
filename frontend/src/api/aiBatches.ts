import { api } from "../api";

export interface AiBatch {
  id: string;
  mode: string;
  status: string;
  site_id: string | null;
  total: number;
  processed: number;
  succeeded: number;
  unrelated: number;
  uncertain: number;
  audit_passed: number;
  audit_blocked: number;
  failed: number;
  skipped: number;
  error: string;
  created_at: string | null;
  updated_at: string | null;
}

export interface AiBatchItem {
  asset_id: string;
  status: string;
  result_state: string;
  detail: string;
  filename: string;
  image_url: string;
  asset_exists: boolean;
  created_at: string | null;
  updated_at: string | null;
}

export interface AiBatchPage {
  items: AiBatch[];
  total: number;
  limit: number;
  offset: number;
}

export interface AiBatchDetailPage {
  batch: AiBatch;
  items: AiBatchItem[];
  total: number;
  limit: number;
  offset: number;
}

export function listAiBatches(limit = 20, offset = 0) {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  return api<AiBatchPage>(`/assets/ai/jobs?${params}`);
}

export function getAiBatch(id: string, limit = 50, offset = 0) {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  return api<AiBatchDetailPage>(`/assets/ai/jobs/${encodeURIComponent(id)}?${params}`);
}
