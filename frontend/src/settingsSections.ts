import { BellRing, Cpu, FileText, ListChecks, SlidersHorizontal, Tags } from "lucide-vue-next";

export const settingsGroups = [
  {
    label: "采集与流程",
    items: [
      { id: "collector", path: "/settings", label: "采集策略", icon: SlidersHorizontal },
      { id: "prompts", path: "/settings/prompts", label: "提示词模板", icon: FileText },
    ],
  },
  {
    label: "模型管理",
    items: [
      { id: "providers", path: "/settings/models", label: "服务商与模型", icon: Cpu },
      { id: "tasks", path: "/settings/models/tasks", label: "任务绑定", icon: ListChecks },
      { id: "rates", path: "/settings/models/rates", label: "费率总览", icon: Tags },
    ],
  },
  {
    label: "运维",
    items: [
      { id: "alerts", path: "/settings/alerts", label: "预警与通知", icon: BellRing },
    ],
  },
] as const;

export const settingsSections = settingsGroups.map((group) => group.items).flat();
export type SettingsSection = (typeof settingsSections)[number]["id"];
