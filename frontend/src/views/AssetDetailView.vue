<script setup lang="ts">
const captureLabels: Record<string,string> = { download: "原图下载", browser_download: "浏览器下载", svg: "SVG 高清转换", inline_svg: "内联 SVG 高清转换", element_screenshot: "Playwright 元素截图", legacy_file: "原脚本本地文件" };
import { computed, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ArrowLeft, Check, ChevronLeft, ChevronRight, Save, ShieldCheck, Sparkles, X, ZoomIn, ZoomOut } from "lucide-vue-next";
import { AI_STATE_META, api, AUDIT_STATUS_META, toast, type Data } from "../api";
import StatusBadge from "../components/ui/StatusBadge.vue";
import SourceContextPanel from "../components/assets/SourceContextPanel.vue";

const props = defineProps<{ qualityOnly?: boolean }>();
const route = useRoute();
const router = useRouter();

const assetId = computed(() => String(route.params.id || ""));
const listPath = computed(() => (props.qualityOnly ? "/quality" : "/review"));

const asset = ref<Data | null>(null);
const adjacent = ref<{ prev_id: string | null; next_id: string | null; index: number | null; total: number } | null>(null);
const categories = ref<Record<string, string[]>>({});
const zoom = ref(1);
const busy = ref(false);

const form = reactive({
  discipline: "",
  subfield: "",
  image_type: "",
  knowledge_point: "",
  description: "",
});
const prov = reactive({
  source_name: "",
  source_url: "",
  license: "",
  attribution: "",
  license_verified: false,
});

const subfieldOptions = computed(() => {
  if (form.discipline && categories.value[form.discipline]) return categories.value[form.discipline];
  return Object.values(categories.value).flat();
});

function syncForm(d: Data) {
  form.discipline = d.discipline || "";
  form.subfield = d.subfield || "";
  form.image_type = d.image_type || "";
  form.knowledge_point = d.knowledge_point || "";
  form.description = d.description || "";
  prov.source_name = d.source_name || "";
  prov.source_url = d.source_url || "";
  prov.license = d.license || "";
  prov.attribution = d.attribution || "";
  prov.license_verified = Boolean(d.license_verified);
}

async function load() {
  try {
    const qs = new URLSearchParams();
    for (const k of ["site_id", "delivery_batch_id", "discipline", "subfield", "ai_stage_state", "audit_status", "q", "quality"]) {
      if (route.query[k]) qs.set(k, String(route.query[k]));
    }
    const [detail, adj] = await Promise.all([
      api<Data>(`/assets/${encodeURIComponent(assetId.value)}`),
      api<any>(`/assets/${encodeURIComponent(assetId.value)}/adjacent?${qs}`),
    ]);
    asset.value = detail;
    adjacent.value = adj;
    syncForm(detail);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function saveText() {
  busy.value = true;
  try {
    const updated = await api<Data>(`/assets/${encodeURIComponent(assetId.value)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(form),
    });
    asset.value = updated;
    toast.success("标注文本已保存");
  } catch (e) {
    toast.error((e as Error).message);
  } finally {
    busy.value = false;
  }
}

async function saveMetadata(qualityOverride?: "pass" | "reject") {
  busy.value = true;
  try {
    const body: Record<string, unknown> = { ...prov };
    if (qualityOverride) body.quality = qualityOverride;
    const updated = await api<Data>(`/assets/${encodeURIComponent(assetId.value)}/metadata`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    asset.value = updated;
    syncForm(updated);
    if (qualityOverride === "pass") {
      toast.success("已确认图像清晰可用");
    } else if (qualityOverride === "reject") {
      toast.info("已标记图像不可用");
    } else {
      toast.success("来源信息已保存");
    }
  } catch (e) {
    toast.error((e as Error).message);
  } finally {
    busy.value = false;
  }
}

async function triggerAi(mode: "pipeline" | "audit") {
  busy.value = true;
  try {
    await api(`/assets/${encodeURIComponent(assetId.value)}/ai?mode=${mode}`, { method: "POST" });
    toast.info(mode === "audit" ? "已提交模型审核" : "已提交 AI 初筛与知识点生成");
    window.setTimeout(() => void load(), 2500);
  } catch (e) {
    toast.error((e as Error).message);
  } finally {
    busy.value = false;
  }
}

function adoptSuggestion() {
  if (!asset.value?.suggestion) return;
  Object.assign(form, asset.value.suggestion);
  toast.info("已将 AI 建议填入编辑表单，请核对后保存");
}

function go(id: string | null | undefined) {
  if (!id) return;
  void router.push({ path: `${listPath.value}/${id}`, query: route.query });
}

function onKeydown(ev: KeyboardEvent) {
  const el = ev.target as HTMLElement | null;
  if (el && (["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName) || el.isContentEditable)) return;
  if (ev.key === "ArrowLeft") {
    ev.preventDefault();
    go(adjacent.value?.prev_id);
  } else if (ev.key === "ArrowRight") {
    ev.preventDefault();
    go(adjacent.value?.next_id);
  } else if (ev.key.toLowerCase() === "s") {
    ev.preventDefault();
    void saveText();
  } else if (ev.key.toLowerCase() === "g") {
    ev.preventDefault();
    void triggerAi("pipeline");
  }
}

watch(assetId, () => {
  zoom.value = 1;
  void load();
});

onMounted(async () => {
  try {
    const m = await api<Data>("/meta");
    categories.value = m.categories || {};
  } catch {}
  await load();
  window.addEventListener("keydown", onKeydown);
});
onUnmounted(() => {
  window.removeEventListener("keydown", onKeydown);
});
</script>

<template>
  <div v-if="asset" class="space-y-4">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-3">
        <button type="button" class="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium dark:border-slate-700 dark:bg-slate-900" @click="router.push({ path: listPath, query: route.query })">
          <ArrowLeft class="h-3.5 w-3.5" /> 返回列表
        </button>
        <StatusBadge :label="AI_STATE_META[asset.ai_stage_state]?.label || asset.ai_stage_state" :tone="AI_STATE_META[asset.ai_stage_state]?.tone" />
        <StatusBadge :label="AUDIT_STATUS_META[asset.audit_status]?.label || asset.audit_status" :tone="AUDIT_STATUS_META[asset.audit_status]?.tone" />
      </div>

      <div class="flex items-center gap-2 text-xs">
        <span class="text-slate-400">快捷键: ←/→ 翻页 · S 保存标注 · G AI生成</span>
        <button :disabled="!adjacent?.prev_id" class="rounded border border-slate-200 p-1.5 disabled:opacity-40 dark:border-slate-700" @click="go(adjacent?.prev_id)">
          <ChevronLeft class="h-4 w-4" />
        </button>
        <span class="tabular-nums">{{ adjacent?.index ?? "—" }} / {{ adjacent?.total ?? "—" }}</span>
        <button :disabled="!adjacent?.next_id" class="rounded border border-slate-200 p-1.5 disabled:opacity-40 dark:border-slate-700" @click="go(adjacent?.next_id)">
          <ChevronRight class="h-4 w-4" />
        </button>
      </div>
    </div>

    <div class="grid gap-5 lg:grid-cols-12">
      <!-- Image Inspection Pane -->
      <div class="space-y-3 lg:col-span-6">
        <div class="flex items-center justify-between rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs dark:border-slate-800 dark:bg-slate-900">
          <span class="tabular-nums text-slate-500">{{ asset.width }}×{{ asset.height }} · {{ asset.quality }} ({{ asset.quality_note }})</span>
          <div class="flex items-center gap-1">
            <button type="button" class="rounded p-1 hover:bg-slate-100 dark:hover:bg-slate-800" @click="zoom = Math.max(0.5, zoom - 0.25)"><ZoomOut class="h-4 w-4" /></button>
            <span class="w-12 text-center tabular-nums">{{ Math.round(zoom * 100) }}%</span>
            <button type="button" class="rounded p-1 hover:bg-slate-100 dark:hover:bg-slate-800" @click="zoom = Math.min(3, zoom + 0.25)"><ZoomIn class="h-4 w-4" /></button>
          </div>
        </div>

        <div class="flex max-h-[70vh] min-h-96 items-center justify-center overflow-auto rounded-xl border border-slate-200 bg-slate-900/95 p-4 dark:border-slate-800">
          <img
            :src="`/api/v1/assets/${asset.id}/image`"
            :style="{ transform: `scale(${zoom})`, transformOrigin: 'center center' }"
            class="max-h-[65vh] rounded object-contain transition-transform"
          />
        </div>

        <div v-if="asset.image_issue" class="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900 dark:border-rose-800 dark:bg-rose-950/60 dark:text-rose-100">
          <strong>原图勘误提示：</strong>{{ asset.image_issue }}
        </div>

        <div class="space-y-1 rounded-lg border border-slate-200 p-3 text-xs dark:border-slate-800">
          <div class="font-medium">采集方式 · {{ captureLabels[asset.capture?.capture_method] || '历史记录' }}</div>
          <p v-if="asset.capture?.renderer">{{ asset.capture.renderer }} · {{ asset.capture.width }} × {{ asset.capture.height }}</p>
          <p v-if="asset.capture?.selector" class="break-all">定位 {{ asset.capture.selector }} · 序号 {{ asset.capture.index }}</p>
          <a v-if="asset.capture?.original_storage_key" class="text-sky-600 hover:underline" :href="'/api/v1/assets/' + asset.id + '/original'" download>下载 SVG 原件</a>
        </div>
        <SourceContextPanel :context="asset.source_context" :description="asset.raw_description" />
      </div>

      <!-- Form & Audit Pane -->
      <div class="space-y-4 lg:col-span-6">
        <div class="rounded-xl border border-slate-200 bg-white p-4 space-y-3 dark:border-slate-800 dark:bg-slate-900">
          <div class="flex items-center justify-between">
            <h2 class="text-sm font-semibold">知识点与分类标注</h2>
            <div class="flex gap-2">
              <button type="button" :disabled="busy" class="inline-flex items-center gap-1 rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-xs font-medium text-indigo-700 dark:border-indigo-800 dark:bg-indigo-950/60 dark:text-indigo-300" @click="triggerAi('pipeline')">
                <Sparkles class="h-3.5 w-3.5" /> AI 识别生成
              </button>
              <button type="button" :disabled="busy" class="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium dark:border-slate-700" @click="triggerAi('audit')">
                <ShieldCheck class="h-3.5 w-3.5" /> 模型审核
              </button>
            </div>
          </div>

          <div v-if="asset.ai_reason && ['unrelated', 'uncertain'].includes(asset.ai_stage_state)" class="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900 dark:border-amber-800 dark:bg-amber-950/50 dark:text-amber-100">
            <strong>{{ AI_STATE_META[asset.ai_stage_state]?.label || asset.ai_stage_state }}原因：</strong>{{ asset.ai_reason }}
          </div>

          <div v-if="asset.ai_error" class="rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-900 dark:border-red-800 dark:bg-red-950/50 dark:text-red-100">
            <strong>AI 处理异常：</strong>{{ asset.ai_error }}
          </div>

          <div v-if="asset.audit_issues?.length" class="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900 dark:border-rose-800 dark:bg-rose-950/50 dark:text-rose-100">
            <div class="font-semibold">模型审核阻断项：{{ asset.audit_summary }}</div>
            <ul class="mt-1 list-disc pl-4 space-y-0.5">
              <li v-for="(iss, idx) in asset.audit_issues" :key="idx">[{{ iss.category }}] {{ iss.detail }}</li>
            </ul>
          </div>

          <div v-if="asset.suggestion" class="flex items-center justify-between rounded-lg border border-sky-200 bg-sky-50 p-2.5 text-xs text-sky-900 dark:border-sky-800 dark:bg-sky-950/50 dark:text-sky-100">
            <span>AI 生成了新建议（未覆盖人工修改）</span>
            <button type="button" class="rounded bg-sky-600 px-2.5 py-1 text-white" @click="adoptSuggestion">一键采纳建议</button>
          </div>

          <div class="grid grid-cols-3 gap-2.5 text-xs">
            <div>
              <label class="mb-1 block font-medium text-slate-500">大类</label>
              <select v-model="form.discipline" class="w-full rounded-lg border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950">
                <option value="待分类">待分类</option>
                <option v-for="c in Object.keys(categories)" :key="c" :value="c">{{ c }}</option>
              </select>
            </div>
            <div>
              <label class="mb-1 block font-medium text-slate-500">学科</label>
              <select v-model="form.subfield" class="w-full rounded-lg border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950">
                <option value="待分类">待分类</option>
                <option v-for="s in subfieldOptions" :key="s" :value="s">{{ s }}</option>
              </select>
            </div>
            <div>
              <label class="mb-1 block font-medium text-slate-500">图像类型</label>
              <input v-model="form.image_type" class="w-full rounded-lg border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
            </div>
          </div>

          <div class="text-xs">
            <label class="mb-1 block font-medium text-slate-500">主知识点</label>
            <input v-model="form.knowledge_point" class="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-sm font-medium dark:border-slate-700 dark:bg-slate-950" />
          </div>

          <div class="text-xs">
            <label class="mb-1 block font-medium text-slate-500">图像依据与知识解析</label>
            <textarea v-model="form.description" rows="7" class="w-full rounded-lg border border-slate-200 p-2.5 text-sm leading-relaxed dark:border-slate-700 dark:bg-slate-950" />
          </div>

          <div class="flex justify-end">
            <button type="button" :disabled="busy" class="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium hover:bg-slate-50 dark:border-slate-700" @click="saveText">
              <Save class="h-3.5 w-3.5" /> 仅保存文本
            </button>
          </div>
        </div>

        <!-- Provenance & Quality Gate -->
        <div class="rounded-xl border border-slate-200 bg-white p-4 space-y-3 dark:border-slate-800 dark:bg-slate-900">
          <div class="flex items-center justify-between">
            <h3 class="text-sm font-semibold">来源溯源与质量确认</h3>
            <StatusBadge
              :label="asset.quality === 'pass' ? '质检通过' : asset.quality === 'reject' ? '已淘汰' : '待质检确认'"
              :tone="asset.quality === 'pass' ? 'emerald' : asset.quality === 'reject' ? 'red' : 'amber'"
            />
          </div>
          <div class="grid grid-cols-2 gap-2.5 text-xs">
            <input v-model="prov.source_name" placeholder="来源名称" class="rounded-lg border border-slate-200 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
            <input v-model="prov.source_url" placeholder="来源图片 URL" class="rounded-lg border border-slate-200 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
            <input v-model="prov.license" placeholder="许可协议 (可选)" class="rounded-lg border border-slate-200 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
            <input v-model="prov.attribution" placeholder="版权归属说明 (可选)" class="rounded-lg border border-slate-200 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
          </div>
          <label class="flex items-center gap-2 text-xs text-slate-600 dark:text-slate-300">
            <input v-model="prov.license_verified" type="checkbox" /> 已核实许可协议可合规用于数据集
          </label>
          <div class="flex flex-wrap justify-end gap-2 pt-1">
            <button
              type="button"
              :disabled="busy"
              class="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium hover:bg-slate-50 dark:border-slate-700"
              @click="saveMetadata()"
            >
              <Save class="h-3.5 w-3.5" /> 保存来源信息
            </button>
            <button
              v-if="qualityOnly || asset.quality !== 'reject'"
              type="button"
              :disabled="busy"
              class="inline-flex items-center gap-1 rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-500"
              @click="saveMetadata('reject')"
            >
              <X class="h-3.5 w-3.5" /> 标记不可用
            </button>
            <button
              v-if="qualityOnly || asset.quality !== 'pass'"
              type="button"
              :disabled="busy"
              class="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-emerald-500"
              @click="saveMetadata('pass')"
            >
              <Check class="h-3.5 w-3.5" /> 确认清晰可用
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
