/** Typed API client, label dictionaries, and toast helpers. */
import { ref } from "vue";

export type Data = Record<string, any>;

export const SITE_STATUS_META: Record<string, { label: string; tone: string }> = {
  discovered: { label: "待盘点", tone: "slate" },
  mapped: { label: "待编脚本", tone: "slate" },
  script_ready: { label: "脚本就绪", tone: "sky" },
  collecting: { label: "采集中", tone: "amber" },
  partial: { label: "断点待续采", tone: "orange" },
  suspect_incomplete: { label: "疑似漏采", tone: "rose" },
  exhausted: { label: "已采尽", tone: "emerald" },
  blocked: { label: "受阻", tone: "red" },
};

export const SCOPE_STATUS_META: Record<string, { label: string; tone: string }> = {
  pending: { label: "待采集", tone: "slate" },
  collecting: { label: "采集中", tone: "amber" },
  partial: { label: "断点未完", tone: "orange" },
  exhausted: { label: "已采尽", tone: "emerald" },
  failed: { label: "失败", tone: "red" },
  skipped: { label: "已跳过", tone: "slate" },
};

export const AI_STATE_META: Record<string, { label: string; tone: string }> = {
  raw_collected: { label: "纯采入库·待加工", tone: "slate" },
  recognition_pending: { label: "待识图初筛", tone: "sky" },
  recognition_running: { label: "初筛中", tone: "amber" },
  recognition_failed: { label: "初筛失败", tone: "red" },
  unrelated: { label: "与学科无关", tone: "slate" },
  uncertain: { label: "不足以生成知识点", tone: "orange" },
  generation_pending: { label: "待生成解析", tone: "sky" },
  generation_running: { label: "生成中", tone: "amber" },
  generation_failed: { label: "生成失败", tone: "red" },
  generated: { label: "已生成·待审", tone: "indigo" },
  audit_running: { label: "模型审核中", tone: "amber" },
  audit_passed: { label: "模型审核通过", tone: "emerald" },
  audit_blocked: { label: "模型发现阻断项", tone: "rose" },
  audit_failed: { label: "审核异常", tone: "red" },
  not_applicable: { label: "手动/导入数据", tone: "slate" },
};

export const AUDIT_STATUS_META: Record<string, { label: string; tone: string }> = {
  pending: { label: "未审核", tone: "slate" },
  running: { label: "审核中", tone: "amber" },
  passed: { label: "审核通过", tone: "emerald" },
  blocked: { label: "存在阻断项", tone: "rose" },
  failed: { label: "审核失败", tone: "red" },
};

export const SITE_JOB_KIND_META: Record<string, { label: string; tone: string }> = {
  site_map: { label: "AI 结构盘点", tone: "sky" },
  site_author: { label: "AI 编写脚本", tone: "sky" },
  site_verify: { label: "采集器复验", tone: "sky" },
  site_collect: { label: "站点采集", tone: "amber" },
};

export const JOB_STATUS_META: Record<string, { label: string; tone: string }> = {
  queued: { label: "排队中", tone: "slate" },
  running: { label: "运行中", tone: "amber" },
  completed: { label: "已完成", tone: "emerald" },
  failed: { label: "失败", tone: "red" },
  cancelled: { label: "已取消", tone: "slate" },
};

export function formatJobProgress(job?: Data | null): string {
  if (!job) return "";
  if (job.status === "queued") return "已进入队列，等待采集 Worker 接单...";
  const detail = String(job.progress?.detail || "").trim();
  if (detail) return detail;
  if (job.kind === "site_map") return "正在分析站点结构与分页...";
  if (job.kind === "site_author") return "正在生成并验证采集脚本...";
  return "任务运行中...";
}

export async function api<T = Data>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api/v1${path}`, init);
  if (!res.ok) {
    let detail = `请求失败 (${res.status})`;
    try {
      const body = await res.json();
      if (body?.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      const txt = await res.text().catch(() => "");
      if (txt) detail = txt.slice(0, 300);
    }
    throw new Error(detail);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export function fmtDate(value?: string | null): string {
  if (!value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function fmtBytes(bytes: number): string {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let idx = 0;
  let val = bytes;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${val >= 10 || idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`;
}

export interface ToastItem {
  id: number;
  type: "success" | "error" | "info";
  text: string;
}

export const toasts = ref<ToastItem[]>([]);
let nextToastId = 1;

export function notify(type: ToastItem["type"], text: string, duration = 3800) {
  const id = nextToastId++;
  toasts.value.push({ id, type, text });
  window.setTimeout(() => {
    toasts.value = toasts.value.filter((t) => t.id !== id);
  }, duration);
}

export const toast = {
  success: (text: string) => notify("success", text),
  error: (text: string) => notify("error", text, 5200),
  info: (text: string) => notify("info", text),
};

export interface PreparationReportSummary {
  id: string; job_id: string; adapter_id: string | null; status: string;
  created_at: string; updated_at: string; elapsed_seconds: number; stop_reason: string;
}
export interface ScopeVerificationResult {
  scope_key: string; label?: string; entry_url: string; passed: boolean; issues: string[];
  completion?: string; run1_items?: number; run2_items?: number; valid_sample_count?: number;
  cursor_resume_check?: { tested: boolean; passed: boolean; reason: string };
}
export interface PreparationReport {
  batch?: number; reused_scopes?: number; resume_report_id?: string;
  first_trial?: { seconds?: number; probes?: number };
  phase_seconds?: Record<string, number>;
  stage_usage?: Record<string, {calls: number; input: number; cached: number; output: number}>;
  id: string; status: string; adapter_id: string | null; job_id: string;
  schema_version: number; elapsed_seconds: number; stop_reason: string; phase?: string;
  config: Record<string, number | string | boolean>; budget: Record<string, number>;
  verification?: { total_scopes: number; selected_scopes: number; verified_scopes?: number;
    scope_results: ScopeVerificationResult[]; pending_scope_keys?: string[]; untested_scopes?: string[]; issues?: string[] };
  receipts: { id: string; stage: string; kind: string; url: string; final_url: string;
    status: number; image_count: number; facts?: { count?: number; error?: string }; error?: string }[];
  usage?: { input_tokens: number | null; output_tokens: number | null; cost: string | null; unknown_calls: number | null };
}
