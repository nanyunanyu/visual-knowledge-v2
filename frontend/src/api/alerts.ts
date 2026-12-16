/** Typed contracts for production rules, billing and usage reports. */
import { api } from "../api";

export type ProfileKind = "agent" | "vision" | "audit";
export interface ProductionAlertSettings {
  no_ingest_enabled: boolean;
  no_ingest_hours: number;
  token_without_ingest_enabled: boolean;
  token_without_ingest_threshold: number;
}
export interface TokenRate {
  input_price_per_million: number;
  output_price_per_million: number;
  cache_read_price_per_million: number | null;
  currency: string;
  price_source: string;
  price_fetched_at: string | null;
  reference_price: boolean;
}
export interface ModelRate extends TokenRate { provider: string; model: string }
export interface BillingSettings {
  currency: string;
  daily_budget: number | null;
  monthly_budget: number | null;
  rates: ModelRate[];
}
export interface ModelCandidate extends Omit<ModelRate, "provider" | "input_price_per_million" | "output_price_per_million"> {
  input_price_per_million: number | null;
  output_price_per_million: number | null;
  price_error: string;
}
export interface BillingCatalog { provider: string; models: ModelCandidate[]; catalog_warning?: string }
export interface UsageReportSettings {
  enabled: boolean;
  interval_minutes: number;
  selected_periods: ("today" | "month" | "total")[];
  next_run_at: string | null;
  smtp_ready: boolean;
  last_sent_at: string | null;
  last_delivery_id: number | null;
  last_status: "pending" | "sending" | "sent" | "failed" | "cancelled" | null;
  last_error: string;
  attempts: number;
}

function json(method: string, body: unknown): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}
export const getProductionAlertSettings = () => api<ProductionAlertSettings>("/alerts/rules-settings");
export const saveProductionAlertSettings = (value: ProductionAlertSettings) => api<ProductionAlertSettings>("/alerts/rules-settings", json("PUT", value));
export const getBillingSettings = () => api<BillingSettings>("/alerts/billing-settings");
export const saveBudgets = (value: Pick<BillingSettings, "daily_budget" | "monthly_budget">) =>
  api<BillingSettings>("/alerts/billing-settings", json("PATCH", value));
export const saveSharedRates = (value: Pick<BillingSettings, "currency" | "rates">) =>
  api<BillingSettings>("/alerts/billing-rates", json("PUT", value));
export const fetchBillingModels = (selector: { kind: ProfileKind } | { provider_id: string; model_id?: string }) =>
  api<BillingCatalog>("/alerts/billing-models", json("POST", selector));
export const getUsageReportSettings = () => api<UsageReportSettings>("/alerts/usage-reports/settings");
export const saveUsageReportSettings = (value: { enabled: boolean; interval_minutes: number; selected_periods: UsageReportSettings["selected_periods"]; next_run_at: string | null }) => api<UsageReportSettings>("/alerts/usage-reports/settings", json("PUT", value));
export const sendUsageReport = () => api<{ id: number; status: string }>("/alerts/usage-reports/send", { method: "POST" });
