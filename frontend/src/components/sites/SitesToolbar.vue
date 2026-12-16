<script setup lang="ts">
import { computed } from "vue";
import { FilterX, RefreshCw, Search } from "lucide-vue-next";
import { SITE_STATUS_META } from "../../api";
import type { SiteFilters } from "../../api/sites";

const props = defineProps<{
  filters: SiteFilters;
  counts?: Record<string, number>;
  categories: string[];
  loading: boolean;
}>();
const emit = defineEmits<{ change: [Partial<SiteFilters>]; refresh: [] }>();

const quickStatuses = ["partial", "suspect_incomplete", "blocked"];
const otherStatuses = Object.keys(SITE_STATUS_META).filter((status) => !quickStatuses.includes(status));
const allCount = computed(() => props.counts && Object.values(props.counts).reduce((sum, count) => sum + count, 0));
const canReset = computed(() => Boolean(props.filters.q || props.filters.category || props.filters.status || props.filters.coverageOnly));

function caption(label: string, count?: number) {
  return count === undefined ? label : `${label} (${count})`;
}

function statusCount(status: string) {
  return props.counts ? (props.counts[status] ?? 0) : undefined;
}
</script>

<template>
  <section aria-label="站点筛选" class="space-y-3 rounded-xl border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
    <div class="flex flex-wrap items-center gap-2">
      <button
        v-for="status in ['', ...quickStatuses]"
        :key="status"
        type="button"
        :aria-pressed="filters.status === status"
        class="rounded-lg px-2.5 py-1.5 text-xs font-semibold tabular-nums outline-offset-2"
        :class="filters.status === status
          ? 'bg-slate-900 text-white dark:bg-sky-500 dark:text-slate-950'
          : 'bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-200'"
        @click="emit('change', { status })"
      >{{ status ? caption(SITE_STATUS_META[status].label, statusCount(status)) : caption('全部', allCount) }}</button>
      <select
        aria-label="其他状态"
        :value="otherStatuses.includes(filters.status) ? filters.status : ''"
        class="min-w-0 rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-950"
        @change="emit('change', { status: ($event.target as HTMLSelectElement).value })"
      >
        <option value="">其他状态</option>
        <option v-for="status in otherStatuses" :key="status" :value="status">{{ caption(SITE_STATUS_META[status].label, statusCount(status)) }}</option>
      </select>
    </div>
    <div class="flex flex-wrap items-center gap-2 sm:gap-x-3">
      <label class="relative w-full min-w-0 sm:w-64">
        <span class="sr-only">搜索站点</span>
        <Search class="pointer-events-none absolute left-2.5 top-2 h-4 w-4 text-slate-400" />
        <input
          :value="filters.q" type="search" placeholder="搜索站点名、网址、别名或图像类型"
          class="w-full rounded-lg border border-slate-200 bg-slate-50 py-1.5 pl-8 pr-2 text-sm dark:border-slate-700 dark:bg-slate-950"
          @input="emit('change', { q: ($event.target as HTMLInputElement).value })"
        />
      </label>
      <select
        aria-label="站点类别" :value="filters.category"
        class="max-w-full rounded-lg border border-slate-200 bg-slate-50 px-2 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-950"
        @change="emit('change', { category: ($event.target as HTMLSelectElement).value })"
      >
        <option value="">全部类别</option>
        <option v-if="filters.category && !categories.includes(filters.category)" :value="filters.category">{{ filters.category }}</option>
        <option v-for="category in categories" :key="category" :value="category">{{ category }}</option>
      </select>
      <label class="inline-flex items-center gap-1.5 text-xs text-slate-700 dark:text-slate-200">
        <input
          type="checkbox" :checked="filters.coverageOnly"
          @change="emit('change', { coverageOnly: ($event.target as HTMLInputElement).checked })"
        />
        仅看待核对采全度
      </label>
      <div class="ml-auto flex items-center gap-2">
        <button
          v-if="canReset" type="button"
          class="inline-flex items-center gap-1 rounded-md px-1.5 py-1.5 text-xs text-slate-600 dark:text-slate-300"
          @click="emit('change', { q: '', status: '', category: '', coverageOnly: false })"
        ><FilterX class="h-3.5 w-3.5" /> 清除筛选</button>
        <button
          type="button" aria-label="刷新站点列表" title="刷新站点列表"
          class="rounded-md border border-slate-200 p-1.5 text-slate-600 dark:border-slate-700 dark:text-slate-300"
          @click="emit('refresh')"
        ><RefreshCw class="h-4 w-4" :class="{ 'animate-spin': loading }" /></button>
      </div>
    </div>
  </section>
</template>
