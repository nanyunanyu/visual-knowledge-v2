<script setup lang="ts">
import { onMounted, ref } from "vue";
import { api, toast, type Data } from "../../api";
import HelpTooltip from "../ui/HelpTooltip.vue";

const emit = defineEmits<{ saved: [] }>();
const form = ref<Data>({ enabled: false, host: "", port: 587, security: "starttls", username: "", password: "", clear_password: false, password_configured: false, sender_email: "", sender_name: "生产预警", recipients: [""] });
const saving = ref(false);
const testing = ref(false);

async function load() {
  try {
    const saved = await api<Data>("/alerts/email-settings");
    form.value = { ...saved, password: "", clear_password: false, recipients: saved.recipients?.length ? [...saved.recipients] : [""] };
  } catch (error) {
    toast.error((error as Error).message);
  }
}

function addRecipient() { form.value.recipients.push(""); }
function removeRecipient(index: number) { form.value.recipients.splice(index, 1); }

async function save() {
  saving.value = true;
  try {
    const payload = { ...form.value, recipients: form.value.recipients.map((item: string) => item.trim()).filter(Boolean) };
    const saved = await api<Data>("/alerts/email-settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    form.value = { ...saved, password: "", clear_password: false, recipients: saved.recipients.length ? [...saved.recipients] : [""] };
    toast.success("SMTP 通知配置已保存");
    emit("saved");
  } catch (error) {
    toast.error((error as Error).message);
  } finally {
    saving.value = false;
  }
}

async function sendTest() {
  testing.value = true;
  try {
    const result = await api<{ recipient_count: number }>("/alerts/email-settings/test", { method: "POST" });
    toast.success(`测试邮件已发送至 ${result.recipient_count} 个邮箱`);
  } catch (error) {
    toast.error((error as Error).message);
  } finally {
    testing.value = false;
  }
}

onMounted(load);
</script>

<template>
  <section class="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
    <div class="mb-4 flex items-center gap-1">
      <h2 class="text-sm font-semibold">邮件通知设置</h2>
      <HelpTooltip label="邮件通知说明" text="SMTP 和收件人供预警、用量汇总共用。预警触发和恢复时发邮件，持续中的同一预警不重复发送。" />
    </div>

    <label class="mb-5 flex items-center gap-2 text-sm">
      <input v-model="form.enabled" type="checkbox" class="rounded border-slate-300 text-sky-600 focus:ring-sky-500" />
      启用生产预警邮件通知
    </label>

    <div class="grid gap-4 sm:grid-cols-2">
      <label class="space-y-1.5 text-xs font-medium text-slate-600 dark:text-slate-300">SMTP 主机
        <input v-model="form.host" required autocomplete="url" class="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 outline-none focus:border-sky-500 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100" placeholder="smtp.example.com" />
      </label>
      <div class="grid grid-cols-[1fr_1fr] gap-3">
        <label class="space-y-1.5 text-xs font-medium text-slate-600 dark:text-slate-300">端口
          <input v-model.number="form.port" type="number" min="1" max="65535" required class="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 outline-none focus:border-sky-500 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100" />
        </label>
        <label class="space-y-1.5 text-xs font-medium text-slate-600 dark:text-slate-300">加密方式
          <select v-model="form.security" class="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100"><option value="ssl">SSL</option><option value="starttls">STARTTLS</option></select>
        </label>
      </div>
      <label class="space-y-1.5 text-xs font-medium text-slate-600 dark:text-slate-300">SMTP 用户名（可选）
        <input v-model="form.username" autocomplete="username" class="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 outline-none focus:border-sky-500 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100" />
      </label>
      <label class="space-y-1.5 text-xs font-medium text-slate-600 dark:text-slate-300">SMTP 密码
        <input v-model="form.password" type="password" autocomplete="new-password" class="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 outline-none focus:border-sky-500 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100" :placeholder="form.password_configured ? '已配置，留空则保留原密码' : '请输入 SMTP 密码'" />
      </label>
      <label class="space-y-1.5 text-xs font-medium text-slate-600 dark:text-slate-300">发件人邮箱
        <input v-model="form.sender_email" type="email" required autocomplete="email" class="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 outline-none focus:border-sky-500 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100" />
      </label>
      <label class="space-y-1.5 text-xs font-medium text-slate-600 dark:text-slate-300">发件人名称
        <input v-model="form.sender_name" class="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 outline-none focus:border-sky-500 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100" />
      </label>
    </div>

    <div v-if="form.password_configured" class="mt-3">
      <label class="flex items-center gap-2 text-xs text-slate-500"><input v-model="form.clear_password" type="checkbox" class="rounded border-slate-300 text-sky-600" />清除已保存的 SMTP 密码</label>
    </div>

    <div class="mt-5">
      <div class="mb-2 flex items-center justify-between"><h3 class="text-xs font-medium text-slate-600 dark:text-slate-300">通知收件人</h3><button type="button" class="text-xs text-sky-600 hover:text-sky-700" @click="addRecipient">添加邮箱</button></div>
      <div class="space-y-2">
        <div v-for="(recipient, index) in form.recipients" :key="index" class="flex gap-2">
          <input v-model="form.recipients[index]" type="email" autocomplete="email" class="min-w-0 flex-1 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 outline-none focus:border-sky-500 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100" placeholder="name@example.com" />
          <button v-if="form.recipients.length > 1" type="button" class="shrink-0 whitespace-nowrap rounded-lg border border-slate-200 px-3 text-xs text-slate-500 hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-800" @click="removeRecipient(index)">移除</button>
        </div>
      </div>
    </div>

    <div class="mt-5 flex flex-wrap gap-2 border-t border-slate-100 pt-4 dark:border-slate-800">
      <button type="button" :disabled="saving" class="rounded-lg bg-slate-900 px-3.5 py-2 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50 dark:bg-sky-500 dark:text-slate-950" @click="save">{{ saving ? '保存中…' : '保存配置' }}</button>
      <button type="button" :disabled="testing || !form.host" class="rounded-lg border border-slate-200 px-3.5 py-2 text-sm font-medium hover:bg-slate-50 disabled:opacity-50 dark:border-slate-700 dark:hover:bg-slate-800" @click="sendTest">{{ testing ? '发送中…' : '发送测试邮件' }}</button>
    </div>
  </section>
</template>
