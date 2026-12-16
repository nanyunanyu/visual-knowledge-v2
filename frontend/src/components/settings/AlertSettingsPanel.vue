<script setup lang="ts">
import { ref } from "vue";
import AlertEmailSettings from "../alerts/AlertEmailSettings.vue";
import BudgetSettingsCard from "../alerts/BudgetSettingsCard.vue";
import ProductionAlertRulesSettings from "../alerts/ProductionAlertRulesSettings.vue";
import UsageReportSettings from "../alerts/UsageReportSettings.vue";

const reportSettings = ref<InstanceType<typeof UsageReportSettings> | null>(null);
</script>

<template>
  <div class="max-w-3xl space-y-4">
    <ProductionAlertRulesSettings />
    <BudgetSettingsCard />
    <UsageReportSettings ref="reportSettings" />
    <AlertEmailSettings @saved="reportSettings?.refreshReadiness()" />
  </div>
</template>
