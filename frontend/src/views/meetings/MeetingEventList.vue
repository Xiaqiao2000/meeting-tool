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
const selected = computed(() => page.items.value.find((e) => e.id === openId.value))

const sortedTasks = computed(() => {
  const raw = (selected.value?.tasks ?? []).map((task) => ({ ...task, ...jiraFields(task) }))
  return raw.slice().sort((a, b) => {
    const pa = a.plan === 'short' ? 0 : 1
    const pb = b.plan === 'short' ? 0 : 1
    if (pa !== pb) return pa - pb
    return a.id - b.id
  })
})

const shortTasks = computed(() => sortedTasks.value.filter((t) => t.plan === 'short'))
const longTasks = computed(() => sortedTasks.value.filter((t) => t.plan !== 'short'))
const shortPager = useClientPagination(shortTasks, 8)
const longPager = useClientPagination(longTasks, 8)

watch([openId, page.page], () => {
  shortPager.resetPage()
  longPager.resetPage()
})

function eventSystemText(ev: Pick<MeetingEvent, 'system'>): string {
  return normalizeEventSystemText(ev.system)
}
</script>

<template>
  <section class="panel event-section">
    <h3 class="t-h3">
      本场事件 <span v-if="events" class="t-3 t-sm">{{ events.length }} 起</span>
    </h3>
    <p v-if="!events" class="t-3">这场会议的历史快照未保存事件明细。</p>
    <p v-else-if="!events.length" class="t-3">本周期没有符合拉取条件的事件。</p>
    <article v-for="ev in page.items.value" :key="ev.id">
      <button
        class="event-row"
        type="button"
        :aria-expanded="openId === ev.id"
        @click="openId = openId === ev.id ? null : ev.id"
      >
        <span class="event-name">
          <small v-if="ev.jira_key">{{ ev.jira_key }}</small>
          <strong>{{ ev.title }}</strong>
        </span>
        <span v-if="eventSystemText(ev)" class="tag tag-default event-system-tag">{{
          eventSystemText(ev)
        }}</span>
        <span class="reasons">
          <span
            v-for="reason in ev.reasons"
            :key="reason"
            class="tag"
            :class="reason === '仍有逾期待办' ? 'tag-warning' : 'tag-default'"
          >
            {{ reason }}
          </span>
        </span>
        <span class="event-progress">整改待办 {{ ev.done }}/{{ ev.total }}</span>
        <span class="t-primary">{{ openId === ev.id ? '收起' : '展开' }}</span>
      </button>

      <div v-if="openId === ev.id" class="event-detail">
        <div class="t-sm t-2">
          发生时间 {{ ev.occurred_at ? formatDateTime(ev.occurred_at) : '待补录' }} · 负责人
          {{ ev.owner_name || '待指派'
          }}<template v-if="eventSystemText(ev)"> · 所属系统 {{ eventSystemText(ev) }}</template>
        </div>
        <div v-if="ev.affected_service || ev.handle_process" class="t-sm t-2 mt-2">
          <span v-if="ev.affected_service">影响服务 {{ ev.affected_service }}</span>
          <p v-if="ev.handle_process" class="ev-handle-p">处置记录 {{ ev.handle_process }}</p>
        </div>
        <slot name="event-actions" :event="ev" />

        <div class="ev-plans-grid">
          <!-- 短期解决方案 + 按序编号的短期整改待办 -->
          <div class="ev-plan-card is-short">
            <div class="ev-plan-hd">
              <span class="tag tag-warning">短期方案</span>
              <span class="t-xs t-2 t-num">
                {{ shortTasks.filter((t) => t.done).length }}/{{ shortTasks.length }} 已完成
              </span>
            </div>
            <p class="ev-plan-text">{{ ev.short_plan || '待填写' }}</p>
            <ol v-if="shortTasks.length" class="ev-ordered-list">
              <li v-for="(t, i) in shortPager.items.value" :key="t.id" class="ev-task-item">
                <span class="ev-task-idx t-num">
                  {{ (shortPager.page.value - 1) * shortPager.pageSize.value + i + 1 }}
                </span>
                <div class="ev-task-body">
                  <div class="ev-task-line">
                    <span class="ev-task-title">{{ t.title }}</span>
                    <span class="tag" :class="t.done ? 'tag-success' : 'tag-default'">
                      {{ t.done ? '已完成' : '未完成' }}
                    </span>
                  </div>
                  <div class="t-xs t-3 ev-task-meta">
                    <span>{{ t.assignee_name }}</span>
                    <span v-if="t.due_date" class="t-num">· 截止 {{ t.due_date }}</span>
                    <span v-if="t.block_reason && !t.done" class="t-error">
                      · 阻塞 {{ t.block_reason }}
                    </span>
                  </div>
                  <div v-if="t.jira_key" class="mt-1">
                    <JiraStatus :item="t" />
                  </div>
                </div>
              </li>
            </ol>
            <CompactPagination
              v-if="shortPager.totalPages.value > 1"
              v-model:page="shortPager.page.value"
              :page-size="shortPager.pageSize.value"
              :total="shortTasks.length"
              compact
              hide-single-page
              unit="条短期待办"
            />
          </div>

          <!-- 长期解决方案 + 按序编号的长期整改待办 -->
          <div class="ev-plan-card is-long">
            <div class="ev-plan-hd">
              <span class="tag tag-processing">长期方案</span>
              <span class="t-xs t-2 t-num">
                {{ longTasks.filter((t) => t.done).length }}/{{ longTasks.length }} 已完成
              </span>
            </div>
            <p class="ev-plan-text">{{ ev.long_plan || '待填写' }}</p>
            <ol v-if="longTasks.length" class="ev-ordered-list">
              <li v-for="(t, i) in longPager.items.value" :key="t.id" class="ev-task-item">
                <span class="ev-task-idx t-num">
                  {{ (longPager.page.value - 1) * longPager.pageSize.value + i + 1 }}
                </span>
                <div class="ev-task-body">
                  <div class="ev-task-line">
                    <span class="ev-task-title">{{ t.title }}</span>
                    <span class="tag" :class="t.done ? 'tag-success' : 'tag-default'">
                      {{ t.done ? '已完成' : '未完成' }}
                    </span>
                  </div>
                  <div class="t-xs t-3 ev-task-meta">
                    <span>{{ t.assignee_name }}</span>
                    <span v-if="t.due_date" class="t-num">· 截止 {{ t.due_date }}</span>
                    <span v-if="t.block_reason && !t.done" class="t-error">
                      · 阻塞 {{ t.block_reason }}
                    </span>
                  </div>
                  <div v-if="t.jira_key" class="mt-1">
                    <JiraStatus :item="t" />
                  </div>
                </div>
              </li>
            </ol>
            <CompactPagination
              v-if="longPager.totalPages.value > 1"
              v-model:page="longPager.page.value"
              :page-size="longPager.pageSize.value"
              :total="longTasks.length"
              compact
              hide-single-page
              unit="条长期待办"
            />
          </div>
        </div>
      </div>
    </article>
    <CompactPagination
      v-model:page="page.page.value"
      :page-size="page.pageSize.value"
      :total="events?.length ?? 0"
      unit="起事件"
    />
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
.event-detail { padding:var(--sp-3); background:var(--bg-page); border-radius:var(--radius); overflow-wrap:anywhere; }
.ev-handle-p { margin:4px 0 0; white-space:pre-wrap; }
.ev-plans-grid { display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:var(--sp-3); margin-top:var(--sp-3); }
.ev-plan-card { padding:var(--sp-3); background:var(--bg-card); border:1px solid var(--border-2); border-left:3px solid var(--border); border-radius:var(--radius); display:flex; flex-direction:column; gap:8px; }
.ev-plan-card.is-short { border-left-color:var(--warning); }
.ev-plan-card.is-long { border-left-color:var(--primary); }
.ev-plan-hd { display:flex; align-items:center; justify-content:space-between; gap:8px; }
.ev-plan-text { margin:0; font-size:var(--fs-sm); color:var(--text-2); white-space:pre-wrap; line-height:1.55; }
.ev-ordered-list { list-style:none; margin:0; padding:0; display:flex; flex-direction:column; gap:6px; border-top:1px solid var(--border-2); padding-top:8px; }
.ev-task-item { display:flex; align-items:flex-start; gap:8px; padding:6px 8px; border-radius:var(--radius-sm); background:var(--bg-page); }
.ev-task-idx { width:20px; height:20px; border-radius:50%; background:var(--bg-card); border:1px solid var(--border); color:var(--text-2); font-size:11px; font-weight:600; display:inline-flex; align-items:center; justify-content:center; flex-shrink:0; margin-top:1px; }
.ev-task-body { flex:1; min-width:0; }
.ev-task-line { display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; }
.ev-task-title { font-size:var(--fs-sm); color:var(--text-1); font-weight:500; }
.ev-task-meta { display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin-top:2px; }
@media (max-width: 820px) {
  .ev-plans-grid { grid-template-columns:1fr; }
}
</style>
