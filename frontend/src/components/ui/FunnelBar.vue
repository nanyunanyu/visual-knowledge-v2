<script setup lang="ts">
import { computed } from "vue";

const props = defineProps<{
  estimated: number;
  discovered: number;
  ingested: number;
}>();

const denom = computed(() => Math.max(props.estimated || 0, props.discovered || 0, props.ingested || 0, 1));
const discPct = computed(() => Math.min(100, Math.round((props.discovered / denom.value) * 100)));
const ingPct = computed(() => Math.min(100, Math.round((props.ingested / denom.value) * 100)));
</script>

<template>
  <div class="min-w-36 space-y-1">
    <div class="flex items-center justify-between text-xs tabular-nums text-slate-600 dark:text-slate-300">
      <span>入库 <strong class="font-semibold text-slate-900 dark:text-white">{{ ingested }}</strong></span>
      <span class="text-slate-400">
        发现 {{ discovered }}<template v-if="estimated > 0"> / 预估 {{ estimated }}</template>
      </span>
    </div>
    <div class="relative h-1.5 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
      <div class="absolute left-0 top-0 h-full bg-sky-300 dark:bg-sky-700" :style="{ width: `${discPct}%` }" />
      <div class="absolute left-0 top-0 h-full bg-emerald-500 dark:bg-emerald-400" :style="{ width: `${ingPct}%` }" />
    </div>
  </div>
</template>
