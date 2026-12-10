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
const showResolvedAlerts = ref(false);
const visibleAlerts = computed(() => (dash.value?.alerts || []).filter((alert: Data) => showResolvedAlerts.value || alert.status !== "resolved"));
const resolvedAlerts = computed(() => (dash.value?.alerts || []).filter((alert: Data) => alert.status === "resolved").length);
const pendingAlerts = computed(() => (dash.value?.alerts || []).filter((alert: Data) => alert.status !== "resolved").length);

async function load() {
  loading.value = true;
  try {
    dash.value = await api("/dashboard");
  } finally {
    loading.value = false;
  }
}

function money(value: unknown, currency = String(dash.value?.model_currency || "USD")) {
  return `${Number(value || 0).toFixed(4)} ${currency}`;
}

function compactNumber(value: unknown) {
  return new Intl.NumberFormat("zh-CN", { notation: "compact", maximumFractionDigits: 2 }).format(Number(value || 0));
}

function stageLabel(stage: string) {
  const labels: Record<string, string> = {
    recognition: "视觉初筛", generation: "知识点生成", audit: "模型审核", audit_fix: "审核修正",
    site_map: "站点盘点", site_author: "脚本编写", discovery_run: "来源探索", unattributed: "其他",
  };
  return labels[stage] || stage;
}

async function acknowledgeAlert(id: number) {
  try {
    await api(`/alerts/${id}/acknowledge`, { method: "POST" });
    await load();
  } catch (e) {
    console.error(e);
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

    <div v-if="dash" class="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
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

    </div>

    <section v-if="dash" class="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h2 class="text-sm font-semibold">AI 模型调用与消耗</h2>
        <button type="button" class="text-xs text-slate-500 hover:text-sky-600" @click="router.push('/settings')">费率与预算设置 →</button>
      </div>
      <div class="mt-4 grid gap-5 sm:grid-cols-2 xl:grid-cols-4">
        <div class="min-w-0">
          <div class="text-xs text-slate-500">今日预估费用 <span class="ml-1 text-slate-400">{{ dash.model_currency }}</span></div>
          <div class="mt-2 break-all text-3xl font-semibold tracking-tight tabular-nums">{{ Number(dash.model_cost_today || 0).toFixed(4) }}</div>
          <p class="mt-2 text-xs text-slate-400">{{ dash.daily_budget ? '每日预算 ' + money(dash.daily_budget) : '未设置每日预算' }}</p>
        </div>
        <div class="min-w-0">
          <div class="text-xs text-slate-500">本月预估费用 <span class="ml-1 text-slate-400">{{ dash.model_currency }}</span></div>
          <div class="mt-2 break-all text-3xl font-semibold tracking-tight tabular-nums">{{ Number(dash.model_cost_month || 0).toFixed(4) }}</div>
          <p class="mt-2 text-xs text-slate-400">{{ dash.monthly_budget ? '每月预算 ' + money(dash.monthly_budget) : '未设置每月预算' }}</p>
        </div>
        <div class="min-w-0">
          <div class="text-xs text-slate-500">今日 Token</div>
          <div class="mt-2 text-3xl font-semibold tracking-tight tabular-nums" :title="Number(dash.model_tokens_today || 0).toLocaleString()">{{ compactNumber(dash.model_tokens_today) }}</div>
          <p class="mt-2 text-xs text-slate-400">本月 {{ compactNumber(dash.model_tokens_month) }} · 累计 {{ compactNumber(dash.model_tokens) }}</p>
        </div>
        <div class="min-w-0">
          <div class="text-xs text-slate-500">今日调用 <span class="ml-1 text-slate-400">次</span></div>
          <div class="mt-2 text-3xl font-semibold tracking-tight tabular-nums">{{ Number(dash.model_calls_today || 0).toLocaleString() }}</div>
          <p class="mt-2 text-xs text-slate-400">本月 {{ Number(dash.model_calls_month || 0).toLocaleString() }} · 累计 {{ Number(dash.model_calls || 0).toLocaleString() }}</p>
        </div>
      </div>
      <p v-if="dash.unknown_cost_calls" class="mt-4 border-t border-slate-100 pt-3 text-xs text-amber-600 dark:border-slate-800 dark:text-amber-400">{{ Number(dash.unknown_cost_calls).toLocaleString() }} 次历史调用缺少用量或费率；预估费用仅包含可计价请求。</p>
    </section>

    <section v-if="dash" class="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
      <div class="mb-3 flex items-center justify-between">
        <h2 class="text-sm font-semibold">生产预警</h2>
        <div class="flex items-center gap-3">
          <button v-if="resolvedAlerts" type="button" class="text-xs text-slate-400 hover:text-slate-600" @click="showResolvedAlerts = !showResolvedAlerts">{{ showResolvedAlerts ? '收起已恢复' : '查看已恢复（' + resolvedAlerts + '）' }}</button>
          <span class="text-xs text-slate-500">{{ pendingAlerts }} 条待处理</span>
        </div>
      </div>
      <div v-if="!visibleAlerts.length" class="py-5 text-center text-sm text-slate-400">当前无待处理预警</div>
      <div v-else class="space-y-2">
        <div v-for="alert in visibleAlerts" :key="alert.id" class="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-100 px-3 py-2.5 dark:border-slate-800">
          <div class="min-w-0">
            <div class="flex items-center gap-2 text-sm font-medium">
              <span :class="alert.status === 'resolved' ? 'text-emerald-600 dark:text-emerald-400' : alert.severity === 'critical' ? 'text-rose-600 dark:text-rose-400' : 'text-amber-600 dark:text-amber-400'">{{ alert.status === 'resolved' ? '已恢复' : alert.severity === 'critical' ? '严重' : '提醒' }}</span>
              <span>{{ alert.title }}</span>
            </div>
            <p class="mt-0.5 text-xs text-slate-500">{{ alert.detail }}</p>
          </div>
          <button v-if="alert.status === 'active'" type="button" class="rounded border border-slate-200 px-2.5 py-1 text-xs hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-800" @click="acknowledgeAlert(alert.id)">确认处理</button>
          <span v-else-if="alert.status === 'acknowledged'" class="text-xs text-slate-400">已确认</span>
          <span v-else class="text-xs text-emerald-600 dark:text-emerald-400">{{ fmtDate(alert.resolved_at) }}</span>
        </div>
      </div>
    </section>

    <section v-if="dash" class="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
      <div class="mb-3 flex items-center justify-between">
        <h2 class="text-sm font-semibold">最近模型费用记录</h2>
        <span class="text-xs text-slate-400">最近 20 次模型请求</span>
      </div>
      <div v-if="!dash.recent_model_usage?.length" class="py-5 text-center text-sm text-slate-400">暂无模型请求记录</div>
      <div v-else class="overflow-x-auto">
        <table class="w-full min-w-[720px] text-left text-xs">
          <thead class="text-slate-500">
            <tr class="border-b border-slate-100 dark:border-slate-800">
              <th class="py-2 pr-3 font-medium">时间</th><th class="py-2 pr-3 font-medium">模型／阶段</th><th class="py-2 pr-3 font-medium">站点</th><th class="py-2 pr-3 font-medium">输入／输出 Token</th><th class="py-2 pr-3 font-medium">预估费用</th><th class="py-2 font-medium">状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="entry in dash.recent_model_usage" :key="entry.id" class="border-b border-slate-50 last:border-0 dark:border-slate-800/70">
              <td class="py-2.5 pr-3 whitespace-nowrap text-slate-500">{{ fmtDate(entry.created_at) }}</td>
              <td class="py-2.5 pr-3"><div class="font-medium">{{ entry.model }}</div><div class="mt-0.5 text-slate-400">{{ stageLabel(entry.stage) }}</div></td>
              <td class="py-2.5 pr-3">{{ entry.site_name }}</td>
              <td class="py-2.5 pr-3 tabular-nums">{{ entry.usage_known ? `${Number(entry.input_tokens).toLocaleString()} / ${Number(entry.output_tokens).toLocaleString()}` : '用量未知' }}</td>
              <td class="py-2.5 pr-3 tabular-nums">{{ entry.cost === null ? '待定价' : money(entry.cost, entry.currency) }}</td>
              <td class="py-2.5"><span :class="entry.status === 'succeeded' ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400'">{{ entry.status === 'succeeded' ? '成功' : '失败' }}</span></td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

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
