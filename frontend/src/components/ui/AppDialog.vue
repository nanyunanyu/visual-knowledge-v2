<script setup lang="ts">
import { useId } from "vue";
import { DialogContent, DialogDescription, DialogOverlay, DialogPortal, DialogRoot, DialogTitle } from "reka-ui";
import { X } from "lucide-vue-next";

defineProps<{
  open: boolean;
  title: string;
  description?: string;
  maxWidth?: string;
}>();
const emit = defineEmits<{ "update:open": [val: boolean] }>();
const descriptionId = useId();
</script>

<template>
  <DialogRoot :open="open" @update:open="emit('update:open', $event)">
    <DialogPortal>
      <DialogOverlay class="fixed inset-0 z-50 bg-slate-950/55 backdrop-blur-[2px]" />
      <DialogContent
        :aria-describedby="description ? descriptionId : undefined"
        :class="[
          'fixed left-1/2 top-1/2 z-50 max-h-[90vh] w-[calc(100vw-2rem)] -translate-x-1/2 -translate-y-1/2 overflow-y-auto rounded-xl border border-slate-200 bg-white p-5 shadow-2xl dark:border-slate-800 dark:bg-slate-900',
          maxWidth || 'max-w-xl',
        ]"
      >
        <div class="mb-4 flex items-center justify-between gap-4 border-b border-slate-100 pb-3 dark:border-slate-800">
          <DialogTitle class="text-base font-semibold text-slate-900 dark:text-slate-100">{{ title }}</DialogTitle>
          <button
            type="button"
            class="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600 dark:hover:bg-slate-800 dark:hover:text-slate-200"
            @click="emit('update:open', false)"
          >
            <X class="h-4 w-4" />
          </button>
        </div>
        <DialogDescription v-if="description" :id="descriptionId" class="sr-only">{{ description }}</DialogDescription>
        <slot />
      </DialogContent>
    </DialogPortal>
  </DialogRoot>
</template>
