<script setup lang="ts">
import { computed, ref } from "vue";
import { SITE_STATUS_META } from "../../api";
import type { SiteAction, SiteListRow } from "../../api/sites";
import { SITES_PAGE_SIZES } from "../../composables/useSitesListLocation";
import DataTableContainer from "../ui/DataTableContainer.vue";
import StatusBadge from "../ui/StatusBadge.vue";
import SiteRowActions from "./SiteRowActions.vue";
import SiteRowActivity from "./SiteRowActivity.vue";

const props = defineProps<{
  rows: SiteListRow[];
  total: number;
  page: number;
  pageSize: number;
  loading: boolean;
  error: string;
  selected: ReadonlySet<string>;
  busy: ReadonlySet<string>;
}>();
const emit = defineEmits<{
  page: [number];
  pageSize: [number];
  selectRow: [string, boolean];
  selectPage: [boolean];
  run: [string, SiteAction];
  cancel: [string, string];
}>();
const container = ref<InstanceType<typeof DataTableContainer>>();
const scroller = computed(() => container.value?.scrollContainer ?? undefined);
defineExpose({ scroller });

const pageSelected = computed(() => props.rows.filter((row) => props.selected.has(row.id)).length);
const allSelected = computed(() => props.rows.length > 0 && pageSelected.value === props.rows.length);
const number = new Intl.NumberFormat("zh-CN");
const statusLabel = (row: SiteListRow) => SITE_STATUS_META[row.collection_status]?.label || row.collection_status;
</script>

<template>
  <section class="sites-table relative isolate" aria-label="站点列表">
    <DataTableContainer
      ref="container"
      :total="total" :page="page" :page-size="pageSize" :page-size-options="SITES_PAGE_SIZES"
      :hide-pagination="!rows.length && Boolean(loading || error)"
      max-height-class="max-h-[65vh] min-h-36" item-label="个站点"
      @update:page="emit('page', $event)" @update:page-size="emit('pageSize', $event)"
    >
      <template v-if="$slots.toolbar" #toolbar><slot name="toolbar" /></template>
      <table class="w-full table-fixed border-collapse text-left text-sm" :aria-busy="loading">
        <colgroup>
          <col class="w-9" />
          <col />
          <col class="wide-column w-[17%]" />
          <col class="wide-column w-[16%]" />
          <col class="wide-column w-[23%]" />
          <col class="action-column w-25" />
        </colgroup>
        <thead class="border-b border-slate-200 bg-slate-50 text-xs font-semibold text-slate-600 dark:border-slate-800 dark:bg-slate-950 dark:text-slate-300">
          <tr>
            <th scope="col" class="px-2 py-2.5 text-center">
              <input
                type="checkbox" aria-label="选择本页站点" :checked="allSelected"
                :indeterminate="pageSelected > 0 && !allSelected"
                :disabled="!rows.length"
                @change="emit('selectPage', ($event.target as HTMLInputElement).checked)"
              />
            </th>
            <th scope="col" class="px-2 py-2.5">站点</th>
            <th scope="col" class="wide-column px-2 py-2.5">采集状态</th>
            <th scope="col" class="wide-column px-2 py-2.5">采集进度</th>
            <th scope="col" class="wide-column px-2 py-2.5">最近任务</th>
            <th scope="col" class="px-2 py-2.5 text-right">操作</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100 dark:divide-slate-800">
          <tr v-if="!rows.length">
            <td :colspan="6" class="p-8 text-center text-sm text-slate-500 dark:text-slate-400">
              {{ loading ? '正在加载站点…' : error ? '站点列表加载失败' : '暂无匹配站点' }}
            </td>
          </tr>
          <tr
            v-for="row in rows" :key="row.id" :data-site-row="row.id"
            class="hover:bg-slate-50 dark:hover:bg-slate-800/50"
            :class="{ 'bg-sky-50/60 dark:bg-sky-950/40': selected.has(row.id) }"
          >
            <td class="px-2 py-3 text-center">
              <input
                type="checkbox" :aria-label="`选择 ${row.name}`" :checked="selected.has(row.id)"
                @change="emit('selectRow', row.id, ($event.target as HTMLInputElement).checked)"
              />
            </td>
            <td class="px-2 py-3">
              <router-link
                :to="`/sites/${encodeURIComponent(row.id)}`" :title="row.name"
                class="block truncate font-semibold text-slate-900 hover:text-sky-700 hover:underline dark:text-slate-100 dark:hover:text-sky-400"
              >{{ row.name }}</router-link>
              <div class="mt-0.5 truncate text-xs text-slate-500 dark:text-slate-400" :title="row.canonical_url || row.entry_url">
                {{ row.canonical_url || row.entry_url }}
              </div>
              <div class="narrow-summary mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1">
                <StatusBadge :label="statusLabel(row)" :tone="SITE_STATUS_META[row.collection_status]?.tone" />
                <span class="text-xs tabular-nums text-slate-600 dark:text-slate-300">入库 {{ number.format(row.ingested_count) }}</span>
                <span v-if="row.access_block_reason" class="w-full truncate text-xs text-rose-700 dark:text-rose-300" :title="row.access_block_reason">{{ row.access_block_reason }}</span>
                <span v-else-if="row.needs_coverage_check" class="text-xs text-rose-700 dark:text-rose-300">待核对采全度</span>
                <SiteRowActivity v-if="row.active_job || row.active_run || row.last_error || row.latest_prep_job?.status === 'failed'" class="w-full" :site="row" />
              </div>
            </td>
            <td class="wide-column px-2 py-3">
              <StatusBadge :label="statusLabel(row)" :tone="SITE_STATUS_META[row.collection_status]?.tone" />
              <div v-if="row.access_block_reason" class="mt-1 truncate text-xs text-rose-700 dark:text-rose-300" :title="row.access_block_reason">{{ row.access_block_reason }}</div>
              <div v-else-if="row.needs_coverage_check" class="mt-1 text-xs text-rose-700 dark:text-rose-300">待核对采全度</div>
              <div v-else-if="row.exhaustion_reason" class="mt-1 truncate text-xs text-slate-500" :title="row.exhaustion_reason">
                {{ row.exhaustion_reason }}
              </div>
            </td>
            <td class="wide-column px-2 py-3 text-xs tabular-nums">
              <div class="font-medium">入库 {{ number.format(row.ingested_count) }}</div>
              <div v-if="row.scope_stats.total" class="mt-1 text-slate-500 dark:text-slate-400">
                子栏目 {{ row.scope_stats.exhausted }}/{{ row.scope_stats.total }} 已采尽
              </div>
              <div v-else-if="row.discovered_count || row.estimated_total" class="mt-1 text-slate-500 dark:text-slate-400">
                {{ row.discovered_count ? `发现 ${number.format(row.discovered_count)}` : `预估 ${number.format(row.estimated_total)}` }}
              </div>
            </td>
            <td class="wide-column px-2 py-3"><SiteRowActivity :site="row" /></td>
            <td class="px-2 py-3">
              <SiteRowActions :site="row" :busy="busy.has(row.id)" @run="emit('run', row.id, $event)" @cancel="emit('cancel', row.id, $event)" />
            </td>
          </tr>
        </tbody>
      </table>
    </DataTableContainer>
  </section>
</template>

<style scoped>
.sites-table {
  container-type: inline-size;
}
.wide-column {
  display: none;
}
@container (min-width: 760px) {
  col.wide-column {
    display: table-column;
  }
  :is(th, td).wide-column {
    display: table-cell;
  }
  .narrow-summary {
    display: none;
  }
  .action-column {
    width: 7.25rem;
  }
}
</style>
