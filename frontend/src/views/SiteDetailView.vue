<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { AlertCircle, ArrowLeft, CheckCircle2, Loader2, Play, RotateCcw, Save, Sparkles, Terminal } from "lucide-vue-next";
import { api, fmtDate, formatJobProgress, JOB_STATUS_META, SCOPE_STATUS_META, SITE_JOB_KIND_META, SITE_STATUS_META, toast, type Data } from "../api";
import PreparationReportPanel from "../components/PreparationReportPanel.vue";
import AppDialog from "../components/ui/AppDialog.vue";
import DataTableContainer from "../components/ui/DataTableContainer.vue";
import FunnelBar from "../components/ui/FunnelBar.vue";
import StatusBadge from "../components/ui/StatusBadge.vue";
import { useClientPagination } from "../composables/usePagination";
import { useSitesListReturn } from "../composables/useSitesListLocation";

const route = useRoute();
const router = useRouter();
const sitesListReturn = useSitesListReturn();
const siteId = computed(() => String(route.params.id || ""));

const site = ref<Data | null>(null);
const methodLabels: Record<string,string> = {download: "原图下载", browser_download: "浏览器下载", svg: "SVG 转换", inline_svg: "内联 SVG", element_screenshot: "元素截图"};
const activeTab = ref<"scopes" | "script" | "reports" | "runs">("scopes");
const loading = ref(true);
const busy = ref(false);

const selectedAdapterId = ref<string>("");
const codeDraft = ref("");
const strategyDraft = ref("");
const dryRunReport = ref<Data | null>(null);
const dryRunning = ref(false);

const scopeModal = ref(false);
const newScope = ref({ scope_key: "", label: "", entry_url: "", estimated_items: 0 });
const runLimitModal = ref(false);
const runTargetImages = ref(0);
const runMaxPages = ref(0);

const credsModal = ref(false);
const credsCookies = ref("");
const credsHeadersJson = ref("{}");

let pollTimer: number | undefined;
let disposed = false;
let lastWatchedJob: { id: string; kind: string } | null = null;

const AUTHOR_STAGES = [
  { key: "queue", label: "排队等待" },
  { key: "restore", label: "恢复进度" },
  { key: "mapping", label: "抽样探测" },
  { key: "authoring", label: "编写与试跑" },
  { key: "verify_run1", label: "独立验收" },
  { key: "expansion", label: "分批补验" },
  { key: "saving", label: "保存结果" },
];

const MAP_STAGES = [
  { key: "queue", label: "排队等待" },
  { key: "probe", label: "探测规范入口" },
  { key: "mapping", label: "Agent 分析结构" },
  { key: "saving", label: "保存采集域" },
];

const activeJob = computed<Data | null>(() => site.value?.active_job || null);

const scopesPagination = useClientPagination<Data>(
  computed(() => (site.value?.scopes || []) as Data[]),
  20,
);
const prepJobsPagination = useClientPagination<Data>(
  computed(() => (site.value?.prep_jobs || []) as Data[]),
  10,
);
const runsPagination = useClientPagination<Data>(
  computed(() => (site.value?.runs || []) as Data[]),
  20,
);

const prepFailure = computed<Data | null>(() => {
  if (activeJob.value || !site.value) return null;
  const latestPrep = site.value.latest_prep_job as Data | null | undefined;
  if (!latestPrep || latestPrep.status !== "failed") return null;
  const adapters = (site.value.adapters || []) as Data[];
  const activeAdapter = adapters.find((a) => a.id === site.value?.active_adapter_id) || adapters[0];
  if (activeAdapter && latestPrep.updated_at < activeAdapter.created_at) return null;
  return latestPrep;
});

const activeScopes = computed(() => site.value?.adapters?.find((a: Data) => a.id === site.value?.active_adapter_id)?.verified_scopes);
const canHandoff = computed(() => activeJob.value?.kind === "site_author" &&
  activeJob.value?.progress?.stage === "expansion" && activeJob.value?.progress?.meta?.adapter_id &&
  activeJob.value.progress.meta.adapter_id === site.value?.active_adapter_id);
const handoffJob = ref("");
const selectedScopes = ref<string[]>([]);
const availableScopes = computed(() => (site.value?.scopes || []).filter((s: Data) =>
  ["pending", "partial", "failed"].includes(s.status) && activeScopes.value?.[s.scope_key] === s.entry_url));
const activeVersion = computed(() => site.value?.adapters?.find((a: Data) => a.id === site.value?.active_adapter_id));
const latest = computed(() => site.value?.latest_report);
const trials = computed<Data[]>(() => latest.value?.trial_results || []);
const failureHelp = computed(() => {
  const reason = String(site.value?.access_block_reason || prepFailure.value?.error || site.value?.last_error || "");
  if (site.value?.access_block_reason) return "访问受限，请检查站点凭据";
  if (/模型|Pi Agent/.test(reason)) return "模型连接异常，请检查模型服务后续编";
  if (/预算|上限/.test(reason)) return latest.value?.adapter_id
    ? "已保存候选脚本，续编时会先复核已有样本。"
    : "已保存探测进度，尚未生成脚本。可继续编写。";
  if (/SVG|JPEG|PNG|图片格式/.test(reason)) return "原图格式待核查，续编时可使用 SVG 转换或浏览器元素采集";
  if (/分页|游标|断点/.test(reason)) return "分页或断点验证未通过，请检查续采结果";
  if (/证据|来源/.test(reason)) return "图片来源待核实，请查看探测报告";
  if (/TLS|SSL|连接|超时/.test(reason)) return "站点连接异常，请在网络恢复后重试";
  return reason.slice(0, 85);
});

function openCandidate() {
  syncEditor(site.value?.adapters?.find((a: Data) => a.id === latest.value?.adapter_id));
  activeTab.value = "script";
}

async function switchVersion() {
  const report = selectedAdapter.value?.verification_report;
  if (!report || !window.confirm("确认切换到此版本？可采集栏目为 " + report.allowed_scope_keys.join("、") + "。其他栏目将暂停，原有断点保留。")) return;
  try {
    await api("/sites/" + siteId.value + "/adapters/" + selectedAdapterId.value + "/activate", { method: "POST" });
    await load(true);
    toast.success("已切换活动版本");
  } catch (e) { toast.error((e as Error).message); }
}

const jobStageDisplay = computed(() => {
  const job = activeJob.value;
  if (!job) return null;
  const stage = String(job.progress?.stage || "");
  if (job.kind === "site_map" || (job.kind === "site_collect" && (stage === "probe" || stage === "mapping"))) {
    const idx = job.status === "queued" ? 0 : stage === "probe" ? 1 : stage === "mapping" ? 2 : stage === "saving" ? 3 : 1;
    return { steps: MAP_STAGES, currentIndex: idx };
  }
  if (job.kind === "site_author" || job.kind === "site_verify" || (job.kind === "site_collect" && stage)) {
    const idx = job.status === "queued" ? 0 : stage === "restore" ? 1
      : ["mapping", "probe"].includes(stage) ? 2 : ["authoring", "prepare"].includes(stage) ? 3
      : stage === "expansion" ? 5 : stage === "saving" ? 6 : 4;
    return { steps: AUTHOR_STAGES, currentIndex: idx };
  }
  return null;
});

const selectedAdapter = computed(() => {
  const list = (site.value?.adapters || []) as Data[];
  return list.find((a) => a.id === selectedAdapterId.value) || list[0] || null;
});

function syncEditor(adapter: Data | null) {
  if (!adapter) return;
  selectedAdapterId.value = adapter.id;
  codeDraft.value = adapter.script_code || "";
  strategyDraft.value = adapter.strategy_summary || "";
  dryRunReport.value = adapter.verification_report || null;
}

async function load(background = false) {
  if (!background) loading.value = true;
  try {
    const res = await api<Data>(`/sites/${encodeURIComponent(siteId.value)}`);
    const prevId = site.value?.active_adapter_id;
    site.value = res;
    if (!selectedAdapterId.value || prevId !== res.active_adapter_id) {
      const active = (res.adapters || []).find((a: Data) => a.id === res.active_adapter_id) || res.adapters?.[0] || null;
      syncEditor(active);
    }
    if (res.active_job) {
      lastWatchedJob = { id: res.active_job.id, kind: res.active_job.kind };
    } else if (lastWatchedJob) {
      const prev = lastWatchedJob;
      lastWatchedJob = null;
      const donePrep = (res.prep_jobs || []).find((j: Data) => j.id === prev.id);
      if (donePrep) {
        if (donePrep.status === "completed") {
          const result = donePrep.result || {};
          toast.success(prev.kind === "site_map" ? "候选盘点已保存" : result.activated ? "已启用验收通过的栏目" : result.verification_status === "verified" ? "复验通过，活动版本保持当前选择" : "候选已保留，请查看报告中的缺项");
          const latest = (res.adapters || [])[0];
          if (latest) syncEditor(latest);
        } else if (donePrep.status === "failed") {
          toast.error(`${SITE_JOB_KIND_META[prev.kind]?.label || "任务"}失败：${failureHelp.value || "请查看详情"}`);
        }
      }
    }
  } catch (e) {
    if (!background) toast.error((e as Error).message);
  } finally {
    loading.value = false;
  }
}

async function toggleFlag(field: "auto_process_ai" | "schedule_enabled" | "needs_coverage_check", val: boolean) {
  if (!site.value) return;
  try {
    await api(`/sites/${siteId.value}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ [field]: val }),
    });
    toast.success("站点设置已更新");
    await load(true);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function trigger(kind: "map" | "author", resume = "", fresh = false) {
  busy.value = true;
  try {
    await api(`/sites/${siteId.value}/${kind}`, { method: "POST", ...(resume || fresh ? {headers: {"Content-Type": "application/json"}, body: JSON.stringify({resume_report_id: resume, fresh_start: fresh})} : {}) });
    toast.success(kind === "map" ? "已排队站点结构盘点" : "已排队 AI 编写与完整验收");
    await load(true);
  } catch (e) {
    toast.error((e as Error).message);
  } finally {
    busy.value = false;
  }
}

async function startCollect() {
  busy.value = true;
  try {
    const path = handoffJob.value ? 'author/' + handoffJob.value + '/collect-after' : 'collect';
    await api(`/sites/${siteId.value}/${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        trigger_kind: site.value?.collection_status === "partial" ? "resume" : "manual",
        target_images: runTargetImages.value || 0,
        max_pages: runMaxPages.value || 0,
        scope_ids: selectedScopes.value,
      }),
    });
    runLimitModal.value = false;
    toast.success(handoffJob.value ? "已请求在当前栏目验完后采集" : "已启动站点采集运行");
    await load(true);
  } catch (e) {
    toast.error((e as Error).message);
  } finally {
    busy.value = false;
  }
}

async function verifyVersion(activateOnPass = false) {
  if (!selectedAdapterId.value) return;
  try {
    await api(`/sites/${siteId.value}/adapters/${selectedAdapterId.value}/verify`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ activate_on_pass: activateOnPass }) });
    toast.success(activateOnPass ? "已排队验收，通过后激活此版本" : "已排队复验，此操作仅更新报告");
    await load(true);
  } catch (e) { toast.error((e as Error).message); }
}

async function dryRun(saveAndActivate: boolean) {
  if (!codeDraft.value.trim()) return;
  dryRunning.value = true;
  try {
    const res = await api<Data>(`/sites/${siteId.value}/adapters/dry-run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        script_code: codeDraft.value,
        strategy_summary: strategyDraft.value,
        manifest: selectedAdapter.value?.manifest || {},
        scope_key: selectedAdapter.value?.manifest?.scopes?.[0]?.scope_key || "default",
        save_if_passed: saveAndActivate,
      }),
    });
    dryRunReport.value = res.report || null;
    if (saveAndActivate) {
      toast.success(`脚本 v${res.version} 已排队完整验收，通过后激活`);
      selectedAdapterId.value = res.adapter_id;
      await load(true);
    } else {
      toast.info(`试跑完成：验证状态 ${res.report.verification_status}`);
    }
  } catch (e) {
    toast.error((e as Error).message);
  } finally {
    dryRunning.value = false;
  }
}

async function saveDraftOnly() {
  try {
    const res = await api<Data>(`/sites/${siteId.value}/adapters/draft`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ script_code: codeDraft.value, strategy_summary: strategyDraft.value, manifest: selectedAdapter.value?.manifest || {}, activate: false }),
    });
    toast.success(`已保存为草稿 v${res.version}`);
    selectedAdapterId.value = res.id;
    await load(true);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function patchScope(scopeId: string, body: Data) {
  try {
    await api(`/sites/${siteId.value}/scopes/${scopeId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    toast.success("Scope 已更新");
    await load(true);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function addScope() {
  try {
    await api(`/sites/${siteId.value}/scopes`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(newScope.value),
    });
    scopeModal.value = false;
    newScope.value = { scope_key: "", label: "", entry_url: "", estimated_items: 0 };
    toast.success("已添加子采集域");
    await load(true);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function saveCreds(clear = false) {
  try {
    const headers = clear ? {} : JSON.parse(credsHeadersJson.value || "{}");
    await api(`/sites/${siteId.value}/credentials`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ headers, cookies: clear ? "" : credsCookies.value, clear }),
    });
    credsModal.value = false;
    toast.success(clear ? "已清除站点凭据" : "凭据已加密保存");
    await load(true);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function cancelRun(runId: string) {
  try {
    await api(`/runs/${runId}/cancel`, { method: "POST" });
    toast.info("已发送取消请求");
    await load(true);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function cancelActiveJob(jobId: string) {
  try {
    await api(`/jobs/${jobId}/cancel`, { method: "POST" });
    toast.info("已发送任务取消请求");
    await load(true);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

function scheduleNextPoll() {
  if (disposed) return;
  const delay = activeJob.value ? 2000 : 4500;
  pollTimer = window.setTimeout(async () => {
    await load(true);
    scheduleNextPoll();
  }, delay);
}

onMounted(async () => {
  disposed = false;
  await load();
  scheduleNextPoll();
});
onUnmounted(() => {
  disposed = true;
  if (pollTimer !== undefined) window.clearTimeout(pollTimer);
});
</script>

<template>
  <div v-if="site" class="space-y-5">
    <div class="flex flex-wrap items-start justify-between gap-4">
      <div class="space-y-1">
        <router-link :to="sitesListReturn" class="inline-flex items-center gap-1 text-xs text-slate-500 hover:text-slate-900 dark:hover:text-slate-200">
          <ArrowLeft class="h-3.5 w-3.5" /> 返回站点台账
        </router-link>
        <div class="flex flex-wrap items-center gap-2.5">
          <h1 class="text-xl font-bold">{{ site.name }}</h1>
          <StatusBadge
            :label="SITE_STATUS_META[site.collection_status]?.label || site.collection_status"
            :tone="SITE_STATUS_META[site.collection_status]?.tone"
          />
          <span v-if="site.needs_coverage_check" class="rounded bg-rose-100 px-2 py-0.5 text-xs font-medium text-rose-700 dark:bg-rose-500/20 dark:text-rose-300">
            需核查采全度
          </span>
        </div>
        <div class="text-xs text-slate-500">
          <a :href="site.canonical_url || site.entry_url" target="_blank" class="underline hover:text-sky-600">{{ site.canonical_url || site.entry_url }}</a>
          <span v-if="site.exhaustion_reason" class="ml-3">状态依据：{{ site.exhaustion_reason }}</span>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <button type="button" class="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900" @click="credsModal = true">
          {{ site.credentials_configured ? "已配凭据" : "配置凭据" }}
        </button>
        <button
          type="button"
          :disabled="busy || Boolean(activeJob) || site.access_policy === 'manual'"
          class="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-slate-700 dark:bg-slate-900"
          @click="trigger('map')"
        >
          <Loader2 v-if="activeJob?.kind === 'site_map'" class="h-3.5 w-3.5 animate-spin" />
          {{ activeJob?.kind === "site_map" ? "结构盘点中..." : "AI 结构盘点" }}
        </button>
        <button
          type="button"
          :disabled="busy || Boolean(activeJob) || site.access_policy === 'manual'"
          class="inline-flex items-center gap-1 rounded-lg border border-sky-200 bg-sky-50 px-3 py-1.5 text-xs font-medium text-sky-800 hover:bg-sky-100 disabled:cursor-not-allowed disabled:opacity-50 dark:border-sky-800 dark:bg-sky-950/60 dark:text-sky-200"
          @click="trigger('author')"
        >
          <Loader2 v-if="activeJob && ['site_author', 'site_verify'].includes(activeJob.kind)" class="h-3.5 w-3.5 animate-spin" />
          <Sparkles v-else class="h-3.5 w-3.5" />
          {{ activeJob?.kind === "site_author" ? "编写与验证中..." : "AI 编脚本并严验证" }}
        </button>
        <button v-if="latest && !activeJob && site.access_policy !== 'manual'" type="button"
          :disabled="busy" class="rounded-lg border px-3 py-1.5 text-xs dark:border-slate-700"
          @click="trigger('author', '', true)">从头编写</button>
        <button v-if="canHandoff" type="button" :disabled="busy || activeJob?.collect_requested"
          class="rounded-lg bg-emerald-700 px-3 py-1.5 text-xs text-white disabled:opacity-60"
          @click="selectedScopes = []; handoffJob = activeJob!.id; runLimitModal = true">
          {{ activeJob?.collect_requested ? "等待当前栏目验完" : "结束补验并采集" }}
        </button>
        <button v-else
          type="button"
          :disabled="busy || Boolean(activeJob) || site.access_policy === 'manual'"
          class="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-sky-500"
          @click="selectedScopes = []; handoffJob = ''; runLimitModal = true"
        >
          <Play class="h-3.5 w-3.5" /> {{ site.collection_status === 'partial' ? '从断点续采' : '启动采集' }}
        </button>
        <button
          type="button"
          class="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-1.5 text-xs font-medium text-emerald-700 hover:bg-emerald-100 dark:border-emerald-800 dark:bg-emerald-950/50 dark:text-emerald-300"
          @click="router.push({ path: '/review', query: { site_id: site.id } })"
        >
          查看本站点资产 →
        </button>
      </div>
    </div>

    <!-- Live Job Progress / Recent Prep Error -->
    <div
      v-if="activeJob"
      class="space-y-3 rounded-xl border border-slate-200 bg-white p-4 text-xs dark:border-slate-800 dark:bg-slate-900"
    >
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-center gap-2">
          <Loader2 class="h-4 w-4 animate-spin text-sky-600 dark:text-sky-400" />
          <span class="text-sm font-semibold text-slate-900 dark:text-slate-100">
            {{ SITE_JOB_KIND_META[activeJob.kind]?.label || activeJob.kind }}
          </span>
          <StatusBadge
            :label="JOB_STATUS_META[activeJob.status]?.label || activeJob.status"
            :tone="JOB_STATUS_META[activeJob.status]?.tone"
          />
          <span v-if="activeJob.status === 'running' && activeJob.total > 0" class="rounded bg-slate-100 px-2 py-0.5 font-mono text-[11px] text-slate-700 tabular-nums dark:bg-slate-800 dark:text-slate-200">
            进度 {{ activeJob.processed }} / {{ activeJob.total }}
          </span>
        </div>
        <div class="flex items-center gap-3">
          <span class="text-[11px] text-slate-500 dark:text-slate-400">更新于 {{ fmtDate(activeJob.updated_at) }}</span>
          <button
            type="button"
            class="rounded-lg border border-rose-300 bg-white px-2.5 py-1 text-xs font-medium text-rose-600 hover:bg-rose-50 dark:border-rose-800 dark:bg-slate-900 dark:text-rose-300"
            @click="cancelActiveJob(activeJob.id)"
          >
            停止任务
          </button>
        </div>
      </div>

      <div class="text-xs font-medium text-slate-700 dark:text-slate-200">
        {{ formatJobProgress(activeJob) }}
      </div>

      <div v-if="latest?.job_id === activeJob.id" class="flex flex-wrap gap-3 text-xs text-slate-500">
        <span v-if="latest.resume_report_id">已载入 {{ latest.reused_scopes || 0 }} 个历史栏目线索</span>
        <span>探测 {{ latest.budget?.probes || 0 }} / {{ latest.config?.prepare_probe_limit }}</span>
        <span>试跑 {{ latest.budget?.trials || 0 }} 次</span>
        <span v-if="latest.batch">第 {{ latest.batch }} 批补验</span>
        <button v-if="latest.adapter_id" class="text-sky-600" @click="openCandidate">查看候选脚本</button>
        <button class="text-sky-600" @click="activeTab = 'reports'">查看消耗和验收报告</button>
      </div>
      <div v-if="activeJob.status === 'running' && activeJob.total > 0" class="h-1.5 w-full overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
        <div
          class="h-full rounded-full bg-sky-600 transition-all duration-300 dark:bg-sky-400"
          :style="{ width: `${Math.min(100, Math.round((activeJob.processed / activeJob.total) * 100))}%` }"
        />
      </div>

      <div v-if="jobStageDisplay" class="flex flex-wrap items-center gap-1.5 pt-0.5">
        <span
          v-for="(step, idx) in jobStageDisplay.steps"
          :key="step.key"
          :class="[
            'inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium transition',
            idx < jobStageDisplay.currentIndex
              ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-500/20 dark:text-emerald-300'
              : idx === jobStageDisplay.currentIndex
                ? 'bg-sky-100 text-sky-800 dark:bg-sky-500/20 dark:text-sky-200'
                : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-400',
          ]"
        >
          <span>{{ idx + 1 }}.</span>
          <span>{{ step.label }}</span>
        </span>
      </div>
    </div>

    <div
      v-else-if="site.access_block_reason || prepFailure || site.last_error"
      class="flex items-start gap-2.5 rounded-xl border border-rose-200 bg-rose-50/80 px-4 py-3 text-xs text-rose-800 dark:border-rose-900/80 dark:bg-rose-950/40 dark:text-rose-200"
    >
      <AlertCircle class="mt-0.5 h-4 w-4 shrink-0 text-rose-600 dark:text-rose-400" />
      <div class="space-y-0.5">
        <div v-if="site.access_block_reason" class="font-semibold">访问受阻</div>
        <div v-else-if="prepFailure" class="font-semibold">
          最近一次「{{ SITE_JOB_KIND_META[prepFailure.kind]?.label || prepFailure.kind }}」失败（{{ fmtDate(prepFailure.updated_at) }}）
        </div>
        <div v-else class="font-semibold">最近异常</div>
        <p>{{ failureHelp }}</p>
        <p v-if="latest && latest.job_id === prepFailure?.id" class="pt-1">
          探测 {{ latest.budget?.probes || 0 }} 次 · 试跑 {{ latest.budget?.trials || 0 }} 次 · 重试 {{ latest.budget?.retries || 0 }} 次
          <span v-if="trials.length"> · 最近有效样图 {{ trials[trials.length - 1]?.valid || 0 }} 张</span>
        </p>
        <div v-if="latest && latest.job_id === prepFailure?.id" class="flex gap-3 py-2 font-medium">
          <button :disabled="busy || !!activeJob" @click="trigger('author', latest.id)">继续编写</button>
          <button v-if="latest.adapter_id" @click="openCandidate">查看候选脚本</button>
          <button @click="activeTab = 'reports'">验收报告</button>
        </div>
        <details><summary class="cursor-pointer">技术详情</summary>
          <p class="max-h-44 overflow-auto whitespace-pre-wrap break-all">{{ site.access_block_reason || prepFailure?.error || site.last_error }}</p>
        </details>
      </div>
    </div>

    <div v-if="!activeJob && activeVersion?.verification_status === 'partial'"
      class="flex flex-wrap items-center gap-3 rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200">
      <span>部分通过，可采集 {{ Object.keys(activeScopes || {}).length }} 个栏目。其余栏目待核查。</span>
      <button v-if="activeVersion.origin === 'agent_generated'" :disabled="busy || site.access_policy === 'manual'"
        class="font-semibold underline" @click="trigger('author')">继续补验</button>
      <button @click="activeTab = 'reports'">查看报告</button>
    </div>
    <div v-if="!activeJob && !prepFailure && latest?.adapter_id && latest.adapter_id !== site.active_adapter_id"
      class="flex flex-wrap gap-3 rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900 dark:bg-amber-950 dark:text-amber-200">
      <span class="max-w-3xl break-words">已保存候选版本。{{ latest.stop_reason?.slice(0, 120) }}</span>
      <button class="font-semibold underline" @click="openCandidate">查看候选脚本</button>
      <button @click="activeTab = 'reports'">查看验收缺项</button>
    </div>
    <!-- Funnel & Strategy Strip -->
    <div class="grid gap-4 rounded-xl border border-slate-200 bg-white p-4 md:grid-cols-4 dark:border-slate-800 dark:bg-slate-900">
      <div class="md:col-span-2">
        <div class="mb-1 text-xs font-medium text-slate-500">站点采集漏斗（跨轮次持久累计）</div>
        <FunnelBar :estimated="site.estimated_total" :discovered="site.discovered_count" :ingested="site.ingested_count" />
        <div class="mt-2 flex flex-wrap gap-3 text-xs text-slate-500 tabular-nums">
          <span>去重跳过：<strong>{{ site.deduped_count }}</strong></span>
          <span>质检淘汰：<strong>{{ site.filtered_quality_count }}</strong></span>
          <span>视觉无关：<strong>{{ site.filtered_vision_count }}</strong></span>
          <span>失败重试项：<strong>{{ site.retryable_failed_count }}</strong></span>
        </div>
      </div>
      <div class="space-y-2 text-xs">
        <label class="flex cursor-pointer items-center justify-between rounded-lg border border-slate-100 p-2 dark:border-slate-800">
          <span>采后自动识图生成</span>
          <input type="checkbox" :checked="site.auto_process_ai" @change="toggleFlag('auto_process_ai', ($event.target as HTMLInputElement).checked)" />
        </label>
        <label class="flex cursor-pointer items-center justify-between rounded-lg border border-slate-100 p-2 dark:border-slate-800">
          <span>定期增量巡检 ({{ site.schedule_interval_days }}天)</span>
          <input type="checkbox" :checked="site.schedule_enabled" @change="toggleFlag('schedule_enabled', ($event.target as HTMLInputElement).checked)" />
        </label>
      </div>
      <div class="space-y-2 text-xs">
        <label class="flex cursor-pointer items-center justify-between rounded-lg border border-slate-100 p-2 dark:border-slate-800">
          <span>标记为待核查采全度</span>
          <input type="checkbox" :checked="site.needs_coverage_check" @change="toggleFlag('needs_coverage_check', ($event.target as HTMLInputElement).checked)" />
        </label>
        <div class="rounded-lg bg-slate-50 px-2.5 py-2 text-[11px] text-slate-500 dark:bg-slate-950">
          最近运行：{{ fmtDate(site.last_run_at) }}
        </div>
      </div>
    </div>

    <!-- Tabs -->
    <div class="flex gap-1 border-b border-slate-200 dark:border-slate-800">
      <button
        v-for="tab in [
          { key: 'scopes', label: `采集域 Scopes (${site.scopes?.length || 0})` },
          { key: 'script', label: `脚本实验室 (${site.adapters?.length || 0} 版本)` },
          { key: 'reports', label: '探测与验收报告' },
          { key: 'runs', label: `运行日志 (${(site.runs?.length || 0) + (site.prep_jobs?.length || 0)})` },
        ]"
        :key="tab.key"
        type="button"
        :class="[
          'border-b-2 px-4 py-2 text-sm font-medium transition',
          activeTab === tab.key
            ? 'border-slate-900 text-slate-900 dark:border-sky-400 dark:text-sky-300'
            : 'border-transparent text-slate-500 hover:text-slate-700',
        ]"
        @click="activeTab = tab.key as any"
      >
        {{ tab.label }}
      </button>
    </div>

    <!-- Tab 1: Scopes -->
    <section v-if="activeTab === 'scopes'" class="space-y-3">
      <div class="flex items-center justify-between">
        <p class="text-xs text-slate-500">每个子栏目或分类独立保存游标（Cursor）和已扫页记录，避免多分类站点漏采或丢断点。</p>
        <button type="button" class="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium dark:border-slate-700 dark:bg-slate-900" @click="scopeModal = true">
          ＋ 添加 Scope
        </button>
      </div>
      <DataTableContainer
        :total="scopesPagination.total.value"
        :page="scopesPagination.page.value"
        :page-size="scopesPagination.pageSize.value"
        :page-size-options="[10, 20, 50]"
        item-label="个采集域"
        @update:page="scopesPagination.setPage"
        @update:page-size="scopesPagination.setPageSize"
      >
        <table class="w-full text-left text-xs">
          <thead class="border-b border-slate-200 bg-slate-50 text-slate-500 dark:border-slate-800 dark:bg-slate-950">
            <tr>
              <th class="px-3 py-2.5">Scope 标识 / 名称</th>
              <th class="px-3 py-2.5">入口 URL</th>
              <th class="px-3 py-2.5">状态</th>
              <th class="px-3 py-2.5">当前断点 Cursor</th>
              <th class="px-3 py-2.5">统计（页/发现/入库）</th>
              <th class="px-3 py-2.5 text-right">操作</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100 dark:divide-slate-800">
            <tr v-if="!scopesPagination.pagedItems.value.length">
              <td colspan="6" class="px-3 py-8 text-center text-slate-400">暂无采集域 Scope</td>
            </tr>
            <tr v-for="sc in scopesPagination.pagedItems.value" :key="sc.id">
              <td class="px-3 py-2.5">
                <div class="font-semibold">{{ sc.label }}</div>
                <div class="font-mono text-[11px] text-slate-400">{{ sc.scope_key }}</div>
              </td>
              <td class="max-w-64 truncate px-3 py-2.5">
                <a :href="sc.entry_url" target="_blank" class="text-sky-600 hover:underline dark:text-sky-400">{{ sc.entry_url }}</a>
              </td>
              <td class="px-3 py-2.5">
                <span v-if="activeScopes && sc.status !== 'skipped' && activeScopes[sc.scope_key] !== sc.entry_url" class="text-amber-700 dark:text-amber-300">待核查</span>
                <StatusBadge v-else :label="SCOPE_STATUS_META[sc.status]?.label || sc.status" :tone="SCOPE_STATUS_META[sc.status]?.tone" />
              </td>
              <td class="max-w-44 truncate px-3 py-2.5 font-mono text-[11px] text-slate-500">{{ sc.cursor || "（空）" }}</td>
              <td class="px-3 py-2.5 tabular-nums">
                {{ sc.pages_scanned }} 页 · 发现 {{ sc.discovered_items }} · 入库 {{ sc.ingested_items }}
                <span v-if="sc.estimated_items" class="text-slate-400">/ 预估 {{ sc.estimated_items }}</span>
              </td>
              <td class="px-3 py-2.5 text-right">
                <div class="inline-flex gap-1.5">
                  <button type="button" class="inline-flex items-center gap-1 rounded border border-slate-200 px-2 py-1 hover:bg-slate-50 dark:border-slate-700" @click="patchScope(sc.id, { reset_cursor: true })">
                    <RotateCcw class="h-3 w-3" /> 重置断点
                  </button>
                  <button
                    type="button"
                    class="rounded border border-slate-200 px-2 py-1 hover:bg-slate-50 dark:border-slate-700"
                    @click="patchScope(sc.id, { status: sc.status === 'skipped' ? 'pending' : 'skipped' })"
                  >
                    {{ sc.status === 'skipped' ? '恢复' : '跳过' }}
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </DataTableContainer>
    </section>

    <!-- Tab 2: Script Lab -->
    <section v-if="activeTab === 'script'" class="grid gap-4 lg:grid-cols-3">
      <div class="space-y-3 lg:col-span-2">
        <div class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
          <div class="flex items-center gap-2">
            <Terminal class="h-4 w-4 text-slate-500" />
            <select
              v-model="selectedAdapterId"
              class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs dark:border-slate-700 dark:bg-slate-950"
              @change="syncEditor(selectedAdapter)"
            >
              <option v-for="ad in site.adapters" :key="ad.id" :value="ad.id">
                v{{ ad.version }} · {{ ad.origin }} · {{ ad.verification_status }}{{ ad.id === site.active_adapter_id ? ' (当前激活)' : '' }}
              </option>
            </select>
            <input
              v-model="strategyDraft"
              placeholder="脚本策略说明..."
              class="w-64 rounded-lg border border-slate-200 px-2.5 py-1 text-xs dark:border-slate-700 dark:bg-slate-950"
            />
          </div>
          <div class="flex flex-wrap gap-2">
            <button type="button" class="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium hover:bg-slate-50 dark:border-slate-700" @click="saveDraftOnly">
              <Save class="h-3.5 w-3.5" /> 存为草稿
            </button>
            <button type="button" :disabled="dryRunning || Boolean(activeJob)" class="inline-flex items-center gap-1 rounded-lg border border-sky-300 bg-sky-50 px-2.5 py-1 text-xs font-medium text-sky-800 hover:bg-sky-100 disabled:opacity-50 dark:border-sky-800 dark:bg-sky-950/60 dark:text-sky-200" @click="dryRun(false)">
              <Loader2 v-if="dryRunning" class="h-3.5 w-3.5 animate-spin" />
              {{ dryRunning ? "试跑验证中..." : "仅沙盒试跑验证" }}
            </button>
            <button type="button" :disabled="dryRunning || Boolean(activeJob)" class="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-3 py-1 text-xs font-medium text-white hover:bg-slate-700 disabled:opacity-50 dark:bg-sky-500" @click="dryRun(true)">
              <Loader2 v-if="dryRunning" class="h-3.5 w-3.5 animate-spin" />
              <CheckCircle2 v-else class="h-3.5 w-3.5" />
              {{ dryRunning ? "验证中..." : "按栏目验收并启用" }}
            </button>
          </div>
        </div>

        <textarea
          v-model="codeDraft"
          rows="22"
          placeholder="在此查看、编写或修改符合 def collect(ctx): 契约的 Python 脚本..."
          class="w-full rounded-xl border border-slate-200 bg-slate-950 p-4 font-mono text-xs leading-relaxed text-slate-100 focus:outline-none dark:border-slate-800"
        />
      </div>

      <div class="space-y-3 rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
        <h3 class="text-sm font-semibold">所选版本验收摘要</h3>
        <p class="text-xs text-slate-500">当前活动版本：{{ site.adapters?.find((a: Data) => a.id === site?.active_adapter_id)?.version || '无' }} · 所选版本：{{ selectedAdapter?.version || '无' }}</p>
        <p v-if="selectedAdapter?.verification_report?.allowed_scope_keys?.length" class="break-all text-xs text-emerald-700">通过栏目 {{ selectedAdapter.verification_report.allowed_scope_keys.join("、") }}</p>
        <p v-if="selectedAdapter?.verification_report?.pending_scope_keys?.length" class="break-all text-xs text-amber-700">待核查 {{ selectedAdapter.verification_report.pending_scope_keys.join("、") }}</p>
        <p v-for="t in trials.filter(t => t.adapter_id === selectedAdapterId)" :key="t.at" class="text-xs">
          {{ fmtDate(t.at) }} · 有效样图 {{ t.valid }} 张 · {{ t.complete ? '试跑结束' : '试跑未完成' }}
        </p>
        <div v-if="selectedAdapter" class="flex flex-wrap gap-2 text-xs">
          <button v-if="selectedAdapter.verification_report?.allowed_scope_keys?.length && ['verified','partial'].includes(selectedAdapter.verification_status)" :disabled="!!activeJob" class="rounded border px-2 py-1" @click="switchVersion">确认启用已验收栏目</button>
          <button v-if="latest?.id && !activeJob" class="rounded border px-2 py-1" :disabled="busy" @click="trigger('author', latest.id)">从最近报告续编</button>
          <button type="button" :disabled="Boolean(activeJob)" class="rounded border px-2 py-1 disabled:opacity-50" @click="verifyVersion(false)">复验此版本</button>
          <button type="button" :disabled="Boolean(activeJob)" class="rounded border px-2 py-1 disabled:opacity-50" @click="verifyVersion(true)">验收通过后激活此版本</button>
        </div>
        <div
          v-if="activeJob && ['site_author', 'site_verify'].includes(activeJob.kind)"
          class="flex items-start gap-2 rounded-lg border border-sky-200 bg-sky-50 p-3 text-xs text-sky-900 dark:border-sky-800 dark:bg-sky-950/60 dark:text-sky-200"
        >
          <Loader2 class="mt-0.5 h-3.5 w-3.5 shrink-0 animate-spin" />
          <div class="space-y-1">
            <div class="font-semibold">{{ JOB_STATUS_META[activeJob.status]?.label || activeJob.status }}</div>
            <div>{{ formatJobProgress(activeJob) }}</div>
          </div>
        </div>
        <div v-if="!dryRunReport" class="py-8 text-center text-xs text-slate-400">
          {{ activeJob?.kind === "site_author" ? "正在生成新脚本，验证完成后将自动展示报告" : "点击「沙盒试跑验证」生成多页与断点报告" }}
        </div>
        <div v-else class="space-y-3 text-xs">
          <div class="flex items-center justify-between">
            <span class="text-slate-500">验证结果</span>
            <StatusBadge
              :label="dryRunReport.verification_status || 'unknown'"
              :tone="dryRunReport.verification_status === 'verified' ? 'emerald' : dryRunReport.verification_status === 'suspect' ? 'rose' : 'slate'"
            />
          </div>
          <p v-if="dryRunReport.schema_version === 2" class="text-slate-500">{{ dryRunReport.full_verification ? '完整验收' : '指定入口试跑' }} · 已通过 {{ dryRunReport.verified_scopes || 0 }} / {{ dryRunReport.selected_scopes || 0 }} 个抽验栏目；发现 {{ dryRunReport.total_scopes || 0 }} 个栏目。下方为首个栏目样本，逐栏目结果见「探测与验收报告」。</p>
          <p v-else class="text-amber-600">历史验收报告，可按需复验以获得当前规则下的结果。</p>
          <div class="grid grid-cols-2 gap-2 rounded-lg bg-slate-50 p-2.5 tabular-nums dark:bg-slate-950">
            <div>第1轮条目：<strong>{{ dryRunReport.run1_items ?? '—' }}</strong></div>
            <div>第1轮页数：<strong>{{ dryRunReport.run1_pages ?? '—' }}</strong></div>
            <div>有效样图：<strong>{{ dryRunReport.valid_sample_count ?? '—' }}</strong></div>
            <div>第2轮续采：<strong>{{ dryRunReport.run2_items ?? '—' }}</strong></div>
          </div>
          <div v-if="dryRunReport.description_stats" class="rounded-lg border border-sky-200 bg-sky-50 p-2.5 dark:border-sky-800 dark:bg-sky-950/40">
            <div class="font-medium">图片说明提取</div>
            <div class="mt-1 text-slate-600 dark:text-slate-300">
              有说明 {{ dryRunReport.description_stats.items_with_description ?? 0 }} 条 · 有对应元数据 {{ dryRunReport.description_stats.items_with_metadata ?? 0 }} 条
              · 覆盖率 {{ Math.round((dryRunReport.description_stats.coverage ?? 0) * 100) }}%
            </div>
            <div class="mt-1 text-slate-600 dark:text-slate-300">对应置信度：高 {{ dryRunReport.description_stats.confidence?.high ?? 0 }} · 中 {{ dryRunReport.description_stats.confidence?.medium ?? 0 }} · 低 {{ dryRunReport.description_stats.confidence?.low ?? 0 }}</div>
            <p v-if="dryRunReport.description_stats.repeated_description_groups" class="mt-1 text-amber-700 dark:text-amber-300">发现 {{ dryRunReport.description_stats.repeated_description_groups }} 组重复说明，请核对是否误用了公共页面介绍。</p>
            <div v-if="dryRunReport.description_stats.samples?.length" class="mt-2 space-y-1">
              <div v-for="(s, idx) in dryRunReport.description_stats.samples" :key="idx" class="rounded bg-white/70 p-1.5 dark:bg-slate-900/60">
                <p>{{ s.description }}</p>
                <p class="mt-1 break-all text-[11px] text-slate-500">图片：{{ s.image_url || '未知' }}</p>
                <p class="break-all text-[11px] text-slate-500">说明来源：{{ s.description_meta?.source_url || '未知' }} · {{ s.description_meta?.source_kind || '未知' }} · {{ s.description_meta?.match_method || '未知' }}</p>
              </div>
            </div>
          </div>
          <div v-if="dryRunReport.cursor_resume_check" class="rounded-lg border border-slate-200 p-2.5 dark:border-slate-800">
            <div class="font-medium">
              Cursor 断点校验：
              <span :class="dryRunReport.cursor_resume_check.passed ? 'text-emerald-600' : 'text-rose-600'">
                {{ dryRunReport.cursor_resume_check.passed ? '通过' : '未通过' }}
              </span>
            </div>
            <div class="mt-1 text-slate-500">{{ dryRunReport.cursor_resume_check.reason }}</div>
          </div>
          <div v-if="dryRunReport.sample_checks?.length" class="space-y-1.5">
            <div class="font-medium text-slate-500">下载样本检查</div>
            <div v-for="(s, idx) in dryRunReport.sample_checks" :key="idx" class="rounded border border-slate-100 p-2 dark:border-slate-800">
              <div class="flex items-center justify-between">
                <img v-if="s.preview_key" class="mr-2 h-20 w-28 rounded bg-white object-contain" :src="'/api/v1/sites/' + siteId + '/adapters/' + selectedAdapterId + '/samples/' + idx" loading="lazy" alt="验收样图" />
                <a v-if="/^https?:/.test(s.url)" :href="s.url" target="_blank" rel="noreferrer" class="truncate text-sky-600 underline">样本 {{ idx + 1 }}</a>
                <span v-if="s.capture_method">{{ methodLabels[s.capture_method] || s.capture_method }}</span>
                <span :class="s.valid ? 'text-emerald-600' : 'text-rose-600'">{{ s.valid ? `${s.width}×${s.height}` : '失败' }}</span>
              </div>
              <div class="mt-0.5 text-[11px] text-slate-400">{{ s.reason }}</div>
            </div>
          </div>
        </div>
      </div>
    </section>

    <PreparationReportPanel v-if="activeTab === 'reports'" :site-id="siteId" :refresh-key="String(site.active_job?.updated_at || site.latest_prep_job?.updated_at || '')" />

    <!-- Tab 3: Runs -->
    <section v-if="activeTab === 'runs'" class="space-y-4">
      <DataTableContainer
        v-if="site.prep_jobs?.length"
        :total="prepJobsPagination.total.value"
        :page="prepJobsPagination.page.value"
        :page-size="prepJobsPagination.pageSize.value"
        :page-size-options="[10, 20, 50]"
        item-label="条预处理"
        max-height-class="max-h-72"
        @update:page="prepJobsPagination.setPage"
        @update:page-size="prepJobsPagination.setPageSize"
      >
        <template #toolbar>
          <div class="text-xs font-semibold text-slate-600 dark:text-slate-300">
            AI 结构盘点与脚本编写任务
          </div>
        </template>
        <table class="w-full text-left text-xs">
          <thead class="border-b border-slate-200 bg-slate-50 text-slate-500 dark:border-slate-800 dark:bg-slate-950">
            <tr>
              <th class="px-3 py-2">任务类型 / 创建时间</th>
              <th class="px-3 py-2">状态</th>
              <th class="px-3 py-2">阶段与详情</th>
              <th class="px-3 py-2">最后更新</th>
              <th class="px-3 py-2 text-right">操作</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100 dark:divide-slate-800">
            <tr v-for="j in prepJobsPagination.pagedItems.value" :key="j.id">
              <td class="px-3 py-2.5">
                <div class="font-medium">{{ SITE_JOB_KIND_META[j.kind]?.label || j.kind }}</div>
                <div class="text-slate-400">{{ fmtDate(j.created_at) }}</div>
              </td>
              <td class="px-3 py-2.5">
                <StatusBadge :label="JOB_STATUS_META[j.status]?.label || j.status" :tone="JOB_STATUS_META[j.status]?.tone" />
              </td>
              <td class="max-w-md px-3 py-2.5 text-slate-600 dark:text-slate-300">
                <span v-if="j.status === 'queued' || j.status === 'running'">{{ formatJobProgress(j) }}</span>
                <span v-else-if="j.status === 'failed'" class="text-rose-600 dark:text-rose-400">{{ j.error || "执行失败" }}</span>
                <span v-else-if="j.status === 'completed'" class="text-emerald-600 dark:text-emerald-400">已完成</span>
                <span v-else class="text-slate-400">{{ JOB_STATUS_META[j.status]?.label || j.status }}</span>
              </td>
              <td class="px-3 py-2.5 text-slate-400 tabular-nums">{{ fmtDate(j.updated_at) }}</td>
              <td class="px-3 py-2.5 text-right">
                <button
                  v-if="j.status === 'queued' || j.status === 'running'"
                  type="button"
                  class="rounded border border-rose-300 px-2 py-1 text-rose-600"
                  @click="cancelActiveJob(j.id)"
                >
                  取消
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </DataTableContainer>

      <DataTableContainer
        :total="runsPagination.total.value"
        :page="runsPagination.page.value"
        :page-size="runsPagination.pageSize.value"
        :page-size-options="[10, 20, 50]"
        item-label="条采集记录"
        @update:page="runsPagination.setPage"
        @update:page-size="runsPagination.setPageSize"
      >
        <template #toolbar>
          <div class="text-xs font-semibold text-slate-600 dark:text-slate-300">
            站点采集运行记录
          </div>
        </template>
        <table class="w-full text-left text-xs">
          <thead class="border-b border-slate-200 bg-slate-50 text-slate-500 dark:border-slate-800 dark:bg-slate-950">
            <tr>
              <th class="px-3 py-2.5">触发方式 / 时间</th>
              <th class="px-3 py-2.5">状态</th>
              <th class="px-3 py-2.5">扫页 / 发现 / 入库 / 去重</th>
              <th class="px-3 py-2.5">摘要</th>
              <th class="px-3 py-2.5 text-right">操作</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100 dark:divide-slate-800">
            <tr v-if="!runsPagination.pagedItems.value.length">
              <td colspan="5" class="px-3 py-8 text-center text-slate-400">暂无采集运行记录</td>
            </tr>
            <tr v-for="r in runsPagination.pagedItems.value" :key="r.id">
              <td class="px-3 py-2.5">
                <div class="font-medium">{{ r.trigger_kind }}</div>
                <div class="text-slate-400">{{ fmtDate(r.created_at) }}</div>
              </td>
              <td class="px-3 py-2.5">
                <StatusBadge :label="SITE_STATUS_META[r.status]?.label || JOB_STATUS_META[r.status]?.label || r.status" :tone="SITE_STATUS_META[r.status]?.tone || JOB_STATUS_META[r.status]?.tone" />
              </td>
              <td class="px-3 py-2.5 tabular-nums">
                {{ r.pages_scanned }} 页 · {{ r.items_discovered }} 发现 · <strong class="text-emerald-600">{{ r.items_ingested }}</strong> 入库 · {{ r.items_deduped }} 重
              </td>
              <td class="max-w-md px-3 py-2.5 text-slate-500">{{ r.error || r.summary || '—' }}</td>
              <td class="px-3 py-2.5 text-right">
                <button v-if="r.status === 'queued' || r.status === 'running'" type="button" class="rounded border border-rose-300 px-2 py-1 text-rose-600" @click="cancelRun(r.id)">
                  取消
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </DataTableContainer>
    </section>

    <!-- Modals -->
    <AppDialog v-model:open="runLimitModal" :title="handoffJob ? '结束补验并采集已通过栏目' : '启动站点采集 / 断点续采'">
      <div class="space-y-3 text-sm">
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="mb-1 block text-xs font-medium">本轮新增图片限额（0 为不限）</label>
            <input v-model.number="runTargetImages" type="number" min="0" class="w-full rounded-lg border border-slate-300 px-3 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
          </div>
          <div>
            <label class="mb-1 block text-xs font-medium">本轮最大扫描页数（0 用默认设置）</label>
            <input v-model.number="runMaxPages" type="number" min="0" class="w-full rounded-lg border border-slate-300 px-3 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
          </div>
        </div>
        <details v-if="availableScopes.length">
          <summary class="cursor-pointer text-xs font-medium">限定栏目 · {{ selectedScopes.length ? '已选 ' + selectedScopes.length + ' 个' : '全部已通过且待采集的栏目' }}</summary>
          <div class="mt-2 max-h-44 space-y-1 overflow-auto text-xs">
            <label v-for="sc in availableScopes" :key="sc.id" class="flex gap-2">
              <input v-model="selectedScopes" type="checkbox" :value="sc.id" /> {{ sc.label || sc.scope_key }}
            </label>
          </div>
        </details>
        <p class="text-xs text-slate-500">{{ handoffJob ? "当前栏目验完后停止补验，保留其余进度。未选择栏目时采集交接时已通过的待采栏目。" : "达到限额后保留各栏目断点，下次可从断点续采。" }}</p>
        <div class="flex justify-end gap-2 pt-2">
          <button type="button" class="rounded-lg border border-slate-300 px-3 py-1.5 text-xs dark:border-slate-700" @click="runLimitModal = false">取消</button>
          <button type="button" class="rounded-lg bg-slate-900 px-4 py-1.5 text-xs font-medium text-white dark:bg-sky-500" @click="startCollect">{{ handoffJob ? '当前栏目验完后采集' : '立即启动' }}</button>
        </div>
      </div>
    </AppDialog>

    <AppDialog v-model:open="scopeModal" title="添加采集域 Scope">
      <form class="space-y-3 text-sm" @submit.prevent="addScope">
        <div>
          <label class="mb-1 block text-xs font-medium">Scope 标识 *</label>
          <input v-model="newScope.scope_key" required placeholder="例如 category:anatomy" class="w-full rounded-lg border border-slate-300 px-3 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        </div>
        <div>
          <label class="mb-1 block text-xs font-medium">展示名称</label>
          <input v-model="newScope.label" placeholder="解剖学栏目" class="w-full rounded-lg border border-slate-300 px-3 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        </div>
        <div>
          <label class="mb-1 block text-xs font-medium">栏目入口 URL *</label>
          <input v-model="newScope.entry_url" required class="w-full rounded-lg border border-slate-300 px-3 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        </div>
        <div>
          <label class="mb-1 block text-xs font-medium">预估条目数</label>
          <input v-model.number="newScope.estimated_items" type="number" min="0" class="w-full rounded-lg border border-slate-300 px-3 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        </div>
        <div class="flex justify-end gap-2 pt-2">
          <button type="button" class="rounded-lg border border-slate-300 px-3 py-1.5 text-xs dark:border-slate-700" @click="scopeModal = false">取消</button>
          <button type="submit" class="rounded-lg bg-slate-900 px-4 py-1.5 text-xs font-medium text-white dark:bg-sky-500">添加</button>
        </div>
      </form>
    </AppDialog>

    <AppDialog v-model:open="credsModal" title="站点请求凭据（加密存储）">
      <div class="space-y-3 text-sm">
        <div>
          <label class="mb-1 block text-xs font-medium">自定义请求头 JSON</label>
          <textarea v-model="credsHeadersJson" rows="3" class="w-full rounded-lg border border-slate-300 p-2 font-mono text-xs dark:border-slate-700 dark:bg-slate-950" />
        </div>
        <div>
          <label class="mb-1 block text-xs font-medium">Cookie 字符串</label>
          <textarea v-model="credsCookies" rows="3" class="w-full rounded-lg border border-slate-300 p-2 font-mono text-xs dark:border-slate-700 dark:bg-slate-950" />
        </div>
        <div class="flex justify-between pt-2">
          <button type="button" class="rounded-lg border border-rose-300 px-3 py-1.5 text-xs text-rose-600" @click="saveCreds(true)">清除凭据</button>
          <div class="flex gap-2">
            <button type="button" class="rounded-lg border border-slate-300 px-3 py-1.5 text-xs dark:border-slate-700" @click="credsModal = false">取消</button>
            <button type="button" class="rounded-lg bg-slate-900 px-4 py-1.5 text-xs font-medium text-white dark:bg-sky-500" @click="saveCreds(false)">保存</button>
          </div>
        </div>
      </div>
    </AppDialog>
  </div>
</template>
