<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import CompactPagination from '@/components/CompactPagination.vue'
import JiraStatus from '@/components/JiraStatus.vue'
import ProgressBar from '@/components/ProgressBar.vue'
import { api, ApiError } from '@/api/client'
import type { Project, WorkItem } from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { useAppStore } from '@/stores/app'
import {
  priorityLabel,
  priorityTagClass,
  shortDate,
  todoStatusMeta
} from '@/utils/format'
import {
  beijingTodayIso,
  diffDaysIso,
  isWorkItemBlocked,
  isWorkItemBlockedOnly,
  isWorkItemDone,
  isWorkItemDueSoon,
  isWorkItemDueSoonOnly,
  isWorkItemNormalOpen,
  isWorkItemOverdue,
  isWorkItemUnscheduled,
  workItemDueDate,
  workItemPriorityRank
} from '@/utils/workItemStatus'

const props = defineProps<{
  project: Project
  compact?: boolean
}>()

const store = useAppStore()

type StatusFilterKey =
  | 'all'
  | 'overdue'
  | 'blocked'
  | 'blocked_only'
  | 'due_soon'
  | 'due_soon_only'
  | 'normal'
  | 'done'
  | 'unscheduled'

const loading = ref(false)
const errorMsg = ref('')
const items = ref<WorkItem[]>([])
const statusFilter = ref<StatusFilterKey>('all')
const groupFilter = ref<string>('')
const searchKeyword = ref('')
const expandedMemberIds = ref<Set<string>>(new Set())
let reqSeq = 0
let unmounted = false

function dueDateOf(item: WorkItem): string | null {
  return workItemDueDate(item)
}

const todayIso = ref(beijingTodayIso())

function isDone(item: WorkItem): boolean {
  return isWorkItemDone(item)
}

function isOverdue(item: WorkItem): boolean {
  return isWorkItemOverdue(item, todayIso.value)
}

function isBlocked(item: WorkItem): boolean {
  return isWorkItemBlocked(item)
}

function isDueSoon(item: WorkItem): boolean {
  return isWorkItemDueSoon(item, todayIso.value)
}

function isUnscheduled(item: WorkItem): boolean {
  return isWorkItemUnscheduled(item)
}

function isNormalOpen(item: WorkItem): boolean {
  return isWorkItemNormalOpen(item, todayIso.value)
}

function itemStateBadge(item: WorkItem): { label: string; cls: string; hint: string } {
  if (isDone(item)) {
    return {
      label: '已完成',
      cls: 'tag-success',
      hint: item.completed_at ? `完成于 ${shortDate(item.completed_at)}` : '已闭环'
    }
  }
  const due = dueDateOf(item)
  if (isOverdue(item)) {
    const ov = due ? Math.max(1, diffDaysIso(due, todayIso.value) ?? 1) : null
    const extra = isBlocked(item) ? ` · 阻塞：${item.block_reason}` : ''
    return {
      label: ov ? `已逾期 ${ov} 天` : '已逾期',
      cls: 'tag-error',
      hint: `${due ? `原定截止 ${shortDate(due)}` : '已超期'}${extra}`
    }
  }
  if (isBlocked(item)) {
    return {
      label: '阻塞中',
      cls: 'tag-warning',
      hint: `阻塞原因：${item.block_reason}`
    }
  }
  if (isDueSoon(item)) {
    const left = due ? diffDaysIso(todayIso.value, due) : null
    const lbl = left === 0 ? '今日到期' : left && left > 0 ? `临期 · 剩 ${left} 天` : '临期'
    return {
      label: lbl,
      cls: 'tag-warning',
      hint: due ? `截止 ${shortDate(due)}` : ''
    }
  }
  const meta = todoStatusMeta(item)
  return {
    label: meta.label,
    cls: meta.cls,
    hint: due ? `截止 ${shortDate(due)}` : '未设截止日期'
  }
}

function kindLabel(item: WorkItem): string {
  if (item.item_kind === 'short_remediation') return '短期整改'
  if (item.item_kind === 'long_remediation') return '长期整改'
  return '普通待办'
}

function kindTagClass(item: WorkItem): string {
  if (item.item_kind === 'short_remediation') return 'tag-warning'
  if (item.item_kind === 'long_remediation') return 'tag-processing'
  return 'tag-default'
}

function groupKeyOf(item: WorkItem): string {
  if (props.project.group_kind === 'events') {
    if (item.item_kind === 'todo') {
      return `legacy:${item.milestone_id ?? 'none'}`
    }
    return item.event_id ? `ev:${item.event_id}` : 'ev:none'
  }
  return item.milestone_id ? `ms:${item.milestone_id}` : 'ms:none'
}

function groupNameOf(item: WorkItem): string {
  const isEventProject = props.project.group_kind === 'events'
  if (isEventProject && item.item_kind !== 'todo') {
    return item.event_title?.trim() || (item.event_id ? `事件 #${item.event_id}` : '未归属事件')
  }
  const msTitle =
    item.milestone_title?.trim() ||
    props.project.milestones?.find((m) => m.id === item.milestone_id)?.title?.trim() ||
    ''
  if (isEventProject) return msTitle ? `历史里程碑：${msTitle}` : '历史普通待办'
  return msTitle || (item.milestone_id ? `里程碑 #${item.milestone_id}` : '未归属里程碑')
}

function assigneeLabelOf(item: WorkItem): string {
  return item.assignee_name || store.personName(item.assignee) || item.assignee || '未指派'
}

async function loadItems() {
  const pid = props.project?.id
  const reqUid = store.state.user?.id || ''
  if (!pid || !reqUid) {
    items.value = []
    return
  }
  const seq = ++reqSeq
  loading.value = true
  errorMsg.value = ''
  try {
    const rows = await api.listWorkItems({
      scope: 'all',
      project_id: pid,
      archived: store.isArchivedProject(props.project) ? 1 : undefined
    })
    if (seq !== reqSeq || unmounted || (store.state.user?.id || '') !== reqUid) return
    todayIso.value = beijingTodayIso()
    items.value = Array.isArray(rows) ? rows : []
  } catch (err) {
    if (seq !== reqSeq || unmounted || (store.state.user?.id || '') !== reqUid) return
    errorMsg.value =
      err instanceof ApiError && err.message ? err.message : '加载项目待办分析数据失败'
  } finally {
    if (seq === reqSeq && !unmounted) loading.value = false
  }
}

onMounted(() => {
  void loadItems()
})

onBeforeUnmount(() => {
  unmounted = true
  ++reqSeq
})

watch(
  () => [props.project.id, store.isArchivedProject(props.project), store.state.user?.id || ''] as const,
  ([nextId, , nextUid], [prevId, , prevUid]) => {
    if (nextId !== prevId || nextUid !== prevUid) {
      statusFilter.value = 'all'
      groupFilter.value = ''
      searchKeyword.value = ''
      expandedMemberIds.value = new Set()
      items.value = []
    }
    void loadItems()
  }
)

const summary = computed(() => {
  const all = items.value
  let done = 0
  let overdue = 0
  let blocked = 0
  let dueSoon = 0
  let normal = 0
  let unscheduled = 0
  for (const it of all) {
    if (isDone(it)) {
      done++
      continue
    }
    if (isOverdue(it)) overdue++
    if (isBlocked(it)) blocked++
    if (isDueSoon(it)) dueSoon++
    if (isNormalOpen(it)) normal++
    if (isUnscheduled(it)) unscheduled++
  }
  const total = all.length
  const open = total - done
  const rate = total > 0 ? Math.round((done / total) * 100) : 0
  return { total, done, open, overdue, blocked, dueSoon, normal, unscheduled, rate }
})

// Exclusive distribution buckets for stacked visual bar
const distributionSegments = computed(() => {
  const total = items.value.length
  if (total === 0) return []
  let done = 0
  let overdue = 0
  let blockedOnly = 0
  let dueSoonOnly = 0
  let normal = 0
  for (const it of items.value) {
    if (isDone(it)) done++
    else if (isOverdue(it)) overdue++
    else if (isBlocked(it)) blockedOnly++
    else if (isDueSoon(it)) dueSoonOnly++
    else normal++
  }
  return [
    { key: 'done' as StatusFilterKey, label: '已完成', count: done, pct: (done / total) * 100, cls: 'seg-done' },
    { key: 'normal' as StatusFilterKey, label: '正常推进', count: normal, pct: (normal / total) * 100, cls: 'seg-normal' },
    { key: 'due_soon_only' as StatusFilterKey, label: '临期(3日内)', count: dueSoonOnly, pct: (dueSoonOnly / total) * 100, cls: 'seg-soon' },
    { key: 'blocked_only' as StatusFilterKey, label: '阻塞中', count: blockedOnly, pct: (blockedOnly / total) * 100, cls: 'seg-blocked' },
    { key: 'overdue' as StatusFilterKey, label: '已逾期', count: overdue, pct: (overdue / total) * 100, cls: 'seg-overdue' }
  ].filter((s) => s.count > 0)
})

interface GroupBucket {
  key: string
  name: string
  rawName: string
  idSuffix: string
  total: number
  done: number
  open: number
  overdue: number
  blocked: number
  dueSoon: number
  rate: number
}

const groupBuckets = computed<GroupBucket[]>(() => {
  const map = new Map<string, GroupBucket>()
  for (const it of items.value) {
    const key = groupKeyOf(it)
    const rawName = groupNameOf(it)
    const idSuffix =
      props.project.group_kind === 'events' && it.item_kind !== 'todo' && it.event_id
        ? `#${it.event_id}`
        : it.milestone_id
          ? `#${it.milestone_id}`
          : ''
    let bucket = map.get(key)
    if (!bucket) {
      bucket = {
        key,
        name: rawName,
        rawName,
        idSuffix,
        total: 0,
        done: 0,
        open: 0,
        overdue: 0,
        blocked: 0,
        dueSoon: 0,
        rate: 0
      }
      map.set(key, bucket)
    }
    bucket.total++
    if (isDone(it)) bucket.done++
    else {
      bucket.open++
      if (isOverdue(it)) bucket.overdue++
      if (isBlocked(it)) bucket.blocked++
      if (isDueSoon(it)) bucket.dueSoon++
    }
  }
  const rows = Array.from(map.values())
  const nameCounts = new Map<string, number>()
  for (const b of rows) {
    nameCounts.set(b.rawName, (nameCounts.get(b.rawName) || 0) + 1)
  }
  for (const b of rows) {
    b.rate = b.total > 0 ? Math.round((b.done / b.total) * 100) : 0
    if ((nameCounts.get(b.rawName) || 0) > 1 && b.idSuffix) {
      b.name = `${b.rawName} (${b.idSuffix})`
    }
  }
  return rows.sort((a, b) => b.overdue - a.overdue || b.blocked - a.blocked || b.open - a.open)
})

const activeGroupBucketLabel = computed(() => {
  if (!groupFilter.value) return ''
  return groupBuckets.value.find((b) => b.key === groupFilter.value)?.name || groupFilter.value
})

interface MemberBucket {
  assignee: string
  name: string
  total: number
  open: number
  done: number
  overdue: number
  blocked: number
  dueSoon: number
  tasks: WorkItem[]
}

const memberBuckets = computed<MemberBucket[]>(() => {
  const map = new Map<string, MemberBucket>()
  for (const it of items.value) {
    const key = it.assignee || '__unassigned__'
    let bucket = map.get(key)
    if (!bucket) {
      bucket = {
        assignee: key,
        name: assigneeLabelOf(it),
        total: 0,
        open: 0,
        done: 0,
        overdue: 0,
        blocked: 0,
        dueSoon: 0,
        tasks: []
      }
      map.set(key, bucket)
    }
    bucket.total++
    bucket.tasks.push(it)
    if (isDone(it)) bucket.done++
    else {
      bucket.open++
      if (isOverdue(it)) bucket.overdue++
      if (isBlocked(it)) bucket.blocked++
      if (isDueSoon(it)) bucket.dueSoon++
    }
  }
  return Array.from(map.values()).sort(
    (a, b) => b.overdue - a.overdue || b.blocked - a.blocked || b.open - a.open || b.total - a.total
  )
})

function toggleMemberExpand(assignee: string) {
  const next = new Set(expandedMemberIds.value)
  if (next.has(assignee)) next.delete(assignee)
  else next.add(assignee)
  expandedMemberIds.value = next
}

function toggleGroupFilter(key: string) {
  groupFilter.value = groupFilter.value === key ? '' : key
}

const filteredItems = computed<WorkItem[]>(() => {
  const kw = searchKeyword.value.trim().toLowerCase()
  const refDay = todayIso.value
  return items.value
    .filter((it) => {
      if (statusFilter.value === 'overdue' && !isOverdue(it)) return false
      if (statusFilter.value === 'blocked' && !isBlocked(it)) return false
      if (statusFilter.value === 'blocked_only' && !isWorkItemBlockedOnly(it, refDay)) return false
      if (statusFilter.value === 'due_soon' && !isDueSoon(it)) return false
      if (statusFilter.value === 'due_soon_only' && !isWorkItemDueSoonOnly(it, refDay)) {
        return false
      }
      if (statusFilter.value === 'normal' && !isNormalOpen(it)) return false
      if (statusFilter.value === 'done' && !isDone(it)) return false
      if (statusFilter.value === 'unscheduled' && !isUnscheduled(it)) return false
      if (groupFilter.value && groupKeyOf(it) !== groupFilter.value) return false
      if (kw) {
        const hay = [
          it.title,
          groupNameOf(it),
          assigneeLabelOf(it),
          it.jira_key || '',
          it.block_reason || ''
        ]
          .join(' ')
          .toLowerCase()
        if (!hay.includes(kw)) return false
      }
      return true
    })
    .slice()
    .sort((a, b) => {
      const diff = workItemPriorityRank(a, refDay) - workItemPriorityRank(b, refDay)
      if (diff !== 0) return diff
      return (dueDateOf(a) || '9999-12-31').localeCompare(dueDateOf(b) || '9999-12-31')
    })
})

const tablePager = useClientPagination(filteredItems, props.compact ? 8 : 12)

watch([statusFilter, groupFilter, searchKeyword], () => {
  tablePager.resetPage()
})
</script>

<template>
  <div class="psa-root" :class="{ 'psa-compact': compact }">
    <div class="psa-hd">
      <div>
        <h3 class="t-h3">
          项目待办状态分析
          <span class="t-xs t-3 t-num" style="margin-left: 8px">
            共 {{ summary.total }} 项 · 完成率 {{ summary.rate }}%
          </span>
        </h3>
        <div class="t-xs t-3 mt-1">
          实时汇总本{{ project.group_kind === 'events' ? '事件专项' : '项目' }}全部待办的逾期、阻塞、临期与推进状态；点击指标或分组即可原地筛选。
        </div>
      </div>
      <div class="flex items-center gap-2">
        <button
          v-if="statusFilter !== 'all' || groupFilter || searchKeyword"
          type="button"
          class="btn btn-sm"
          @click="statusFilter = 'all'; groupFilter = ''; searchKeyword = ''"
        >
          重置筛选
        </button>
        <button
          type="button"
          class="btn btn-sm"
          :disabled="loading"
          @click="loadItems"
        >
          {{ loading ? '刷新中…' : '刷新分析' }}
        </button>
      </div>
    </div>

    <div v-if="errorMsg" class="panel mb-3 flex items-center justify-between gap-2" role="alert">
      <span class="t-error t-sm">{{ errorMsg }}</span>
      <button type="button" class="btn btn-sm" @click="loadItems">重试</button>
    </div>

    <div v-else-if="loading && items.length === 0" class="panel">
      <div class="skeleton" style="width: 45%; height: 1.3em" />
      <div class="skeleton" style="width: 100%" />
      <div class="skeleton" style="width: 80%" />
    </div>

    <template v-else>
      <!-- 顶部可点击状态 KPI 卡 -->
      <div class="psa-kpi-grid">
        <button
          type="button"
          class="psa-kpi-card"
          :class="{ active: statusFilter === 'all' }"
          @click="statusFilter = 'all'"
        >
          <span class="psa-kpi-lbl">全部待办</span>
          <strong class="psa-kpi-val t-num">{{ summary.total }}</strong>
          <span class="psa-kpi-sub">在制 {{ summary.open }} · 完成率 {{ summary.rate }}%</span>
        </button>
        <button
          type="button"
          class="psa-kpi-card is-error"
          :class="{ active: statusFilter === 'overdue' }"
          @click="statusFilter = statusFilter === 'overdue' ? 'all' : 'overdue'"
        >
          <span class="psa-kpi-lbl">已逾期</span>
          <strong class="psa-kpi-val t-num">{{ summary.overdue }}</strong>
          <span class="psa-kpi-sub">需优先闭环或重排</span>
        </button>
        <button
          type="button"
          class="psa-kpi-card is-warning"
          :class="{ active: statusFilter === 'blocked' }"
          @click="statusFilter = statusFilter === 'blocked' ? 'all' : 'blocked'"
        >
          <span class="psa-kpi-lbl">阻塞中</span>
          <strong class="psa-kpi-val t-num">{{ summary.blocked }}</strong>
          <span class="psa-kpi-sub">存在待协调阻碍</span>
        </button>
        <button
          type="button"
          class="psa-kpi-card is-soon"
          :class="{ active: statusFilter === 'due_soon' }"
          @click="statusFilter = statusFilter === 'due_soon' ? 'all' : 'due_soon'"
        >
          <span class="psa-kpi-lbl">临期（3日内）</span>
          <strong class="psa-kpi-val t-num">{{ summary.dueSoon }}</strong>
          <span class="psa-kpi-sub">今日至未来 3 天到期</span>
        </button>
        <button
          type="button"
          class="psa-kpi-card is-primary"
          :class="{ active: statusFilter === 'normal' }"
          @click="statusFilter = statusFilter === 'normal' ? 'all' : 'normal'"
        >
          <span class="psa-kpi-lbl">正常推进</span>
          <strong class="psa-kpi-val t-num">{{ summary.normal }}</strong>
          <span class="psa-kpi-sub">无逾期无阻塞</span>
        </button>
        <button
          type="button"
          class="psa-kpi-card is-success"
          :class="{ active: statusFilter === 'done' }"
          @click="statusFilter = statusFilter === 'done' ? 'all' : 'done'"
        >
          <span class="psa-kpi-lbl">已完成</span>
          <strong class="psa-kpi-val t-num">{{ summary.done }}</strong>
          <span class="psa-kpi-sub">完成率 {{ summary.rate }}%</span>
        </button>
      </div>

      <!-- 状态占比可视化条 -->
      <div v-if="distributionSegments.length > 0" class="panel psa-bar-panel">
        <div class="psa-bar-track" role="img" :aria-label="`待办状态分布，共 ${summary.total} 项`">
          <div
            v-for="seg in distributionSegments"
            :key="seg.key"
            class="psa-bar-seg"
            :class="seg.cls"
            :style="{ width: `${seg.pct}%` }"
            :title="`${seg.label}：${seg.count} 项 (${Math.round(seg.pct)}%)`"
          />
        </div>
        <div class="psa-bar-legend">
          <button
            v-for="seg in distributionSegments"
            :key="seg.key"
            type="button"
            class="psa-legend-item"
            :class="{ active: statusFilter === seg.key }"
            @click="statusFilter = statusFilter === seg.key ? 'all' : seg.key"
          >
            <i class="psa-dot" :class="seg.cls" />
            <span>{{ seg.label }}</span>
            <b class="t-num">{{ seg.count }}</b>
          </button>
          <button
            v-if="summary.unscheduled > 0"
            type="button"
            class="psa-legend-item"
            :class="{ active: statusFilter === 'unscheduled' }"
            @click="statusFilter = statusFilter === 'unscheduled' ? 'all' : 'unscheduled'"
          >
            <span>未排期(在制)</span>
            <b class="t-num">{{ summary.unscheduled }}</b>
          </button>
        </div>
      </div>

      <!-- 双栏：里程碑/事件维度 + 成员负载维度（原地可展开，无跳转） -->
      <div v-if="items.length > 0" class="psa-split-grid">
        <div class="panel psa-card">
          <div class="psa-card-hd">
            <h4 class="t-body t-1" style="font-weight: 600">
              按{{ project.group_kind === 'events' ? '事件' : '里程碑' }}进展分布（{{ groupBuckets.length }}）
            </h4>
            <span class="t-xs t-3">点击行可筛选下方待办</span>
          </div>
          <div class="psa-group-list">
            <button
              v-for="gb in groupBuckets"
              :key="gb.key"
              type="button"
              class="psa-group-row"
              :class="{ active: groupFilter === gb.key }"
              @click="toggleGroupFilter(gb.key)"
            >
              <div class="psa-group-top">
                <span class="psa-group-name ellipsis" :title="gb.name">{{ gb.name }}</span>
                <span class="t-xs t-num t-2">{{ gb.done }}/{{ gb.total }} 完成</span>
              </div>
              <div class="psa-group-btm">
                <ProgressBar :rate="gb.rate" width="110px" />
                <div class="psa-mini-tags">
                  <span v-if="gb.overdue > 0" class="tag tag-error">逾期 {{ gb.overdue }}</span>
                  <span v-if="gb.blocked > 0" class="tag tag-warning">阻塞 {{ gb.blocked }}</span>
                  <span v-if="gb.dueSoon > 0" class="tag tag-processing">临期 {{ gb.dueSoon }}</span>
                  <span v-if="gb.overdue === 0 && gb.blocked === 0 && gb.open === 0" class="tag tag-success">已闭环</span>
                </div>
              </div>
            </button>
          </div>
        </div>

        <div class="panel psa-card">
          <div class="psa-card-hd">
            <h4 class="t-body t-1" style="font-weight: 600">
              成员待办负载（{{ memberBuckets.length }}）
            </h4>
            <span class="t-xs t-3">点击成员原地展开名下待办</span>
          </div>
          <div class="psa-member-list">
            <div v-for="mb in memberBuckets" :key="mb.assignee" class="psa-member-box">
              <button
                type="button"
                class="psa-member-row"
                :aria-expanded="expandedMemberIds.has(mb.assignee)"
                @click="toggleMemberExpand(mb.assignee)"
              >
                <div class="flex items-center gap-2" style="min-width: 0">
                  <span class="t-xs t-3">{{ expandedMemberIds.has(mb.assignee) ? '▾' : '▸' }}</span>
                  <b class="t-sm t-1 ellipsis">{{ mb.name }}</b>
                </div>
                <div class="psa-mini-tags">
                  <span class="tag tag-default t-num">在制 {{ mb.open }}</span>
                  <span v-if="mb.overdue > 0" class="tag tag-error t-num">逾期 {{ mb.overdue }}</span>
                  <span v-if="mb.blocked > 0" class="tag tag-warning t-num">阻塞 {{ mb.blocked }}</span>
                  <span class="tag tag-success t-num">完成 {{ mb.done }}</span>
                </div>
              </button>
              <div v-if="expandedMemberIds.has(mb.assignee)" class="psa-member-expand">
                <div
                  v-for="task in mb.tasks"
                  :key="`${task.item_kind}-${task.id}`"
                  class="psa-member-task"
                >
                  <span class="tag psa-xs-tag" :class="itemStateBadge(task).cls">
                    {{ itemStateBadge(task).label }}
                  </span>
                  <span class="psa-member-task-title" :title="task.title">{{ task.title }}</span>
                  <span class="t-xs t-3 t-num">{{ dueDateOf(task) ? shortDate(dueDateOf(task)) : '未排期' }}</span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 全量待办状态明细表 -->
      <div class="panel" style="padding: 0; overflow: hidden">
        <div class="psa-tbl-hd">
          <div class="flex items-center gap-2 flex-wrap">
            <h4 class="t-body t-1" style="font-weight: 600">
              待办状态明细（{{ filteredItems.length }}）
            </h4>
            <span v-if="groupFilter" class="tag tag-processing">
              {{ project.group_kind === 'events' ? '事件' : '里程碑' }}：{{ activeGroupBucketLabel }}
              <button
                type="button"
                class="psa-tag-x"
                aria-label="清除分组筛选"
                @click="groupFilter = ''"
              >
                ×
              </button>
            </span>
          </div>
          <input
            v-model="searchKeyword"
            type="search"
            class="input input-sm psa-search"
            placeholder="搜索待办、跟进人、Jira 单号或阻塞原因…"
          />
        </div>

        <div v-if="filteredItems.length === 0" class="empty" style="padding: var(--sp-7)">
          <p style="margin-bottom: 0">当前筛选条件下暂无待办记录</p>
        </div>

        <template v-else>
          <div class="table-wrap">
            <table class="table">
              <thead>
                <tr>
                  <th>待办事项</th>
                  <th style="width: 9em">当前状态</th>
                  <th style="width: 5.5em">优先级</th>
                  <th style="width: 6.5em">跟进人</th>
                  <th style="width: 7.5em">截止日期</th>
                  <th style="width: 10em">Jira 联动</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="item in tablePager.items.value" :key="`${item.item_kind}-${item.id}`">
                  <td>
                    <div class="flex items-center gap-1 flex-wrap">
                      <span
                        v-if="item.item_kind !== 'todo'"
                        class="tag psa-xs-tag"
                        :class="kindTagClass(item)"
                      >
                        {{ kindLabel(item) }}
                      </span>
                      <span
                        v-else-if="project.group_kind === 'events'"
                        class="tag tag-default psa-xs-tag"
                      >
                        历史待办
                      </span>
                      <span class="t-1" style="font-weight: 500">{{ item.title }}</span>
                    </div>
                    <div class="t-xs t-3 mt-1">
                      {{ project.group_kind === 'events' && item.item_kind !== 'todo' ? '事件' : '归属' }}：{{ groupNameOf(item) }}
                      <span v-if="item.block_reason && !isDone(item)" class="t-error">
                        · 阻塞：{{ item.block_reason }}
                      </span>
                    </div>
                  </td>
                  <td>
                    <span class="tag" :class="itemStateBadge(item).cls">
                      {{ itemStateBadge(item).label }}
                    </span>
                  </td>
                  <td>
                    <span class="tag" :class="priorityTagClass(item.priority)">
                      {{ priorityLabel(item.priority) }}
                    </span>
                  </td>
                  <td class="t-sm t-2">{{ assigneeLabelOf(item) }}</td>
                  <td class="t-sm t-num" :class="{ 't-error': isOverdue(item) }">
                    {{ dueDateOf(item) ? shortDate(dueDateOf(item)) : '未排期' }}
                  </td>
                  <td>
                    <JiraStatus v-if="item.jira_key || item.sync_state !== 'unlinked'" :item="item" />
                    <span v-else class="t-xs t-3">未关联</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="psa-pg-foot">
            <CompactPagination
              v-model:page="tablePager.page.value"
              v-model:page-size="tablePager.pageSize.value"
              :total="tablePager.total.value"
              :page-sizes="[8, 12, 25, 50]"
              unit="条待办"
              compact
            />
          </div>
        </template>
      </div>
    </template>
  </div>
</template>

<style scoped>
.psa-root {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}
.psa-hd {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-3);
  flex-wrap: wrap;
}
.psa-kpi-grid {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: var(--sp-2);
}
@media (max-width: 1080px) {
  .psa-kpi-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}
@media (max-width: 640px) {
  .psa-kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
.psa-kpi-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  padding: 10px 12px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--border);
  background: var(--bg-card);
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s, transform 0.12s;
}
.psa-kpi-card:hover {
  border-color: var(--primary);
  box-shadow: 0 3px 10px rgba(22, 119, 255, 0.12);
  transform: translateY(-1px);
}
.psa-kpi-card.active {
  border-color: var(--primary);
  background: var(--primary-bg);
  box-shadow: 0 0 0 2px rgba(22, 119, 255, 0.16);
}
.psa-kpi-lbl {
  font-size: var(--fs-xs);
  color: var(--text-2);
  font-weight: 500;
}
.psa-kpi-val {
  font-size: 22px;
  line-height: 1.2;
  color: var(--text-1);
}
.psa-kpi-card.is-error .psa-kpi-val {
  color: var(--error);
}
.psa-kpi-card.is-warning .psa-kpi-val,
.psa-kpi-card.is-soon .psa-kpi-val {
  color: var(--warning-text);
}
.psa-kpi-card.is-primary .psa-kpi-val {
  color: var(--primary);
}
.psa-kpi-card.is-success .psa-kpi-val {
  color: var(--success);
}
.psa-kpi-sub {
  font-size: 11px;
  color: var(--text-3);
}
.psa-bar-panel {
  padding: var(--sp-3) var(--sp-4);
}
.psa-bar-track {
  display: flex;
  height: 10px;
  border-radius: 999px;
  overflow: hidden;
  background: var(--bg-muted);
  gap: 2px;
}
.psa-bar-seg {
  height: 100%;
  min-width: 6px;
}
.seg-done {
  background: #22c55e;
}
.seg-normal {
  background: #2563eb;
}
.seg-soon {
  background: #f59e0b;
}
.seg-blocked {
  background: #ea580c;
}
.seg-overdue {
  background: #ef4444;
}
.psa-bar-legend {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  margin-top: var(--sp-2);
}
.psa-legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 9px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--bg-card);
  font-size: var(--fs-xs);
  color: var(--text-2);
  cursor: pointer;
}
.psa-legend-item:hover,
.psa-legend-item.active {
  border-color: var(--primary);
  color: var(--primary);
  background: var(--primary-bg);
}
.psa-dot {
  width: 8px;
  height: 8px;
  border-radius: 999px;
  display: inline-block;
}
.psa-split-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-3);
}
@media (max-width: 960px) {
  .psa-split-grid {
    grid-template-columns: 1fr;
  }
}
.psa-card {
  padding: var(--sp-3) var(--sp-4);
}
.psa-card-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
}
.psa-group-list,
.psa-member-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 320px;
  overflow-y: auto;
}
.psa-group-row {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
  text-align: left;
  padding: 9px 11px;
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background: var(--bg-page);
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}
.psa-group-row:hover,
.psa-group-row.active {
  border-color: var(--primary);
  background: var(--primary-bg);
}
.psa-group-top,
.psa-group-btm {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.psa-group-name {
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--text-1);
  max-width: 72%;
}
.psa-mini-tags {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}
.psa-member-box {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: hidden;
  background: var(--bg-card);
}
.psa-member-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding: 9px 11px;
  border: 0;
  background: var(--bg-page);
  cursor: pointer;
  text-align: left;
}
.psa-member-row:hover {
  background: var(--primary-bg);
}
.psa-member-expand {
  border-top: 1px solid var(--border-2);
  padding: 6px 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  background: var(--bg-card);
}
.psa-member-task {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--fs-xs);
}
.psa-member-task-title {
  flex: 1;
  min-width: 0;
  color: var(--text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.psa-xs-tag {
  font-size: 11px;
  padding: 1px 6px;
}
.psa-tbl-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  flex-wrap: wrap;
  padding: var(--sp-3) var(--sp-4);
  border-bottom: 1px solid var(--border-2);
}
.psa-search {
  width: min(280px, 100%);
}
.psa-tag-x {
  margin-left: 4px;
  border: 0;
  background: transparent;
  color: inherit;
  cursor: pointer;
  font-weight: 700;
}
.psa-pg-foot {
  padding: var(--sp-2) var(--sp-4);
  border-top: 1px solid var(--border-2);
}
</style>
