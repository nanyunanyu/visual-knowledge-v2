<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";
import { toast } from "../../api";
import { getUsageReportSettings, saveUsageReportSettings, sendUsageReport, type UsageReportSettings } from "../../api/alerts";

const state = ref<UsageReportSettings | null>(null);
const enabled = ref(false);
const interval = ref(1);
const unit = ref(60);
const selectedPeriods = ref<("today" | "month" | "total")[]>(["today", "total"]);
const nextRunLocal = ref("");
const loading = ref(false);
const saving = ref(false);
const sending = ref(false);
let timer: ReturnType<typeof setTimeout> | undefined;
let disposed = false;
const statusLabels = { pending: "等待发送／重试", sending: "发送中", sent: "发送成功", failed: "发送失败", cancelled: "已取消" };
function date(value: string | null) { return value ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" }) : "—"; }
function localInput(value: string | null) {
  if (!value) return "";
  const dateValue = new Date(Math.ceil(new Date(value).getTime() / 60_000) * 60_000);
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).formatToParts(dateValue);
  const part = (type: string) => parts.find((item) => item.type === type)?.value || "";
  return `${part("year")}-${part("month")}-${part("day")}T${part("hour")}:${part("minute")}`;
}
function defaultNextRun() {
  const firstWholeMinute = Math.ceil(Date.now() / 60_000) * 60_000;
  return localInput(new Date(firstWholeMinute + Number(interval.value) * Number(unit.value) * 60_000).toISOString());
}
function prepareNextRun() { if (enabled.value && !nextRunLocal.value) nextRunLocal.value = defaultNextRun(); }
function syncForm(saved: UsageReportSettings) {
  enabled.value = saved.enabled;
  unit.value = saved.interval_minutes % 1440 === 0 ? 1440 : saved.interval_minutes % 60 === 0 ? 60 : 1;
  interval.value = saved.interval_minutes / unit.value;
  selectedPeriods.value = [...saved.selected_periods];
  nextRunLocal.value = localInput(saved.next_run_at);
}
function scheduleStatusRefresh() {
  clearTimeout(timer);
  if (!disposed && (state.value?.last_status === "pending" || state.value?.last_status === "sending")) {
    timer = setTimeout(() => void refreshReadiness(), 5000);
  }
}
async function refreshReadiness() {
  try { state.value = await getUsageReportSettings(); }
  catch { /* A temporary status refresh failure must not erase an unsaved form. */ }
  finally { scheduleStatusRefresh(); }
}
async function load() {
  loading.value = true;
  try { state.value = await getUsageReportSettings(); syncForm(state.value); scheduleStatusRefresh(); }
  catch (error) { toast.error((error as Error).message); }
  finally { loading.value = false; }
}
async function save() {
  const minutes = Number(interval.value) * Number(unit.value);
  if (!Number.isInteger(Number(interval.value)) || Number(interval.value) <= 0 || !Number.isSafeInteger(minutes) || minutes < 1 || minutes > 525600) {
    toast.error("间隔请输入正整数，范围为 1 分钟至 365 天"); return;
  }
  if (!selectedPeriods.value.length) { toast.error("请至少选择一个统计范围"); return; }
  if (enabled.value && !nextRunLocal.value) { toast.error("请设置下次发送时间"); return; }
  const nextRunAt = enabled.value ? new Date(`${nextRunLocal.value}:00+08:00`) : null;
  if (nextRunAt && (!Number.isFinite(nextRunAt.getTime()) || nextRunAt.getTime() <= Date.now())) { toast.error("下次发送时间必须晚于当前时间（北京时间）"); return; }
  saving.value = true;
  try {
    state.value = await saveUsageReportSettings({ enabled: enabled.value, interval_minutes: minutes, selected_periods: selectedPeriods.value, next_run_at: nextRunAt?.toISOString() || null });
    syncForm(state.value);
    scheduleStatusRefresh();
    toast.success("定时用量汇总配置已保存");
  } catch (error) { toast.error((error as Error).message); }
  finally { saving.value = false; }
}
async function sendNow() {
  sending.value = true;
  try { await sendUsageReport(); toast.success("用量汇总已加入发送队列"); await refreshReadiness(); }
  catch (error) { toast.error((error as Error).message); }
  finally { sending.value = false; }
}
defineExpose({ refreshReadiness });
onMounted(load);
onUnmounted(() => { disposed = true; clearTimeout(timer); });
</script>

<template>
  <section class="space-y-4 rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
    <div><h2 class="text-sm font-semibold">定时用量汇总</h2><p class="mt-1 text-xs leading-5 text-slate-500">按所选统计范围发送 token 和费用，复用下方 SMTP 及收件人；此开关独立于生产预警邮件。</p></div>
    <p v-if="loading" class="text-xs text-slate-400">加载配置中…</p>
    <template v-else-if="state">
      <p v-if="!state.smtp_ready" class="rounded-lg bg-amber-50 p-3 text-xs text-amber-700 dark:bg-amber-950/30 dark:text-amber-400">请先在下方保存完整的邮件通知设置及收件人，再启用汇总或立即发送。</p>
      <label class="flex items-center gap-2 text-sm"><input v-model="enabled" type="checkbox" @change="prepareNextRun" />启用定时用量汇总</label>
      <fieldset class="space-y-2 text-sm">
        <legend class="font-medium">邮件统计范围</legend>
        <div class="flex flex-wrap gap-4">
          <label class="flex items-center gap-2"><input v-model="selectedPeriods" type="checkbox" value="today" />当天</label>
          <label class="flex items-center gap-2"><input v-model="selectedPeriods" type="checkbox" value="month" />本月</label>
          <label class="flex items-center gap-2"><input v-model="selectedPeriods" type="checkbox" value="total" />累计</label>
        </div>
      </fieldset>
      <div class="flex flex-wrap items-center gap-2 text-sm">
        <label for="usage-report-interval">每隔</label>
        <input id="usage-report-interval" v-model.number="interval" type="number" min="1" step="1" class="w-28 rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-700 dark:bg-slate-950" />
        <select v-model.number="unit" aria-label="汇总间隔单位" class="rounded-lg border border-slate-200 bg-white px-3 py-2 dark:border-slate-700 dark:bg-slate-950"><option :value="1">分钟</option><option :value="60">小时</option><option :value="1440">天</option></select>
        <span>发送一次</span>
      </div>
      <label class="block max-w-sm space-y-1 text-sm">下次发送时间（北京时间）<input v-model="nextRunLocal" type="datetime-local" :disabled="!enabled" class="w-full rounded-lg border border-slate-200 px-3 py-2 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-950" /></label>
      <p class="text-xs leading-5 text-slate-500">最小间隔 1 分钟，最大 365 天。下次发送时间作为后续间隔的起点；零消耗也发送。当天和本月按北京时间日历边界起算，累计包含数据库全部历史调用。不同币种分别列出，未知用量或费用会单独注明。</p>
      <dl class="grid gap-3 rounded-lg bg-slate-50 p-3 text-xs sm:grid-cols-2 dark:bg-slate-950">
        <div><dt class="text-slate-500">下次发送（北京时间）</dt><dd class="mt-1">{{ date(state.next_run_at) }}</dd></div>
        <div><dt class="text-slate-500">上次成功（北京时间）</dt><dd class="mt-1">{{ date(state.last_sent_at) }}</dd></div>
        <div><dt class="text-slate-500">最近发送状态</dt><dd class="mt-1">{{ state.last_status ? statusLabels[state.last_status] : '尚未发送' }}<span v-if="state.attempts"> · 已尝试 {{ state.attempts }}/5 次</span></dd></div>
        <div v-if="state.last_error"><dt class="text-slate-500">最近错误</dt><dd class="mt-1 text-rose-600">{{ state.last_error }}</dd></div>
      </dl>
      <div class="flex flex-wrap gap-2">
        <button type="button" :disabled="saving" class="rounded-lg bg-slate-900 px-3.5 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-sky-500 dark:text-slate-950" @click="save">{{ saving ? '保存中…' : '保存汇总配置' }}</button>
        <button type="button" :disabled="sending || !state.smtp_ready" class="rounded-lg border border-slate-200 px-3.5 py-2 text-sm disabled:opacity-50 dark:border-slate-700" @click="sendNow">{{ sending ? '提交中…' : '立即发送' }}</button>
        <button type="button" class="rounded-lg px-3 py-2 text-xs text-slate-500" @click="refreshReadiness">刷新状态</button>
      </div>
    </template>
    <button v-else type="button" class="text-sm text-sky-600" @click="load">加载失败，点击重试</button>
  </section>
</template>
