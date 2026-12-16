<script setup lang="ts">
import { computed, reactive, shallowRef, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { getSettings } from "../api/settings";
import { settingsGroups, settingsSections, type SettingsSection } from "../settingsSections";
import AlertSettingsPanel from "../components/settings/AlertSettingsPanel.vue";
import CollectorSettingsPanel from "../components/settings/CollectorSettingsPanel.vue";
import PromptSettingsPanel from "../components/settings/PromptSettingsPanel.vue";
import ModelSettingsPanel from "../components/settings/ModelSettingsPanel.vue";
import ConnectionRatesOverview from "../components/settings/ConnectionRatesOverview.vue";
import SharedRatesCard from "../components/settings/SharedRatesCard.vue";
import StatusBadge from "../components/ui/StatusBadge.vue";

const props = defineProps<{ section: SettingsSection }>();
const router = useRouter();
const visited = reactive(new Set<SettingsSection>());
const configuration = shallowRef<Awaited<ReturnType<typeof getSettings>> | null>(null);
const loadError = ref("");
const loading = ref(false);
const ratesRevision = ref(0);
const activeSection = computed(() => settingsSections.find(({ id }) => id === props.section));
const isFlowSection = computed(() => props.section === "collector" || props.section === "prompts");
const isModelPanel = computed(() => props.section === "providers" || props.section === "tasks");

async function load() {
  if (loading.value) return;
  loading.value = true;
  loadError.value = "";
  try {
    configuration.value = await getSettings();
  } catch (error) {
    loadError.value = (error as Error).message;
  } finally {
    loading.value = false;
  }
}

function selectSection(event: Event) {
  const section = (event.target as HTMLSelectElement).value;
  void router.push({ name: `settings-${section}` });
}

watch(() => props.section, (section) => {
  visited.add(section);
  if (isFlowSection.value && !configuration.value && !loadError.value) void load();
}, { immediate: true });
</script>

<template>
  <div class="mx-auto grid w-full max-w-[84rem] items-start gap-5 xl:ml-0 xl:grid-cols-[11.5rem_minmax(0,1fr)] xl:gap-8">
    <nav aria-label="系统设置分类" class="hidden space-y-5 rounded-xl border border-slate-200 bg-white p-3 xl:sticky xl:top-22 xl:block dark:border-slate-800 dark:bg-slate-900">
      <div v-for="group in settingsGroups" :key="group.label">
        <p class="px-2.5 pb-1.5 text-xs font-medium text-slate-500 dark:text-slate-400">{{ group.label }}</p>
        <RouterLink
          v-for="item in group.items"
          :key="item.id"
          :to="{ name: `settings-${item.id}` }"
          class="settings-focus flex items-center gap-2.5 rounded-lg px-2.5 py-2.5 text-sm font-medium"
          :class="section === item.id
            ? 'bg-sky-50 text-sky-800 dark:bg-sky-500/15 dark:text-sky-300'
            : 'text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800'"
        >
          <component :is="item.icon" class="size-4 shrink-0" aria-hidden="true" />
          {{ item.label }}
        </RouterLink>
      </div>
    </nav>

    <select :value="section" aria-label="设置分类" class="settings-control xl:hidden" @change="selectSection">
      <optgroup v-for="group in settingsGroups" :key="group.label" :label="group.label">
        <option v-for="item in group.items" :key="item.id" :value="item.id">{{ item.label }}</option>
      </optgroup>
    </select>

    <div class="@container min-w-0 space-y-5" :class="{ 'max-w-[52.5rem]': section === 'rates' }">
      <header class="flex min-h-10 flex-wrap items-center gap-x-3 gap-y-2 border-b border-slate-200 pb-4 dark:border-slate-800">
        <h1 class="text-2xl font-semibold tracking-tight">{{ activeSection?.label }}</h1>
        <StatusBadge
          v-if="section === 'collector' && configuration"
          :label="configuration.sandbox?.available ? '沙盒在线' : '沙盒不可用'"
          :tone="configuration.sandbox?.available ? 'emerald' : 'red'"
        />
        <RouterLink v-if="section === 'alerts'" :to="{ name: 'alerts' }" class="settings-button ml-auto py-1">告警记录</RouterLink>
      </header>

      <div v-if="isFlowSection && !configuration" class="settings-card">
        <p v-if="loading" role="status" class="text-sm text-slate-600 dark:text-slate-400">正在加载设置…</p>
        <template v-else>
          <p role="alert" class="text-sm text-rose-700 dark:text-rose-400">{{ loadError }}</p>
          <button type="button" class="settings-button mt-3" @click="load">重新加载</button>
        </template>
      </div>

      <CollectorSettingsPanel
        v-if="configuration && visited.has('collector')"
        v-show="section === 'collector'"
        :settings="configuration.collector"
      />
      <PromptSettingsPanel
        v-if="configuration && visited.has('prompts')"
        v-show="section === 'prompts'"
        :settings="configuration.prompts"
        :active="section === 'prompts'"
      />
      <ModelSettingsPanel
        v-if="visited.has('providers') || visited.has('tasks')"
        v-show="isModelPanel"
        :section="section === 'tasks' || section === 'providers' ? section : null"
      />
      <div v-if="section === 'rates'" class="space-y-4">
        <SharedRatesCard @saved="ratesRevision++" />
        <ConnectionRatesOverview :key="ratesRevision" />
      </div>
      <AlertSettingsPanel v-if="section === 'alerts'" />
    </div>
  </div>
</template>
