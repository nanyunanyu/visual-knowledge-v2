import { api } from "../api";

export interface SiteFilters {
  q: string;
  status: string;
  category: string;
  coverageOnly: boolean;
}

export interface SitesQuery extends SiteFilters {
  page: number;
  pageSize: number;
}

export interface SiteJob {
  id: string;
  kind: string;
  status: string;
  total: number;
  processed: number;
  updated_at: string;
  error?: string;
  progress?: { detail?: string };
}

export interface SiteListRow {
  id: string;
  name: string;
  entry_url: string;
  canonical_url?: string;
  collection_status: string;
  access_policy: string;
  access_block_reason?: string;
  needs_coverage_check: boolean;
  exhaustion_reason?: string;
  scope_stats: { exhausted: number; total: number; partial: number };
  ingested_count: number;
  discovered_count: number;
  estimated_total: number;
  active_adapter: { enabled: boolean; created_at: string } | null;
  active_job: SiteJob | null;
  active_run: { status: string } | null;
  latest_prep_job: SiteJob | null;
  last_run_at?: string;
  last_error?: string;
}

export interface SitesList {
  items: SiteListRow[];
  total: number;
  categories: string[];
  status_counts: Record<string, number>;
  filter_status_counts: Record<string, number>;
}

export type SiteAction = "map" | "author" | "collect";
export type SiteBulkAction = "queue_collect" | "queue_map_and_author" | "enable_ai" | "disable_ai" | "enable_schedule";
type ResumeFilters = Pick<SiteFilters, "q" | "category" | "coverageOnly">;

export interface ResumePreview {
  count: number;
  site_ids: string[];
}

export interface SiteCreateInput {
  name: string;
  entry_url: string;
  disciplines: string[];
  estimated_total: number;
  auto_process_ai: boolean;
}

function filterParams(filters: ResumeFilters) {
  return {
    q: filters.q.trim(),
    category: filters.category,
    ...(filters.coverageOnly ? { needs_coverage_check: "true" } : {}),
  };
}

function post<T>(path: string, body?: object) {
  return api<T>(path, {
    method: "POST",
    ...(body && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  });
}

export function listSites(query: SitesQuery, signal: AbortSignal) {
  const params = new URLSearchParams({
    ...filterParams(query),
    status: query.status,
    limit: String(query.pageSize),
    offset: String((query.page - 1) * query.pageSize),
  });
  return api<SitesList>(`/sites?${params}`, { signal });
}

export function previewSiteResumes(filters: ResumeFilters, signal: AbortSignal) {
  return api<ResumePreview>(`/sites/resume-partial/preview?${new URLSearchParams(filterParams(filters))}`, { signal });
}

export function resumeSites(filters: ResumeFilters, siteIds: string[]) {
  return post<{ queued: number; skipped: { site_id: string; reason: string }[] }>("/sites/resume-partial", {
    q: filters.q.trim(),
    category: filters.category,
    needs_coverage_check: filters.coverageOnly || undefined,
    site_ids: siteIds,
  });
}

export function createSite(input: SiteCreateInput) {
  return post<{ name: string }>("/sites", input);
}

export function importSiteUrls(text: string) {
  return post("/sites/imports/text", { text });
}

export function importSiteFiles(files: FileList) {
  const form = new FormData();
  for (const file of Array.from(files)) form.append("files", file);
  return api<{ items: unknown[]; rejected: unknown[] }>("/sites/imports", { method: "POST", body: form });
}

export function queueSiteAction(id: string, action: SiteAction) {
  return post(`/sites/${encodeURIComponent(id)}/${action}`);
}

export function cancelSiteJob(id: string) {
  return post(`/jobs/${encodeURIComponent(id)}/cancel`);
}

export function runSiteBulkAction(ids: string[], action: SiteBulkAction) {
  return post<{ updated: number; queued: unknown[]; skipped: unknown[] }>("/sites/bulk", {
    site_ids: ids,
    action,
  });
}
