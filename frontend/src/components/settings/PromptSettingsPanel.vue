<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { ChevronDown } from "lucide-vue-next";
import { toast } from "../../api";
import { resetPromptSettings, savePromptSettings, type PromptSettings, type PromptTemplate } from "../../api/settings";
import AppDialog from "../ui/AppDialog.vue";
import StatusBadge from "../ui/StatusBadge.vue";

const props = defineProps<{ settings: PromptSettings; active: boolean }>();
const settings = ref(props.settings);
const drafts = ref<Record<string, string>>({});
const busy = ref("");
const error = ref("");
const resetOpen = ref(false);
watch(() => props.active, (active) => { if (!active) resetOpen.value = false; });

const groups = computed(() => [
  { label: "视觉处理", items: settings.value.items.filter((item) => item.group === "vision") },
  { label: "Agent 流程", items: settings.value.items.filter((item) => item.group === "agent") },
]);
const changes = computed(() => settings.value.items.filter(isDirty));

function valueFor(item: PromptTemplate) {
  return drafts.value[item.key] ?? item.value;
}

function isDirty(item: PromptTemplate) {
  return valueFor(item) !== item.value;
}

function updateDraft(item: PromptTemplate, event: Event) {
  drafts.value[item.key] = (event.target as HTMLTextAreaElement).value;
}

async function save() {
  if (busy.value || !changes.value.length) return;
  error.value = "";
  const empty = changes.value.find((item) => !valueFor(item).trim());
  if (empty) {
    error.value = `「${empty.title}」不能为空`;
    return;
  }

  busy.value = "save";
  try {
    const changedPrompts = Object.fromEntries(changes.value.map((item) => [item.key, valueFor(item)]));
    settings.value = await savePromptSettings(changedPrompts);
    drafts.value = {};
    toast.success("提示词已保存");
  } catch (reason) {
    error.value = (reason as Error).message;
  } finally {
    busy.value = "";
  }
}

async function reset(key = "") {
  if (busy.value) return;
  busy.value = "reset";
  resetOpen.value = false;
  error.value = "";
  const otherDrafts = changes.value.filter((item) => item.key !== key);
  try {
    settings.value = await resetPromptSettings(key);
    drafts.value = key ? Object.fromEntries(otherDrafts.map((item) => [item.key, valueFor(item)])) : {};
    toast.success(key ? "提示词已恢复默认" : "全部提示词已恢复默认");
  } catch (reason) {
    error.value = (reason as Error).message;
  } finally {
    busy.value = "";
  }
}
</script>

<template>
  <div class="max-w-3xl space-y-4">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <p class="text-sm text-slate-600 dark:text-slate-400" aria-live="polite">
        {{ changes.length ? `${changes.length} 项未保存` : "展开模板进行编辑。" }}
      </p>
      <div class="flex flex-wrap gap-2">
        <button type="button" class="settings-button" :disabled="!!busy" @click="resetOpen = true">全部恢复默认</button>
        <button type="button" class="settings-button settings-primary" :disabled="!!busy || !changes.length" @click="save">
          {{ busy === "save" ? "保存中…" : "保存修改" }}
        </button>
      </div>
    </div>
    <p v-if="error" role="alert" class="rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800 dark:border-rose-900 dark:bg-rose-950/50 dark:text-rose-300">{{ error }}</p>

    <section v-for="group in groups" :key="group.label" class="settings-card overflow-hidden p-0">
      <h2 class="border-b border-slate-200 px-4 py-3.5 text-sm font-semibold sm:px-5 dark:border-slate-800">{{ group.label }}</h2>
      <div class="divide-y divide-slate-100 dark:divide-slate-800">
        <details v-for="item in group.items" :key="item.key" name="settings-prompt" class="group">
          <summary class="settings-focus grid cursor-pointer list-none grid-cols-[minmax(0,1fr)_auto] items-start gap-2 px-4 py-3.5 hover:bg-slate-50 focus-visible:outline-offset-[-2px] sm:px-5 dark:hover:bg-slate-800/60 [&::-webkit-details-marker]:hidden">
            <span class="min-w-0">
              <span class="block text-sm font-medium">{{ item.title }}</span>
              <span class="mt-1 block text-xs leading-5 text-slate-600 dark:text-slate-400">{{ item.description }}</span>
            </span>
            <span class="flex items-center gap-1.5">
              <StatusBadge
                :label="isDirty(item) ? '未保存' : item.is_custom ? '已自定义' : '默认'"
                :tone="isDirty(item) ? 'amber' : item.is_custom ? 'sky' : 'slate'"
              />
              <ChevronDown class="size-4 shrink-0 -rotate-90 text-slate-500 group-open:rotate-0" aria-hidden="true" />
            </span>
          </summary>
          <div class="space-y-2 px-4 pb-4 sm:px-5">
            <textarea
              :aria-label="item.title"
              :value="valueFor(item)"
              :maxlength="settings.max_length"
              :disabled="!!busy"
              rows="10"
              class="settings-control min-h-40 resize-y font-mono leading-6"
              @input="updateDraft(item, $event)"
            />
            <button
              v-if="item.is_custom || isDirty(item)"
              type="button"
              class="settings-button"
              :aria-label="`恢复默认：${item.title}`"
              :disabled="!!busy"
              @click="reset(item.key)"
            >恢复默认</button>
          </div>
        </details>
      </div>
    </section>

    <AppDialog v-model:open="resetOpen" title="全部恢复默认？" description="这会清除所有已保存的自定义提示词和当前草稿。">
      <p class="text-sm text-slate-600 dark:text-slate-300">这会清除所有已保存的自定义提示词和当前草稿。</p>
      <div class="mt-5 flex flex-wrap justify-end gap-2">
        <button type="button" class="settings-button" @click="resetOpen = false">取消</button>
        <button type="button" class="settings-button settings-primary" @click="reset()">确认恢复全部</button>
      </div>
    </AppDialog>
  </div>
</template>
