<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { Compass, RefreshCw } from "lucide-vue-next";
import { api, fmtDate, toast, type Data } from "../api";
import AppDialog from "../components/ui/AppDialog.vue";
import StatusBadge from "../components/ui/StatusBadge.vue";

const router = useRouter();
const discData = ref<Data>({ config: {}, items: [] });
const importsData = ref<Data>({ items: [], total: 0 });
const selectedImport = ref<Data | null>(null);
const importDetailOpen = ref(false);
const discModal = ref(false);
const discForm = ref({ name: "", discipline: "", topic: "", target_sites: 3, target_images: 50, auto_collect: true, auto_process_ai: false });

async function load() {
  try {
    const [d, im] = await Promise.all([api<Data>("/discovery"), api<Data>("/sites/imports/list")]);
    discData.value = d;
    importsData.value = im;
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function startDiscovery() {
  try {
    await api("/discovery", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(discForm.value),
    });
    discModal.value = false;
    toast.success("自主探索任务已启动");
    await load();
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function openImportDetail(id: string) {
  try {
    selectedImport.value = await api(`/sites/imports/${id}`);
    importDetailOpen.value = true;
  } catch (e) {
    toast.error((e as Error).message);
  }
}

onMounted(() => void load());
</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 class="text-xl font-bold tracking-tight">探索与导入中心</h1>
        <p class="mt-0.5 text-sm text-slate-500">所有自主网页搜索发现和文件导入均直接沉淀到统一的站点台账</p>
      </div>
      <div class="flex gap-2">
        <button type="button" class="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-900" @click="load">
          <RefreshCw class="h-4 w-4" />
        </button>
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3.5 py-1.5 text-sm font-medium text-white dark:bg-sky-500"
          @click="discModal = true"
        >
          <Compass class="h-4 w-4" /> 新建网页自主探索
        </button>
      </div>
    </div>

    <div class="grid gap-6 lg:grid-cols-2">
      <section class="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
        <h2 class="mb-3 text-sm font-semibold">自主探索任务</h2>
        <div v-if="!discData.items?.length" class="py-10 text-center text-sm text-slate-400">暂无探索任务</div>
        <div v-else class="space-y-2.5">
          <div v-for="d in discData.items" :key="d.id" class="rounded-lg border border-slate-100 p-3 text-xs dark:border-slate-800">
            <div class="flex items-center justify-between">
              <span class="text-sm font-semibold">{{ d.name }}</span>
              <StatusBadge :label="d.state" :tone="d.state === 'completed' ? 'emerald' : d.state === 'failed' ? 'red' : 'amber'" />
            </div>
            <div class="mt-1 text-slate-500">{{ d.detail || d.error || `目标 ${d.target_sites} 个新站点` }}</div>
            <div class="mt-1 text-slate-400">已搜 {{ d.search_rounds }} 轮 · {{ fmtDate(d.created_at) }}</div>
          </div>
        </div>
      </section>

      <section class="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
        <h2 class="mb-3 text-sm font-semibold">来源表与批量网址导入记录</h2>
        <div v-if="!importsData.items?.length" class="py-10 text-center text-sm text-slate-400">暂无导入记录，请在站点中心上传或粘贴网址</div>
        <div v-else class="space-y-2.5">
          <button
            v-for="imp in importsData.items"
            :key="imp.id"
            type="button"
            class="block w-full rounded-lg border border-slate-100 p-3 text-left text-xs hover:border-slate-300 dark:border-slate-800"
            @click="openImportDetail(imp.id)"
          >
            <div class="flex items-center justify-between">
              <span class="text-sm font-semibold">{{ imp.filename }}</span>
              <StatusBadge :label="imp.status" :tone="imp.status === 'completed' ? 'emerald' : 'amber'" />
            </div>
            <div class="mt-1 text-slate-500 tabular-nums">
              新增 {{ imp.counts.inserted }} · 补全 {{ imp.counts.filled }} · 重复 {{ imp.counts.duplicate }} · 待修正 {{ imp.counts.needs_review }}
            </div>
          </button>
        </div>
      </section>
    </div>

    <AppDialog v-model:open="discModal" title="启动自主探索">
      <form class="space-y-3 text-sm" @submit.prevent="startDiscovery">
        <div v-if="!discData.config?.search_verified" class="rounded-lg bg-amber-50 p-2.5 text-xs text-amber-800 dark:bg-amber-950/60 dark:text-amber-200">
          请先在 <RouterLink :to="{ name: 'settings-tasks' }" class="font-medium underline">任务绑定</RouterLink> 通过主 Agent 网页搜索检查。
        </div>
        <div>
          <label class="mb-1 block text-xs font-medium">目标学科（留空按 15 个重点学科缺口优先）</label>
          <select v-model="discForm.discipline" class="w-full rounded-lg border border-slate-300 px-3 py-1.5 dark:border-slate-700 dark:bg-slate-950">
            <option value="">自动按学科缺口优先</option>
            <option v-for="s in discData.config?.subjects || []" :key="s" :value="s">{{ s }}</option>
          </select>
        </div>
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="mb-1 block text-xs font-medium">目标新站点数</label>
            <input v-model.number="discForm.target_sites" type="number" min="1" max="50" class="w-full rounded-lg border border-slate-300 px-3 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
          </div>
          <div>
            <label class="mb-1 block text-xs font-medium">单站目标图数（0不限）</label>
            <input v-model.number="discForm.target_images" type="number" min="0" class="w-full rounded-lg border border-slate-300 px-3 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
          </div>
        </div>
        <label class="flex items-center gap-2 text-xs">
          <input v-model="discForm.auto_collect" type="checkbox" /> 发现新站点后立即自动盘点、写脚本并采图
        </label>
        <label class="flex items-center gap-2 text-xs">
          <input v-model="discForm.auto_process_ai" type="checkbox" /> 新图入库后立即自动运行 AI 识图与审核
        </label>
        <div class="flex justify-end gap-2 pt-2">
          <button type="button" class="rounded-lg border border-slate-300 px-3 py-1.5 text-xs dark:border-slate-700" @click="discModal = false">取消</button>
          <button type="submit" :disabled="!discData.config?.search_verified" class="rounded-lg bg-slate-900 px-4 py-1.5 text-xs font-medium text-white disabled:opacity-40 dark:bg-sky-500">
            启动探索
          </button>
        </div>
      </form>
    </AppDialog>

    <AppDialog v-model:open="importDetailOpen" title="导入解析明细" max-width="max-w-3xl">
      <div v-if="selectedImport" class="space-y-2 text-xs">
        <div v-for="row in selectedImport.items" :key="row.ordinal" class="flex items-center justify-between gap-3 rounded-lg border border-slate-100 p-2.5 dark:border-slate-800">
          <div class="min-w-0 flex-1">
            <div class="font-medium">{{ row.values?.name || row.location }}</div>
            <div class="truncate text-slate-400">{{ row.values?.url || row.raw }}</div>
            <div v-if="row.reason" class="text-rose-600">{{ row.reason }}</div>
          </div>
          <div class="flex items-center gap-2">
            <StatusBadge :label="row.status" :tone="row.status === 'inserted' ? 'emerald' : row.status === 'needs_review' ? 'rose' : 'slate'" />
            <button v-if="row.site_id" type="button" class="text-sky-600 underline" @click="router.push(`/sites/${row.site_id}`)">打开站点</button>
          </div>
        </div>
      </div>
    </AppDialog>
  </div>
</template>
