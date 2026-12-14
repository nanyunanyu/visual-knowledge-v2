<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ChevronDown, RefreshCw } from "lucide-vue-next";
import { fmtDate } from "../../api";
import { listAiBatches, type AiBatch } from "../../api/aiBatches";
import StatusBadge from "../ui/StatusBadge.vue";

const props = withDefaults(defineProps<{ refreshToken?: number; mode?: "preview" | "all" }>(), {
  mode: "preview",
});
const router = useRouter();
const pageSize = computed(() => props.mode === "preview" ? 3 : 20);
const jobs = ref<AiBatch[]>([]);
const total = ref(0);
const loading = ref(false);
const loadingMore = ref(false);
const error = ref("");
const hasMore = computed(() => jobs.value.length < total.value);

const statusMeta: Record<string, { label: string; tone: string }> = {
  queued: { label: "排队中", tone: "slate" },
  running: { label: "运行中", tone: "amber" },
  completed: { label: "已完成", tone: "emerald" },
  failed: { label: "失败", tone: "red" },
  cancelled: { label: "已取消", tone: "slate" },
};

function modeLabel(mode: string) {
  return ({ pipeline: "AI 加工", generate: "AI 生成", audit: "模型审核" } as Record<string, string>)[mode] || mode;
}

async function loadFirstPage() {
  loading.value = true;
  error.value = "";
  try {
    const page = await listAiBatches(pageSize.value, 0);
    jobs.value = page.items;
    total.value = page.total;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}

async function loadMore() {
  if (!hasMore.value || loadingMore.value) return;
  loadingMore.value = true;
  error.value = "";
  try {
    const page = await listAiBatches(pageSize.value, jobs.value.length);
    const seen = new Set(jobs.value.map((job) => job.id));
    jobs.value.push(...page.items.filter((job) => !seen.has(job.id)));
    total.value = page.total;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loadingMore.value = false;
  }
}

function openDetail(job: AiBatch) {
  void router.push(`/review/ai-jobs/${encodeURIComponent(job.id)}`);
}

function openHistory() {
  void router.push("/review/ai-jobs");
}

watch(() => props.refreshToken, () => void loadFirstPage());
onMounted(() => void loadFirstPage());
</script>

<template>
<section class="space-y-3 rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div>
        <h2 class="text-sm font-semibold">{{ mode === "all" ? "全部批量 AI 任务" : "批量 AI 任务" }}</h2>
        <p class="mt-0.5 text-xs text-slate-500">
          {{ mode === "all" ? `共 ${total} 个任务，点击查看逐图处理结果` : `最近显示 ${jobs.length} / ${total} 个任务` }}
        </p>
      </div>
      <button type="button" class="inline-flex items-center gap-1 rounded-md border border-slate-200 px-2.5 py-1.5 text-xs hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-800" :disabled="loading" @click="loadFirstPage">
        <RefreshCw :class="['h-3.5 w-3.5', loading ? 'animate-spin' : '']" /> 刷新
      </button>
    </div>

    <p v-if="error" class="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:bg-rose-950/40 dark:text-rose-300">{{ error }}</p>
    <div v-else-if="loading && !jobs.length" class="py-6 text-center text-xs text-slate-400">正在加载任务…</div>
    <div v-else-if="!jobs.length" class="py-6 text-center text-xs text-slate-400">暂无批量 AI 任务</div>
    <div v-else class="divide-y divide-slate-100 dark:divide-slate-800">
      <button
        v-for="job in jobs"
        :key="job.id"
        type="button"
        class="flex w-full flex-wrap items-center justify-between gap-x-4 gap-y-2 py-3 text-left hover:bg-slate-50/80 dark:hover:bg-slate-800/40"
        @click="openDetail(job)"
      >
        <span class="flex min-w-0 items-center gap-2">
          <StatusBadge :label="statusMeta[job.status]?.label || job.status" :tone="statusMeta[job.status]?.tone || 'slate'" />
          <span class="truncate text-xs font-medium">{{ modeLabel(job.mode) }} · {{ job.processed }}/{{ job.total }}</span>
          <span class="hidden truncate font-mono text-[10px] text-slate-400 sm:inline">{{ job.id }}</span>
        </span>
        <span class="flex items-center gap-3 text-[11px] text-slate-500">
          <span>通过 {{ job.succeeded }} · 阻断 {{ job.audit_blocked }} · 失败 {{ job.failed }}</span>
          <span>{{ fmtDate(job.created_at) }}</span>
        </span>
      </button>
    </div>

    <button
      v-if="mode === 'preview' && total > jobs.length"
      type="button"
      class="flex w-full items-center justify-center rounded-lg border border-slate-200 py-2 text-xs font-medium hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-800"
      @click="openHistory"
    >
      查看全部 {{ total }} 个任务
    </button>

    <button
      v-if="mode === 'all' && hasMore"
      type="button"
      class="flex w-full items-center justify-center gap-1 rounded-lg border border-slate-200 py-2 text-xs font-medium hover:bg-slate-50 disabled:opacity-50 dark:border-slate-700 dark:hover:bg-slate-800"
      :disabled="loadingMore"
      @click="loadMore"
    >
      <ChevronDown :class="['h-3.5 w-3.5', loadingMore ? 'animate-bounce' : '']" />
      {{ loadingMore ? "正在加载…" : "展开更多" }}
    </button>
  </section>
</template>
