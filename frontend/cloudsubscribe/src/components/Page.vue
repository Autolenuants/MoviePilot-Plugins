<template>
  <div class="cloud-subscribe-page">
    <v-card flat class="border rounded page-shell">
      <v-card-title class="page-header d-flex align-center ga-1 px-3 py-2 bg-primary-lighten-5">
        <v-icon icon="mdi-cloud-sync-outline" color="primary" size="small" class="mr-1" />
        <span class="page-title text-subtitle-1">115动漫离线助手</span>
        <v-spacer />
        <v-btn
          class="header-action"
          variant="text"
          size="small"
          prepend-icon="mdi-cog-outline"
          title="配置"
          @click="emit('switch')">
          配置
        </v-btn>
        <v-btn
          class="header-action"
          variant="text"
          size="small"
          prepend-icon="mdi-close"
          title="关闭"
          @click="emit('close')">
          关闭
        </v-btn>
      </v-card-title>
      <v-tabs v-model="tab" color="primary" class="border-b" grow>
        <v-tab value="history" prepend-icon="mdi-history">离线任务</v-tab>
        <v-tab value="search" prepend-icon="mdi-magnify">搜索与提交</v-tab>
      </v-tabs>
      <Dashboard v-if="tab === 'history'" v-bind="$attrs" />
      <AppPageResource v-else v-bind="$attrs" />
    </v-card>
  </div>
</template>
<script setup>
import { ref } from "vue"
import Dashboard from "./Dashboard.vue"
import AppPageResource from "./AppPageResource.vue"
defineOptions({ inheritAttrs: false })
const emit = defineEmits(["switch", "close"])
const tab = ref("history")
</script>

<style scoped>
.page-shell {
  overflow: hidden;
  border-radius: 14px !important;
}
.page-header {
  background: rgba(var(--v-theme-primary), 0.08);
  min-height: 52px;
}
.page-title {
  font-weight: 700;
}
</style>
