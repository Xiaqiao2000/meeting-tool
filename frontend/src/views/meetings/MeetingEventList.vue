<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import CompactPagination from '@/components/CompactPagination.vue'
import JiraStatus from '@/components/JiraStatus.vue'
import { useClientPagination } from '@/composables/useClientPagination'
import type { MeetingEvent } from '@/api/types'
import { formatDateTime, jiraFields } from '@/utils/format'
import { normalizeEventSystemText } from '@/utils/jiraActions'

const props = defineProps<{ events?: MeetingEvent[] }>()
const page = useClientPagination(computed(() => props.events ?? []), 8)
const openId = ref<number | null>(null)
const selected = computed(() => page.items.value.find(e => e.id === openId.value))
const tasks = computed(() =>
  (selected.value?.tasks ?? []).map(task => ({ ...task, ...jiraFields(task) }))
)
const taskPage = useClientPagination(tasks, 8)
watch([openId, page.page], () => taskPage.resetPage())

function eventSystemText(ev: Pick<MeetingEvent, 'system'>): string {
  return normalizeEventSystemText(ev.system)
}
</script>

<template>
  <section class="panel event-section">
    <h3 class="t-h3">本场事件 <span v-if="events" class="t-3 t-sm">{{ events.length }} 起</span></h3>
    <p v-if="!events" class="t-3">这场会议的历史快照未保存事件明细。</p>
    <p v-else-if="!events.length" class="t-3">本周期没有符合拉取条件的事件。</p>
    <article v-for="ev in page.items.value" :key="ev.id">
      <button class="event-row" type="button" :aria-expanded="openId === ev.id" @click="openId = openId === ev.id ? null : ev.id">
        <span class="event-name"><small v-if="ev.jira_key">{{ ev.jira_key }}</small><strong>{{ ev.title }}</strong></span>
        <span v-if="eventSystemText(ev)" class="tag tag-default event-system-tag">{{ eventSystemText(ev) }}</span>
        <span class="reasons"><span v-for="reason in ev.reasons" :key="reason" class="tag" :class="reason === '仍有逾期待办' ? 'tag-warning' : 'tag-default'">{{ reason }}</span></span>
        <span class="event-progress">整改待办 {{ ev.done }}/{{ ev.total }}</span>
        <span class="t-primary">{{ openId === ev.id ? '收起' : '展开' }}</span>
      </button>
      <div v-if="openId === ev.id" class="event-detail">
        <div class="t-sm t-2">发生时间 {{ ev.occurred_at ? formatDateTime(ev.occurred_at) : '待补录' }} · 负责人 {{ ev.owner_name || '待指派' }}<template v-if="eventSystemText(ev)"> · 所属系统 {{ eventSystemText(ev) }}</template></div>
        <div v-if="ev.affected_service || ev.handle_process" class="t-sm t-2">
          <span v-if="ev.affected_service">影响服务 {{ ev.affected_service }}</span>
          <p v-if="ev.handle_process">处置记录 {{ ev.handle_process }}</p>
        </div>
        <slot name="event-actions" :event="ev" />
        <dl><dt>短期方案</dt><dd>{{ ev.short_plan || '待填写' }}</dd><dt>长期方案</dt><dd>{{ ev.long_plan || '待填写' }}</dd></dl>
        <ul v-if="ev.tasks.length"><li v-for="t in taskPage.items.value" :key="t.id">
          <span class="t-3">{{ t.plan === 'short' ? '短期' : '长期' }}</span>
          {{ t.title }} · {{ t.assignee_name }} · {{ t.done ? '已完成' : '未完成' }}<span v-if="t.due_date"> · 截止 {{ t.due_date }}</span>
          <span v-if="t.block_reason && !t.done"> · 阻塞 {{ t.block_reason }}</span>
          <div v-if="t.jira_key" class="mt-1">
            <JiraStatus :item="t" />
          </div>
        </li></ul>
        <CompactPagination v-model:page="taskPage.page.value" :page-size="taskPage.pageSize.value" :total="ev.tasks.length" unit="条待办" />
      </div>
    </article>
    <CompactPagination v-model:page="page.page.value" :page-size="page.pageSize.value" :total="events?.length ?? 0" unit="起事件" />
  </section>
</template>

<style scoped>
.event-section { margin-bottom: var(--sp-4); }
.event-section h3 { margin-bottom: var(--sp-3); }
.event-row { display:flex; flex-wrap:wrap; gap:var(--sp-3); align-items:center; width:100%; padding:var(--sp-3) 0; text-align:left; background:transparent; border:0; border-top:1px solid var(--border); color:var(--text-2); font:inherit; cursor:pointer; }
.event-name { flex:1 1 12rem; display:grid; gap:2px; color:var(--text-1); overflow-wrap:anywhere; }
.event-progress { white-space:nowrap; font-variant-numeric:tabular-nums; }
.event-name small { color:var(--primary-active); }
.event-system-tag { max-width:100%; overflow-wrap:anywhere; }
.reasons { display:flex; flex-wrap:wrap; gap:var(--sp-1); }
.event-detail { padding:var(--sp-3); background:var(--bg-page); overflow-wrap:anywhere; }
.event-detail dl { display:grid; grid-template-columns:max-content 1fr; gap:var(--sp-2) var(--sp-3); }
.event-detail dd { margin:0; white-space:pre-wrap; }
.event-detail ul { padding-inline-start:1.5em; }
</style>
