<template>
  <v-card flat>
    <div class="pa-4"><StatsGrid :stats="stats" /></div>
    <v-card-actions>
      <v-btn variant="outlined" :disabled="busy" @click="load(true)">刷新状态</v-btn>
      <v-btn color="primary" :disabled="busy" @click="sync">检查订阅</v-btn>
    </v-card-actions>
    <v-alert v-if="message && !researchTask && !redownloadTask && !deleteTask" :type="error ? 'error' : 'info'">{{ message }}</v-alert>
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
          <div v-if="rowActions(row).length" class="history-actions">
            <v-tooltip v-for="action in rowActions(row)" :key="action.key" :text="action.label" location="top">
              <template #activator="{ props: tooltipProps }">
                <v-btn
                  v-bind="tooltipProps"
                  :aria-label="action.label"
                  :icon="action.icon"
                  :disabled="busy"
                  variant="text"
                  density="comfortable"
                  size="small"
                  @click="selectAction(row, action.key)" />
              </template>
            </v-tooltip>
          </div>
        </template>
      </v-list-item>
    </v-list>
    <v-card-text v-else-if="!busy && !error">暂无离线历史。</v-card-text>
    <v-dialog :model-value="Boolean(redownloadTask)" max-width="560" @update:model-value="closeRedownload">
      <v-card title="重新下载">
        <v-card-text>
          <p class="text-body-2 mb-3">{{ redownloadTask?.title }}</p>
          <v-select v-model="organizeProfile" label="整理目标目录" :items="organizeOptions" :disabled="busy" />
          <v-alert v-if="message" :type="error ? 'error' : 'info'">{{ message }}</v-alert>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn :disabled="busy" @click="closeRedownload(false)">取消</v-btn>
          <v-btn color="primary" :loading="busy" @click="redownload">重新下载</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
    <v-dialog :model-value="Boolean(deleteTask)" max-width="480" @update:model-value="closeDelete">
      <v-card title="删除下载记录">
        <v-card-text>
          <p class="mb-3">{{ deleteTask?.title }}</p>
          <p>仅删除插件里的这条记录。115 上的任务和文件会保留。</p>
          <v-alert v-if="message" class="mt-3" :type="error ? 'error' : 'info'">{{ message }}</v-alert>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn :disabled="busy" @click="closeDelete(false)">取消</v-btn>
          <v-btn color="error" :loading="busy" @click="deleteHistory">删除记录</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
    <v-dialog :model-value="Boolean(researchTask)" max-width="660" @update:model-value="closeResearch">
      <v-card title="重新搜寻">
        <v-card-text>
          <p class="text-body-2 mb-3">{{ researchTask?.title }}</p>
          <v-progress-linear v-if="busy" indeterminate />
          <v-alert v-if="message" :type="error ? 'error' : 'info'">{{ message }}</v-alert>
          <p v-if="researchSources.length" class="text-body-2 mb-3">搜索渠道 · {{ researchSources.join('、') }}</p>
          <v-select
            v-if="alternatives.length"
            v-model="organizeProfile"
            label="整理目标目录"
            :items="organizeOptions"
            :disabled="busy" />
          <v-list v-if="alternatives.length" density="compact" lines="two" class="border rounded-lg">
            <v-list-item
              v-for="row in alternatives"
              :key="row.target_index + ':' + row.url"
              :title="row.title"
              :subtitle="
                [row.source, row.matched_episodes.length && '匹配第 ' + row.matched_episodes.join('、') + ' 集']
                  .filter(Boolean)
                  .join(' · ')
              ">
              <template #append>
                <v-btn variant="tonal" size="small" :disabled="busy" @click="downloadAlternative(row)">
                  离线到 115
                </v-btn>
              </template>
            </v-list-item>
          </v-list>
          <p v-else-if="!busy && !error">没有找到覆盖原集数的其他资源，可用「重新下载」提交原磁力。</p>
        </v-card-text>
        <v-card-actions>
          <v-btn v-if="researchSources.length < 3 && !researchExtra" :disabled="busy"
            @click="research(researchTask, true)">搜索全部渠道</v-btn>
          <v-spacer />
          <v-btn variant="text" :disabled="busy" @click="closeResearch(false)">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </v-card>
</template>
<script setup>
import { computed, onMounted, onUnmounted, ref } from "vue"
import { usePlugin } from "../api/usePlugin"

import StatsGrid from "./dashboard/StatsGrid.vue"

const props = defineProps({ api: [Object, Function], pluginId: String })
const { api, busy, message, error, run } = usePlugin(props)
const rows = ref([])
const researchTask = ref(null)
const redownloadTask = ref(null)
const deleteTask = ref(null)
const alternatives = ref([])
const researchSources = ref([])
const researchExtra = ref(false)
const organizePaths = ref({})
const organizeProfile = ref("original")
const organizeOptions = computed(() => [
  { title: "沿用原任务设置", value: "original" },
  ...[
    ["airing", "新番"],
    ["finished", "完结剧集"],
    ["movie", "剧场版"],
  ]
    .filter(([value]) => organizePaths.value[value])
    .map(([value, label]) => ({ title: `${label} · ${organizePaths.value[value]}`, value })),
])

function selectAction(row, action) {
  organizeProfile.value = "original"
  if (action === "redownload") {
    message.value = ""
    error.value = false
    redownloadTask.value = row
  } else if (action === "research") {
    research(row)
  } else if (action === "delete") {
    message.value = ""
    error.value = false
    deleteTask.value = row
  } else {
    historyAction(row, action)
  }
}

function rowActions(row) {
  return [
    row.can_organize && { key: "organize", label: "手动整理", icon: "mdi-folder-move-outline" },
    row.can_clean && { key: "clean", label: "清理空目录", icon: "mdi-folder-remove-outline" },
    row.retry_organize && { key: "retry", label: "重试整理", icon: "mdi-folder-sync-outline" },
    row.retryable && !row.retry_organize && { key: "retry", label: "重试", icon: "mdi-refresh" },
    row.can_redownload && { key: "redownload", label: "重新下载", icon: "mdi-download-outline" },
    row.can_research && { key: "research", label: "重新搜寻", icon: "mdi-magnify" },
    row.can_delete && { key: "delete", label: "删除记录", icon: "mdi-delete-outline" },
  ].filter(Boolean)
}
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
  if (result) {
    rows.value = result.data
    organizePaths.value = result.organize_paths || {}
  }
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
function closeRedownload(open) {
  if (open || busy.value) return
  redownloadTask.value = null
  load()
}
async function redownload() {
  const result = await run(() =>
    api.post("history/redownload", {
      record_id: redownloadTask.value.record_id,
      organize_profile: organizeProfile.value === "original" ? null : organizeProfile.value,
    }),
  )
  if (result) {
    redownloadTask.value = null
    await load()
    message.value = result.message
  }
}
function closeDelete(open) {
  if (!open && !busy.value) deleteTask.value = null
}
async function deleteHistory() {
  const result = await run(() => api.post("history/delete", { record_id: deleteTask.value.record_id }))
  if (result) {
    closeDelete(false)
    await load()
    message.value = result.message
  }
}
async function research(row, includeExtra = false) {
  alternatives.value = []
  researchSources.value = []
  researchExtra.value = includeExtra
  researchTask.value = row
  const result = await run(() => api.post("history/research", { record_id: row.record_id, include_extra: includeExtra }))
  if (result) {
    alternatives.value = result.data
    researchSources.value = result.sources
  }
}
function closeResearch(open) {
  if (open || busy.value) return
  researchTask.value = null
  message.value = ""
  error.value = false
}
async function downloadAlternative(row) {
  const result = await run(() =>
    api.post("history/research", {
      record_id: researchTask.value.record_id,
      target_index: row.target_index,
      url: row.url,
      include_extra: researchExtra.value,
      organize_profile: organizeProfile.value === "original" ? null : organizeProfile.value,
    }),
  )
  if (result) {
    closeResearch(false)
    await load()
    message.value = result.message
  }
}
onMounted(() => {
  load()
  timer = setInterval(() => {
    if (!researchTask.value && !redownloadTask.value && !deleteTask.value) load()
  }, 60000)
})
onUnmounted(() => clearInterval(timer))
</script>

<style scoped>
.history-actions {
  display: flex;
  align-items: center;
  margin-inline-start: 4px;
}
</style>
