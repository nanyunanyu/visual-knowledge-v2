<script setup lang="ts">
import { onMounted, ref } from "vue";
import { toast } from "../../api";
import HelpTooltip from "../ui/HelpTooltip.vue";
import { getProductionAlertSettings, saveProductionAlertSettings, type ProductionAlertSettings } from "../../api/alerts";

type RulesDraft = Omit<ProductionAlertSettings, "no_ingest_hours" | "token_without_ingest_threshold"> & {
  no_ingest_hours: number | "";
  token_without_ingest_threshold: number | "";
};

const form = ref<RulesDraft | null>(null);
const loading = ref(true);
const saving = ref(false);

async function load() {
  loading.value = true;
  try {
    form.value = await getProductionAlertSettings();
  } catch (error) {
    toast.error((error as Error).message);
  } finally {
    loading.value = false;
  }
}

async function save() {
  if (!form.value || saving.value) return;
  const hours = form.value.no_ingest_hours;
  const tokens = form.value.token_without_ingest_threshold;
  if (typeof hours !== "number" || !Number.isSafeInteger(hours) || hours < 1 || hours > 720) {
    toast.error("未入库时长请输入 1–720 的整数小时");
    return;
  }
  if (typeof tokens !== "number" || !Number.isSafeInteger(tokens) || tokens < 1 || tokens > 1_000_000_000_000) {
    toast.error("Token 阈值请输入 1–1,000,000,000,000 的整数");
    return;
  }
  saving.value = true;
  try {
    form.value = await saveProductionAlertSettings({
      ...form.value,
      no_ingest_hours: hours,
      token_without_ingest_threshold: tokens,
    });
    toast.success("生产异常规则已保存");
  } catch (error) {
    toast.error((error as Error).message);
  } finally {
    saving.value = false;
  }
}

onMounted(load);
</script>

<template>
  <section id="production-alert-rules" class="space-y-4 rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
    <div class="flex items-center gap-1">
      <h2 class="text-sm font-semibold">生产异常规则配置</h2>
      <HelpTooltip label="生产异常规则说明" text="全局生效，保存后通常一分钟内更新。关闭规则或提高阈值后，不再满足条件的预警自动恢复。邮件由下方通知开关控制。" />
    </div>
    <p v-if="loading" class="text-xs text-slate-400" role="status">加载规则配置中…</p>
    <form v-else-if="form" class="space-y-4" novalidate @submit.prevent="save">
      <div class="grid gap-4 md:grid-cols-2">
        <fieldset :disabled="saving" class="space-y-3 rounded-lg border border-slate-100 p-4 dark:border-slate-800">
          <legend class="px-1 text-sm font-medium">未成功入库预警</legend>
          <label class="flex items-center gap-2 text-sm">
            <input v-model="form.no_ingest_enabled" type="checkbox" />启用未入库预警
          </label>
          <div class="flex items-center gap-1 text-xs text-slate-500">
            <label for="no-ingest-hours">连续未入库时长（小时）</label>
            <HelpTooltip label="未入库预警说明" text="输入 1–720 的整数。仅监控排队或运行中的采集任务，从任务起点与最近新增入库时间的较晚者计时，达到阈值触发提醒。" />
          </div>
          <input id="no-ingest-hours" v-model.number="form.no_ingest_hours" type="number" min="1" max="720" step="1" required :disabled="!form.no_ingest_enabled" class="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm disabled:opacity-50 dark:border-slate-700 dark:bg-slate-950" />
        </fieldset>
        <fieldset :disabled="saving" class="space-y-3 rounded-lg border border-slate-100 p-4 dark:border-slate-800">
          <legend class="px-1 text-sm font-medium">大量 Token 消耗但无新增数据</legend>
          <label class="flex items-center gap-2 text-sm">
            <input v-model="form.token_without_ingest_enabled" type="checkbox" />启用 Token 无新增预警
          </label>
          <div class="flex items-center gap-1 text-xs text-slate-500">
            <label for="token-without-ingest-threshold">Token 阈值</label>
            <HelpTooltip label="Token 无新增预警说明" text="输入 1–1 万亿的整数。累计最近新增入库后的已知输入与输出 token，含采集、识图、审核，任务结束后仍监控。无入库记录时从站点创建起算；去重不算新增，缓存 token 不重复计入。达到阈值触发严重预警。" />
          </div>
          <input id="token-without-ingest-threshold" v-model.number="form.token_without_ingest_threshold" type="number" min="1" max="1000000000000" step="1" required :disabled="!form.token_without_ingest_enabled" class="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm disabled:opacity-50 dark:border-slate-700 dark:bg-slate-950" />
        </fieldset>
      </div>
      <button type="submit" :disabled="saving" class="rounded-lg bg-slate-900 px-3.5 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-sky-500 dark:text-slate-950">{{ saving ? '保存中…' : '保存规则配置' }}</button>
    </form>
    <p v-else class="text-xs text-rose-600 dark:text-rose-400" role="alert">规则配置加载失败。<button type="button" class="ml-2 underline" @click="load">重试</button></p>
  </section>
</template>
