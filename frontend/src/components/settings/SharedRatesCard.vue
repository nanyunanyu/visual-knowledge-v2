<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { Trash2 } from "lucide-vue-next";
import { toast } from "../../api";
import { getBillingSettings, saveSharedRates, type ModelRate, type BillingCatalog } from "../../api/alerts";
import BillingModelPicker from "../alerts/BillingModelPicker.vue";
import HelpTooltip from "../ui/HelpTooltip.vue";

const emit = defineEmits<{ saved: [] }>();
const prices = [
  { key: "input_price_per_million", label: "输入" },
  { key: "output_price_per_million", label: "输出" },
  { key: "cache_read_price_per_million", label: "缓存读取" },
] as const;
type PriceKey = typeof prices[number]["key"];
type RateDraft = Omit<ModelRate, PriceKey> & Record<PriceKey, number | null | "">;
const form = ref<{ currency: string; rates: RateDraft[] }>({ currency: "USD", rates: [] });
const loading = ref(true);
const loadFailed = ref(false);
const saving = ref(false);
const modelIds = computed(() => new Set(form.value.rates.map(rate => rate.model.trim()).filter(Boolean)));
const duplicates = computed(() => {
  const seen = new Set<string>();
  const ids = new Set<string>();
  for (const rate of form.value.rates) {
    const id = rate.model.trim();
    if (id && seen.has(id)) ids.add(id);
    seen.add(id);
  }
  return ids;
});

function manual(rate: RateDraft) {
  rate.price_source = "manual";
  rate.price_fetched_at = null;
  rate.reference_price = false;
}
function addRate() {
  form.value.rates.push({
    provider: "", model: "", input_price_per_million: null, output_price_per_million: null,
    cache_read_price_per_million: null, currency: form.value.currency,
    price_source: "manual", price_fetched_at: null, reference_price: false,
  });
}
function apply(catalog: BillingCatalog) {
  const keys = new Set(modelIds.value);
  const currency = form.value.currency.trim().toUpperCase();
  let added = 0;
  for (const item of catalog.models) {
    const key = item.model.trim();
    if (keys.has(key) || form.value.rates.length >= 100) continue;
    const { price_error: _, ...candidate } = item;
    const rate: RateDraft = { ...candidate, model: key, provider: "", currency };
    if (candidate.currency !== currency) {
      for (const { key } of prices) rate[key] = null;
      manual(rate);
    }
    form.value.rates.push(rate);
    keys.add(key);
    added++;
  }
  toast.info('已添加 ' + added + ' 个模型，跳过 ' + (catalog.models.length - added) + ' 个重复或超出上限的模型。请检查后保存。');
}
async function load() {
  loading.value = true;
  loadFailed.value = false;
  try { form.value = await getBillingSettings(); }
  catch (error) { loadFailed.value = true; toast.error((error as Error).message); }
  finally { loading.value = false; }
}
function validPrice(value: RateDraft[PriceKey]) {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 1_000_000;
}
async function save() {
  const currency = form.value.currency.trim().toUpperCase();
  if (!/^[A-Z]{3}$/.test(currency)) { toast.error("币种请输入三个英文字母，如 USD"); return; }
  if (duplicates.value.size) { toast.error("每个模型 ID 只能保留一条通用费率"); return; }
  const rates: ModelRate[] = [];
  for (const rate of form.value.rates) {
    const cache = rate.cache_read_price_per_million === "" ? null : rate.cache_read_price_per_million;
    if (!rate.model.trim() || !validPrice(rate.input_price_per_million) || !validPrice(rate.output_price_per_million)
        || (cache !== null && !validPrice(cache))) {
      toast.error("请填写模型 ID 和输入、输出单价。单价范围为 0 至 1,000,000，缓存读取价可留空。");
      return;
    }
    rates.push({
      ...rate, currency, provider: "", model: rate.model.trim(),
      input_price_per_million: Number(rate.input_price_per_million),
      output_price_per_million: Number(rate.output_price_per_million),
      cache_read_price_per_million: cache,
    });
  }
  saving.value = true;
  try {
    form.value = await saveSharedRates({ currency, rates });
    emit("saved");
    toast.success("通用费率已保存");
  } catch (error) { toast.error((error as Error).message); }
  finally { saving.value = false; }
}
function currencyChanged() {
  form.value.currency = form.value.currency.trim().toUpperCase();
  for (const rate of form.value.rates) { rate.currency = form.value.currency; manual(rate); }
}
onMounted(load);
</script>

<template>
  <section class="settings-card space-y-4 text-xs">
    <div class="flex items-center justify-between gap-2">
      <h2 class="flex items-center gap-2 text-sm font-semibold">
        通用费率 <span v-if="!loading && !loadFailed" class="text-xs font-normal tabular-nums text-slate-500">{{ form.rates.length }}/100</span>
      </h2>
      <button type="button" :disabled="loading || loadFailed || saving || !!duplicates.size" class="settings-button settings-primary py-1.5 text-xs" @click="save">
        {{ saving ? '保存中…' : '保存费率' }}
      </button>
    </div>
    <p v-if="loading" class="text-slate-500">加载配置中…</p>
    <div v-else-if="loadFailed" role="alert" class="text-rose-600">配置加载失败。<button type="button" class="ml-2 underline" @click="load">重试</button></div>
    <fieldset v-else :disabled="saving" class="min-w-0 space-y-3">
      <p class="leading-5 text-slate-600 dark:text-slate-400">同一模型 ID 在各服务商间共用单价。连接专属费率优先，修改仅对新调用生效。</p>
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-1.5">
          <input v-model="form.currency" aria-label="账单币种" maxlength="3" placeholder="USD" class="settings-control w-16 px-2 py-1.5 text-center text-xs uppercase" @change="currencyChanged" />
          <span class="text-slate-500">/ 百万 Token</span>
          <HelpTooltip label="账单币种说明" text="更改币种不会换算现有单价，请按目标币种填写。缓存读取价留空时沿用输入价。" />
        </div>
        <div class="flex gap-2">
          <BillingModelPicker :currency="form.currency.toUpperCase()" :configured="modelIds" @apply="apply" />
          <button type="button" :disabled="form.rates.length >= 100" class="settings-button py-1.5 text-xs" @click="addRate">手动添加</button>
        </div>
      </div>
      <p v-if="duplicates.size" role="alert" class="rounded-lg bg-amber-50 p-2 leading-5 text-amber-800 dark:bg-amber-950 dark:text-amber-200">
        模型 ID 重复，请为每个 ID 保留一条通用费率。旧配置中同一 ID 的多条价格在保存前仍按原地址生效。
      </p>
      <p v-if="!form.rates.length" class="rounded-lg border border-dashed border-slate-200 p-4 text-center text-slate-500 dark:border-slate-700">尚未配置通用费率</p>
      <div v-else class="divide-y divide-slate-100 dark:divide-slate-800">
        <div aria-hidden="true" class="rate-grid hidden pb-2 font-medium text-slate-600 @min-[38rem]:grid dark:text-slate-400">
          <span>模型 ID</span>
          <span v-for="price in prices" :key="price.key">{{ price.label }}</span>
        </div>
        <div v-for="(rate, index) in form.rates" :key="index" class="rate-grid relative grid py-3 last:pb-0 @min-[38rem]:py-2">
          <div class="col-span-3 min-w-0 pr-11 @min-[38rem]:col-span-1 @min-[38rem]:pr-0">
            <input v-model="rate.model" :aria-label="'模型 ID ' + (index + 1)" maxlength="200" placeholder="模型 ID" class="settings-control px-2 py-1.5 text-sm"
              :aria-invalid="duplicates.has(rate.model.trim())" :class="{ 'border-amber-500': duplicates.has(rate.model.trim()) }" @input="manual(rate)" />
            <p v-if="rate.provider && duplicates.has(rate.model.trim())" class="mt-1 break-all text-amber-700 dark:text-amber-300">{{ rate.provider }}</p>
            <p v-if="rate.price_source !== 'manual' || rate.reference_price || rate.price_fetched_at" class="mt-1 flex flex-wrap items-center gap-1 break-all text-slate-500">
              {{ rate.price_source }}{{ rate.reference_price ? ' · 参考价' : '' }}
              <HelpTooltip label="费率来源说明" :text="(rate.price_fetched_at ? '获取于 ' + new Date(rate.price_fetched_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) + '（北京时间）。' : '') + '实际收费以服务商为准。'" />
            </p>
          </div>
          <label v-for="price in prices" :key="price.key" class="min-w-0 space-y-1 text-slate-600 dark:text-slate-400">
            <span class="block @min-[38rem]:hidden">{{ price.label }}</span>
            <input v-model.number="rate[price.key]" :aria-label="(rate.model || '模型 ' + (index + 1)) + ' ' + price.label" type="number" min="0" max="1000000" step="any"
              :placeholder="price.key === 'cache_read_price_per_million' ? '同输入' : '待填写'"
              class="settings-control px-2 py-1.5 text-sm tabular-nums text-slate-900 dark:text-slate-100" @input="manual(rate)" />
          </label>
          <button type="button" class="settings-focus absolute top-3 right-0 grid size-9 place-items-center rounded-lg text-slate-500 hover:bg-rose-50 hover:text-rose-600 @min-[38rem]:static dark:hover:bg-rose-950 dark:hover:text-rose-300"
            :aria-label="'删除通用费率 ' + (rate.model || index + 1)" title="删除通用费率" @click="form.rates.splice(index, 1)">
            <Trash2 class="size-4" aria-hidden="true" />
          </button>
        </div>
      </div>
    </fieldset>
  </section>
</template>

<style scoped>
.rate-grid {
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.5rem;
}
@container (min-width: 38rem) {
  .rate-grid {
    grid-template-columns: minmax(0, 2fr) repeat(3, minmax(0, 1fr)) 2.25rem;
    gap: 0.75rem;
  }
}
</style>
