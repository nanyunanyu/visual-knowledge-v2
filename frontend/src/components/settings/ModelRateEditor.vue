<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { fmtDate, toast } from "../../api";
import { fetchBillingModels, type TokenRate } from "../../api/alerts";
import { deleteConnectionRate, getConnectionRate, saveConnectionRate, type ConnectionRateStatus } from "../../api/modelSettings";

const props = defineProps<{ providerId: string; modelId: string; quoteAvailable: boolean }>();
const emit = defineEmits<{ changed: [] }>();
const rates = [
  { key: "input_price_per_million", label: "输入单价" },
  { key: "output_price_per_million", label: "输出单价" },
  { key: "cache_read_price_per_million", label: "缓存读取单价" },
] as const;
const status = ref<ConnectionRateStatus | null>(null);
const fields = ref<Record<typeof rates[number]["key"], number | "">>({
  input_price_per_million: "", output_price_per_million: "", cache_read_price_per_million: "",
});
const source = ref({ price_source: "manual", price_fetched_at: null as string | null, reference_price: false });
const busy = ref("");
const error = ref("");
const effective = computed(() => status.value?.source === "connection" ? status.value.connection_rate : status.value?.shared_rate);

function setFields(rate?: Partial<TokenRate> | null) {
  for (const { key } of rates) fields.value[key] = rate?.[key] ?? "";
  source.value = {
    price_source: rate?.price_source ?? "manual",
    price_fetched_at: rate?.price_fetched_at ?? null,
    reference_price: rate?.reference_price ?? false,
  };
}

function applyStatus(next: ConnectionRateStatus) {
  status.value = next;
  setFields(next.source === "connection" ? next.connection_rate : next.shared_rate);
}

async function run(label: string, action: () => Promise<void>) {
  if (busy.value) return;
  busy.value = label;
  error.value = "";
  try { await action(); }
  catch (reason) { error.value = (reason as Error).message; }
  finally { busy.value = ""; }
}

async function load() {
  await run("load", async () => applyStatus(await getConnectionRate(props.providerId, props.modelId)));
}

function fetchQuote() {
  return run("quote", async () => {
    const result = await fetchBillingModels({ provider_id: props.providerId, model_id: props.modelId });
    const quote = result.models[0];
    if (!quote || quote.input_price_per_million === null || quote.output_price_per_million === null) {
      throw new Error(quote?.price_error || "暂无可用参考价，请手动填写。");
    }
    if (quote.currency !== status.value?.currency) {
      throw new Error(`参考价为 ${quote.currency}，当前按 ${status.value?.currency} 计费，请按账单币种填写。`);
    }
    setFields({ ...quote, input_price_per_million: quote.input_price_per_million, output_price_per_million: quote.output_price_per_million });
    toast.info("已填入参考价，保存后生效");
  });
}

function save() {
  const current = status.value;
  if (!current) return;
  const { input_price_per_million: input, output_price_per_million: output, cache_read_price_per_million: cache } = fields.value;
  if (input === "" || output === "") { error.value = "请填写输入和输出单价。"; return; }
  return run("save", async () => {
    applyStatus(await saveConnectionRate(props.providerId, props.modelId, current.revision, {
      currency: current.currency, input_price_per_million: input, output_price_per_million: output,
      cache_read_price_per_million: cache === "" ? null : cache, ...source.value,
    }));
    emit("changed");
    toast.success("专属费率已保存");
  });
}

function restore() {
  const current = status.value;
  if (!current) return;
  return run("delete", async () => {
    await deleteConnectionRate(props.providerId, props.modelId, current.revision);
    applyStatus(await getConnectionRate(props.providerId, props.modelId));
    emit("changed");
    toast.success(status.value?.source === "shared" ? "已恢复通用费率" : "已删除专属费率，当前未定价");
  });
}

watch(() => [props.providerId, props.modelId], load, { immediate: true });
</script>

<template>
  <div class="space-y-3 text-sm">
    <p v-if="error" role="alert" class="text-red-600 dark:text-red-400">{{ error }}</p>
    <template v-if="status">
      <div class="rounded-lg bg-slate-50 px-3 py-2 dark:bg-slate-950">
        <p class="font-medium">{{ { connection: "生效价 · 连接专属", shared: "生效价 · 通用费率", unpriced: "未定价" }[status.source] }}</p>
        <p class="text-xs text-slate-500">{{ status.currency }} / 百万 Token
          <template v-if="effective"> · 输入 {{ effective.input_price_per_million }} · 输出 {{ effective.output_price_per_million }} · 缓存读取 {{ effective.cache_read_price_per_million ?? effective.input_price_per_million }}</template>
        </p>
        <p v-if="status.connection_rate && status.connection_rate.currency !== status.currency" class="text-xs text-amber-700 dark:text-amber-400">
          保存的专属价为 {{ status.connection_rate.currency }}，请按当前账单币种重新定价。
        </p>
      </div>
      <form class="space-y-3" @submit.prevent="save">
        <div class="grid gap-3 sm:grid-cols-3">
          <label v-for="rate in rates" :key="rate.key" class="space-y-1 text-xs text-slate-600 dark:text-slate-300">
            {{ rate.label }}（{{ status.currency }}）
            <input v-model.number="fields[rate.key]" type="number" min="0" max="1000000" step="any"
              :required="rate.key !== 'cache_read_price_per_million'" :placeholder="rate.key === 'cache_read_price_per_million' ? '沿用输入价' : '待填写'"
              :disabled="!!busy" class="block w-full rounded border border-slate-200 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950"
              @input="source = { price_source: 'manual', price_fetched_at: null, reference_price: false }" />
          </label>
        </div>
        <p class="text-xs text-slate-500">{{ source.price_source === "manual" ? "手动配置" : source.price_source }}
          <span v-if="source.reference_price"> · 参考价</span>
          <span v-if="source.price_fetched_at"> · {{ fmtDate(source.price_fetched_at) }}</span>
        </p>
        <div class="flex flex-wrap items-center gap-2">
          <button type="button" class="rounded border border-slate-200 px-3 py-1.5 text-xs disabled:opacity-50 dark:border-slate-700"
            :disabled="!!busy || !quoteAvailable" @click="fetchQuote">{{ busy === "quote" ? "查询中…" : "查询参考价" }}</button>
          <button v-if="status.connection_rate" type="button" class="rounded border border-slate-200 px-3 py-1.5 text-xs disabled:opacity-50 dark:border-slate-700"
            :disabled="!!busy" @click="restore">{{ status.shared_rate ? '恢复通用费率' : '删除专属费率' }}</button>
          <button type="submit" class="ml-auto rounded bg-slate-900 px-3 py-1.5 text-xs text-white disabled:opacity-50 dark:bg-sky-600"
            :disabled="!!busy">保存专属费率</button>
        </div>
      </form>
    </template>
    <p v-else-if="busy" class="text-slate-500">正在加载费率…</p>
    <button v-if="error && !busy" class="text-xs text-sky-700 underline dark:text-sky-400" type="button" @click="load">重新加载费率</button>
  </div>
</template>
