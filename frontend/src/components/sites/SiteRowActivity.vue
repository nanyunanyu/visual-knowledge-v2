<script setup lang="ts">
import { computed } from "vue";
import { Loader2 } from "lucide-vue-next";
import { fmtDate, formatJobProgress, JOB_STATUS_META, SITE_JOB_KIND_META } from "../../api";
import type { SiteListRow } from "../../api/sites";

const props = defineProps<{ site: SiteListRow }>();
const active = computed(() => props.site.active_job);
const failure = computed(() => {
  const { latest_prep_job: job, active_adapter: adapter, last_error: error } = props.site;
  if (job?.status === "failed" && (!adapter || job.updated_at >= adapter.created_at)) {
    return `${SITE_JOB_KIND_META[job.kind]?.label || "预处理"}失败：${job.error || error || "请查看详情"}`;
  }
  return error && `异常：${error}`;
});
</script>

<template>
  <div class="min-w-0 text-xs text-slate-500 dark:text-slate-400">
    <template v-if="active">
      <div class="flex items-center gap-1.5 font-medium text-indigo-600 dark:text-indigo-300">
        <Loader2 class="h-3.5 w-3.5 shrink-0 animate-spin" />
        <span>{{ SITE_JOB_KIND_META[active.kind]?.label || active.kind }} · {{ JOB_STATUS_META[active.status]?.label || active.status }}</span>
        <span v-if="active.total > 0" class="tabular-nums">{{ active.processed }}/{{ active.total }}</span>
      </div>
      <div class="mt-0.5 truncate" :title="formatJobProgress(active)">{{ formatJobProgress(active) }}</div>
    </template>
    <div v-else-if="site.active_run" class="font-medium text-amber-700 dark:text-amber-300">采集任务进行中</div>
    <div v-else>
      <div v-if="failure" class="truncate text-rose-600 dark:text-rose-300" :title="failure">{{ failure }}</div>
      <div v-if="site.last_run_at" class="tabular-nums">{{ fmtDate(site.last_run_at) }}</div>
      <div v-else-if="!failure" class="hidden lg:block">暂无运行</div>
    </div>
  </div>
</template>
