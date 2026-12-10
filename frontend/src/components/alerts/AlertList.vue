<script setup lang="ts">
import { computed, ref } from "vue";
import { api, fmtDate, type Data } from "../../api";
import { toast } from "../../api";

const props = defineProps<{ items: Data[] }>();
const emit = defineEmits<{ changed: [] }>();
const showResolved = ref(false);
const visible = computed(() => props.items.filter((item) => showResolved.value || item.status !== "resolved"));
const resolvedCount = computed(() => props.items.filter((item) => item.status === "resolved").length);

async function acknowledge(id: number) {
  try {
    await api(`/alerts/${id}/acknowledge`, { method: "POST" });
    toast.success("已确认处理");
    emit("changed");
  } catch (error) {
    toast.error((error as Error).message);
  }
}
</script>

<template>
  <section class="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
    <div class="mb-4 flex flex-wrap items-center justify-between gap-2">
      <div>
        <h2 class="text-sm font-semibold">预警记录</h2>
        <p class="mt-1 text-xs text-slate-500">{{ items.filter((item) => item.status !== 'resolved').length }} 条待处理</p>
      </div>
      <button v-if="resolvedCount" type="button" class="text-xs text-slate-500 hover:text-sky-600" @click="showResolved = !showResolved">{{ showResolved ? '隐藏已恢复' : `查看已恢复（${resolvedCount}）` }}</button>
    </div>
    <div v-if="!visible.length" class="py-8 text-center text-sm text-slate-400">当前没有待处理预警</div>
    <div v-else class="space-y-2">
      <article v-for="item in visible" :key="item.id" class="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-100 px-3 py-3 dark:border-slate-800">
        <div class="min-w-0 flex-1">
          <div class="flex flex-wrap items-center gap-2 text-sm font-medium">
            <span :class="item.status === 'resolved' ? 'text-emerald-600 dark:text-emerald-400' : item.severity === 'critical' ? 'text-rose-600 dark:text-rose-400' : 'text-amber-600 dark:text-amber-400'">{{ item.status === 'resolved' ? '已恢复' : item.severity === 'critical' ? '严重' : '提醒' }}</span>
            <span>{{ item.title }}</span>
          </div>
          <p class="mt-1 text-xs leading-5 text-slate-500">{{ item.detail }}</p>
          <p class="mt-1 text-[11px] text-slate-400">首次发现 {{ fmtDate(item.first_seen_at) }} · 最近发现 {{ fmtDate(item.last_seen_at) }}</p>
        </div>
        <button v-if="item.status === 'active'" type="button" class="rounded border border-slate-200 px-2.5 py-1.5 text-xs hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-800" @click="acknowledge(item.id)">确认处理</button>
        <span v-else-if="item.status === 'acknowledged'" class="text-xs text-slate-400">已确认</span>
        <span v-else class="text-xs text-emerald-600 dark:text-emerald-400">{{ fmtDate(item.resolved_at) }}</span>
      </article>
    </div>
  </section>
</template>
