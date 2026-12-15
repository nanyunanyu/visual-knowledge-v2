<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { Loader2, Play, Plus, RefreshCw, Search, Sparkles, Upload } from "lucide-vue-next";
import { api, fmtDate, formatJobProgress, JOB_STATUS_META, SITE_JOB_KIND_META, SITE_STATUS_META, toast, type Data } from "../api";
import AppDialog from "../components/ui/AppDialog.vue";
import DataTableContainer from "../components/ui/DataTableContainer.vue";
import FunnelBar from "../components/ui/FunnelBar.vue";
import StatusBadge from "../components/ui/StatusBadge.vue";

const route = useRoute();
const router = useRouter();

const q = ref(String(route.query.q || ""));
const statusFilter = ref(String(route.query.status || ""));
const categoryFilter = ref(String(route.query.category || ""));
const coverageOnly = ref(route.query.coverage === "1");
const page = ref(1);
const pageSize = ref(50);

const data = ref<Data>({ items: [], total: 0, categories: [], status_counts: {} });
const loading = ref(false);
const selectedIds = ref<Set<string>>(new Set());

const createOpen = ref(false);
const createForm = ref({
  name: "",
  entry_url: "",
  disciplines_raw: "",
  estimated_total: 0,
  auto_process_ai: false,
  notes: "",
});
const creating = ref(false);

const pasteOpen = ref(false);
const pasteText = ref("");
const importing = ref(false);
const fileInput = ref<HTMLInputElement>();
let pollTimer: number | undefined;

const hasActiveJobs = computed(() =>
  ((data.value.items || []) as Data[]).some((row) => Boolean(row.active_job || row.active_run)),
);

const allPageChecked = computed(() => {
  const items = (data.value.items || []) as Data[];
  return items.length > 0 && items.every((r) => selectedIds.value.has(r.id));
});

function togglePageAll(checked: boolean) {
  const next = new Set(selectedIds.value);
  for (const row of data.value.items || []) {
    if (checked) next.add(row.id);
    else next.delete(row.id);
  }
  selectedIds.value = next;
}

function toggleRow(id: string, checked: boolean) {
  const next = new Set(selectedIds.value);
  if (checked) next.add(id);
  else next.delete(id);
  selectedIds.value = next;
}

async function load(background = false) {
  if (!background) loading.value = true;
  try {
    const params = new URLSearchParams({
      q: q.value.trim(),
      status: statusFilter.value,
      category: categoryFilter.value,
      limit: String(pageSize.value),
      offset: String((page.value - 1) * pageSize.value),
    });
    if (coverageOnly.value) params.set("needs_coverage_check", "true");
    data.value = await api(`/sites?${params}`);
  } catch (e) {
    if (!background) toast.error((e as Error).message);
  } finally {
    loading.value = false;
  }
}

async function createSite() {
  if (!createForm.value.name.trim() || !createForm.value.entry_url.trim()) return;
  creating.value = true;
  try {
    const created = await api<Data>("/sites", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: createForm.value.name.trim(),
        entry_url: createForm.value.entry_url.trim(),
        disciplines: createForm.value.disciplines_raw
          .split(/[,，、]/)
          .map((x) => x.trim())
          .filter(Boolean),
        estimated_total: Number(createForm.value.estimated_total) || 0,
        auto_process_ai: createForm.value.auto_process_ai,
        notes: createForm.value.notes.trim(),
      }),
    });
    createOpen.value = false;
    createForm.value = { name: "", entry_url: "", disciplines_raw: "", estimated_total: 0, auto_process_ai: false, notes: "" };
    toast.success(`站点「${created.name}」已添加`);
    await load();
  } catch (e) {
    toast.error((e as Error).message);
  } finally {
    creating.value = false;
  }
}

async function submitPaste() {
  if (!pasteText.value.trim()) return;
  importing.value = true;
  try {
    await api("/sites/imports/text", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: pasteText.value }),
    });
    pasteOpen.value = false;
    pasteText.value = "";
    toast.success("已提交批量网址导入，可在「探索与导入」查看进度");
    await load();
  } catch (e) {
    toast.error((e as Error).message);
  } finally {
    importing.value = false;
  }
}

async function uploadFiles(ev: Event) {
  const input = ev.target as HTMLInputElement;
  const files = input.files;
  if (!files?.length) return;
  const form = new FormData();
  for (const f of Array.from(files)) form.append("files", f);
  try {
    const res = await api<{ items: Data[]; rejected: Data[] }>("/sites/imports", { method: "POST", body: form });
    toast.success(`已排队 ${res.items.length} 个来源文件${res.rejected.length ? `，拒绝 ${res.rejected.length} 个` : ""}`);
    void router.push("/discovery");
  } catch (e) {
    toast.error((e as Error).message);
  } finally {
    input.value = "";
  }
}

async function quickAction(siteId: string, endpoint: "map" | "author" | "collect") {
  try {
    await api(`/sites/${siteId}/${endpoint}`, { method: "POST" });
    toast.success(endpoint === "map" ? "已排队站点结构盘点" : endpoint === "author" ? "已排队脚本编写与严验证" : "已开始站点采集");
    await load(true);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function cancelJob(jobId: string) {
  try {
    await api(`/jobs/${jobId}/cancel`, { method: "POST" });
    toast.info("已发送取消请求");
    await load(true);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function resumeAllPartial() {
  try {
    const res = await api<{ queued: number }>("/sites/resume-partial", { method: "POST" });
    toast.info(res.queued ? `已为 ${res.queued} 个未采完站点排队续采` : "当前没有待续采站点");
    await load();
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function runBulk(action: string) {
  if (!selectedIds.value.size) return;
  try {
    const res = await api<{ updated: number; queued: Data[]; skipped: Data[] }>("/sites/bulk", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ site_ids: [...selectedIds.value], action }),
    });
    toast.success(`操作完成：更新 ${res.updated} 个，入队 ${res.queued.length} 个，跳过 ${res.skipped.length} 个`);
    selectedIds.value = new Set();
    await load();
  } catch (e) {
    toast.error((e as Error).message);
  }
}

function onPageChange(nextPage: number) {
  page.value = nextPage;
  void load();
}

function onPageSizeChange(nextSize: number) {
  pageSize.value = nextSize;
  page.value = 1;
  void load();
}

watch([q, statusFilter, categoryFilter, coverageOnly], () => {
  page.value = 1;
  void load();
});
onMounted(() => {
  void load();
  pollTimer = window.setInterval(() => {
    if (hasActiveJobs.value) void load(true);
  }, 3000);
});
onUnmounted(() => {
  if (pollTimer !== undefined) window.clearInterval(pollTimer);
});
</script>

<template>
  <div class="space-y-4">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 class="text-xl font-bold tracking-tight">站点与脚本中心</h1>
        <p class="mt-0.5 text-sm text-slate-500 dark:text-slate-400">
          以站点和子栏目（Scope）为单位管理采集进度，彻底区分「断点待续采」「疑似漏采」与「已采尽」
        </p>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <input ref="fileInput" type="file" accept=".xlsx,.csv,.md,.txt" multiple hidden @change="uploadFiles" />
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900 dark:hover:bg-slate-800"
          @click="fileInput?.click()"
        >
          <Upload class="h-4 w-4" /> 上传来源表
        </button>
        <button
          type="button"
          class="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900 dark:hover:bg-slate-800"
          @click="pasteOpen = true"
        >
          批量粘贴网址
        </button>
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg border border-amber-300 bg-amber-50 px-3 py-1.5 text-sm font-medium text-amber-800 hover:bg-amber-100 dark:border-amber-700 dark:bg-amber-950/50 dark:text-amber-200"
          @click="resumeAllPartial"
        >
          <Play class="h-3.5 w-3.5" /> 续采全部待续采站点
        </button>
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3.5 py-1.5 text-sm font-medium text-white hover:bg-slate-800 dark:bg-sky-500 dark:hover:bg-sky-400"
          @click="createOpen = true"
        >
          <Plus class="h-4 w-4" /> 新建站点
        </button>
      </div>
    </div>

    <!-- Status Quick Pills -->
    <div class="flex flex-wrap items-center gap-2">
      <button
        type="button"
        :class="[
          'rounded-full px-3 py-1 text-xs font-medium transition',
          statusFilter === '' && !coverageOnly
            ? 'bg-slate-900 text-white dark:bg-sky-500'
            : 'bg-white text-slate-600 ring-1 ring-slate-200 hover:bg-slate-50 dark:bg-slate-900 dark:text-slate-300 dark:ring-slate-800',
        ]"
        @click="statusFilter = ''; coverageOnly = false"
      >
        全部 ({{ data.total }})
      </button>
      <button
        v-for="(meta, key) in SITE_STATUS_META"
        :key="key"
        type="button"
        :class="[
          'rounded-full px-3 py-1 text-xs font-medium transition tabular-nums',
          statusFilter === key
            ? 'bg-slate-900 text-white dark:bg-sky-500'
            : 'bg-white text-slate-600 ring-1 ring-slate-200 hover:bg-slate-50 dark:bg-slate-900 dark:text-slate-300 dark:ring-slate-800',
        ]"
        @click="statusFilter = statusFilter === key ? '' : key; coverageOnly = false"
      >
        {{ meta.label }} ({{ data.status_counts?.[key] || 0 }})
      </button>
      <label class="ml-2 inline-flex cursor-pointer items-center gap-1.5 text-xs font-medium text-rose-600 dark:text-rose-400">
        <input v-model="coverageOnly" type="checkbox" class="rounded border-slate-300" />
        仅看需核对采全度（V1迁移/异常）
      </label>
    </div>

    <!-- Filters & Bulk Bar -->
    <div class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
      <div class="flex flex-wrap items-center gap-2">
        <div class="relative">
          <Search class="pointer-events-none absolute left-2.5 top-2 h-4 w-4 text-slate-400" />
          <input
            v-model="q"
            type="text"
            placeholder="搜索站点名、网址、别名或图像类型..."
            class="w-72 rounded-lg border border-slate-200 bg-slate-50 py-1.5 pl-8 pr-3 text-sm focus:border-slate-400 focus:outline-none dark:border-slate-700 dark:bg-slate-950"
          />
        </div>
        <select
          v-model="categoryFilter"
          class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-950"
        >
          <option value="">全部类别</option>
          <option v-for="c in data.categories || []" :key="c" :value="c">{{ c }}</option>
        </select>
        <button
          type="button"
          class="rounded-lg border border-slate-200 p-1.5 text-slate-500 hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-800"
          @click="load(false)"
        >
          <RefreshCw :class="['h-4 w-4', loading ? 'animate-spin' : '']" />
        </button>
      </div>

      <div v-if="selectedIds.size" class="flex flex-wrap items-center gap-2 text-xs">
        <span class="font-medium text-slate-600 dark:text-slate-300">已选 {{ selectedIds.size }} 站：</span>
        <button type="button" class="rounded bg-slate-900 px-2.5 py-1 text-white" @click="runBulk('queue_collect')">批量续采</button>
        <button type="button" class="rounded bg-indigo-600 px-2.5 py-1 text-white" @click="runBulk('queue_map_and_author')">批量盘点</button>
        <button type="button" class="rounded border border-slate-300 px-2.5 py-1" @click="runBulk('enable_ai')">开启采后自动AI</button>
        <button type="button" class="rounded border border-slate-300 px-2.5 py-1" @click="runBulk('disable_ai')">关闭自动AI</button>
        <button type="button" class="rounded border border-slate-300 px-2.5 py-1" @click="runBulk('enable_schedule')">开启定期巡检</button>
      </div>
    </div>

    <!-- Main Sites Table -->
    <DataTableContainer
      :total="data.total || 0"
      :page="page"
      :page-size="pageSize"
      :page-size-options="[20, 50, 100]"
      item-label="个站点"
      @update:page="onPageChange"
      @update:page-size="onPageSizeChange"
    >
      <table class="w-full min-w-[1100px] border-collapse text-left text-sm">
        <thead class="border-b border-slate-200 bg-slate-50 text-xs font-semibold text-slate-500 dark:border-slate-800 dark:bg-slate-950">
          <tr>
            <th class="w-10 px-3 py-3 text-center">
              <input type="checkbox" :checked="allPageChecked" @change="togglePageAll(($event.target as HTMLInputElement).checked)" />
            </th>
            <th class="px-3 py-3">站点名称与入口</th>
            <th class="px-3 py-3">完结度状态</th>
            <th class="px-3 py-3">Scope 进度</th>
            <th class="px-3 py-3">采集漏斗（入库 / 发现 / 预估）</th>
            <th class="min-w-[160px] whitespace-nowrap px-3 py-3">脚本与策略</th>
            <th class="px-3 py-3">最近运行</th>
            <th class="sticky right-0 z-30 w-px whitespace-nowrap bg-slate-50 px-3 py-3 text-right dark:bg-slate-950">操作</th>
          </tr>
        </thead>
          <tbody class="divide-y divide-slate-100 dark:divide-slate-800">
            <tr v-if="!data.items?.length">
              <td colspan="8" class="px-4 py-12 text-center text-slate-400">暂无匹配站点</td>
            </tr>
            <tr
              v-for="row in data.items || []"
              :key="row.id"
              class="group hover:bg-slate-50/80 dark:hover:bg-slate-800/40"
            >
              <td class="px-3 py-3 text-center">
                <input
                  type="checkbox"
                  :checked="selectedIds.has(row.id)"
                  @change="toggleRow(row.id, ($event.target as HTMLInputElement).checked)"
                />
              </td>
              <td class="max-w-72 px-3 py-3">
                <button
                  type="button"
                  class="block w-full truncate text-left font-semibold text-slate-900 hover:text-sky-600 dark:text-slate-100 dark:hover:text-sky-400"
                  :title="row.name"
                  @click="router.push(`/sites/${row.id}`)"
                >
                  {{ row.name }}
                </button>
                <div class="mt-0.5 flex min-w-0 items-center gap-2 text-xs text-slate-400">
                  <span class="min-w-0 truncate" :title="row.canonical_url || row.entry_url">{{ row.canonical_url || row.entry_url }}</span>
                  <span v-if="row.needs_coverage_check" class="shrink-0 rounded bg-rose-50 px-1.5 py-0.5 text-[10px] font-medium text-rose-600 dark:bg-rose-500/20 dark:text-rose-300">
                    待核采全
                  </span>
                </div>
              </td>
              <td class="px-3 py-3">
                <StatusBadge
                  :label="SITE_STATUS_META[row.collection_status]?.label || row.collection_status"
                  :tone="SITE_STATUS_META[row.collection_status]?.tone"
                />
                <div v-if="row.exhaustion_reason" class="mt-1 max-w-44 truncate text-[11px] text-slate-400" :title="row.exhaustion_reason">
                  {{ row.exhaustion_reason }}
                </div>
              </td>
              <td class="px-3 py-3 tabular-nums text-xs">
                <div>已采尽 {{ row.scope_stats?.exhausted || 0 }} / {{ row.scope_stats?.total || 0 }}</div>
                <div v-if="row.scope_stats?.partial" class="text-orange-600 dark:text-orange-400">
                  待继续 {{ row.scope_stats.partial }} 域
                </div>
              </td>
              <td class="px-3 py-3">
                <FunnelBar :estimated="row.estimated_total" :discovered="row.discovered_count" :ingested="row.ingested_count" />
                <div class="mt-0.5 text-[11px] text-slate-400 tabular-nums">
                  去重 {{ row.deduped_count }} · 质检筛 {{ row.filtered_quality_count }} · AI筛 {{ row.filtered_vision_count }}
                </div>
              </td>
              <td class="min-w-[160px] whitespace-nowrap px-3 py-3 text-xs">
                <div v-if="row.active_adapter" class="flex items-center gap-1.5">
                  <StatusBadge
                    :label="`v${row.active_adapter.version} · ${row.active_adapter.verification_status}`"
                    :tone="row.active_adapter.enabled ? 'sky' : 'red'"
                  />
                </div>
                <span v-else class="text-slate-400">尚无脚本</span>
                <div class="mt-1 flex items-center gap-1.5 whitespace-nowrap text-[11px] text-slate-500">
                  <span>{{ row.auto_process_ai ? "自动识图AI" : "先纯采后加工" }}</span>
                  <span v-if="row.schedule_enabled">· 定期巡检</span>
                </div>
              </td>
              <td class="px-3 py-3 text-xs text-slate-500 tabular-nums">
                <div>{{ fmtDate(row.last_run_at) }}</div>
                <div v-if="row.active_job" class="mt-1 space-y-0.5">
                  <div class="inline-flex items-center gap-1 font-medium text-indigo-600 dark:text-indigo-400">
                    <Loader2 class="h-3 w-3 animate-spin shrink-0" />
                    <span>
                      {{ SITE_JOB_KIND_META[row.active_job.kind]?.label || row.active_job.kind }}
                      · {{ JOB_STATUS_META[row.active_job.status]?.label || row.active_job.status }}
                    </span>
                    <span v-if="row.active_job.total > 0" class="text-[11px] text-slate-400">
                      ({{ row.active_job.processed }}/{{ row.active_job.total }})
                    </span>
                  </div>
                  <div class="max-w-52 truncate text-[11px] text-slate-500 dark:text-slate-400" :title="formatJobProgress(row.active_job)">
                    {{ formatJobProgress(row.active_job) }}
                  </div>
                </div>
                <div v-else-if="row.active_run" class="mt-0.5 font-medium text-amber-600 dark:text-amber-400">任务运行中</div>
                <div
                  v-else-if="row.latest_prep_job?.status === 'failed' && (!row.active_adapter || row.latest_prep_job.updated_at >= row.active_adapter.created_at)"
                  class="mt-0.5 max-w-52 truncate text-[11px] text-rose-600 dark:text-rose-400"
                  :title="row.latest_prep_job.error || row.last_error"
                >
                  {{ SITE_JOB_KIND_META[row.latest_prep_job.kind]?.label || '预处理' }}失败：{{ row.latest_prep_job.error || row.last_error || '请查看详情' }}
                </div>
                <div v-else-if="row.last_error" class="mt-0.5 max-w-52 truncate text-[11px] text-rose-600 dark:text-rose-400" :title="row.last_error">
                  异常：{{ row.last_error }}
                </div>
              </td>
              <td class="sticky right-0 z-10 w-px whitespace-nowrap bg-white px-3 py-3 text-right group-hover:bg-slate-50 dark:bg-slate-900 dark:group-hover:bg-slate-800">
                <div class="inline-flex flex-nowrap items-center gap-1.5 [&>button]:shrink-0">
                  <button
                    v-if="row.active_job"
                    type="button"
                    class="inline-flex items-center gap-1 rounded border border-rose-200 bg-rose-50 px-2 py-1 text-xs font-medium text-rose-600 hover:bg-rose-100 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-300"
                    :title="formatJobProgress(row.active_job)"
                    @click="cancelJob(row.active_job.id)"
                  >
                    <Loader2 class="h-3 w-3 animate-spin" /> 停止{{ row.active_job.kind === 'site_map' ? '盘点' : row.active_job.kind === 'site_author' ? '编脚本' : '采集' }}
                  </button>
                  <button
                    v-if="!row.active_job && !row.active_adapter && row.collection_status === 'discovered'"
                    type="button"
                    class="rounded border border-slate-200 px-2 py-1 text-xs font-medium hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-800"
                    @click="quickAction(row.id, 'map')"
                  >
                    盘点
                  </button>
                  <button
                    v-if="!row.active_job && row.collection_status === 'mapped'"
                    type="button"
                    class="inline-flex items-center gap-1 rounded border border-indigo-200 bg-indigo-50 px-2 py-1 text-xs font-medium text-indigo-700 hover:bg-indigo-100 dark:border-indigo-800 dark:bg-indigo-950/60 dark:text-indigo-300"
                    @click="quickAction(row.id, 'author')"
                  >
                    <Sparkles class="h-3 w-3" /> 编脚本
                  </button>
                  <button
                    v-if="!row.active_job && !row.active_run && row.access_policy !== 'manual'"
                    type="button"
                    class="rounded bg-slate-900 px-2.5 py-1 text-xs font-medium text-white hover:bg-slate-700 dark:bg-sky-500 dark:hover:bg-sky-400"
                    @click="quickAction(row.id, 'collect')"
                  >
                    {{ row.collection_status === 'partial' ? '续采' : '采集' }}
                  </button>
                  <button
                    type="button"
                    class="rounded border border-slate-200 px-2 py-1 text-xs hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-800"
                    @click="router.push(`/sites/${row.id}`)"
                  >
                    详情
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
      </table>
    </DataTableContainer>

    <!-- Create Site Dialog -->
    <AppDialog v-model:open="createOpen" title="登记新站点">
      <form class="space-y-3" @submit.prevent="createSite">
        <div>
          <label class="mb-1 block text-xs font-medium">站点名称 *</label>
          <input v-model="createForm.name" required class="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-950" />
        </div>
        <div>
          <label class="mb-1 block text-xs font-medium">入口 URL *</label>
          <input v-model="createForm.entry_url" required placeholder="https://..." class="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-950" />
        </div>
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="mb-1 block text-xs font-medium">目标学科（逗号分隔）</label>
            <input v-model="createForm.disciplines_raw" placeholder="例如：生物学, 基础医学" class="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-950" />
          </div>
          <div>
            <label class="mb-1 block text-xs font-medium">预估总图片量（0 未知）</label>
            <input v-model.number="createForm.estimated_total" type="number" min="0" class="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-950" />
          </div>
        </div>
        <label class="flex items-center gap-2 text-xs">
          <input v-model="createForm.auto_process_ai" type="checkbox" />
          入库后立即自动触发 AI 识图生成与审核（关闭则先纯采图入库，后续按需批量加工）
        </label>
        <div class="flex justify-end gap-2 pt-2">
          <button type="button" class="rounded-lg border border-slate-300 px-3 py-1.5 text-sm dark:border-slate-700" @click="createOpen = false">取消</button>
          <button type="submit" :disabled="creating" class="rounded-lg bg-slate-900 px-4 py-1.5 text-sm font-medium text-white dark:bg-sky-500">保存站点</button>
        </div>
      </form>
    </AppDialog>

    <!-- Paste URLs Dialog -->
    <AppDialog v-model:open="pasteOpen" title="批量粘贴站点入口 URL">
      <div class="space-y-3">
        <p class="text-xs text-slate-500">每行一个公开 HTTP(S) 网址，最多 500 条；系统会自动查重已有站点与别名。</p>
        <textarea
          v-model="pasteText"
          rows="8"
          placeholder="https://example.org/gallery/..."
          class="w-full rounded-lg border border-slate-300 p-2.5 font-mono text-xs dark:border-slate-700 dark:bg-slate-950"
        />
        <div class="flex justify-end gap-2">
          <button type="button" class="rounded-lg border border-slate-300 px-3 py-1.5 text-sm dark:border-slate-700" @click="pasteOpen = false">取消</button>
          <button type="button" :disabled="importing" class="rounded-lg bg-slate-900 px-4 py-1.5 text-sm font-medium text-white dark:bg-sky-500" @click="submitPaste">导入台账</button>
        </div>
      </div>
    </AppDialog>
  </div>
</template>
