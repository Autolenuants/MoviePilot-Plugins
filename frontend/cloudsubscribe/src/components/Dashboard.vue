<template>
  <v-card flat>
    <div class="pa-4"><StatsGrid :stats="stats" /></div>
    <v-card-actions>
      <v-btn variant="outlined" :disabled="busy" @click="load(true)">刷新状态</v-btn>
      <v-btn color="primary" :disabled="busy" @click="sync">检查订阅</v-btn>
    </v-card-actions>
    <v-alert v-if="message" :type="error ? 'error' : 'info'">{{ message }}</v-alert>
    <v-progress-linear v-if="busy" indeterminate />
    <v-list lines="two" class="mx-3 mb-3 border rounded-lg" v-if="rows.length">
      <v-list-item
        v-for="row in rows"
        :key="row.record_id"
        :title="row.title"
        :subtitle="
          [row.time, row.path, row.organization, row.episodes?.length ? '集数 ' + row.episodes.join(', ') : '']
            .filter(Boolean)
            .join(' · ')
        ">
        <template #prepend>
          <v-avatar color="primary" variant="tonal" size="36"><v-icon icon="mdi-file-video-outline" /></v-avatar>
        </template>
        <template #append>
          <v-chip
            :color="row.status === 'completed' ? 'success' : row.status === 'failed' ? 'error' : 'primary'"
            size="small">
            {{ states[row.status] || row.status || "旧版记录" }}
          </v-chip>
          <v-btn
            v-if="row.can_organize"
            :disabled="busy"
            color="primary"
            variant="tonal"
            @click="historyAction(row, 'organize')">
            手动整理
          </v-btn>
          <v-btn v-if="row.can_clean" :disabled="busy" @click="historyAction(row, 'clean')">
            清理空目录
          </v-btn>
          <v-btn v-if="row.retryable || row.retry_organize" :disabled="busy" @click="historyAction(row, 'retry')">
            {{ row.retry_organize ? "重试整理" : "重试" }}
          </v-btn>
          <v-btn v-if="row.can_redownload" :disabled="busy" @click="historyAction(row, 'redownload')">
            重新下载
          </v-btn>
        </template>
      </v-list-item>
    </v-list>
    <v-card-text v-else-if="!busy && !error">暂无离线历史。</v-card-text>
  </v-card>
</template>
<script setup>
import { computed, onMounted, onUnmounted, ref } from "vue"
import { usePlugin } from "../api/usePlugin"

import StatsGrid from "./dashboard/StatsGrid.vue"

const props = defineProps({ api: [Object, Function], pluginId: String })
const { api, busy, message, error, run } = usePlugin(props)
const rows = ref([])
const stats = computed(() => [
  { title: "全部记录", value: rows.value.length, icon: "mdi-history", color: "primary" },
  {
    title: "进行中",
    value: rows.value.filter((r) => ["queued", "running", "retrying", "submitting", "processing"].includes(r.status))
      .length,
    icon: "mdi-progress-download",
    color: "info",
  },
  {
    title: "已完成",
    value: rows.value.filter((r) => r.status === "completed").length,
    icon: "mdi-check-circle-outline",
    color: "success",
  },
  {
    title: "失败",
    value: rows.value.filter((r) => r.status === "failed").length,
    icon: "mdi-alert-circle-outline",
    color: "error",
  },
])
const states = {
  submitting: "等待确认",
  queued: "等待下载",
  running: "下载中",
  processing: "处理中",
  retrying: "重试中",
  completed: "已完成",
  failed: "失败",
}
let timer
async function load(force = false) {
  const result = await run(() => (force ? api.post("offline/refresh", {}) : api.get("offline")))
  if (result) rows.value = result.data
}
async function sync() {
  const result = await run(() => api.post("sync/start", {}))
  if (result) {
    await load()
    message.value = result.message
  }
}
async function historyAction(row, action) {
  const result = await run(() => api.post("history/" + action, { record_id: row.record_id }))
  const feedback = message.value
  const failed = error.value
  await load()
  message.value = result?.message || feedback
  error.value = failed
}
onMounted(() => {
  load()
  timer = setInterval(() => load(), 60000)
})
onUnmounted(() => clearInterval(timer))
</script>
