<script setup lang="ts">
import { computed } from "vue";
import { useRoute } from "vue-router";
import ModelSettingsPanel from "../components/settings/ModelSettingsPanel.vue";
import ConnectionRatesOverview from "../components/settings/ConnectionRatesOverview.vue";
import SharedRatesCard from "../components/settings/SharedRatesCard.vue";

const route = useRoute();
const tabs = [
  { id: "providers", label: "服务商与模型" },
  { id: "tasks", label: "任务绑定" },
  { id: "rates", label: "费率总览" },
] as const;
const section = computed(() => tabs.find((tab) => tab.id === route.query.tab)?.id ?? "providers");
</script>

<template>
  <div class="space-y-4">
    <h1 class="text-xl font-bold tracking-tight">模型管理</h1>
    <nav aria-label="模型管理" class="flex flex-wrap gap-2 border-b border-slate-200 dark:border-slate-800">
      <RouterLink v-for="tab in tabs" :key="tab.id" :to="{ path: '/models', query: tab.id === 'providers' ? {} : { tab: tab.id } }"
        :aria-current="section === tab.id ? 'page' : undefined"
        class="border-b-2 px-3 py-2 text-sm font-medium"
        :class="section === tab.id ? 'border-sky-600 text-sky-700 dark:text-sky-300' : 'border-transparent text-slate-600 dark:text-slate-400'">
        {{ tab.label }}
      </RouterLink>
    </nav>
    <ModelSettingsPanel v-show="section !== 'rates'" :section="section === 'tasks' ? 'tasks' : 'providers'" />
    <div v-if="section === 'rates'" class="space-y-4">
      <ConnectionRatesOverview />
      <SharedRatesCard />
    </div>
  </div>
</template>
