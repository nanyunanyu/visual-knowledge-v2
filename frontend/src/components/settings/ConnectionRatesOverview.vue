<script setup lang="ts">
import { onMounted, ref } from "vue";
import { toast } from "../../api";
import { deleteConnectionRate, listConnectionRates, loadModelSettings } from "../../api/modelSettings";
import AppDialog from "../ui/AppDialog.vue";
import ModelRateEditor from "./ModelRateEditor.vue";

type Overview = Awaited<ReturnType<typeof listConnectionRates>>;
type Row = Overview["rates"][number];
const data = ref<Overview | null>(null);
const loading = ref(false);
const error = ref("");
const active = ref<Row | null>(null);
const quoteAvailable = ref(false);
const editorOpen = ref(false);

async function load() {
  loading.value = true;
  error.value = "";
  try { data.value = await listConnectionRates(); }
  catch (reason) { error.value = (reason as Error).message; }
  finally { loading.value = false; }
}

async function edit(row: Row) {
  if (loading.value) return;
  loading.value = true;
  try {
    const registry = await loadModelSettings();
    const provider = registry.providers.find((item) => item.id === row.provider_id);
    quoteAvailable.value = !!(provider?.api_key_configured && provider.enabled);
    active.value = row;
    editorOpen.value = true;
  } catch (reason) { toast.error((reason as Error).message); }
  finally { loading.value = false; }
}

async function remove(row: Row) {
  if (!data.value || loading.value) return;
  loading.value = true;
  try {
    await deleteConnectionRate(row.provider_id, row.model_id, data.value.revision);
    await load();
    toast.success("专属费率已删除");
  } catch (reason) { toast.error((reason as Error).message); }
  finally { loading.value = false; }
}

onMounted(load);
</script>

<template>
  <section class="space-y-3 rounded-xl border border-slate-200 bg-white p-4 text-sm dark:border-slate-800 dark:bg-slate-900">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h2 class="font-semibold">模型专属费率</h2>
      <button type="button" :disabled="loading" class="rounded border border-slate-200 px-3 py-1.5 text-xs dark:border-slate-700" @click="load">刷新</button>
    </div>
    <p v-if="error" role="alert" class="text-red-600 dark:text-red-400">{{ error }}</p>
    <p v-else-if="loading && !data" class="text-slate-500">加载中…</p>
    <p v-else-if="!data?.rates.length" class="text-slate-500">尚无专属费率。在模型目录中打开模型的「费用」添加。</p>
    <ul v-else class="divide-y divide-slate-100 dark:divide-slate-800">
      <li v-for="rate in data.rates" :key="rate.model_id" class="flex flex-wrap items-center justify-between gap-2 py-2">
        <div class="min-w-0">
          <p class="break-all font-medium">{{ rate.provider_name }} / {{ rate.model }}</p>
          <p class="text-xs text-slate-500">
            {{ rate.currency }} / 百万 Token · 输入 {{ rate.input_price_per_million }} · 输出 {{ rate.output_price_per_million }} · 缓存读取 {{ rate.cache_read_price_per_million ?? rate.input_price_per_million }}
            <span v-if="rate.currency !== data.currency"> · 待按当前币种定价</span>
            <span v-if="!rate.attached"> · 已移出目录</span>
          </p>
        </div>
        <button v-if="rate.attached" type="button" :aria-label="`编辑费率 ${rate.provider_name} ${rate.model}`"
          class="rounded border border-slate-200 px-3 py-1.5 text-xs dark:border-slate-700" :disabled="loading" @click="edit(rate)">编辑费率</button>
        <button v-else type="button" class="rounded border border-slate-200 px-3 py-1.5 text-xs text-red-600 dark:border-slate-700" :disabled="loading" @click="remove(rate)">删除专属费率</button>
      </li>
    </ul>
    <AppDialog v-model:open="editorOpen" title="编辑专属费率" :description="active ? `${active.provider_name} / ${active.model}` : ''">
      <ModelRateEditor v-if="editorOpen && active" :provider-id="active.provider_id" :model-id="active.model_id"
        :quote-available="quoteAvailable" @changed="load" />
    </AppDialog>
  </section>
</template>
