<script setup lang="ts">
import { computed, ref } from "vue";
import { ChevronDown } from "lucide-vue-next";
import { toast } from "../../api";
import { saveCollectorSettings, type CollectorSettings } from "../../api/settings";

const props = defineProps<{ settings: CollectorSettings }>();
const saved = ref(props.settings);
const draft = ref({ ...props.settings });
const saving = ref(false);
const error = ref("");
const dirty = computed(() => JSON.stringify(saved.value) !== JSON.stringify(draft.value));

const verificationFields = [
  { key: "prepare_timeout_minutes", label: "任务时限（分钟）", min: 2, max: 90 },
  { key: "prepare_max_repairs", label: "最多自动修正次数", min: 0, max: 4 },
  { key: "verify_scope_target", label: "每批验收栏目目标数", min: 1, max: 12 },
  { key: "verify_scope_limit", label: "每批验收栏目上限", min: 1, max: 24 },
] as const;

const budgetFields = [
  { key: "prepare_model_timeout_seconds", label: "模型单次请求超时（秒）", min: 30, max: 600 },
  { key: "prepare_probe_limit", label: "探测总次数", min: 4, max: 120 },
  { key: "prepare_mapping_probe_limit", label: "抽样盘点上限（获得样本后提前结束）", min: 2, max: 80 },
  { key: "prepare_author_probe_limit", label: "编写探测上限", min: 2, max: 60 },
  { key: "prepare_turn_limit", label: "模型交互总轮数", min: 4, max: 120 },
  { key: "prepare_turns_per_loop", label: "单轮推理上限", min: 4, max: 120 },
  { key: "prepare_trial_limit", label: "编写试跑总次数", min: 1, max: 12 },
] as const;

function showInvalidBudget(event: Event) {
  (event.currentTarget as HTMLDetailsElement).open = true;
}

async function save() {
  if (saving.value || !dirty.value) return;
  saving.value = true;
  error.value = "";
  try {
    saved.value = await saveCollectorSettings(draft.value);
    draft.value = { ...saved.value };
    toast.success("采集策略已保存");
  } catch (reason) {
    error.value = (reason as Error).message;
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <form class="max-w-3xl" @submit.prevent="save">
    <fieldset :disabled="saving" class="min-w-0 space-y-4">
      <section class="settings-card space-y-4" aria-labelledby="collector-download-heading">
        <h2 id="collector-download-heading" class="font-semibold">下载与分辨率</h2>
        <div class="grid gap-4 @lg:grid-cols-2">
          <div class="settings-field">
            <label for="collector-resolution-mode">最低分辨率门槛</label>
            <select id="collector-resolution-mode" v-model="draft.resolution_mode" class="settings-control" :aria-describedby="draft.resolution_mode === 'any' ? 'collector-resolution-help' : undefined">
              <option value="any">不限</option>
              <option value="720p">720p（1280 × 720）</option>
              <option value="1080p">1080p（1920 × 1080）</option>
              <option value="custom">自定义长短边</option>
            </select>
            <span v-if="draft.resolution_mode === 'any'" id="collector-resolution-help" class="text-xs font-normal text-slate-600 dark:text-slate-400">低于 320 px 的图像进入质量门禁。</span>
          </div>
          <label class="settings-field">
            <span>单图最大下载（MiB）</span>
            <input v-model.number="draft.max_image_mib" type="number" min="1" max="100" required class="settings-control" />
          </label>
          <template v-if="draft.resolution_mode === 'custom'">
            <label class="settings-field">
              <span>长边（px）</span>
              <input v-model.number="draft.custom_long_edge" type="number" min="1" max="16384" required class="settings-control" />
            </label>
            <label class="settings-field">
              <span>短边（px）</span>
              <input v-model.number="draft.custom_short_edge" type="number" min="1" max="16384" required class="settings-control" />
            </label>
          </template>
          <label class="settings-field">
            <span>单次采集默认扫描上限（页）</span>
            <input v-model.number="draft.max_pages_per_run" type="number" min="5" max="2000" required class="settings-control" />
          </label>
        </div>
      </section>

      <section class="settings-card space-y-4" aria-labelledby="collector-verification-heading">
        <div>
          <h2 id="collector-verification-heading" class="font-semibold">探测与验收</h2>
          <p class="mt-1 text-sm leading-6 text-slate-600 dark:text-slate-400">同一任务的探测、试跑与自动修正共用时限和预算。</p>
        </div>
        <div class="grid gap-4 @lg:grid-cols-2">
          <label v-for="field in verificationFields" :key="field.key" class="settings-field">
            <span>{{ field.label }}</span>
            <input v-model.number="draft[field.key]" type="number" :min="field.min" :max="field.max" required class="settings-control" />
          </label>
        </div>

        <details class="group border-t border-slate-200 pt-3 dark:border-slate-800" @invalid.capture="showInvalidBudget">
          <summary class="settings-focus flex cursor-pointer list-none items-center gap-2 rounded py-1.5 text-sm font-medium [&::-webkit-details-marker]:hidden">
            <ChevronDown class="size-4 shrink-0 -rotate-90 text-slate-500 group-open:rotate-0" aria-hidden="true" />
            高级预算
          </summary>
          <div class="mt-3 grid gap-4 @lg:grid-cols-2">
            <label v-for="field in budgetFields" :key="field.key" class="settings-field">
              <span>{{ field.label }}</span>
              <input v-model.number="draft[field.key]" type="number" :min="field.min" :max="field.max" required class="settings-control" />
            </label>
          </div>
        </details>
      </section>

      <div class="flex flex-wrap items-center justify-end gap-3">
        <p v-if="error" role="alert" class="mr-auto text-sm text-rose-700 dark:text-rose-400">{{ error }}</p>
        <p v-if="dirty && !saving" class="text-xs text-slate-600 dark:text-slate-400">有未保存的更改</p>
        <button type="submit" class="settings-button settings-primary" :disabled="!dirty">
          {{ saving ? "保存中…" : "保存采集策略" }}
        </button>
      </div>
    </fieldset>
  </form>
</template>
