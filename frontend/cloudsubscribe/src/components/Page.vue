<template>
  <v-tabs v-model="tab">
    <v-tab value="history">离线任务</v-tab>
    <v-tab value="search">搜索与提交</v-tab>
  </v-tabs>
  <Dashboard v-if="tab === 'history'" v-bind="$attrs" />
  <AppPageResource v-else v-bind="$attrs" />
</template>
<script setup>
import { ref } from "vue"
import Dashboard from "./Dashboard.vue"
import AppPageResource from "./AppPageResource.vue"
defineOptions({ inheritAttrs: false })
const tab = ref("history")
</script>
