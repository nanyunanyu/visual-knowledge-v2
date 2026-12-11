<script setup lang="ts">
import { computed } from "vue";
import type { Data } from "../../api";
import StatusBadge from "../ui/StatusBadge.vue";

const props = defineProps<{ context?: Data | null; description?: string }>();
const statusLabels: Record<string, string> = {
  missing: "未发现说明", unassessed: "待评估", helpful: "可辅助生成", limited: "有限帮助", rejected: "不采用",
};
const sourceLabels: Record<string, string> = {
  figcaption: "图片图注", aria_describedby: "关联说明", detail_page: "详情页", api: "接口描述",
  alt: "替代文本", item_text: "同条目文字", item_description: "采集条目说明", unknown: "未知",
};
const matchLabels: Record<string, string> = {
  same_figure: "同一图框", describedby_id: "说明元素 ID", same_detail: "同一详情页",
  same_api_record: "同一接口记录", same_item: "同一条目", same_image: "同一图片",
  item_record: "采集条目", unknown: "未知",
};
const confidenceLabels: Record<string, string> = { high: "高", medium: "中", low: "低" };
const description = computed(() => props.context?.raw_description || props.description || "");
const status = computed(() => props.context?.status || (description.value ? "unassessed" : "missing"));
const sourceUrl = computed(() => {
  try {
    const url = new URL(String(props.context?.source_url || ""));
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch { return ""; }
});
</script>

<template>
  <div class="rounded-xl border border-sky-200 bg-sky-50 p-3 text-xs text-sky-950 dark:border-sky-800 dark:bg-sky-950/40 dark:text-sky-100">
    <div class="flex items-center justify-between gap-2">
      <strong>网站图片说明</strong>
      <StatusBadge :label="statusLabels[status] || '待评估'" :tone="status === 'helpful' ? 'emerald' : status === 'rejected' ? 'red' : status === 'limited' ? 'amber' : 'slate'" />
    </div>
    <p v-if="description" class="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words leading-relaxed">{{ description }}</p>
    <p v-else class="mt-2 text-slate-500 dark:text-slate-300">采集时未发现逐图文字说明。</p>
    <div v-if="context" class="mt-2 space-y-1 text-[11px] text-slate-600 dark:text-slate-300">
      <div>来源：{{ sourceLabels[context.source_kind] || context.source_kind || '未知' }} · 对应方式：{{ matchLabels[context.match_method] || context.match_method || '未知' }} · 对应置信度：{{ confidenceLabels[context.confidence] || '低' }}</div>
      <div v-if="context.reason">判断：{{ context.reason }}</div>
      <div>最近一次识别或生成提示词注入：{{ context.prompt_injected ? '已注入' : '未注入' }}</div>
      <p>说明仅用于辅助读图，知识点仍须有可见图像依据。</p>
      <a v-if="sourceUrl" :href="sourceUrl" target="_blank" rel="noopener noreferrer" class="text-sky-700 hover:underline dark:text-sky-300">打开说明来源</a>
    </div>
  </div>
</template>
