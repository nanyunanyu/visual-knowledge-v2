<script setup lang="ts">
import { onMounted, ref } from "vue";
import { api, type Data } from "../api";
import AlertList from "../components/alerts/AlertList.vue";

const items = ref<Data[] | null>(null);
const loading = ref(false);
const loadError = ref("");
let requestId = 0;

async function load() {
  const currentRequest = ++requestId;
  loading.value = true;
  loadError.value = "";
  try {
    const response = await api<{ items: Data[] }>("/alerts");
    if (currentRequest === requestId) items.value = response.items;
  } catch (error) {
    if (currentRequest === requestId) loadError.value = (error as Error).message;
  } finally {
    if (currentRequest === requestId) loading.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-center justify-between gap-4">
      <h1 class="text-xl font-bold tracking-tight">告警记录</h1>
      <div class="flex flex-wrap gap-2">
        <RouterLink :to="{ name: 'settings-alerts' }" class="settings-button">预警设置</RouterLink>
        <button type="button" :disabled="loading" class="settings-button" @click="load">{{ loading ? '刷新中…' : '刷新记录' }}</button>
      </div>
    </div>
    <p v-if="loadError" role="alert" class="text-sm text-rose-700 dark:text-rose-400">{{ loadError }}</p>
    <p v-if="loading && !items" role="status" class="text-sm text-slate-600 dark:text-slate-400">正在加载告警记录…</p>
    <AlertList v-if="items" :items="items" @changed="load" />
  </div>
</template>
