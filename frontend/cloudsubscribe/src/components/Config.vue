<template>
  <v-card flat class="border rounded-lg">
    <v-card-title class="d-flex align-center ga-2 bg-primary-lighten-5">
      <v-icon color="primary" icon="mdi-tune-variant" />
      115动漫离线助手设置
    </v-card-title>
    <v-tabs v-model="panel" color="primary" grow>
      <v-tab value="drive" prepend-icon="mdi-cloud-outline">115 网盘</v-tab>
      <v-tab value="subscriptions" prepend-icon="mdi-calendar-sync">订阅</v-tab>
      <v-tab value="filters" prepend-icon="mdi-filter-outline">过滤规则</v-tab>
    </v-tabs>
    <v-card-text v-if="loaded" class="settings-fields">
      <section v-show="panel === 'drive'">
        <v-switch v-model="config.enabled" label="启用插件" color="primary" />
        <v-switch
          v-model="config.reuse_strmhelper_cookie"
          label="复用 115 网盘 STRM 助手的 Cookie"
          hint="开启后，请在 STRM 助手中登录或更新 Cookie"
          persistent-hint
          color="primary" />
        <template v-if="!config.reuse_strmhelper_cookie">
          <v-text-field v-model="config.cookies" label="115 Cookie" type="password" autocomplete="off" />
          <v-btn variant="outlined" :disabled="busy" @click="startQr">扫码登录</v-btn>
          <div v-if="qr" class="my-3">
            <img :src="qr.qrcode" alt="使用 115 客户端扫描登录" width="180" />
            <v-btn :disabled="busy" @click="checkQr">检查扫码状态</v-btn>
          </div>
        </template>
        <v-switch v-model="config.organize_after_transfer" label="离线完成后整理到媒体库" color="primary" />
        <v-select v-model="profile" label="目录类型" :items="profileItems" />
        <v-text-field
          class="mt-4"
          v-model="active.p115_transfer_path"
          label="115 离线保存目录"
          hint="提交任务时自动创建缺少的目录"
          persistent-hint />
        <v-btn :disabled="busy" @click="browse(active.p115_transfer_path)">浏览已保存账号的目录</v-btn>
        <v-text-field
          v-model="active.p115_media_path"
          label="115 媒体库目录"
          hint="在此目录下按 MoviePilot 的分类和重命名模板整理"
          persistent-hint />
        <v-list v-if="dirs">
          <v-list-item title="上一级" @click="browse(parent)" />
          <v-list-item v-for="dir in dirs" :key="dir.path" :title="dir.name" @click="browse(dir.path)" />
        </v-list>
      </section>
      <section v-show="panel === 'subscriptions'">
        <v-text-field class="mt-4" v-model="config.cron" label="订阅检索 Cron" />
        <v-select
          v-model="config.subscribe_filter_mode"
          label="订阅范围"
          :items="[
            { title: '排除指定订阅', value: 'exclude' },
            { title: '仅指定订阅', value: 'include' },
          ]" />
        <v-combobox v-model="config[idField]" label="订阅 ID" multiple chips closable-chips />
        <v-select
          v-model="config.takeover_policy"
          label="MP 订阅下载接管"
          :items="takeoverPolicies"
          hint="只影响订阅范围内的动漫；手动下载继续使用 MP 下载器。"
          persistent-hint />
        <details>
          <summary>按订阅 ID 指定接管策略</summary>
          <div class="regex-fields">
            <v-combobox v-model="config.takeover_only_ids" label="仅用 115 的订阅 ID" multiple chips closable-chips />
            <v-combobox
              v-model="config.takeover_fallback_ids"
              label="115 优先、MP 兜底的订阅 ID"
              multiple
              chips
              closable-chips />
          </div>
        </details>
        <v-combobox
          v-model="config.finished_subscription_ids"
          label="指定为完结的订阅 ID"
          multiple
          chips
          closable-chips />
        <v-combobox
          v-model="config.airing_subscription_ids"
          label="指定为新番的订阅 ID"
          multiple
          chips
          closable-chips />
        <v-switch v-model="config.auto_subscribe_enabled" label="启用榜单自动订阅" />
        <template v-if="config.auto_subscribe_enabled">
          <v-text-field v-model="config.auto_subscribe_cron" label="榜单订阅 Cron" />
          <v-checkbox
            v-for="name in rankings"
            :key="name"
            v-model="config['auto_subscribe_' + name + '_enabled']"
            :label="name"
            density="compact"
            hide-details />
        </template>
      </section>
      <section v-show="panel === 'filters'">
        <v-select v-model="profile" label="选源规则" :items="profileItems" />
        <p>{{ strategy[profile] }}</p>
        <GroupRules :key="profile" :config="active" :presets="groups" />
        <details>
          <summary>通用过滤正则</summary>
          <div class="regex-fields">
            <v-text-field v-for="[key, label] in filters" :key="key" v-model="active[key]" :label="label" />
          </div>
        </details>
      </section>
    </v-card-text>
    <v-alert v-if="message" :type="error ? 'error' : 'info'">{{ message }}</v-alert>
    <v-card-actions>
      <v-btn color="primary" :disabled="!loaded || busy" @click="run(() => api.post('config/save', config))">
        保存
      </v-btn>
      <v-btn @click="$emit('close')">关闭</v-btn>
    </v-card-actions>
  </v-card>
</template>

<script setup>
import { computed, onMounted, ref, watch } from "vue"
import GroupRules from "./GroupRules.vue"
import { usePlugin } from "../api/usePlugin"

const props = defineProps({ api: [Object, Function], pluginId: String })
defineEmits(["close"])
const { api, busy, message, error, run } = usePlugin(props)
const panel = ref("drive")
const config = ref({})
const groups = ref([])
const profile = ref("airing")
const profileItems = [
  { title: "新番", value: "airing" },
  { title: "完结剧集", value: "finished" },
  { title: "剧场版", value: "movie" },
]
const strategy = {
  airing: "同一订阅、同一季沿用首次受理的发布组。该组暂未更新时继续等待。",
  finished: "只选择集号覆盖订阅整季的合集。",
  movie: "按剧场版规则搜索电影资源。",
}
const active = computed(() => (profile.value === "airing" ? config.value : config.value.profiles[profile.value]))
watch(profile, () => {
  dirs.value = null
})
const rankings = ["mikan", "bangumi", "anilist", "tmdb", "douban", "maoyan", "netflix"]
const filters = [
  ["exclude_re", "排除规则"],
  ["no_subs_re", "无字幕规则"],
  ["chinese_re", "中文字幕规则"],
]
const takeoverPolicies = [
  { title: "关闭接管", value: "off" },
  { title: "仅用 115，缺源时等待", value: "only" },
  { title: "115 优先，MP 兜底", value: "fallback" },
]
const loaded = ref(false)
const dirs = ref(null)
const qr = ref(null)
const idField = computed(() =>
  config.value.subscribe_filter_mode === "include" ? "include_subscribes" : "exclude_subscribes",
)
const parent = computed(() => active.value.p115_transfer_path.split("/").slice(0, -1).join("/") || "/")
onMounted(async () => {
  const result = await run(() => api.get("config/load"))
  if (result) {
    config.value = result.data
    groups.value = result.groups
    loaded.value = true
  }
})
async function browse(path) {
  const selection = profile.value
  const result = await run(() => api.get("cloud/directories", { params: { path: path || "/" } }))
  if (result && selection === profile.value) {
    dirs.value = result.data
    active.value.p115_transfer_path = path || "/"
  }
}
async function startQr() {
  const result = await run(() => api.get("qrcode"))
  if (result) qr.value = result.data
}
async function checkQr() {
  const { uid, time, sign, client_type } = qr.value
  const result = await run(() => api.post("qrcode/check", { uid, time, sign, client_type }))
  if (result?.data?.cookie) {
    config.value.cookies = result.data.cookie
    qr.value = null
    message.value = "登录成功，保存后生效"
  }
}
</script>

<style scoped>
.settings-fields section {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 20px;
  padding-block: 12px;
}
.settings-fields section > .v-btn {
  justify-self: start;
}
.regex-fields {
  display: grid;
  gap: 16px;
  margin-top: 18px;
}
summary {
  cursor: pointer;
  font-weight: 600;
}
</style>
