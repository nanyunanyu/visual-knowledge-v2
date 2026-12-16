import { createRouter, createWebHistory } from "vue-router";
import DashboardView from "./views/DashboardView.vue";
import SitesView from "./views/SitesView.vue";
import SiteDetailView from "./views/SiteDetailView.vue";
import DiscoveryView from "./views/DiscoveryView.vue";
import ReviewView from "./views/ReviewView.vue";
import AssetDetailView from "./views/AssetDetailView.vue";
import AiBatchDetailView from "./views/AiBatchDetailView.vue";
import AiBatchHistoryView from "./views/AiBatchHistoryView.vue";
import DeliveriesView from "./views/DeliveriesView.vue";
import SettingsView from "./views/SettingsView.vue";
import ModelsView from "./views/ModelsView.vue";
import ModelCallsView from "./views/ModelCallsView.vue";
import AlertsView from "./views/AlertsView.vue";

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", component: DashboardView, meta: { title: "生产总览" } },
    { path: "/sites", component: SitesView, meta: { title: "站点与脚本中心" } },
    { path: "/sites/:id", component: SiteDetailView, meta: { title: "站点详情" } },
    { path: "/discovery", component: DiscoveryView, meta: { title: "探索与导入" } },
    { path: "/review", component: ReviewView, meta: { title: "图文加工与审核" } },
    { path: "/review/ai-jobs", component: AiBatchHistoryView, meta: { title: "批量 AI 任务历史" } },
    { path: "/review/ai-jobs/:id", component: AiBatchDetailView, meta: { title: "批量 AI 任务详情" } },
    { path: "/review/:id", component: AssetDetailView, meta: { title: "单图精审" } },
    { path: "/quality", component: ReviewView, props: { qualityOnly: true }, meta: { title: "质量门禁" } },
    { path: "/quality/:id", component: AssetDetailView, props: { qualityOnly: true }, meta: { title: "质量门禁确认" } },
    { path: "/deliveries", component: DeliveriesView, meta: { title: "交付打包" } },
    { path: "/models", component: ModelsView, meta: { title: "模型管理" } },
    { path: "/model-calls", component: ModelCallsView, meta: { title: "模型调用记录" } },
    { path: "/alerts", component: AlertsView, meta: { title: "生产预警" } },
    { path: "/settings", component: SettingsView, meta: { title: "系统设置" } },
  ],
});
