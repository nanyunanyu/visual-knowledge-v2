<script setup lang="ts">
import { onMounted, ref } from "vue";
import { api, toast, type Data } from "../api";
import StatusBadge from "../components/ui/StatusBadge.vue";

const state = ref<Data | null>(null);
const collectorForm = ref({ policy: "open", allow_private_hosts: false, max_image_mib: 20, resolution_mode: "any", custom_long_edge: 1280, custom_short_edge: 720, max_pages_per_run: 120, prepare_timeout_minutes: 20, prepare_probe_limit: 48, prepare_mapping_probe_limit: 32, prepare_author_probe_limit: 24, prepare_turn_limit: 48, prepare_turns_per_loop: 22, prepare_trial_limit: 4, prepare_max_repairs: 1, verify_scope_target: 6, verify_scope_limit: 12 });
const promptDrafts = ref<Record<string, string>>({});

async function load() {
  try {
    const res = await api<Data>("/settings");
    state.value = res;
    Object.assign(collectorForm.value, res.collector);
    const map: Record<string, string> = {};
    for (const p of res.prompts?.items || []) map[p.key] = p.value;
    promptDrafts.value = map;
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function saveCollector() {
  try {
    await api("/settings/collector", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(collectorForm.value),
    });
    toast.success("采集阈值策略已保存");
    await load();
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function savePrompts() {
  try {
    await api("/settings/prompts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompts: promptDrafts.value }),
    });
    toast.success("提示词配置已保存");
    await load();
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function resetPrompt(key = "") {
  try {
    await api("/settings/prompts/reset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key }),
    });
    toast.info("已恢复默认提示词");
    await load();
  } catch (e) {
    toast.error((e as Error).message);
  }
}

onMounted(() => void load());
</script>

<template>
  <div v-if="state" class="space-y-6">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 class="text-xl font-bold tracking-tight">系统设置</h1>
      </div>
      <div class="flex items-center gap-2 text-xs">
        <StatusBadge :label="state.sandbox?.available ? '沙盒在线' : '沙盒不可用'" :tone="state.sandbox?.available ? 'emerald' : 'red'" />
        <RouterLink to="/models" class="rounded-lg border border-slate-200 bg-white px-2.5 py-1 font-medium hover:border-sky-500 dark:border-slate-700 dark:bg-slate-900">模型管理 →</RouterLink>
      </div>
    </div>

    <!-- Collector Strategy -->
    <section class="rounded-xl border border-slate-200 bg-white p-4 space-y-3 text-xs dark:border-slate-800 dark:bg-slate-900">
      <div class="flex items-center justify-between">
        <h2 class="text-sm font-semibold">全局采集阈值策略</h2>
        <button type="button" class="rounded bg-slate-900 px-3 py-1 text-white dark:bg-sky-500 cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 hover:bg-slate-700 dark:hover:bg-sky-400" @click="saveCollector">保存策略</button>
      </div>
      <div class="grid gap-3 md:grid-cols-4">
        <div>
          <label class="mb-1 block text-slate-500">最低分辨率门槛</label>
          <select v-model="collectorForm.resolution_mode" class="w-full rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950">
            <option value="any">不限（低于 320px 进质量门禁）</option>
            <option value="720p">720p (1280×720)</option>
            <option value="1080p">1080p (1920×1080)</option>
            <option value="custom">自定义长短边</option>
          </select>
        </div>
        <div>
          <label class="mb-1 block text-slate-500">单图最大下载 (MiB)</label>
          <input v-model.number="collectorForm.max_image_mib" type="number" min="1" max="100" class="w-full rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        </div>
        <div>
          <label class="mb-1 block text-slate-500">单次 Run 默认扫描上限（页）</label>
          <input v-model.number="collectorForm.max_pages_per_run" type="number" min="5" max="2000" class="w-full rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        </div>
        <div v-if="collectorForm.resolution_mode === 'custom'" class="grid grid-cols-2 gap-2">
          <div>
            <label class="mb-1 block text-slate-500">长边</label>
            <input v-model.number="collectorForm.custom_long_edge" type="number" class="w-full rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
          </div>
          <div>
            <label class="mb-1 block text-slate-500">短边</label>
            <input v-model.number="collectorForm.custom_short_edge" type="number" class="w-full rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
          </div>
        </div>
      </div>
    </section>

    <section class="space-y-3 rounded-xl border border-slate-200 bg-white p-4 text-xs dark:border-slate-800 dark:bg-slate-900">
      <div class="flex items-center justify-between"><h2 class="text-sm font-semibold">采集器探测与验收</h2><button type="button" class="rounded bg-slate-900 px-3 py-1 text-white dark:bg-sky-500" @click="saveCollector">保存全局参数</button></div>
      <p class="text-slate-500">完整任务共享时限和预算；自动修正不会重置额度。新版本统一验收，已有活动版本继续运行。</p>
      <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <label v-for="field in ([['prepare_timeout_minutes', '任务时限（分钟）', 2, 90], ['prepare_max_repairs', '最多自动修正次数', 0, 3], ['verify_scope_target', '验收栏目目标数', 1, 12], ['verify_scope_limit', '验收栏目上限', 1, 24]] as const)" :key="field[0]" class="space-y-1"><span>{{ field[1] }}</span><input v-model.number="collectorForm[field[0]]" type="number" :min="field[2]" :max="field[3]" class="w-full rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" /></label>
      </div>
      <details><summary class="cursor-pointer text-slate-500">高级预算</summary><div class="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-3"><label v-for="field in ([['prepare_probe_limit', '探测总次数', 4, 120], ['prepare_mapping_probe_limit', '盘点探测上限', 2, 80], ['prepare_author_probe_limit', '编写探测上限', 2, 60], ['prepare_turn_limit', '模型交互总轮数', 4, 120], ['prepare_turns_per_loop', '单轮推理上限', 4, 120], ['prepare_trial_limit', '编写试跑总次数', 1, 12]] as const)" :key="field[0]" class="space-y-1"><span>{{ field[1] }}</span><input v-model.number="collectorForm[field[0]]" type="number" :min="field[2]" :max="field[3]" class="w-full rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" /></label></div></details>
    </section>

    <!-- Prompts Editor -->
    <section class="rounded-xl border border-slate-200 bg-white p-4 space-y-3 text-xs dark:border-slate-800 dark:bg-slate-900">
      <div class="flex items-center justify-between">
        <h2 class="text-sm font-semibold">全流程提示词模板配置</h2>
        <div class="flex gap-2">
          <button type="button" class="rounded border border-slate-200 px-3 py-1 dark:border-slate-700 cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 hover:border-slate-300 hover:bg-slate-50 dark:hover:border-slate-600 dark:hover:bg-slate-800" @click="resetPrompt('')">全部重置默认</button>
          <button type="button" class="rounded bg-slate-900 px-3 py-1 text-white dark:bg-sky-500 cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 hover:bg-slate-700 dark:hover:bg-sky-400" @click="savePrompts">保存全部提示词</button>
        </div>
      </div>
      <div class="grid gap-4 md:grid-cols-2">
        <div v-for="item in state.prompts?.items || []" :key="item.key" class="space-y-1.5 rounded-lg border border-slate-100 p-3 dark:border-slate-800">
          <div class="flex items-center justify-between">
            <span class="font-semibold">{{ item.title }}</span>
            <button v-if="item.is_custom" type="button" class="text-sky-600 underline cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 hover:text-sky-800 dark:text-sky-400 dark:hover:text-sky-300" @click="resetPrompt(item.key)">恢复默认</button>
          </div>
          <p class="text-[11px] text-slate-400">{{ item.description }}</p>
          <textarea v-model="promptDrafts[item.key]" rows="5" class="w-full rounded border border-slate-200 p-2 font-mono text-[11px] dark:border-slate-700 dark:bg-slate-950" />
        </div>
      </div>
    </section>
  </div>
</template>
