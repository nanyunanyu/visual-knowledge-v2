<script setup lang="ts">
import { useRouter } from "vue-router";
import { ArrowLeft } from "lucide-vue-next";
import AiBatchHistory from "../components/ai/AiBatchHistory.vue";

const router = useRouter();
</script>

<template>
  <main class="mx-auto max-w-6xl space-y-4 p-4 lg:p-6">
    <button
      type="button"
      class="inline-flex items-center gap-1.5 text-xs text-slate-500 hover:text-slate-900 dark:hover:text-white"
      @click="router.push('/review')"
    >
      <ArrowLeft class="h-4 w-4" /> 返回图文加工与审核
    </button>

    <AiBatchHistory mode="all" />
  </main>
</template>
