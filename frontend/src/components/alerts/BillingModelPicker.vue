<script setup lang="ts">
import { computed, ref } from "vue";
import { toast } from "../../api";
import { fetchBillingModels, type BillingCatalog } from "../../api/alerts";
import { loadModelSettings, type ProviderConnection } from "../../api/modelSettings";
import AppDialog from "../ui/AppDialog.vue";
import HelpTooltip from "../ui/HelpTooltip.vue";

const props = defineProps<{ currency: string; configured: Set<string> }>();
const emit = defineEmits<{ apply: [catalog: BillingCatalog] }>();
const open = ref(false);
const providerId = ref("");
const providers = ref<ProviderConnection[]>([]);
const loading = ref(false);
const catalog = ref<BillingCatalog | null>(null);
const selected = ref<string[]>([]);
const search = ref("");
const visibleModels = computed(() => catalog.value?.models.filter((item) => item.model.toLowerCase().includes(search.value.toLowerCase())) || []);

async function openPicker() {
  open.value = true;
  loading.value = true;
  catalog.value = null;
  selected.value = [];
  try {
    providers.value = (await loadModelSettings()).providers.filter((provider) => provider.enabled && provider.api_key_configured);
    if (!providers.value.some((provider) => provider.id === providerId.value)) {
      providerId.value = providers.value[0]?.id ?? "";
    }
  } catch (error) {
    toast.error((error as Error).message);
  } finally {
    loading.value = false;
  }
}

async function fetchModels() {
  if (!providerId.value) return;
  loading.value = true;
  catalog.value = null;
  selected.value = [];
  try {
    catalog.value = await fetchBillingModels({ provider_id: providerId.value });
    toast.success('获取到 ' + catalog.value.models.length + ' 个模型');
  } catch (error) {
    toast.error((error as Error).message);
  } finally {
    loading.value = false;
  }
}
function apply() {
  if (!catalog.value) return;
  emit("apply", { provider: catalog.value.provider, models: catalog.value.models.filter((item) => selected.value.includes(item.model)) });
  open.value = false;
}
</script>

<template>
  <button type="button" class="rounded-lg border border-slate-200 px-3 py-1.5 hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-800" @click="openPicker">获取模型</button>
  <AppDialog v-model:open="open" title="获取模型与单价" description="从连接获取单价，按模型 ID 添加到通用费率。已有价格会保留。" max-width="max-w-3xl">
    <div class="space-y-4 text-sm">
      <div class="flex flex-wrap gap-2">
        <label class="flex items-center gap-2">模型连接
          <select v-model="providerId" :disabled="loading" class="rounded-lg border border-slate-200 bg-white px-3 py-1.5 dark:border-slate-700 dark:bg-slate-950" @change="catalog = null; selected = []">
            <option v-if="!providers.length" value="">暂无已配置的连接</option>
            <option v-for="provider in providers" :key="provider.id" :value="provider.id">{{ provider.name }}</option>
          </select>
        </label>
        <HelpTooltip label="模型价格来源说明" text="使用已保存的模型连接，优先读取服务商价格，缺失时补充公开参考价。实际收费以服务商为准，添加后需保存费率配置。" />
        <button type="button" :disabled="loading || !providerId" class="rounded-lg bg-slate-900 px-3 py-2 text-white disabled:opacity-50 dark:bg-sky-500 dark:text-slate-950" @click="fetchModels">{{ loading ? '获取中…' : '获取模型及单价' }}</button>
      </div>
      <template v-if="catalog">
        <p class="break-all text-xs text-slate-500">服务商：{{ catalog.provider }}</p>
        <p v-if="catalog.catalog_warning" class="text-amber-700 dark:text-amber-400">{{ catalog.catalog_warning }}</p>
        <input v-model="search" aria-label="搜索模型" placeholder="搜索模型 ID" class="w-full rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-700 dark:bg-slate-950" />
        <div class="flex items-center justify-between text-xs">
          <button type="button" class="text-sky-600" @click="selected = visibleModels.filter(item => !configured.has(item.model.trim())).map(item => item.model)">选择当前结果</button>
          <button type="button" class="text-slate-500" @click="selected = []">取消选择</button>
        </div>
        <div class="max-h-80 space-y-2 overflow-y-auto">
          <label v-for="item in visibleModels" :key="item.model" class="flex items-start gap-3 rounded-lg border border-slate-200 p-3 dark:border-slate-700">
            <input v-if="configured.has(item.model.trim())" type="checkbox" checked disabled class="mt-1" />
            <input v-else v-model="selected" type="checkbox" :value="item.model" class="mt-1" />
            <span class="min-w-0 space-y-1">
              <span class="block break-all font-medium">{{ item.model }} <span v-if="configured.has(item.model.trim())" class="text-xs text-slate-500">已添加</span></span>
              <span v-if="item.input_price_per_million !== null && item.output_price_per_million !== null" class="block text-xs text-slate-500">输入 {{ item.input_price_per_million }} / 输出 {{ item.output_price_per_million }} {{ item.currency }}／百万 token · {{ item.price_source }}{{ item.reference_price ? '（参考价）' : '（服务商价格）' }}</span>
              <span v-else class="block text-xs text-amber-600">{{ item.price_error }}</span>
              <span v-if="item.currency !== props.currency && item.input_price_per_million !== null" class="block text-xs text-amber-600">与账单币种 {{ props.currency }} 不一致，添加后需手动填写目标币种价格。</span>
              <span v-if="item.price_fetched_at" class="block text-xs text-slate-400">获取于 {{ new Date(item.price_fetched_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) }}（北京时间）</span>
            </span>
          </label>
          <p v-if="!visibleModels.length" class="py-5 text-center text-slate-400">暂无匹配模型</p>
        </div>
        <button type="button" :disabled="!selected.length" class="rounded-lg bg-slate-900 px-3 py-2 text-white disabled:opacity-50 dark:bg-sky-500 dark:text-slate-950" @click="apply">添加已选模型（{{ selected.length }}）</button>
      </template>
    </div>
  </AppDialog>
</template>
