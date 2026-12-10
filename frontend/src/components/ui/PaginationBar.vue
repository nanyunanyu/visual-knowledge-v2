<script setup lang="ts">
import { computed, ref } from "vue";
import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight } from "lucide-vue-next";

const props = withDefaults(
  defineProps<{
    page: number;
    pageSize: number;
    total: number;
    pageSizeOptions?: number[];
    itemLabel?: string;
  }>(),
  {
    pageSizeOptions: () => [20, 50, 100],
    itemLabel: "条记录",
  },
);

const emit = defineEmits<{
  "update:page": [val: number];
  "update:pageSize": [val: number];
}>();

const jumpInput = ref<string | number>("");

const totalPages = computed(() => Math.max(1, Math.ceil(props.total / Math.max(1, props.pageSize))));

const normalizedOptions = computed(() => {
  const set = new Set<number>(props.pageSizeOptions);
  set.add(props.pageSize);
  return [...set].sort((a, b) => a - b);
});

type PageToken = number | "ellipsis-left" | "ellipsis-right";

const pageTokens = computed<PageToken[]>(() => {
  const last = totalPages.value;
  const cur = Math.min(Math.max(1, props.page), last);
  if (last <= 7) {
    return Array.from({ length: last }, (_, idx) => idx + 1);
  }
  const tokens: PageToken[] = [1];
  const left = Math.max(2, cur - 1);
  const right = Math.min(last - 1, cur + 1);
  if (left > 2) tokens.push("ellipsis-left");
  for (let p = left; p <= right; p += 1) tokens.push(p);
  if (right < last - 1) tokens.push("ellipsis-right");
  tokens.push(last);
  return tokens;
});

function goTo(target: number) {
  const clamped = Math.min(Math.max(1, target), totalPages.value);
  if (clamped !== props.page) {
    emit("update:page", clamped);
  }
}

function onPageSizeChange(ev: Event) {
  const raw = Number((ev.target as HTMLSelectElement).value);
  if (Number.isFinite(raw) && raw > 0) {
    emit("update:pageSize", raw);
  }
}

function commitJump() {
  const parsed = Number.parseInt(String(jumpInput.value).trim(), 10);
  jumpInput.value = "";
  if (!Number.isFinite(parsed)) return;
  goTo(parsed);
}
</script>

<template>
  <div class="flex flex-wrap items-center justify-between gap-3 text-xs text-slate-500 dark:text-slate-400">
    <div class="flex flex-wrap items-center gap-3 tabular-nums">
      <span>共 <strong class="text-slate-800 dark:text-slate-200">{{ total }}</strong> {{ itemLabel }} · 第 {{ page }} / {{ totalPages }} 页</span>
      <label class="inline-flex items-center gap-1.5">
        <span>每页</span>
        <select
          :value="pageSize"
          class="rounded-md border border-slate-200 bg-white px-2 py-1 text-xs text-slate-700 focus:border-slate-400 focus:outline-none dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200"
          @change="onPageSizeChange"
        >
          <option v-for="opt in normalizedOptions" :key="opt" :value="opt">{{ opt }} 条</option>
        </select>
      </label>
    </div>

    <div class="flex flex-wrap items-center gap-1.5">
      <button
        type="button"
        title="首页"
        :disabled="page <= 1"
        class="inline-flex items-center gap-0.5 rounded-md border border-slate-200 bg-white px-2 py-1 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40 dark:border-slate-700 dark:bg-slate-900 dark:hover:bg-slate-800"
        @click="goTo(1)"
      >
        <ChevronsLeft class="h-3.5 w-3.5" />
        <span class="hidden sm:inline">首页</span>
      </button>
      <button
        type="button"
        title="上一页"
        :disabled="page <= 1"
        class="inline-flex items-center gap-0.5 rounded-md border border-slate-200 bg-white px-2 py-1 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40 dark:border-slate-700 dark:bg-slate-900 dark:hover:bg-slate-800"
        @click="goTo(page - 1)"
      >
        <ChevronLeft class="h-3.5 w-3.5" />
        <span class="hidden sm:inline">上一页</span>
      </button>

      <div class="flex items-center gap-1 tabular-nums">
        <template v-for="token in pageTokens" :key="String(token)">
          <span v-if="typeof token === 'string'" class="px-1 text-slate-400">...</span>
          <button
            v-else
            type="button"
            :class="[
              'min-w-7 rounded-md px-2 py-1 text-center font-medium transition-colors',
              token === page
                ? 'bg-slate-900 text-white dark:bg-sky-500 dark:text-slate-950'
                : 'border border-slate-200 bg-white text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300 dark:hover:bg-slate-800',
            ]"
            @click="goTo(token)"
          >
            {{ token }}
          </button>
        </template>
      </div>

      <button
        type="button"
        title="下一页"
        :disabled="page >= totalPages"
        class="inline-flex items-center gap-0.5 rounded-md border border-slate-200 bg-white px-2 py-1 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40 dark:border-slate-700 dark:bg-slate-900 dark:hover:bg-slate-800"
        @click="goTo(page + 1)"
      >
        <span class="hidden sm:inline">下一页</span>
        <ChevronRight class="h-3.5 w-3.5" />
      </button>
      <button
        type="button"
        title="末页"
        :disabled="page >= totalPages"
        class="inline-flex items-center gap-0.5 rounded-md border border-slate-200 bg-white px-2 py-1 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40 dark:border-slate-700 dark:bg-slate-900 dark:hover:bg-slate-800"
        @click="goTo(totalPages)"
      >
        <span class="hidden sm:inline">末页</span>
        <ChevronsRight class="h-3.5 w-3.5" />
      </button>

      <div class="ml-1 flex items-center gap-1 border-l border-slate-200 pl-2 dark:border-slate-700">
        <span>跳至</span>
        <input
          v-model="jumpInput"
          type="number"
          min="1"
          :max="totalPages"
          :placeholder="String(page)"
          class="w-14 rounded-md border border-slate-200 bg-white px-2 py-1 text-center tabular-nums text-slate-700 focus:border-slate-400 focus:outline-none dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200"
          @keydown.enter.prevent="commitJump"
        />
        <span>页</span>
        <button
          type="button"
          class="rounded-md border border-slate-200 bg-white px-2 py-1 font-medium text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
          @click="commitJump"
        >
          跳转
        </button>
      </div>
    </div>
  </div>
</template>
