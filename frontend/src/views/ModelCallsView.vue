<script setup lang="ts">
import { onMounted, ref } from "vue";
import { toast } from "../api";
import { callCost, callDate, callDuration, callStatus, getCallFilterOptions, listModelCalls, stageLabel, type CallFilters, type FilterOptions, type ModelCall } from "../api/modelCalls";
import DataTableContainer from "../components/ui/DataTableContainer.vue";
import StatusBadge from "../components/ui/StatusBadge.vue";
import ModelCallDrawer from "../components/modelCalls/ModelCallDrawer.vue";

const emptyFilters = (): CallFilters => ({ start: "", end: "", provider: "", provider_connection_id: "", model: "", stage: "", status: "", site_id: "", q: "" });
const draft = ref(emptyFilters());
const filters = ref(emptyFilters());
const options = ref<FilterOptions>({ providers: [], connections: [], models: [], stages: [], sites: [] });
const items = ref<ModelCall[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const order = ref("desc");
const loading = ref(false);
const error = ref("");
const selectedId = ref<number | null>(null);
let requestVersion = 0;
// datetime-local inputs explicitly use Beijing time rather than the browser's timezone.
const beijingISO = (value: string) => value ? new Date(`${value}:00+08:00`).toISOString() : "";
async function load() {
  const version = ++requestVersion;
  loading.value = true;
  error.value = "";
  try {
    const result = await listModelCalls(filters.value, page.value, pageSize.value, order.value);
    if (version !== requestVersion) return;
    items.value = result.items;
    total.value = result.total;
    const lastPage = Math.max(1, Math.ceil(total.value / pageSize.value));
    if (page.value > lastPage) { page.value = lastPage; void load(); }
  } catch (e) {
    if (version === requestVersion) { error.value = (e as Error).message; items.value = []; toast.error(error.value); }
  } finally { if (version === requestVersion) loading.value = false; }
}
function search() {
  try {
    const next = { ...draft.value, start: beijingISO(draft.value.start), end: beijingISO(draft.value.end) };
    if (next.start && next.end && next.start >= next.end) { toast.error("开始时间必须早于结束时间"); return; }
    filters.value = next;
    page.value = 1;
    void load();
  } catch { toast.error("请选择有效的时间"); }
}
function reset() { draft.value = emptyFilters(); search(); }
function setPage(value: number) { page.value = value; void load(); }
function setPageSize(value: number) { pageSize.value = value; page.value = 1; void load(); }
async function refresh() {
  await Promise.all([load(), getCallFilterOptions().then(result => options.value = result).catch(e => toast.error((e as Error).message))]);
}
onMounted(refresh);
</script>

<template>
  <div class="space-y-5">
    <div class="flex flex-wrap items-center justify-between gap-3"><div><h1 class="text-xl font-bold">模型调用记录</h1><p class="mt-2 text-xs text-slate-500">每次推理请求独立记录，包含连接测试、失败与回退；新调用仅永久保存摘要，时间为北京时间。</p></div><button :disabled="loading" class="rounded-lg border border-slate-200 bg-white px-4 py-2 text-sm disabled:opacity-50 dark:border-slate-700 dark:bg-slate-900" @click="refresh">{{ loading ? '刷新中…' : '刷新' }}</button></div>
    <form class="filters-grid grid gap-2 rounded-xl border border-slate-200 bg-white p-3 text-xs dark:border-slate-800 dark:bg-slate-900" @submit.prevent="search">
      <label class="space-y-0.5"><span class="text-[11px] text-slate-500">开始时间（含）</span><input v-model="draft.start" aria-label="开始时间" type="datetime-local" class="field" /></label>
      <label class="space-y-0.5"><span class="text-[11px] text-slate-500">结束时间（不含）</span><input v-model="draft.end" aria-label="结束时间" type="datetime-local" class="field" /></label>
      <label class="space-y-0.5"><span class="text-[11px] text-slate-500">服务商连接</span><select v-model="draft.provider_connection_id" class="field"><option value="">全部连接</option><option v-for="conn in options.connections" :key="conn.id" :value="conn.id">{{ conn.name }}</option></select></label>
      <label class="space-y-0.5"><span class="text-[11px] text-slate-500">服务商</span><select v-model="draft.provider" class="field"><option value="">全部服务商</option><option v-for="provider in options.providers" :key="provider" :value="provider">{{ provider }}</option></select></label>
      <label class="space-y-0.5"><span class="text-[11px] text-slate-500">模型</span><select v-model="draft.model" class="field"><option value="">全部模型</option><option v-for="model in options.models" :key="model" :value="model">{{ model }}</option></select></label>
      <label class="space-y-0.5"><span class="text-[11px] text-slate-500">阶段</span><select v-model="draft.stage" class="field"><option value="">全部阶段</option><option v-for="stage in options.stages" :key="stage" :value="stage">{{ stageLabel(stage) }}</option></select></label>
      <label class="space-y-0.5"><span class="text-[11px] text-slate-500">状态</span><select v-model="draft.status" class="field"><option value="">全部状态</option><option v-for="(meta, key) in callStatus" :key="key" :value="key">{{ meta.label }}</option></select></label>
      <label class="space-y-0.5"><span class="text-[11px] text-slate-500">站点</span><select v-model="draft.site_id" class="field"><option value="">全部站点</option><option v-for="site in options.sites" :key="site.id" :value="site.id">{{ site.name }}</option></select></label>
      <label class="space-y-0.5"><span class="text-[11px] text-slate-500">关键词</span><input v-model="draft.q" maxlength="2000" class="field" placeholder="模型、阶段、关联 ID 或错误摘要" /></label>
      <div class="col-span-full flex items-center gap-2"><button type="submit" class="rounded-lg bg-slate-900 px-3 py-1.5 text-white dark:bg-sky-500 dark:text-slate-950">查询</button><button type="button" class="rounded-lg border border-slate-200 px-3 py-1.5 dark:border-slate-700" @click="reset">重置</button><label class="ml-auto flex items-center gap-2 text-[11px] text-slate-500">排序<select v-model="order" class="field !w-auto" @change="page = 1; load()"><option value="desc">最新优先</option><option value="asc">最早优先</option></select></label></div>
    </form>
    <p v-if="error" role="alert" class="text-sm text-rose-600">{{ error }} <button class="underline" @click="load">重试</button></p>
    <DataTableContainer :page="page" :page-size="pageSize" :total="total" :loading="loading" max-height-class="max-h-[calc(100vh-27rem)] min-h-[220px]" @update:page="setPage" @update:page-size="setPageSize">
      <table class="w-full whitespace-nowrap text-left text-xs">
        <thead class="bg-slate-50 text-slate-500 dark:bg-slate-950"><tr><th class="p-3">时间</th><th class="p-3">模型 / 阶段</th><th class="p-3">站点 / 资产</th><th class="p-3">状态 / 耗时</th><th class="p-3">输入 / 输出 Token</th><th class="p-3">预估费用</th><th class="p-3">尝试</th><th class="p-3">详情</th></tr></thead>
        <tbody class="divide-y divide-slate-100 dark:divide-slate-800">
          <tr v-if="loading"><td colspan="8" class="p-8 text-center text-slate-500" role="status">正在加载调用记录…</td></tr>
          <tr v-else-if="!items.length"><td colspan="8" class="p-8 text-center text-slate-500">{{ error ? '加载失败，请重试' : '暂无匹配的模型调用记录' }}</td></tr>
          <tr v-for="entry in loading ? [] : items" :key="entry.id" class="cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800/60" @click="selectedId = entry.id">
            <td class="p-3">{{ callDate(entry.started_at) }}<div class="mt-1 text-slate-400">#{{ entry.id }}</div></td>
            <td class="max-w-xs p-3"><div class="truncate font-medium" :title="entry.model">{{ entry.model }}</div><div class="mt-1 truncate text-slate-500" :title="entry.provider">{{ entry.provider_connection_name || entry.provider }}</div><div class="mt-1 text-slate-500">{{ stageLabel(entry.stage) }}</div></td>
            <td class="max-w-40 truncate p-3" :title="entry.site_id">{{ entry.site_name || entry.site_id || '—' }}<div v-if="entry.asset_id" class="mt-1 truncate text-slate-500">{{ entry.asset_id }}</div></td>
            <td class="p-3"><StatusBadge v-bind="callStatus[entry.status]" /><div class="mt-1 text-slate-500">{{ callDuration(entry.duration_ms) }} · HTTP {{ entry.http_status ?? '—' }}</div></td>
            <td class="p-3 tabular-nums">{{ entry.usage_known ? `${entry.input_tokens.toLocaleString()} / ${entry.output_tokens.toLocaleString()}` : '未知' }}<div v-if="entry.cache_read_tokens" class="mt-1 text-slate-500">缓存读取 {{ entry.cache_read_tokens.toLocaleString() }}</div></td>
            <td class="p-3 tabular-nums">{{ callCost(entry) }}</td><td class="p-3">{{ entry.attempt_no }} / {{ entry.attempt_count }}</td>
            <td class="p-3"><button class="text-sky-600" :aria-label="`查看调用 ${entry.id}`" @click.stop="selectedId = entry.id">查看</button></td>
          </tr>
        </tbody>
      </table>
    </DataTableContainer>
    <ModelCallDrawer :call-id="selectedId" @close="selectedId = null" />
  </div>
</template>

<style scoped>
.field { width: 100%; border: 1px solid var(--color-slate-300); border-radius: .5rem; padding: .375rem .5rem; background: transparent; font-size: .75rem; line-height: 1rem; }
.filters-grid { grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr)); }
:global(.dark) .field { border-color: var(--color-slate-700); color-scheme: dark; }
</style>
