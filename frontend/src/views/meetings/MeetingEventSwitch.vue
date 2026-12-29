<script setup lang="ts">
import { computed, ref, watch, nextTick } from 'vue'

type EventRow = {
  id: number
  level?: string | null
  jira_key?: string | null
  title: string
  done: number
  total: number
  overdue: number
}

const props = defineProps<{
  events: EventRow[]
  selected: number | null
  inProject: boolean
  busy: boolean
  invalid: boolean
}>()
const emit = defineEmits<{
  (e: 'select', id: number): void
  (e: 'scope'): void
  (e: 'summary'): void
}>()
const expanded = ref(false)
const list = ref<HTMLElement | null>(null)
const limit = 4
const displayed = computed(() => {
  if (expanded.value || props.events.length <= limit) return props.events
  const first = props.events.slice(0, limit)
  const active = props.events.find(ev => ev.id === props.selected)
  if (active && !first.includes(active)) first[limit - 1] = active
  return first
})
const overdue = computed(() => props.events.filter(row => row.overdue > 0).length)
watch(() => props.inProject, () => { expanded.value = false })
watch(() => props.events.length, n => { if (n <= limit) expanded.value = false })
async function toggleList() {
  expanded.value = !expanded.value
  await nextTick()
  const current = list.value?.querySelector<HTMLElement>('[aria-pressed="true"]')
  if (current && list.value && expanded.value) {
    list.value.scrollTop = current.offsetTop - list.value.clientHeight / 2 + current.offsetHeight / 2
  }
}
</script>
<template>
  <div class="event-switch">
    <div class="switch-head">
      <div class="switch-heading">
        <h3>{{ inProject ? '项目全部事件' : '本场事件' }}</h3>
        <span class="count">{{ events.length }} 起</span>
        <span v-if="invalid && !inProject" class="t-warning">原指定事件已失效</span>
        <span v-else-if="overdue" class="late-summary">{{ overdue }} 起整改逾期</span>
      </div>
      <div class="switch-links">
        <button v-if="events.length > limit" type="button" :aria-expanded="expanded" @click="toggleList">
          {{ expanded ? '收起至 4 起' : '查看全部 ' + events.length + ' 起' }}
          <span aria-hidden="true">{{ expanded ? '▴' : '▾' }}</span>
        </button>
        <button type="button" @click="emit('summary')">本场摘要</button>
        <button type="button" :disabled="busy" @click="emit('scope')">
          {{ busy ? '加载中…' : inProject ? '返回本场事件' : '查看项目全部事件' }}
        </button>
      </div>
    </div>
    <div v-if="events.length" ref="list" class="switch-list" :class="{ long:expanded }" role="group" aria-label="切换事件">
      <button v-for="ev in displayed" :key="ev.id" type="button" class="event-entry"
              :aria-pressed="ev.id === selected" :title="ev.title" @click="emit('select',ev.id)">
        <span v-if="ev.level" class="level" :class="{ severe: ['P1','P2'].includes(ev.level) }">{{ ev.level }}</span>
        <span class="event-no">{{ ev.jira_key || 'INC-' + ev.id }}</span>
        <span class="event-label">{{ ev.title }}</span>
        <span v-if="ev.overdue" class="late">逾期 {{ ev.overdue }}</span>
        <span class="counts" :class="{ complete:ev.total && ev.done===ev.total }">
          {{ ev.total ? (ev.done === ev.total ? '完成 ' : '整改 ') + ev.done + '/' + ev.total : '暂无待办' }}
        </span>
      </button>
    </div>
  </div>
</template>
<style scoped>
.switch-head,.switch-heading,.switch-links,.event-entry { display:flex;align-items:center; }
.switch-head { justify-content:space-between;flex-wrap:wrap;gap:6px 18px;margin-bottom:10px; }
.switch-heading { gap:9px; }
.switch-heading h3 { font-size:var(--fs-base,14px);line-height:22px;font-weight:650;margin:0;color:var(--text-1); }
.count,.late-summary,.switch-links,.counts,.late,.level { font-size:var(--fs-xs);font-variant-numeric:tabular-nums; }
.count { color:var(--primary-active);background:var(--primary-bg);border-radius:5px;padding:1px 6px;font-weight:600; }
.late-summary {color:#b74920;}
.switch-links button { cursor:pointer; background:transparent;color:var(--primary-active);padding:3px 2px;border:0;font:inherit;white-space:nowrap; }
.switch-links button:hover {text-decoration:underline;}
.switch-links button + button { margin-left:12px;padding-left:14px;position:relative; }
.switch-links button + button::before { content:'';position:absolute;height:12px;left:0;top:50%;transform:translateY(-50%);border-left:1px solid var(--border); }
.switch-links button:disabled { opacity:.65;cursor:wait; }
.switch-list { display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px 10px;position:relative; }
.switch-list.long { max-height:276px;overflow-y:auto;padding:2px; }
.event-entry { min-width:0;min-height:40px;padding:6px 10px;gap:8px;cursor:pointer;border:1px solid var(--border-2);border-radius:7px;background:var(--bg-card);color:var(--text-1);font:inherit;font-size:var(--fs-sm);text-align:left;line-height:1.5; }
.event-entry:only-child {grid-column:1/-1;}
.event-entry:hover { background:var(--bg-page);border-color:#a9c9f5; }
.event-entry[aria-pressed=true] { border-color:var(--primary);background:#eef6ff;box-shadow:inset 3px 0 var(--primary); }
.event-entry[aria-pressed=true] .event-label { color:#123e70;font-weight:600; }
.event-entry:focus-visible,.switch-links button:focus-visible { outline:2px solid var(--primary);outline-offset:1px; }
.event-no { color:var(--primary-active);font:600 var(--fs-xs)/1.5 ui-monospace,Menlo,monospace;white-space:nowrap;max-width:32%;overflow:hidden;text-overflow:ellipsis; }
.event-label { flex:1;white-space:nowrap;text-overflow:ellipsis;overflow:hidden; }
.counts { color:var(--text-2);white-space:nowrap; }
.counts.complete { color:#117649; }
.late,.level { border-radius:4px;padding:1px 5px;white-space:nowrap; }
.level { color:#955700;background:#fff5dc; }
.severe,.late { color:#b32824;background:#fff0ee; }
@media(max-width:1350px) { .event-entry {gap:5px;padding-inline:7px;} .switch-list {column-gap:7px;} }
</style>
