<script setup lang="ts">
import { onMounted, ref } from "vue";
import { api, toast, type Data } from "../api";
import AlertEmailSettings from "../components/alerts/AlertEmailSettings.vue";
import BillingSettingsCard from "../components/alerts/BillingSettingsCard.vue";
import UsageReportSettings from "../components/alerts/UsageReportSettings.vue";
import AlertList from "../components/alerts/AlertList.vue";

const reportSettings = ref<InstanceType<typeof UsageReportSettings> | null>(null);
const items = ref<Data[]>([]);
const loading = ref(false);

async function load() {
  loading.value = true;
  try {
    const response = await api<{ items: Data[] }>("/alerts");
    items.value = response.items;
  } catch (error) {
    toast.error((error as Error).message);
  } finally {
    loading.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div><h1 class="text-xl font-bold tracking-tight">生产预警</h1><p class="mt-1 text-sm text-slate-500">查看生产异常、配置模型费率与预算，以及定时用量邮件。</p></div>
      <button type="button" :disabled="loading" class="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium hover:bg-slate-50 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-900 dark:hover:bg-slate-800" @click="load">{{ loading ? '刷新中…' : '刷新预警' }}</button>
    </div>
    <AlertList :items="items" @changed="load" />
    <BillingSettingsCard />
    <UsageReportSettings ref="reportSettings" />
    <AlertEmailSettings @saved="reportSettings?.refreshReadiness()" />
  </div>
</template>
