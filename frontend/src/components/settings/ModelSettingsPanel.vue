<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { api, fmtDate, toast } from "../../api";
import {
  checkTaskModel, fetchConnectionCatalog, loadModelSettings, removeConnection, roles, saveConnection,
  saveConnectionModels, saveTaskBinding, type Effort, type ModelDetails, type ModelRole, type ModelSettings,
  type ProviderConnection,
} from "../../api/modelSettings";
import AppDialog from "../ui/AppDialog.vue";
import StatusBadge from "../ui/StatusBadge.vue";
import ModelRateEditor from "./ModelRateEditor.vue";
import ModelModalitiesField from "./ModelModalitiesField.vue";

const props = defineProps<{ section: "providers" | "tasks" | null }>();
const roleLabels: Record<ModelRole, string> = { main: "主 Agent", sub: "子 Agent", vision: "视觉", audit: "审核" };
const efforts: Effort[] = ["minimal", "low", "medium", "high", "xhigh"];
const state = ref<ModelSettings | null>(null);
const busy = ref("");
const loadError = ref("");
const selectedProviderId = ref("");
const provider = computed(() => state.value?.providers.find((item) => item.id === selectedProviderId.value));
const providerDraft = ref({ name: "", base_url: "", api_key: "", clear_api_key: false });
const newProvider = ref(false);
const providerQuery = ref("");
const modelsQuery = ref("");
const searchVerified = ref(false);
const filteredProviders = computed(() => {
  const query = providerQuery.value.trim().toLowerCase();
  return state.value?.providers.filter((item) => `${item.name} ${item.base_url}`.toLowerCase().includes(query)) ?? [];
});
const filteredModels = computed(() => {
  const query = modelsQuery.value.trim().toLowerCase();
  return provider.value?.models.filter((item) => `${item.name} ${item.upstream_id}`.toLowerCase().includes(query)) ?? [];
});

const catalogOpen = ref(false);
const catalog = ref<ModelDetails[]>([]);
const catalogRevision = ref(0);
const catalogQuery = ref("");
const checkedNewModels = ref<string[]>([]);
const installedModels = computed(() => new Map(
  provider.value?.models.map((model) => [model.upstream_id, model]),
));
const catalogModels = computed(() => {
  const models = [
    ...installedModels.value.values(),
    ...catalog.value.filter((model) => !installedModels.value.has(model.upstream_id)),
  ];
  const query = catalogQuery.value.trim().toLowerCase();
  return models.filter((model) => `${model.upstream_id} ${model.name}`.toLowerCase().includes(query));
});
const modelsToImport = computed(() => catalog.value.filter((model) =>
  !installedModels.value.has(model.upstream_id) && checkedNewModels.value.includes(model.upstream_id),
));

const modelOpen = ref(false);
const modelTab = ref<"basic" | "rate">("basic");
const modelTypeLabels = { chat: "对话", image: "图像生成", embedding: "嵌入" };
const presets = [{ label: "128K", value: 128000 }, { label: "200K", value: 200000 }, { label: "1M", value: 1000000 }];
const editableId = ref<string | null>(null);
const emptyModel = (): ModelDetails => ({
  upstream_id: "", name: "", model_type: "chat", input_modalities: null, output_modalities: null, image_input: null, tools: null, reasoning: null, context_length: null,
});
const modelDraft = ref(emptyModel());
const modelFields = [
  { key: "tools", label: "工具调用" }, { key: "reasoning", label: "推理" },
] as const;

const bindingDrafts = ref<Partial<Record<ModelRole, { model: string; effort: Effort | "" }>>>({});
const compatibleOnly = ref(true);
const pendingDelete = ref<{ name: string; modelId?: string } | null>(null);
const deleteOpen = computed({ get: () => !!pendingDelete.value, set: (open) => { if (!open) pendingDelete.value = null; } });

watch(() => props.section, (section) => {
  if (section === "providers") return;
  catalogOpen.value = false;
  modelOpen.value = false;
  pendingDelete.value = null;
});

function applyState(next: ModelSettings) {
  state.value = next;
  if (!next.providers.some((item) => item.id === selectedProviderId.value) && !newProvider.value) {
    editConnection(next.providers[0] ?? null);
  }
}

async function run(label: string, task: () => Promise<void>) {
  if (busy.value) return;
  busy.value = label;
  try {
    await task();
  } catch (error) {
    const message = (error as Error).message;
    if (!state.value) loadError.value = message;
    toast.error(message);
  } finally {
    busy.value = "";
  }
}

async function load() {
  await run("load", async () => {
    applyState(await loadModelSettings());
    bindingDrafts.value = {};
    editConnection(provider.value ?? state.value?.providers[0] ?? null);
    loadError.value = "";
  });
}

async function refreshSearch() {
  try {
    const discovery = await api<{ config: { search_verified: boolean } }>("/discovery");
    searchVerified.value = discovery.config.search_verified;
  } catch (reason) {
    toast.error((reason as Error).message);
  }
}

function checkSearch() {
  return run("search", async () => {
    const result = await api<{ sources: number }>("/discovery/search-check", { method: "POST" });
    await refreshSearch();
    toast.success(`网页搜索验证通过（返回 ${result.sources} 条出处）`);
  });
}

function editConnection(value: ProviderConnection | null) {
  newProvider.value = !value;
  modelsQuery.value = "";
  selectedProviderId.value = value?.id ?? "";
  providerDraft.value = { name: value?.name ?? "", base_url: value?.base_url ?? "", api_key: "", clear_api_key: false };
}

function persistConnection() {
  if (!state.value) return;
  const revision = state.value.revision;
  const current = provider.value;
  const draft = providerDraft.value;
  return run("connection", async () => {
    const next = await saveConnection(current?.id ?? null, revision, {
      name: draft.name,
      ...(draft.base_url !== current?.base_url ? { base_url: draft.base_url } : {}),
      api_key: draft.api_key,
      clear_api_key: draft.clear_api_key,
    });
    applyState(next);
    editConnection(next.providers.find((item) => item.id === next.saved_provider_id) ?? null);
    toast.success("连接已保存");
    await refreshSearch();
  });
}

function toggleProvider() {
  const current = provider.value;
  if (!current || !state.value) return;
  const revision = state.value.revision;
  return run("toggle", async () => {
    applyState(await saveConnection(current.id, revision, { enabled: !current.enabled }));
    toast.success(current.enabled ? "服务商已停用" : "服务商已启用");
    await refreshSearch();
  });
}

function pullModels() {
  const id = provider.value?.id;
  if (!id) return;
  return run("catalog", async () => {
    const result = await fetchConnectionCatalog(id);
    catalog.value = result.models;
    catalogRevision.value = result.revision;
    catalogQuery.value = "";
    checkedNewModels.value = [];
    catalogOpen.value = props.section === "providers";
  });
}

function importModels() {
  const current = provider.value;
  if (!current) return;
  if (catalogRevision.value !== state.value?.revision) {
    toast.error("模型配置已更新，请重新载入并拉取目录");
    return;
  }
  const models = modelsToImport.value;
  if (!models.length || models.length > 500) return;
  return run("import", async () => {
    applyState(await saveConnectionModels(current.id, catalogRevision.value, models));
    catalogOpen.value = false;
    toast.success(`已添加 ${models.length} 个模型`);
  });
}

function openModel(model?: ModelDetails & { id: string }, tab: "basic" | "rate" = "basic") {
  modelTab.value = tab;
  editableId.value = model?.id ?? null;
  modelDraft.value = model ? {
    upstream_id: model.upstream_id, name: model.name, model_type: model.model_type,
    input_modalities: model.input_modalities, output_modalities: model.output_modalities, image_input: model.image_input, tools: model.tools,
    reasoning: model.reasoning, context_length: model.context_length,
  } : emptyModel();
  modelOpen.value = true;
}

function persistModel() {
  const current = provider.value;
  if (!current || !state.value) return;
  const revision = state.value.revision;
  const model = { ...modelDraft.value, context_length: modelDraft.value.context_length || null };
  if (!editableId.value && current.models.some((item) => item.upstream_id === model.upstream_id.trim())) {
    toast.error("这个模型已在目录中，可在列表中直接编辑");
    return;
  }
  return run("model", async () => {
    applyState(await saveConnectionModels(current.id, revision, [model]));
    modelOpen.value = false;
    toast.success("模型已保存");
  });
}

function confirmDelete() {
  const selected = pendingDelete.value;
  const current = provider.value;
  if (!selected || !state.value || !current) return;
  const revision = state.value.revision;
  return run("delete", async () => {
    const next = selected.modelId
      ? await saveConnectionModels(current.id, revision, [], [selected.modelId])
      : await removeConnection(current.id, revision);
    applyState(next);
    pendingDelete.value = null;
    toast.success("已删除");
    await refreshSearch();
  });
}

function draftFor(role: ModelRole) {
  const binding = state.value!.bindings[role];
  return bindingDrafts.value[role] ?? {
    model: binding.follows_vision ? "" : binding.model_id ?? "",
    effort: binding.inherits_effort ? "" : binding.reasoning_effort,
  };
}

function updateDraft(role: ModelRole, field: "model" | "effort", event: Event) {
  const value = (event.target as HTMLSelectElement).value;
  bindingDrafts.value[role] = { ...draftFor(role), [field]: value };
}

function compatible(conn: ProviderConnection, model: ModelDetails, role: ModelRole) {
  if (!conn.enabled || model.model_type !== "chat" ||
      (model.input_modalities && !model.input_modalities.includes("text")) ||
      (model.output_modalities && !model.output_modalities.includes("text"))) return false;
  return role === "main" || role === "sub" ? model.tools !== false : model.image_input !== false;
}

function modelsFor(conn: ProviderConnection, role: ModelRole) {
  const current = draftFor(role).model;
  return conn.models.filter((model) => !compatibleOnly.value || compatible(conn, model, role) || model.id === current);
}

function modelOption(model: ModelDetails, role: ModelRole) {
  const capability = role === "main" || role === "sub" ? model.tools : model.image_input;
  const suffix = capability === null ? "（能力待验证）" : capability === false ? "（目录标记不支持）" : "";
  return `${model.name || model.upstream_id}${suffix}`;
}

function persistBinding(role: ModelRole) {
  if (!state.value) return;
  const revision = state.value.revision;
  const draft = draftFor(role);
  return run(`save-${role}`, async () => {
    applyState(await saveTaskBinding(role, revision, draft.model || null, draft.effort || null));
    delete bindingDrafts.value[role];
    toast.success(`${roleLabels[role]}绑定已保存`);
    await refreshSearch();
  });
}

function testBinding(role: ModelRole) {
  if (!state.value) return;
  const revision = state.value.revision;
  return run(`check-${role}`, async () => {
    const next = await checkTaskModel(role, revision);
    applyState(next);
    const result = next.bindings[role].check;
    if (result?.ok) toast.success(result.message);
    else if (result) toast.error(result.message);
  });
}

function providerName(id: string | null) {
  return state.value?.providers.find((item) => item.id === id)?.name ?? "";
}

onMounted(() => { void load(); void refreshSearch(); });
</script>

<template>
  <div v-if="!state" class="rounded-xl border border-slate-200 p-4 text-sm dark:border-slate-800">
    <p>{{ loadError || "正在加载模型配置…" }}</p>
    <button v-if="loadError" class="action mt-2" type="button" @click="load">重新加载</button>
  </div>
  <div v-else class="space-y-4">
    <div v-show="props.section === 'providers'" class="grid items-start gap-4 @3xl:grid-cols-[minmax(13rem,15rem)_minmax(0,1fr)]">
      <aside class="card min-w-0">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <h2 class="text-sm font-semibold">服务商</h2>
          <button class="action primary" type="button" :disabled="!!busy" @click="editConnection(null)">添加服务商</button>
        </div>
        <input v-model="providerQuery" type="search" class="control" aria-label="搜索服务商" placeholder="搜索服务商或地址" />
        <div class="max-h-48 space-y-1 overflow-y-auto @3xl:max-h-[65vh]">
          <p v-if="!filteredProviders.length" class="px-2 py-3 text-slate-500">{{ providerQuery ? "没有匹配的服务商" : "尚未添加服务商" }}</p>
          <button v-for="item in filteredProviders" :key="item.id" type="button"
            class="action flex w-full flex-col items-start gap-1 px-3 py-2 text-left"
            :class="{ 'selected-provider': item.id === selectedProviderId }" :aria-pressed="item.id === selectedProviderId"
            :disabled="!!busy" @click="editConnection(item)">
            <span class="w-full break-all text-sm">{{ item.name }}</span>
            <span class="flex items-center gap-2 text-slate-500">
              <StatusBadge :label="item.enabled ? '已启用' : '已停用'" :tone="item.enabled ? 'emerald' : 'slate'" />
              {{ item.models.length }} 个模型
            </span>
          </button>
        </div>
      </aside>
      <section class="card @container/connection min-w-0">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <h2 class="break-all text-sm font-semibold">{{ provider?.name ?? "新建服务商" }}</h2>
          <button class="action" type="button" :disabled="!!busy" @click="load">重新加载</button>
        </div>
      <form class="grid gap-3 @sm/connection:grid-cols-2" @submit.prevent="persistConnection">
        <label class="field">服务商名称<input v-model="providerDraft.name" class="control" required maxlength="100" :disabled="!!busy" /></label>
        <label class="field @sm/connection:col-span-2">Base URL<input v-model="providerDraft.base_url" class="control" required maxlength="2000" placeholder="https://api.example.com/v1" :disabled="!!busy" /></label>
        <label class="field">API Key<input v-model="providerDraft.api_key" class="control" type="password" autocomplete="new-password"
          :placeholder="provider?.api_key_configured ? '已配置，留空保留' : '输入密钥'" :disabled="!!busy || providerDraft.clear_api_key" /></label>
        <div class="flex flex-wrap items-center gap-2 @sm/connection:col-span-2">
          <label v-if="provider?.api_key_configured" class="mr-auto flex items-center gap-2">
            <input v-model="providerDraft.clear_api_key" type="checkbox" :disabled="!!busy || !!providerDraft.api_key" /> 清除此连接的密钥
          </label>
          <button v-if="provider" type="button" class="action" :disabled="!!busy" @click="toggleProvider">{{ provider.enabled ? "停用连接" : "启用连接" }}</button>
          <button v-if="provider" type="button" class="action danger" :disabled="!!busy" @click="pendingDelete = { name: provider.name }">删除连接</button>
          <button class="action primary" type="submit" :disabled="!!busy">{{ busy === "connection" ? "保存中…" : "保存连接" }}</button>
        </div>
      </form>

      <div v-if="provider" class="space-y-2 border-t border-slate-200 pt-3 dark:border-slate-800">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <h3 class="font-semibold">模型目录</h3>
          <div class="flex flex-wrap gap-2">
            <button class="action" type="button" :disabled="!!busy || !provider.enabled || !provider.api_key_configured" @click="pullModels">{{ busy === "catalog" ? "拉取中…" : "拉取模型" }}</button>
            <button class="action" type="button" :disabled="!!busy" @click="openModel()">手动添加</button>
          </div>
        </div>
        <input v-if="provider.models.length" v-model="modelsQuery" type="search" class="control" aria-label="搜索目录模型" placeholder="搜索模型名称或 ID" />
        <p v-if="!filteredModels.length" class="text-slate-500">{{ modelsQuery ? "没有匹配的模型" : "尚未添加模型" }}</p>
        <ul v-else class="max-h-72 divide-y divide-slate-100 overflow-y-auto dark:divide-slate-800">
          <li v-for="model in filteredModels" :key="model.id" class="flex flex-wrap items-center justify-between gap-2 py-2">
            <div class="min-w-0">
              <p class="break-all font-medium">{{ model.name || model.upstream_id }}</p>
              <p v-if="model.name" class="break-all text-slate-500">{{ model.upstream_id }}</p>
              <p class="text-slate-500">
                {{ modelTypeLabels[model.model_type] }} · <template v-if="model.input_modalities?.includes('image')">图片输入 · </template>
                <template v-for="field in modelFields" :key="field.key">
                  {{ field.label }} {{ model[field.key] === null ? "未知" : model[field.key] ? "支持" : "不支持" }} ·
                </template>
                上下文 {{ model.context_length?.toLocaleString() ?? "未知" }}
              </p>
            </div>
            <div class="flex flex-wrap gap-2">
              <button type="button" class="action" :aria-label="`编辑 ${model.upstream_id}`" :disabled="!!busy" @click="openModel(model)">编辑</button>
              <button type="button" class="action" :aria-label="`费用 ${model.upstream_id}`" :disabled="!!busy" @click="openModel(model, 'rate')">费用</button>
              <button type="button" class="action danger" :aria-label="`删除 ${model.upstream_id}`" :disabled="!!busy"
                @click="pendingDelete = { name: model.name || model.upstream_id, modelId: model.id }">删除</button>
            </div>
          </li>
        </ul>
      </div>
      </section>
    </div>

    <section v-show="props.section === 'tasks'" class="card">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h2 class="text-sm font-semibold">任务模型</h2>
        <label class="flex items-center gap-2"><input v-model="compatibleOnly" type="checkbox" /> 隐藏标记为不支持所需能力的模型</label>
      </div>
      <div class="grid gap-3 @2xl:grid-cols-2">
        <form v-for="role in roles" :key="role" class="space-y-2 rounded-lg border border-slate-200 p-3 dark:border-slate-800" @submit.prevent="persistBinding(role)">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="font-semibold">{{ roleLabels[role] }}</h3>
            <StatusBadge
              :label="!state.bindings[role].configured ? '未配置' : state.bindings[role].check ? (state.bindings[role].check?.ok ? '验证通过' : '验证失败') : '待验证'"
              :tone="!state.bindings[role].configured ? 'slate' : state.bindings[role].check ? (state.bindings[role].check?.ok ? 'emerald' : 'red') : 'amber'" />
          </div>
          <p class="break-all text-slate-500">
            {{ state.bindings[role].follows_vision ? "跟随视觉 · " : "" }}
            {{ state.bindings[role].upstream_id ? `${providerName(state.bindings[role].provider_id)} / ${state.bindings[role].upstream_id}` : "尚无生效模型" }}
          </p>
          <div class="grid gap-2 sm:grid-cols-[minmax(0,1fr)_9rem]">
            <div class="field">
              <label :for="`task-model-${role}`">模型</label>
              <select :id="`task-model-${role}`" class="control" :value="draftFor(role).model" :disabled="!!busy" @change="updateDraft(role, 'model', $event)">
                <option value="">{{ role === "audit" ? "跟随视觉模型" : "未配置" }}</option>
                <optgroup v-for="conn in state.providers.filter((item) => modelsFor(item, role).length)" :key="conn.id" :label="conn.name">
                  <option v-for="model in modelsFor(conn, role)" :key="model.id" :value="model.id" :disabled="!compatible(conn, model, role)">{{ modelOption(model, role) }}</option>
                </optgroup>
              </select>
            </div>
            <div class="field">
              <label :for="`task-effort-${role}`">思考强度</label>
              <select :id="`task-effort-${role}`" class="control" :value="draftFor(role).effort" :disabled="!!busy" @change="updateDraft(role, 'effort', $event)">
                <option v-if="role === 'audit'" value="">跟随视觉</option>
                <option v-for="effort in efforts" :key="effort" :value="effort">{{ effort }}</option>
              </select>
            </div>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <button class="action primary" type="submit" :disabled="!!busy">保存绑定</button>
            <button class="action" type="button" :disabled="!!busy || !state.bindings[role].configured || !!bindingDrafts[role]" @click="testBinding(role)">
              {{ busy === `check-${role}` ? "验证中…" : "测试已保存模型" }}
            </button>
          </div>
          <div v-if="role === 'main'" class="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2 dark:border-slate-800">
            <StatusBadge :label="searchVerified ? '网页搜索已验证' : '网页搜索未验证'" :tone="searchVerified ? 'emerald' : 'slate'" />
            <button type="button" class="action" :disabled="!!busy || !state.bindings.main.configured" @click="checkSearch">
              {{ busy === "search" ? "验证中…" : "测试网页搜索" }}
            </button>
          </div>
          <div v-if="state.bindings[role].check" class="space-y-1 break-words text-slate-500" aria-live="polite">
            <p>{{ state.bindings[role].check?.message }}</p>
            <p>{{ fmtDate(state.bindings[role].check?.checked_at) }}
              <template v-if="state.bindings[role].check?.protocols.length"> · {{ state.bindings[role].check?.protocols.map((value) => value === "responses" ? "Responses" : "Chat Completions").join(" → ") }}</template>
            </p>
          </div>
        </form>
      </div>
    </section>

    <AppDialog v-model:open="catalogOpen" title="导入服务商模型" description="已添加的模型会保留勾选。勾选其他模型可加入当前连接。" max-width="max-w-2xl">
      <input v-model="catalogQuery" class="control" aria-label="搜索拉取的模型" placeholder="搜索模型名称或 ID" />
      <p v-if="!catalogModels.length" class="py-3 text-sm text-slate-500">暂无匹配模型</p>
      <div v-else class="my-2 max-h-72 space-y-1 overflow-y-auto">
        <label v-for="model in catalogModels" :key="model.upstream_id" class="flex items-start gap-2 p-1 text-sm">
          <input v-if="installedModels.has(model.upstream_id)" type="checkbox" checked disabled class="mt-1" />
          <input v-else v-model="checkedNewModels" type="checkbox" :value="model.upstream_id" :disabled="!!busy" class="mt-1" />
          <span class="break-all">{{ model.upstream_id }} <span v-if="model.name" class="text-slate-500">· {{ model.name }}</span></span>
          <span v-if="installedModels.has(model.upstream_id)" class="shrink-0 text-xs text-slate-500">已添加</span>
        </label>
      </div>
      <button type="button" class="action primary" :disabled="!!busy || !modelsToImport.length || modelsToImport.length > 500" @click="importModels">
        添加 {{ modelsToImport.length }} 个模型
      </button>
      <p v-if="modelsToImport.length > 500" class="mt-2 text-xs text-slate-500">一次最多可添加 500 个模型。</p>
    </AppDialog>

    <AppDialog v-model:open="modelOpen" :title="editableId ? '编辑模型' : '手动添加模型'" :description="modelDraft.upstream_id || '填写上游模型信息。'" max-width="max-w-2xl">
      <div v-if="editableId" class="mb-3 flex gap-2 border-b border-slate-100 pb-2 dark:border-slate-800">
        <button type="button" class="action" :class="{ 'selected-provider': modelTab === 'basic' }" :aria-pressed="modelTab === 'basic'" @click="modelTab = 'basic'">基本设置</button>
        <button type="button" class="action" :class="{ 'selected-provider': modelTab === 'rate' }" :aria-pressed="modelTab === 'rate'" @click="modelTab = 'rate'">费用</button>
      </div>
      <ModelRateEditor v-if="modelTab === 'rate' && provider && editableId"
        :provider-id="provider.id" :model-id="editableId" :quote-available="provider.enabled && provider.api_key_configured" />
      <form v-else class="space-y-3 text-sm" @submit.prevent="persistModel">
        <div class="grid gap-3 sm:grid-cols-2">
          <label class="field">上游模型 ID<input v-model="modelDraft.upstream_id" required maxlength="200" :readonly="!!editableId" class="control" /></label>
          <label class="field">显示名称<input v-model="modelDraft.name" maxlength="200" class="control" /></label>
        </div>
        <label class="field">模型类型
          <select v-model="modelDraft.model_type" class="control">
            <option v-for="(label, value) in modelTypeLabels" :key="value" :value="value">{{ label }}</option>
          </select>
        </label>
        <div class="grid gap-3 sm:grid-cols-2">
          <ModelModalitiesField v-model="modelDraft.input_modalities" label="输入模态" />
          <ModelModalitiesField v-model="modelDraft.output_modalities" label="输出模态" />
        </div>
        <div class="grid grid-cols-2 gap-2">
          <label v-for="field in modelFields" :key="field.key" class="field">{{ field.label }}
            <select v-model="modelDraft[field.key]" class="control">
              <option :value="null">未知</option><option :value="true">支持</option><option :value="false">不支持</option>
            </select>
          </label>
        </div>
        <label class="field">上下文长度（Token）<input v-model.number="modelDraft.context_length" type="number" min="2" max="100000000" placeholder="未知，Agent 沿用默认值" class="control" /></label>
        <div class="flex flex-wrap gap-2">
          <button v-for="preset in presets" :key="preset.value" type="button" class="action"
            :class="{ 'selected-provider': modelDraft.context_length === preset.value }"
            :aria-pressed="modelDraft.context_length === preset.value" @click="modelDraft.context_length = preset.value">{{ preset.label }}</button>
        </div>
        <button type="submit" class="action primary" :disabled="!!busy">保存模型</button>
      </form>
    </AppDialog>

    <AppDialog v-model:open="deleteOpen" title="确认删除" :description="`删除「${pendingDelete?.name ?? ''}」？`">
      <div class="flex justify-end gap-2">
        <button class="action" type="button" :disabled="!!busy" @click="pendingDelete = null">取消</button>
        <button class="action danger" type="button" :disabled="!!busy" @click="confirmDelete">确认删除</button>
      </div>
    </AppDialog>
  </div>
</template>

<style scoped>
@reference "../../style.css";
.card { @apply space-y-3 rounded-xl border border-slate-200 bg-white p-4 text-xs dark:border-slate-800 dark:bg-slate-900; }
.field { @apply block min-w-0 space-y-1 font-medium; }
.control { @apply block w-full rounded border border-slate-200 bg-white px-2.5 py-1.5 font-normal dark:border-slate-700 dark:bg-slate-950; }
.action { @apply cursor-pointer rounded border border-slate-200 px-3 py-1.5 font-medium hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-50 dark:border-slate-700 dark:hover:bg-slate-800; }
.primary { @apply border-slate-900 bg-slate-900 text-white hover:bg-slate-700 dark:border-sky-600 dark:bg-sky-600 dark:hover:bg-sky-700; }
.danger { @apply text-red-700 dark:text-red-400; }
.selected-provider { @apply border-sky-500 bg-sky-50 dark:border-sky-500 dark:bg-sky-950; }
</style>
