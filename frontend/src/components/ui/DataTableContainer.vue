<script setup lang="ts">
import { ref, watch } from "vue";
import PaginationBar from "./PaginationBar.vue";

const props = withDefaults(
  defineProps<{
    total?: number;
    page?: number;
    pageSize?: number;
    pageSizeOptions?: number[];
    itemLabel?: string;
    maxHeightClass?: string;
    hidePagination?: boolean;
    scrollKey?: string;
    loading?: boolean;
  }>(),
  {
    total: 0,
    page: 1,
    pageSize: 20,
    pageSizeOptions: () => [20, 50, 100],
    itemLabel: "条记录",
    maxHeightClass: "max-h-[calc(100vh-19rem)] min-h-[220px]",
    hidePagination: false,
    loading: false,
  },
);

const emit = defineEmits<{
  "update:page": [val: number];
  "update:pageSize": [val: number];
}>();

const scrollContainer = ref<HTMLDivElement | null>(null);
defineExpose({ scrollContainer });

function rememberScroll() {
  if (!props.scrollKey || props.loading || !scrollContainer.value) return;
  const { scrollTop: top, scrollLeft: left } = scrollContainer.value;
  try {
    sessionStorage.setItem(props.scrollKey, JSON.stringify({ top, left }));
  } catch {}
}

watch(
  [scrollContainer, () => props.scrollKey, () => props.loading],
  () => {
    if (!props.scrollKey || props.loading || !scrollContainer.value) return;
    let top = 0;
    let left = 0;
    try {
      const saved = JSON.parse(sessionStorage.getItem(props.scrollKey) || "null");
      if (Number.isFinite(saved?.top) && saved.top >= 0) top = saved.top;
      if (Number.isFinite(saved?.left) && saved.left >= 0) left = saved.left;
    } catch {}
    scrollContainer.value.scrollTop = top;
    scrollContainer.value.scrollLeft = left;
  },
  { flush: "post" },
);
</script>

<template>
  <div class="flex flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xs dark:border-slate-800 dark:bg-slate-900">
    <div
      v-if="$slots.toolbar"
      class="border-b border-slate-200 bg-slate-50/80 px-4 py-2.5 dark:border-slate-800 dark:bg-slate-950/70"
    >
      <slot name="toolbar" />
    </div>

    <div
      ref="scrollContainer"
      :class="[
        'overflow-auto [&_thead]:sticky [&_thead]:top-0 [&_thead]:z-20',
        maxHeightClass,
      ]"
      @scroll="rememberScroll"
    >
      <slot />
    </div>

    <div
      v-if="!hidePagination"
      class="border-t border-slate-200 bg-slate-50/50 px-4 py-2.5 dark:border-slate-800 dark:bg-slate-950/50"
    >
      <PaginationBar
        :page="page"
        :page-size="pageSize"
        :total="total"
        :page-size-options="pageSizeOptions"
        :item-label="itemLabel"
        @update:page="emit('update:page', $event)"
        @update:page-size="emit('update:pageSize', $event)"
      />
    </div>
  </div>
</template>
