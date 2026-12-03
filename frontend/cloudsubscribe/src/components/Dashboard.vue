<template>
  <v-card flat>
    <v-card-title>115 离线任务与历史</v-card-title>
    <v-card-actions>
      <v-btn variant="outlined" :disabled="busy" @click="load(true)">刷新状态</v-btn>
      <v-btn color="primary" :disabled="busy" @click="sync">检查订阅</v-btn>
    </v-card-actions>
    <v-alert v-if="message" :type="error ? 'error' : 'info'">{{ message }}</v-alert>
    <v-progress-linear v-if="busy" indeterminate />
    <v-list v-if="rows.length">
      <v-list-item
        v-for="row in rows"
        :key="row.record_id"
        :title="row.title"
        :subtitle="
          [row.time, row.path, row.episodes?.length ? '集数 ' + row.episodes.join(', ') : '']
            .filter(Boolean)
            .join(' · ')
        ">
        <template #append>
          <v-chip size="small">{{ states[row.status] || row.status || "旧版记录" }}</v-chip>
          <v-btn v-if="row.retryable" :disabled="busy" @click="retry(row)">重试</v-btn>
        </template>
      </v-list-item>
    </v-list>
    <v-card-text v-else-if="!busy && !error">暂无离线历史。</v-card-text>
  </v-card>
</template>
<script setup>
import { onMounted, onUnmounted, ref } from "vue"
import { usePlugin } from "../api/usePlugin"

const props = defineProps({ api: [Object, Function], pluginId: String })
const { api, busy, message, error, run } = usePlugin(props)
const rows = ref([])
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
async function retry(row) {
  const result = await run(() => api.post("history/retry", { record_id: row.record_id }))
  if (result) {
    await load()
    message.value = result.message
  }
}
onMounted(() => {
  load()
  timer = setInterval(() => load(), 60000)
})
onUnmounted(() => clearInterval(timer))
</script>
