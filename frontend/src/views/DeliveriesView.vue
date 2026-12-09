<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { Archive, Download, Plus, Upload } from "lucide-vue-next";
import { api, fmtDate, toast, type Data } from "../api";
import AppDialog from "../components/ui/AppDialog.vue";
import DataTableContainer from "../components/ui/DataTableContainer.vue";

const router = useRouter();
const deliveries = ref<Data[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const projects = ref<Data[]>([]);
const showArchived = ref(false);
const createOpen = ref(false);
const form = ref({ name: "", project_id: "ungrouped", description: "" });
const projName = ref("");
const zipInput = ref<HTMLInputElement>();

async function load() {
  try {
    const offset = (page.value - 1) * pageSize.value;
    const [d, p] = await Promise.all([
      api<{ items: Data[]; total?: number }>(`/deliveries?archived=${showArchived.value}&limit=${pageSize.value}&offset=${offset}`),
      api<{ items: Data[] }>("/projects"),
    ]);
    deliveries.value = d.items || [];
    total.value = d.total ?? deliveries.value.length;
    projects.value = p.items || [];
  } catch (e) {
    toast.error((e as Error).message);
  }
}

function onToggleArchived() {
  page.value = 1;
  void load();
}

function onPageChange(nextPage: number) {
  page.value = nextPage;
  void load();
}

function onPageSizeChange(nextSize: number) {
  pageSize.value = nextSize;
  page.value = 1;
  void load();
}

async function createBatch() {
  try {
    await api("/deliveries", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(form.value),
    });
    createOpen.value = false;
    form.value = { name: "", project_id: "ungrouped", description: "" };
    toast.success("已创建交付批次");
    await load();
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function addProject() {
  if (!projName.value.trim()) return;
  try {
    const p = await api<Data>("/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: projName.value.trim() }),
    });
    projName.value = "";
    form.value.project_id = p.id;
    toast.success("项目已创建");
    await load();
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function toggleArchive(b: Data) {
  try {
    await api(`/deliveries/${b.id}/${b.archived_at ? "unarchive" : "archive"}`, { method: "POST" });
    toast.success(b.archived_at ? "已取消归档" : "已归档");
    await load();
  } catch (e) {
    toast.error((e as Error).message);
  }
}

async function importZip(ev: Event) {
  const input = ev.target as HTMLInputElement;
  const f = input.files?.[0];
  if (!f) return;
  const fd = new FormData();
  fd.append("file", f);
  try {
    const res = await api<Data>("/deliveries/import", { method: "POST", body: fd });
    toast.success(`已导入 ${res.records} 条记录`);
    await load();
  } catch (e) {
    toast.error((e as Error).message);
  } finally {
    input.value = "";
  }
}

async function exportZip(b: Data) {
  try {
    const res = await fetch(`/api/v1/deliveries/${encodeURIComponent(b.id)}/export`);
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.detail || "导出失败");
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `dataset-${b.id.slice(0, 8)}.zip`;
    a.click();
    URL.revokeObjectURL(url);
  } catch (e) {
    toast.error((e as Error).message);
  }
}

onMounted(() => void load());
</script>

<template>
  <div class="space-y-4">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 class="text-xl font-bold tracking-tight">交付打包中心</h1>
        <p class="mt-0.5 text-sm text-slate-500">纯业务交付单位，彻底与爬虫运行次数分离；按 7 列规范流式打包导出 ZIP</p>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <input ref="zipInput" type="file" accept=".zip" hidden @change="importZip" />
        <label class="inline-flex items-center gap-1.5 text-xs text-slate-600 dark:text-slate-300">
          <input v-model="showArchived" type="checkbox" @change="onToggleArchived" /> 显示已归档
        </label>
        <button type="button" class="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-900" @click="zipInput?.click()">
          <Upload class="h-4 w-4" /> 导入数据集 ZIP
        </button>
        <button type="button" class="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3.5 py-1.5 text-sm font-medium text-white dark:bg-sky-500" @click="createOpen = true">
          <Plus class="h-4 w-4" /> 新建交付批次
        </button>
      </div>
    </div>

    <DataTableContainer
      :total="total"
      :page="page"
      :page-size="pageSize"
      :page-size-options="[10, 20, 50, 100]"
      item-label="个批次"
      @update:page="onPageChange"
      @update:page-size="onPageSizeChange"
    >
      <table class="w-full text-left text-sm">
        <thead class="border-b border-slate-200 bg-slate-50 text-xs text-slate-500 dark:border-slate-800 dark:bg-slate-950">
          <tr>
            <th class="px-4 py-3">批次名称 / 项目</th>
            <th class="px-4 py-3">类型</th>
            <th class="px-4 py-3">资产统计（可导出 / AI 审过 / 总数）</th>
            <th class="px-4 py-3">创建时间</th>
            <th class="px-4 py-3 text-right">操作</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-100 text-xs dark:divide-slate-800">
          <tr v-if="!deliveries.length">
            <td colspan="5" class="px-4 py-12 text-center text-sm text-slate-400">暂无交付批次</td>
          </tr>
          <tr v-for="b in deliveries" :key="b.id">
            <td class="px-4 py-3">
              <div class="text-sm font-semibold">{{ b.name }}</div>
              <div class="text-slate-400">{{ b.project_name }} · {{ b.description || "—" }}</div>
            </td>
            <td class="px-4 py-3">{{ b.kind }}</td>
            <td class="px-4 py-3 tabular-nums">
              <strong class="text-emerald-600">{{ b.exportable }}</strong> 可导出 · {{ b.audit_passed ?? 0 }} AI 审过 · {{ b.total }} 总数
            </td>
            <td class="px-4 py-3 text-slate-500">{{ fmtDate(b.created_at) }}</td>
            <td class="px-4 py-3 text-right">
              <div class="inline-flex gap-1.5">
                <button type="button" class="rounded border border-slate-200 px-2.5 py-1 hover:bg-slate-50 dark:border-slate-700" @click="router.push({ path: '/review', query: { delivery_batch_id: b.id } })">
                  查看资产
                </button>
                <button type="button" :disabled="!b.exportable" class="inline-flex items-center gap-1 rounded bg-slate-900 px-2.5 py-1 text-white disabled:opacity-40 dark:bg-sky-500" @click="exportZip(b)">
                  <Download class="h-3.5 w-3.5" /> 导出 ZIP
                </button>
                <button type="button" class="inline-flex items-center gap-1 rounded border border-slate-200 px-2 py-1 dark:border-slate-700" @click="toggleArchive(b)">
                  <Archive class="h-3.5 w-3.5" /> {{ b.archived_at ? "恢复" : "归档" }}
                </button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </DataTableContainer>

    <AppDialog v-model:open="createOpen" title="新建交付批次">
      <form class="space-y-3 text-sm" @submit.prevent="createBatch">
        <div>
          <label class="mb-1 block text-xs font-medium">批次名称 *</label>
          <input v-model="form.name" required class="w-full rounded-lg border border-slate-300 px-3 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        </div>
        <div>
          <label class="mb-1 block text-xs font-medium">所属项目</label>
          <div class="flex gap-2">
            <select v-model="form.project_id" class="flex-1 rounded-lg border border-slate-300 px-3 py-1.5 dark:border-slate-700 dark:bg-slate-950">
              <option v-for="p in projects" :key="p.id" :value="p.id">{{ p.name }}</option>
            </select>
            <input v-model="projName" placeholder="新建项目名" class="w-36 rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-950" />
            <button type="button" class="rounded-lg border border-slate-300 px-2.5 py-1 text-xs dark:border-slate-700" @click="addProject">新增</button>
          </div>
        </div>
        <div>
          <label class="mb-1 block text-xs font-medium">说明</label>
          <input v-model="form.description" class="w-full rounded-lg border border-slate-300 px-3 py-1.5 dark:border-slate-700 dark:bg-slate-950" />
        </div>
        <div class="flex justify-end gap-2 pt-2">
          <button type="button" class="rounded-lg border border-slate-300 px-3 py-1.5 text-xs dark:border-slate-700" @click="createOpen = false">取消</button>
          <button type="submit" class="rounded-lg bg-slate-900 px-4 py-1.5 text-xs font-medium text-white dark:bg-sky-500">创建</button>
        </div>
      </form>
    </AppDialog>
  </div>
</template>
