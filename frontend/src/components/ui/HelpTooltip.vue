<script setup lang="ts">
import { ref } from "vue";
import { CircleHelp } from "lucide-vue-next";
import { TooltipContent, TooltipPortal, TooltipProvider, TooltipRoot, TooltipTrigger } from "reka-ui";

defineProps<{ label: string; text: string }>();
const open = ref(false);
</script>

<template>
  <TooltipProvider :delay-duration="200">
    <TooltipRoot v-model:open="open" disable-closing-trigger>
      <TooltipTrigger
        type="button"
        :aria-label="label"
        class="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-slate-400 hover:text-sky-600 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500 dark:hover:text-sky-400"
        @click.stop.prevent="open = !open"
      >
        <CircleHelp class="h-3.5 w-3.5" aria-hidden="true" />
      </TooltipTrigger>
      <TooltipPortal>
        <TooltipContent
          side="top"
          :side-offset="6"
          :collision-padding="12"
          class="z-[100] max-w-[min(20rem,calc(100vw-2rem))] rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-normal leading-5 text-slate-600 shadow-lg dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
        >
          {{ text }}
        </TooltipContent>
      </TooltipPortal>
    </TooltipRoot>
  </TooltipProvider>
</template>
