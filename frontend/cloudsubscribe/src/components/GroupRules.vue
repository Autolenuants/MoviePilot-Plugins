<template>
  <div class="rules">
    <h3>搜索平台</h3>
    <p>同等集数匹配和字幕组优先级下，排在前面的平台优先。</p>
    <div class="platforms">
      <div
        v-for="(id, index) in platformIds"
        :key="id"
        class="platform"
        :draggable="enabled(id)"
        @dragstart="start($event, 'platform', id)"
        @dragend="drag = null"
        @dragover.prevent
        @drop.prevent="dropPlatform(id)">
        <span class="rank">{{ enabled(id) ? index + 1 : "–" }}</span>
        <label>
          <input
            type="checkbox"
            :checked="enabled(id)"
            :disabled="enabled(id) && config.search_source_order.length === 1"
            @change="togglePlatform(id)" />
          {{ platforms[id] }}
        </label>
        <div v-if="enabled(id)" class="arrows">
          <button
            type="button"
            :disabled="index === 0"
            :aria-label="platforms[id] + ' 上移'"
            @click="shiftPlatform(index, -1)">
            ↑
          </button>
          <button
            type="button"
            :disabled="index === config.search_source_order.length - 1"
            :aria-label="platforms[id] + ' 下移'"
            @click="shiftPlatform(index, 1)">
            ↓
          </button>
        </div>
      </div>
    </div>
    <h3>字幕组</h3>
    <p>拖动胶囊，或点选后移动。优先名单从左到右排序，联合署名命中排除名单时直接跳过。</p>
    <div class="zones">
      <div
        v-for="zone in zones"
        :key="zone.key"
        class="zone"
        :class="[zone.key, { over: hover === zone.key && drag?.kind === 'group' }]"
        @dragover.prevent="hover = zone.key"
        @dragleave="hover = ''"
        @drop.prevent="dropGroup(zone.key)">
        <div class="zone-title">
          <v-icon :icon="zone.icon" size="18" />
          <strong>{{ zone.title }}</strong>
          <small>{{ lists[zone.key].length }}</small>
        </div>
        <input
          v-if="zone.key === 'pool'"
          v-model="query"
          type="search"
          aria-label="搜索候选字幕组"
          placeholder="搜索候选字幕组或别名"
          class="search" />
        <div class="chips">
          <div
            v-for="group in shown(zone.key)"
            :key="group.value"
            class="chip"
            draggable="true"
            :class="{ selected: selected === group.value }"
            @dragstart="start($event, 'group', group.value)"
            @dragend="endDrag"
            @dragover.prevent
            @drop.stop.prevent="dropGroup(zone.key, group.value)">
            <button type="button" :aria-pressed="selected === group.value" @click="select(group.value)">
              <small v-if="zone.key === 'fansub_order'">{{ config.fansub_order.indexOf(group.value) + 1 }}</small>
              {{ group.title }}
            </button>
            <button type="button" class="remove" :aria-label="'移除' + group.title" @click="remove(group, zone.key)">
              ×
            </button>
          </div>
          <button
            v-if="zone.key === 'pool'"
            class="plus"
            type="button"
            @click="toggleAdd">
            ＋ 自定义
          </button>
          <span v-else-if="!lists[zone.key].length" class="empty">拖入字幕组</span>
        </div>
        <div v-if="selected && lists[zone.key].some((g) => g.value === selected)" class="actions">
          <strong>{{ all.find((g) => g.value === selected)?.title }}</strong>
          <button
            v-for="z in zones.filter((z) => z.key !== zone.key)"
            :key="z.key"
            type="button"
            @click="move(selected, z.key)">
            移至{{ z.title }}
          </button>
          <template v-if="zone.key === 'fansub_order'">
            <button type="button" :disabled="config.fansub_order[0] === selected" @click="shiftGroup(-1)">前移</button>
            <button type="button" :disabled="config.fansub_order.at(-1) === selected" @click="shiftGroup(1)">
              后移
            </button>
          </template>
          <button type="button" @click="selected = ''">完成</button>
        </div>
        <div v-if="adding && zone.key === 'pool'" class="add-form">
          <label>
            名称
            <input v-model.trim="name" placeholder="例如：自选字幕组" />
          </label>
          <label>
            匹配正则
            <input v-model.trim="pattern" placeholder="例如：自选字幕组|MySub" @keydown.enter.prevent="add" />
          </label>
          <span v-if="formError" role="alert">{{ formError }}</span>
          <div class="actions">
            <button type="button" @click="add">添加</button>
            <button type="button" @click="adding = false">取消</button>
          </div>
        </div>
        <details v-if="zone.key === 'pool' && hidden.length" class="restore">
          <summary>恢复已移除的预设（{{ hidden.length }}）</summary>
          <button
            v-for="g in hidden"
            :key="g.value"
            type="button"
            @click="config.hidden_groups = config.hidden_groups.filter((v) => v !== g.value)">
            ＋ {{ g.title }}
          </button>
        </details>
      </div>
    </div>
  </div>
</template>
<script setup>
import { computed, ref } from "vue"
const props = defineProps({ config: { type: Object, required: true }, presets: { type: Array, required: true } })
const platforms = { mikan: "Mikan 蜜柑计划", animegarden: "AnimeGarden", anibt: "AniBT" }
const zones = [
  { key: "fansub_order", title: "优先名单", icon: "mdi-sort-ascending" },
  { key: "fansub_block", title: "排除名单", icon: "mdi-cancel" },
  { key: "pool", title: "候选篮", icon: "mdi-basket-outline" },
]
const query = ref(""),
  selected = ref(""),
  drag = ref(null),
  hover = ref("")
const adding = ref(false),
  name = ref(""),
  pattern = ref(""),
  formError = ref("")
const all = computed(() => [...props.presets, ...props.config.custom_groups])
const hidden = computed(() => props.presets.filter((g) => props.config.hidden_groups.includes(g.value)))
const lists = computed(() => {
  const byValue = new Map(all.value.map((g) => [g.value, g]))
  const { fansub_order, fansub_block, hidden_groups } = props.config
  const assigned = new Set([...fansub_order, ...fansub_block, ...hidden_groups])
  return {
    fansub_order: fansub_order.map((v) => byValue.get(v)).filter(Boolean),
    fansub_block: fansub_block.map((v) => byValue.get(v)).filter(Boolean),
    pool: all.value.filter((g) => !assigned.has(g.value)),
  }
})
function shown(zone) {
  if (zone !== "pool") return lists.value[zone]
  const q = query.value.trim().toLowerCase()
  return lists.value.pool.filter((g) => (g.title + " " + g.value).toLowerCase().includes(q))
}
function select(v) {
  selected.value = selected.value === v ? "" : v
}
function start(e, kind, v) {
  drag.value = { kind, v }
  e.dataTransfer.effectAllowed = "move"
  e.dataTransfer.setData("text/plain", v)
}
function endDrag() {
  drag.value = null
  hover.value = ""
}
function move(v, zone, before) {
  if (!v || before === v) return
  for (const key of ["fansub_order", "fansub_block"]) props.config[key] = props.config[key].filter((x) => x !== v)
  if (zone !== "pool") {
    const list = props.config[zone],
      index = list.indexOf(before)
    list.splice(index < 0 ? list.length : index, 0, v)
  }
}
function dropGroup(zone, before) {
  if (drag.value?.kind === "group") move(drag.value.v, zone, before)
  endDrag()
}
function shift(list, index, amount) {
  const [v] = list.splice(index, 1)
  list.splice(index + amount, 0, v)
}
function shiftGroup(amount) {
  const list = props.config.fansub_order
  shift(list, list.indexOf(selected.value), amount)
}
function remove(group, zone) {
  selected.value = ""
  if (zone !== "pool") return move(group.value, "pool")
  if (props.presets.some((g) => g.value === group.value)) props.config.hidden_groups.push(group.value)
  else props.config.custom_groups = props.config.custom_groups.filter((g) => g.value !== group.value)
}
function toggleAdd() {
  adding.value = !adding.value
  formError.value = ""
}
function add() {
  if (!name.value || !pattern.value) {
    formError.value = "请输入名称和匹配正则"
    return
  }
  if (all.value.some((g) => g.title === name.value || g.value === pattern.value)) {
    formError.value = "已有相同的名称或正则"
    return
  }
  props.config.custom_groups.push({ title: name.value, value: pattern.value })
  selected.value = pattern.value
  name.value = pattern.value = query.value = formError.value = ""
  adding.value = false
}
const enabled = (id) => props.config.search_source_order.includes(id)
const platformIds = computed(() => [
  ...props.config.search_source_order,
  ...Object.keys(platforms).filter((id) => !enabled(id)),
])
function togglePlatform(id) {
  const list = props.config.search_source_order
  if (!enabled(id)) list.push(id)
  else if (list.length > 1) list.splice(list.indexOf(id), 1)
}
function shiftPlatform(i, n) {
  shift(props.config.search_source_order, i, n)
}
function dropPlatform(id) {
  if (drag.value?.kind === "platform" && enabled(id)) {
    const list = props.config.search_source_order,
      i = list.indexOf(drag.value.v)
    shift(list, i, list.indexOf(id) - i)
  }
  endDrag()
}
</script>
<style scoped>
.rules {
  display: grid;
  gap: 10px;
  color: rgb(var(--v-theme-on-surface));
}
.rules h3 {
  font-size: 1.05rem;
  margin: 0;
}
.rules p,
.empty {
  font-size: 0.84rem;
  opacity: 0.72;
  margin: 0;
}
.platforms {
  display: grid;
  gap: 4px;
  margin-bottom: 12px;
}
.platform {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 3px 10px;
  min-height: 38px;
  border-bottom: 1px solid rgba(var(--v-theme-on-surface), 0.12);
}
.rank,
.chip small {
  font-variant-numeric: tabular-nums;
  opacity: 0.7;
}
.platform label {
  flex: 1;
}
.platform input {
  accent-color: rgb(var(--v-theme-primary));
  margin-right: 6px;
}
.arrows button,
.actions button,
.restore button {
  border-radius: 6px;
  padding: 4px 9px;
  color: rgb(var(--v-theme-primary));
  min-height: 32px;
}
button:disabled {
  opacity: 0.3;
}
.zones {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
.zone {
  min-width: 0;
  border-radius: 12px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.18);
  padding: 12px;
}
.zone-title,
.chips,
.actions {
  display: flex;
  align-items: center;
  gap: 7px;
}
.zone-title {
  margin-bottom: 10px;
}
.zone-title small {
  opacity: 0.65;
}
.fansub_order .zone-title {
  color: rgb(var(--v-theme-primary));
}
.fansub_block .zone-title {
  color: rgb(var(--v-theme-error));
}
.pool {
  grid-column: 1/-1;
}
.chips,
.actions {
  flex-wrap: wrap;
}
.chip,
.plus {
  border-radius: 20px;
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  background: rgba(var(--v-theme-on-surface), 0.065);
}
.chip button {
  padding: 5px 3px 5px 10px;
  overflow-wrap: anywhere;
  text-align: left;
}
.chip small {
  margin-right: 5px;
}
.chip .remove {
  padding: 5px 8px;
  opacity: 0.7;
}
.fansub_order .chip {
  background: rgba(var(--v-theme-primary), 0.11);
}
.fansub_block .chip {
  background: rgba(var(--v-theme-error), 0.09);
}
.selected,
.over {
  outline: 2px solid rgb(var(--v-theme-primary));
}
.plus {
  padding: 5px 12px;
  border: 1px dashed currentColor;
  background: transparent;
  color: rgb(var(--v-theme-primary));
}
.search,
.add-form input {
  width: 100%;
  padding: 7px 10px;
  border: 1px solid rgba(var(--v-theme-on-surface), 0.25);
  border-radius: 8px;
  color: inherit;
}
.search {
  margin-bottom: 10px;
}
.actions,
.add-form,
.restore {
  margin-top: 12px;
}
.actions {
  font-size: 0.85rem;
}
.add-form {
  display: grid;
  gap: 8px;
}
.add-form label {
  display: grid;
  gap: 4px;
}
.add-form span {
  color: rgb(var(--v-theme-error));
}
@media (max-width: 600px) {
  .zones {
    grid-template-columns: 1fr;
  }
  .chip button,
  .chip .remove,
  .plus {
    min-height: 36px;
  }
  .zone {
    padding: 10px;
  }
}
</style>
