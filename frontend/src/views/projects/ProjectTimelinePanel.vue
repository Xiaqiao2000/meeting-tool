<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import CompactPagination from '@/components/CompactPagination.vue'
import { api } from '@/api/client'
import type { StatsSummary } from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { parsePositiveIntQuery, parseSafeReturnPath } from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import { meetingKindLabel, shortDate, shortMd } from '@/utils/format'

const props = withDefaults(
  defineProps<{
    projectId: number
    embedded?: boolean
  }>(),
  {
    embedded: false
  }
)

const route = useRoute()
const store = useAppStore()
const loading = ref(true)
const typeFilter = ref<'' | 'report' | 'conclusion'>('')
const rangeFilter = ref<'all' | '3m' | '6m' | '1y'>('all')

const standaloneTimelineLocation = computed(() => {
  const query: Record<string, string> = {}
  const safeFrom = parseSafeReturnPath(route.query.from)
  if (safeFrom) query.from = safeFrom
  const mid = parsePositiveIntQuery(route.query.mid)
  if (mid) query.mid = String(mid)
  return {
    path: `/projects/${props.projectId}/timeline`,
    query
  }
})

interface TimelineNode {
  key: string
  kind: 'report' | 'conclusion'
  date: string
  sortKey: string
  meetingId: number
  meetingTitle: string
  meetingKind: string
  periodText: string
  progress: string
  risk: string
  plans: string
  conclusion: string
  author: string
  stats?: StatsSummary
}

const rawNodes = ref<TimelineNode[]>([])

function formatDisplayDate(dateStr: string): string {
  if (!dateStr) return '—'
  const curYear = String(new Date().getFullYear())
  const s = dateStr.slice(0, 10)
  if (s.startsWith(`${curYear}-`)) {
    return s.slice(5)
  }
  return s
}

let loadSeq = 0
async function loadTimeline(silent = false) {
  const seq = ++loadSeq
  const targetId = props.projectId
  if (!targetId || Number.isNaN(targetId)) {
    rawNodes.value = []
    loading.value = false
    return
  }
  if (!silent) loading.value = true
  try {
    const details = await api.projectTimeline(targetId)
    if (seq !== loadSeq || props.projectId !== targetId) return
    const nodes: TimelineNode[] = []
    for (const detail of details) {
      const mp = detail.project
      const rep = mp.report || { progress: '', risk: '', plans: '', conclusion: '', submitted: false }
      const nodeDate = shortDate(detail.end_date || detail.start_date)
      const sortBase = detail.scheduled_at || `${nodeDate}T00:00:00`
      const kLabel = meetingKindLabel(detail.kind)
      const periodText = `${shortMd(detail.start_date)} ~ ${shortMd(detail.end_date)}`

      if (rep.conclusion && rep.conclusion.trim()) {
        nodes.push({
          key: `conc-${detail.id}`,
          kind: 'conclusion',
          date: nodeDate,
          sortKey: `${sortBase}-2`,
          meetingId: detail.id,
          meetingTitle: detail.title || `${kLabel} ${detail.start_date}`,
          meetingKind: kLabel,
          periodText,
          progress: rep.progress || '',
          risk: rep.risk || '',
          plans: rep.plans?.trim() || '',
          conclusion: rep.conclusion.trim(),
          author: store.personName(detail.host || mp.reporter),
          stats: mp.stats
        })
      }

      nodes.push({
        key: `rep-${detail.id}`,
        kind: 'report',
        date: nodeDate,
        sortKey: `${sortBase}-1`,
        meetingId: detail.id,
        meetingTitle: detail.title || `${kLabel} ${detail.start_date}`,
        meetingKind: kLabel,
        periodText,
        progress: rep.progress?.trim() || '',
        risk: rep.risk?.trim() || '',
        plans: rep.plans?.trim() || '',
        conclusion: rep.conclusion?.trim() || '',
        author: mp.reporter_name || store.personName(mp.reporter),
        stats: mp.stats
      })
    }

    nodes.sort((a, b) => {
      if (a.date !== b.date) return a.date < b.date ? 1 : -1
      if (a.sortKey !== b.sortKey) return a.sortKey < b.sortKey ? 1 : -1
      return b.meetingId - a.meetingId
    })

    rawNodes.value = nodes
  } catch (err) {
    if (!silent && seq === loadSeq && props.projectId === targetId) store.notifyError(err, '加载项目时间线失败')
  } finally {
    if (seq === loadSeq && props.projectId === targetId) loading.value = false
  }
}

const cutoffDateStr = computed(() => {
  if (rangeFilter.value === 'all') return ''
  const d = new Date()
  if (rangeFilter.value === '3m') d.setMonth(d.getMonth() - 3)
  else if (rangeFilter.value === '6m') d.setMonth(d.getMonth() - 6)
  else if (rangeFilter.value === '1y') d.setFullYear(d.getFullYear() - 1)
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
})

const filteredNodes = computed(() => {
  const cutoff = cutoffDateStr.value
  return rawNodes.value.filter((n) => {
    if (typeFilter.value && n.kind !== typeFilter.value) return false
    if (cutoff && n.date !== '—' && n.date < cutoff) return false
    return true
  })
})

const timelinePagination = useClientPagination(filteredNodes, 10)

watch([typeFilter, rangeFilter], () => {
  timelinePagination.resetPage()
})

function resetFilters() {
  typeFilter.value = ''
  rangeFilter.value = 'all'
  timelinePagination.resetPage()
}

watch(
  () => props.projectId,
  () => {
    rawNodes.value = []
    timelinePagination.resetPage()
    loadTimeline()
  }
)

let offSync: (() => void) | null = null

onMounted(() => {
  loadTimeline()
  offSync = store.onLiveSync((ev) => {
    if (ev.kind === 'meeting' || ev.kind === 'project') {
      loadTimeline(true)
    }
  })
})

onBeforeUnmount(() => {
  ++loadSeq
  if (offSync) offSync()
})
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-4" style="flex-wrap: wrap; gap: var(--sp-3)">
      <div class="flex items-center gap-3" style="flex-wrap: wrap">
        <span class="t-sm t-2">记录类型：</span>
        <select v-model="typeFilter" class="select tl-select-type">
          <option value="">全部记录</option>
          <option value="report">汇报记录</option>
          <option value="conclusion">会议结论 / 决策</option>
        </select>

        <span class="t-sm t-2">时间范围：</span>
        <select v-model="rangeFilter" class="select tl-select-range">
          <option value="all">全部时间</option>
          <option value="3m">近 3 个月</option>
          <option value="6m">近 6 个月</option>
          <option value="1y">近 1 年</option>
        </select>

        <span class="t-xs t-3">仅展示已结束会议记录（只读）</span>
      </div>

      <RouterLink
        v-if="embedded"
        :to="standaloneTimelineLocation"
        class="btn btn-sm"
      >
        独立时间线视图 ›
      </RouterLink>
    </div>

    <div v-if="loading" class="panel">
      <div class="skeleton" style="width: 35%" />
      <div class="skeleton" style="width: 85%" />
      <div class="skeleton" style="width: 70%" />
    </div>

    <div v-else-if="rawNodes.length === 0" class="panel empty">
      <div class="ico">◷</div>
      <p>暂无汇报记录，会议结束后将自动归档至此</p>
      <RouterLink to="/meetings" class="btn btn-sm">前往会议中心</RouterLink>
    </div>

    <div v-else-if="filteredNodes.length === 0" class="panel empty">
      <div class="ico">◷</div>
      <p>没有符合条件的记录</p>
      <button type="button" class="btn btn-sm" @click="resetFilters">清除筛选</button>
    </div>

    <template v-else>
      <div class="timeline-list">
        <div
          v-for="node in timelinePagination.items.value"
          :key="node.key"
          class="timeline-node"
          :class="{ 'is-conclusion': node.kind === 'conclusion' }"
        >
        <div class="timeline-dt">
          <span class="t-num">{{ formatDisplayDate(node.date) }}</span>
          <span>·</span>
          <span
            class="tag"
            :class="node.kind === 'conclusion' ? 'tag-success' : 'tag-processing'"
          >
            {{ node.kind === 'conclusion' ? '会议结论' : `${node.meetingKind}汇报` }}
          </span>
          <span class="t-xs t-3">{{ node.meetingTitle }}（{{ node.periodText }}）</span>
        </div>

        <div class="timeline-box">
          <div class="timeline-hd">
            <b class="t-body">
              {{ node.kind === 'conclusion' ? '会议结论' : node.meetingTitle }}
            </b>
            <RouterLink
              :to="`/meetings/${node.meetingId}`"
              class="link t-xs"
              style="margin-left: auto; margin-right: 0"
            >
              查看这场会议 ›
            </RouterLink>
          </div>

          <div v-if="node.kind === 'conclusion'" class="timeline-bd">
            <div>
              <b class="t-1">会议结论：</b>
              <span>{{ node.conclusion }}</span>
            </div>
            <div v-if="node.risk" class="mt-2 t-xs" style="color: var(--warning-text)">
              <b>关联风险：</b>{{ node.risk }}
            </div>
          </div>

          <div v-else class="timeline-bd">
            <div>
              <b class="t-1">本期进展：</b>
              <span>{{ node.progress || '暂无进展说明' }}</span>
            </div>
            <div v-if="node.risk" class="mt-2" style="color: var(--warning-text)">
              <b>风险与需协调：</b>
              <span>{{ node.risk }}</span>
            </div>
            <div v-if="node.plans" class="mt-2">
              <b class="t-1">后续计划：</b>
              <span>{{ node.plans }}</span>
            </div>
            <div v-if="typeFilter === 'report' && node.conclusion" class="mt-2">
              <b class="t-success">会议结论：</b>
              <span>{{ node.conclusion }}</span>
            </div>
            <div v-if="node.stats" class="mt-2 t-xs t-3">
              当期待办：共 <span class="t-num">{{ node.stats.total }}</span> 条 · 已完成
              <span class="t-num">{{ node.stats.done }}</span> · 未完成
              <span class="t-num">{{ node.stats.open }}</span> · 逾期
              <span class="t-num" :class="{ 't-error': node.stats.overdue > 0 }">
                {{ node.stats.overdue }}
              </span>
            </div>
          </div>

          <div class="timeline-by">
            <span>{{ node.kind === 'conclusion' ? '记录/主持人' : '汇报人' }}：{{ node.author }}</span>
            <span class="t-num">{{ node.date }}</span>
          </div>
        </div>
      </div>
      </div>
      <CompactPagination
        v-model:page="timelinePagination.page.value"
        v-model:page-size="timelinePagination.pageSize.value"
        :total="timelinePagination.total.value"
        :page-sizes="[10, 20, 50]"
        unit="条"
      />
    </template>
  </div>
</template>

<style scoped>
.tl-select-type {
  width: clamp(160px, 11em, 240px);
}
.tl-select-range {
  width: clamp(140px, 9.5em, 210px);
}
.timeline-list {
  position: relative;
  padding-left: var(--sp-6);
}
.timeline-list::before {
  content: '';
  position: absolute;
  left: 4px;
  top: 8px;
  bottom: 8px;
  width: 2px;
  background: var(--border);
}
.timeline-node {
  position: relative;
  margin-bottom: var(--sp-6);
}
.timeline-node::before {
  content: '';
  position: absolute;
  left: calc(-1 * var(--sp-6));
  top: 0.45em;
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--primary);
  box-shadow: 0 0 0 3px var(--bg-page);
}
.timeline-node.is-conclusion::before {
  background: var(--success);
}
.timeline-dt {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-2);
  overflow-wrap: anywhere;
}
.timeline-box {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: var(--sp-4);
  margin-top: var(--sp-2);
  box-shadow: var(--shadow-1);
}
.timeline-hd {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  margin-bottom: var(--sp-2);
  padding-bottom: var(--sp-2);
  border-bottom: 1px solid var(--border-2);
  overflow-wrap: anywhere;
}
.timeline-bd {
  font-size: var(--fs-sm);
  color: var(--text-2);
  line-height: 1.75;
  overflow-wrap: anywhere;
}
.timeline-by {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: var(--sp-3);
}
</style>
