<script setup lang="ts">
import { toasts } from "../../api";
import { CheckCircle2, AlertCircle, Info } from "lucide-vue-next";
</script>

<template>
  <div class="pointer-events-none fixed right-4 top-4 z-[100] flex w-88 max-w-[calc(100vw-2rem)] flex-col gap-2">
    <div
      v-for="item in toasts"
      :key="item.id"
      :class="[
        'pointer-events-auto flex items-start gap-2.5 rounded-lg border px-3.5 py-2.5 text-sm shadow-lg backdrop-blur',
        item.type === 'error'
          ? 'border-rose-200 bg-rose-50/95 text-rose-900 dark:border-rose-800 dark:bg-rose-950/90 dark:text-rose-100'
          : item.type === 'success'
            ? 'border-emerald-200 bg-emerald-50/95 text-emerald-900 dark:border-emerald-800 dark:bg-emerald-950/90 dark:text-emerald-100'
            : 'border-slate-200 bg-white/95 text-slate-900 dark:border-slate-700 dark:bg-slate-900/95 dark:text-slate-100',
      ]"
    >
      <AlertCircle v-if="item.type === 'error'" class="mt-0.5 h-4 w-4 shrink-0 text-rose-600 dark:text-rose-400" />
      <CheckCircle2 v-else-if="item.type === 'success'" class="mt-0.5 h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
      <Info v-else class="mt-0.5 h-4 w-4 shrink-0 text-sky-600 dark:text-sky-400" />
      <span class="leading-snug">{{ item.text }}</span>
    </div>
  </div>
</template>
