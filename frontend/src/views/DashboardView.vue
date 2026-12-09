<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { api, fmtDate, SITE_STATUS_META, type Data } from "../api";
import StatusBadge from "../components/ui/StatusBadge.vue";

const router = useRouter();
const loading = ref(true);
const dash = ref<Data | null>(null);

const groupedMatrix = computed(() => {
  const groups: Record<string, Data[]> = {};
  for (const item of (dash.value?.discipline_matrix || []) as Data[]) {
    (groups[item.category] ||= []).push(item);
  }
  return groups;
});

async function load() {
  loading.value = true;
  try {
    dash.value = await api("/dashboard");
  } finally {
    loading.value = false;
  }
}

onMounted(() => void load());
</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div>
        <h1 class="text-xl font-bold tracking-tight">生产总览</h1>
        <p class="mt-0.5 text-sm text-slate-500 dark:text-slate-400">以站点完结度与 30 学科缺口为核心的生产监控面板</p>
      </div>
      <div class="flex items-center gap-2">
        <button
          type="button"
          class="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900 dark:hover:bg-slate-800"
          @click="load"
        >
          刷新
        </button>
        <button
          type="button"
          class="rounded-lg bg-slate-900 px-3.5 py-1.5 text-sm font-medium text-white hover:bg-slate-800 dark:bg-sky-500 dark:hover:bg-sky-400"
          @click="router.push('/sites')"
        >
          前往站点台账
        </button>
      </div>
    </div>

    <div v-if="dash" class="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      <div class="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
        <div class="text-xs font-medium text-slate-500">已登记站点 / 已采尽</div>
        <div class="mt-2 flex items-baseline gap-2 tabular-nums">
          <span class="text-2xl font-bold">{{ dash.sites }}</span>
          <span class="text-xs text-emerald-600 dark:text-emerald-400">已采尽 {{ dash.site_statuses?.exhausted || 0 }}</span>
          <span class="text-xs text-amber-600 dark:text-amber-400">待续采 {{ dash.site_statuses?.partial || 0 }}</span>
        </div>
      </div>

      <div class="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
        <div class="text-xs font-medium text-slate-500">累计入库资产</div>
        <div class="mt-2 flex items-baseline gap-2 tabular-nums">
          <span class="text-2xl font-bold">{{ dash.assets }}</span>
          <span class="text-xs text-emerald-600 dark:text-emerald-400">AI 审过 {{ dash.audit_statuses?.passed || 0 }}</span>
          <span class="text-xs text-sky-600 dark:text-sky-400">可导出 {{ dash.exportable_assets || 0 }}</span>
        </div>
      </div>

      <div class="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
        <div class="text-xs font-medium text-slate-500">告警与门禁</div>
        <div class="mt-2 flex items-baseline gap-3 tabular-nums">
          <button type="button" class="text-left hover:underline" @click="router.push('/sites?status=suspect_incomplete')">
            <span class="text-2xl font-bold text-rose-600 dark:text-rose-400">{{ dash.site_statuses?.suspect_incomplete || 0 }}</span>
            <span class="ml-1 text-xs text-slate-500">疑似漏采站</span>
          </button>
          <button type="button" class="text-left hover:underline" @click="router.push('/quality')">
            <span class="text-lg font-semibold text-amber-600 dark:text-amber-400">{{ dash.quality_review }}</span>
            <span class="ml-1 text-xs text-slate-500">待质检图</span>
          </button>
        </div>
      </div>

      <div class="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
        <div class="text-xs font-medium text-slate-500">AI 模型调用与消耗</div>
        <div class="mt-2 flex items-baseline gap-2 tabular-nums">
          <span class="text-2xl font-bold">{{ dash.model_calls }}</span>
          <span class="text-xs text-slate-500">次 · {{ Number(dash.model_tokens || 0).toLocaleString() }} tokens</span>
        </div>
      </div>
    </div>

    <div v-if="dash" class="grid gap-6 lg:grid-cols-3">
      <section class="rounded-xl border border-slate-200 bg-white p-5 lg:col-span-2 dark:border-slate-800 dark:bg-slate-900">
        <div class="mb-4 flex items-center justify-between">
          <h2 class="text-sm font-semibold">六大类 30 学科覆盖矩阵（★ 为重点学科）</h2>
          <span class="text-xs text-slate-400">数字为：AI 审过 / 总入库</span>
        </div>
        <div class="grid gap-4 md:grid-cols-2">
          <div v-for="(items, cat) in groupedMatrix" :key="cat" class="rounded-lg border border-slate-100 p-3 dark:border-slate-800">
            <div class="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">{{ cat }}</div>
            <div class="space-y-1.5">
              <button
                v-for="sub in items"
                :key="sub.subject"
                type="button"
                class="flex w-full items-center justify-between rounded px-1.5 py-1 text-left text-xs hover:bg-slate-50 dark:hover:bg-slate-800"
                @click="router.push({ path: '/review', query: { subfield: sub.subject } })"
              >
                <span class="flex items-center gap-1 font-medium">
                  <span v-if="sub.priority" class="text-amber-500">★</span>
                  <span>{{ sub.subject }}</span>
                </span>
                <span class="tabular-nums text-slate-500">
                  <strong class="text-slate-900 dark:text-slate-100">{{ sub.audit_passed ?? 0 }}</strong> / {{ sub.total }}
                </span>
              </button>
            </div>
          </div>
        </div>
      </section>

      <section class="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
        <h2 class="mb-4 text-sm font-semibold">最近采集运行</h2>
        <div v-if="!dash.recent_runs?.length" class="py-10 text-center text-sm text-slate-400">暂无运行记录</div>
        <div v-else class="space-y-3">
          <button
            v-for="run in dash.recent_runs"
            :key="run.id"
            type="button"
            class="block w-full rounded-lg border border-slate-100 p-3 text-left transition hover:border-slate-300 dark:border-slate-800 dark:hover:border-slate-700"
            @click="router.push(`/sites/${run.site_id}`)"
          >
            <div class="flex items-center justify-between gap-2">
              <span class="truncate text-sm font-medium">{{ run.site_name }}</span>
              <StatusBadge
                :label="SITE_STATUS_META[run.status]?.label || run.status"
                :tone="SITE_STATUS_META[run.status]?.tone"
              />
            </div>
            <div class="mt-1 flex items-center justify-between text-xs text-slate-500 tabular-nums">
              <span>扫 {{ run.pages_scanned }} 页 · 入库 {{ run.items_ingested }} 张</span>
              <span>{{ fmtDate(run.created_at) }}</span>
            </div>
          </button>
        </div>
      </section>
    </div>
  </div>
</template>
