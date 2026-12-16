import { createRouter, createWebHistory } from "vue-router";
import DashboardView from "./views/DashboardView.vue";
import SiteDetailView from "./views/SiteDetailView.vue";
import DiscoveryView from "./views/DiscoveryView.vue";
import ReviewView from "./views/ReviewView.vue";
import AssetDetailView from "./views/AssetDetailView.vue";
import AiBatchDetailView from "./views/AiBatchDetailView.vue";
import AiBatchHistoryView from "./views/AiBatchHistoryView.vue";
import DeliveriesView from "./views/DeliveriesView.vue";
import SettingsView from "./views/SettingsView.vue";
import ModelCallsView from "./views/ModelCallsView.vue";
import AlertsView from "./views/AlertsView.vue";
import { settingsSections } from "./settingsSections";

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", component: DashboardView, meta: { title: "生产总览" } },
    { path: "/sites", name: "sites", component: () => import("./views/SitesView.vue"), meta: { title: "站点与脚本中心" } },
    { path: "/sites/:id", component: SiteDetailView, meta: { title: "站点详情" } },
    { path: "/discovery", component: DiscoveryView, meta: { title: "探索与导入" } },
    { path: "/review", component: ReviewView, meta: { title: "图文加工与审核" } },
    { path: "/review/ai-jobs", component: AiBatchHistoryView, meta: { title: "批量 AI 任务历史" } },
    { path: "/review/ai-jobs/:id", component: AiBatchDetailView, meta: { title: "批量 AI 任务详情" } },
    { path: "/review/:id", component: AssetDetailView, meta: { title: "单图精审" } },
    { path: "/quality", component: ReviewView, props: { qualityOnly: true }, meta: { title: "质量门禁" } },
    { path: "/quality/:id", component: AssetDetailView, props: { qualityOnly: true }, meta: { title: "质量门禁确认" } },
    { path: "/deliveries", component: DeliveriesView, meta: { title: "交付打包" } },
    {
      path: "/models",
      redirect: (to) => {
        const { tab, ...query } = to.query;
        const section = tab === "tasks" || tab === "rates" ? tab : "providers";
        return { name: `settings-${section}`, query, hash: to.hash };
      },
    },
    { path: "/model-calls", component: ModelCallsView, meta: { title: "模型调用记录" } },
    { path: "/alerts", name: "alerts", component: AlertsView, meta: { title: "告警记录" } },
    ...settingsSections.map(({ id, path, label }) => ({
      path,
      name: `settings-${id}`,
      component: SettingsView,
      props: { section: id },
      meta: { title: label, settings: true },
    })),
  ],
});
