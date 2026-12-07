<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import {
  Activity,
  Archive,
  CheckSquare,
  Compass,
  Globe,
  Layers,
  Moon,
  Settings,
  ShieldAlert,
  Sun,
} from "lucide-vue-next";
import { api } from "./api";
import ToastContainer from "./components/ui/ToastContainer.vue";

const route = useRoute();
const theme = ref<"light" | "dark">("light");
const username = ref("");

try {
  if (localStorage.getItem("vk-v2-theme") === "dark") theme.value = "dark";
} catch {}

watch(
  theme,
  (val) => {
    document.documentElement.classList.toggle("dark", val === "dark");
    try {
      localStorage.setItem("vk-v2-theme", val);
    } catch {}
  },
  { immediate: true },
);

onMounted(async () => {
  try {
    const me = await api<{ username: string }>("/me");
    username.value = me.username || "";
  } catch {}
});

const navItems = [
  { path: "/", label: "生产总览", icon: Activity },
  { path: "/sites", label: "站点与脚本", icon: Globe },
  { path: "/discovery", label: "探索与导入", icon: Compass },
  { path: "/review", label: "图文审核", icon: CheckSquare },
  { path: "/quality", label: "质量门禁", icon: ShieldAlert },
  { path: "/deliveries", label: "交付打包", icon: Archive },
];
</script>

<template>
  <div class="flex min-h-screen bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
    <ToastContainer />
    <aside class="sticky top-0 flex h-screen w-56 shrink-0 flex-col border-r border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900">
      <router-link to="/" class="flex items-center gap-2.5 border-b border-slate-100 px-4 py-4 dark:border-slate-800">
        <span class="flex h-8 w-8 items-center justify-center rounded-lg bg-slate-900 text-white dark:bg-sky-500">
          <Layers class="h-4 w-4" />
        </span>
        <div class="leading-tight">
          <div class="text-sm font-semibold tracking-tight">知识图文</div>
          <div class="text-[10px] font-medium uppercase tracking-wider text-slate-400">V2 Studio</div>
        </div>
      </router-link>

      <nav class="flex-1 space-y-1 px-2.5 py-4">
        <router-link
          v-for="item in navItems"
          :key="item.path"
          :to="item.path"
          :class="[
            'flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors',
            (item.path === '/' ? route.path === '/' : route.path.startsWith(item.path))
              ? 'bg-slate-900 text-white dark:bg-sky-500/20 dark:text-sky-300'
              : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-100',
          ]"
        >
          <component :is="item.icon" class="h-4 w-4 shrink-0" />
          <span>{{ item.label }}</span>
        </router-link>
      </nav>

      <div class="border-t border-slate-100 p-2.5 dark:border-slate-800">
        <router-link
          to="/settings"
          :class="[
            'flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors',
            route.path.startsWith('/settings')
              ? 'bg-slate-900 text-white dark:bg-sky-500/20 dark:text-sky-300'
              : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-100',
          ]"
        >
          <Settings class="h-4 w-4" />
          <span>系统设置</span>
        </router-link>
      </div>
    </aside>

    <div class="flex min-w-0 flex-1 flex-col">
      <header class="sticky top-0 z-20 flex h-14 items-center justify-between border-b border-slate-200 bg-white/85 px-6 backdrop-blur dark:border-slate-800 dark:bg-slate-900/85">
        <div class="flex items-center gap-2 text-sm">
          <span class="text-slate-400">工作台</span>
          <span class="text-slate-300 dark:text-slate-700">/</span>
          <span class="font-semibold">{{ route.meta.title }}</span>
        </div>
        <div class="flex items-center gap-3">
          <span v-if="username" class="rounded-md bg-slate-100 px-2.5 py-1 text-xs font-medium text-slate-600 dark:bg-slate-800 dark:text-slate-300">
            {{ username }}
          </span>
          <button
            type="button"
            class="rounded-lg border border-slate-200 p-1.5 text-slate-500 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-400 dark:hover:bg-slate-800"
            @click="theme = theme === 'light' ? 'dark' : 'light'"
          >
            <Moon v-if="theme === 'light'" class="h-4 w-4" />
            <Sun v-else class="h-4 w-4" />
          </button>
          <span class="text-xs font-mono text-slate-400">v0.2</span>
        </div>
      </header>
      <main class="flex-1 p-6">
        <router-view />
      </main>
    </div>
  </div>
</template>
