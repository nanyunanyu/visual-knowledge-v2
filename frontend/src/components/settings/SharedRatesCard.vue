<script setup lang="ts">
import { onMounted, ref } from "vue";
import { toast } from "../../api";
import { getBillingSettings, saveSharedRates, type BillingSettings, type ModelRate, type BillingCatalog } from "../../api/alerts";
import BillingModelPicker from "../alerts/BillingModelPicker.vue";
import HelpTooltip from "../ui/HelpTooltip.vue";

type RateDraft = Omit<ModelRate, "input_price_per_million" | "output_price_per_million" | "cache_read_price_per_million"> & { input_price_per_million: number | null | ""; output_price_per_million: number | null | ""; cache_read_price_per_million: number | null | "" };
type BillingDraft = Pick<BillingSettings, "currency"> & { rates: RateDraft[] };
const form = ref<BillingDraft>({ currency: "USD", rates: [] });
const loading = ref(true);
const loadFailed = ref(false);
const saving = ref(false);
function manual(rate: RateDraft) { rate.price_source = "manual"; rate.price_fetched_at = null; rate.reference_price = false; }
function newRate(): RateDraft { return { provider: "", model: "", input_price_per_million: null, output_price_per_million: null, cache_read_price_per_million: null, currency: form.value.currency, price_source: "manual", price_fetched_at: null, reference_price: false }; }
function rateKey(provider: string, model: string) {
  try {
    const url = new URL(provider.trim());
    return url.protocol.toLowerCase() + "//" + url.host.toLowerCase() + url.pathname.replace(/\/(responses|chat\/completions|models)\/?$/, "").replace(/\/+$/, "") + "|" + model.trim();
  } catch { return provider.trim() + "|" + model.trim(); }
}
function apply(catalog: BillingCatalog) {
  const keys = new Set(form.value.rates.map((rate) => rateKey(rate.provider, rate.model)));
  let added = 0;
  for (const item of catalog.models) {
    const key = rateKey(catalog.provider, item.model);
    if (keys.has(key) || form.value.rates.length >= 100) continue;
    const { price_error: _, ...candidate } = item;
    const rate: RateDraft = { provider: catalog.provider, ...candidate };
    if (rate.currency !== form.value.currency.toUpperCase()) {
      rate.input_price_per_million = null;
      rate.output_price_per_million = null;
      rate.cache_read_price_per_million = null;
      manual(rate);
    }
    rate.currency = form.value.currency.toUpperCase();
    form.value.rates.push(rate);
    keys.add(key);
    added++;
  }
  toast.info('已添加 ' + added + ' 个模型，跳过 ' + (catalog.models.length - added) + ' 个重复或超出上限的模型；请检查后保存。');
}
async function load() {
  loading.value = true;
  loadFailed.value = false;
  try { form.value = await getBillingSettings(); }
  catch (error) { loadFailed.value = true; toast.error((error as Error).message); }
  finally { loading.value = false; }
}
async function save() {
  const currency = form.value.currency.trim().toUpperCase();
  if (!/^[A-Z]{3}$/.test(currency)) { toast.error("币种请输入三个英文字母，如 USD"); return; }
  if (form.value.rates.some((rate) => !rate.provider.trim() || !rate.model.trim() || typeof rate.input_price_per_million !== "number" || typeof rate.output_price_per_million !== "number" || !Number.isFinite(rate.input_price_per_million) || !Number.isFinite(rate.output_price_per_million) || rate.input_price_per_million < 0 || rate.output_price_per_million < 0 || (rate.cache_read_price_per_million !== null && rate.cache_read_price_per_million !== "" && (typeof rate.cache_read_price_per_million !== "number" || !Number.isFinite(rate.cache_read_price_per_million) || rate.cache_read_price_per_million < 0)))) {
    toast.error("请补齐所有模型的服务商地址、模型 ID 和有效的输入／输出单价；未知单价不能按零保存。"); return;
  }
  saving.value = true;
  try {
    const payload: Pick<BillingSettings, "currency" | "rates"> = { currency,
      rates: form.value.rates.map((rate) => ({ ...rate, currency, model: rate.model.trim(), input_price_per_million: Number(rate.input_price_per_million), output_price_per_million: Number(rate.output_price_per_million), cache_read_price_per_million: rate.cache_read_price_per_million === "" ? null : rate.cache_read_price_per_million })) };
    form.value = await saveSharedRates(payload);
    toast.success("共用费率已保存");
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
  <section class="space-y-4 rounded-xl border border-slate-200 bg-white p-5 text-xs dark:border-slate-800 dark:bg-slate-900">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-1"><h2 class="text-sm font-semibold">共用默认费率</h2><HelpTooltip label="共用费率说明" text="未配置专属费率时按 API 地址和模型 ID 匹配。修改费率只影响新调用。" /></div>
      <button type="button" :disabled="loading || loadFailed || saving" class="rounded-lg bg-slate-900 px-3 py-1.5 text-white disabled:opacity-50 dark:bg-sky-500 dark:text-slate-950" @click="save">{{ saving ? '保存中…' : '保存配置' }}</button>
    </div>
    <p v-if="loading" class="text-slate-400">加载配置中…</p>
    <div v-else-if="loadFailed" class="text-rose-600">配置加载失败。<button type="button" class="ml-2 underline" @click="load">重试</button></div>
    <template v-else>
      <div class="max-w-48">
        <div class="space-y-1 text-slate-500"><div class="flex items-center gap-1"><label for="billing-currency">币种</label><HelpTooltip label="账单币种说明" text="更改币种不会换算现有单价，请按目标币种填写。" /></div><input id="billing-currency" v-model="form.currency" maxlength="3" placeholder="USD" class="w-full rounded-lg border border-slate-200 px-3 py-2 uppercase dark:border-slate-700 dark:bg-slate-950" @change="currencyChanged" /></div>
      </div>
      <div class="flex flex-wrap items-center justify-between gap-2"><h3 class="font-semibold">模型单价（{{ form.rates.length }}/100）</h3><div class="flex flex-wrap gap-2"><BillingModelPicker :currency="form.currency.toUpperCase()" @apply="apply" /><button type="button" :disabled="form.rates.length >= 100" class="rounded-lg border border-slate-200 px-3 py-1.5 disabled:opacity-50 dark:border-slate-700" @click="form.rates.push(newRate())">手动添加</button></div></div>
      <p v-if="!form.rates.length" class="rounded-lg border border-dashed border-slate-200 p-4 text-center text-slate-400 dark:border-slate-700">尚未配置费率</p>
      <div v-for="(rate, index) in form.rates" :key="index" class="space-y-2 rounded-lg border border-slate-100 p-3 dark:border-slate-800">
        <div class="grid gap-2 @lg:grid-cols-2 @min-[52rem]:grid-cols-12">
          <label class="flex min-w-0 flex-col gap-1 @min-[52rem]:col-span-3"><span class="leading-5 @min-[52rem]:min-h-10">服务商 API 地址</span><input v-model="rate.provider" placeholder="https://api.example.com/v1" class="w-full rounded border border-slate-200 px-2 py-2 dark:border-slate-700 dark:bg-slate-950" @input="manual(rate)" /></label>
          <label class="flex min-w-0 flex-col gap-1 @min-[52rem]:col-span-2"><span class="leading-5 @min-[52rem]:min-h-10">模型 ID</span><input v-model="rate.model" class="w-full rounded border border-slate-200 px-2 py-2 dark:border-slate-700 dark:bg-slate-950" @input="manual(rate)" /></label>
          <label class="flex min-w-0 flex-col gap-1 @min-[52rem]:col-span-2"><span class="leading-5 @min-[52rem]:min-h-10">输入价／百万 token</span><input v-model.number="rate.input_price_per_million" type="number" min="0" max="1000000" step="any" placeholder="待填写" class="w-full rounded border border-slate-200 px-2 py-2 dark:border-slate-700 dark:bg-slate-950" @input="manual(rate)" /></label>
          <label class="flex min-w-0 flex-col gap-1 @min-[52rem]:col-span-2"><span class="leading-5 @min-[52rem]:min-h-10">输出价／百万 token</span><input v-model.number="rate.output_price_per_million" type="number" min="0" max="1000000" step="any" placeholder="待填写" class="w-full rounded border border-slate-200 px-2 py-2 dark:border-slate-700 dark:bg-slate-950" @input="manual(rate)" /></label>
          <div class="flex min-w-0 flex-col gap-1 @min-[52rem]:col-span-2"><div class="flex min-h-10 items-start gap-1 leading-5"><label :for="`cache-read-price-${index}`">缓存读取价／百万 token</label><HelpTooltip label="缓存读取价说明" text="留空时沿用输入价。缓存读取 token 已包含在输入总量内。" /></div><input :id="`cache-read-price-${index}`" v-model.number="rate.cache_read_price_per_million" type="number" min="0" max="1000000" step="any" placeholder="沿用输入价" class="w-full rounded border border-slate-200 px-2 py-2 dark:border-slate-700 dark:bg-slate-950" @input="manual(rate)" /></div>
          <button type="button" class="self-end rounded border border-rose-200 px-2 py-2 text-rose-600 @min-[52rem]:col-span-1 dark:border-rose-900" @click="form.rates.splice(index, 1)">删除</button>
        </div>
        <p class="flex flex-wrap items-center gap-1 text-slate-500">{{ rate.price_source === 'manual' ? '手动配置' : rate.price_source }}<span v-if="rate.reference_price"> · 参考价</span><HelpTooltip v-if="rate.reference_price || rate.price_fetched_at" label="费率来源说明" :text="[rate.reference_price ? '公开参考价，实际收费以服务商为准。' : '', rate.price_fetched_at ? `获取于 ${new Date(rate.price_fetched_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' })}（北京时间）。` : ''].join('')" /></p>
      </div>
    </template>
  </section>
</template>
