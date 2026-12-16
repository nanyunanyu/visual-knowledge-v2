<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import {
  Activity,
  ScrollText,
  BellRing,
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
import ToastContainer from "./components/ui/ToastContainer.vue";
import { useSitesListReturn } from "./composables/useSitesListLocation";

const route = useRoute();
const sitesListReturn = useSitesListReturn();
const inSettings = computed(() => route.meta.settings === true);
const compactLayout = computed(() => inSettings.value || route.name === "alerts" || route.name === "sites");
const theme = ref<"light" | "dark">("light");
const authEnabled = ref(true);
const authenticated = ref(false);
const checkingAccess = ref(true);
const password = ref("");
const loginError = ref("");
const submitting = ref(false);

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

async function checkAccess() {
  try {
    const response = await fetch("/api/v1/auth/status");
    if (!response.ok) throw new Error("无法检查访问状态");
    const status = await response.json();
    authEnabled.value = status.enabled;
    authenticated.value = status.authenticated;
  } catch {
    authEnabled.value = true;
    authenticated.value = false;
    loginError.value = "暂时无法连接服务，请检查服务状态后重试。";
  } finally {
    checkingAccess.value = false;
  }
}

async function signIn() {
  if (submitting.value) return;
  submitting.value = true;
  loginError.value = "";
  try {
    const response = await fetch("/api/v1/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: password.value }),
    });
    if (!response.ok) {
      loginError.value = response.status === 401 ? "密码不正确，请重试。" : "登录失败，请检查服务状态后重试。";
      return;
    }
    const status = await response.json();
    authenticated.value = status.authenticated;
    password.value = "";
    if (authenticated.value) loginError.value = "";
  } catch {
    loginError.value = "暂时无法连接服务，请稍后重试。";
  } finally {
    submitting.value = false;
  }
}

onMounted(checkAccess);

const navItems = [
  { path: "/", label: "生产总览", icon: Activity },
  { path: "/sites", label: "站点与脚本", icon: Globe },
  { path: "/discovery", label: "探索与导入", icon: Compass },
  { path: "/review", label: "图文审核", icon: CheckSquare },
  { path: "/quality", label: "质量门禁", icon: ShieldAlert },
  { path: "/model-calls", label: "模型调用记录", icon: ScrollText },
  { path: "/alerts", label: "告警记录", icon: BellRing },
  { path: "/deliveries", label: "交付打包", icon: Archive },
];
</script>

<template>
  <div v-if="checkingAccess" class="flex min-h-screen items-center justify-center bg-slate-50 text-sm text-slate-500 dark:bg-slate-950 dark:text-slate-400">
    正在检查访问权限…
  </div>
  <div v-else-if="authEnabled && !authenticated" class="flex min-h-screen items-center justify-center bg-slate-50 px-4 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
    <div class="fixed inset-0 bg-slate-950/55 backdrop-blur-sm" aria-hidden="true"></div>
    <section role="dialog" aria-modal="true" aria-labelledby="access-title" class="relative z-10 w-full max-w-sm rounded-2xl border border-slate-200 bg-white p-7 shadow-2xl dark:border-slate-800 dark:bg-slate-900">
      <div class="mb-5 flex h-11 w-11 items-center justify-center rounded-xl bg-sky-50 text-sky-600 dark:bg-sky-400/10 dark:text-sky-300">
        <Layers class="h-5 w-5" />
      </div>
      <h1 id="access-title" class="text-xl font-semibold tracking-tight">输入访问密码</h1>
      <p class="mt-2 text-sm leading-6 text-slate-500 dark:text-slate-400">验证通过后即可进入知识图文工作台。</p>
      <form class="mt-6 space-y-4" @submit.prevent="signIn">
        <label for="access-password" class="block text-sm font-medium">访问密码</label>
        <input
          id="access-password"
          v-model="password"
          type="password"
          name="password"
          autocomplete="current-password"
          autofocus
          required
          class="w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm outline-none transition focus:border-sky-500 focus:ring-2 focus:ring-sky-500/20 dark:border-slate-700 dark:bg-slate-950"
          placeholder="请输入访问密码"
        />
        <p v-if="loginError" role="alert" class="text-sm text-rose-600 dark:text-rose-400">{{ loginError }}</p>
        <button
          type="submit"
          :disabled="submitting || !password"
          class="w-full rounded-lg bg-slate-900 px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-sky-500 dark:text-slate-950 dark:hover:bg-sky-400"
        >
          {{ submitting ? "正在验证…" : "进入工作台" }}
        </button>
      </form>
    </section>
  </div>
  <div v-else class="flex min-h-screen bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
    <ToastContainer />
    <aside class="sticky top-0 flex h-dvh shrink-0 flex-col border-r border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900" :class="compactLayout ? 'w-14 md:w-56' : 'w-56'">
      <router-link to="/" aria-label="知识图文首页" class="flex items-center gap-2.5 border-b border-slate-100 py-4 dark:border-slate-800" :class="compactLayout ? 'justify-center md:justify-start md:px-4' : 'px-4'">
        <span class="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-slate-900 text-white dark:bg-sky-500">
          <Layers class="h-4 w-4" />
        </span>
        <div class="leading-tight" :class="{ 'hidden md:block': compactLayout }">
          <div class="text-sm font-semibold tracking-tight">知识图文</div>
          <div class="text-[10px] font-medium uppercase tracking-wider text-slate-400">V2 Studio</div>
        </div>
      </router-link>

      <nav aria-label="工作台" class="flex-1 space-y-1 overflow-y-auto px-2.5 py-4">
        <router-link
          v-for="item in navItems"
          :key="item.path"
          :to="item.path === '/sites' ? sitesListReturn : item.path"
          :aria-label="item.label"
          :title="item.label"
          :class="[
            'flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors',
            compactLayout && 'justify-center md:justify-start',
            (item.path === '/' ? route.path === '/' : route.path.startsWith(item.path))
              ? 'bg-slate-900 text-white dark:bg-sky-500/20 dark:text-sky-300'
              : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-100',
          ]"
        >
          <component :is="item.icon" class="h-4 w-4 shrink-0" />
          <span :class="{ 'hidden md:inline': compactLayout }">{{ item.label }}</span>
        </router-link>
      </nav>

      <div class="border-t border-slate-100 p-2.5 dark:border-slate-800">
        <router-link
          to="/settings"
          aria-label="系统设置"
          title="系统设置"
          :class="[
            'flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors',
            compactLayout && 'justify-center md:justify-start',
            inSettings
              ? 'bg-slate-900 text-white dark:bg-sky-500/20 dark:text-sky-300'
              : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-100',
          ]"
        >
          <Settings class="h-4 w-4 shrink-0" />
          <span :class="{ 'hidden md:inline': compactLayout }">系统设置</span>
        </router-link>
      </div>
    </aside>

    <div class="flex min-w-0 flex-1 flex-col">
      <header class="sticky top-0 z-20 flex h-14 items-center justify-between gap-2 border-b border-slate-200 bg-white/85 backdrop-blur dark:border-slate-800 dark:bg-slate-900/85" :class="compactLayout ? 'px-3 sm:px-6' : 'px-6'">
        <div class="flex min-w-0 items-center gap-2 text-sm">
          <span class="shrink-0 text-slate-500">{{ inSettings ? "系统设置" : "工作台" }}</span>
          <span aria-hidden="true" class="text-slate-300 dark:text-slate-700">/</span>
          <span class="font-semibold">{{ route.meta.title }}</span>
        </div>
        <div class="flex shrink-0 items-center gap-3">
          <button
            type="button"
            :aria-label="theme === 'light' ? '切换深色模式' : '切换浅色模式'"
            class="rounded-lg border border-slate-200 p-1.5 text-slate-500 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-400 dark:hover:bg-slate-800"
            @click="theme = theme === 'light' ? 'dark' : 'light'"
          >
            <Moon v-if="theme === 'light'" class="h-4 w-4" />
            <Sun v-else class="h-4 w-4" />
          </button>
          <span class="text-xs font-mono text-slate-400" :class="{ 'hidden sm:inline': compactLayout }">v0.2</span>
        </div>
      </header>
      <main class="min-w-0 flex-1" :class="compactLayout ? 'p-3 sm:p-6 xl:p-8' : 'p-6'">
        <router-view />
      </main>
    </div>
  </div>
</template>
