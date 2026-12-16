<script setup lang="ts">
import type { Modality } from "../../api/modelSettings";

defineProps<{ label: string }>();
const value = defineModel<Modality[] | null>({ required: true });
const options = [{ value: "text", label: "文本" }, { value: "image", label: "图片" }] as const;

function toggle(modality: Modality) {
  const current = value.value ?? [];
  value.value = current.includes(modality) ? current.filter((item) => item !== modality) : [...current, modality];
}
</script>

<template>
  <fieldset class="space-y-1">
    <legend class="font-medium">{{ label }}</legend>
    <div class="flex flex-wrap gap-2">
      <button type="button" :aria-pressed="value === null" class="choice" @click="value = null">未知</button>
      <button v-for="item in options" :key="item.value" type="button" :aria-pressed="value?.includes(item.value) ?? false"
        class="choice" @click="toggle(item.value)">{{ item.label }}</button>
    </div>
  </fieldset>
</template>

<style scoped>
@reference "../../style.css";
.choice { @apply rounded border border-slate-200 px-3 py-1 text-xs aria-pressed:border-sky-500 aria-pressed:bg-sky-50 aria-pressed:text-sky-800 dark:border-slate-700 dark:aria-pressed:bg-sky-950 dark:aria-pressed:text-sky-300; }
</style>
