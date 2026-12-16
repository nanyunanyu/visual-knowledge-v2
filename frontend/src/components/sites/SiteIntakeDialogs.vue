<script setup lang="ts">
import { computed, ref } from "vue";
import { Upload } from "lucide-vue-next";
import { toast } from "../../api";
import { createSite, importSiteFiles, importSiteUrls } from "../../api/sites";
import AppDialog from "../ui/AppDialog.vue";

const props = defineProps<{ mode: "create" | "import" | null }>();
const emit = defineEmits<{ close: []; saved: []; filesQueued: [] }>();
const busy = ref(false);
const fileInput = ref<HTMLInputElement>();
const text = ref("");
const blankForm = () => ({ name: "", entryUrl: "", disciplines: "", estimate: 0, autoProcess: false });
const form = ref(blankForm());
const canCreate = computed(() => Boolean(form.value.name.trim() && form.value.entryUrl.trim()));

function close(open: boolean) {
  if (!open && !busy.value) emit("close");
}

async function submitSite() {
  if (busy.value || !canCreate.value) return;
  busy.value = true;
  try {
    const { name, entryUrl, disciplines, estimate, autoProcess } = form.value;
    const created = await createSite({
      name: name.trim(),
      entry_url: entryUrl.trim(),
      disciplines: disciplines.split(/[,，、]/).map((item) => item.trim()).filter(Boolean),
      estimated_total: Number(estimate) || 0,
      auto_process_ai: autoProcess,
    });
    form.value = blankForm();
    emit("close");
    emit("saved");
    toast.success(`站点「${created.name}」已添加`);
  } catch (error) {
    toast.error((error as Error).message);
  } finally {
    busy.value = false;
  }
}

async function submitUrls() {
  if (busy.value || !text.value.trim()) return;
  busy.value = true;
  try {
    await importSiteUrls(text.value);
    text.value = "";
    emit("close");
    emit("saved");
    toast.success("已提交批量网址导入，可在「探索与导入」查看进度");
  } catch (error) {
    toast.error((error as Error).message);
  } finally {
    busy.value = false;
  }
}

async function uploadFiles(event: Event) {
  const input = event.target as HTMLInputElement;
  if (busy.value || !input.files?.length) return;
  busy.value = true;
  try {
    const result = await importSiteFiles(input.files);
    toast.success(`已排队 ${result.items.length} 个来源文件${result.rejected.length ? `，拒绝 ${result.rejected.length} 个` : ""}`);
    emit("close");
    emit("filesQueued");
  } catch (error) {
    toast.error((error as Error).message);
  } finally {
    input.value = "";
    busy.value = false;
  }
}
</script>

<template>
  <AppDialog :open="props.mode === 'create'" title="新建站点" @update:open="close">
    <form class="space-y-3 text-sm" @submit.prevent="submitSite">
      <label class="block space-y-1">
        <span class="text-xs font-medium">站点名称 *</span>
        <input v-model="form.name" required class="site-field" />
      </label>
      <label class="block space-y-1">
        <span class="text-xs font-medium">入口 URL *</span>
        <input v-model="form.entryUrl" required placeholder="https://..." class="site-field" />
      </label>
      <div class="grid gap-3 sm:grid-cols-2">
        <label class="block space-y-1">
          <span class="text-xs font-medium">目标学科（逗号分隔）</span>
          <input v-model="form.disciplines" placeholder="生物学，基础医学" class="site-field" />
        </label>
        <label class="block space-y-1">
          <span class="text-xs font-medium">预估图片总量（0 为未知）</span>
          <input v-model.number="form.estimate" type="number" min="0" class="site-field" />
        </label>
      </div>
      <label class="flex items-center gap-2 text-xs">
        <input v-model="form.autoProcess" type="checkbox" /> 入库后自动执行 AI 识图与审核
      </label>
      <div class="flex justify-end gap-2 pt-2">
        <button type="button" class="site-secondary" :disabled="busy" @click="close(false)">取消</button>
        <button type="submit" class="site-primary" :disabled="busy || !canCreate">保存站点</button>
      </div>
    </form>
  </AppDialog>

  <AppDialog :open="props.mode === 'import'" title="导入站点" @update:open="close">
    <form class="space-y-4" @submit.prevent="submitUrls">
      <div class="flex flex-wrap items-center gap-2">
        <input ref="fileInput" type="file" accept=".xlsx,.csv,.md,.txt" multiple hidden @change="uploadFiles" />
        <button type="button" class="site-secondary inline-flex items-center gap-1.5" :disabled="busy" @click="fileInput?.click()">
          <Upload class="h-4 w-4" /> 上传来源文件
        </button>
        <span class="text-xs text-slate-500 dark:text-slate-400">XLSX、CSV、Markdown 或 TXT，可多选</span>
      </div>
      <label class="block space-y-1">
        <span class="text-sm font-medium">批量粘贴网址</span>
        <span class="block text-xs text-slate-500 dark:text-slate-400">每行一个公开 HTTP(S) 网址，最多 500 条。系统会自动查重。</span>
        <textarea v-model="text" rows="7" placeholder="https://example.org/gallery/..." class="site-field font-mono text-xs" />
      </label>
      <div class="flex justify-end gap-2">
        <button type="button" class="site-secondary" :disabled="busy" @click="close(false)">取消</button>
        <button type="submit" class="site-primary" :disabled="busy || !text.trim()">导入网址</button>
      </div>
    </form>
  </AppDialog>
</template>

<style scoped>
@reference "../../style.css";
.site-field {
  @apply block w-full min-w-0 rounded-lg border border-slate-300 bg-white px-3 py-1.5 dark:border-slate-700 dark:bg-slate-950;
}
.site-secondary {
  @apply rounded-lg border border-slate-300 px-3 py-1.5 text-sm disabled:opacity-50 dark:border-slate-700;
}
.site-primary {
  @apply rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50 dark:bg-sky-500 dark:text-slate-950;
}
</style>
