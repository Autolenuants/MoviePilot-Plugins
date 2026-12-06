<template>
  <v-card flat class="border rounded-lg">
    <v-card-title class="d-flex align-center ga-2 bg-primary-lighten-5">
      <v-icon icon="mdi-cloud-search-outline" color="primary" />
      动漫磁力搜索
    </v-card-title>
    <v-card-text>
      <v-form @submit.prevent="search">
        <v-text-field v-model="keyword" label="作品名" />
        <v-row>
          <v-col><v-select v-model="kind" label="类型" :items="types" /></v-col>
          <v-col v-if="kind !== 'movie'">
            <v-text-field v-model.number="season" type="number" min="0" label="季号" />
          </v-col>
        </v-row>
        <v-btn color="primary" type="submit" :disabled="busy || !keyword.trim()">搜索</v-btn>
      </v-form>
      <v-list v-if="rows.length" class="my-3 border rounded-lg">
        <v-list-item v-for="row in rows" :key="row.url" :title="row.title" :subtitle="row.source">
          <template #prepend>
            <v-avatar color="primary" variant="tonal" size="32"><v-icon icon="mdi-magnet" /></v-avatar>
          </template>
          <template #append>
            <v-btn color="primary" variant="tonal" :disabled="busy" @click="submit(row)">离线到 115</v-btn>
          </template>
        </v-list-item>
      </v-list>
      <p v-if="searched && !rows.length">没有找到匹配的磁力资源。</p>
      <v-divider class="my-4" />
      <v-select v-model="manualProfile" label="手动磁力保存到" :items="types" />
      <v-textarea v-model="links" label="手动提交磁力，每行一个链接" rows="2" />
      <v-btn :disabled="busy || !links.trim()" @click="manual">提交到 115</v-btn>
      <v-progress-linear v-if="busy" indeterminate class="mt-3" />
      <v-alert v-if="message" class="mt-3" :type="error ? 'error' : 'info'">{{ message }}</v-alert>
    </v-card-text>
  </v-card>
</template>
<script setup>
import { ref } from "vue"
import { usePlugin } from "../api/usePlugin"

const props = defineProps({ api: [Object, Function], pluginId: String })
const { api, busy, message, error, run } = usePlugin(props)
const keyword = ref(""),
  kind = ref("airing"),
  season = ref(1),
  manualProfile = ref("airing"),
  links = ref("")
const types = [
  { title: "新番", value: "airing" },
  { title: "完结剧集", value: "finished" },
  { title: "剧场版", value: "movie" },
]
const rows = ref([]),
  searched = ref(false)
async function search() {
  rows.value = []
  searched.value = false
  const result = await run(() =>
    api.post("resource/search_resources", {
      keyword: keyword.value,
      season: season.value,
      profile: kind.value,
      media_type: kind.value === "movie" ? "movie" : "tv",
    }),
  )
  if (result) {
    rows.value = result.data
    searched.value = true
  }
}
function submit(row) {
  return run(() =>
    api.post("sync/manual", {
      resources: [{ url: row.url, title: row.title, source: row.source, profile: row.profile }],
    }),
  )
}
async function manual() {
  const result = await run(() =>
    api.post("sync/manual", {
      profile: manualProfile.value,
      resource_links: links.value
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean),
    }),
  )
  if (result?.success) links.value = ""
}
</script>
