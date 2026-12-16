<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { Play, Plus, Upload } from "lucide-vue-next";
import { toast } from "../api";
import { cancelSiteJob, queueSiteAction, runSiteBulkAction, type SiteAction, type SiteBulkAction } from "../api/sites";
import SitesToolbar from "../components/sites/SitesToolbar.vue";
import SitesTable from "../components/sites/SitesTable.vue";
import SiteIntakeDialogs from "../components/sites/SiteIntakeDialogs.vue";
import ResumeSitesDialog from "../components/sites/ResumeSitesDialog.vue";
import { useSitesListLocation } from "../composables/useSitesListLocation";
import { useSitesListData } from "../composables/useSitesListData";
import { useSitesListScroll } from "../composables/useSitesListScroll";

const router = useRouter();
const { query, queryKey, filterKey, setFilters, setPage, setPageSize } = useSitesListLocation();
const { current, categories, readyKey, loading, error, reload } = useSitesListData(query, queryKey, setPage);
const table = ref<InstanceType<typeof SitesTable>>();
const rows = computed(() => current.value?.items ?? []);
useSitesListScroll(queryKey, readyKey, computed(() => table.value?.scroller));

const intake = ref<"create" | "import" | null>(null);
const resumeOpen = ref(false);
const selected = ref(new Set<string>());
const rowBusy = ref(new Set<string>());
const bulkBusy = ref(false);

const bulkActions: { action: SiteBulkAction; label: string }[] = [
  { action: "queue_collect", label: "采集所选" },
  { action: "queue_map_and_author", label: "批量盘点" },
  { action: "enable_ai", label: "开启采后自动 AI" },
  { action: "disable_ai", label: "关闭自动 AI" },
  { action: "enable_schedule", label: "开启定期巡检" },
];

watch(filterKey, () => { selected.value.clear(); });

function selectRow(id: string, checked: boolean) {
  if (checked) selected.value.add(id);
  else selected.value.delete(id);
}

function selectPage(checked: boolean) {
  for (const row of rows.value) selectRow(row.id, checked);
}

async function runRowOperation(id: string, operation: () => Promise<unknown>, message: string) {
  if (rowBusy.value.has(id)) return;
  rowBusy.value.add(id);
  try {
    await operation();
    toast.success(message);
    await reload();
  } catch (cause) {
    toast.error((cause as Error).message);
  } finally {
    rowBusy.value.delete(id);
  }
}

function runRow(id: string, action: SiteAction) {
  const messages = {
    map: "已排队站点结构盘点",
    author: "已排队脚本编写与严格验证",
    collect: "已排队站点采集",
  };
  return runRowOperation(id, () => queueSiteAction(id, action), messages[action]);
}

function cancelRow(id: string, jobId: string) {
  return runRowOperation(id, () => cancelSiteJob(jobId), "已发送取消请求");
}

async function runBulk(action: SiteBulkAction) {
  if (bulkBusy.value || !selected.value.size) return;
  const ids = [...selected.value];
  if (ids.length > 500) {
    toast.error("单次批量操作最多支持 500 个所选站点");
    return;
  }
  bulkBusy.value = true;
  try {
    const result = await runSiteBulkAction(ids, action);
    for (const id of ids) selected.value.delete(id);
    toast.success(`更新 ${result.updated} 个，入队 ${result.queued.length} 个，跳过 ${result.skipped.length} 个`);
    await reload();
  } catch (cause) {
    toast.error((cause as Error).message);
  } finally {
    bulkBusy.value = false;
  }
}
</script>

<template>
  <div class="space-y-3.5">
    <header class="flex flex-wrap items-center justify-between gap-3">
      <h1 class="text-xl font-bold tracking-tight">站点与脚本中心</h1>
      <div class="flex flex-wrap items-center gap-2">
        <button
          type="button" class="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-sm font-medium dark:border-slate-700 dark:bg-slate-900"
          @click="intake = 'import'"
        ><Upload class="h-4 w-4" /> 导入站点</button>
        <button
          type="button" class="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-2.5 py-1.5 text-sm font-medium text-white dark:bg-sky-500 dark:text-slate-950"
          @click="intake = 'create'"
        ><Plus class="h-4 w-4" /> 新建站点</button>
      </div>
    </header>

    <SitesToolbar
      :filters="query" :categories="categories" :counts="current?.filter_status_counts" :loading="loading"
      @change="setFilters" @refresh="reload"
    />

    <div v-if="error" role="alert" class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800 dark:border-rose-900 dark:bg-rose-950 dark:text-rose-200">
      <span>{{ error }}</span>
      <button type="button" class="rounded px-2 py-1 font-medium underline" @click="reload">重试</button>
    </div>

    <SitesTable
      ref="table" :rows="rows" :total="current?.total ?? 0" :page="query.page" :page-size="query.pageSize"
      :loading="loading" :error="error" :selected="selected" :busy="rowBusy"
      @page="setPage" @page-size="setPageSize" @select-row="selectRow" @select-page="selectPage"
      @run="runRow" @cancel="cancelRow"
    >
      <template v-if="query.status === 'partial' || selected.size" #toolbar>
        <div class="flex flex-wrap items-center gap-2 text-xs">
          <button
            v-if="query.status === 'partial'" type="button"
            class="inline-flex items-center gap-1.5 rounded-md border border-amber-200 bg-amber-50 px-2.5 py-1.5 font-semibold text-amber-800 dark:border-amber-800 dark:bg-amber-950 dark:text-amber-200"
            @click="resumeOpen = true"
          ><Play class="h-3.5 w-3.5" /> 续采筛选结果</button>
          <template v-if="selected.size">
            <span class="font-medium tabular-nums">已选 {{ selected.size }} 个</span>
            <button
              v-for="item in bulkActions" :key="item.action" type="button" :disabled="bulkBusy"
              class="rounded-md border border-slate-200 bg-white px-2 py-1.5 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-900"
              @click="runBulk(item.action)"
            >{{ item.label }}</button>
            <button type="button" class="rounded-md px-1 py-1.5 text-slate-600 dark:text-slate-300" @click="selected.clear()">清除勾选</button>
          </template>
        </div>
      </template>
    </SitesTable>

    <SiteIntakeDialogs :mode="intake" @close="intake = null" @saved="reload" @files-queued="router.push('/discovery')" />
    <ResumeSitesDialog :open="resumeOpen" :filters="query" @close="resumeOpen = false" @submitted="reload" />
  </div>
</template>
