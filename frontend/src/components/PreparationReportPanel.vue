<script setup lang="ts">
import { ref, watch } from "vue";
import { api, fmtDate, toast, type PreparationReport, type PreparationReportSummary } from "../api";

const props = defineProps<{ siteId: string; refreshKey?: string }>();
const reports = ref<PreparationReportSummary[]>([]);
const selected = ref("");
const report = ref<PreparationReport | null>(null);
const loading = ref(false);
let revision = 0;
const phases: Record<string, string> = {prepare: "准备", expansion: "分批补验", mapping: "抽样探测", authoring: "编写脚本", verification: "独立验收", repair: "修正脚本"};
const labels: Record<string, string> = { running: "进行中", mapped: "候选盘点已保存", passed: "验收通过", candidate: "候选待处理", failed: "失败", timeout: "达到时限", cancelled: "已取消", interrupted: "任务中断", blocked: "受阻" };

async function loadReport() {
  if (!selected.value) { report.value = null; return; }
  const id = selected.value;
  const result = await api<PreparationReport>(`/sites/${props.siteId}/preparation-reports/${id}`);
  if (id === selected.value) report.value = result;
}
async function load() {
  const rev = ++revision;
  loading.value = true;
  try {
    const result = await api<{ items: PreparationReportSummary[] }>(`/sites/${props.siteId}/preparation-reports`);
    if (rev !== revision) return;
    const previousLatest = reports.value[0]?.id;
    reports.value = result.items;
    if (!selected.value || selected.value === previousLatest) selected.value = result.items[0]?.id || "";
    await loadReport();
  } catch (e) { toast.error((e as Error).message); }
  finally { if (rev === revision) loading.value = false; }
}
watch(() => [props.siteId, props.refreshKey], () => { void load(); }, { immediate: true });
</script>

<template>
  <div class="space-y-4 rounded-xl border border-slate-200 bg-white p-4 text-xs dark:border-slate-800 dark:bg-slate-900">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <h3 class="text-sm font-semibold">探测与栏目验收报告</h3>
      <select v-if="reports.length" v-model="selected" class="max-w-full rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" @change="loadReport().catch(e => toast.error(e.message))">
        <option v-for="r in reports" :key="r.id" :value="r.id">{{ fmtDate(r.created_at) }} · {{ labels[r.status] || r.status }}</option>
      </select>
      <button type="button" class="rounded border px-3 py-1.5 disabled:opacity-50" :disabled="loading" @click="load">刷新报告</button>
    </div>
    <p v-if="!report" class="py-6 text-center text-slate-500">{{ loading ? '正在读取报告…' : '尚无新规则下的探测报告，可编写采集器或复验已有版本。' }}</p>
    <template v-else>
      <div class="flex flex-wrap gap-4 rounded-lg bg-slate-50 p-3 dark:bg-slate-950">
        <span>{{ labels[report.status] || report.status }}</span>
        <span>已耗时 {{ Math.round(report.elapsed_seconds || 0) }} 秒 / {{ report.config?.prepare_timeout_minutes || '—' }} 分钟</span>
        <span>探测 {{ report.budget?.probes || 0 }} / {{ report.config?.prepare_probe_limit || '—' }}</span>
        <span>推理 {{ report.budget?.turns || 0 }} 轮 · 试跑 {{ report.budget?.trials || 0 }} 次 · 修正 {{ report.budget?.repairs || 0 }} 次 · 模型重试 {{ report.budget?.retries || 0 }} 次</span>
      </div>
      <div v-if="report.first_trial || report.resume_report_id" class="flex flex-wrap gap-4 text-slate-600 dark:text-slate-300">
        <span v-if="report.resume_report_id">已载入 {{ report.reused_scopes || 0 }} 个历史栏目线索</span>
        <span v-if="report.first_trial?.seconds != null">首次试跑用时 {{ report.first_trial.seconds }} 秒 · 此前探测 {{ report.first_trial.probes }} 次</span>
        <span v-if="report.batch">已进入第 {{ report.batch }} 批补验</span>
      </div>
      <div v-if="report.phase_seconds" class="flex flex-wrap gap-x-5 gap-y-1 text-slate-500">
        <span v-for="(seconds, key) in report.phase_seconds" :key="key">{{ phases[key] || key }} {{ seconds }} 秒</span>
      </div>
      <table v-if="Object.keys(report.stage_usage || {}).length" class="w-full text-right tabular-nums">
        <thead class="text-slate-500"><tr><th class="text-left">模型调用阶段</th><th>次数</th><th>输入 Token</th><th>其中缓存</th><th>输出 Token</th></tr></thead>
        <tbody><tr v-for="(u, key) in report.stage_usage" :key="key" class="border-t border-slate-100 dark:border-slate-800">
          <td class="py-2 text-left">{{ phases[key] || key }}</td><td>{{ u.calls }}</td><td>{{ u.input.toLocaleString() }}</td>
          <td>{{ u.cached.toLocaleString() }}</td><td>{{ u.output.toLocaleString() }}</td>
        </tr></tbody>
      </table>
      <details v-if="report.stop_reason" class="break-all rounded-lg bg-amber-50 p-3 text-amber-800 dark:bg-amber-950/40 dark:text-amber-200"><summary class="cursor-pointer">{{ report.stop_reason.slice(0, 72) }}</summary>{{ report.stop_reason }}</details>
      <p v-if="report.phase" class="text-slate-500">最近阶段 · {{ phases[report.phase] || report.phase }}</p>
      <p v-if="report.verification?.pending_scope_keys?.length" class="break-all text-amber-700 dark:text-amber-300">待核查栏目 {{ report.verification.pending_scope_keys.join("、") }}</p>
      <p class="text-slate-500">{{ report.adapter_id ? '已保存候选或复验版本' : '当前报告尚未关联脚本版本' }}；活动版本以站点标记为准。代表栏目验收不能证明全站已采完。</p>
      <div v-if="report.verification?.scope_results" class="space-y-2">
        <div class="font-medium">发现 {{ report.verification.total_scopes || 0 }} 个有效栏目 · 计划验收 {{ report.verification.selected_scopes || 0 }} 个 · 已通过 {{ report.verification.verified_scopes || 0 }} 个 · 未通过 {{ report.verification.scope_results.filter(s => !s.passed).length }} 个 · 待验 {{ report.verification.untested_scopes?.length || 0 }} 个</div>
        <p v-if="report.verification.untested_scopes?.length" class="break-all text-slate-500">未抽验栏目：{{ report.verification.untested_scopes.join('、') }}</p>
        <p v-for="issue in report.verification.issues" :key="issue" class="text-rose-600">{{ issue }}</p>
        <div class="overflow-x-auto">
          <table class="w-full text-left">
            <thead class="border-b text-slate-500"><tr><th class="p-2">栏目</th><th class="p-2">结果</th><th class="p-2">首轮 / 续采条目</th><th class="p-2">分页依据与缺项</th></tr></thead>
            <tbody>
              <tr v-for="s in report.verification.scope_results" :key="s.scope_key" class="border-b border-slate-100 dark:border-slate-800">
                <td class="p-2">{{ s.label || s.scope_key }}</td>
                <td class="p-2" :class="s.passed ? 'text-emerald-600' : 'text-rose-600'">{{ s.passed ? '通过' : '未通过' }}<div class="text-slate-500">{{ s.completion }}</div></td>
                <td class="p-2">{{ s.run1_items ?? '—' }} / {{ s.run2_items ?? '—' }}<div class="text-slate-500">有效样图 {{ s.valid_sample_count ?? 0 }}</div></td>
                <td class="max-w-lg p-2 break-all"><p>{{ s.cursor_resume_check?.reason }}</p><p v-for="issue in s.issues" :key="issue" class="text-rose-600">{{ issue }}</p></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <details class="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
        <summary class="cursor-pointer font-medium">真实探测记录（{{ report.receipts?.length || 0 }} 条）</summary>
        <div v-for="r in report.receipts" :key="r.id" class="mt-3 border-t border-slate-100 pt-2 dark:border-slate-800">
          <div>{{ r.stage }} · {{ r.kind }} · HTTP {{ r.status }} · {{ r.facts?.count ?? r.image_count }} 个来源条目</div>
          <a :href="r.final_url || r.url" target="_blank" rel="noopener noreferrer" class="block break-all text-sky-600 underline">{{ r.final_url || r.url }}</a>
          <p class="break-all text-slate-400">证据 {{ r.id }}</p>
          <p v-if="r.error || r.facts?.error" class="text-rose-600">{{ r.error || r.facts?.error }}</p>
        </div>
      </details>
      <p v-if="report.usage" class="text-slate-500">已记录用量：输入 {{ report.usage.input_tokens ?? '未知' }} / 输出 {{ report.usage.output_tokens ?? '未知' }} Token · 费用 {{ report.usage.cost ?? '未知' }}<span v-if="report.usage.unknown_calls"> · {{ report.usage.unknown_calls }} 次用量未知</span></p>
    </template>
  </div>
</template>
