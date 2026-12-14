<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { CheckSquare, RefreshCw, Sparkles } from "lucide-vue-next";
import { AI_STATE_META, api, AUDIT_STATUS_META, toast, type Data } from "../api";
import AppDialog from "../components/ui/AppDialog.vue";
import DataTableContainer from "../components/ui/DataTableContainer.vue";
import StatusBadge from "../components/ui/StatusBadge.vue";
import AiBatchHistory from "../components/ai/AiBatchHistory.vue";

const props = defineProps<{ qualityOnly?: boolean }>();
const route = useRoute();
const router = useRouter();

function queryFilter(key: string) {
  return computed({
    get: () => String(route.query[key] || ""),
    set: (value: string) => {
      void router.replace({ query: { ...route.query, [key]: value || undefined, page: undefined } });
    },
  });
}

function positiveQueryInteger(key: string, fallback: number, max = Number.MAX_SAFE_INTEGER) {
  const raw = route.query[key];
  if (typeof raw !== "string" || !/^\d+$/.test(raw)) return fallback;
  const value = Number(raw);
  return Number.isSafeInteger(value) && value >= 1 && value <= max ? value : fallback;
}

const siteId = queryFilter("site_id");
const deliveryBatchId = queryFilter("delivery_batch_id");
const discipline = queryFilter("discipline");
const subfield = queryFilter("subfield");
const aiState = queryFilter("ai_stage_state");
const auditStatus = queryFilter("audit_status");
const q = queryFilter("q");
const page = computed(() => positiveQueryInteger("page", 1));
const pageSize = computed(() => positiveQueryInteger("page_size", 48, 200));

const data = ref<Data>({ items: [], total: 0 });
const sites = ref<Data[]>([]);
const deliveries = ref<Data[]>([]);
const categories = ref<Record<string, string[]>>({});
const aiJobs = ref<Data[]>([]);
const loading = ref(false);
const selectedIds = ref<Set<string>>(new Set());

const assignOpen = ref(false);
const targetBatchId = ref("");
const aiHistoryRefresh = ref(0);

let pollTimer: number | undefined;
let loadVersion = 0;
const basePath = computed(() => (props.qualityOnly ? "/quality" : "/review"));

const allSubfields = computed(() => {
  if (discipline.value && categories.value[discipline.value]) return categories.value[discipline.value];
  return Object.values(categories.value).flat();
});

const runningAiJob = computed(() => aiJobs.value.find((j) => j.status === "running" || j.status === "queued") || null);

const allChecked = computed(() => {
  const rows = (data.value.items || []) as Data[];
  return rows.length > 0 && rows.every((r) => selectedIds.value.has(r.id));
});

function toggleAll(checked: boolean) {
  const next = new Set(selectedIds.value);
  for (const r of data.value.items || []) {
    if (checked) next.add(r.id);
    else next.delete(r.id);
  }
  selectedIds.value = next;
}

function toggleOne(id: string, checked: boolean) {
  const next = new Set(selectedIds.value);
  if (checked) next.add(id);
  else next.delete(id);
  selectedIds.value = next;
}

function filterQueryObj() {
  const out: Record<string, string> = {};
  if (siteId.value) out.site_id = siteId.value;
  if (deliveryBatchId.value) out.delivery_batch_id = deliveryBatchId.value;
  if (discipline.value) out.discipline = discipline.value;
  if (subfield.value) out.subfield = subfield.value;
  if (!props.qualityOnly && aiState.value) out.ai_stage_state = aiState.value;
  if (!props.qualityOnly && auditStatus.value) out.audit_status = auditStatus.value;
  if (q.value.trim()) out.q = q.value.trim();
  if (props.qualityOnly) out.quality = "review";
  return out;
}

function listQueryObj() {
  return { ...filterQueryObj(), page: String(page.value), page_size: String(pageSize.value) };
}

const listScrollKey = computed(() => {
  const params = new URLSearchParams(listQueryObj());
  params.sort();
  return `vk-v2:asset-list-scroll:${basePath.value}?${params}`;
});

async function load(background = false) {
  const version = ++loadVersion;
  if (!background) loading.value = true;
  try {
    const params = new URLSearchParams({
      ...filterQueryObj(),
      limit: String(pageSize.value),
      offset: String((page.value - 1) * pageSize.value),
    });
    const [res, jobsRes] = await Promise.all([api<Data>(`/assets?${params}`), api<{ items: Data[] }>("/assets/ai/jobs?limit=100")]);
    if (version !== loadVersion) return;
    const lastPage = Math.max(1, Math.ceil(res.total / pageSize.value));
    if (page.value > lastPage) {
      onPageChange(lastPage);
      return;
    }
    data.value = res;
    aiJobs.value = jobsRes.items || [];
  } catch (e) {
    if (version === loadVersion && !background) toast.error((e as Error).message);
  } finally {
    if (version === loadVersion) loading.value = false;
  }
}

async function loadMeta() {
  try {
    const [m, s, d] = await Promise.all([
      api<Data>("/meta"),
      api<Data>("/sites?limit=200"),
      api<{ items: Data[] }>("/deliveries"),
    ]);
    categories.value = m.categories || {};
    sites.value = s.items || [];
    deliveries.value = d.items || [];
  } catch {}
}

async function runBulkAi(mode: "pipeline" | "audit", useSelection: boolean) {
  try {
    const body = useSelection
      ? { mode, asset_ids: [...selectedIds.value] }
      : {
          mode,
          site_id: siteId.value,
          delivery_batch_id: deliveryBatchId.value,
          discipline: discipline.value,
          subfield: subfield.value,
          ai_stage_state: aiState.value,
          limit: 500,
        };
    const res = await api<{ total: number }>("/assets/ai/bulk", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    toast.success(`已提交 ${res.total} 张图片到 AI 队列`);
    selectedIds.value = new Set();
    aiHistoryRefresh.value += 1;
    await load(true);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function cancelAiJob(id: string) {
  try {
    await api(`/assets/ai/jobs/${id}/cancel`, { method: "POST" });
    toast.info("已请求停止 AI 任务");
    await load(true);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function assignToBatch() {
  try {
    await api("/assets/assign-batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ delivery_batch_id: targetBatchId.value || null, asset_ids: [...selectedIds.value] }),
    });
    assignOpen.value = false;
    selectedIds.value = new Set();
    toast.success("已装入交付批次");
    await load(true);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

function onPageChange(nextPage: number) {
  void router.replace({ query: { ...route.query, page: String(nextPage) } });
}

function onPageSizeChange(nextSize: number) {
  void router.replace({ query: { ...route.query, page: undefined, page_size: String(nextSize) } });
}

watch(
  [siteId, deliveryBatchId, discipline, subfield, aiState, auditStatus, q, page, pageSize, () => props.qualityOnly],
  () => {
    if (route.path === basePath.value) void load();
  },
);

onMounted(async () => {
  await loadMeta();
  await load();
  pollTimer = window.setInterval(() => {
    if (runningAiJob.value) void load(true);
  }, 3000);
});
onUnmounted(() => {
  loadVersion += 1;
  if (pollTimer !== undefined) window.clearInterval(pollTimer);
});
</script>

<template>
  <div class="space-y-4">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 class="text-xl font-bold tracking-tight">{{ qualityOnly ? "质量门禁" : "图文加工与审核" }}</h1>
        <p class="mt-0.5 text-sm text-slate-500">
          {{ qualityOnly ? "确认分辨率偏低或边缘细节偏弱的图片是否可保留使用" : "对已入库原图批量执行 AI 初筛/生成/审核，并校订图文标注与来源" }}
        </p>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <button
          v-if="!qualityOnly"
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 dark:bg-sky-500"
          @click="runBulkAi('pipeline', selectedIds.size > 0)"
        >
          <Sparkles class="h-3.5 w-3.5" /> {{ selectedIds.size ? `AI 加工选中 (${selectedIds.size})` : "AI 加工当前筛选待处理图" }}
        </button>
        <button
          v-if="!qualityOnly"
          type="button"
          class="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900"
          @click="runBulkAi('audit', selectedIds.size > 0)"
        >
          {{ selectedIds.size ? `模型审核选中 (${selectedIds.size})` : "模型审核当前筛选图" }}
        </button>
        <button
          v-if="selectedIds.size"
          type="button"
          class="inline-flex items-center gap-1 rounded-lg border border-emerald-300 bg-emerald-50 px-3 py-1.5 text-xs font-medium text-emerald-800 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-200"
          @click="assignOpen = true"
        >
          <CheckSquare class="h-3.5 w-3.5" /> 装入交付批次 ({{ selectedIds.size }})
        </button>
      </div>
    </div>

    <div v-if="runningAiJob" class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-sky-200 bg-sky-50 p-3 text-xs text-sky-900 dark:border-sky-800 dark:bg-sky-950/60 dark:text-sky-100">
      <div>
        <strong>批量 AI 任务运行中（{{ runningAiJob.mode }}）</strong>：
        进度 <span class="tabular-nums">{{ runningAiJob.processed }} / {{ runningAiJob.total }}</span>
        · 通过 {{ runningAiJob.succeeded }} · 无关 {{ runningAiJob.unrelated }} · 不足 {{ runningAiJob.uncertain }} · 阻断 {{ runningAiJob.audit_blocked }} · 失败 {{ runningAiJob.failed }}
      </div>
      <button type="button" class="rounded border border-rose-300 bg-white px-2.5 py-1 text-rose-600 dark:bg-slate-900" @click="cancelAiJob(runningAiJob.id)">
        停止任务
      </button>
    </div>

    <AiBatchHistory v-if="!qualityOnly" :refresh-token="aiHistoryRefresh" />

    <!-- Filter Bar -->
    <div class="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white p-3 text-xs dark:border-slate-800 dark:bg-slate-900">
      <input v-model="q" placeholder="搜索 ID、文件名、知识点..." class="w-48 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
      <select v-model="siteId" class="max-w-44 rounded-lg border border-slate-200 bg-slate-50 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950">
        <option value="">全部站点</option>
        <option v-for="s in sites" :key="s.id" :value="s.id">{{ s.name }}</option>
      </select>
      <select v-model="deliveryBatchId" class="max-w-44 rounded-lg border border-slate-200 bg-slate-50 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950">
        <option value="">全部交付批次</option>
        <option v-for="b in deliveries" :key="b.id" :value="b.id">{{ b.name }}</option>
      </select>
      <select v-model="discipline" class="rounded-lg border border-slate-200 bg-slate-50 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950">
        <option value="">全部大类</option>
        <option v-for="cat in Object.keys(categories)" :key="cat" :value="cat">{{ cat }}</option>
      </select>
      <select v-model="subfield" class="rounded-lg border border-slate-200 bg-slate-50 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950">
        <option value="">全部学科</option>
        <option v-for="sub in allSubfields" :key="sub" :value="sub">{{ sub }}</option>
      </select>
      <select v-if="!qualityOnly" v-model="aiState" class="rounded-lg border border-slate-200 bg-slate-50 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950">
        <option value="">全部 AI 状态</option>
        <option value="failed">AI 失败可重试</option>
        <option v-for="(m, k) in AI_STATE_META" :key="k" :value="k">{{ m.label }}</option>
      </select>
      <select v-if="!qualityOnly" v-model="auditStatus" class="rounded-lg border border-slate-200 bg-slate-50 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950">
        <option value="">全部模型审核</option>
        <option v-for="(m, k) in AUDIT_STATUS_META" :key="k" :value="k">{{ m.label }}</option>
      </select>
      <button type="button" class="ml-auto rounded-lg border border-slate-200 p-1.5 dark:border-slate-700" @click="load()">
        <RefreshCw :class="['h-3.5 w-3.5', loading ? 'animate-spin' : '']" />
      </button>
    </div>

    <!-- Assets Table -->
    <DataTableContainer
      :scroll-key="listScrollKey"
      :loading="loading"
      :total="data.total || 0"
      :page="page"
      :page-size="pageSize"
      :page-size-options="[24, 48, 96, 120]"
      item-label="张资产"
      @update:page="onPageChange"
      @update:page-size="onPageSizeChange"
    >
      <table class="w-full text-left text-xs">
        <thead class="border-b border-slate-200 bg-slate-50 text-slate-500 dark:border-slate-800 dark:bg-slate-950">
          <tr>
            <th class="w-10 px-3 py-2.5 text-center"><input type="checkbox" :checked="allChecked" @change="toggleAll(($event.target as HTMLInputElement).checked)" /></th>
            <th class="w-20 px-3 py-2.5">缩略图</th>
            <th class="px-3 py-2.5">主知识点与学科</th>
            <th class="px-3 py-2.5">AI 加工阶段</th>
            <th class="px-3 py-2.5">模型审核</th>
            <th class="px-3 py-2.5">来源站点</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100 dark:divide-slate-800">
          <tr v-if="!data.items?.length">
            <td colspan="6" class="px-4 py-12 text-center text-sm text-slate-400">暂无匹配资产</td>
          </tr>
          <tr
            v-for="row in data.items || []"
            :key="row.id"
            class="cursor-pointer hover:bg-slate-50/80 dark:hover:bg-slate-800/40"
            @click="router.push({ path: `${basePath}/${row.id}`, query: listQueryObj() })"
          >
            <td class="px-3 py-2 text-center" @click.stop>
              <input type="checkbox" :checked="selectedIds.has(row.id)" @change="toggleOne(row.id, ($event.target as HTMLInputElement).checked)" />
            </td>
            <td class="px-3 py-2">
              <img :src="`/api/v1/assets/${row.id}/image`" loading="lazy" class="h-12 w-16 rounded border border-slate-200 object-cover dark:border-slate-700" />
            </td>
            <td class="max-w-md px-3 py-2">
              <div class="truncate text-sm font-medium text-slate-900 dark:text-slate-100">{{ row.knowledge_point }}</div>
              <div class="mt-0.5 text-slate-500">{{ row.discipline }} · {{ row.subfield }} · {{ row.image_type || '未分类图型' }}</div>
              <div v-if="row.ai_reason && ['unrelated', 'uncertain'].includes(row.ai_stage_state)" class="mt-0.5 truncate text-amber-600 dark:text-amber-400">判定原因：{{ row.ai_reason }}</div>
              <div v-if="row.image_issue" class="mt-0.5 truncate text-rose-600">图错提示：{{ row.image_issue }}</div>
            </td>
            <td class="px-3 py-2">
              <StatusBadge :label="AI_STATE_META[row.ai_stage_state]?.label || row.ai_stage_state" :tone="AI_STATE_META[row.ai_stage_state]?.tone" />
            </td>
            <td class="px-3 py-2">
              <StatusBadge :label="AUDIT_STATUS_META[row.audit_status]?.label || row.audit_status" :tone="AUDIT_STATUS_META[row.audit_status]?.tone" />
            </td>
            <td class="max-w-44 truncate px-3 py-2 text-slate-500">{{ row.source_name || '—' }}</td>
          </tr>
        </tbody>
      </table>
    </DataTableContainer>

    <AppDialog v-model:open="assignOpen" title="装入交付批次">
      <div class="space-y-3 text-sm">
        <select v-model="targetBatchId" class="w-full rounded-lg border border-slate-300 px-3 py-2 dark:border-slate-700 dark:bg-slate-950">
          <option value="">移出当前交付批次（置空）</option>
          <option v-for="b in deliveries" :key="b.id" :value="b.id">{{ b.name }} ({{ b.project_name }})</option>
        </select>
        <div class="flex justify-end gap-2 pt-2">
          <button type="button" class="rounded-lg border border-slate-300 px-3 py-1.5 text-xs dark:border-slate-700" @click="assignOpen = false">取消</button>
          <button type="button" class="rounded-lg bg-slate-900 px-4 py-1.5 text-xs font-medium text-white dark:bg-sky-500" @click="assignToBatch">确认分配</button>
        </div>
      </div>
    </AppDialog>
  </div>
</template>
