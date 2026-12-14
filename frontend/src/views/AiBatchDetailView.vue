<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ArrowLeft, ChevronLeft, ChevronRight, ExternalLink, RefreshCw } from "lucide-vue-next";
import { fmtDate, toast } from "../api";
import { getAiBatch, type AiBatchDetailPage } from "../api/aiBatches";
import StatusBadge from "../components/ui/StatusBadge.vue";

const route = useRoute();
const router = useRouter();
const batchId = computed(() => String(route.params.id || ""));
const pageSize = 50;
const page = ref(1);
const detail = ref<AiBatchDetailPage | null>(null);
const loading = ref(false);
const error = ref("");
let pollTimer: number | undefined;

const pageCount = computed(() => Math.max(1, Math.ceil((detail.value?.total || 0) / pageSize)));
const hasItems = computed(() => (detail.value?.total || 0) > 0);
const taskStatus: Record<string, { label: string; tone: string }> = {
  queued: { label: "排队中", tone: "slate" },
  running: { label: "运行中", tone: "amber" },
  completed: { label: "已完成", tone: "emerald" },
  failed: { label: "失败", tone: "red" },
  cancelled: { label: "已取消", tone: "slate" },
};
const itemStatus: Record<string, { label: string; tone: string }> = {
  queued: { label: "待处理", tone: "slate" },
  running: { label: "处理中", tone: "amber" },
  succeeded: { label: "已完成", tone: "emerald" },
  unrelated: { label: "与学科无关", tone: "slate" },
  uncertain: { label: "信息不足", tone: "orange" },
  audit_blocked: { label: "审核阻断", tone: "rose" },
  failed: { label: "处理失败", tone: "red" },
  skipped: { label: "已跳过", tone: "slate" },
  cancelled: { label: "已取消", tone: "slate" },
};

function modeLabel(mode: string) {
  return ({ pipeline: "AI 加工", generate: "AI 生成", audit: "模型审核" } as Record<string, string>)[mode] || mode;
}

async function load(background = false) {
  if (!batchId.value) return;
  if (!background) loading.value = true;
  error.value = "";
  try {
    detail.value = await getAiBatch(batchId.value, pageSize, (page.value - 1) * pageSize);
    const lastPage = Math.max(1, Math.ceil(detail.value.total / pageSize));
    if (page.value > lastPage) page.value = lastPage;
  } catch (e) {
    error.value = (e as Error).message;
    if (!background) toast.error(error.value);
  } finally {
    if (!background) loading.value = false;
  }
}

function goToAsset(assetId: string) {
  void router.push(`/review/${encodeURIComponent(assetId)}`);
}

function setPage(next: number) {
  page.value = Math.min(Math.max(1, next), pageCount.value);
}

watch([batchId, page], () => void load());
onMounted(() => {
  void load();
  pollTimer = window.setInterval(() => {
    if (detail.value && ["queued", "running"].includes(detail.value.batch.status)) void load(true);
  }, 3000);
});
onUnmounted(() => {
  if (pollTimer !== undefined) window.clearInterval(pollTimer);
});
</script>

<template>
  <main class="mx-auto max-w-6xl space-y-4 p-4 lg:p-6">
    <button type="button" class="inline-flex items-center gap-1.5 text-xs text-slate-500 hover:text-slate-900 dark:hover:text-white" @click="router.push('/review')">
      <ArrowLeft class="h-4 w-4" /> 返回图文加工与审核
    </button>

    <div v-if="error && !detail" class="rounded-xl border border-rose-200 bg-rose-50 p-5 text-sm text-rose-700 dark:border-rose-900 dark:bg-rose-950/30 dark:text-rose-300">{{ error }}</div>
    <div v-else-if="!detail" class="rounded-xl border border-slate-200 bg-white p-10 text-center text-sm text-slate-400 dark:border-slate-800 dark:bg-slate-900">正在加载任务详情…</div>
    <template v-else>
      <section class="space-y-4 rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
        <div class="flex flex-wrap items-start justify-between gap-3">
          <div class="min-w-0">
            <div class="flex flex-wrap items-center gap-2">
              <h1 class="text-lg font-semibold">{{ modeLabel(detail.batch.mode) }}</h1>
              <StatusBadge :label="taskStatus[detail.batch.status]?.label || detail.batch.status" :tone="taskStatus[detail.batch.status]?.tone || 'slate'" />
            </div>
            <p class="mt-1 break-all font-mono text-[11px] text-slate-400">{{ detail.batch.id }}</p>
            <p class="mt-1 text-xs text-slate-500">创建于 {{ fmtDate(detail.batch.created_at) }} · 处理 {{ detail.batch.processed }} / {{ detail.batch.total }}</p>
          </div>
          <button type="button" class="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-2 text-xs hover:bg-slate-50 disabled:opacity-50 dark:border-slate-700 dark:hover:bg-slate-800" :disabled="loading" @click="load()">
            <RefreshCw :class="['h-3.5 w-3.5', loading ? 'animate-spin' : '']" /> 刷新
          </button>
        </div>
        <div class="grid grid-cols-2 gap-2 text-xs sm:grid-cols-4 lg:grid-cols-7">
          <div class="rounded-lg bg-slate-50 p-3 dark:bg-slate-950"><div class="text-slate-500">总数</div><strong>{{ detail.batch.total }}</strong></div>
          <div class="rounded-lg bg-emerald-50 p-3 text-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-200"><div>通过</div><strong>{{ detail.batch.succeeded }}</strong></div>
          <div class="rounded-lg bg-slate-50 p-3 dark:bg-slate-950"><div class="text-slate-500">无关</div><strong>{{ detail.batch.unrelated }}</strong></div>
          <div class="rounded-lg bg-amber-50 p-3 text-amber-800 dark:bg-amber-950/40 dark:text-amber-200"><div>信息不足</div><strong>{{ detail.batch.uncertain }}</strong></div>
          <div class="rounded-lg bg-rose-50 p-3 text-rose-800 dark:bg-rose-950/40 dark:text-rose-200"><div>审核阻断</div><strong>{{ detail.batch.audit_blocked }}</strong></div>
          <div class="rounded-lg bg-red-50 p-3 text-red-800 dark:bg-red-950/40 dark:text-red-200"><div>失败</div><strong>{{ detail.batch.failed }}</strong></div>
          <div class="rounded-lg bg-slate-50 p-3 dark:bg-slate-950"><div class="text-slate-500">跳过</div><strong>{{ detail.batch.skipped }}</strong></div>
        </div>
      </section>

      <section class="overflow-hidden rounded-xl border border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900">
        <div class="border-b border-slate-200 px-4 py-3 dark:border-slate-800">
          <h2 class="text-sm font-semibold">逐图处理结果 <span class="ml-1 text-xs font-normal text-slate-500">{{ detail.total }} 张</span></h2>
        </div>
        <div v-if="!hasItems && detail.batch.total > 0" class="p-8 text-center text-sm text-slate-500">
          该任务创建于逐图结果记录功能上线前，系统只保存了汇总数据。
        </div>
        <div v-else-if="!hasItems" class="p-8 text-center text-sm text-slate-400">该任务没有图片明细。</div>
        <div v-else class="divide-y divide-slate-100 dark:divide-slate-800">
          <div v-for="item in detail.items" :key="item.asset_id" class="flex flex-wrap items-center gap-3 p-3 sm:p-4">
            <button v-if="item.asset_exists" type="button" class="shrink-0" :title="item.filename" @click="goToAsset(item.asset_id)">
              <img :src="item.image_url" :alt="item.filename" loading="lazy" class="h-16 w-20 rounded-md border border-slate-200 object-cover dark:border-slate-700" />
            </button>
            <div v-else class="flex h-16 w-20 shrink-0 items-center justify-center rounded-md border border-dashed border-slate-300 text-[10px] text-slate-400 dark:border-slate-700">图片已删除</div>
            <div class="min-w-0 flex-1 space-y-1">
              <div class="flex flex-wrap items-center gap-2">
                <StatusBadge :label="itemStatus[item.status]?.label || item.status" :tone="itemStatus[item.status]?.tone || 'slate'" />
              </div>
              <p class="truncate text-xs font-medium" :title="item.filename">{{ item.filename || item.asset_id }}</p>
              <p class="break-words text-xs text-slate-500">{{ item.detail || (item.status === 'running' ? '正在处理…' : '—') }}</p>
            </div>
            <button v-if="item.asset_exists" type="button" class="inline-flex shrink-0 items-center gap-1 rounded-md border border-slate-200 px-2.5 py-1.5 text-xs hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-800" @click="goToAsset(item.asset_id)">
              单图精审 <ExternalLink class="h-3 w-3" />
            </button>
          </div>
        </div>
        <div v-if="detail.total > pageSize" class="flex items-center justify-between border-t border-slate-200 px-4 py-3 text-xs dark:border-slate-800">
          <span class="text-slate-500">第 {{ page }} / {{ pageCount }} 页</span>
          <div class="flex gap-2">
            <button type="button" class="inline-flex items-center gap-1 rounded-md border border-slate-200 px-2.5 py-1.5 disabled:opacity-40 dark:border-slate-700" :disabled="page <= 1" @click="setPage(page - 1)"><ChevronLeft class="h-3.5 w-3.5" />上一页</button>
            <button type="button" class="inline-flex items-center gap-1 rounded-md border border-slate-200 px-2.5 py-1.5 disabled:opacity-40 dark:border-slate-700" :disabled="page >= pageCount" @click="setPage(page + 1)">下一页<ChevronRight class="h-3.5 w-3.5" /></button>
          </div>
        </div>
      </section>
    </template>
  </main>
</template>
