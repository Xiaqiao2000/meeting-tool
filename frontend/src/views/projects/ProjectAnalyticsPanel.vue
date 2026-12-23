<script setup lang="ts">
import ResponsiveTable from '@/components/ResponsiveTable.vue'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import CompactPagination from '@/components/CompactPagination.vue'
import JiraStatus from '@/components/JiraStatus.vue'
import ProgressBar from '@/components/ProgressBar.vue'
import { api, ApiError } from '@/api/client'
import type {
  AnalyticsLoadItem,
  AnalyticsOverviewResponse,
  AnalyticsProjectItem,
  AnalyticsRepeatedIncident,
  ProjectHealthLevel,
  WorkItem
} from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { useAppStore } from '@/stores/app'
import { calcRate, priorityLabel, priorityTagClass, shortDate, todoStatusMeta } from '@/utils/format'
import {
  beijingTodayIso,
  isWorkItemBlocked,
  isWorkItemDone,
  isWorkItemDueSoon,
  isWorkItemNormalOpen,
  isWorkItemOverdue,
  workItemDueDate,
  workItemPriorityRank
} from '@/utils/workItemStatus'

type TableHealthFilter = '' | 'abnormal' | ProjectHealthLevel

const props = withDefaults(
  defineProps<{
    healthFilter?: TableHealthFilter
  }>(),
  {
    healthFilter: ''
  }
)

const emit = defineEmits<{
  (e: 'update:healthFilter', val: TableHealthFilter): void
  (e: 'viewInList', health: TableHealthFilter, keyword: string): void
}>()

const store = useAppStore()

const loading = ref(true)
const refreshing = ref(false)
const errorMsg = ref('')
const staleWarning = ref('')
const snapshotUserId = ref('')
const analytics = ref<AnalyticsOverviewResponse | null>(null)
const currentUserId = computed(() => store.state.user?.id || '')

const selectedHealth = ref<TableHealthFilter>(props.healthFilter || '')
const searchKeyword = ref('')

watch(
  () => props.healthFilter,
  (next) => {
    const normalized: TableHealthFilter = next || ''
    if (selectedHealth.value !== normalized) {
      selectedHealth.value = normalized
      projectPager.resetPage()
    }
  }
)

const HEALTH_META: Record<
  ProjectHealthLevel,
  { label: string; desc: string }
> = {
  normal: {
    label: '正常',
    desc: '进度正常，无明显异常'
  },
  attention: {
    label: '关注',
    desc: '存在临期待办或进度更新不及时'
  },
  risk: {
    label: '风险',
    desc: '存在逾期、延期、阻塞或 Jira 同步异常'
  },
  severe: {
    label: '严重',
    desc: '事项连续阻塞至少 7 天或项目延期至少 14 天'
  }
}

function healthMetaOf(level: ProjectHealthLevel) {
  return HEALTH_META[level] || HEALTH_META.normal
}

const activeAnalytics = computed<AnalyticsOverviewResponse | null>(() => {
  if (!analytics.value || snapshotUserId.value !== currentUserId.value) {
    return null
  }
  return analytics.value
})

const totalHealthProjects = computed(() => {
  const h = activeAnalytics.value?.health
  if (!h) return 0
  return (h.normal || 0) + (h.attention || 0) + (h.risk || 0) + (h.severe || 0)
})

const healthCards = computed(() => {
  const h = activeAnalytics.value?.health || { normal: 0, attention: 0, risk: 0, severe: 0 }
  const total = totalHealthProjects.value
  const keys: ProjectHealthLevel[] = ['normal', 'attention', 'risk', 'severe']
  return keys.map((key) => {
    const count = h[key] ?? 0
    const pct = total > 0 ? Math.round((count / total) * 100) : 0
    return {
      key,
      label: HEALTH_META[key].label,
      desc: HEALTH_META[key].desc,
      count,
      pct,
      widthPct: total > 0 ? (count / total) * 100 : 0
    }
  })
})

function toggleHealthCard(level: ProjectHealthLevel) {
  const next: ProjectHealthLevel | '' = selectedHealth.value === level ? '' : level
  selectedHealth.value = next
  projectPager.resetPage()
  emit('update:healthFilter', next)
}

function selectTableFilter(filter: TableHealthFilter) {
  selectedHealth.value = filter
  projectPager.resetPage()
  emit('update:healthFilter', filter)
}

function handleViewInList() {
  emit('viewInList', selectedHealth.value, searchKeyword.value.trim())
}

const HEALTH_RANK: Record<ProjectHealthLevel, number> = {
  severe: 0,
  risk: 1,
  attention: 2,
  normal: 3
}

const filteredAnalyticsProjects = computed<AnalyticsProjectItem[]>(() => {
  const rows = activeAnalytics.value?.projects || []
  const kw = searchKeyword.value.trim().toLowerCase()
  const hf = selectedHealth.value

  return rows
    .filter((item) => {
      if (hf === 'abnormal' && item.health === 'normal') return false
      if (
        (hf === 'normal' || hf === 'attention' || hf === 'risk' || hf === 'severe') &&
        item.health !== hf
      ) {
        return false
      }
      if (kw) {
        const matchName = item.name.toLowerCase().includes(kw)
        const matchReason = (item.health_reasons || []).some((r) =>
          r.toLowerCase().includes(kw)
        )
        if (!matchName && !matchReason) return false
      }
      return true
    })
    .slice()
    .sort((a, b) => {
      const ra = HEALTH_RANK[a.health] ?? 3
      const rb = HEALTH_RANK[b.health] ?? 3
      if (ra !== rb) return ra - rb
      if (b.overdue !== a.overdue) return b.overdue - a.overdue
      if (b.blocked !== a.blocked) return b.blocked - a.blocked
      return a.id - b.id
    })
})

const projectPager = useClientPagination(filteredAnalyticsProjects, 10)

watch(searchKeyword, () => {
  projectPager.resetPage()
})

// ==================== 6个月延期与完成率趋势 ====================
const trendPoints = computed(() => activeAnalytics.value?.trend || [])

const maxTrendDelayed = computed(() => {
  let max = 0
  for (const pt of trendPoints.value) {
    if (pt.delayed > max) max = pt.delayed
  }
  return Math.max(1, max)
})

function trendDelayedHeightPct(delayed: number): number {
  if (delayed <= 0) return 0
  return Math.max(8, Math.round((delayed / maxTrendDelayed.value) * 100))
}

function trendRateHeightPct(rate: number | null): number {
  if (rate === null || rate === undefined || rate <= 0) return 0
  return Math.max(6, Math.min(100, Math.round(rate)))
}

function shortMonthLabel(month: string): string {
  if (!month) return '—'
  return month.length === 7 ? month.slice(2) : month
}

// ==================== 成员任务负载排行 ====================
const sortedLoadRows = computed<AnalyticsLoadItem[]>(() => {
  const rows = activeAnalytics.value?.load || []
  return rows
    .filter((r) => r.open > 0 || r.overdue > 0 || r.blocked > 0)
    .slice()
    .sort(
      (a, b) =>
        b.open - a.open ||
        b.overdue - a.overdue ||
        b.blocked - a.blocked ||
        a.assignee.localeCompare(b.assignee)
    )
})

const maxLoadOpen = computed(() => {
  let max = 0
  for (const item of sortedLoadRows.value) {
    if (item.open > max) max = item.open
  }
  return Math.max(1, max)
})

// ==================== 原地展开任务明细（取消跳转到项目页/待办页） ====================
type InlineTaskFilter = 'all' | 'open' | 'overdue' | 'blocked' | 'due_soon' | 'normal' | 'done'

const todayIso = computed(() => activeAnalytics.value?.as_of || beijingTodayIso())

function workDueOf(w: WorkItem): string | null {
  return workItemDueDate(w)
}

function isWorkDone(w: WorkItem): boolean {
  return isWorkItemDone(w)
}

function isWorkOverdue(w: WorkItem): boolean {
  return isWorkItemOverdue(w, todayIso.value)
}

function isWorkBlocked(w: WorkItem): boolean {
  return isWorkItemBlocked(w)
}

function isWorkDueSoon(w: WorkItem): boolean {
  return isWorkItemDueSoon(w, todayIso.value)
}

function isWorkNormalOpen(w: WorkItem): boolean {
  return isWorkItemNormalOpen(w, todayIso.value)
}

function workStatusBadge(w: WorkItem): { label: string; cls: string } {
  if (isWorkDone(w)) return { label: '已完成', cls: 'tag-success' }
  if (isWorkOverdue(w)) return { label: '已逾期', cls: 'tag-error' }
  if (isWorkBlocked(w)) return { label: '阻塞中', cls: 'tag-warning' }
  if (isWorkDueSoon(w)) return { label: '临期', cls: 'tag-warning' }
  const m = todoStatusMeta(w)
  return { label: m.label, cls: m.cls }
}

function workKindLabel(kind: WorkItem['item_kind']): string {
  if (kind === 'short_remediation') return '短期整改'
  if (kind === 'long_remediation') return '长期整改'
  return '普通待办'
}

function summarizeTasks(list: WorkItem[]) {
  let done = 0
  let overdue = 0
  let blocked = 0
  let dueSoon = 0
  let normal = 0
  for (const w of list) {
    if (isWorkDone(w)) done++
    else {
      if (isWorkOverdue(w)) overdue++
      if (isWorkBlocked(w)) blocked++
      if (isWorkDueSoon(w)) dueSoon++
      if (isWorkNormalOpen(w)) normal++
    }
  }
  return { total: list.length, open: list.length - done, done, overdue, blocked, dueSoon, normal }
}

function filterTasksByMode(list: WorkItem[], mode: InlineTaskFilter): WorkItem[] {
  const refDay = todayIso.value
  return list
    .filter((w) => {
      if (mode === 'open') return !isWorkDone(w)
      if (mode === 'overdue') return isWorkOverdue(w)
      if (mode === 'blocked') return isWorkBlocked(w)
      if (mode === 'due_soon') return isWorkDueSoon(w)
      if (mode === 'normal') return isWorkNormalOpen(w)
      if (mode === 'done') return isWorkDone(w)
      return true
    })
    .slice()
    .sort(
      (a, b) =>
        workItemPriorityRank(a, refDay) - workItemPriorityRank(b, refDay) ||
        (workDueOf(a) || '9999-12-31').localeCompare(workDueOf(b) || '9999-12-31')
    )
}

// 项目健康度明细原地展开状态（Req 4）
const expandedProjectIds = ref<Set<number>>(new Set())
const projectTaskFilter = reactive<Record<number, InlineTaskFilter>>({})
const projectTasksCache = reactive<Record<number, WorkItem[]>>({})
const projectTasksLoading = reactive<Record<number, boolean>>({})
const projectTasksError = reactive<Record<number, string>>({})
let inlineCacheEpoch = 0

async function ensureProjectTasks(projectId: number, force = false) {
  if (!force && projectTasksCache[projectId]) return
  if (projectTasksLoading[projectId]) return
  const reqUid = currentUserId.value
  const epoch = inlineCacheEpoch
  if (!reqUid) return
  projectTasksLoading[projectId] = true
  projectTasksError[projectId] = ''
  try {
    const rows = await api.listWorkItems({ scope: 'all', project_id: projectId })
    if (unmounted || epoch !== inlineCacheEpoch || currentUserId.value !== reqUid) return
    projectTasksCache[projectId] = Array.isArray(rows) ? rows : []
  } catch (err) {
    if (unmounted || epoch !== inlineCacheEpoch || currentUserId.value !== reqUid) return
    projectTasksError[projectId] = err instanceof ApiError && err.message ? err.message : '加载项目待办失败'
  } finally {
    if (!unmounted && epoch === inlineCacheEpoch) {
      projectTasksLoading[projectId] = false
    }
  }
}

function toggleProjectExpand(projectId: number) {
  const next = new Set(expandedProjectIds.value)
  if (next.has(projectId)) {
    next.delete(projectId)
  } else {
    next.add(projectId)
    if (!projectTaskFilter[projectId]) projectTaskFilter[projectId] = 'open'
    void ensureProjectTasks(projectId)
  }
  expandedProjectIds.value = next
}

// 成员负载排行原地展开 + 悬停预览（Req 5）
const expandedMemberIds = ref<Set<string>>(new Set())
const memberTaskFilter = reactive<Record<string, InlineTaskFilter>>({})
const memberTasksCache = reactive<Record<string, WorkItem[]>>({})
const memberTasksLoading = reactive<Record<string, boolean>>({})
const memberTasksError = reactive<Record<string, string>>({})
const hoveredMemberId = ref<string | null>(null)
let hoverTimer: ReturnType<typeof setTimeout> | null = null

async function ensureMemberTasks(assignee: string, force = false) {
  if (!assignee) return
  if (!force && memberTasksCache[assignee]) return
  if (memberTasksLoading[assignee]) return
  const reqUid = currentUserId.value
  const epoch = inlineCacheEpoch
  if (!reqUid) return
  memberTasksLoading[assignee] = true
  memberTasksError[assignee] = ''
  try {
    const rows = await api.listWorkItems({ scope: 'all', assignee })
    if (unmounted || epoch !== inlineCacheEpoch || currentUserId.value !== reqUid) return
    memberTasksCache[assignee] = Array.isArray(rows) ? rows : []
  } catch (err) {
    if (unmounted || epoch !== inlineCacheEpoch || currentUserId.value !== reqUid) return
    memberTasksError[assignee] = err instanceof ApiError && err.message ? err.message : '加载成员待办失败'
  } finally {
    if (!unmounted && epoch === inlineCacheEpoch) {
      memberTasksLoading[assignee] = false
    }
  }
}

function toggleMemberExpand(assignee: string) {
  if (!assignee) return
  const next = new Set(expandedMemberIds.value)
  if (next.has(assignee)) {
    next.delete(assignee)
  } else {
    next.add(assignee)
    if (!memberTaskFilter[assignee]) memberTaskFilter[assignee] = 'open'
    void ensureMemberTasks(assignee)
  }
  expandedMemberIds.value = next
}

function onMemberHoverStart(assignee: string) {
  if (!assignee) return
  if (hoverTimer) clearTimeout(hoverTimer)
  hoveredMemberId.value = assignee
  void ensureMemberTasks(assignee)
}

function onMemberHoverEnd(assignee: string) {
  if (hoverTimer) clearTimeout(hoverTimer)
  hoverTimer = setTimeout(() => {
    if (hoveredMemberId.value === assignee) hoveredMemberId.value = null
  }, 160)
}

// 逾期事项分布 / 长期未更新项目 / 事件整改清单 / 重复故障 原地展开（Req 8）
const overdueInlineOpen = ref(false)
const overdueInlineLoading = ref(false)
const overdueInlineLoaded = ref(false)
const overdueInlineError = ref('')
const overdueInlineItems = ref<WorkItem[]>([])

async function loadOverdueInline(force = false) {
  if (!force && overdueInlineLoaded.value) return
  if (overdueInlineLoading.value) return
  const reqUid = currentUserId.value
  const epoch = inlineCacheEpoch
  if (!reqUid) return
  overdueInlineLoading.value = true
  overdueInlineError.value = ''
  try {
    const rows = await api.listWorkItems({ scope: 'all', filter: 'overdue' })
    if (unmounted || epoch !== inlineCacheEpoch || currentUserId.value !== reqUid) return
    overdueInlineItems.value = Array.isArray(rows) ? rows : []
    overdueInlineLoaded.value = true
  } catch (err) {
    if (unmounted || epoch !== inlineCacheEpoch || currentUserId.value !== reqUid) return
    overdueInlineError.value = err instanceof ApiError && err.message ? err.message : '加载逾期清单失败'
  } finally {
    if (!unmounted && epoch === inlineCacheEpoch) {
      overdueInlineLoading.value = false
    }
  }
}

async function toggleOverdueInline() {
  overdueInlineOpen.value = !overdueInlineOpen.value
  if (!overdueInlineOpen.value) return
  await loadOverdueInline(false)
}

const expandedStaleIds = ref<Set<number>>(new Set())
function toggleStaleProjectExpand(projectId: number) {
  const next = new Set(expandedStaleIds.value)
  if (next.has(projectId)) next.delete(projectId)
  else {
    next.add(projectId)
    void ensureProjectTasks(projectId)
  }
  expandedStaleIds.value = next
}

const remediationInlineKind = ref<'short_remediation' | 'long_remediation' | null>(null)
const remediationInlineCache = reactive<Record<string, WorkItem[]>>({})
const remediationInlineError = reactive<Record<string, string>>({})
const remediationInlineLoading = ref(false)

async function loadRemediationInline(kind: 'short_remediation' | 'long_remediation', force = false) {
  if (!force && remediationInlineCache[kind]) return
  const reqUid = currentUserId.value
  const epoch = inlineCacheEpoch
  if (!reqUid) return
  remediationInlineLoading.value = true
  remediationInlineError[kind] = ''
  try {
    const rows = await api.listWorkItems({ scope: 'all', kind })
    if (unmounted || epoch !== inlineCacheEpoch || currentUserId.value !== reqUid) return
    remediationInlineCache[kind] = Array.isArray(rows) ? rows : []
  } catch (err) {
    if (unmounted || epoch !== inlineCacheEpoch || currentUserId.value !== reqUid) return
    remediationInlineError[kind] = err instanceof ApiError && err.message ? err.message : '加载整改清单失败'
  } finally {
    if (!unmounted && epoch === inlineCacheEpoch && remediationInlineKind.value === kind) {
      remediationInlineLoading.value = false
    }
  }
}

async function toggleRemediationInline(kind: 'short_remediation' | 'long_remediation') {
  if (remediationInlineKind.value === kind) {
    remediationInlineKind.value = null
    return
  }
  remediationInlineKind.value = kind
  await loadRemediationInline(kind, false)
}

// Use the incident group and project, since refreshing can reorder groups.
const expandedIncident = ref<{ title: string; projectId: number } | null>(null)
function toggleIncidentProjectExpand(title: string, projectId: number) {
  const current = expandedIncident.value
  if (current?.title === title && current.projectId === projectId) {
    expandedIncident.value = null
    return
  }
  expandedIncident.value = { title, projectId }
  void ensureProjectTasks(projectId)
}

function incidentProjectTasksView(proj: AnalyticsRepeatedIncident['projects'][number]) {
  const rows = projectTasksCache[proj.id] || []
  // Only an older response *without* a scope may fall back to project-wide tasks.
  const allowed = Array.isArray(proj.event_ids)
    ? new Set(proj.event_ids.filter((id) => Number.isInteger(id) && id > 0))
    : null
  const tasks = allowed
    ? rows.filter((t) => t.item_kind !== 'todo' && t.event_id != null && allowed.has(t.event_id))
    : rows
  return { tasks: filterTasksByMode(tasks, 'all'), scopedToEvents: allowed !== null }
}

const expandedIncidentView = computed(() => {
  const current = expandedIncident.value
  if (!current) return null
  const incident = activeAnalytics.value?.repeated_incidents.find((row) => row.title === current.title)
  const project = incident?.projects?.find((row) => row.id === current.projectId)
  return project ? { ...current, name: project.name, ...incidentProjectTasksView(project) } : null
})

// ==================== 逾期事项分布 ====================
const overdueBuckets = computed(() => activeAnalytics.value?.overdue_distribution || [])

const totalOverdueCount = computed(() =>
  overdueBuckets.value.reduce((acc, cur) => acc + (cur.count || 0), 0)
)

const maxOverdueBucket = computed(() => {
  let max = 0
  for (const b of overdueBuckets.value) {
    if (b.count > max) max = b.count
  }
  return Math.max(1, max)
})

// ==================== 事件整改完成率 ====================
const remediationSummary = computed(() => {
  const rem = activeAnalytics.value?.remediation || {
    total: 0,
    done: 0,
    rate: null,
    short_total: 0,
    short_done: 0,
    long_total: 0,
    long_done: 0
  }
  const totalRate = rem.rate !== undefined ? rem.rate : calcRate(rem.done, rem.total)
  const shortRate = calcRate(rem.short_done, rem.short_total)
  const longRate = calcRate(rem.long_done, rem.long_total)
  const radius = 38
  const circumference = 2 * Math.PI * radius
  const dashPct = totalRate === null ? 0 : Math.max(0, Math.min(100, totalRate))
  const dashOffset = circumference * (1 - dashPct / 100)
  return {
    ...rem,
    totalRate,
    shortRate,
    longRate,
    radius,
    circumference,
    dashOffset
  }
})

function formatDaysSinceUpdate(days: number | null | undefined): string {
  if (days === null || days === undefined) return '—'
  if (days <= 0) return '今天'
  return `${days} 天`
}

// ==================== 数据加载、快照保护与实时同步 ====================
let loadSeq = 0
let unmounted = false
let activeController: AbortController | null = null

function resetInlineCaches() {
  inlineCacheEpoch += 1
  overdueInlineItems.value = []
  overdueInlineLoaded.value = false
  overdueInlineLoading.value = false
  overdueInlineError.value = ''
  remediationInlineLoading.value = false
  for (const k of Object.keys(projectTasksCache)) delete projectTasksCache[Number(k)]
  for (const k of Object.keys(projectTasksLoading)) delete projectTasksLoading[Number(k)]
  for (const k of Object.keys(projectTasksError)) delete projectTasksError[Number(k)]
  for (const k of Object.keys(memberTasksCache)) delete memberTasksCache[k]
  for (const k of Object.keys(memberTasksLoading)) delete memberTasksLoading[k]
  for (const k of Object.keys(memberTasksError)) delete memberTasksError[k]
  for (const k of Object.keys(remediationInlineCache)) delete remediationInlineCache[k]
  for (const k of Object.keys(remediationInlineError)) delete remediationInlineError[k]
}

function refreshExpandedInlineViews() {
  const projectIdsToRefresh = new Set<number>([
    ...expandedProjectIds.value,
    ...expandedStaleIds.value
  ])
  if (expandedIncidentView.value) projectIdsToRefresh.add(expandedIncidentView.value.projectId)
  else expandedIncident.value = null
  for (const pid of projectIdsToRefresh) {
    void ensureProjectTasks(pid, true)
  }
  for (const uid of expandedMemberIds.value) {
    void ensureMemberTasks(uid, true)
  }
  if (overdueInlineOpen.value) {
    void loadOverdueInline(true)
  }
  if (remediationInlineKind.value) {
    void loadRemediationInline(remediationInlineKind.value, true)
  }
}

function clearSnapshot() {
  analytics.value = null
  snapshotUserId.value = ''
  errorMsg.value = ''
  staleWarning.value = ''
  expandedProjectIds.value = new Set()
  expandedMemberIds.value = new Set()
  expandedStaleIds.value = new Set()
  overdueInlineOpen.value = false
  remediationInlineKind.value = null
  expandedIncident.value = null
  resetInlineCaches()
  projectPager.resetPage()
}

function isAuthLossError(err: unknown): boolean {
  return err instanceof ApiError && (err.status === 401 || err.status === 403)
}

watch(currentUserId, (nextUid, prevUid) => {
  if (nextUid !== prevUid || (snapshotUserId.value && snapshotUserId.value !== nextUid)) {
    loadSeq += 1
    if (activeController) {
      activeController.abort()
      activeController = null
    }
    clearSnapshot()
    if (nextUid && !unmounted) {
      void loadAnalytics(false)
    }
  }
})

async function loadAnalytics(silent = false) {
  if (unmounted) return
  const reqUid = currentUserId.value
  const seq = ++loadSeq
  if (activeController) {
    activeController.abort()
  }
  const controller = new AbortController()
  activeController = controller

  const hasSameUserSnapshot =
    Boolean(analytics.value) && snapshotUserId.value === reqUid

  if (!silent && !hasSameUserSnapshot) {
    loading.value = true
  }
  refreshing.value = true

  try {
    const res = await api.getAnalyticsOverview(undefined, controller.signal)
    if (unmounted || seq !== loadSeq) return
    if (currentUserId.value !== reqUid) {
      clearSnapshot()
      return
    }
    analytics.value = res
    snapshotUserId.value = reqUid
    errorMsg.value = ''
    staleWarning.value = ''
    resetInlineCaches()
    refreshExpandedInlineViews()
  } catch (err) {
    if (unmounted || seq !== loadSeq || controller.signal.aborted) return
    const msg =
      err instanceof ApiError && err.message
        ? err.message
        : err instanceof Error && err.message
          ? err.message
          : '加载管理分析数据失败'

    if (isAuthLossError(err) || !reqUid || currentUserId.value !== reqUid) {
      clearSnapshot()
      errorMsg.value = msg
      return
    }

    if (Boolean(analytics.value) && snapshotUserId.value === reqUid) {
      staleWarning.value = '刷新最新管理分析数据失败，当前显示上次成功快照'
      errorMsg.value = ''
    } else {
      analytics.value = null
      snapshotUserId.value = ''
      staleWarning.value = ''
      errorMsg.value = msg
    }
    if (!silent) {
      store.notifyError(err, '加载管理分析数据失败')
    }
  } finally {
    if (!unmounted && seq === loadSeq) {
      loading.value = false
      refreshing.value = false
    }
  }
}

let offLiveSync: (() => void) | null = null

onMounted(() => {
  void loadAnalytics(false)
  offLiveSync = store.onLiveSync((ev) => {
    if (
      ev.kind === 'project' ||
      ev.kind === 'todo' ||
      ev.kind === 'event' ||
      ev.kind === 'summary' ||
      ev.kind === 'meeting'
    ) {
      void loadAnalytics(true)
    }
  })
})

onBeforeUnmount(() => {
  unmounted = true
  loadSeq += 1
  if (hoverTimer) clearTimeout(hoverTimer)
  if (activeController) {
    activeController.abort()
    activeController = null
  }
  if (offLiveSync) offLiveSync()
})
</script>

<template>
  <div class="analytics-wrap">
    <!-- 顶部状态栏 -->
    <div class="analytics-toolbar">
      <div class="t-sm t-2">
        <template v-if="activeAnalytics?.as_of">
          统计截至 <b class="t-num t-1">{{ activeAnalytics.as_of }}</b> · 在办项目共
          <b class="t-num t-1">{{ totalHealthProjects }}</b> 个
        </template>
        <template v-else>在办项目健康度与管理分析概览</template>
      </div>
      <button
        type="button"
        class="btn btn-sm"
        :disabled="loading || refreshing"
        @click="loadAnalytics(false)"
      >
        {{ loading || refreshing ? '刷新中…' : '刷新分析' }}
      </button>
    </div>

    <!-- 同身份刷新失败时的显式快照提示条 -->
    <div
      v-if="staleWarning && activeAnalytics"
      class="analytics-stale-banner"
      role="alert"
    >
      <span>{{ staleWarning }}</span>
      <button
        type="button"
        class="btn btn-sm"
        :disabled="refreshing"
        @click="loadAnalytics(false)"
      >
        {{ refreshing ? '重试中…' : '重试' }}
      </button>
    </div>

    <!-- 骨架加载态 -->
    <div v-if="loading && !activeAnalytics" class="analytics-skeleton-grid">
      <div class="panel">
        <div class="skeleton" style="width: 35%" />
        <div class="skeleton" style="width: 75%" />
        <div class="skeleton" style="width: 55%; margin-bottom: 0" />
      </div>
      <div class="panel">
        <div class="skeleton" style="width: 45%" />
        <div class="skeleton" style="width: 85%" />
        <div class="skeleton" style="width: 65%; margin-bottom: 0" />
      </div>
    </div>

    <!-- 错误回退态 -->
    <div v-else-if="errorMsg && !activeAnalytics" class="panel empty">
      <div class="ico">!</div>
      <p>{{ errorMsg }}</p>
      <button
        type="button"
        class="btn btn-primary btn-sm"
        :disabled="refreshing"
        @click="loadAnalytics(false)"
      >
        {{ refreshing ? '加载中…' : '重试加载' }}
      </button>
    </div>

    <template v-else-if="activeAnalytics">
      <!-- 历史统计提示条（如实展示后端 warnings，不虚构） -->
      <div
        v-if="activeAnalytics.warnings && activeAnalytics.warnings.length > 0"
        class="analytics-warnings"
        role="status"
      >
        <div v-for="(warn, idx) in activeAnalytics.warnings" :key="idx" class="warning-row">
          <span class="warning-icon" aria-hidden="true">ℹ</span>
          <span>{{ warn }}</span>
        </div>
      </div>

      <!-- 1. 四类项目健康度分布卡片 -->
      <section class="analytics-sec" aria-label="项目健康度分布">
        <div class="health-kpi-grid">
          <button
            v-for="card in healthCards"
            :key="card.key"
            type="button"
            class="health-kpi-card"
            :class="[`tone-${card.key}`, { active: selectedHealth === card.key }]"
            :aria-pressed="selectedHealth === card.key"
            @click="toggleHealthCard(card.key)"
          >
            <div class="hk-top">
              <span class="hk-badge" :class="`hb-${card.key}`">
                <span class="health-dot" :class="`hd-${card.key}`" aria-hidden="true" />
                <span>{{ card.label }}</span>
              </span>
              <span class="hk-pct t-num">{{ card.pct }}%</span>
            </div>
            <div class="hk-num t-num">{{ card.count }}</div>
            <div class="hk-desc">{{ card.desc }}</div>
          </button>
        </div>

        <!-- 四色比例条 -->
        <div
          v-if="totalHealthProjects > 0"
          class="health-ratio-bar"
          role="img"
          :aria-label="`项目健康度占比：正常 ${activeAnalytics.health.normal} 个，关注 ${activeAnalytics.health.attention} 个，风险 ${activeAnalytics.health.risk} 个，严重 ${activeAnalytics.health.severe} 个`"
        >
          <div
            v-for="card in healthCards"
            :key="card.key"
            v-show="card.count > 0"
            class="hr-seg"
            :class="`seg-${card.key}`"
            :style="{ width: `${card.widthPct}%` }"
            :title="`${card.label}：${card.count} 个 (${card.pct}%)`"
          />
        </div>
      </section>

      <!-- 2. 项目健康度明细表 -->
      <section class="analytics-card mb-4" aria-labelledby="analytics-proj-heading">
        <div class="ac-hd ac-hd-wrap">
          <div class="flex items-center gap-2" style="flex-wrap: wrap">
            <h3 id="analytics-proj-heading">项目健康度明细</h3>
            <span class="t-xs t-3 t-num">共 {{ filteredAnalyticsProjects.length }} 个</span>
          </div>
          <div class="ac-controls">
            <div class="chip-group" role="group" aria-label="健康状态快速筛选">
              <button
                type="button"
                class="chip chip-xs"
                :class="{ active: selectedHealth === '' }"
                @click="selectTableFilter('')"
              >
                全部
              </button>
              <button
                type="button"
                class="chip chip-xs"
                :class="{ active: selectedHealth === 'abnormal' }"
                @click="selectTableFilter('abnormal')"
              >
                需关注 ({{
                  (activeAnalytics.health.attention || 0) +
                  (activeAnalytics.health.risk || 0) +
                  (activeAnalytics.health.severe || 0)
                }})
              </button>
              <button
                v-for="card in healthCards"
                :key="card.key"
                type="button"
                class="chip chip-xs"
                :class="{ active: selectedHealth === card.key }"
                @click="selectTableFilter(card.key)"
              >
                <span class="health-dot" :class="`hd-${card.key}`" aria-hidden="true" />
                <span>{{ card.label }}</span>
              </button>
            </div>
            <input
              v-model="searchKeyword"
              type="search"
              class="input input-compact"
              placeholder="搜索项目或风险依据"
              aria-label="搜索项目或风险依据"
            />
            <button type="button" class="btn btn-sm" @click="handleViewInList">
              切回列表视图 ›
            </button>
          </div>
        </div>

        <div v-if="filteredAnalyticsProjects.length === 0" class="ac-empty">
          当前筛选条件下暂无项目
        </div>
        <template v-else>
          <div class="table-wrap" tabindex="0" role="region" aria-labelledby="analytics-proj-heading">
            <ResponsiveTable :stack-below="750" class="analytics-proj-table">
              <thead>
                <tr>
                  <th data-full class="col-ap-name">项目名称</th>
                  <th class="col-ap-health">健康度</th>
                  <th data-full class="col-ap-reasons">判断依据</th>
                  <th class="col-ap-stale">未更新</th>
                  <th class="col-ap-num">待办(在制/总)</th>
                  <th class="col-ap-risk">逾期 / 阻塞</th>
                  <th class="col-ap-rate">完成率</th>
                </tr>
              </thead>
              <tbody>
                <template v-for="proj in projectPager.items.value" :key="proj.id">
                  <tr
                    class="clickable-row"
                    :class="{ 'is-expanded': expandedProjectIds.has(proj.id) }"
                    :aria-expanded="expandedProjectIds.has(proj.id)"
                    @click="toggleProjectExpand(proj.id)"
                  >
                    <td class="col-ap-name">
                      <span class="ap-expand-caret" aria-hidden="true">
                        {{ expandedProjectIds.has(proj.id) ? '▾' : '▸' }}
                      </span>
                      <span class="ap-proj-link">{{ proj.name }}</span>
                    </td>
                    <td class="col-ap-health">
                      <span class="hk-badge" :class="`hb-${proj.health}`">
                        <span class="health-dot" :class="`hd-${proj.health}`" aria-hidden="true" />
                        <span>{{ healthMetaOf(proj.health).label }}</span>
                      </span>
                    </td>
                    <td class="col-ap-reasons">
                      <div
                        v-if="proj.health_reasons && proj.health_reasons.length > 0"
                        class="reason-tags"
                      >
                        <span
                          v-for="(reason, rIdx) in proj.health_reasons"
                          :key="rIdx"
                          class="reason-pill"
                        >
                          {{ reason }}
                        </span>
                      </div>
                      <span v-else class="t-xs t-3">进度正常，无明显异常</span>
                    </td>
                    <td class="col-ap-stale t-num">
                      <span
                        :class="{
                          'stale-warn':
                            proj.days_since_update !== null && proj.days_since_update >= 14
                        }"
                      >
                        {{ formatDaysSinceUpdate(proj.days_since_update) }}
                      </span>
                    </td>
                    <td class="col-ap-num t-num">
                      <b>{{ Math.max(0, proj.total - proj.done) }}</b>
                      <span class="t-3"> / {{ proj.total }}</span>
                      <span v-if="proj.due_soon > 0" class="due-soon-tip">
                        · 临期 {{ proj.due_soon }}
                      </span>
                    </td>
                    <td class="col-ap-risk t-num">
                      <span :class="{ 't-error font-semibold': proj.overdue > 0 }">
                        逾期 {{ proj.overdue }}
                      </span>
                      <span class="t-4"> / </span>
                      <span :class="{ 'blocked-warn font-semibold': proj.blocked > 0 }">
                        阻塞 {{ proj.blocked }}
                      </span>
                    </td>
                    <td class="col-ap-rate">
                      <ProgressBar :rate="proj.rate" width="46px" />
                    </td>
                  </tr>

                  <!-- 原地可隐藏项目待办状态明细（不跳离管理分析页） -->
                  <tr v-if="expandedProjectIds.has(proj.id)" class="ap-inline-row">
                    <td colspan="7" class="ap-inline-cell">
                      <div class="ap-inline-panel" @click.stop>
                        <div class="ap-inline-hd">
                          <div class="chip-group" role="group" :aria-label="`${proj.name} 待办状态筛选`">
                            <button
                              type="button"
                              class="chip chip-xs"
                              :class="{ active: (projectTaskFilter[proj.id] || 'open') === 'open' }"
                              @click="projectTaskFilter[proj.id] = 'open'"
                            >
                              未完成 ({{ summarizeTasks(projectTasksCache[proj.id] || []).open }})
                            </button>
                            <button
                              type="button"
                              class="chip chip-xs"
                              :class="{ active: projectTaskFilter[proj.id] === 'overdue' }"
                              @click="projectTaskFilter[proj.id] = 'overdue'"
                            >
                              逾期 ({{ summarizeTasks(projectTasksCache[proj.id] || []).overdue }})
                            </button>
                            <button
                              type="button"
                              class="chip chip-xs"
                              :class="{ active: projectTaskFilter[proj.id] === 'blocked' }"
                              @click="projectTaskFilter[proj.id] = 'blocked'"
                            >
                              阻塞 ({{ summarizeTasks(projectTasksCache[proj.id] || []).blocked }})
                            </button>
                            <button
                              type="button"
                              class="chip chip-xs"
                              :class="{ active: projectTaskFilter[proj.id] === 'due_soon' }"
                              @click="projectTaskFilter[proj.id] = 'due_soon'"
                            >
                              临期 ({{ summarizeTasks(projectTasksCache[proj.id] || []).dueSoon }})
                            </button>
                            <button
                              type="button"
                              class="chip chip-xs"
                              :class="{ active: projectTaskFilter[proj.id] === 'normal' }"
                              @click="projectTaskFilter[proj.id] = 'normal'"
                            >
                              正常推进 ({{ summarizeTasks(projectTasksCache[proj.id] || []).normal }})
                            </button>
                            <button
                              type="button"
                              class="chip chip-xs"
                              :class="{ active: projectTaskFilter[proj.id] === 'done' }"
                              @click="projectTaskFilter[proj.id] = 'done'"
                            >
                              已完成 ({{ summarizeTasks(projectTasksCache[proj.id] || []).done }})
                            </button>
                            <button
                              type="button"
                              class="chip chip-xs"
                              :class="{ active: projectTaskFilter[proj.id] === 'all' }"
                              @click="projectTaskFilter[proj.id] = 'all'"
                            >
                              全部 ({{ summarizeTasks(projectTasksCache[proj.id] || []).total }})
                            </button>
                          </div>
                          <div class="flex items-center gap-2">
                            <button
                              type="button"
                              class="btn btn-sm"
                              :disabled="projectTasksLoading[proj.id]"
                              @click="ensureProjectTasks(proj.id, true)"
                            >
                              刷新
                            </button>
                            <button
                              type="button"
                              class="btn btn-sm"
                              @click="toggleProjectExpand(proj.id)"
                            >
                              收起 ▴
                            </button>
                          </div>
                        </div>

                        <div v-if="projectTasksLoading[proj.id]" class="t-xs t-3" style="padding: 10px 4px">
                          正在加载「{{ proj.name }}」待办状态…
                        </div>
                        <div v-else-if="projectTasksError[proj.id]" class="t-xs t-error" style="padding: 10px 4px">
                          {{ projectTasksError[proj.id] }}
                        </div>
                        <div
                          v-else-if="filterTasksByMode(projectTasksCache[proj.id] || [], projectTaskFilter[proj.id] || 'open').length === 0"
                          class="t-xs t-3"
                          style="padding: 10px 4px"
                        >
                          当前状态下暂无待办事项
                        </div>
                        <div v-else class="ap-inline-list">
                          <div
                            v-for="task in filterTasksByMode(projectTasksCache[proj.id] || [], projectTaskFilter[proj.id] || 'open')"
                            :key="`${task.item_kind}-${task.id}`"
                            class="ap-inline-task"
                          >
                            <span class="tag ap-mini-tag" :class="workStatusBadge(task).cls">
                              {{ workStatusBadge(task).label }}
                            </span>
                            <span v-if="task.item_kind !== 'todo'" class="tag tag-default ap-mini-tag">
                              {{ workKindLabel(task.item_kind) }}
                            </span>
                            <span class="tag ap-mini-tag" :class="priorityTagClass(task.priority)">
                              {{ priorityLabel(task.priority) }}
                            </span>
                            <span class="ap-task-title" :title="task.title">{{ task.title }}</span>
                            <span v-if="task.block_reason && !isWorkDone(task)" class="t-xs t-error">
                              阻塞：{{ task.block_reason }}
                            </span>
                            <span class="t-xs t-2">{{ task.assignee_name || store.personName(task.assignee) }}</span>
                            <span class="t-xs t-num" :class="isWorkOverdue(task) ? 't-error' : 't-3'">
                              {{ workDueOf(task) ? `截止 ${shortDate(workDueOf(task))}` : '未排期' }}
                            </span>
                            <JiraStatus v-if="task.jira_key || task.sync_state !== 'unlinked'" :item="task" />
                          </div>
                        </div>
                      </div>
                    </td>
                  </tr>
                </template>
              </tbody>
            </ResponsiveTable>
          </div>
          <div v-if="projectPager.totalPages.value > 1" class="ac-ft-pager">
            <CompactPagination
              v-model:page="projectPager.page.value"
              :page-size="projectPager.pageSize.value"
              :total="projectPager.total.value"
              compact
              hide-single-page
              unit="个项目"
            />
          </div>
        </template>
      </section>

      <!-- 3. 双栏：最近 6 个月延期与完成率趋势 & 成员任务负载排行 -->
      <div class="analytics-two-col mb-4">
        <!-- 左：最近 6 个月延期与完成率变化趋势 -->
        <section class="analytics-card" aria-labelledby="analytics-trend-heading">
          <div class="ac-hd">
            <h3 id="analytics-trend-heading">近 6 个月延期与完成率趋势</h3>
            <div class="chart-legend t-xs t-2">
              <span class="legend-item">
                <i class="legend-swatch swatch-rate" aria-hidden="true" />完成率
              </span>
              <span class="legend-item">
                <i class="legend-swatch swatch-delay" aria-hidden="true" />延期项数
              </span>
            </div>
          </div>

          <div v-if="trendPoints.length === 0" class="ac-empty">暂无月度趋势数据</div>
          <template v-else>
            <!-- 柱状对比图 -->
            <div class="trend-bars-stage" role="img" aria-label="近6个月完成率与延期项数柱状对比">
              <div v-for="pt in trendPoints" :key="pt.month" class="trend-col">
                <div class="trend-col-vals t-num">
                  <span class="val-rate">{{ pt.rate === null ? '—' : `${pt.rate}%` }}</span>
                  <span v-if="pt.delayed > 0" class="val-delay">{{ pt.delayed }}</span>
                </div>
                <div class="trend-bar-pair">
                  <div class="trend-bar-track" :title="`完成率：${pt.rate === null ? '—' : pt.rate + '%'}`">
                    <div
                      class="trend-bar-fill fill-rate"
                      :style="{ height: `${trendRateHeightPct(pt.rate)}%` }"
                    />
                  </div>
                  <div class="trend-bar-track" :title="`延期：${pt.delayed} 项`">
                    <div
                      class="trend-bar-fill fill-delay"
                      :style="{ height: `${trendDelayedHeightPct(pt.delayed)}%` }"
                    />
                  </div>
                </div>
                <div class="trend-month t-num">{{ shortMonthLabel(pt.month) }}</div>
              </div>
            </div>

            <!-- 月度明细表格 -->
            <div class="table-wrap trend-table-wrap">
              <table class="table compact-table">
                <thead>
                  <tr>
                    <th>月份</th>
                    <th class="text-right">延期数</th>
                    <th>完成率</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="pt in trendPoints" :key="`row-${pt.month}`">
                    <td class="t-num">{{ pt.month }}</td>
                    <td class="text-right t-num" :class="{ 't-error font-semibold': pt.delayed > 0 }">
                      {{ pt.delayed }}
                    </td>
                    <td>
                      <ProgressBar v-if="pt.rate !== null" :rate="pt.rate" width="56px" />
                      <span v-else class="t-3 t-num">—</span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </template>
        </section>

        <!-- 右：成员任务负载排行 -->
        <section class="analytics-card" aria-labelledby="analytics-load-heading">
          <div class="ac-hd">
            <div>
              <h3 id="analytics-load-heading">成员任务负载排行</h3>
              <div class="t-xs t-3 mt-1">悬停可速览任务状态，点击成员原地展开/收起全部待办（不跳转）。逾期和阻塞可重叠。</div>
            </div>
            <div class="chart-legend t-xs t-2">
              <span class="legend-item">
                <i class="legend-swatch swatch-overdue" aria-hidden="true" />逾期
              </span>
              <span class="legend-item">
                <i class="legend-swatch swatch-blocked" aria-hidden="true" />阻塞
              </span>
              <span class="legend-item">
                <i class="legend-swatch swatch-rate" aria-hidden="true" />在制
              </span>
            </div>
          </div>

          <div v-if="sortedLoadRows.length === 0" class="ac-empty">当前暂无在制任务负载</div>
          <div v-else class="load-list">
            <div
              v-for="(member, idx) in sortedLoadRows"
              :key="member.assignee || idx"
              class="load-item-wrap"
              @mouseenter="onMemberHoverStart(member.assignee)"
              @mouseleave="onMemberHoverEnd(member.assignee)"
            >
              <button
                type="button"
                class="load-row"
                :class="{ 'is-expanded': expandedMemberIds.has(member.assignee) }"
                :aria-expanded="expandedMemberIds.has(member.assignee)"
                @focus="onMemberHoverStart(member.assignee)"
                @blur="onMemberHoverEnd(member.assignee)"
                @click="toggleMemberExpand(member.assignee)"
              >
                <div class="load-head">
                  <span class="load-rank t-num" :class="{ top: idx < 3 }">{{ idx + 1 }}</span>
                  <span class="load-name ellipsis">
                    {{ member.name || store.personName(member.assignee) }}
                  </span>
                  <span class="load-metrics t-num">
                    <span>在制 <b>{{ member.open }}</b></span>
                    <span :class="{ 't-error font-semibold': member.overdue > 0 }">
                      逾期 {{ member.overdue }}
                    </span>
                    <span :class="{ 'blocked-warn font-semibold': member.blocked > 0 }">
                      阻塞 {{ member.blocked }}
                    </span>
                    <span class="t-xs t-primary">
                      {{ expandedMemberIds.has(member.assignee) ? '收起 ▴' : '展开 ▾' }}
                    </span>
                  </span>
                </div>
                <div class="load-bar-outer" aria-hidden="true">
                  <span class="swatch-rate" :style="{ width: `${member.open / maxLoadOpen * 100}%` }" />
                  <span class="swatch-overdue" :style="{ width: `${member.overdue / maxLoadOpen * 100}%` }" />
                  <span class="swatch-blocked" :style="{ width: `${member.blocked / maxLoadOpen * 100}%` }" />
                </div>
              </button>

              <!-- 悬停速览卡（未展开时鼠标悬停立即展示任务状态摘要，无需点击跳转） -->
              <div
                v-if="hoveredMemberId === member.assignee && !expandedMemberIds.has(member.assignee)"
                class="load-hover-preview"
                role="region"
                :aria-label="`${member.name || member.assignee} 任务状态速览`"
              >
                <div v-if="memberTasksLoading[member.assignee]" class="t-xs t-3">正在读取任务状态…</div>
                <template v-else>
                  <div class="flex items-center gap-2 flex-wrap mb-1">
                    <span class="tag tag-error ap-mini-tag">逾期 {{ summarizeTasks(memberTasksCache[member.assignee] || []).overdue }}</span>
                    <span class="tag tag-warning ap-mini-tag">阻塞 {{ summarizeTasks(memberTasksCache[member.assignee] || []).blocked }}</span>
                    <span class="tag tag-warning ap-mini-tag">临期 {{ summarizeTasks(memberTasksCache[member.assignee] || []).dueSoon }}</span>
                    <span class="tag tag-processing ap-mini-tag">正常 {{ summarizeTasks(memberTasksCache[member.assignee] || []).normal }}</span>
                    <span class="t-xs t-3" style="margin-left: auto">点击展开全部</span>
                  </div>
                  <div
                    v-for="task in filterTasksByMode(memberTasksCache[member.assignee] || [], 'open').slice(0, 4)"
                    :key="`hv-${task.item_kind}-${task.id}`"
                    class="load-hover-line"
                  >
                    <span class="tag ap-mini-tag" :class="workStatusBadge(task).cls">{{ workStatusBadge(task).label }}</span>
                    <span class="ellipsis t-xs t-1" style="flex: 1">{{ task.title }}</span>
                    <span class="t-xs t-3 t-num">{{ workDueOf(task) ? shortDate(workDueOf(task)) : '未排期' }}</span>
                  </div>
                </template>
              </div>

              <!-- 点击原地展开成员全部待办（不跳离评审页） -->
              <div v-if="expandedMemberIds.has(member.assignee)" class="load-inline-panel">
                <div class="ap-inline-hd">
                  <div class="chip-group">
                    <button
                      type="button"
                      class="chip chip-xs"
                      :class="{ active: (memberTaskFilter[member.assignee] || 'open') === 'open' }"
                      @click="memberTaskFilter[member.assignee] = 'open'"
                    >
                      未完成 ({{ summarizeTasks(memberTasksCache[member.assignee] || []).open }})
                    </button>
                    <button
                      type="button"
                      class="chip chip-xs"
                      :class="{ active: memberTaskFilter[member.assignee] === 'overdue' }"
                      @click="memberTaskFilter[member.assignee] = 'overdue'"
                    >
                      逾期 ({{ summarizeTasks(memberTasksCache[member.assignee] || []).overdue }})
                    </button>
                    <button
                      type="button"
                      class="chip chip-xs"
                      :class="{ active: memberTaskFilter[member.assignee] === 'blocked' }"
                      @click="memberTaskFilter[member.assignee] = 'blocked'"
                    >
                      阻塞 ({{ summarizeTasks(memberTasksCache[member.assignee] || []).blocked }})
                    </button>
                    <button
                      type="button"
                      class="chip chip-xs"
                      :class="{ active: memberTaskFilter[member.assignee] === 'due_soon' }"
                      @click="memberTaskFilter[member.assignee] = 'due_soon'"
                    >
                      临期 ({{ summarizeTasks(memberTasksCache[member.assignee] || []).dueSoon }})
                    </button>
                    <button
                      type="button"
                      class="chip chip-xs"
                      :class="{ active: memberTaskFilter[member.assignee] === 'normal' }"
                      @click="memberTaskFilter[member.assignee] = 'normal'"
                    >
                      正常 ({{ summarizeTasks(memberTasksCache[member.assignee] || []).normal }})
                    </button>
                    <button
                      type="button"
                      class="chip chip-xs"
                      :class="{ active: memberTaskFilter[member.assignee] === 'done' }"
                      @click="memberTaskFilter[member.assignee] = 'done'"
                    >
                      已完成 ({{ summarizeTasks(memberTasksCache[member.assignee] || []).done }})
                    </button>
                  </div>
                </div>
                <div v-if="memberTasksLoading[member.assignee]" class="t-xs t-3" style="padding: 8px 2px">
                  正在加载成员待办…
                </div>
                <div v-else-if="memberTasksError[member.assignee]" class="t-xs t-error" style="padding: 8px 2px">
                  {{ memberTasksError[member.assignee] }}
                </div>
                <div
                  v-else-if="filterTasksByMode(memberTasksCache[member.assignee] || [], memberTaskFilter[member.assignee] || 'open').length === 0"
                  class="t-xs t-3"
                  style="padding: 8px 2px"
                >
                  当前状态下暂无任务
                </div>
                <div v-else class="ap-inline-list">
                  <div
                    v-for="task in filterTasksByMode(memberTasksCache[member.assignee] || [], memberTaskFilter[member.assignee] || 'open')"
                    :key="`mb-${task.item_kind}-${task.id}`"
                    class="ap-inline-task"
                  >
                    <span class="tag ap-mini-tag" :class="workStatusBadge(task).cls">
                      {{ workStatusBadge(task).label }}
                    </span>
                    <span class="t-xs t-3">[{{ task.project_name || `项目#${task.project_id}` }}]</span>
                    <span class="ap-task-title" :title="task.title">{{ task.title }}</span>
                    <span v-if="task.block_reason && !isWorkDone(task)" class="t-xs t-error">
                      阻塞：{{ task.block_reason }}
                    </span>
                    <span class="t-xs t-num" :class="isWorkOverdue(task) ? 't-error' : 't-3'">
                      {{ workDueOf(task) ? shortDate(workDueOf(task)) : '未排期' }}
                    </span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>
      </div>

      <!-- 4. 双栏：逾期事项分布 & 长期未更新项目清单 -->
      <div class="analytics-two-col mb-4">
        <!-- 左：逾期事项分布 -->
        <section class="analytics-card" aria-labelledby="analytics-overdue-heading">
          <div class="ac-hd">
            <div class="flex items-center gap-2">
              <h3 id="analytics-overdue-heading">逾期事项分布</h3>
              <span class="tag" :class="totalOverdueCount > 0 ? 'tag-error' : 'tag-default'">
                共 {{ totalOverdueCount }} 项
              </span>
            </div>
            <button
              type="button"
              class="btn btn-sm"
              :class="{ 'btn-primary': overdueInlineOpen }"
              :aria-expanded="overdueInlineOpen"
              @click="toggleOverdueInline"
            >
              {{ overdueInlineOpen ? '收起逾期清单 ▴' : '展开逾期清单 ▾' }}
            </button>
          </div>

          <div v-if="overdueBuckets.length === 0 || totalOverdueCount === 0" class="ac-empty">
            当前无逾期未完成事项
          </div>
          <div v-else class="bucket-list">
            <div v-for="bucket in overdueBuckets" :key="bucket.label" class="bucket-row">
              <div class="bucket-label">{{ bucket.label }}</div>
              <div class="bucket-track" aria-hidden="true">
                <div
                  class="bucket-fill"
                  :style="{
                    width: `${
                      bucket.count > 0
                        ? Math.max(6, Math.round((bucket.count / maxOverdueBucket) * 100))
                        : 0
                    }%`
                  }"
                />
              </div>
              <div class="bucket-count t-num">
                <b :class="{ 't-error': bucket.count > 0 }">{{ bucket.count }}</b>
                <span class="t-3">
                  ({{
                    totalOverdueCount > 0
                      ? Math.round((bucket.count / totalOverdueCount) * 100)
                      : 0
                  }}%)
                </span>
              </div>
            </div>
          </div>

          <div v-if="overdueInlineOpen" class="ap-card-inline-box">
            <div v-if="overdueInlineLoading" class="t-xs t-3">正在加载逾期清单…</div>
            <div v-else-if="overdueInlineError" class="flex items-center justify-between gap-2">
              <span class="t-xs t-error">{{ overdueInlineError }}</span>
              <button type="button" class="btn btn-sm" @click="loadOverdueInline(true)">重试</button>
            </div>
            <div v-else-if="overdueInlineItems.length === 0" class="t-xs t-3">暂无逾期未完成事项</div>
            <div v-else class="ap-inline-list">
              <div
                v-for="task in overdueInlineItems"
                :key="`ov-${task.item_kind}-${task.id}`"
                class="ap-inline-task"
              >
                <span class="tag tag-error ap-mini-tag">逾期</span>
                <span class="t-xs t-3">[{{ task.project_name || `项目#${task.project_id}` }}]</span>
                <span class="ap-task-title" :title="task.title">{{ task.title }}</span>
                <span class="t-xs t-2">{{ task.assignee_name || store.personName(task.assignee) }}</span>
                <span class="t-xs t-error t-num">{{ workDueOf(task) ? shortDate(workDueOf(task)) : '—' }}</span>
              </div>
            </div>
          </div>
        </section>

        <!-- 右：长期未更新项目清单 -->
        <section class="analytics-card" aria-labelledby="analytics-stale-heading">
          <div class="ac-hd">
            <div class="flex items-center gap-2">
              <h3 id="analytics-stale-heading">长期未更新项目</h3>
              <span
                class="tag"
                :class="activeAnalytics.stale_projects.length > 0 ? 'tag-warning' : 'tag-success'"
              >
                {{ activeAnalytics.stale_projects.length }} 个
              </span>
            </div>
          </div>

          <div v-if="activeAnalytics.stale_projects.length === 0" class="ac-empty">
            当前在办项目均保持及时更新
          </div>
          <div v-else class="stale-list">
            <div v-for="sp in activeAnalytics.stale_projects" :key="sp.id" class="stale-box">
              <button
                type="button"
                class="stale-row"
                :aria-expanded="expandedStaleIds.has(sp.id)"
                @click="toggleStaleProjectExpand(sp.id)"
              >
                <span class="stale-name ellipsis">{{ sp.name }}</span>
                <span class="tag tag-warning t-num">
                  {{
                    sp.days_since_update !== null && sp.days_since_update !== undefined
                      ? `${sp.days_since_update} 天未更新`
                      : '长期未更新'
                  }}
                </span>
                <span class="t-xs t-primary">{{ expandedStaleIds.has(sp.id) ? '收起 ▴' : '展开待办 ▾' }}</span>
              </button>
              <div v-if="expandedStaleIds.has(sp.id)" class="ap-card-inline-box">
                <div v-if="projectTasksLoading[sp.id]" class="t-xs t-3">正在加载待办…</div>
                <div v-else-if="projectTasksError[sp.id]" class="flex items-center justify-between gap-2">
                  <span class="t-xs t-error">{{ projectTasksError[sp.id] }}</span>
                  <button type="button" class="btn btn-sm" @click="ensureProjectTasks(sp.id, true)">重试</button>
                </div>
                <div
                  v-else-if="filterTasksByMode(projectTasksCache[sp.id] || [], 'open').length === 0"
                  class="t-xs t-3"
                >
                  该项目暂无未完成待办
                </div>
                <div v-else class="ap-inline-list">
                  <div
                    v-for="task in filterTasksByMode(projectTasksCache[sp.id] || [], 'open')"
                    :key="`st-${task.item_kind}-${task.id}`"
                    class="ap-inline-task"
                  >
                    <span class="tag ap-mini-tag" :class="workStatusBadge(task).cls">{{ workStatusBadge(task).label }}</span>
                    <span class="ap-task-title" :title="task.title">{{ task.title }}</span>
                    <span class="t-xs t-2">{{ task.assignee_name || store.personName(task.assignee) }}</span>
                    <span class="t-xs t-3 t-num">{{ workDueOf(task) ? shortDate(workDueOf(task)) : '未排期' }}</span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>
      </div>

      <!-- 5. 双栏：事件整改完成率 & 重复故障统计 -->
      <div class="analytics-two-col">
        <!-- 左：事件整改完成率 -->
        <section class="analytics-card" aria-labelledby="analytics-rem-heading">
          <div class="ac-hd">
            <h3 id="analytics-rem-heading">事件整改完成率</h3>
            <div class="flex gap-2">
              <button
                v-for="kind in (['short_remediation', 'long_remediation'] as const)"
                :key="kind"
                type="button"
                class="btn btn-sm"
                :class="{ 'btn-primary': remediationInlineKind === kind }"
                @click="toggleRemediationInline(kind)"
              >
                {{ kind === 'short_remediation' ? '短期清单' : '长期清单' }} {{ remediationInlineKind === kind ? '▴' : '▾' }}
              </button>
            </div>
          </div>

          <div class="rem-body">
            <div class="rem-ring-box">
              <svg
                class="rem-ring-svg"
                viewBox="0 0 96 96"
                role="img"
                :aria-label="`总体整改完成率 ${
                  remediationSummary.totalRate === null
                    ? '暂无'
                    : remediationSummary.totalRate + '%'
                }`"
              >
                <circle class="ring-bg" cx="48" cy="48" :r="remediationSummary.radius" />
                <circle
                  v-if="remediationSummary.totalRate !== null"
                  class="ring-fg"
                  cx="48"
                  cy="48"
                  :r="remediationSummary.radius"
                  :stroke-dasharray="remediationSummary.circumference"
                  :stroke-dashoffset="remediationSummary.dashOffset"
                />
              </svg>
              <div class="rem-ring-center">
                <div class="rem-rate-val t-num">
                  {{
                    remediationSummary.totalRate === null
                      ? '—'
                      : `${remediationSummary.totalRate}%`
                  }}
                </div>
                <div class="rem-rate-lbl">总完成率</div>
              </div>
            </div>

            <div class="rem-rows">
              <div class="rem-item">
                <div class="rem-item-hd">
                  <span class="t-2">全部整改任务</span>
                  <span class="t-num">
                    <b>{{ remediationSummary.done }}</b> / {{ remediationSummary.total }} 项
                  </span>
                </div>
                <ProgressBar :rate="remediationSummary.totalRate" width="100%" />
              </div>

              <div class="rem-item">
                <div class="rem-item-hd">
                  <span class="t-2">短期整改完成情况</span>
                  <span class="t-num">
                    <b>{{ remediationSummary.short_done }}</b> /
                    {{ remediationSummary.short_total }} 项
                  </span>
                </div>
                <ProgressBar :rate="remediationSummary.shortRate" width="100%" />
              </div>

              <div class="rem-item">
                <div class="rem-item-hd">
                  <span class="t-2">长期整改完成情况</span>
                  <span class="t-num">
                    <b>{{ remediationSummary.long_done }}</b> /
                    {{ remediationSummary.long_total }} 项
                  </span>
                </div>
                <ProgressBar :rate="remediationSummary.longRate" width="100%" />
              </div>
            </div>
          </div>

          <div v-if="remediationInlineKind" class="ap-card-inline-box">
            <div class="flex items-center justify-between mb-2">
              <span class="t-xs t-1" style="font-weight: 600">
                {{ remediationInlineKind === 'short_remediation' ? '短期整改清单' : '长期整改清单' }}
              </span>
              <button type="button" class="btn btn-sm" @click="remediationInlineKind = null">收起 ▴</button>
            </div>
            <div v-if="remediationInlineLoading" class="t-xs t-3">正在加载整改清单…</div>
            <div
              v-else-if="remediationInlineError[remediationInlineKind]"
              class="flex items-center justify-between gap-2"
            >
              <span class="t-xs t-error">{{ remediationInlineError[remediationInlineKind] }}</span>
              <button
                type="button"
                class="btn btn-sm"
                @click="loadRemediationInline(remediationInlineKind, true)"
              >
                重试
              </button>
            </div>
            <div
              v-else-if="(remediationInlineCache[remediationInlineKind] || []).length === 0"
              class="t-xs t-3"
            >
              暂无整改任务
            </div>
            <div v-else class="ap-inline-list">
              <div
                v-for="task in filterTasksByMode(remediationInlineCache[remediationInlineKind] || [], 'all')"
                :key="`rem-${task.id}`"
                class="ap-inline-task"
              >
                <span class="tag ap-mini-tag" :class="workStatusBadge(task).cls">{{ workStatusBadge(task).label }}</span>
                <span class="t-xs t-3">[{{ task.project_name || `项目#${task.project_id}` }}]</span>
                <span class="ap-task-title" :title="task.title">{{ task.title }}</span>
                <span class="t-xs t-2">{{ task.assignee_name || store.personName(task.assignee) }}</span>
                <span class="t-xs t-num" :class="isWorkOverdue(task) ? 't-error' : 't-3'">
                  {{ workDueOf(task) ? shortDate(workDueOf(task)) : '未排期' }}
                </span>
              </div>
            </div>
          </div>
        </section>

        <!-- 右：重复故障统计 -->
        <section class="analytics-card" aria-labelledby="analytics-inc-heading">
          <div class="ac-hd">
            <div class="flex items-center gap-2">
              <h3 id="analytics-inc-heading">重复故障统计</h3>
              <span
                class="tag"
                :class="activeAnalytics.repeated_incidents.length > 0 ? 'tag-warning' : 'tag-default'"
              >
                {{ activeAnalytics.repeated_incidents.length }} 组
              </span>
            </div>
          </div>

          <div v-if="activeAnalytics.repeated_incidents.length === 0" class="ac-empty">
            统计周期内暂无重复故障记录
          </div>
          <div v-else class="incident-list">
            <div
              v-for="inc in activeAnalytics.repeated_incidents"
              :key="inc.title"
              class="incident-item"
            >
              <div class="inc-top">
                <div class="inc-title">{{ inc.title }}</div>
                <span class="tag t-num" :class="inc.count >= 3 ? 'tag-error' : 'tag-warning'">
                  {{ inc.count }} 次
                </span>
              </div>
              <div v-if="inc.projects && inc.projects.length > 0" class="inc-projects">
                <span class="t-xs t-3">关联项目：</span>
                <button
                  v-for="proj in inc.projects"
                  :key="proj.id"
                  type="button"
                  class="inc-proj-btn"
                  @click="toggleIncidentProjectExpand(inc.title, proj.id)"
                >
                  {{ proj.name }} {{ expandedIncident?.title === inc.title && expandedIncident.projectId === proj.id ? '▴' : '▾' }}
                </button>
              </div>
              <div v-if="expandedIncidentView?.title === inc.title" class="ap-card-inline-box mt-2">
                <div v-if="projectTasksLoading[expandedIncidentView.projectId]" class="t-xs t-3">正在加载「{{ expandedIncidentView.name }}」关联任务…</div>
                <div v-else-if="projectTasksError[expandedIncidentView.projectId]" class="flex items-center justify-between gap-2">
                  <span class="t-xs t-error">{{ projectTasksError[expandedIncidentView.projectId] }}</span>
                  <button type="button" class="btn btn-sm" @click="ensureProjectTasks(expandedIncidentView.projectId, true)">重试</button>
                </div>
                <template v-else>
                  <div
                    v-if="!expandedIncidentView.scopedToEvents"
                    class="t-xs t-3 mb-2"
                  >
                    未提供事件明细范围，以下展示「{{ expandedIncidentView.name }}」项目范围全部任务（含历史普通待办）
                  </div>
                  <div
                    v-if="expandedIncidentView.tasks.length === 0"
                    class="t-xs t-3"
                  >
                    {{
                      expandedIncidentView.scopedToEvents
                        ? '该重复故障在此项目下暂无关联整改任务'
                        : '该项目下暂无待办或整改任务'
                    }}
                  </div>
                  <div v-else class="ap-inline-list">
                    <div
                      v-for="task in expandedIncidentView.tasks.slice(0, 8)"
                      :key="`inc-${task.item_kind}-${task.id}`"
                      class="ap-inline-task"
                    >
                      <span class="tag ap-mini-tag" :class="workStatusBadge(task).cls">{{ workStatusBadge(task).label }}</span>
                      <span class="tag tag-default ap-mini-tag">{{ workKindLabel(task.item_kind) }}</span>
                      <span class="ap-task-title" :title="task.title">{{ task.title }}</span>
                      <span class="t-xs t-2">{{ task.assignee_name || store.personName(task.assignee) }}</span>
                    </div>
                    <div
                      v-if="expandedIncidentView.tasks.length > 8"
                      class="t-xs t-3"
                      style="padding-top: 4px"
                    >
                      {{
                        expandedIncidentView.scopedToEvents
                          ? `仅展示该故障前 8 项整改任务（共 ${expandedIncidentView.tasks.length} 项）`
                          : `仅展示该项目前 8 项任务（共 ${expandedIncidentView.tasks.length} 项）`
                      }}
                    </div>
                  </div>
                </template>
              </div>
            </div>
          </div>
        </section>
      </div>
    </template>
  </div>
</template>

<style scoped>
.analytics-wrap {
  --risk-accent: color-mix(in srgb, var(--warning) 52%, var(--error) 48%);
  --risk-bg: color-mix(in srgb, var(--warning-bg) 55%, var(--error-bg) 45%);
  --risk-border: color-mix(in srgb, var(--warning-border) 50%, var(--error-border) 50%);
  --risk-text: color-mix(in srgb, var(--warning-text) 46%, var(--error-text) 54%);
}

.analytics-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
}

.analytics-stale-banner {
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

.analytics-skeleton-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-4);
}

.analytics-warnings {
  background: var(--info-bg);
  border: 1px solid var(--primary-border);
  color: var(--info-text);
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-3);
  margin-bottom: var(--sp-4);
  font-size: var(--fs-xs);
  line-height: 1.55;
}

.warning-row {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-2);
}

.warning-row + .warning-row {
  margin-top: var(--sp-1);
}

.warning-icon {
  font-weight: 700;
  flex-shrink: 0;
}

.analytics-sec {
  margin-bottom: var(--sp-4);
}

/* 四态健康度分布卡片 */
.health-kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--sp-3);
}

.health-kpi-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  text-align: left;
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-1);
  cursor: pointer;
  transition: transform 0.14s ease, box-shadow 0.14s ease, border-color 0.14s ease,
    background-color 0.14s ease;
}

.health-kpi-card:hover {
  border-color: var(--primary);
  box-shadow: var(--shadow-2);
  transform: translateY(-1px);
}

.health-kpi-card:active {
  transform: translateY(0);
}

.health-kpi-card.active {
  box-shadow: var(--shadow-2);
}

.health-kpi-card.tone-normal.active {
  border-color: var(--success);
  background: color-mix(in srgb, var(--success-bg) 55%, var(--bg-card));
}

.health-kpi-card.tone-attention.active {
  border-color: var(--warning);
  background: color-mix(in srgb, var(--warning-bg) 60%, var(--bg-card));
}

.health-kpi-card.tone-risk.active {
  border-color: var(--risk-accent);
  background: color-mix(in srgb, var(--risk-bg) 65%, var(--bg-card));
}

.health-kpi-card.tone-severe.active {
  border-color: var(--error);
  background: color-mix(in srgb, var(--error-bg) 60%, var(--bg-card));
}

.hk-top {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
}

.hk-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: var(--ctl-xs);
  padding: 0.12em var(--sp-2);
  border-radius: var(--radius-full);
  font-size: var(--fs-xs);
  font-weight: 500;
  border: 1px solid transparent;
  white-space: nowrap;
}

.health-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}

.health-dot.hd-normal {
  background: var(--success);
}

.health-dot.hd-attention {
  background: var(--warning);
}

.health-dot.hd-risk {
  background: var(--risk-accent);
}

.health-dot.hd-severe {
  background: var(--error);
}

.hb-normal {
  background: var(--success-bg);
  border-color: var(--success-border);
  color: var(--success-text);
}

.hb-attention {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--warning-text);
}

.hb-risk {
  background: var(--risk-bg);
  border-color: var(--risk-border);
  color: var(--risk-text);
}

.hb-severe {
  background: var(--error-bg);
  border-color: var(--error-border);
  color: var(--error-text);
}

.hk-pct {
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.hk-num {
  font-size: var(--fs-kpi);
  font-weight: 700;
  line-height: 1.2;
  margin-top: var(--sp-2);
  color: var(--text-1);
}

.tone-normal .hk-num {
  color: var(--success-text);
}

.tone-attention .hk-num {
  color: var(--warning-text);
}

.tone-risk .hk-num {
  color: var(--risk-text);
}

.tone-severe .hk-num {
  color: var(--error-text);
}

.hk-desc {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: var(--sp-1);
  line-height: 1.4;
}

.health-ratio-bar {
  display: flex;
  height: var(--sp-2);
  border-radius: var(--radius-full);
  overflow: hidden;
  background: var(--fill-muted);
  margin-top: var(--sp-3);
  gap: 2px;
}

.hr-seg {
  height: 100%;
  transition: width 0.2s ease;
}

.seg-normal {
  background: var(--success);
}

.seg-attention {
  background: var(--warning);
}

.seg-risk {
  background: var(--risk-accent);
}

.seg-severe {
  background: var(--error);
}

/* 通用分析卡片 */
.analytics-card {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-1);
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.ac-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border-bottom: 1px solid var(--border-2);
}

.ac-hd-wrap {
  flex-wrap: wrap;
}

.ac-hd h3 {
  font-size: var(--fs-h3);
  font-weight: 600;
}

.ac-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.chip-xs {
  min-height: var(--ctl-sm);
  padding: 0.15em var(--sp-2);
  font-size: var(--fs-xs);
}

.input-compact {
  width: clamp(160px, 12vw, 230px);
  min-height: var(--ctl-sm);
  height: var(--ctl-sm);
  font-size: var(--fs-xs);
}

.ac-empty {
  padding: var(--sp-6) var(--sp-4);
  text-align: center;
  color: var(--text-3);
  font-size: var(--fs-sm);
}

.ac-ft-pager {
  padding: var(--sp-1) var(--sp-4) var(--sp-2);
  border-top: 1px solid var(--border-2);
}

/* 项目健康度明细表 */
.analytics-proj-table th,
.analytics-proj-table td {
  padding: var(--sp-2) var(--sp-3);
  font-size: var(--fs-sm);
}

.clickable-row {
  cursor: pointer;
}

.ap-proj-link {
  font-weight: 500;
  color: var(--text-1);
}

.clickable-row:hover .ap-proj-link {
  color: var(--primary);
}

.col-ap-health {
  width: clamp(88px, 6.5em, 120px);
}

.col-ap-stale {
  width: clamp(88px, 6.2em, 118px);
  white-space: nowrap;
}

.col-ap-num {
  width: clamp(118px, 8.8em, 168px);
  white-space: nowrap;
}

.col-ap-risk {
  width: clamp(128px, 9.2em, 176px);
  white-space: nowrap;
}

.col-ap-rate {
  width: clamp(104px, 7.5em, 140px);
}

.reason-tags {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1);
}

.reason-pill {
  display: inline-flex;
  align-items: center;
  padding: 1px var(--sp-2);
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  border: 1px solid var(--border);
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.stale-warn,
.blocked-warn {
  color: var(--warning-text);
}

.due-soon-tip {
  font-size: var(--fs-xs);
  color: var(--warning-text);
}

.font-semibold {
  font-weight: 600;
}

/* 双栏布局 */
.analytics-two-col {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-4);
}

.chart-legend {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-3);
}

.legend-item {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
}

.legend-swatch {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 2px;
}

.swatch-rate {
  background: var(--primary);
}

.swatch-delay,
.swatch-overdue {
  background: var(--error);
}

.swatch-blocked {
  background: var(--warning);
}

/* 月度趋势柱状图 */
.trend-bars-stage {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(56px, 1fr));
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4) var(--sp-2);
  align-items: end;
}

.trend-col {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--sp-1);
}

.trend-col-vals {
  display: flex;
  align-items: center;
  gap: var(--sp-1);
  font-size: var(--fs-xs);
  min-height: 1.3em;
}

.val-rate {
  color: var(--primary);
  font-weight: 600;
}

.val-delay {
  color: var(--error-text);
}

.trend-bar-pair {
  display: flex;
  align-items: flex-end;
  justify-content: center;
  gap: var(--sp-1);
  height: 92px;
  width: 100%;
  padding-bottom: 2px;
  border-bottom: 1px solid var(--border);
}

.trend-bar-track {
  width: 14px;
  height: 100%;
  background: var(--fill-muted);
  border-radius: var(--radius-sm) var(--radius-sm) 0 0;
  display: flex;
  align-items: flex-end;
  overflow: hidden;
}

.trend-bar-fill {
  width: 100%;
  border-radius: var(--radius-sm) var(--radius-sm) 0 0;
  transition: height 0.2s ease;
}

.fill-rate {
  background: var(--primary);
}

.fill-delay {
  background: var(--error);
}

.trend-month {
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.trend-table-wrap {
  border-top: 1px solid var(--border-2);
}

.compact-table th,
.compact-table td {
  padding: var(--sp-2) var(--sp-4);
  font-size: var(--fs-xs);
}

/* 成员任务负载排行 */
.load-list {
  padding: var(--sp-2) var(--sp-3);
  max-height: 360px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.load-row {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  width: 100%;
  text-align: left;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  border: 1px solid var(--border-2);
  background: var(--bg-card);
  cursor: pointer;
  transition: border-color 0.14s ease, background-color 0.14s ease, box-shadow 0.14s ease;
}

.load-row:hover {
  border-color: var(--primary-border);
  background: var(--bg-hover);
  box-shadow: var(--shadow-1);
}

.load-row:active {
  background: var(--primary-bg);
}

.load-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
}

.load-rank {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 22px;
  height: 20px;
  padding: 0 var(--sp-1);
  border-radius: var(--radius-sm);
  background: var(--fill-muted);
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 600;
  flex-shrink: 0;
}

.load-rank.top {
  background: var(--primary-bg);
  color: var(--primary);
}

.load-name {
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--text-1);
  flex: 1;
}

.load-row:hover .load-name {
  color: var(--primary);
}

.load-metrics {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-2);
  flex-shrink: 0;
}

.load-bar-outer {
  width: 100%;
  display: grid;
  gap: 1px;
}

.load-bar-outer > span {
  height: 3px;
  border-radius: var(--radius-full);
}

/* 逾期分布 */
.bucket-list {
  padding: var(--sp-3) var(--sp-4);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.bucket-row {
  display: grid;
  grid-template-columns: minmax(76px, auto) 1fr minmax(72px, auto);
  align-items: center;
  gap: var(--sp-3);
}

.bucket-label {
  font-size: var(--fs-sm);
  color: var(--text-2);
}

.bucket-track {
  height: 8px;
  border-radius: var(--radius-full);
  background: var(--fill-muted);
  overflow: hidden;
}

.bucket-fill {
  height: 100%;
  border-radius: var(--radius-full);
  background: var(--error);
}

.bucket-count {
  text-align: right;
  font-size: var(--fs-xs);
}

/* 长期未更新项目 */
.stale-list {
  padding: var(--sp-2) var(--sp-3);
  max-height: 280px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.stale-row {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  width: 100%;
  text-align: left;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  border: 1px solid var(--border-2);
  background: var(--bg-card);
  cursor: pointer;
  transition: border-color 0.14s ease, background-color 0.14s ease;
}

.stale-row:hover {
  border-color: var(--primary-border);
  background: var(--bg-hover);
}

.stale-name {
  flex: 1;
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--text-1);
}

.stale-row:hover .stale-name {
  color: var(--primary);
}

/* 事件整改完成率 */
.rem-body {
  padding: var(--sp-4);
  display: flex;
  align-items: center;
  gap: var(--sp-5);
}

.rem-ring-box {
  position: relative;
  width: 96px;
  height: 96px;
  flex-shrink: 0;
}

.rem-ring-svg {
  width: 100%;
  height: 100%;
  transform: rotate(-90deg);
}

.ring-bg {
  fill: none;
  stroke: var(--fill-muted);
  stroke-width: 9;
}

.ring-fg {
  fill: none;
  stroke: var(--primary);
  stroke-width: 9;
  stroke-linecap: round;
  transition: stroke-dashoffset 0.25s ease;
}

.rem-ring-center {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
}

.rem-rate-val {
  font-size: var(--fs-h3);
  font-weight: 700;
  color: var(--primary);
  line-height: 1.1;
}

.rem-rate-lbl {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: 2px;
}

.rem-rows {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.rem-item {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.rem-item-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: var(--fs-xs);
}

/* 重复故障统计 */
.incident-list {
  padding: var(--sp-2) var(--sp-3);
  max-height: 280px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.incident-item {
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  border: 1px solid var(--border-2);
  background: var(--bg-page);
}

.inc-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-2);
}

.inc-title {
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--text-1);
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.inc-projects {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1);
  margin-top: var(--sp-2);
}

.inc-proj-btn {
  display: inline-flex;
  align-items: center;
  padding: 1px var(--sp-2);
  border-radius: var(--radius-sm);
  border: 1px solid var(--primary-border);
  background: var(--bg-card);
  color: var(--primary);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}

.inc-proj-btn:hover {
  background: var(--primary-bg);
  border-color: var(--primary);
}

@media (max-width: 1100px) {
  .health-kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .analytics-two-col,
  .analytics-skeleton-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 640px) {
  .health-kpi-grid {
    grid-template-columns: 1fr;
  }
  .rem-body {
    flex-direction: column;
    align-items: stretch;
  }
  .rem-ring-box {
    margin: 0 auto;
  }
}

.ap-expand-caret {
  display: inline-block;
  width: 14px;
  color: var(--text-3);
  margin-right: 4px;
}
.clickable-row.is-expanded {
  background: var(--primary-bg);
}
.ap-inline-row td.ap-inline-cell {
  padding: 0;
  background: #f8fafd;
  border-bottom: 1px solid var(--border);
}
.ap-inline-panel {
  padding: 12px 16px;
}
.ap-inline-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}
.ap-inline-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 280px;
  overflow-y: auto;
}
.ap-inline-task {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 7px 10px;
  border-radius: var(--radius);
  border: 1px solid var(--border-2);
  background: var(--bg-card);
  font-size: var(--fs-xs);
}
.ap-task-title {
  flex: 1 1 180px;
  min-width: 0;
  color: var(--text-1);
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ap-mini-tag {
  font-size: 11px;
  padding: 1px 6px;
}
.load-item-wrap {
  position: relative;
  display: flex;
  flex-direction: column;
}
.load-row.is-expanded {
  border-color: var(--primary);
  background: var(--primary-bg);
}
.load-hover-preview {
  margin-top: 4px;
  padding: 8px 10px;
  border-radius: var(--radius);
  border: 1px solid var(--primary-border);
  background: #f8fbff;
  box-shadow: var(--shadow-1);
}
.load-hover-line {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 3px 0;
}
.load-inline-panel {
  margin-top: 6px;
  padding: 10px 12px;
  border-radius: var(--radius);
  border: 1px solid var(--primary-border);
  background: #f8fafd;
}
.ap-card-inline-box {
  border-top: 1px solid var(--border-2);
  padding: 10px 14px;
  background: #f8fafd;
}
.stale-box {
  display: flex;
  flex-direction: column;
}
</style>
