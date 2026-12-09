<script setup lang="ts">
import PaginationBar from "./PaginationBar.vue";

withDefaults(
  defineProps<{
    total?: number;
    page?: number;
    pageSize?: number;
    pageSizeOptions?: number[];
    itemLabel?: string;
    maxHeightClass?: string;
    hidePagination?: boolean;
  }>(),
  {
    total: 0,
    page: 1,
    pageSize: 20,
    pageSizeOptions: () => [20, 50, 100],
    itemLabel: "条记录",
    maxHeightClass: "max-h-[calc(100vh-19rem)] min-h-[220px]",
    hidePagination: false,
  },
);

const emit = defineEmits<{
  "update:page": [val: number];
  "update:pageSize": [val: number];
}>();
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
      :class="[
        'overflow-auto [&_thead]:sticky [&_thead]:top-0 [&_thead]:z-20',
        maxHeightClass,
      ]"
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
