<script setup lang="ts">
import { onMounted, ref } from "vue";
import { toast } from "../../api";
import { getBillingSettings, saveBudgets } from "../../api/alerts";

const draft = ref<{ daily_budget: number | ""; monthly_budget: number | "" }>({ daily_budget: "", monthly_budget: "" });
const currency = ref("");
const loading = ref(false);
const error = ref("");

async function load(save = false) {
  loading.value = true;
  error.value = "";
  try {
    const data = save ? await saveBudgets({
      daily_budget: draft.value.daily_budget === "" ? null : draft.value.daily_budget,
      monthly_budget: draft.value.monthly_budget === "" ? null : draft.value.monthly_budget,
    }) : await getBillingSettings();
    currency.value = data.currency;
    draft.value = { daily_budget: data.daily_budget ?? "", monthly_budget: data.monthly_budget ?? "" };
    if (save) toast.success("预算预警已保存");
  } catch (reason) {
    error.value = (reason as Error).message;
  } finally {
    loading.value = false;
  }
}

onMounted(() => load());
</script>

<template>
  <form class="space-y-3 rounded-xl border border-slate-200 bg-white p-5 text-xs dark:border-slate-800 dark:bg-slate-900" @submit.prevent="load(true)">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h2 class="text-sm font-semibold">预算预警</h2>
      <RouterLink to="/models?tab=rates" class="font-medium text-sky-700 dark:text-sky-400">模型费率设置 →</RouterLink>
    </div>
    <p v-if="error" role="alert" class="text-red-600 dark:text-red-400">{{ error }}</p>
    <button v-if="!currency && error" type="button" class="underline" @click="load()">重新加载</button>
    <div v-if="currency" class="grid gap-3 sm:grid-cols-2">
      <label class="space-y-1">每日预算（{{ currency }}）<input v-model.number="draft.daily_budget" type="number" min="0" step="0.01" placeholder="留空关闭" class="block w-full rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" /></label>
      <label class="space-y-1">每月预算（{{ currency }}）<input v-model.number="draft.monthly_budget" type="number" min="0" step="0.01" placeholder="留空关闭" class="block w-full rounded border border-slate-200 px-2 py-1.5 dark:border-slate-700 dark:bg-slate-950" /></label>
    </div>
    <button type="submit" :disabled="loading || !currency" class="rounded bg-slate-900 px-3 py-1.5 text-white disabled:opacity-50 dark:bg-sky-600">保存预算</button>
  </form>
</template>
