<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { DialogContent, DialogDescription, DialogOverlay, DialogPortal, DialogRoot, DialogTitle } from "reka-ui";
import { X } from "lucide-vue-next";
import { fmtBytes, toast } from "../../api";
import { callCost, callDate, callDuration, callStatus, getModelCall, stageLabel, type ModelCallDetail } from "../../api/modelCalls";
import StatusBadge from "../ui/StatusBadge.vue";

const props = defineProps<{ callId: number | null }>();
const emit = defineEmits<{ close: [] }>();
const detail = ref<ModelCallDetail | null>(null);
const loading = ref(false);
const error = ref("");
let requestVersion = 0;
const jsonText = (value: unknown) => JSON.stringify(value, null, 2);
const prompt = computed(() => {
  const payload = detail.value?.request_payload;
  return payload ? jsonText({ ...(payload.instructions ? { instructions: payload.instructions } : {}), input: payload.input, messages: payload.messages }) : "";
});
async function load(id: number) {
  const version = ++requestVersion;
  detail.value = null;
  error.value = "";
  loading.value = true;
  try {
    const result = await getModelCall(id);
    if (version === requestVersion) detail.value = result;
  } catch (e) {
    if (version === requestVersion) { error.value = (e as Error).message; toast.error(error.value); }
  } finally {
    if (version === requestVersion) loading.value = false;
  }
}
watch(() => props.callId, (id) => { if (id !== null) void load(id); else { requestVersion++; detail.value = null; } }, { immediate: true });
async function copy(value: string) {
  try { await navigator.clipboard.writeText(value); toast.success("已复制"); }
  catch { toast.error("复制失败，请选中文本手动复制"); }
}
</script>

<template>
  <DialogRoot :open="callId !== null" @update:open="!$event && emit('close')">
    <DialogPortal>
      <DialogOverlay class="fixed inset-0 z-50 bg-slate-950/55 backdrop-blur-[2px]" />
      <DialogContent class="fixed inset-y-0 right-0 z-50 w-full max-w-4xl overflow-y-auto border-l border-slate-200 bg-white p-6 shadow-2xl dark:border-slate-800 dark:bg-slate-900">
        <div class="mb-5 flex items-center justify-between gap-4">
          <DialogTitle class="text-lg font-semibold">模型调用详情 #{{ callId }}</DialogTitle>
          <button aria-label="关闭详情" class="rounded p-2 hover:bg-slate-100 dark:hover:bg-slate-800" @click="emit('close')"><X class="h-5 w-5" /></button>
        </div>
        <DialogDescription class="mb-4 text-xs text-slate-500">调用摘要永久保留；已有记录的正文可展开查看。时间均为北京时间。</DialogDescription>
        <p v-if="loading" role="status" class="py-10 text-center text-slate-500">正在加载详情…</p>
        <div v-else-if="error" role="alert" class="space-y-3 py-10 text-center text-rose-600"><p>{{ error }}</p><button class="underline" @click="callId !== null && load(callId)">重试</button></div>
        <div v-else-if="detail" :key="detail.id" class="space-y-5 text-sm">
          <section class="rounded-lg border border-slate-200 p-4 dark:border-slate-700">
            <div class="mb-4 flex flex-wrap items-center justify-between gap-3"><h2 class="font-semibold">调用概要</h2><StatusBadge v-bind="callStatus[detail.status]" /></div>
            <dl class="grid grid-cols-[5rem_1fr] gap-x-4 gap-y-2 break-all">
              <dt class="text-slate-500">模型</dt><dd>{{ detail.model }}</dd>
              <template v-if="detail.provider_connection_id">
                <dt class="text-slate-500">服务商连接</dt><dd>{{ detail.provider_connection_name || detail.provider_connection_id }}</dd>
              </template>
              <dt class="text-slate-500">服务商地址</dt><dd>{{ detail.provider }}</dd>
              <dt class="text-slate-500">请求地址</dt><dd>{{ detail.endpoint }}</dd>
              <dt class="text-slate-500">阶段 / 操作</dt><dd>{{ stageLabel(detail.stage) }} / {{ detail.action }}</dd>
              <dt class="text-slate-500">关联资源</dt><dd><router-link v-if="detail.site_id" :to="`/sites/${detail.site_id}`" class="mr-3 text-sky-600">{{ detail.site_name || detail.site_id }}</router-link><router-link v-if="detail.asset_id" :to="`/review/${detail.asset_id}`" class="text-sky-600">资产 {{ detail.asset_id }}</router-link><span v-if="!detail.site_id && !detail.asset_id">—</span></dd>
              <dt class="text-slate-500">任务</dt><dd>{{ detail.job_id || '—' }}</dd>
              <dt class="text-slate-500">开始 / 结束</dt><dd>{{ callDate(detail.started_at) }} / {{ callDate(detail.finished_at) }}</dd>
              <dt class="text-slate-500">耗时 / HTTP</dt><dd>{{ callDuration(detail.duration_ms) }} / {{ detail.http_status ?? '—' }}</dd>
              <dt class="text-slate-500">Token</dt><dd>{{ detail.usage_known ? `输入 ${detail.input_tokens.toLocaleString()}（缓存读取 ${detail.cache_read_tokens.toLocaleString()}）/ 输出 ${detail.output_tokens.toLocaleString()}` : '服务商未提供完整用量' }}</dd>
              <dt class="text-slate-500">费用</dt><dd>{{ callCost(detail) }}</dd>
              <dt class="text-slate-500">单价快照</dt><dd>每百万 Token：输入 {{ detail.input_price_per_million ?? '未知' }} / 缓存读取 {{ detail.cache_read_price_per_million ?? detail.input_price_per_million ?? '未知' }} / 输出 {{ detail.output_price_per_million ?? '未知' }} {{ detail.currency }}</dd>
              <dt class="text-slate-500">逻辑调用</dt><dd class="font-mono text-xs">{{ detail.logical_call_id }}</dd>
            </dl>
            <p v-if="detail.status === 'started'" class="mt-3 text-xs text-amber-600">尚未收到结束记录；请求可能仍在进行，也可能因进程退出而中断。</p>
            <p v-if="!detail.has_request_body && !detail.has_response_body" class="mt-3 text-xs text-slate-500">该记录仅保存调用摘要，未保存提示词、请求参数和响应正文。</p>
          </section>
          <section v-if="detail.error_detail || detail.error_type" class="rounded-lg border border-rose-200 p-4 dark:border-rose-900">
            <h2 class="mb-2 font-semibold text-rose-600">错误摘要 {{ detail.error_type }}</h2>
            <pre class="max-h-80 overflow-auto whitespace-pre-wrap break-all text-xs">{{ detail.error_detail }}</pre>
            <button class="mt-2 text-xs text-sky-600" @click="copy(detail.error_detail)">复制错误</button>
          </section>
          <details v-if="detail.has_request_body" class="rounded-lg border border-slate-200 p-4 dark:border-slate-700">
            <summary class="cursor-pointer font-semibold">完整提示词与消息</summary>
            <button class="my-3 text-xs text-sky-600" @click="copy(prompt)">复制正文</button>
            <pre class="max-h-[60vh] overflow-auto whitespace-pre-wrap break-all rounded bg-slate-50 p-3 text-xs dark:bg-slate-950">{{ prompt }}</pre>
          </details>
          <details v-if="detail.has_request_body" class="rounded-lg border border-slate-200 p-4 dark:border-slate-700">
            <summary class="cursor-pointer font-semibold">完整请求参数</summary>
            <button class="my-3 text-xs text-sky-600" @click="copy(jsonText(detail.request_payload))">复制请求 JSON</button>
            <pre class="max-h-[60vh] overflow-auto whitespace-pre-wrap break-all rounded bg-slate-50 p-3 text-xs dark:bg-slate-950">{{ jsonText(detail.request_payload) }}</pre>
          </details>
          <details v-if="detail.has_response_body" class="rounded-lg border border-slate-200 p-4 dark:border-slate-700">
            <summary class="cursor-pointer font-semibold">模型响应</summary>
            <button class="my-3 text-xs text-sky-600" @click="copy(jsonText(detail.response_payload))">复制响应 JSON</button>
            <pre class="max-h-[60vh] overflow-auto whitespace-pre-wrap break-all rounded bg-slate-50 p-3 text-xs dark:bg-slate-950">{{ jsonText(detail.response_payload) }}</pre>
            <details class="mt-3"><summary class="cursor-pointer text-xs">原始响应 / 事件流</summary><button class="my-3 text-xs text-sky-600" @click="copy(detail.raw_response)">复制响应正文</button><pre class="max-h-[60vh] overflow-auto whitespace-pre-wrap break-all text-xs">{{ detail.raw_response || '—' }}</pre></details>
          </details>
          <section class="rounded-lg border border-slate-200 p-4 dark:border-slate-700">
            <h2 class="mb-3 font-semibold">同一逻辑调用的全部尝试（{{ detail.attempts.length }}）</h2>
            <p class="mb-3 text-xs text-slate-500">包含重试、接口回退、参数兼容请求与 Agent 多轮调用。</p>
            <ol class="space-y-2"><li v-for="attempt in detail.attempts" :key="attempt.id"><button class="flex w-full flex-wrap items-center gap-2 rounded border p-3 text-left text-xs hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-800" :class="attempt.id === detail.id ? 'border-sky-500' : 'border-slate-200'" @click="load(attempt.id)"><span>#{{ attempt.attempt_no }} · 记录 {{ attempt.id }}</span><StatusBadge v-bind="callStatus[attempt.status]" /><span class="break-all">{{ attempt.endpoint }}</span><span>HTTP {{ attempt.http_status ?? '—' }} · {{ callDuration(attempt.duration_ms) }}</span></button></li></ol>
          </section>
          <details class="rounded-lg border border-slate-200 p-4 dark:border-slate-700">
            <summary class="cursor-pointer font-semibold">图片元数据（{{ detail.image_metadata.length }}）</summary>
            <p v-if="!detail.image_metadata.length" class="mt-3 text-slate-500">无内嵌图片</p>
            <dl v-for="(image, i) in detail.image_metadata" :key="i" class="mt-4 space-y-1 break-all rounded bg-slate-50 p-3 text-xs dark:bg-slate-950"><dt class="font-semibold">图片 {{ i + 1 }} · {{ image.mime_type }} · {{ fmtBytes(image.size_bytes) }}</dt><dd>SHA-256：{{ image.sha256 }}</dd><dd>资产：{{ image.asset_id || '—' }}</dd><dd>存储键：{{ image.storage_key || '—' }}</dd></dl>
            <button class="mt-3 text-xs text-sky-600" @click="copy(jsonText(detail.image_metadata))">复制图片元数据 JSON</button>
          </details>
        </div>
      </DialogContent>
    </DialogPortal>
  </DialogRoot>
</template>
