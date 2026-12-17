<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import type { RouteLocationRaw } from 'vue-router'
import { api, ApiError } from '@/api/client'
import type { ListRead } from '@/api/listReads'
import type {
  Meeting,
  Project,
  ProjectHealthLevel,
  ProjectListItem,
  WorkItem,
  WorkbenchGroup,
  WorkbenchOverviewResponse,
  WorkbenchRow,
  WorkbenchStatItem
} from '@/api/types'
import CompactPagination from '@/components/CompactPagination.vue'
import ProgressBar from '@/components/ProgressBar.vue'
import { useClientPagination } from '@/composables/useClientPagination'
import { buildProjectDetailLocation } from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import type { LiveSyncEvent } from '@/stores/app'
import { appBasePath } from '@/utils/basePath'
import {
  calcRate,
  formatDateTime,
  meetingKindLabel,
  meetingStatusLabel,
  meetingStatusTagClass,
  shortMd,
  todayStr
} from '@/utils/format'

const store = useAppStore()
const router = useRouter()

const loading = ref(true)
const workbenchLoading = ref(false)
const workbenchData = ref<WorkbenchOverviewResponse | null>(null)
const snapshotUserId = ref('')
const workbenchError = ref('')
const workbenchStaleWarning = ref('')
const projectListFailed = ref(false)
const workItemsFailed = ref(false)
const meetingListFailed = ref(false)

const projects = ref<ProjectListItem[]>([])
const myWorkItems = ref<WorkItem[]>([])
const meetings = ref<Meeting[]>([])
const activeMeetingDetails = ref<Record<number, Meeting>>({})

const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']

const currentUserId = computed(() => store.state.user?.id || '')

const effectiveToday = computed(() => {
  const apiToday = workbenchData.value?.today
  if (apiToday && /^\d{4}-\d{2}-\d{2}$/.test(apiToday)) {
    return apiToday
  }
  return todayStr()
})

const todayHeaderText = computed(() => {
  const ymd = effectiveToday.value
  const parts = ymd.split('-').map((x) => Number(x))
  if (parts.length === 3 && !parts.some((n) => Number.isNaN(n))) {
    const dt = new Date(parts[0], parts[1] - 1, parts[2])
    const wk = WEEKDAYS[dt.getDay()]
    return `今天是 ${parts[0]}年${parts[1]}月${parts[2]}日 ${wk}`
  }
  const now = new Date()
  return `今天是 ${now.getFullYear()}年${now.getMonth() + 1}月${now.getDate()}日 ${WEEKDAYS[now.getDay()]}`
})

function isEventsProject(p: Project): boolean {
  if (p.group_kind !== undefined) return p.group_kind === 'events'
  if (p.group_id !== null && p.group_id !== undefined) {
    return store.state.groups.find((g) => g.id === p.group_id)?.kind === 'events'
  }
  return false
}

const HEALTH_LABELS: Record<ProjectHealthLevel, string> = {
  normal: '正常',
  attention: '关注',
  risk: '风险',
  severe: '严重'
}

function isValidHealthLevel(val: unknown): val is ProjectHealthLevel {
  return val === 'normal' || val === 'attention' || val === 'risk' || val === 'severe'
}

// ==================== 个人在各项目下的未完成事项统计（基于 /api/work-items?scope=mine） ====================
const myProjectWorkItemStats = computed(() => {
  const map = new Map<number, { open: number; remediationOpen: number }>()
  for (const w of myWorkItems.value) {
    if (w.status === 'done') continue
    const targetIds =
      Array.isArray(w.project_ids) && w.project_ids.length > 0
        ? w.project_ids
        : [w.project_id]
    const seen = new Set<number>()
    for (const pid of targetIds) {
      if (!pid || seen.has(pid)) continue
      seen.add(pid)
      let st = map.get(pid)
      if (!st) {
        st = { open: 0, remediationOpen: 0 }
        map.set(pid, st)
      }
      st.open += 1
      if (w.item_kind !== 'todo') st.remediationOpen += 1
    }
  }
  return map
})

// ==================== 三栏工作台分组（严格以 GET /api/workbench 返回为准，不伪造本地估算） ====================
const GROUP_ORDER: Record<string, number> = {
  mine: 0,
  today: 1,
  risks: 2
}

const workbenchGroups = computed<WorkbenchGroup[]>(() => {
  if (!workbenchData.value || snapshotUserId.value !== currentUserId.value) {
    return []
  }
  const apiGroups = workbenchData.value.groups
  if (!Array.isArray(apiGroups)) return []
  return apiGroups
    .slice()
    .sort((a, b) => (GROUP_ORDER[a.key] ?? 9) - (GROUP_ORDER[b.key] ?? 9))
})

const selectedRef = ref<{ groupKey: string; itemKey: string } | null>(null)
const userToggledSelection = ref(false)

function pickDefaultSelection(groups: WorkbenchGroup[]): { groupKey: string; itemKey: string } | null {
  const byKey = new Map(groups.map((g) => [g.key, g]))
  const todayGroup = byKey.get('today')
  if (todayGroup) {
    const overdueItem = todayGroup.items.find((it) => it.key === 'overdue' && it.count > 0)
    if (overdueItem) return { groupKey: todayGroup.key, itemKey: overdueItem.key }
    const anyToday = todayGroup.items.find((it) => it.count > 0)
    if (anyToday) return { groupKey: todayGroup.key, itemKey: anyToday.key }
  }
  const risksGroup = byKey.get('risks')
  if (risksGroup) {
    const anyRisk = risksGroup.items.find((it) => it.count > 0)
    if (anyRisk) return { groupKey: risksGroup.key, itemKey: anyRisk.key }
  }
  const mineGroup = byKey.get('mine')
  if (mineGroup) {
    const anyMine = mineGroup.items.find((it) => it.count > 0)
    if (anyMine) return { groupKey: mineGroup.key, itemKey: anyMine.key }
    if (mineGroup.items[0]) return { groupKey: mineGroup.key, itemKey: mineGroup.items[0].key }
  }
  const firstGroup = groups[0]
  if (firstGroup && firstGroup.items[0]) {
    return { groupKey: firstGroup.key, itemKey: firstGroup.items[0].key }
  }
  return null
}

watch(
  workbenchGroups,
  (groups) => {
    if (!groups.length) return
    if (selectedRef.value) {
      const exists = groups.some(
        (g) =>
          g.key === selectedRef.value?.groupKey &&
          g.items.some((it) => it.key === selectedRef.value?.itemKey)
      )
      if (exists) return
    }
    if (!userToggledSelection.value) {
      selectedRef.value = pickDefaultSelection(groups)
    }
  },
  { immediate: true }
)

function isStatSelected(groupKey: string, itemKey: string): boolean {
  return Boolean(
    selectedRef.value &&
      selectedRef.value.groupKey === groupKey &&
      selectedRef.value.itemKey === itemKey
  )
}

function selectStatItem(groupKey: string, item: WorkbenchStatItem) {
  userToggledSelection.value = true
  if (isStatSelected(groupKey, item.key)) {
    selectedRef.value = null
    return
  }
  selectedRef.value = { groupKey, itemKey: item.key }
  detailRowsPager.resetPage()
}

function clearSelection() {
  userToggledSelection.value = true
  selectedRef.value = null
}

const selectedStat = computed(() => {
  const sel = selectedRef.value
  if (!sel) return null
  const group = workbenchGroups.value.find((g) => g.key === sel.groupKey)
  if (!group) return null
  const item = group.items.find((it) => it.key === sel.itemKey)
  if (!item) return null
  return {
    groupKey: group.key,
    groupLabel: group.label,
    item
  }
})

const selectedRows = computed<WorkbenchRow[]>(() => selectedStat.value?.item.rows || [])
const detailRowsPager = useClientPagination(selectedRows, 8)

type StatTone = 'neutral' | 'primary' | 'warning' | 'danger'

function statToneOf(groupKey: string, item: WorkbenchStatItem): StatTone {
  if (!item.count || item.count <= 0) return 'neutral'
  switch (item.key) {
    case 'overdue':
    case 'delayed':
    case 'jira_error':
      return 'danger'
    case 'today':
    case 'due_soon':
    case 'reports':
    case 'conclusions':
    case 'blocked':
    case 'stale':
    case 'milestones':
      return 'warning'
    case 'pending':
    case 'todo':
    case 'short_remediation':
    case 'long_remediation':
    case 'meetings':
      return 'primary'
  }
  if (groupKey === 'risks' || groupKey === 'today') return 'warning'
  return 'primary'
}

function normalizeAppRoute(rawRoute: string): string {
  let target = rawRoute.trim()
  if (!target.startsWith('/')) target = `/${target}`
  const base = appBasePath().replace(/\/+$/, '')
  if (base && base !== '' && (target === base || target.startsWith(`${base}/`))) {
    target = target.slice(base.length) || '/'
  }
  return target
}

interface StatListLinkMeta {
  label: string
  to: RouteLocationRaw
}

/**
 * 仅对存在 100% 语义等价列表筛选参数的指标提供列表跳转按钮；
 * 对于 delayed / milestones / reports / conclusions / meetings 等无 1:1 列表过滤器的指标返回 null，
 * 直接在下方展开后端精确 rows 供逐行定位跳转，绝不跳会漏数据的 health=risk。
 */
function resolveExactStatListLink(
  groupKey: string,
  item: WorkbenchStatItem
): StatListLinkMeta | null {
  const scope = groupKey === 'risks' ? 'team' : 'mine'

  switch (item.key) {
    case 'pending':
      return {
        label: '前往待办列表筛选 ›',
        to: { path: '/todos', query: { scope: 'mine', filter: 'pending' } }
      }
    case 'todo':
      return {
        label: '前往待办列表筛选 ›',
        to: { path: '/todos', query: { scope: 'mine', kind: 'todo', filter: 'pending' } }
      }
    case 'short_remediation':
      return {
        label: '前往待办列表筛选 ›',
        to: {
          path: '/todos',
          query: { scope: 'mine', kind: 'short_remediation', filter: 'pending' }
        }
      }
    case 'long_remediation':
      return {
        label: '前往待办列表筛选 ›',
        to: {
          path: '/todos',
          query: { scope: 'mine', kind: 'long_remediation', filter: 'pending' }
        }
      }
    case 'today':
      return {
        label: '前往待办列表筛选 ›',
        to: { path: '/todos', query: { scope: 'mine', filter: 'today' } }
      }
    case 'due_soon':
      return {
        label: '前往待办列表筛选 ›',
        to: { path: '/todos', query: { scope: 'mine', filter: 'due_soon' } }
      }
    case 'overdue':
      return {
        label: '前往待办列表筛选 ›',
        to: { path: '/todos', query: { scope, filter: 'overdue' } }
      }
    case 'blocked':
      return {
        label: '前往待办列表筛选 ›',
        to: { path: '/todos', query: { scope: 'team', filter: 'blocked' } }
      }
    case 'jira_error':
      return {
        label: '前往待办列表筛选 ›',
        to: { path: '/todos', query: { scope: 'team', filter: 'jira_error' } }
      }
    case 'stale':
      return {
        label: '查看管理分析 ›',
        to: { path: '/projects', query: { tab: 'analytics' } }
      }
    default:
      return null
  }
}

const selectedListLink = computed<StatListLinkMeta | null>(() => {
  if (!selectedStat.value) return null
  return resolveExactStatListLink(selectedStat.value.groupKey, selectedStat.value.item)
})

function goSelectedListFilter() {
  if (!selectedListLink.value) return
  void router.push(selectedListLink.value.to)
}

function onRowClick(row: WorkbenchRow) {
  if (!row.route?.trim()) return
  const target = normalizeAppRoute(row.route)
  const task = /^todo-([1-9]\d*)$/.exec(String(row.id))
  if (task) {
    const { path, query } = router.resolve(target)
    void router.push({ path, query: { ...query, todo_id: task[1] } })
  } else {
    void router.push(target)
  }
}

// ==================== 下方概览：我参与的在办项目 & 近期会议 ====================
const myProjects = computed(() => {
  const uid = currentUserId.value
  if (!uid) return []
  return projects.value
    .filter(
      (p) =>
        !p.deleted &&
        !store.isArchivedProject(p) &&
        p.status === 'active' &&
        store.involvesProject(p)
    )
    .map((p) => {
      const baseStats = p.stats || {
        total: 0,
        open: 0,
        done: 0,
        overdue: 0,
        blocked: 0
      }
      const mySt = myProjectWorkItemStats.value.get(p.id) || {
        open: 0,
        remediationOpen: 0
      }
      const health = isValidHealthLevel(p.health)
        ? { level: p.health, label: HEALTH_LABELS[p.health] }
        : null
      return {
        project: p,
        stats: {
          ...baseStats,
          rate: calcRate(baseStats.done, baseStats.total)
        },
        myStats: mySt,
        health
      }
    })
    .sort((a, b) => b.stats.overdue - a.stats.overdue || b.stats.open - a.stats.open)
})

const sortedMeetings = computed(() => {
  const statusRank: Record<string, number> = {
    live: 0,
    locked: 1,
    draft: 2,
    ended: 3
  }
  return meetings.value
    .filter((m) => !m.voided_at)
    .slice()
    .sort((a, b) => {
      const ra = statusRank[a.status] ?? 4
      const rb = statusRank[b.status] ?? 4
      if (ra !== rb) return ra - rb
      if (a.start_date !== b.start_date) return a.start_date > b.start_date ? -1 : 1
      return b.id - a.id
    })
})

const myProjectsPager = useClientPagination(myProjects, 6)
const recentMeetingsPager = useClientPagination(sortedMeetings, 5)

function meetingAgendaCount(m: Meeting): number | null {
  const detail = activeMeetingDetails.value[m.id]
  if (detail && Array.isArray(detail.projects)) {
    return detail.projects.length
  }
  if (Array.isArray(m.projects)) {
    return m.projects.length
  }
  return null
}

// ==================== 快照清理、异常区分与静默实时同步 ====================
let loadSeq = 0
let detailSeq = 0
let unmounted = false
let syncRunning = false
const pendingSyncKinds = new Set<LiveSyncEvent['kind']>()

function clearAllSnapshots() {
  workbenchData.value = null
  snapshotUserId.value = ''
  workbenchError.value = ''
  workbenchStaleWarning.value = ''
  projectListFailed.value = false
  workItemsFailed.value = false
  meetingListFailed.value = false
  projects.value = []
  myWorkItems.value = []
  meetings.value = []
  activeMeetingDetails.value = {}
  selectedRef.value = null
  userToggledSelection.value = false
  detailRowsPager.resetPage()
  myProjectsPager.resetPage()
  recentMeetingsPager.resetPage()
}

function isAuthLossError(err: unknown): boolean {
  return err instanceof ApiError && (err.status === 401 || err.status === 403)
}

function formatLoadError(err: unknown): string {
  if (err instanceof ApiError && err.message) return err.message
  if (err instanceof Error && err.message) return err.message
  return '加载工作台数据失败，请稍后重试'
}

watch([currentUserId, () => store.state.user?.role], ([nextUid, role]) => {
  loadSeq += 1
  detailSeq += 1
  pendingSyncKinds.clear()
  clearAllSnapshots()
  if (nextUid && role !== 'pending' && !unmounted) {
    void loadData(false)
  }
})

function pickVisibleActiveMeetingIds(): number[] {
  return recentMeetingsPager.items.value.filter((m) => m.status !== 'ended').map((m) => m.id)
}

watch(recentMeetingsPager.page, () => {
  if (!workbenchLoading.value && !meetingListFailed.value) {
    void loadActiveMeetingDetails(pickVisibleActiveMeetingIds(), true)
  }
})

async function loadActiveMeetingDetails(ids: number[], mergeIntoExisting = false) {
  if (unmounted) return
  const seq = ++detailSeq
  if (!ids.length) {
    if (!mergeIntoExisting) activeMeetingDetails.value = {}
    return
  }
  const detailResults = await Promise.allSettled(ids.map((id) => api.getMeeting(id)))
  if (unmounted || seq !== detailSeq) return
  const nextMap: Record<number, Meeting> = mergeIntoExisting
    ? { ...activeMeetingDetails.value }
    : {}
  for (const r of detailResults) {
    if (r.status === 'fulfilled' && r.value) {
      nextMap[r.value.id] = r.value
    }
  }
  activeMeetingDetails.value = nextMap
}

function applyWorkbenchFailure(err: unknown, reqUid: string, silent: boolean) {
  if (isAuthLossError(err) || !reqUid || currentUserId.value !== reqUid) {
    clearAllSnapshots()
    workbenchError.value = formatLoadError(err)
    return
  }
  const hasSameUserSnapshot =
    Boolean(workbenchData.value) && snapshotUserId.value === reqUid
  if (hasSameUserSnapshot) {
    workbenchStaleWarning.value = '刷新最新工作台数据失败，当前显示上次成功快照'
    workbenchError.value = ''
  } else {
    workbenchData.value = null
    snapshotUserId.value = ''
    workbenchStaleWarning.value = ''
    workbenchError.value = formatLoadError(err)
  }
  if (!silent) {
    store.notifyError(err, '加载工作台数据失败')
  }
}

async function loadData(silent = false) {
  const reqUid = currentUserId.value
  const seq = ++loadSeq
  const readMode: ListRead = silent ? 'fresh' : 'navigation'
  const hasSameUserSnapshot =
    Boolean(workbenchData.value) && snapshotUserId.value === reqUid

  if (!silent && !hasSameUserSnapshot) {
    loading.value = true
  }
  workbenchLoading.value = true

  try {
    const [wbRes, projRes, workRes, meetingRes] = await Promise.allSettled([
      api.getWorkbenchOverview(),
      api.listProjects(readMode),
      api.listWorkItems({ scope: 'mine' }),
      api.listMeetings(readMode)
    ])
    if (unmounted || seq !== loadSeq) return
    if (currentUserId.value !== reqUid) {
      clearAllSnapshots()
      return
    }

    const authErr = [wbRes, projRes, workRes, meetingRes].find(
      (r): r is PromiseRejectedResult => r.status === 'rejected' && isAuthLossError(r.reason)
    )
    if (authErr) {
      applyWorkbenchFailure(authErr.reason, reqUid, silent)
      return
    }

    projectListFailed.value = projRes.status === 'rejected'
    workItemsFailed.value = workRes.status === 'rejected'
    meetingListFailed.value = meetingRes.status === 'rejected'
    if (projRes.status === 'fulfilled') {
      projects.value = Array.isArray(projRes.value) ? projRes.value : []
    }
    if (workRes.status === 'fulfilled') {
      myWorkItems.value = Array.isArray(workRes.value) ? workRes.value : []
    }
    if (meetingRes.status === 'fulfilled') {
      meetings.value = Array.isArray(meetingRes.value) ? meetingRes.value : []
    }

    if (wbRes.status === 'fulfilled' && wbRes.value && Array.isArray(wbRes.value.groups)) {
      workbenchData.value = wbRes.value
      snapshotUserId.value = reqUid
      workbenchError.value = ''
      workbenchStaleWarning.value = ''
    } else {
      const reason =
        wbRes.status === 'rejected' ? wbRes.reason : new Error('工作台返回数据格式异常')
      applyWorkbenchFailure(reason, reqUid, silent)
    }

    loading.value = false
    if (!meetingListFailed.value) await loadActiveMeetingDetails(pickVisibleActiveMeetingIds(), false)
  } catch (err) {
    if (!unmounted && seq === loadSeq) {
      applyWorkbenchFailure(err, reqUid, silent)
    }
  } finally {
    if (!unmounted && seq === loadSeq) {
      loading.value = false
      workbenchLoading.value = false
      if (pendingSyncKinds.size) void flushPendingSync()
    }
  }
}

async function flushPendingSync() {
  if (unmounted || workbenchLoading.value || syncRunning || pendingSyncKinds.size === 0) return
  syncRunning = true
  try {
    while (!unmounted && !workbenchLoading.value && pendingSyncKinds.size > 0) {
      const batch = new Set(pendingSyncKinds)
      pendingSyncKinds.clear()

      const reqUid = currentUserId.value
      if (!reqUid) {
        clearAllSnapshots()
        return
      }

      const seq = ++loadSeq
      const needWorkItems = batch.has('todo') || batch.has('event') || batch.has('project')
      const needMeetings = batch.has('meeting') || batch.has('summary')
      // 汇报和会议结论也会改变项目最后更新时间及健康度。
      const needProjects = needWorkItems || needMeetings

      let nextProjects: ProjectListItem[] | null = null
      let nextWorkItems: WorkItem[] | null = null
      let nextMeetings: Meeting[] | null = null

      const wbPromise = api.getWorkbenchOverview()
      const sideTasks: Promise<unknown>[] = []

      if (needProjects) {
        sideTasks.push(
          api.listProjects('fresh').then((list) => {
            nextProjects = Array.isArray(list) ? list : []
          })
        )
      }
      if (needWorkItems) {
        sideTasks.push(
          api.listWorkItems({ scope: 'mine' }).then((list) => {
            nextWorkItems = Array.isArray(list) ? list : []
          })
        )
      }
      if (needMeetings) {
        sideTasks.push(
          api.listMeetings('fresh').then((list) => {
            nextMeetings = Array.isArray(list) ? list : []
          })
        )
      }

      const [wbSettled, ...sideSettled] = await Promise.allSettled([wbPromise, ...sideTasks])
      if (unmounted || seq !== loadSeq) return
      if (currentUserId.value !== reqUid) {
        clearAllSnapshots()
        return
      }

      const authErr = [wbSettled, ...sideSettled].find(
        (r): r is PromiseRejectedResult => r.status === 'rejected' && isAuthLossError(r.reason)
      )
      if (authErr) {
        applyWorkbenchFailure(authErr.reason, reqUid, true)
        return
      }

      if (needProjects) projectListFailed.value = nextProjects === null
      if (needWorkItems) workItemsFailed.value = nextWorkItems === null
      if (needMeetings) meetingListFailed.value = nextMeetings === null
      if (nextProjects !== null) projects.value = nextProjects
      if (nextWorkItems !== null) myWorkItems.value = nextWorkItems
      if (nextMeetings !== null) meetings.value = nextMeetings

      if (
        wbSettled.status === 'fulfilled' &&
        wbSettled.value &&
        Array.isArray(wbSettled.value.groups)
      ) {
        workbenchData.value = wbSettled.value
        snapshotUserId.value = reqUid
        workbenchError.value = ''
        workbenchStaleWarning.value = ''
      } else {
        const reason =
          wbSettled.status === 'rejected'
            ? wbSettled.reason
            : new Error('工作台返回数据格式异常')
        applyWorkbenchFailure(reason, reqUid, true)
      }

      if (!meetingListFailed.value && (needMeetings || needProjects)) {
        await loadActiveMeetingDetails(pickVisibleActiveMeetingIds(), true)
      }
    }
  } finally {
    syncRunning = false
    if (!unmounted && pendingSyncKinds.size > 0) {
      void flushPendingSync()
    }
  }
}

let offSync: (() => void) | null = null

onMounted(() => {
  void loadData(false)
  offSync = store.onLiveSync((ev) => {
    if (unmounted || ev.kind === 'present') return
    if (ev.kind === 'catalog') {
      void store.refreshCatalog()
      return
    }
    if (
      ev.kind === 'todo' ||
      ev.kind === 'project' ||
      ev.kind === 'meeting' ||
      ev.kind === 'event' ||
      ev.kind === 'summary'
    ) {
      pendingSyncKinds.add(ev.kind)
      void flushPendingSync()
    }
  })
})

onBeforeUnmount(() => {
  unmounted = true
  loadSeq += 1
  detailSeq += 1
  pendingSyncKinds.clear()
  if (offSync) offSync()
})
</script>

<template>
  <div>
    <!-- 页头：工作台、今日日期与工作总结入口 -->
    <div class="page-hd wk-page-hd">
      <h1 class="t-h1">工作台</h1>
      <div class="flex items-center gap-3">
        <span class="head-date">{{ todayHeaderText }}</span>
        <RouterLink class="btn btn-sm" to="/work-summaries">工作总结</RouterLink>
      </div>
    </div>

    <!-- 同身份刷新失败时的显式快照提示条 -->
    <div
      v-if="workbenchStaleWarning && workbenchGroups.length > 0"
      class="wb-stale-banner"
      role="alert"
    >
      <span>{{ workbenchStaleWarning }}</span>
      <button
        type="button"
        class="btn btn-sm"
        :disabled="workbenchLoading"
        @click="loadData(false)"
      >
        {{ workbenchLoading ? '重试中…' : '重试' }}
      </button>
    </div>

    <!-- 1. 三栏统一工作台核心看板（我的工作 / 今日重点 / 项目风险） -->
    <section class="sec" aria-label="工作台核心指标看板">
      <div v-if="loading" class="wb-board-grid">
        <div v-for="col in 3" :key="col" class="wb-group-card">
          <div class="skeleton" style="width: 40%; height: 18px" />
          <div v-for="row in 5" :key="row" class="skeleton" style="width: 92%" />
        </div>
      </div>

      <!-- 首次加载或失权失败：明确报错与重试按钮，绝不伪造兜底数字 -->
      <div v-else-if="workbenchError && workbenchGroups.length === 0" class="panel empty wb-error-panel">
        <div class="ico">!</div>
        <p>{{ workbenchError }}</p>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          :disabled="workbenchLoading"
          @click="loadData(false)"
        >
          {{ workbenchLoading ? '加载中…' : '重试加载' }}
        </button>
      </div>

      <div v-else class="wb-board-grid">
        <div
          v-for="group in workbenchGroups"
          :key="group.key"
          class="wb-group-card"
          :class="`wb-group-${group.key}`"
        >
          <div class="wb-group-hd">
            <span class="wb-group-dot" aria-hidden="true" />
            <h2>{{ group.label }}</h2>
          </div>

          <div class="wb-stat-list" role="group" :aria-label="group.label">
            <button
              v-for="item in group.items"
              :key="item.key"
              type="button"
              class="wb-stat-btn"
              :class="[
                `tone-${statToneOf(group.key, item)}`,
                { active: isStatSelected(group.key, item.key) }
              ]"
              :aria-pressed="isStatSelected(group.key, item.key)"
              @click="selectStatItem(group.key, item)"
            >
              <span class="wb-stat-label">{{ item.label }}</span>
              <span class="wb-stat-right">
                <span class="wb-stat-count t-num">{{ item.count }}</span>
                <span class="wb-stat-arrow" aria-hidden="true">›</span>
              </span>
            </button>
          </div>
        </div>
      </div>
    </section>

    <!-- 2. 当前选中指标明细面板 -->
    <section
      v-if="!loading && selectedStat"
      class="sec wb-detail-panel"
      aria-live="polite"
    >
      <div class="wb-detail-hd">
        <div class="wb-detail-title-wrap">
          <span class="tag tag-processing">{{ selectedStat.groupLabel }}</span>
          <h3 class="wb-detail-title">{{ selectedStat.item.label }}</h3>
          <span
            class="tag t-num"
            :class="
              statToneOf(selectedStat.groupKey, selectedStat.item) === 'danger'
                ? 'tag-error'
                : statToneOf(selectedStat.groupKey, selectedStat.item) === 'warning'
                  ? 'tag-warning'
                  : 'tag-default'
            "
          >
            共 {{ selectedStat.item.count }} 项
          </span>
        </div>

        <div class="wb-detail-actions">
          <button
            v-if="selectedListLink"
            type="button"
            class="btn btn-primary btn-sm"
            @click="goSelectedListFilter"
          >
            {{ selectedListLink.label }}
          </button>
          <button type="button" class="btn btn-sm" @click="clearSelection">
            收起
          </button>
        </div>
      </div>

      <template v-if="selectedRows.length > 0">
        <div class="wb-detail-rows">
          <button
            v-for="row in detailRowsPager.items.value"
            :key="`${selectedStat.groupKey}-${selectedStat.item.key}-${row.id}`"
            type="button"
            class="wb-detail-row"
            @click="onRowClick(row)"
          >
            <div class="wb-row-main">
              <div class="wb-row-title ellipsis">{{ row.title }}</div>
              <div v-if="row.subtitle" class="wb-row-sub ellipsis">{{ row.subtitle }}</div>
            </div>
            <span class="wb-row-go">查看 ›</span>
          </button>
        </div>

        <div v-if="detailRowsPager.totalPages.value > 1" class="wb-detail-ft">
          <CompactPagination
            v-model:page="detailRowsPager.page.value"
            :page-size="detailRowsPager.pageSize.value"
            :total="detailRowsPager.total.value"
            compact
            hide-single-page
            unit="项"
            style="margin-left: auto"
          />
        </div>
      </template>

      <div v-else class="wb-detail-empty">
        <p>当前「{{ selectedStat.item.label }}」暂无待处理记录。</p>
        <button
          v-if="selectedListLink"
          type="button"
          class="btn btn-sm"
          @click="goSelectedListFilter"
        >
          {{ selectedListLink.label }}
        </button>
      </div>
    </section>

    <!-- 3. 紧凑概览：我参与的在办项目 -->
    <section v-if="!workbenchError" class="sec">
      <div class="sec-hd">
        <div class="flex items-center gap-2">
          <h3>我参与的在办项目</h3>
          <span v-if="!loading && !projectListFailed" class="t-xs t-3 t-num">({{ myProjects.length }})</span>
        </div>
        <div class="flex items-center gap-3">
          <RouterLink
            class="t-sm"
            :to="{ path: '/projects', query: { tab: 'analytics' } }"
          >
            管理分析 ›
          </RouterLink>
          <RouterLink class="t-sm" :to="{ path: '/projects', query: { mine: '1' } }">
            项目管理 ›
          </RouterLink>
        </div>
      </div>

      <div v-if="loading" class="proj-grid">
        <div v-for="i in 3" :key="i" class="proj-card" style="cursor: default">
          <div class="skeleton" style="width: 60%" />
          <div class="skeleton" style="width: 40%" />
          <div class="skeleton" style="width: 80%; margin-bottom: 0" />
        </div>
      </div>

      <div v-else-if="projectListFailed || workItemsFailed" class="wb-stale-banner" role="alert">
        <span>{{ projectListFailed ? '在办项目加载失败' : '个人待办统计加载失败' }}</span>
        <button type="button" class="btn btn-sm" :disabled="workbenchLoading" @click="loadData(false)">重试</button>
      </div>
      <template v-else-if="myProjects.length > 0">
        <div class="proj-grid">
          <button
            v-for="{ project: p, stats: st, myStats, health } in myProjectsPager.items.value"
            :key="p.id"
            type="button"
            class="proj-card"
            @click="router.push(buildProjectDetailLocation(p.id, { from: '/workbench' }))"
          >
            <div class="pn-row">
              <div class="pn" :title="p.name">{{ p.name }}</div>
              <span v-if="isEventsProject(p)" class="tag tag-processing">事件维护</span>
              <span
                v-if="health"
                class="proj-health-pill"
                :class="`php-${health.level}`"
              >
                <span class="health-dot" :class="`hd-${health.level}`" aria-hidden="true" />
                <span>{{ health.label }}</span>
              </span>
            </div>

            <div class="pm ellipsis">
              {{ store.groupName(p.group_id) }} · 汇报人 {{ store.personName(p.reporter) }}
              <template v-if="myStats.open > 0">
                · <span class="t-primary t-num">我的未完 {{ myStats.open }}</span>
              </template>
            </div>

            <div v-if="isEventsProject(p)" class="pr">
              <span class="t-num">事件 {{ p.event_count ?? 0 }} 条</span>
              <span v-if="myStats.remediationOpen > 0" class="t-num t-primary">
                · 我的整改 {{ myStats.remediationOpen }}
              </span>
              <span style="margin-left: auto" class="t-num">
                {{
                  p.last_event_at
                    ? `更新 ${formatDateTime(p.last_event_at).slice(5, 16)}`
                    : '暂无事件更新'
                }}
              </span>
            </div>
            <div v-else class="pr">
              <ProgressBar :rate="st.rate" width="72px" />
              <span style="margin-left: auto" class="t-num">
                未完成 {{ st.open }}
                <template v-if="st.overdue > 0">
                  · <b class="t-error">逾期 {{ st.overdue }}</b>
                </template>
              </span>
            </div>
          </button>
        </div>

        <CompactPagination
          v-model:page="myProjectsPager.page.value"
          :page-size="myProjectsPager.pageSize.value"
          :total="myProjectsPager.total.value"
          compact
          hide-single-page
          unit="个项目"
          class="wk-pager"
        />
      </template>

      <div v-else class="wk-empty">
        暂无参与中的进行中项目，请联系管理员或系统 SRE 加入项目
      </div>
    </section>

    <!-- 4. 近期会议 -->
    <section v-if="!workbenchError" class="sec">
      <div class="sec-hd">
        <h3>近期会议</h3>
        <div class="flex items-center gap-3">
          <RouterLink v-if="store.canCreateMeeting.value" class="btn btn-sm" to="/meetings/new">
            + 创建会议
          </RouterLink>
          <RouterLink class="t-sm" to="/meetings">会议中心 ›</RouterLink>
        </div>
      </div>

      <div v-if="loading" class="panel">
        <div class="skeleton" style="width: 50%" />
        <div class="skeleton" style="width: 35%; margin-bottom: 0" />
      </div>

      <div v-else-if="meetingListFailed" class="wb-stale-banner" role="alert">
        <span>近期会议加载失败</span>
        <button type="button" class="btn btn-sm" :disabled="workbenchLoading" @click="loadData(false)">重试</button>
      </div>
      <template v-else-if="sortedMeetings.length > 0">
        <div class="pending-list">
          <button
            v-for="m in recentMeetingsPager.items.value"
            :key="m.id"
            type="button"
            class="todo-item clickable-row"
            @click="router.push(`/meetings/${m.id}`)"
          >
            <span class="tag" :class="meetingStatusTagClass(m.status)">
              {{ meetingStatusLabel(m.status) }}
            </span>
            <div class="t">
              <div class="tt ellipsis">
                {{
                  m.title ||
                  `${meetingKindLabel(m.kind)} ${shortMd(m.start_date)}–${shortMd(m.end_date)}`
                }}
              </div>
              <div class="ss ellipsis">
                {{ meetingKindLabel(m.kind) }} · 周期 {{ shortMd(m.start_date) }}–{{
                  shortMd(m.end_date)
                }}
                <template v-if="m.scheduled_at">
                  · {{ formatDateTime(m.scheduled_at).slice(0, 16) }}
                </template>
                <template v-if="m.place"> · {{ m.place }}</template>
                · 主持人 {{ store.personName(m.host) }}
                <template v-if="meetingAgendaCount(m) !== null">
                  · {{ meetingAgendaCount(m) }} 个项目
                </template>
              </div>
            </div>
            <span class="t-sm t-primary">进入 ›</span>
          </button>
        </div>

        <CompactPagination
          v-model:page="recentMeetingsPager.page.value"
          :page-size="recentMeetingsPager.pageSize.value"
          :total="recentMeetingsPager.total.value"
          compact
          hide-single-page
          unit="场会议"
          class="wk-pager"
        />
      </template>

      <div v-else class="wk-empty">近期暂无会议安排</div>
    </section>
  </div>
</template>

<style scoped>
.wk-page-hd {
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.head-date {
  font-size: var(--fs-sm);
  color: var(--text-3);
}

.wb-stale-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-4);
  margin-bottom: var(--sp-3);
  border-radius: var(--radius);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  font-size: var(--fs-sm);
}

.wb-error-panel {
  border: 1px solid var(--border);
}

.sec {
  margin-bottom: var(--sp-4);
}

.sec-hd {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
}

.sec-hd h3 {
  font-size: var(--fs-h3);
}

/* 三栏统一工作台看板 */
.wb-board-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--sp-4);
}

.wb-group-card {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-1);
  padding: var(--sp-3) var(--sp-4);
  display: flex;
  flex-direction: column;
}

.wb-group-hd {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding-bottom: var(--sp-2);
  margin-bottom: var(--sp-2);
  border-bottom: 1px solid var(--border-2);
}

.wb-group-hd h2 {
  font-size: var(--fs-h3);
  font-weight: 600;
  color: var(--text-1);
}

.wb-group-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--primary);
  flex-shrink: 0;
}

.wb-group-today .wb-group-dot {
  background: var(--warning);
}

.wb-group-risks .wb-group-dot {
  background: var(--error);
}

.wb-stat-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.wb-stat-btn {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  border: 1px solid var(--border-2);
  background: var(--bg-page);
  color: var(--text-1);
  text-align: left;
  cursor: pointer;
  transition: border-color 0.14s ease, box-shadow 0.14s ease, background-color 0.14s ease,
    transform 0.12s ease;
}

.wb-stat-btn:hover {
  border-color: var(--primary-border);
  background: var(--bg-card);
  box-shadow: var(--shadow-2);
  transform: translateY(-1px);
}

.wb-stat-btn:active {
  transform: translateY(0);
}

.wb-stat-btn:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}

.wb-stat-btn.active {
  background: var(--primary-bg);
  border-color: var(--primary);
  box-shadow: var(--shadow-1);
}

.wb-stat-label {
  font-size: var(--fs-sm);
  color: var(--text-1);
  font-weight: 500;
  min-width: 0;
}

.wb-stat-btn.active .wb-stat-label {
  color: var(--primary-active);
  font-weight: 600;
}

.wb-stat-right {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
  flex-shrink: 0;
}

.wb-stat-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 28px;
  padding: 1px var(--sp-2);
  border-radius: var(--radius-full);
  font-size: var(--fs-body);
  font-weight: 700;
  line-height: 1.3;
  background: var(--bg-card);
  color: var(--text-3);
  border: 1px solid var(--border);
}

.wb-stat-btn.tone-primary .wb-stat-count {
  background: var(--primary-bg);
  border-color: var(--primary-border);
  color: var(--primary);
}

.wb-stat-btn.tone-warning .wb-stat-count {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--warning-text);
}

.wb-stat-btn.tone-danger .wb-stat-count {
  background: var(--error-bg);
  border-color: var(--error-border);
  color: var(--error-text);
}

.wb-stat-arrow {
  color: var(--text-3);
  font-size: var(--fs-body);
  line-height: 1;
}

.wb-stat-btn.active .wb-stat-arrow,
.wb-stat-btn:hover .wb-stat-arrow {
  color: var(--primary);
}

/* 当前选中明细面板 */
.wb-detail-panel {
  background: var(--bg-card);
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-1);
  overflow: hidden;
}

.wb-detail-hd {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4);
  background: color-mix(in srgb, var(--primary-bg) 42%, var(--bg-card));
  border-bottom: 1px solid var(--border-2);
}

.wb-detail-title-wrap {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.wb-detail-title {
  font-size: var(--fs-h3);
  font-weight: 600;
  color: var(--text-1);
}

.wb-detail-actions {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.wb-detail-rows {
  max-height: 360px;
  overflow-y: auto;
}

.wb-detail-row {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg-card);
  border: none;
  border-bottom: 1px solid var(--border-2);
  text-align: left;
  cursor: pointer;
  transition: background-color 0.14s ease;
}

.wb-detail-row:last-child {
  border-bottom: none;
}

.wb-detail-row:hover {
  background: var(--bg-hover);
}

.wb-detail-row:active {
  background: var(--primary-bg);
}

.wb-row-main {
  flex: 1;
  min-width: 0;
}

.wb-row-title {
  font-size: var(--fs-body);
  font-weight: 500;
  color: var(--text-1);
}

.wb-detail-row:hover .wb-row-title {
  color: var(--primary);
}

.wb-row-sub {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: 2px;
}

.wb-row-go {
  font-size: var(--fs-xs);
  color: var(--primary);
  font-weight: 500;
  flex-shrink: 0;
}

.wb-detail-ft {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-4);
  border-top: 1px solid var(--border-2);
  background: var(--bg-card);
}

.wb-detail-empty {
  padding: var(--sp-5) var(--sp-4);
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  color: var(--text-2);
  font-size: var(--fs-sm);
}

/* 项目卡片与统一 CSS 健康度圆点 */
.proj-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--sp-3);
}

.proj-card {
  min-width: 0;
  --php-risk-dot: color-mix(in srgb, var(--warning) 52%, var(--error) 48%);
  --php-risk-bg: color-mix(in srgb, var(--warning-bg) 55%, var(--error-bg) 45%);
  --php-risk-border: color-mix(in srgb, var(--warning-border) 50%, var(--error-border) 50%);
  --php-risk-text: color-mix(in srgb, var(--warning-text) 46%, var(--error-text) 54%);
  width: 100%;
  text-align: left;
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  padding: var(--sp-3) var(--sp-4);
  cursor: pointer;
  border: 1px solid var(--border);
  box-shadow: var(--shadow-1);
  transition: border-color 0.15s ease, box-shadow 0.15s ease, transform 0.12s ease;
}

.proj-card:hover {
  border-color: var(--primary);
  box-shadow: var(--shadow-2);
  transform: translateY(-1px);
}

.proj-card:active {
  transform: translateY(0);
}

.proj-card .pn-row {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin-bottom: var(--sp-1);
}

.proj-card .pn-row .tag {
  flex-shrink: 0;
}

.proj-card .pn {
  overflow-wrap: anywhere;
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-1);
  min-width: 0;
  flex: 1;
}

.proj-health-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 1px var(--sp-2);
  border-radius: var(--radius-full);
  border: 1px solid transparent;
  font-size: var(--fs-xs);
  line-height: 1.25;
  white-space: nowrap;
  flex-shrink: 0;
}

.health-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}

.hd-normal {
  background: var(--success);
}

.hd-attention {
  background: var(--warning);
}

.hd-risk {
  background: var(--php-risk-dot);
}

.hd-severe {
  background: var(--error);
}

.proj-health-pill.php-normal {
  background: var(--success-bg);
  border-color: var(--success-border);
  color: var(--success-text);
}

.proj-health-pill.php-attention {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--warning-text);
}

.proj-health-pill.php-risk {
  background: var(--php-risk-bg);
  border-color: var(--php-risk-border);
  color: var(--php-risk-text);
}

.proj-health-pill.php-severe {
  background: var(--error-bg);
  border-color: var(--error-border);
  color: var(--error-text);
}

.proj-card .pm {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-bottom: var(--sp-2);
}

.proj-card .pr {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.pending-list {
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-1);
  overflow: hidden;
  border: 1px solid var(--border);
}

.todo-item {
  width: 100%;
  text-align: left;
  border: none;
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg-card);
  border-bottom: 1px solid var(--border-2);
  transition: background-color 0.14s ease;
}

.todo-item:last-child {
  border-bottom: none;
}

.todo-item .t {
  flex: 1;
  min-width: 0;
}

.todo-item .t .tt {
  font-size: var(--fs-body);
  color: var(--text-1);
}

.todo-item .t .ss {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: 2px;
}

.todo-item > .tag,
.todo-item > .t-primary {
  flex-shrink: 0;
}

.clickable-row {
  cursor: pointer;
}

.clickable-row:hover {
  background: var(--bg-hover);
}

.clickable-row:active {
  background: var(--primary-bg);
}

.wk-pager {
  margin-top: var(--sp-2);
}

.wk-empty {
  padding: var(--sp-6);
  text-align: center;
  color: var(--text-3);
  font-size: var(--fs-sm);
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  border: 1px solid var(--border);
}

@media (min-width: 2200px) {
  .proj-grid {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }
}

@media (max-width: 1100px) {
  .wb-board-grid {
    grid-template-columns: 1fr;
  }
  .proj-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 680px) {
  .proj-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
