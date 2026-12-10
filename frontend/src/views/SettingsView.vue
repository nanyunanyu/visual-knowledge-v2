<script setup lang="ts">
import { onMounted, ref } from "vue";
import { api, toast, type Data } from "../api";
import StatusBadge from "../components/ui/StatusBadge.vue";

const state = ref<Data | null>(null);
const agentForm = ref({ base_url: "", api_key: "", clear_api_key: false, main_agent_model: "", sub_agent_model: "", reasoning_effort: "high" });
const visionForm = ref({ base_url: "", api_key: "", clear_api_key: false, model: "", reasoning_effort: "high" });
const auditForm = ref({ base_url: "", api_key: "", clear_api_key: false, model: "", reasoning_effort: "" });
const collectorForm = ref({ policy: "open", allow_private_hosts: false, max_image_mib: 20, resolution_mode: "any", custom_long_edge: 1280, custom_short_edge: 720, max_pages_per_run: 120 });
const promptDrafts = ref<Record<string, string>>({});
const modelsList = ref<Record<string, string[]>>({ agent: [], vision: [], audit: [] });
const billingForm = ref<Data>({ currency: "USD", daily_budget: null, monthly_budget: null, rates: [] });

async function load() {
  try {
    const res = await api<Data>("/settings");
    state.value = res;
    Object.assign(agentForm.value, res.agent, { api_key: "", clear_api_key: false });
    Object.assign(visionForm.value, res.vision, { api_key: "", clear_api_key: false });
    Object.assign(auditForm.value, res.audit, { api_key: "", clear_api_key: false });
    Object.assign(collectorForm.value, res.collector);
    Object.assign(billingForm.value, res.billing || { currency: "USD", daily_budget: null, monthly_budget: null, rates: [] });
    const map: Record<string, string> = {};
    for (const p of res.prompts?.items || []) map[p.key] = p.value;
    promptDrafts.value = map;
  } catch (e) {
    toast.error((e as Error).message);
  }
}

function addRate() {
  billingForm.value.rates.push({ provider: "", model: "", input_price_per_million: 0, output_price_per_million: 0, currency: billingForm.value.currency || "USD" });
}

function removeRate(index: number) {
  billingForm.value.rates.splice(index, 1);
}

async function saveBilling() {
  try {
    const payload = {
      ...billingForm.value,
      daily_budget: billingForm.value.daily_budget === "" ? null : billingForm.value.daily_budget,
      monthly_budget: billingForm.value.monthly_budget === "" ? null : billingForm.value.monthly_budget,
      rates: billingForm.value.rates.map((rate: Data) => ({ ...rate, currency: billingForm.value.currency })),
    };
    await api("/settings/billing", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    toast.success("费用与预算配置已保存");
    await load();
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function saveProfile(kind: "agent" | "vision" | "audit") {
  const payload = kind === "agent" ? agentForm.value : kind === "vision" ? visionForm.value : auditForm.value;
  try {
    await api(`/settings/${kind}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    toast.success(`${kind} 模型配置已保存`);
    await load();
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function fetchModels(kind: "agent" | "vision" | "audit") {
  const f = kind === "agent" ? agentForm.value : kind === "vision" ? visionForm.value : auditForm.value;
  try {
    const res = await api<{ models: { id: string }[] }>(`/settings/${kind}/models`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ base_url: f.base_url, api_key: f.api_key }),
    });
    modelsList.value[kind] = res.models.map((m) => m.id);
    toast.success(`获取到 ${res.models.length} 个模型`);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function testConn(kind: "agent" | "vision" | "audit") {
  const f = kind === "agent" ? agentForm.value : kind === "vision" ? visionForm.value : auditForm.value;
  const model = kind === "agent" ? agentForm.value.main_agent_model : (f as any).model;
  try {
    const res = await api<{ message: string }>(`/settings/${kind}/test`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ base_url: f.base_url, api_key: f.api_key, model, reasoning_effort: f.reasoning_effort }),
    });
    toast.success(res.message);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function checkSearch() {
  try {
    const res = await api<{ sources: number }>("/discovery/search-check", { method: "POST" });
    toast.success(`网页搜索验证通过（返回 ${res.sources} 条出处）`);
    await load();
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
        <h1 class="text-xl font-bold tracking-tight">系统与模型设置</h1>
        <p class="mt-0.5 text-sm text-slate-500">模型 API 密钥采用本地 Fernet 加密存储，支持独立配置 Agent / 视觉 / 审核模型</p>
      </div>
      <div class="flex items-center gap-2 text-xs">
        <StatusBadge :label="state.sandbox?.available ? '沙盒在线' : '沙盒不可用'" :tone="state.sandbox?.available ? 'emerald' : 'red'" />
        <StatusBadge :label="state.discovery?.search_verified ? '网页搜索已验证' : '网页搜索未验证'" :tone="state.discovery?.search_verified ? 'emerald' : 'amber'" />
        <button type="button" class="rounded-lg border border-slate-200 bg-white px-2.5 py-1 font-medium dark:border-slate-700 dark:bg-slate-900 cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 hover:border-slate-300 hover:bg-slate-50 dark:hover:border-slate-600 dark:hover:bg-slate-800" @click="checkSearch">
          测试网页搜索
        </button>
      </div>
    </div>

    <!-- Models Grid -->
    <div class="grid gap-4 lg:grid-cols-3">
      <section class="rounded-xl border border-slate-200 bg-white p-4 space-y-3 text-xs dark:border-slate-800 dark:bg-slate-900">
        <div class="flex items-center justify-between">
          <h2 class="text-sm font-semibold">Agent 模型（盘点 / 写脚本 / 探索）</h2>
          <StatusBadge :label="state.agent?.configured ? '已配置' : '未完成'" :tone="state.agent?.configured ? 'emerald' : 'slate'" />
        </div>
        <input v-model="agentForm.base_url" placeholder="Base URL" class="w-full rounded border border-slate-200 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        <input v-model="agentForm.api_key" type="password" :placeholder="state.agent?.api_key_configured ? '已保存密钥（留空保持不变）' : 'API Key'" class="w-full rounded border border-slate-200 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        <input v-model="agentForm.main_agent_model" list="agent-models" placeholder="主 Agent 模型 ID" class="w-full rounded border border-slate-200 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        <input v-model="agentForm.sub_agent_model" list="agent-models" placeholder="子 Agent 模型 ID" class="w-full rounded border border-slate-200 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        <datalist id="agent-models"><option v-for="m in modelsList.agent" :key="m" :value="m" /></datalist>
        <div class="flex gap-2">
          <button type="button" class="rounded border border-slate-200 px-2 py-1 dark:border-slate-700 cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 hover:border-slate-300 hover:bg-slate-50 dark:hover:border-slate-600 dark:hover:bg-slate-800" @click="fetchModels('agent')">拉取模型</button>
          <button type="button" class="rounded border border-slate-200 px-2 py-1 dark:border-slate-700 cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 hover:border-slate-300 hover:bg-slate-50 dark:hover:border-slate-600 dark:hover:bg-slate-800" @click="testConn('agent')">测试</button>
          <button type="button" class="ml-auto rounded bg-slate-900 px-3 py-1 text-white dark:bg-sky-500 cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 hover:bg-slate-700 dark:hover:bg-sky-400" @click="saveProfile('agent')">保存</button>
        </div>
      </section>

      <section class="rounded-xl border border-slate-200 bg-white p-4 space-y-3 text-xs dark:border-slate-800 dark:bg-slate-900">
        <div class="flex items-center justify-between">
          <h2 class="text-sm font-semibold">视觉模型（初筛与知识点生成）</h2>
          <StatusBadge :label="state.vision?.configured ? '已配置' : '未完成'" :tone="state.vision?.configured ? 'emerald' : 'slate'" />
        </div>
        <input v-model="visionForm.base_url" placeholder="Base URL" class="w-full rounded border border-slate-200 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        <input v-model="visionForm.api_key" type="password" :placeholder="state.vision?.api_key_configured ? '已保存密钥' : 'API Key'" class="w-full rounded border border-slate-200 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        <input v-model="visionForm.model" list="vision-models" placeholder="视觉模型 ID" class="w-full rounded border border-slate-200 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        <datalist id="vision-models"><option v-for="m in modelsList.vision" :key="m" :value="m" /></datalist>
        <div class="flex gap-2">
          <button type="button" class="rounded border border-slate-200 px-2 py-1 dark:border-slate-700 cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 hover:border-slate-300 hover:bg-slate-50 dark:hover:border-slate-600 dark:hover:bg-slate-800" @click="fetchModels('vision')">拉取模型</button>
          <button type="button" class="rounded border border-slate-200 px-2 py-1 dark:border-slate-700 cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 hover:border-slate-300 hover:bg-slate-50 dark:hover:border-slate-600 dark:hover:bg-slate-800" @click="testConn('vision')">测试</button>
          <button type="button" class="ml-auto rounded bg-slate-900 px-3 py-1 text-white dark:bg-sky-500 cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 hover:bg-slate-700 dark:hover:bg-sky-400" @click="saveProfile('vision')">保存</button>
        </div>
      </section>

      <section class="rounded-xl border border-slate-200 bg-white p-4 space-y-3 text-xs dark:border-slate-800 dark:bg-slate-900">
        <div class="flex items-center justify-between">
          <h2 class="text-sm font-semibold">审核模型（可留空回退视觉模型）</h2>
          <StatusBadge :label="state.audit?.configured ? '可用' : '未完成'" :tone="state.audit?.configured ? 'emerald' : 'slate'" />
        </div>
        <input v-model="auditForm.base_url" placeholder="Base URL（留空复用视觉模型）" class="w-full rounded border border-slate-200 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        <input v-model="auditForm.api_key" type="password" :placeholder="state.audit?.api_key_configured ? '已保存密钥' : 'API Key（可选）'" class="w-full rounded border border-slate-200 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        <input v-model="auditForm.model" list="audit-models" placeholder="审核模型 ID（可选）" class="w-full rounded border border-slate-200 px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        <datalist id="audit-models"><option v-for="m in modelsList.audit" :key="m" :value="m" /></datalist>
        <div class="flex gap-2">
          <button type="button" class="rounded border border-slate-200 px-2 py-1 dark:border-slate-700 cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 hover:border-slate-300 hover:bg-slate-50 dark:hover:border-slate-600 dark:hover:bg-slate-800" @click="fetchModels('audit')">拉取模型</button>
          <button type="button" class="rounded border border-slate-200 px-2 py-1 dark:border-slate-700 cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 hover:border-slate-300 hover:bg-slate-50 dark:hover:border-slate-600 dark:hover:bg-slate-800" @click="testConn('audit')">测试</button>
          <button type="button" class="ml-auto rounded bg-slate-900 px-3 py-1 text-white dark:bg-sky-500 cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 hover:bg-slate-700 dark:hover:bg-sky-400" @click="saveProfile('audit')">保存</button>
        </div>
      </section>
    </div>

    <section class="rounded-xl border border-slate-200 bg-white p-4 space-y-3 text-xs dark:border-slate-800 dark:bg-slate-900">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 class="text-sm font-semibold">Token 费率与预算预警</h2>
          <p class="mt-1 text-slate-500">费率按服务商 API 地址和模型 ID 匹配；费用按每百万输入／输出 token 计算。</p>
        </div>
        <button type="button" class="rounded bg-slate-900 px-3 py-1 text-white dark:bg-sky-500" @click="saveBilling">保存配置</button>
      </div>
      <div class="grid gap-3 md:grid-cols-3">
        <div>
          <label class="mb-1 block text-slate-500">币种</label>
          <input v-model="billingForm.currency" maxlength="3" class="w-full rounded border border-slate-200 px-2 py-1.5 uppercase dark:border-slate-700 dark:bg-slate-950" placeholder="USD" />
        </div>
        <div>
          <label class="mb-1 block text-slate-500">每日预算（留空关闭）</label>
          <input v-model.number="billingForm.daily_budget" type="number" min="0" step="0.01" class="w-full rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        </div>
        <div>
          <label class="mb-1 block text-slate-500">每月预算（留空关闭）</label>
          <input v-model.number="billingForm.monthly_budget" type="number" min="0" step="0.01" class="w-full rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        </div>
      </div>
      <div class="flex items-center justify-between">
        <h3 class="font-semibold">模型单价</h3>
        <button type="button" class="rounded border border-slate-200 px-2 py-1 dark:border-slate-700" @click="addRate">添加模型</button>
      </div>
      <div v-if="!billingForm.rates.length" class="rounded border border-dashed border-slate-200 p-3 text-center text-slate-400 dark:border-slate-700">尚未配置费率，模型请求仍会记录 token 用量。</div>
      <div v-for="(rate, index) in billingForm.rates" :key="index" class="grid gap-2 rounded-lg border border-slate-100 p-3 md:grid-cols-12 dark:border-slate-800">
        <input v-model="rate.provider" class="md:col-span-4 rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" placeholder="服务商 API 地址，如 https://api.example.com/v1" />
        <input v-model="rate.model" class="md:col-span-2 rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" placeholder="模型 ID" />
        <input v-model.number="rate.input_price_per_million" type="number" min="0" step="0.000001" class="md:col-span-2 rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" placeholder="输入价 / 百万 token" />
        <input v-model.number="rate.output_price_per_million" type="number" min="0" step="0.000001" class="md:col-span-2 rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" placeholder="输出价 / 百万 token" />
        <button type="button" class="md:col-span-2 rounded border border-rose-200 px-2 py-1.5 text-rose-600 dark:border-rose-900" @click="removeRate(index)">删除</button>
      </div>
      <p class="text-[11px] text-slate-400">费用预警在预算达到 80% 和 100% 时触发。生产异常规则：单站自上次成功入库后消耗 50 万 token 仍无新增，或监控期间 3 小时未成功入库。历史调用保留当时费率；缺少用量或费率时显示为未知／待定价。</p>
    </section>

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
