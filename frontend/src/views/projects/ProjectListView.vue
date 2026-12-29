<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, useId, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import ProgressBar from '@/components/ProgressBar.vue'
import UnifiedDateFilterBar from '@/components/UnifiedDateFilterBar.vue'
import ProjectAnalyticsPanel from './ProjectAnalyticsPanel.vue'
import ProjectFormDrawer from './ProjectFormDrawer.vue'
import ProjectNavigator from './ProjectNavigator.vue'
import ProjectSummariesHub from './ProjectSummariesHub.vue'
import { api, ApiError } from '@/api/client'
import type { Project, ProjectHealthLevel, ProjectListItem, ProjectStatus } from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { buildProjectDetailLocation } from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import {
  defaultDateFilterState,
  isDateFilterActive,
  parseDateFilterFromQuery,
  serializeDateFilterToQuery,
  toWorkItemDateQuery,
  type UnifiedDateFilterState
} from '@/utils/dateRangeFilter'
import { calcRate, formatDateTime, projectStatusLabel, projectStatusTagClass } from '@/utils/format'
import { manualPopover } from '@/utils/nativePopover'

const store = useAppStore()
const route = useRoute()
const router = useRouter()

type TopTab = 'list' | 'summaries' | 'analytics'
type TableHealthFilter = '' | 'abnormal' | ProjectHealthLevel
type ProjectViewMode = 'cards' | 'table'

const VIEW_MODE_KEY = 'omt.projects.viewMode'
function loadSavedViewMode(): ProjectViewMode {
  try {
    const saved = window.localStorage.getItem(VIEW_MODE_KEY)
    if (saved === 'table' || saved === 'cards') return saved
  } catch {
    // ignore storage restriction
  }
  return 'cards'
}
const viewMode = ref<ProjectViewMode>(loadSavedViewMode())
function setViewMode(mode: ProjectViewMode) {
  if (viewMode.value === mode) return
  closeFollowersPopover(false)
  closeHealthPopover(false)
  viewMode.value = mode
  try {
    window.localStorage.setItem(VIEW_MODE_KEY, mode)
  } catch {
    // ignore
  }
}

const loading = ref(true)
const listError = ref('')
const allProjects = ref<ProjectListItem[]>([])
const nonArchivedProjects = computed(() =>
  allProjects.value.filter((p) => !store.isArchivedProject(p))
)

function parseTaskDateQuery(q: Record<string, unknown>): UnifiedDateFilterState {
  if (!q.task_date_by && q.date_by) {
    return parseDateFilterFromQuery(q, '')
  }
  return parseDateFilterFromQuery(q, 'task_')
}

const taskDateFilter = ref<UnifiedDateFilterState>(
  parseTaskDateQuery(route.query as Record<string, unknown>)
)
const isTaskDateActive = computed(() => isDateFilterActive(taskDateFilter.value))
const taskDateQuerySignature = computed(() =>
  JSON.stringify(toWorkItemDateQuery(taskDateFilter.value))
)
const taskHitsLoading = ref(false)
const taskHitsError = ref('')
const taskHitMap = ref<Map<number, number> | null>(null)
let taskHitsSeq = 0
let taskHitsAbortCtrl: AbortController | null = null

const projects = computed(() => {
  if (!isTaskDateActive.value) return nonArchivedProjects.value
  if (!taskHitMap.value) return []
  return nonArchivedProjects.value.filter((p) => taskHitMap.value!.has(p.id))
})

const activeTopTab = ref<TopTab>('list')
const activeGroupId = ref<number | null>(null)
const quickMine = ref(false)
const searchHealthReasons = ref(false)

// Draft filter inputs & applied filter state (supports both live input and explicit 查询 button)
const draftFilter = reactive({
  keyword: '',
  reporter: '',
  follower: '',
  status: '' as '' | 'active' | 'not_started',
  health: '' as TableHealthFilter
})

const appliedFilter = reactive({
  keyword: '',
  reporter: '',
  follower: '',
  status: '' as '' | 'active' | 'not_started',
  health: '' as TableHealthFilter
})

const HEALTH_LABELS: Record<ProjectHealthLevel, string> = {
  normal: '正常',
  attention: '关注',
  risk: '风险',
  severe: '严重'
}

function parseHealthQuery(raw: unknown): TableHealthFilter {
  return raw === 'abnormal' || isValidHealthLevel(raw) ? raw : ''
}

function isValidHealthLevel(raw: unknown): raw is ProjectHealthLevel {
  return raw === 'normal' || raw === 'attention' || raw === 'risk' || raw === 'severe'
}

function healthOf(proj: Project): {
  level: ProjectHealthLevel
  label: string
  reasons: string[]
  daysSinceUpdate: number | null
} | null {
  if (!isValidHealthLevel(proj.health)) {
    return null
  }
  const level = proj.health
  const days =
    typeof proj.days_since_update === 'number' ? proj.days_since_update : null
  const rawReasons = Array.isArray(proj.health_reasons)
    ? proj.health_reasons.filter((r) => Boolean(r && r.trim()))
    : []
  const reasons =
    rawReasons.length > 0
      ? rawReasons.slice()
      : level === 'normal'
        ? ['进度正常，无明显异常']
        : []

  return {
    level,
    label: HEALTH_LABELS[level],
    reasons,
    daysSinceUpdate: days
  }
}

const drawerOpen = ref(false)
const editingProject = ref<Project | null>(null)
const busyProjectIds = ref<Set<number>>(new Set())

function markProjectBusy(id: number, busy: boolean) {
  const next = new Set(busyProjectIds.value)
  if (busy) next.add(id)
  else next.delete(id)
  busyProjectIds.value = next
}

const archiveModal = reactive({
  open: false,
  project: null as Project | null,
  targetStatus: 'completed' as ProjectStatus,
  submitting: false
})

const deleteModal = reactive({
  open: false,
  project: null as ProjectListItem | null,
  confirmName: '',
  error: '',
  submitting: false
})

const canConfirmDelete = computed(() =>
  Boolean(
    deleteModal.project &&
      deleteModal.confirmName.trim() === deleteModal.project.name.trim() &&
      !deleteModal.submitting
  )
)

function syncQueryToFilters() {
  const q = route.query
  activeTopTab.value =
    q.tab === 'summaries' ? 'summaries' : q.tab === 'analytics' ? 'analytics' : 'list'
  const kw = typeof q.q === 'string' ? q.q : typeof q.keyword === 'string' ? q.keyword : ''
  searchHealthReasons.value = q.search === 'health' && Boolean(kw)
  const rep = typeof q.reporter === 'string' ? q.reporter : ''
  const fol = typeof q.follower === 'string' ? q.follower : ''
  const st =
    q.status === 'not_started' || q.status === 'active'
      ? (q.status as 'active' | 'not_started')
      : ''
  const hl = parseHealthQuery(q.health)
  const gid = typeof q.group_id === 'string' && q.group_id !== '' ? Number(q.group_id) : null
  const isMine = q.filter === 'mine' || q.mine === '1' || q.mine === 'true'

  if (draftFilter.keyword.trim() !== kw || draftFilter.keyword === '') {
    draftFilter.keyword = kw
  }
  draftFilter.reporter = rep
  draftFilter.follower = fol
  draftFilter.status = st || (isMine && q.status !== 'all' ? 'active' : '')
  draftFilter.health = hl

  appliedFilter.keyword = kw.trim()
  appliedFilter.reporter = draftFilter.reporter
  appliedFilter.follower = draftFilter.follower
  appliedFilter.status = draftFilter.status
  appliedFilter.health = draftFilter.health

  const parsedTaskDate = parseTaskDateQuery(q as Record<string, unknown>)
  if (isDateFilterActive(parsedTaskDate) || isDateFilterActive(taskDateFilter.value)) {
    const curSer = JSON.stringify(serializeDateFilterToQuery(taskDateFilter.value, 'task_'))
    const nextSer = JSON.stringify(serializeDateFilterToQuery(parsedTaskDate, 'task_'))
    if (curSer !== nextSer) {
      taskDateFilter.value = parsedTaskDate
    }
  }

  activeGroupId.value = gid && !Number.isNaN(gid) ? gid : null
  quickMine.value = isMine
  projectPagination.resetPage()
}

function cancelTaskHitsRequest() {
  taskHitsSeq += 1
  if (taskHitsAbortCtrl) {
    taskHitsAbortCtrl.abort()
    taskHitsAbortCtrl = null
  }
  taskHitsLoading.value = false
}

async function loadTaskDateHits(silent = false) {
  if (!isDateFilterActive(taskDateFilter.value)) {
    cancelTaskHitsRequest()
    taskHitsError.value = ''
    taskHitMap.value = null
    return
  }
  if (!store.state.user?.id || store.state.user.role === 'pending') {
    cancelTaskHitsRequest()
    taskHitsError.value = ''
    taskHitMap.value = null
    return
  }

  if (taskHitsAbortCtrl) {
    taskHitsAbortCtrl.abort()
  }
  const ctrl = new AbortController()
  taskHitsAbortCtrl = ctrl
  const seq = ++taskHitsSeq

  if (!silent) {
    taskHitsLoading.value = true
    taskHitsError.value = ''
    taskHitMap.value = null
  }

  try {
    const dateQuery = toWorkItemDateQuery(taskDateFilter.value)
    const rows = await api.listWorkItemProjectCounts(dateQuery, ctrl.signal)
    if (ctrl.signal.aborted || seq !== taskHitsSeq) return
    const nextMap = new Map<number, number>()
    for (const item of Array.isArray(rows) ? rows : []) {
      const pid = Number(item.project_id)
      const cnt = Number(item.count)
      if (pid > 0 && cnt > 0) {
        nextMap.set(pid, cnt)
      }
    }
    taskHitMap.value = nextMap
    taskHitsError.value = ''
  } catch (err) {
    if (ctrl.signal.aborted || seq !== taskHitsSeq) return
    if (!silent || (err instanceof ApiError && (err.status === 401 || err.status === 403))) {
      taskHitMap.value = null
    }
    taskHitsError.value =
      err instanceof ApiError && err.message
        ? err.message
        : err instanceof Error && err.message
          ? err.message
          : '加载任务日期命中项目失败，请重试'
  } finally {
    if (seq === taskHitsSeq) {
      taskHitsLoading.value = false
      taskHitsAbortCtrl = null
    }
  }
}

let loadSequence = 0
async function loadData(silent = false) {
  const seq = ++loadSequence
  if (!silent) loading.value = true
  try {
    const rows = await api.listProjects(silent ? 'fresh' : 'navigation')
    if (seq === loadSequence) {
      allProjects.value = rows
      listError.value = ''
    }
  } catch (err) {
    if (seq === loadSequence) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        allProjects.value = []
      }
      listError.value = allProjects.value.length
        ? '刷新项目列表失败，当前显示上次加载结果。'
        : '加载项目列表失败。'
    }
  } finally {
    if (seq === loadSequence) loading.value = false
  }
}

// Group capsules count active ('active') projects per requirement 3.6
const totalActiveCount = computed(() => projects.value.filter((p) => p.status === 'active').length)

const groupCapsules = computed(() => {
  const counts = new Map<number, number>()
  for (const project of projects.value) {
    if (project.status === 'active' && project.group_id !== null) {
      counts.set(project.group_id, (counts.get(project.group_id) ?? 0) + 1)
    }
  }
  return store.activeGroups.value.map((g) => {
    return {
      id: g.id,
      name: g.name,
      kind: g.kind || 'standard',
      count: counts.get(g.id) ?? 0
    }
  })
})

function isEventsProject(proj: Project): boolean {
  if (proj.group_kind !== undefined) {
    return proj.group_kind === 'events'
  }
  if (proj.group_id !== null && proj.group_id !== undefined) {
    return store.state.groups.find((g) => g.id === proj.group_id)?.kind === 'events'
  }
  return false
}

const peopleOptions = computed(() => store.selectableBusinessPeople.value)

const healthCounts = computed(() => {
  const counts: Record<ProjectHealthLevel, number> = {
    normal: 0,
    attention: 0,
    risk: 0,
    severe: 0
  }
  for (const p of projects.value) {
    if (activeGroupId.value !== null && p.group_id !== activeGroupId.value) continue
    const info = healthOf(p)
    if (info) counts[info.level] += 1
  }
  return counts
})

function applySearch(syncUrl = false) {
  appliedFilter.keyword = draftFilter.keyword.trim()
  if (!appliedFilter.keyword) searchHealthReasons.value = false
  appliedFilter.reporter = draftFilter.reporter
  appliedFilter.follower = draftFilter.follower
  appliedFilter.status = draftFilter.status
  appliedFilter.health = draftFilter.health
  projectPagination.resetPage()
  if (syncUrl && activeTopTab.value === 'list') {
    void router.replace(currentListLocation())
  }
}

function onHealthSelectChange() {
  applySearch(true)
}

function onTaskDateFilterChange(next: UnifiedDateFilterState) {
  taskDateFilter.value = next
  projectPagination.resetPage()
  if (activeTopTab.value === 'list') {
    void router.replace(currentListLocation())
  }
}

function resetFilters() {
  searchHealthReasons.value = false
  draftFilter.keyword = ''
  draftFilter.reporter = ''
  draftFilter.follower = ''
  draftFilter.status = ''
  draftFilter.health = ''
  appliedFilter.keyword = ''
  appliedFilter.reporter = ''
  appliedFilter.follower = ''
  appliedFilter.status = ''
  appliedFilter.health = ''
  activeGroupId.value = null
  quickMine.value = false
  taskDateFilter.value = defaultDateFilterState()
  projectPagination.resetPage()
  const preserved: Record<string, string> = {}
  if (typeof route.query.event_start_date === 'string' && route.query.event_start_date) {
    preserved.event_start_date = route.query.event_start_date
  }
  if (typeof route.query.event_end_date === 'string' && route.query.event_end_date) {
    preserved.event_end_date = route.query.event_end_date
  }
  if (Object.keys(route.query).length > 0) {
    void router.replace({ path: '/projects', query: preserved })
  }
}

function currentListLocation() {
  const query: Record<string, unknown> = { ...route.query }
  delete query.keyword
  delete query.tab
  delete query.health
  if (query.filter === 'mine') delete query.filter
  delete query.task_date_by
  delete query.task_date_preset
  delete query.task_date_from
  delete query.task_date_to
  delete query.date_by
  delete query.date_preset
  delete query.date_from
  delete query.date_to
  const taskDateQuery = serializeDateFilterToQuery(taskDateFilter.value, 'task_')
  return {
    path: '/projects',
    query: {
      ...(query as Record<string, string | undefined>),
      group_id: activeGroupId.value ?? undefined,
      q: appliedFilter.keyword || undefined,
      search: searchHealthReasons.value ? 'health' : undefined,
      reporter: appliedFilter.reporter || undefined,
      follower: appliedFilter.follower || undefined,
      status: appliedFilter.status || (quickMine.value ? 'all' : undefined),
      health: appliedFilter.health || undefined,
      mine: quickMine.value ? '1' : undefined,
      ...taskDateQuery
    }
  }
}

function switchTopTab(tab: TopTab) {
  if (activeTopTab.value === tab) return
  activeTopTab.value = tab
  closeFollowersPopover(false)
  closeHealthPopover(false)
  if (tab === 'summaries') {
    router.replace({ path: '/projects', query: { tab: 'summaries' } })
  } else if (tab === 'analytics') {
    router.replace({
      path: '/projects',
      query: {
        tab: 'analytics',
        health: appliedFilter.health || undefined
      }
    })
  } else {
    projectPagination.resetPage()
    router.replace(currentListLocation())
  }
}

function onAnalyticsHealthSync(nextHealth: TableHealthFilter) {
  draftFilter.health = nextHealth
  appliedFilter.health = nextHealth
  router.replace({
    path: '/projects',
    query: {
      tab: 'analytics',
      health: nextHealth || undefined
    }
  })
}

function onAnalyticsViewInList(nextHealth: TableHealthFilter, keyword: string) {
  void router.replace({
    path: '/projects',
    query: {
      health: nextHealth || undefined,
      q: keyword || undefined,
      search: keyword ? 'health' : undefined
    }
  })
}

function selectGroup(gid: number | null) {
  activeGroupId.value = gid
  projectPagination.resetPage()
  router.replace(currentListLocation())
}

function toggleQuickMine() {
  quickMine.value = !quickMine.value
  projectPagination.resetPage()
  if (activeTopTab.value === 'list') {
    void router.replace(currentListLocation())
  }
}

const hasActiveSearchFilters = computed(() => {
  return Boolean(
    appliedFilter.keyword ||
      appliedFilter.reporter ||
      appliedFilter.follower ||
      appliedFilter.status ||
      appliedFilter.health ||
      quickMine.value ||
      isTaskDateActive.value
  )
})

const filteredProjects = computed(() => {
  const kw = appliedFilter.keyword.trim().toLowerCase()
  const uid = store.state.user?.id || ''

  const list = projects.value.filter((p) => {
    if (activeGroupId.value !== null && p.group_id !== activeGroupId.value) {
      return false
    }
    if (quickMine.value && uid) {
      const isMine = p.reporter === uid || (p.followers || []).includes(uid)
      if (!isMine) return false
    }
    if (appliedFilter.reporter && p.reporter !== appliedFilter.reporter) {
      return false
    }
    if (appliedFilter.follower && !(p.followers || []).includes(appliedFilter.follower)) {
      return false
    }
    if (appliedFilter.status && p.status !== appliedFilter.status) {
      return false
    }
    if (appliedFilter.health === 'abnormal') {
      if (!isValidHealthLevel(p.health) || p.health === 'normal') return false
    } else if (appliedFilter.health && p.health !== appliedFilter.health) {
      return false
    }
    if (kw) {
      const matchName = p.name.toLowerCase().includes(kw)
      const fields = searchHealthReasons.value ? p.health_reasons ?? [] : p.milestone_titles
      if (!matchName && !fields.some((text) => text.toLowerCase().includes(kw))) return false
    }
    return true
  })

  // 自动按项目分组排序（分组顺序 asc -> 组内逾期 desc -> 未完 desc -> id asc）
  return store.sortProjectsByGroup(list)
})

const groupCountMap = computed(() => {
  const map = new Map<number | null, number>()
  for (const p of filteredProjects.value) {
    const key = p.group_id ?? null
    map.set(key, (map.get(key) ?? 0) + 1)
  }
  return map
})

function showGroupDivider(idx: number): boolean {
  if (activeGroupId.value !== null) return false
  const rows = pagedProjects.value
  const cur = rows[idx]
  if (!cur) return false
  if (idx === 0) return true
  return (rows[idx - 1]?.group_id ?? null) !== (cur.group_id ?? null)
}

const projectPagination = useClientPagination(filteredProjects, 20)
const summaryHeading = computed(() =>
  filteredProjects.value.every(isEventsProject) ? '事件概况' : '项目概况'
)

const pagedProjects = projectPagination.items

interface ProjectGroupSection {
  key: string
  groupId: number | null
  groupName: string
  isEvents: boolean
  totalCount: number
  items: ProjectListItem[]
}

const groupedProjectSections = computed<ProjectGroupSection[]>(() => {
  const sections: ProjectGroupSection[] = []
  const byKey = new Map<string, ProjectGroupSection>()
  for (const p of pagedProjects.value) {
    const gid = p.group_id ?? null
    const key = gid === null ? 'ungrouped' : String(gid)
    let sec = byKey.get(key)
    if (!sec) {
      sec = {
        key,
        groupId: gid,
        groupName: store.groupName(gid),
        isEvents: isEventsProject(p),
        totalCount: groupCountMap.value.get(gid) ?? 0,
        items: []
      }
      byKey.set(key, sec)
      sections.push(sec)
    }
    sec.items.push(p)
  }
  return sections
})

function projectDestination(projectId: number, returnPath: string) {
  const detailLoc = buildProjectDetailLocation(projectId, { from: returnPath })
  const project = projects.value.find((row) => row.id === projectId)
  if (project && isTaskDateActive.value) {
    const events = isEventsProject(project)
    detailLoc.query.tab = events ? 'events' : 'milestones'
    Object.assign(detailLoc.query, serializeDateFilterToQuery(taskDateFilter.value, events ? 'rem_' : ''))
  }
  return detailLoc
}

function pendingJira(p: ProjectListItem): number {
  if (!store.isManager.value || store.isArchivedProject(p) || !store.involvesProject(p) || isEventsProject(p)) return 0
  return p.jira_pending_todo_id ? p.jira_pending_count ?? 0 : 0
}

function showPendingJira(p: ProjectListItem) {
  if (!pendingJira(p)) return
  const destination = buildProjectDetailLocation(p.id, { from: route.fullPath, tab: 'milestones' })
  destination.query.todo_id = String(p.jira_pending_todo_id)
  void router.push(destination)
}

function detailHref(projectId: number): string {
  return router.resolve(projectDestination(projectId, router.resolve(currentListLocation()).fullPath)).href
}

function healthCardClass(p: ProjectListItem): string {
  const h = healthOf(p)
  if (!h || h.level === 'normal') return ''
  return `is-health-${h.level}`
}

interface FollowersPopoverState {
  projectId: number
  projectName: string
  names: string[]
  variant: 'table' | 'compact'
  triggerEl: HTMLElement
}

const followersPopoverId = useId()
const followersPopoverTitleId = useId()
const followersPopoverRef = ref<HTMLElement | null>(null)
const activeFollowersPopover = ref<FollowersPopoverState | null>(null)
const popoverFollowersList = computed(() => activeFollowersPopover.value?.names ?? [])
const popoverPagination = useClientPagination(popoverFollowersList, 12)
const followersPopoverStyle = reactive<{ top: string; left: string }>({
  top: '0px',
  left: '0px'
})

interface HealthPopoverState {
  projectId: number
  projectName: string
  level: ProjectHealthLevel
  label: string
  reasons: string[]
  daysSinceUpdate: number | null
  triggerEl: HTMLElement
}

const healthPopoverId = useId()
const healthPopoverTitleId = useId()
const healthPopoverRef = ref<HTMLElement | null>(null)
const activeHealthPopover = ref<HealthPopoverState | null>(null)
const healthPopoverStyle = reactive<{ top: string; left: string }>({
  top: '0px',
  left: '0px'
})

function isHealthPopoverOpen(projectId: number): boolean {
  return Boolean(activeHealthPopover.value && activeHealthPopover.value.projectId === projectId)
}

function positionHealthPopover() {
  const cur = activeHealthPopover.value
  const pop = healthPopoverRef.value
  if (!cur || !pop) return
  const rect = cur.triggerEl.getBoundingClientRect()
  const popRect = pop.getBoundingClientRect()
  const popW = popRect.width || 276
  const popH = popRect.height || 136
  const margin = 12
  const gap = 6

  const spaceBelow = window.innerHeight - rect.bottom - margin
  const spaceAbove = rect.top - margin
  let top = rect.bottom + gap
  if (spaceBelow < popH + gap && spaceAbove > spaceBelow) {
    top = Math.max(margin, rect.top - popH - gap)
  } else {
    top = Math.min(top, Math.max(margin, window.innerHeight - popH - margin))
  }

  let left = rect.left
  const maxLeft = Math.max(margin, window.innerWidth - popW - margin)
  left = Math.min(Math.max(margin, left), maxLeft)

  healthPopoverStyle.top = `${Math.round(top)}px`
  healthPopoverStyle.left = `${Math.round(left)}px`
}

function closeHealthPopover(restoreFocus = false) {
  const cur = activeHealthPopover.value
  if (!cur) return
  const pop = healthPopoverRef.value
  try {
    if (pop && typeof pop.hidePopover === 'function' && pop.matches(':popover-open')) {
      pop.hidePopover()
    }
  } catch {
    // ignore if browser lacks popover support or already hidden
  }
  const triggerEl = cur.triggerEl
  activeHealthPopover.value = null
  if (restoreFocus && triggerEl.isConnected) {
    triggerEl.focus({ preventScroll: true })
  }
}

async function toggleHealthPopover(proj: Project, event: MouseEvent) {
  const triggerEl = event.currentTarget as HTMLElement | null
  if (!triggerEl) return

  if (isHealthPopoverOpen(proj.id)) {
    closeHealthPopover(false)
    return
  }

  closeFollowersPopover(false)
  const info = healthOf(proj)
  if (!info) return
  activeHealthPopover.value = {
    projectId: proj.id,
    projectName: proj.name,
    level: info.level,
    label: info.label,
    reasons: info.reasons,
    daysSinceUpdate: info.daysSinceUpdate,
    triggerEl
  }

  await nextTick()
  const pop = healthPopoverRef.value
  if (!pop || !activeHealthPopover.value) return
  try {
    if (typeof pop.showPopover === 'function' && !pop.matches(':popover-open')) {
      pop.showPopover()
    }
  } catch {
    // fallback to fixed teleported overlay
  }
  positionHealthPopover()
  pop.focus({ preventScroll: true })
}

function reporterName(proj: Project): string {
  const fromApi = proj.reporter_name?.trim()
  if (fromApi) return fromApi
  const uid = (proj.reporter || '').trim()
  return uid ? store.personName(uid) : '—'
}

function getFollowerInfo(proj: Project) {
  const seen = new Set<string>()
  const names: string[] = []
  for (const raw of proj.followers || []) {
    const uid = (raw || '').trim()
    if (!uid || seen.has(uid)) continue
    seen.add(uid)
    names.push(store.personName(uid))
  }
  const count = names.length
  const preview = names.slice(0, 2).join('、')
  const extra = count > 2 ? count - 2 : 0
  return {
    names,
    count,
    preview,
    extra,
    full: names.join('、')
  }
}

function isFollowersPopoverOpen(projectId: number, variant: 'table' | 'compact'): boolean {
  const cur = activeFollowersPopover.value
  return Boolean(cur && cur.projectId === projectId && cur.variant === variant)
}

function positionFollowersPopover() {
  const cur = activeFollowersPopover.value
  const pop = followersPopoverRef.value
  if (!cur || !pop) return
  const rect = cur.triggerEl.getBoundingClientRect()
  const popRect = pop.getBoundingClientRect()
  const popW = popRect.width || 248
  const popH = popRect.height || 140
  const margin = 12
  const gap = 6

  const spaceBelow = window.innerHeight - rect.bottom - margin
  const spaceAbove = rect.top - margin
  let top = rect.bottom + gap
  if (spaceBelow < popH + gap && spaceAbove > spaceBelow) {
    top = Math.max(margin, rect.top - popH - gap)
  } else {
    top = Math.min(top, Math.max(margin, window.innerHeight - popH - margin))
  }

  let left = rect.left
  const maxLeft = Math.max(margin, window.innerWidth - popW - margin)
  left = Math.min(Math.max(margin, left), maxLeft)

  followersPopoverStyle.top = `${Math.round(top)}px`
  followersPopoverStyle.left = `${Math.round(left)}px`
}

function closeFollowersPopover(restoreFocus = false) {
  const cur = activeFollowersPopover.value
  if (!cur) return
  const pop = followersPopoverRef.value
  try {
    if (pop && typeof pop.hidePopover === 'function' && pop.matches(':popover-open')) {
      pop.hidePopover()
    }
  } catch {
    // ignore if browser lacks popover support or already hidden
  }
  const triggerEl = cur.triggerEl
  activeFollowersPopover.value = null
  if (restoreFocus && triggerEl.isConnected) {
    triggerEl.focus({ preventScroll: true })
  }
}

async function toggleFollowersPopover(
  proj: Project,
  variant: 'table' | 'compact',
  event: MouseEvent
) {
  const triggerEl = event.currentTarget as HTMLElement | null
  if (!triggerEl) return
  const info = getFollowerInfo(proj)
  if (info.count <= 1) return

  if (isFollowersPopoverOpen(proj.id, variant)) {
    closeFollowersPopover(false)
    return
  }

  closeHealthPopover(false)
  activeFollowersPopover.value = {
    projectId: proj.id,
    projectName: proj.name,
    names: info.names,
    variant,
    triggerEl
  }
  popoverPagination.resetPage()

  await nextTick()
  const pop = followersPopoverRef.value
  if (!pop || !activeFollowersPopover.value) return
  try {
    if (typeof pop.showPopover === 'function' && !pop.matches(':popover-open')) {
      pop.showPopover()
    }
  } catch {
    // fallback to fixed teleported overlay
  }
  positionFollowersPopover()
  pop.focus({ preventScroll: true })
}

function onGlobalPointerDown(event: PointerEvent) {
  const target = event.target as Node | null
  if (!target) return
  const curFollowers = activeFollowersPopover.value
  if (
    curFollowers &&
    !followersPopoverRef.value?.contains(target) &&
    !curFollowers.triggerEl.contains(target)
  ) {
    closeFollowersPopover(false)
  }
  const curHealth = activeHealthPopover.value
  if (
    curHealth &&
    !healthPopoverRef.value?.contains(target) &&
    !curHealth.triggerEl.contains(target)
  ) {
    closeHealthPopover(false)
  }
}

function onGlobalKeyDown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    if (activeHealthPopover.value) {
      event.preventDefault()
      event.stopPropagation()
      closeHealthPopover(true)
      return
    }
    if (activeFollowersPopover.value) {
      event.preventDefault()
      event.stopPropagation()
      closeFollowersPopover(true)
    }
  }
}

function onGlobalScroll(event: Event) {
  const target = event.target
  if (activeFollowersPopover.value) {
    if (!(target instanceof Node && followersPopoverRef.value?.contains(target))) {
      closeFollowersPopover(false)
    }
  }
  if (activeHealthPopover.value) {
    if (!(target instanceof Node && healthPopoverRef.value?.contains(target))) {
      closeHealthPopover(false)
    }
  }
}

function onWindowResize() {
  if (activeFollowersPopover.value) {
    closeFollowersPopover(false)
  }
  if (activeHealthPopover.value) {
    closeHealthPopover(false)
  }
}

function openProjectLink(event: MouseEvent, projectId: number) {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return
  event.preventDefault()
  void goDetail(projectId)
}

async function goDetail(projectId: number) {
  closeFollowersPopover(false)
  closeHealthPopover(false)
  const returnPath = router.resolve(currentListLocation()).fullPath
  if (route.fullPath !== returnPath) await router.replace(returnPath)
  const detailLoc = projectDestination(projectId, returnPath)
  router.push({ ...detailLoc, state: { projectListReturn: returnPath } })
}

function openCreateDrawer() {
  if (!store.canCreateProject.value) return
  closeFollowersPopover(false)
  closeHealthPopover(false)
  editingProject.value = null
  drawerOpen.value = true
}

function openEditDrawer(proj: Project) {
  if (!store.canManageProject(proj)) return
  closeFollowersPopover(false)
  closeHealthPopover(false)
  editingProject.value = proj
  drawerOpen.value = true
}

function openArchiveModal(proj: Project) {
  if (!store.canManageProject(proj)) return
  closeFollowersPopover(false)
  closeHealthPopover(false)
  archiveModal.project = proj
  archiveModal.targetStatus = 'completed'
  archiveModal.open = true
}

async function confirmArchive() {
  if (!archiveModal.project || archiveModal.submitting) return
  archiveModal.submitting = true
  try {
    const target = archiveModal.project
    await api.updateProject(target.id, {
      status: archiveModal.targetStatus,
      version: target.version
    })
    allProjects.value = allProjects.value.map((item) =>
      item.id === target.id ? { ...item, status: archiveModal.targetStatus } : item
    )
    store.toast('已归档，移入归档管理', 'success')
    store.emitLiveSync('project', { projectId: target.id })
    archiveModal.open = false
    await loadData(true)
  } catch (err) {
    store.notifyError(err, '归档项目失败')
  } finally {
    archiveModal.submitting = false
  }
}

async function restoreActive(proj: Project) {
  if (!store.canManageProject(proj) || busyProjectIds.value.has(proj.id)) return
  const starting = proj.status === 'not_started'
  markProjectBusy(proj.id, true)
  try {
    await api.updateProject(proj.id, {
      status: 'active',
      version: proj.version
    })
    store.toast(starting ? '项目已开始' : '已恢复为进行中', 'success')
    store.emitLiveSync('project', { projectId: proj.id })
    await loadData(true)
  } catch (err) {
    store.notifyError(err, starting ? '开始项目失败' : '恢复项目状态失败')
  } finally {
    markProjectBusy(proj.id, false)
  }
}

function openDeleteModal(proj: ProjectListItem) {
  if (!store.canDeleteProject(proj)) return
  closeFollowersPopover(false)
  closeHealthPopover(false)
  deleteModal.project = proj
  deleteModal.confirmName = ''
  deleteModal.error = ''
  deleteModal.open = true
}

async function confirmDeleteProject() {
  const target = deleteModal.project
  if (!target || !canConfirmDelete.value) return
  deleteModal.submitting = true
  deleteModal.error = ''
  try {
    await api.deleteProject(target.id, target.version)
    deleteModal.open = false
    allProjects.value = allProjects.value.filter((item) => item.id !== target.id)
    store.toast('项目已删除，可在归档管理回收站恢复', 'success')
    store.emitLiveSync('project', { projectId: target.id })
    await loadData(true)
  } catch (err) {
    const msg =
      err instanceof ApiError
        ? err.message
        : err instanceof Error && err.message
          ? err.message
          : '删除项目失败'
    deleteModal.error = msg
    store.notifyError(err, '删除项目失败')
  } finally {
    deleteModal.submitting = false
  }
}

function onDrawerSaved(saved: Project) {
  if (store.isArchivedProject(saved)) {
    allProjects.value = allProjects.value.map((item) =>
      item.id === saved.id ? { ...item, status: saved.status, archived_at: saved.archived_at } : item
    )
    store.toast('已归档，移入归档管理', 'info')
  }
  loadData(true)
}


watch(
  taskDateQuerySignature,
  () => {
    void loadTaskDateHits(false)
  },
  { immediate: true }
)

watch(
  [() => store.state.user?.id, () => store.state.user?.role],
  ([nextUid, role]) => {
    ++loadSequence
    cancelTaskHitsRequest()
    closeFollowersPopover(false)
    closeHealthPopover(false)
    allProjects.value = []
    listError.value = ''
    taskHitMap.value = null
    taskHitsError.value = ''
    if (nextUid && role !== 'pending') {
      void loadData(false)
      if (isDateFilterActive(taskDateFilter.value)) {
        void loadTaskDateHits(false)
      }
    }
  }
)

watch(
  () => route.query,
  () => {
    closeFollowersPopover(false)
    closeHealthPopover(false)
    syncQueryToFilters()
  }
)

watch(
  [activeGroupId, quickMine, () => appliedFilter.keyword, () => appliedFilter.reporter, () => appliedFilter.follower, () => appliedFilter.status, () => appliedFilter.health, projects, projectPagination.page, projectPagination.pageSize],
  () => {
    closeFollowersPopover(false)
    closeHealthPopover(false)
  }
)

watch(popoverPagination.page, () => {
  if (activeFollowersPopover.value) {
    nextTick(() => positionFollowersPopover())
  }
})

let offLiveSync: (() => void) | null = null

onMounted(() => {
  syncQueryToFilters()
  loadData()
  document.addEventListener('pointerdown', onGlobalPointerDown)
  window.addEventListener('keydown', onGlobalKeyDown, true)
  window.addEventListener('scroll', onGlobalScroll, true)
  window.addEventListener('resize', onWindowResize)
  offLiveSync = store.onLiveSync((ev) => {
    if (ev.kind === 'project' || ev.kind === 'todo' || ev.kind === 'catalog' ||
        ev.kind === 'event' || ev.kind === 'meeting' || ev.kind === 'summary') {
      loadData(true)
      if (isDateFilterActive(taskDateFilter.value)) {
        void loadTaskDateHits(true)
      }
    }
  })
})

onBeforeUnmount(() => {
  cancelTaskHitsRequest()
  closeFollowersPopover(false)
  closeHealthPopover(false)
  document.removeEventListener('pointerdown', onGlobalPointerDown)
  window.removeEventListener('keydown', onGlobalKeyDown, true)
  window.removeEventListener('scroll', onGlobalScroll, true)
  window.removeEventListener('resize', onWindowResize)
  if (offLiveSync) offLiveSync()
})
</script>

<template>
  <div>
    <div class="page-hd">
      <div class="page-hd-title-wrap">
        <h1 class="t-h1">项目管理</h1>
        <span v-if="activeTopTab === 'list' && !loading" class="page-hd-stat t-xs t-3 t-num">
          共 {{ filteredProjects.length }} 个项目
          <template v-if="healthCounts.attention + healthCounts.risk + healthCounts.severe > 0">
            · <span class="t-warning-inline">需关注 {{ healthCounts.attention + healthCounts.risk + healthCounts.severe }}</span>
          </template>
        </span>
      </div>
      <div class="flex items-center gap-2 flex-wrap">
        <div
          v-if="activeTopTab === 'list'"
          class="view-mode-switch"
          role="group"
          aria-label="项目展示方式切换"
        >
          <button
            type="button"
            class="vm-btn"
            :class="{ active: viewMode === 'cards' }"
            :aria-pressed="viewMode === 'cards'"
            @click="setViewMode('cards')"
          >
            卡片
          </button>
          <button
            type="button"
            class="vm-btn"
            :class="{ active: viewMode === 'table' }"
            :aria-pressed="viewMode === 'table'"
            @click="setViewMode('table')"
          >
            列表
          </button>
        </div>
        <button
          v-if="activeTopTab === 'list' && store.canCreateProject.value"
          type="button"
          class="btn btn-primary"
          @click="openCreateDrawer"
        >
          + 新建项目
        </button>
      </div>
    </div>

    <div class="tabs project-top-tabs" role="tablist" aria-label="项目管理视图切换">
      <button
        type="button"
        role="tab"
        class="tab"
        :class="{ active: activeTopTab === 'list' }"
        :aria-selected="activeTopTab === 'list'"
        @click="switchTopTab('list')"
      >
        项目列表 ({{ projects.length }})
      </button>
      <button
        type="button"
        role="tab"
        class="tab"
        :class="{ active: activeTopTab === 'summaries' }"
        :aria-selected="activeTopTab === 'summaries'"
        @click="switchTopTab('summaries')"
      >
        项目总结
      </button>
      <button
        type="button"
        role="tab"
        class="tab"
        :class="{ active: activeTopTab === 'analytics' }"
        :aria-selected="activeTopTab === 'analytics'"
        @click="switchTopTab('analytics')"
      >
        管理分析
      </button>
    </div>

    <div v-if="listError && activeTopTab !== 'analytics'" class="panel mb-3 flex items-center gap-2" role="alert">
      <span>{{ listError }}</span>
      <button class="btn btn-sm" type="button" :disabled="loading" @click="loadData()">重试</button>
    </div>
    <template v-if="activeTopTab === 'summaries' && (!listError || allProjects.length)">
      <ProjectSummariesHub :projects="allProjects" />
    </template>

    <template v-else-if="activeTopTab === 'analytics'">
      <ProjectAnalyticsPanel
        :health-filter="appliedFilter.health"
        @update:health-filter="onAnalyticsHealthSync"
        @view-in-list="onAnalyticsViewInList"
      />
    </template>

    <template v-else-if="!listError || allProjects.length">
    <!-- 统一筛选与分组导航工具栏 -->
    <section class="proj-toolbar-surface" aria-label="项目筛选与分组导航">
      <div class="proj-toolbar-nav-row">
        <ProjectNavigator
          :group-id="activeGroupId"
          :groups="groupCapsules"
          :projects="projects"
          :total-active="totalActiveCount"
          @select-group="selectGroup"
          @open-project="goDetail"
        />
        <UnifiedDateFilterBar
          v-model="taskDateFilter"
          label="任务日期"
          hover-popover
          compact
          @change="onTaskDateFilterChange"
        />
      </div>

      <form class="filter-bar proj-filter-bar" @submit.prevent="applySearch(true)">
        <input
          v-model="draftFilter.keyword"
          type="text"
          class="input proj-filter-kw"
          :placeholder="searchHealthReasons ? '搜索项目或风险依据' : '搜索项目名或里程碑'"
          :aria-label="searchHealthReasons ? '搜索项目或风险依据' : '搜索项目名或里程碑'"
          @input="applySearch(false)"
          @change="applySearch(true)"
        />
        <select v-model="draftFilter.reporter" class="select filter-select-person" @change="applySearch(true)">
          <option value="">全部汇报人</option>
          <option v-for="p in peopleOptions" :key="p.id" :value="p.id">
            {{ p.name }}
          </option>
        </select>
        <select v-model="draftFilter.follower" class="select filter-select-person" @change="applySearch(true)">
          <option value="">全部跟进人</option>
          <option v-for="p in peopleOptions" :key="p.id" :value="p.id">
            {{ p.name }}
          </option>
        </select>
        <select v-model="draftFilter.status" class="select filter-select-status" @change="applySearch(true)">
          <option value="">全部状态</option>
          <option value="active">进行中</option>
          <option value="not_started">未开始</option>
        </select>
        <select
          v-model="draftFilter.health"
          class="select filter-select-health"
          aria-label="健康状态筛选"
          @change="onHealthSelectChange"
        >
          <option value="">全部健康状态</option>
          <option value="abnormal">需关注 ({{ healthCounts.attention + healthCounts.risk + healthCounts.severe }})</option>
          <option value="normal">正常 ({{ healthCounts.normal }})</option>
          <option value="attention">关注 ({{ healthCounts.attention }})</option>
          <option value="risk">风险 ({{ healthCounts.risk }})</option>
          <option value="severe">严重 ({{ healthCounts.severe }})</option>
        </select>
        <button
          type="button"
          class="chip filter-mine-chip"
          :class="{ active: quickMine }"
          @click="toggleQuickMine"
        >
          我负责的
        </button>
        <div class="proj-filter-btns">
          <button type="submit" class="btn btn-primary">查询</button>
          <button type="button" class="btn" @click="resetFilters">重置</button>
        </div>
      </form>
    </section>

    <div
      v-if="isTaskDateActive && taskHitsError"
      class="panel mb-3 flex items-center justify-between gap-2 task-hit-error-banner"
      role="alert"
    >
      <span>{{ taskHitsError }}</span>
      <button
        type="button"
        class="btn btn-sm"
        :disabled="taskHitsLoading"
        @click="loadTaskDateHits(false)"
      >
        {{ taskHitsLoading ? '重试中…' : '重试' }}
      </button>
    </div>

    <!-- 加载态 / 错误态 / 空态 -->
    <div
      v-if="loading || (isTaskDateActive && taskHitsLoading && !taskHitMap)"
      class="panel"
      style="padding: var(--sp-6)"
    >
      <div class="skeleton" style="width: 45%" />
      <div class="skeleton" style="width: 90%" />
      <div class="skeleton" style="width: 75%" />
      <div class="skeleton" style="width: 60%" />
    </div>

    <div
      v-else-if="isTaskDateActive && taskHitsError && !taskHitMap"
      class="panel empty"
    >
      <div class="ico">!</div>
      <p>{{ taskHitsError }}</p>
      <button
        type="button"
        class="btn btn-primary btn-sm"
        :disabled="taskHitsLoading"
        @click="loadTaskDateHits(false)"
      >
        {{ taskHitsLoading ? '重试中…' : '重试加载' }}
      </button>
    </div>

    <div
      v-else-if="filteredProjects.length === 0"
      class="panel empty"
    >
      <div class="ico">▢</div>
      <template v-if="!hasActiveSearchFilters && activeGroupId !== null">
        <p>这个分组还没有项目</p>
        <button
          v-if="store.canCreateProject.value"
          type="button"
          class="btn btn-primary btn-sm"
          @click="openCreateDrawer"
        >
          + 新建项目
        </button>
      </template>
      <template v-else-if="!hasActiveSearchFilters && nonArchivedProjects.length === 0">
        <p>当前还没有任何项目</p>
        <button
          v-if="store.canCreateProject.value"
          type="button"
          class="btn btn-primary btn-sm"
          @click="openCreateDrawer"
        >
          + 新建第一个项目
        </button>
      </template>
      <template v-else>
        <p>没有符合条件的项目</p>
        <button type="button" class="btn btn-sm" @click="resetFilters">清除筛选</button>
      </template>
    </div>

    <!-- 分组卡片视图（默认，简洁美观） -->
    <div v-else-if="viewMode === 'cards'" class="pg-sections">
      <section
        v-for="sec in groupedProjectSections"
        :key="sec.key"
        class="pg-section"
      >
        <div v-if="activeGroupId === null" class="pg-section-hd">
          <span class="pg-accent-dot" :class="{ 'is-events': sec.isEvents }" aria-hidden="true" />
          <h2 class="pg-section-title">{{ sec.groupName }}</h2>
          <span v-if="sec.isEvents" class="tag tag-processing">内置事件组</span>
          <span class="pg-section-count t-num">共 {{ sec.totalCount }} 个项目</span>
          <span class="pg-section-rule" aria-hidden="true" />
        </div>

        <div class="proj-card-grid">
          <article
            v-for="p in sec.items"
            :key="p.id"
            class="proj-card"
            :class="[healthCardClass(p), { 'is-events-card': isEventsProject(p) }]"
          >
            <header class="proj-card-hd">
              <div class="proj-card-title-block">
                <h3 class="proj-card-title">
                  <a
                    class="proj-card-link"
                    :href="detailHref(p.id)"
                    @click="openProjectLink($event, p.id)"
                  >
                    {{ p.name }}
                  </a>
                </h3>
                <div class="proj-card-sub">
                  <span v-if="isEventsProject(p)" class="tag tag-processing">事件维护</span>
                  <span v-else-if="p.start_date || p.end_date" class="t-num">
                    {{ p.start_date || '—' }} ~ {{ p.end_date || '—' }}
                  </span>
                  <span v-else class="t-3">{{ store.groupName(p.group_id) }}</span>
                  <span
                    v-if="isTaskDateActive && (taskHitMap?.get(p.id) ?? 0) > 0"
                    class="tag tag-processing t-num"
                    :title="`当前任务日期筛选下命中 ${taskHitMap?.get(p.id) ?? 0} 项任务`"
                  >
                    命中任务 {{ taskHitMap?.get(p.id) ?? 0 }}
                  </span>
                  <span
                    v-if="
                      p.days_since_update !== null &&
                      p.days_since_update !== undefined &&
                      p.days_since_update >= 14
                    "
                    class="proj-card-stale t-num"
                  >
                    {{ p.days_since_update }} 天未更新
                  </span>
                </div>
              </div>

              <div class="project-indicators">
                <div class="proj-card-badges">
                  <button
                    v-if="healthOf(p)"
                    type="button"
                    class="health-trigger"
                    :class="[`ht-${healthOf(p)!.level}`, { active: isHealthPopoverOpen(p.id) }]"
                    aria-haspopup="dialog"
                    :aria-expanded="isHealthPopoverOpen(p.id)"
                    :aria-controls="isHealthPopoverOpen(p.id) ? healthPopoverId : undefined"
                    :aria-label="`查看${p.name}的健康度判断依据：${healthOf(p)!.label}`"
                    @click.stop="toggleHealthPopover(p, $event)"
                    @keydown.stop
                  >
                    <span class="health-dot" :class="`hd-${healthOf(p)!.level}`" aria-hidden="true" />
                    <span>{{ healthOf(p)!.label }}</span>
                  </button>
                  <span class="tag" :class="projectStatusTagClass(p.status)">
                    {{ projectStatusLabel(p.status) }}
                  </span>
                </div>
                <button v-if="pendingJira(p)" type="button" class="tag tag-warning verify-shortcut"
                        title="定位到项目内第一条待核实的待办" @click.stop="showPendingJira(p)" @keydown.stop>
                  Jira 待核实 {{ pendingJira(p) }} <span aria-hidden="true">›</span>
                </button>
              </div>
            </header>

            <dl class="proj-card-metrics" :class="{ 'is-event-metrics': isEventsProject(p) }">
              <template v-if="isEventsProject(p)">
                <div class="proj-metric-cell">
                  <dt>事件数</dt>
                  <dd><strong class="event-count">{{ p.event_count ?? 0 }}</strong> <span class="metric-unit">条</span></dd>
                </div>
                <div class="proj-metric-cell">
                  <dt>最近更新</dt>
                  <dd class="metric-time">
                    <time v-if="p.last_event_at" :datetime="p.last_event_at">{{ formatDateTime(p.last_event_at) }}</time>
                    <span v-else class="metric-unit">暂无更新</span>
                  </dd>
                </div>
              </template>
              <template v-else>
                <div class="proj-metric-cell">
                  <dt>待办（未完/总）</dt>
                  <dd>
                    <strong>{{ p.stats.open }}</strong>
                    <span class="metric-total"> / {{ p.stats.total }}</span>
                  </dd>
                </div>
                <div class="proj-metric-cell">
                  <dt>逾期</dt>
                  <dd :class="p.stats.overdue > 0 ? 't-error' : 'metric-clear'">
                    <strong>{{ p.stats.overdue }}</strong> <span class="metric-unit">条</span>
                  </dd>
                </div>
                <div class="proj-metric-cell">
                  <dt>完成率</dt>
                  <dd class="proj-metric-bar">
                    <ProgressBar :rate="calcRate(p.stats.done, p.stats.total)" width="52px" />
                  </dd>
                </div>
              </template>
            </dl>

            <div class="proj-card-info">
              <div class="proj-card-people">
                <span class="proj-person-pair">
                  <span class="proj-person-lbl">汇报人</span>
                  <span class="proj-person-val" :title="reporterName(p)">{{ reporterName(p) }}</span>
                </span>
                <span class="proj-person-sep" aria-hidden="true">·</span>
                <span class="proj-person-pair proj-person-followers">
                  <span class="proj-person-lbl">跟进人</span>
                  <span v-if="getFollowerInfo(p).count === 0" class="t-3">—</span>
                  <span
                    v-else-if="getFollowerInfo(p).count === 1"
                    class="proj-person-val"
                    :title="getFollowerInfo(p).names[0]"
                  >
                    {{ getFollowerInfo(p).names[0] }}
                  </span>
                  <button
                    v-else
                    type="button"
                    class="followers-trigger followers-trigger-compact"
                    :class="{ active: isFollowersPopoverOpen(p.id, 'table') }"
                    aria-haspopup="dialog"
                    :aria-expanded="isFollowersPopoverOpen(p.id, 'table')"
                    :aria-controls="isFollowersPopoverOpen(p.id, 'table') ? followersPopoverId : undefined"
                    :aria-label="`查看${p.name}的全部 ${getFollowerInfo(p).count} 位跟进人`"
                    :title="getFollowerInfo(p).full"
                    @click.stop="toggleFollowersPopover(p, 'table', $event)"
                    @keydown.stop
                  >
                    <span class="followers-preview">{{ getFollowerInfo(p).preview }}</span>
                    <span v-if="getFollowerInfo(p).extra > 0" class="followers-more t-num">
                      +{{ getFollowerInfo(p).extra }}
                    </span>
                  </button>
                </span>
              </div>

              <div v-if="p.risk" class="proj-card-risk" :title="`风险说明：${p.risk}`">
                <span class="tag tag-warning proj-risk-tag">有风险</span>
                <span class="proj-risk-text">{{ p.risk }}</span>
              </div>
            </div>

            <footer class="proj-card-ft">
              <div class="proj-card-ops" style="margin-left: auto">
                <button
                  type="button"
                  class="card-op-btn is-primary"
                  :title="isEventsProject(p) ? '查看事件列表' : '查看项目详情'"
                  @click.stop="goDetail(p.id)"
                >
                  {{ isEventsProject(p) ? '事件列表' : '详情' }}
                </button>
                <button
                  v-if="store.canManageProject(p)"
                  type="button"
                  class="card-op-btn"
                  @click.stop="openEditDrawer(p)"
                >
                  编辑
                </button>
                <button
                  v-if="store.canManageProject(p) && p.status === 'active'"
                  type="button"
                  class="card-op-btn"
                  @click.stop="openArchiveModal(p)"
                >
                  归档
                </button>
                <button
                  v-else-if="store.canManageProject(p) && p.status === 'not_started'"
                  type="button"
                  class="card-op-btn"
                  :disabled="busyProjectIds.has(p.id)"
                  @click.stop="restoreActive(p)"
                >
                  {{ busyProjectIds.has(p.id) ? '处理中…' : '开始' }}
                </button>
                <button
                  v-if="store.canDeleteProject(p)"
                  type="button"
                  class="card-op-btn is-danger"
                  @click.stop="openDeleteModal(p)"
                >
                  删除
                </button>
              </div>
            </footer>
          </article>
        </div>
      </section>
    </div>

    <!-- 列表表格视图（切换可见） -->
    <div v-else class="panel" style="padding: 0; overflow: hidden">
      <div class="table-wrap">
        <table class="table project-table">
          <thead>
            <tr>
              <th class="col-name">项目名称</th>
              <th class="col-reporter col-compact-hide">汇报人</th>
              <th class="col-followers col-compact-hide">跟进人</th>
              <th class="col-summary">{{ summaryHeading }}</th>
              <th class="col-health">健康度</th>
              <th class="col-status">状态</th>
              <th class="col-op">操作</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="(p, idx) in pagedProjects" :key="p.id">
              <tr v-if="showGroupDivider(idx)" class="group-divider-row">
                <td colspan="7">
                  <div class="group-divider-inner">
                    <span class="group-divider-name">{{ store.groupName(p.group_id) }}</span>
                    <span v-if="isEventsProject(p)" class="tag tag-processing">内置事件组</span>
                    <span class="group-divider-count t-num">
                      共 {{ groupCountMap.get(p.group_id ?? null) ?? 0 }} 个项目
                    </span>
                  </div>
                </td>
              </tr>
              <tr
                class="project-row"
                @click="goDetail(p.id)"
              >
              <td class="col-name">
                <div class="pname-row">
                  <span class="pname">{{ p.name }}</span>
                  <button v-if="pendingJira(p)" type="button" class="tag tag-warning verify-shortcut"
                          title="定位到项目内第一条待核实的待办" @click.stop="showPendingJira(p)" @keydown.stop>
                    Jira 待核实 {{ pendingJira(p) }} <span aria-hidden="true">›</span>
                  </button>
                  <span v-if="isEventsProject(p)" class="tag tag-processing">事件维护</span>
                  <span
                    v-if="isTaskDateActive && (taskHitMap?.get(p.id) ?? 0) > 0"
                    class="tag tag-processing t-num"
                    :title="`当前任务日期筛选下命中 ${taskHitMap?.get(p.id) ?? 0} 项任务`"
                  >
                    命中任务 {{ taskHitMap?.get(p.id) ?? 0 }}
                  </span>
                  <span
                    v-if="p.risk"
                    class="tag tag-warning"
                    :title="`风险说明：${p.risk}`"
                  >
                    有风险
                  </span>
                </div>
                <div v-if="!isEventsProject(p)" class="psub">
                  {{ store.groupName(p.group_id) }}
                  <template v-if="p.start_date || p.end_date">
                    · <span class="t-num">{{ p.start_date || '—' }} ~ {{ p.end_date || '—' }}</span>
                  </template>
                </div>
                <div class="project-compact-meta">
                  <span class="compact-person-item">
                    <span class="compact-person-label">汇报人</span>
                    <span class="compact-person-name" :title="reporterName(p)">
                      {{ reporterName(p) }}
                    </span>
                  </span>
                  <span class="compact-person-item compact-followers-item">
                    <span class="compact-person-label">跟进人</span>
                    <span v-if="getFollowerInfo(p).count === 0" class="t-3">—</span>
                    <span
                      v-else-if="getFollowerInfo(p).count === 1"
                      class="compact-person-name"
                      :title="getFollowerInfo(p).names[0]"
                    >
                      {{ getFollowerInfo(p).names[0] }}
                    </span>
                    <button
                      v-else
                      type="button"
                      class="followers-trigger followers-trigger-compact"
                      :class="{ active: isFollowersPopoverOpen(p.id, 'compact') }"
                      aria-haspopup="dialog"
                      :aria-expanded="isFollowersPopoverOpen(p.id, 'compact')"
                      :aria-controls="isFollowersPopoverOpen(p.id, 'compact') ? followersPopoverId : undefined"
                      :aria-label="`查看${p.name}的全部 ${getFollowerInfo(p).count} 位跟进人`"
                      :title="getFollowerInfo(p).full"
                      @click.stop="toggleFollowersPopover(p, 'compact', $event)"
                      @keydown.stop
                    >
                      <span class="followers-preview">{{ getFollowerInfo(p).preview }}</span>
                      <span v-if="getFollowerInfo(p).extra > 0" class="followers-more t-num">
                        +{{ getFollowerInfo(p).extra }}
                      </span>
                    </button>
                  </span>
                </div>
              </td>

              <td class="col-reporter col-compact-hide">
                <span class="reporter-name" :title="reporterName(p)">
                  {{ reporterName(p) }}
                </span>
              </td>

              <td class="col-followers col-compact-hide">
                <span v-if="getFollowerInfo(p).count === 0" class="t-3">—</span>
                <span
                  v-else-if="getFollowerInfo(p).count === 1"
                  class="follower-single"
                  :title="getFollowerInfo(p).names[0]"
                >
                  {{ getFollowerInfo(p).names[0] }}
                </span>
                <button
                  v-else
                  type="button"
                  class="followers-trigger"
                  :class="{ active: isFollowersPopoverOpen(p.id, 'table') }"
                  aria-haspopup="dialog"
                  :aria-expanded="isFollowersPopoverOpen(p.id, 'table')"
                  :aria-controls="isFollowersPopoverOpen(p.id, 'table') ? followersPopoverId : undefined"
                  :aria-label="`查看${p.name}的全部 ${getFollowerInfo(p).count} 位跟进人`"
                  :title="getFollowerInfo(p).full"
                  @click.stop="toggleFollowersPopover(p, 'table', $event)"
                  @keydown.stop
                >
                  <span class="followers-preview">{{ getFollowerInfo(p).preview }}</span>
                  <span v-if="getFollowerInfo(p).extra > 0" class="followers-more t-num">
                    +{{ getFollowerInfo(p).extra }}
                  </span>
                </button>
              </td>

              <td class="col-summary">
                <dl class="project-summary" :class="{ 'event-summary': isEventsProject(p) }">
                  <template v-if="isEventsProject(p)">
                    <div>
                      <dt>事件数</dt>
                      <dd><strong class="event-count">{{ p.event_count ?? 0 }}</strong> <span class="metric-unit">条</span></dd>
                    </div>
                    <div>
                      <dt>最近更新</dt>
                      <dd class="metric-time">
                        <time v-if="p.last_event_at" :datetime="p.last_event_at">{{ formatDateTime(p.last_event_at) }}</time>
                        <span v-else class="metric-unit">暂无更新</span>
                      </dd>
                    </div>
                  </template>
                  <template v-else>
                    <div>
                      <dt>待办（未完/总）</dt>
                      <dd>
                        <strong>{{ p.stats.open }}</strong>
                        <span class="metric-total"> / {{ p.stats.total }}</span>
                      </dd>
                    </div>
                    <div>
                      <dt>逾期</dt>
                      <dd :class="p.stats.overdue > 0 ? 't-error' : 'metric-clear'">
                        <strong>{{ p.stats.overdue }}</strong> <span class="metric-unit">条</span>
                      </dd>
                    </div>
                    <div>
                      <dt>完成率</dt>
                      <dd><ProgressBar :rate="calcRate(p.stats.done, p.stats.total)" width="36px" /></dd>
                    </div>
                  </template>
                </dl>
              </td>

              <td class="col-health" @click.stop>
                <template v-if="healthOf(p)">
                  <button
                    type="button"
                    class="health-trigger"
                    :class="[`ht-${healthOf(p)!.level}`, { active: isHealthPopoverOpen(p.id) }]"
                    aria-haspopup="dialog"
                    :aria-expanded="isHealthPopoverOpen(p.id)"
                    :aria-controls="isHealthPopoverOpen(p.id) ? healthPopoverId : undefined"
                    :aria-label="`查看${p.name}的健康度判断依据：${healthOf(p)!.label}`"
                    @click.stop="toggleHealthPopover(p, $event)"
                    @keydown.stop
                  >
                    <span
                      class="health-dot"
                      :class="`hd-${healthOf(p)!.level}`"
                      aria-hidden="true"
                    />
                    <span>{{ healthOf(p)!.label }}</span>
                  </button>
                  <div
                    v-if="
                      p.days_since_update !== null &&
                      p.days_since_update !== undefined &&
                      p.days_since_update >= 14
                    "
                    class="health-stale-sub t-num"
                  >
                    {{ p.days_since_update }} 天未更新
                  </div>
                </template>
                <span v-else class="t-3">—</span>
              </td>

              <td class="col-status">
                <span class="tag" :class="projectStatusTagClass(p.status)">
                  {{ projectStatusLabel(p.status) }}
                </span>
              </td>

              <td class="col-op" @click.stop>
                <div class="op-actions">
                  <span
                    class="link"
                    :title="isEventsProject(p) ? '查看事件列表' : '查看项目详情'"
                    @click="goDetail(p.id)"
                  >
                    {{ isEventsProject(p) ? '事件列表' : '详情' }}
                  </span>
                  <span
                    v-if="store.canManageProject(p)"
                    class="link"
                    @click="openEditDrawer(p)"
                  >
                    编辑
                  </span>
                  <span
                    v-if="store.canManageProject(p) && p.status === 'active'"
                    class="link"
                    @click="openArchiveModal(p)"
                  >
                    归档
                  </span>
                  <span
                    v-else-if="store.canManageProject(p) && p.status === 'not_started'"
                    class="link"
                    :class="{ 'link-disabled': busyProjectIds.has(p.id) }"
                    @click="restoreActive(p)"
                  >
                    {{ busyProjectIds.has(p.id) ? '处理中…' : '开始' }}
                  </span>
                  <span
                    v-if="store.canDeleteProject(p)"
                    class="link link-danger"
                    @click="openDeleteModal(p)"
                  >
                    删除
                  </span>
                </div>
              </td>
            </tr>
            </template>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 分页 -->
    <CompactPagination
      v-if="filteredProjects.length > 0"
      v-model:page="projectPagination.page.value"
      v-model:page-size="projectPagination.pageSize.value"
      :total="projectPagination.total.value"
      :page-sizes="[20, 50, 100]"
      unit="个项目"
      :hide-single-page="false"
      class="mt-3"
    />
    </template>

    <!-- 跟进人完整名单弹层（Teleport + 原生 Top-Layer Popover，避免被表格容器裁切） -->
    <Teleport to="body">
      <div
        v-if="activeFollowersPopover"
        :id="followersPopoverId"
        ref="followersPopoverRef"
        :popover="manualPopover"
        class="followers-popover"
        role="dialog"
        :aria-labelledby="followersPopoverTitleId"
        tabindex="-1"
        :style="followersPopoverStyle"
        @click.stop
        @keydown.esc.stop.prevent="closeFollowersPopover(true)"
      >
        <div class="followers-popover-hd">
          <div :id="followersPopoverTitleId" class="followers-popover-title">
            全部跟进人（<span class="t-num">{{ activeFollowersPopover.names.length }}</span>）
          </div>
          <button
            type="button"
            class="btn btn-text followers-popover-close"
            aria-label="关闭跟进人名单"
            @click="closeFollowersPopover(true)"
          >
            ✕
          </button>
        </div>
        <ul class="followers-popover-list">
          <li
            v-for="{ item: name, index: idx } in popoverPagination.indexedItems.value"
            :key="`${activeFollowersPopover.projectId}-${idx}`"
            class="followers-popover-item"
          >
            {{ name }}
          </li>
        </ul>
        <CompactPagination
          v-model:page="popoverPagination.page.value"
          :page-size="popoverPagination.pageSize.value"
          :total="popoverPagination.total.value"
          unit="人"
          compact
          :show-total="false"
          class="followers-popover-pagination"
        />
      </div>
    </Teleport>

    <!-- 项目健康度判断依据弹层（Teleport + 原生 Top-Layer Popover） -->
    <Teleport to="body">
      <div
        v-if="activeHealthPopover"
        :id="healthPopoverId"
        ref="healthPopoverRef"
        :popover="manualPopover"
        class="health-popover"
        role="dialog"
        :aria-labelledby="healthPopoverTitleId"
        tabindex="-1"
        :style="healthPopoverStyle"
        @click.stop
        @keydown.esc.stop.prevent="closeHealthPopover(true)"
      >
        <div class="health-popover-hd">
          <div :id="healthPopoverTitleId" class="health-popover-title">
            <span>健康度判断依据</span>
            <span class="health-pop-badge" :class="`hpb-${activeHealthPopover.level}`">
              <span
                class="health-dot"
                :class="`hd-${activeHealthPopover.level}`"
                aria-hidden="true"
              />
              <span>{{ activeHealthPopover.label }}</span>
            </span>
          </div>
          <button
            type="button"
            class="btn btn-text followers-popover-close"
            aria-label="关闭健康度说明"
            @click="closeHealthPopover(true)"
          >
            ✕
          </button>
        </div>
        <div class="health-popover-proj ellipsis" :title="activeHealthPopover.projectName">
          {{ activeHealthPopover.projectName }}
        </div>
        <div
          v-if="activeHealthPopover.daysSinceUpdate !== null"
          class="health-popover-age t-num"
          :class="{ stale: activeHealthPopover.daysSinceUpdate >= 14 }"
        >
          最近更新：{{
            activeHealthPopover.daysSinceUpdate <= 0
              ? '今天已更新'
              : `距今 ${activeHealthPopover.daysSinceUpdate} 天未更新`
          }}
        </div>
        <ul v-if="activeHealthPopover.reasons.length > 0" class="health-popover-reasons">
          <li
            v-for="(reason, idx) in activeHealthPopover.reasons"
            :key="idx"
            class="health-popover-reason"
          >
            {{ reason }}
          </li>
        </ul>
        <div v-else class="t-xs t-3">暂无具体判断依据</div>
      </div>
    </Teleport>

    <!-- 新建/编辑项目抽屉 -->
    <ProjectFormDrawer
      :open="drawerOpen"
      :project="editingProject"
      :default-group-id="activeGroupId"
      @close="drawerOpen = false"
      @saved="onDrawerSaved"
    />

    <!-- 快捷归档二次确认弹窗 -->
    <AppModal
      :open="archiveModal.open"
      title="归档项目"
      width="520px"
      :dismissible="!archiveModal.submitting"
      @close="!archiveModal.submitting && (archiveModal.open = false)"
    >
      <p class="t-sm t-2 mb-3">
        确认归档项目「<b>{{ archiveModal.project?.name }}</b>」？归档后该项目将移入「归档管理」，不再自动加入新会议议程，历史记录会保留，可随时恢复启用。
      </p>
      <div class="form-item" style="margin-bottom: 0">
        <label class="form-label">选择归档状态</label>
        <select v-model="archiveModal.targetStatus" class="select">
          <option value="completed">已完成</option>
          <option value="paused">暂缓</option>
        </select>
      </div>
      <template #footer>
        <button
          type="button"
          class="btn"
          :disabled="archiveModal.submitting"
          @click="archiveModal.open = false"
        >
          取消
        </button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="archiveModal.submitting"
          @click="confirmArchive"
        >
          {{ archiveModal.submitting ? '归档中…' : '确认归档' }}
        </button>
      </template>
    </AppModal>

    <!-- 专用 admin 删除项目二次确认弹窗 -->
    <AppModal
      :open="deleteModal.open"
      title="删除项目确认"
      width="520px"
      :dismissible="!deleteModal.submitting"
      @close="!deleteModal.submitting && (deleteModal.open = false)"
    >
      <p class="t-sm t-2 mb-3">
        确认删除项目「<b>{{ deleteModal.project?.name }}</b>」？删除后项目将移入「归档管理 · 已删除项目（回收站）」，仅管理员可恢复。若该项目存在未结束的会议议程或在途 Jira 任务，系统将阻断删除。
      </p>
      <div v-if="deleteModal.error" class="delete-error-banner mb-3" role="alert">
        {{ deleteModal.error }}
      </div>
      <div class="form-item" style="margin-bottom: 0">
        <label class="form-label">
          请输入项目名称「<b>{{ deleteModal.project?.name }}</b>」以确认删除<span class="req">*</span>
        </label>
        <input
          v-model="deleteModal.confirmName"
          type="text"
          class="input"
          :placeholder="deleteModal.project?.name || ''"
          @input="deleteModal.error = ''"
          @keydown.enter.prevent="confirmDeleteProject"
        />
      </div>
      <template #footer>
        <button
          type="button"
          class="btn"
          :disabled="deleteModal.submitting"
          @click="deleteModal.open = false"
        >
          取消
        </button>
        <button
          type="button"
          class="btn btn-danger"
          :disabled="!canConfirmDelete"
          @click="confirmDeleteProject"
        >
          {{ deleteModal.submitting ? '删除中…' : '确认删除' }}
        </button>
      </template>
    </AppModal>
  </div>
</template>

<style scoped>
.project-indicators {display:flex;flex:0 0 auto;flex-direction:column;align-items:flex-end;gap:4px;}
.verify-shortcut {cursor:pointer;white-space:nowrap;border:1px solid #f3d296;font-family:inherit;color:#945208;background:#fff7e7;gap:4px;}
.verify-shortcut span {font-size:1.16em;line-height:1;}
.verify-shortcut:hover,.verify-shortcut:focus-visible {border-color:currentColor;}
.page-hd {
  flex-wrap: wrap;
  gap: var(--sp-2);
}
.page-hd-title-wrap {
  display: flex;
  align-items: baseline;
  gap: var(--sp-3);
  flex-wrap: wrap;
}
.page-hd-stat {
  font-weight: 400;
}
.t-warning-inline {
  color: var(--warning-text);
  font-weight: 500;
}
.view-mode-switch {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background: var(--bg-page);
  gap: 2px;
}
.view-mode-switch .vm-btn {
  border: 0;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  padding: 4px 12px;
  min-height: calc(var(--ctl-md) - 6px);
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease, box-shadow 0.15s ease;
}
.view-mode-switch .vm-btn:hover:not(.active) {
  color: var(--text-1);
}
.view-mode-switch .vm-btn.active {
  background: var(--bg-card);
  color: var(--primary);
  box-shadow: var(--shadow-1);
}
.project-top-tabs .tab {
  white-space: nowrap;
}

/* ==================== 统一筛选与分组导航工具栏 ==================== */
.proj-toolbar-surface {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: var(--sp-3) var(--sp-4);
  margin-bottom: var(--sp-4);
  box-shadow: var(--shadow-1);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}
.proj-toolbar-nav-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2) var(--sp-3);
}
.proj-toolbar-nav-row :deep(.navigator) {
  display: flex;
  margin-bottom: 0;
}
.proj-toolbar-nav-row :deep(.udb-trigger-btn) {
  min-height: var(--ctl-md);
  padding-inline: var(--sp-3);
  font-size: var(--fs-body);
}
.proj-filter-bar {
  margin-bottom: 0 !important;
  padding: 0 !important;
  border: none !important;
  background: transparent !important;
  box-shadow: none !important;
  gap: var(--sp-2);
}
.proj-filter-kw {
  flex: 1 1 200px;
  min-inline-size: 160px;
}
.proj-filter-btns {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  margin-inline-start: auto;
}
.proj-toolbar-date-row {
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}
.proj-toolbar-date-row :deep(.udf-bar) {
  margin-bottom: 0;
  padding: 0;
  border: none;
  background: transparent;
  box-shadow: none;
}

/* ==================== 分组卡片视图 ==================== */
.pg-sections {
  display: flex;
  flex-direction: column;
  gap: var(--sp-6);
}
.pg-section {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}
.pg-section-hd {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
}
.pg-accent-dot {
  inline-size: 4px;
  block-size: 16px;
  border-radius: var(--radius-full);
  background: var(--primary);
  flex-shrink: 0;
}
.pg-accent-dot.is-events {
  background: var(--info);
}
.pg-section-title {
  margin: 0;
  font-size: var(--fs-h3);
  font-weight: 600;
  color: var(--text-1);
  line-height: 1.3;
}
.pg-section-count {
  font-size: var(--fs-xs);
  color: var(--text-3);
  white-space: nowrap;
}
.pg-section-rule {
  flex: 1;
  block-size: 1px;
  background: var(--border-2);
  margin-inline-start: var(--sp-2);
}

.proj-card-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 348px), 1fr));
  gap: var(--sp-4);
  align-items: stretch;
}
.proj-card {
  position: relative;
  container: proj-card / inline-size;
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-4) var(--sp-4) var(--sp-3);
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-1);
  transition: border-color 0.16s ease, box-shadow 0.16s ease, transform 0.16s ease;
}
.proj-card.is-health-attention {
  border-inline-start: 3px solid var(--warning);
}
.proj-card.is-health-risk {
  border-inline-start: 3px solid color-mix(in srgb, var(--warning) 45%, var(--error) 55%);
}
.proj-card.is-health-severe {
  border-inline-start: 3px solid var(--error);
}
.proj-card.is-events-card:not(.is-health-attention):not(.is-health-risk):not(.is-health-severe) {
  border-inline-start: 3px solid var(--primary);
}
.proj-card:has(a.proj-card-link:hover) {
  border-color: var(--primary-border);
  box-shadow: var(--shadow-2);
  transform: translateY(-1px);
}
.proj-card:has(a.proj-card-link:focus-visible) {
  border-color: var(--primary);
  box-shadow: 0 0 0 3px var(--primary-bg);
}
@media (prefers-reduced-motion: reduce) {
  .proj-card {
    transition: border-color 0.16s ease, box-shadow 0.16s ease;
  }
  .proj-card:has(a.proj-card-link:hover) {
    transform: none;
  }
}
/* Keep controls above the stretched project link even without :has(). */
.proj-card a:not(.proj-card-link),
.proj-card button {
  position: relative;
  z-index: 1;
}
.proj-card-hd {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-2);
  min-inline-size: 0;
}
.proj-card-title-block {
  flex: 1 1 auto;
  min-inline-size: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.proj-card-title {
  margin: 0;
  font-size: var(--fs-h3);
  font-weight: 600;
  line-height: 1.38;
  color: var(--text-1);
}
.proj-card-link {
  color: inherit;
  text-decoration: none;
  overflow-wrap: anywhere;
}
.proj-card-link::after {
  content: '';
  position: absolute;
  inset: 0;
}
.proj-card-link:focus-visible {
  outline: none;
}
.proj-card:has(a.proj-card-link:hover) .proj-card-link {
  color: var(--primary);
}
.proj-card-sub {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: var(--fs-xs);
  color: var(--text-3);
  line-height: 1.4;
}
.proj-card-stale {
  color: var(--warning-text);
  font-weight: 500;
}
.proj-card-badges {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.proj-card-metrics {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 0.8fr) minmax(0, 1.1fr);
  gap: var(--sp-2);
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
}
.proj-card-metrics.is-event-metrics {
  grid-template-columns: minmax(0, 0.85fr) minmax(0, 1.4fr);
}
.proj-metric-cell {
  min-inline-size: 0;
}
.proj-metric-cell + .proj-metric-cell {
  border-inline-start: 1px solid var(--border);
  padding-inline-start: var(--sp-3);
}
.proj-metric-cell dt {
  font-size: var(--fs-xs);
  color: var(--text-3);
  line-height: 1.35;
  white-space: nowrap;
}
.proj-metric-cell dd {
  margin: 4px 0 0;
  font-variant-numeric: tabular-nums;
  line-height: 1.35;
  color: var(--text-1);
}
.proj-metric-cell strong {
  font-size: var(--fs-h3);
  font-weight: 600;
}
.proj-metric-bar {
  display: flex;
  align-items: center;
  min-block-size: 22px;
}

.proj-card-info {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  flex: 1 1 auto;
}
.proj-card-people {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 8px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}
.proj-person-pair {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-inline-size: 0;
  max-inline-size: 100%;
}
.proj-person-lbl {
  color: var(--text-3);
  flex-shrink: 0;
}
.proj-person-val {
  color: var(--text-1);
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-inline-size: 11em;
}
.proj-person-sep {
  color: var(--text-4);
}
.proj-card-risk {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  font-size: var(--fs-xs);
  line-height: 1.45;
  color: var(--warning-text);
}
.proj-risk-tag {
  flex-shrink: 0;
}
.proj-risk-text {
  min-inline-size: 0;
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 1;
  line-clamp: 1;
  overflow: hidden;
  overflow-wrap: anywhere;
}

.proj-card-ft {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  flex-wrap: wrap;
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
  margin-top: auto;
}
.proj-card-ops {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 2px 6px;
}
.card-op-btn {
  border: 0;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  padding: 4px 6px;
  border-radius: var(--radius-sm);
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.14s ease, color 0.14s ease;
}
.card-op-btn:hover:not(:disabled) {
  background: var(--bg-page);
  color: var(--primary);
}
.card-op-btn.is-primary {
  color: var(--primary);
}
.card-op-btn.is-danger:hover:not(:disabled) {
  background: var(--error-bg);
  color: var(--error-text);
}
.card-op-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

@container proj-card (max-width: 310px) {
  .proj-card-hd {
    flex-direction: column;
  }
  .proj-card-metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .proj-metric-cell + .proj-metric-cell {
    border-inline-start: none;
    padding-inline-start: 0;
  }
}
.delete-error-banner,
.task-hit-error-banner {
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-3);
  font-size: var(--fs-sm);
  line-height: 1.5;
}
.filter-select-person {
  width: clamp(156px, 10.5em, 240px);
}
.filter-select-status {
  width: clamp(136px, 9em, 196px);
}
.filter-select-health {
  width: clamp(156px, 10.5em, 220px);
}
.filter-mine-chip {
  min-height: var(--ctl-md);
  height: auto;
}
.project-row {
  cursor: pointer;
}
.project-table {
  table-layout: fixed;
  min-width: 980px;
}
.project-table th,
.project-table td {
  padding-inline: var(--sp-3);
}
.project-table td {
  height: auto;
}
.project-table .col-name {
  min-width: 0;
  word-break: break-word;
  overflow-wrap: anywhere;
}
.project-table .col-reporter {
  width: clamp(88px, 6.2em, 136px);
}
.project-table .col-followers {
  width: clamp(152px, 11em, 236px);
}
.reporter-name,
.follower-single {
  display: block;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.reporter-name {
  color: var(--text-1);
}
.follower-single {
  color: var(--text-2);
}
.followers-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  min-width: 0;
  padding: 3px 6px;
  margin: -3px -6px;
  border: 1px solid transparent;
  border-radius: var(--radius);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-body);
  line-height: 1.4;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.15s, border-color 0.15s, color 0.15s;
}
.followers-trigger:hover,
.followers-trigger.active {
  background: var(--primary-bg);
  border-color: var(--primary-border);
  color: var(--primary);
}
.followers-trigger:focus-visible {
  outline: none;
  border-color: var(--primary);
  box-shadow: 0 0 0 2px var(--primary-bg);
}
.followers-preview {
  flex: 0 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.followers-more {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: var(--ctl-xs);
  height: auto;
  padding: 0.15em 0.5em;
  border-radius: var(--radius-full);
  background: var(--primary-bg);
  color: var(--primary);
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 1.2;
  white-space: nowrap;
}
.followers-trigger:hover .followers-more,
.followers-trigger.active .followers-more {
  background: var(--bg-card);
}
.project-table .col-summary {
  width: clamp(244px, 26%, 468px);
  white-space: normal;
}
.project-table .col-health {
  width: clamp(118px, 8.4em, 152px);
  white-space: nowrap;
}
.health-trigger {
  --ht-risk-dot: color-mix(in srgb, var(--warning) 52%, var(--error) 48%);
  --ht-risk-bg: color-mix(in srgb, var(--warning-bg) 55%, var(--error-bg) 45%);
  --ht-risk-border: color-mix(in srgb, var(--warning-border) 50%, var(--error-border) 50%);
  --ht-risk-text: color-mix(in srgb, var(--warning-text) 46%, var(--error-text) 54%);
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: var(--ctl-xs);
  padding: 0.14em var(--sp-2);
  border-radius: var(--radius-full);
  border: 1px solid transparent;
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 1.25;
  white-space: nowrap;
  cursor: pointer;
  transition: box-shadow 0.15s ease, transform 0.12s ease, border-color 0.15s ease;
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
  background: var(--ht-risk-dot);
}
.health-dot.hd-severe {
  background: var(--error);
}
.health-trigger:hover,
.health-trigger.active {
  box-shadow: var(--shadow-1);
  transform: translateY(-1px);
}
.health-trigger:active {
  transform: translateY(0);
}
.health-trigger:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}
.health-trigger.ht-normal {
  background: var(--success-bg);
  border-color: var(--success-border);
  color: var(--success-text);
}
.health-trigger.ht-attention {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--warning-text);
}
.health-trigger.ht-risk {
  background: var(--ht-risk-bg);
  border-color: var(--ht-risk-border);
  color: var(--ht-risk-text);
}
.health-trigger.ht-severe {
  background: var(--error-bg);
  border-color: var(--error-border);
  color: var(--error-text);
}
.health-stale-sub {
  margin-top: 3px;
  font-size: var(--fs-xs);
  color: var(--warning-text);
  line-height: 1.25;
  white-space: nowrap;
}
.project-summary {
  display: grid;
  grid-template-columns: minmax(6.5em, 1.15fr) minmax(4em, .75fr) minmax(6em, 1fr);
  align-items: stretch;
  margin: 0;
}
.event-summary {
  grid-template-columns: minmax(5.5em, 1fr) minmax(10em, 1.75fr);
}
.project-summary > div {
  min-width: 0;
}
.project-summary > div + div {
  border-inline-start: 1px solid var(--border);
  padding-inline-start: clamp(8px, 1vw, 16px);
}
.project-summary dt {
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.4;
}
.project-summary dd {
  margin: 4px 0 0;
  font-variant-numeric: tabular-nums;
  line-height: 1.4;
}
.project-summary strong {
  font-size: var(--fs-h3);
  font-weight: 600;
}
.metric-clear, .metric-total, .metric-unit {
  color: var(--text-2);
}
.metric-total, .metric-unit {
  font-size: var(--fs-sm);
}
.metric-time {
  font-size: var(--fs-body);
}
.event-count {
  color: var(--info-text);
}
.project-table .col-status {
  width: clamp(82px, 5.8em, 120px);
}
.project-table .col-op {
  width: clamp(176px, 12.8em, 256px);
}
.pname-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}
.pname {
  font-weight: 500;
  color: var(--text-1);
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.project-row:hover .pname {
  color: var(--primary);
}
.psub {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: 2px;
  overflow-wrap: anywhere;
}
.project-compact-meta {
  display: none;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 12px;
  margin-top: 6px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}
.compact-person-item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 100%;
  min-width: 0;
}
.compact-person-label {
  color: var(--text-3);
  flex-shrink: 0;
}
.compact-person-name {
  color: var(--text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: clamp(140px, 10em, 220px);
}
.compact-followers-item {
  max-width: 100%;
}
.followers-trigger-compact {
  font-size: var(--fs-xs);
  padding: 1px 5px;
  margin: -1px -5px;
  gap: 4px;
}
.followers-trigger-compact .followers-more {
  min-height: calc(var(--ctl-xs) * 0.9);
  height: auto;
  padding: 0.1em 0.45em;
}
.op-actions {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--sp-3);
}
.op-actions .link {
  margin-right: 0;
}
.link-disabled {
  opacity: 0.5;
  pointer-events: none;
}
.pagination button.pg[disabled] {
  opacity: 0.45;
  cursor: not-allowed;
}

@container (max-width: 920px) {
  .project-table th,
  .project-table td {
    padding: 10px 8px;
  }
  .project-table .col-compact-hide {
    display: none;
  }
  .project-table .project-compact-meta {
    display: flex;
  }
  .project-table .col-summary {
    width: 30%;
  }
  .project-table .col-health {
    width: clamp(106px, 7.6em, 132px);
  }
  .project-table .col-status {
    width: clamp(78px, 5.5em, 112px);
  }
  .project-table .col-op {
    width: clamp(120px, 8.5em, 180px);
    white-space: normal;
  }
  .project-table .op-actions {
    flex-wrap: wrap;
    gap: 4px 10px;
  }
}

@container (max-width: 680px) {
  .project-table, .project-table tbody { display: block; }
  .project-table thead {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
  .project-table .project-row {
    display: grid;
    grid-template-columns: auto auto minmax(0, 1fr);
    align-items: center;
    gap: 10px var(--sp-3);
    padding: var(--sp-3);
    border-bottom: 1px solid var(--border);
  }
  .project-table .project-row td {
    width: auto;
    padding: 0;
    border: 0;
  }
  .project-table .col-name, .project-table .col-summary {
    grid-column: 1 / -1;
  }
  .project-table .pname { font-weight: 600; }
}
</style>

<style>
.followers-popover {
  position: fixed;
  inset: auto;
  margin: 0;
  z-index: 85;
  width: max-content;
  min-width: clamp(196px, 14em, 280px);
  max-width: min(clamp(320px, 24em, 440px), calc(100vw - 24px));
  padding: var(--sp-3);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  box-shadow: var(--shadow-2);
  color: var(--text-1);
  user-select: text;
}
.followers-popover:focus {
  outline: none;
}
.followers-popover:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}
.followers-popover-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding-bottom: var(--sp-2);
  margin-bottom: var(--sp-2);
  border-bottom: 1px solid var(--border-2);
}
.followers-popover-title {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-2);
}
.followers-popover-close {
  min-height: var(--ctl-xs);
  height: auto;
  min-width: var(--ctl-xs);
  padding: 0.15em 0.35em;
  font-size: var(--fs-xs);
  color: var(--text-3);
}
.followers-popover-close:hover {
  color: var(--text-1);
}
.followers-popover-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-height: min(260px, calc(100vh - 96px));
  overflow-y: auto;
  overscroll-behavior: contain;
}
.followers-popover-item {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  padding: 3px 8px;
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  font-size: var(--fs-sm);
  line-height: 1.4;
  color: var(--text-1);
  overflow-wrap: anywhere;
  word-break: break-word;
}
.followers-popover-pagination {
  margin-top: var(--sp-2);
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}
.health-popover {
  --hpb-risk-dot: color-mix(in srgb, var(--warning) 52%, var(--error) 48%);
  --hpb-risk-bg: color-mix(in srgb, var(--warning-bg) 55%, var(--error-bg) 45%);
  --hpb-risk-border: color-mix(in srgb, var(--warning-border) 50%, var(--error-border) 50%);
  --hpb-risk-text: color-mix(in srgb, var(--warning-text) 46%, var(--error-text) 54%);
  position: fixed;
  inset: auto;
  margin: 0;
  z-index: 86;
  width: max-content;
  min-width: clamp(220px, 16em, 300px);
  max-width: min(clamp(300px, 24em, 400px), calc(100vw - 24px));
  padding: var(--sp-3);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  box-shadow: var(--shadow-2);
  color: var(--text-1);
  user-select: text;
}
.health-popover:focus {
  outline: none;
}
.health-popover:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}
.health-popover-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding-bottom: var(--sp-2);
  margin-bottom: var(--sp-2);
  border-bottom: 1px solid var(--border-2);
}
.health-popover-title {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-2);
}
.health-pop-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 1px var(--sp-2);
  border-radius: var(--radius-full);
  border: 1px solid transparent;
  font-size: var(--fs-xs);
  font-weight: 500;
}
.health-popover .health-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}
.health-popover .health-dot.hd-normal {
  background: var(--success);
}
.health-popover .health-dot.hd-attention {
  background: var(--warning);
}
.health-popover .health-dot.hd-risk {
  background: var(--hpb-risk-dot);
}
.health-popover .health-dot.hd-severe {
  background: var(--error);
}
.health-pop-badge.hpb-normal {
  background: var(--success-bg);
  border-color: var(--success-border);
  color: var(--success-text);
}
.health-pop-badge.hpb-attention {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--warning-text);
}
.health-pop-badge.hpb-risk {
  background: var(--hpb-risk-bg);
  border-color: var(--hpb-risk-border);
  color: var(--hpb-risk-text);
}
.health-pop-badge.hpb-severe {
  background: var(--error-bg);
  border-color: var(--error-border);
  color: var(--error-text);
}
.health-popover-proj {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
  margin-bottom: var(--sp-1);
}
.health-popover-age {
  font-size: var(--fs-xs);
  color: var(--text-2);
  margin-bottom: var(--sp-2);
}
.health-popover-age.stale {
  color: var(--warning-text);
  font-weight: 500;
}
.health-popover-reasons {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  list-style: disc;
  padding-left: var(--sp-4);
}
.health-popover-reason {
  font-size: var(--fs-xs);
  color: var(--text-2);
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.group-divider-row td {
  background: var(--bg-page);
  padding: 7px 14px;
  border-top: 1px solid var(--border);
  border-bottom: 1px solid var(--border-2);
}
.group-divider-row:first-child td {
  border-top: none;
}
.group-divider-inner {
  display: flex;
  align-items: center;
  gap: 8px;
}
.group-divider-name {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
}
.group-divider-count {
  font-size: var(--fs-xs);
  color: var(--text-3);
}
</style>
