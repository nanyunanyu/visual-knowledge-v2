import { api } from "../api";

export type CallStatus = "started" | "succeeded" | "failed" | "interrupted" | "incomplete";
export interface ModelCall {
  id: number;
  logical_call_id: string;
  attempt_no: number;
  parent_call_id: number | null;
  attempt_count: number;
  provider: string;
  provider_connection_id: string | null;
  provider_connection_name: string | null;
  model: string;
  endpoint: string;
  action: string;
  stage: string;
  site_id: string;
  site_name: string | null;
  asset_id: string;
  job_id: string;
  status: CallStatus;
  started_at: string;
  finished_at: string | null;
  duration_ms: number | null;
  http_status: number | null;
  input_tokens: number;
  cache_read_tokens: number;
  output_tokens: number;
  usage_known: boolean;
  cost: string | null;
  currency: string;
}
export interface ModelCallDetail extends ModelCall {
  has_request_body: boolean;
  has_response_body: boolean;
  request_payload: Record<string, unknown>;
  response_payload: Record<string, unknown>;
  raw_response: string;
  error_type: string;
  error_detail: string;
  image_metadata: { mime_type: string; size_bytes: number; sha256: string; asset_id: string; storage_key: string }[];
  input_price_per_million: string | null;
  cache_read_price_per_million: string | null;
  output_price_per_million: string | null;
  attempts: ModelCall[];
}
export interface CallFilters {
  start: string;
  end: string;
  provider: string;
  provider_connection_id: string;
  model: string;
  stage: string;
  status: string;
  site_id: string;
  q: string;
}
export interface FilterOptions {
  providers: string[];
  connections: { id: string; name: string }[];
  models: string[];
  stages: string[];
  sites: { id: string; name: string }[];
}
export const listModelCalls = (filters: CallFilters, page: number, pageSize: number, order = "desc") => {
  const params = new URLSearchParams({ limit: String(pageSize), offset: String((page - 1) * pageSize), order });
  for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value);
  return api<{ items: ModelCall[]; total: number }>(`/model-calls?${params}`);
};
export const getModelCall = (id: number) => api<ModelCallDetail>(`/model-calls/${id}`);
export const getCallFilterOptions = () => api<FilterOptions>("/model-calls/filters");
export const callStatus: Record<CallStatus, { label: string; tone: string }> = {
  started: { label: "进行中 / 可能中断", tone: "amber" },
  succeeded: { label: "成功", tone: "emerald" },
  failed: { label: "失败", tone: "rose" },
  interrupted: { label: "已中断", tone: "orange" },
  incomplete: { label: "响应未完成", tone: "orange" },
};
export function stageLabel(stage: string) {
  return ({ recognition: "视觉初筛", generation: "知识点生成", audit: "模型审核", audit_fix: "审核修正",
    site_map: "站点盘点", site_author: "脚本编写", source_import: "来源导入", unattributed: "未归属",
    connection_test_agent: "Agent 连接测试", connection_test_main: "主 Agent 测试", connection_test_sub: "子 Agent 测试", connection_test_vision: "视觉连接测试", connection_test_audit: "审核连接测试",
  } as Record<string, string>)[stage] || stage;
}
export const callDate = (value: string | null) => value ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false }) : "—";
export const callDuration = (value: number | null) => value === null ? "—" : value < 1000 ? `${value} ms` : `${(value / 1000).toFixed(2)} s`;
export const callCost = (call: ModelCall) => call.cost === null ? "未知" : `${call.cost} ${call.currency}`;
