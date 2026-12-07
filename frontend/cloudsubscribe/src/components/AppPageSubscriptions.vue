<template>
  <v-card flat class="border rounded-lg" title="动漫订阅搜索">
    <v-card-text>
      <v-form @submit.prevent="search(false)">
        <v-autocomplete
          v-model="selected"
          :items="subscriptions"
          :disabled="busy"
          label="MoviePilot 订阅"
          no-data-text="没有可搜索的电影或剧集订阅"
          clearable
          @update:model-value="clearResults" />
        <v-btn color="primary" type="submit" :disabled="busy || !selected">搜索</v-btn>
        <v-btn v-if="sources.length && sources.length < 3 && !includeExtra" class="ms-2"
          :disabled="busy" @click="search(true)">搜索全部渠道</v-btn>
      </v-form>
      <v-progress-linear v-if="busy" indeterminate class="mt-3" />
      <v-alert v-if="message" class="mt-3" :type="error ? 'error' : 'info'">{{ message }}</v-alert>
      <p v-if="sources.length" class="text-body-2 mt-3">搜索渠道 · {{ sources.join('、') }}</p>
      <p v-if="searched && !rows.length" class="mt-3">没有找到匹配的磁力资源。</p>
      <v-list v-if="rows.length" class="my-3 border rounded-lg">
        <v-list-item v-for="row in rows" :key="row.url" :title="row.title"
          :subtitle="[row.source, row.matched_episodes.length && '第 ' + row.matched_episodes.join('、') + ' 集'].filter(Boolean).join(' · ')">
          <template #append>
            <v-btn color="primary" variant="tonal" :disabled="busy" @click="submit(row.url)">离线到 115</v-btn>
          </template>
        </v-list-item>
      </v-list>
    </v-card-text>
  </v-card>
</template>

<script setup>
import { onMounted, ref } from "vue"
import { usePlugin } from "../api/usePlugin"

const props = defineProps({ api: [Object, Function], pluginId: String })
const { api, busy, message, error, run } = usePlugin(props)
const subscriptions = ref([])
const selected = ref(null)
const rows = ref([])
const sources = ref([])
const searched = ref(false)
const includeExtra = ref(false)

onMounted(async () => {
  await run(async () => {
    const response = await props.api.get("subscribe/")
    const items = Array.isArray(response) ? response : response?.data
    if (!Array.isArray(items)) throw new Error("无法读取 MoviePilot 订阅")
    subscriptions.value = items
      .filter((item) => ["电影", "电视剧"].includes(item.type) && ["", "N", "R"].includes(item.state || ""))
      .map((item) => ({
        value: item.id,
        title: [item.name, item.year, item.season != null && `第 ${item.season} 季`].filter((part) => part).join(" · "),
      }))
  })
})

function clearResults() {
  rows.value = []
  sources.value = []
  searched.value = false
  includeExtra.value = false
  message.value = ""
  error.value = false
}

async function search(extra) {
  clearResults()
  includeExtra.value = extra
  const result = await run(() => api.post("subscription/search", {
    subscribe_id: selected.value, include_extra: extra,
  }))
  if (result) {
    rows.value = result.data
    sources.value = result.sources
    searched.value = true
  }
}

function submit(url) {
  return run(() => api.post("subscription/search", {
    subscribe_id: selected.value, include_extra: includeExtra.value, url,
  }))
}
</script>
