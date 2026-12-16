<script setup lang="ts">
import { computed } from "vue";
import {
  DropdownMenuContent, DropdownMenuItem, DropdownMenuPortal, DropdownMenuRoot, DropdownMenuTrigger,
} from "reka-ui";
import { Ellipsis } from "lucide-vue-next";
import type { SiteAction, SiteListRow } from "../../api/sites";

const props = defineProps<{ site: SiteListRow; busy: boolean }>();
const emit = defineEmits<{ run: [SiteAction]; cancel: [string] }>();

const actions = computed(() => {
  const { active_job, active_run, active_adapter, access_policy, collection_status } = props.site;
  if (active_job || active_run || props.site.access_block_reason || access_policy === "manual") return [];
  const available: { kind: SiteAction; label: string }[] = [];
  if (!active_adapter && collection_status === "discovered") available.push({ kind: "map", label: "盘点" });
  if (collection_status === "mapped") available.push({ kind: "author", label: "编脚本" });
  if (active_adapter?.enabled !== false) {
    available.push({ kind: "collect", label: collection_status === "partial" ? "续采" : "采集" });
  }
  return available;
});
const primary = computed(() =>
  ["blocked", "suspect_incomplete"].includes(props.site.collection_status) ? undefined : actions.value[0],
);
const secondary = computed(() => actions.value.filter((action) => action !== primary.value));
const detailPath = computed(() => `/sites/${encodeURIComponent(props.site.id)}`);
</script>

<template>
  <div class="flex items-center justify-end gap-1.5 whitespace-nowrap">
    <button
      v-if="primary" type="button" :disabled="busy"
      class="rounded-md bg-slate-900 px-2.5 py-1.5 text-xs font-semibold text-white disabled:opacity-50 dark:bg-sky-500 dark:text-slate-950"
      @click="emit('run', primary.kind)"
    >{{ primary.label }}</button>
    <router-link
      v-else :to="detailPath"
      class="rounded-md border border-slate-200 px-2 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
    >查看详情</router-link>
    <DropdownMenuRoot v-if="secondary.length || site.active_job">
      <DropdownMenuTrigger
        :disabled="busy" :aria-label="`${site.name}的更多操作`"
        class="rounded-md p-1.5 text-slate-600 hover:bg-slate-100 disabled:opacity-50 dark:text-slate-300 dark:hover:bg-slate-800"
      ><Ellipsis class="h-4 w-4" /></DropdownMenuTrigger>
      <DropdownMenuPortal>
        <DropdownMenuContent
          align="end" :side-offset="4"
          class="z-50 min-w-28 rounded-lg border border-slate-200 bg-white p-1 text-xs shadow-lg dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
        >
          <DropdownMenuItem
            v-for="item in secondary" :key="item.kind"
            class="cursor-pointer rounded-md px-2.5 py-2 outline-none data-highlighted:bg-slate-100 dark:data-highlighted:bg-slate-800"
            @select="emit('run', item.kind)"
          >{{ item.label }}</DropdownMenuItem>
          <DropdownMenuItem
            v-if="site.active_job"
            class="cursor-pointer rounded-md px-2.5 py-2 text-rose-600 outline-none data-highlighted:bg-rose-50 dark:text-rose-300 dark:data-highlighted:bg-rose-950"
            @select="emit('cancel', site.active_job.id)"
          >停止{{ site.active_job.kind === 'site_map' ? '盘点' : site.active_job.kind === 'site_author' ? '编脚本' : site.active_job.kind === 'site_verify' ? '验收' : '采集' }}</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenuPortal>
    </DropdownMenuRoot>
  </div>
</template>
