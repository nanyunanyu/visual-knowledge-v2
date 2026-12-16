<script setup lang="ts">
import { computed, onScopeDispose, ref, shallowRef, watch } from "vue";
import { toast } from "../../api";
import { previewSiteResumes, resumeSites, type ResumePreview, type SiteFilters } from "../../api/sites";
import AppDialog from "../ui/AppDialog.vue";

const props = defineProps<{ open: boolean; filters: SiteFilters }>();
const emit = defineEmits<{ close: []; submitted: [] }>();
const preview = shallowRef<ResumePreview>();
const snapshot = shallowRef<SiteFilters>();
const reviewing = ref(false);
const submitting = ref(false);
const error = ref("");
const result = shallowRef<Awaited<ReturnType<typeof resumeSites>>>();
let request: AbortController | undefined;

const skipReasons = computed(() => {
  const reasons = new Map<string, number>();
  for (const item of result.value?.skipped ?? []) {
    reasons.set(item.reason, (reasons.get(item.reason) ?? 0) + 1);
  }
  return reasons;
});

async function load() {
  if (!snapshot.value) return;
  request?.abort();
  const controller = new AbortController();
  request = controller;
  reviewing.value = true;
  error.value = "";
  try {
    const response = await previewSiteResumes(snapshot.value, controller.signal);
    if (!controller.signal.aborted) preview.value = response;
  } catch (cause) {
    if (!controller.signal.aborted) error.value = (cause as Error).message;
  } finally {
    if (request === controller) reviewing.value = false;
  }
}

watch(() => props.open, (open) => {
  if (!open) {
    request?.abort();
    return;
  }
  snapshot.value = { ...props.filters };
  preview.value = undefined;
  result.value = undefined;
  void load();
});
onScopeDispose(() => request?.abort());

function close(open: boolean) {
  if (!open && !submitting.value) emit("close");
}

async function submit() {
  if (submitting.value || !preview.value?.count || !snapshot.value || result.value) return;
  submitting.value = true;
  error.value = "";
  try {
    result.value = await resumeSites(snapshot.value, preview.value.site_ids);
    emit("submitted");
    if (!result.value.skipped.length) {
      toast.success(`已为 ${result.value.queued} 个站点排队续采`);
      emit("close");
    }
  } catch (cause) {
    error.value = (cause as Error).message;
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <AppDialog :open="open" title="续采筛选结果" max-width="max-w-md" @update:open="close">
    <div class="space-y-4 text-sm">
      <dl v-if="snapshot" class="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 rounded-lg bg-slate-50 p-3 text-xs dark:bg-slate-950">
        <dt class="text-slate-500 dark:text-slate-400">范围</dt><dd>断点待续采 · 全部结果页</dd>
        <dt class="text-slate-500 dark:text-slate-400">搜索</dt><dd class="break-words">{{ snapshot.q.trim() || '不限' }}</dd>
        <dt class="text-slate-500 dark:text-slate-400">类别</dt><dd class="break-words">{{ snapshot.category || '全部类别' }}</dd>
        <dt class="text-slate-500 dark:text-slate-400">采全度</dt><dd>{{ snapshot.coverageOnly ? '仅待核对' : '不限' }}</dd>
      </dl>
      <p v-if="reviewing" role="status">正在查询可续采站点…</p>
      <div v-else-if="result" role="status">
        <p>已排队 {{ result.queued }} 个站点，跳过 {{ result.skipped.length }} 个。</p>
        <ul class="mt-2 list-disc pl-5 text-xs text-slate-600 dark:text-slate-300">
          <li v-for="[reason, count] in skipReasons" :key="reason">{{ reason }}（{{ count }} 个）</li>
        </ul>
      </div>
      <p v-else-if="preview" role="status">
        {{ preview.count ? `将为 ${preview.count} 个符合条件的站点排队续采。` : '当前筛选下没有可续采的站点。' }}
      </p>
      <p v-if="error" role="alert" class="text-rose-700 dark:text-rose-300">{{ error }}</p>
      <div class="flex justify-end gap-2">
        <button type="button" :disabled="submitting" class="rounded-lg border border-slate-300 px-3 py-1.5 dark:border-slate-700" @click="close(false)">
          {{ result ? '关闭' : '取消' }}
        </button>
        <button v-if="!preview && error" type="button" class="rounded-lg bg-slate-900 px-3 py-1.5 text-white dark:bg-sky-500 dark:text-slate-950" @click="load">
          重新预览
        </button>
        <button
          v-else-if="!result" type="button" :disabled="!preview?.count || reviewing || submitting"
          class="rounded-lg bg-slate-900 px-3 py-1.5 font-medium text-white disabled:opacity-45 dark:bg-sky-500 dark:text-slate-950"
          @click="submit"
        >{{ submitting ? '正在排队…' : '确认续采' }}</button>
      </div>
    </div>
  </AppDialog>
</template>
