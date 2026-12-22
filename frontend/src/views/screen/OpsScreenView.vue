<script setup lang="ts">
import ResponsiveTable from '@/components/ResponsiveTable.vue'
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { confirmLinkedCompletion } from '@/stores/jiraCompletion'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, RouterLink, useRoute, useRouter } from 'vue-router'
import { api, apiRequest, ApiError, sessionUnauthorizedEvent } from '@/api/client'
import type { ListRead } from '@/api/listReads'
import type {
  AnalyticsOverviewResponse,
  AnalyticsProjectItem,
  GroupKind,
  Meeting,
  MeetingProject,
  MeetingReport,
  Milestone,
  Project,
  ProjectEvent,
  ProjectHealthLevel,
  StatsSummary,
  Todo,
  TodoPriority,
  WorkItem,
  WorkItemKind
} from '@/api/types'
import AiSummaryTrigger from '@/components/AiSummaryTrigger.vue'
import AppModal from '@/components/AppModal.vue'
import ProjectSingleAnalyticsPanel from '../projects/ProjectSingleAnalyticsPanel.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import JiraStatus from '@/components/JiraStatus.vue'
import JiraSyncModal from '@/components/JiraSyncModal.vue'
import ProgressBar from '@/components/ProgressBar.vue'
import { useClientPagination } from '@/composables/useClientPagination'
import { useLiveMeetingRefresh } from '@/composables/useLiveMeetingRefresh'
import {
  buildMeetingPath,
  buildProjectDetailLocation,
  parsePositiveIntQuery,
  parseSafeReturnPath
} from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import { toAbsoluteAppUrl } from '@/utils/basePath'
import { copyText } from '@/utils/clipboard'
import {
  calcRate,
  formatDateTime,
  meetingKindLabel,
  meetingStatusLabel,
  meetingStatusTagClass,
  priorityLabel,
  priorityTagClass,
  priorityWeight,
  projectStatusLabel,
  projectStatusTagClass,
  shortDate,
  shortMd,
  jiraFields,
  toDatetimeLocalInput,
  toIsoWithLocalOffset,
  todayStr,
  todoStatusMeta
} from '@/utils/format'
import {
  canRetryJiraTodo,
  formatJiraActionLabel,
  normalizeEventSystemText
} from '@/utils/jiraActions'

const store = useAppStore()
const route = useRoute()
const router = useRouter()

// ==================== 1. 实时时钟 ====================
const clockText = ref('')
let clockTimer: ReturnType<typeof setInterval> | null = null

function updateClock() {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  clockText.value = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

// ==================== 2. 数据状态与范围控制 ====================
type ScreenMode = 'overview' | 'report'
type ScopeType = 'all' | 'active' | 'meeting' | 'custom'
type DrillType =
  | null
  | 'projects'
  | 'health_normal'
  | 'health_abnormal'
  | 'health_attention'
  | 'health_risk'
  | 'health_severe'
  | 'work_all'
  | 'overdue'
  | 'blocked'
  | 'due_soon'
  | 'remediation_all'
  | 'remediation_short'
  | 'remediation_long'
  | 'assignee'

type DrillWorkTab = 'open' | 'all' | 'done'

interface ScreenProjectView {
  archived_at?: string | null
  meeting_events?: MeetingProject['meeting_events']
  id: number
  name: string
  group_id: number | null
  group_kind: GroupKind
  event_count: number
  last_occurred_at: string | null
  event_system_ids: string[]
  reporter: string
  followers: string[]
  status: Project['status']
  start_date: string | null
  end_date: string | null
  risk: string
  version: number
  health?: ProjectHealthLevel
  health_reasons?: string[]
  days_since_update?: number | null
  milestones: Milestone[]
  todos: Todo[]
  stats: StatsSummary & { rate: number | null; noJira: number }
  minutes: number
  report: MeetingReport
}

const loading = ref(true)
const mode = ref<ScreenMode>('overview')
const scopeType = ref<ScopeType>('all')
const selectedMeetingId = ref<number | null>(null)
const customStart = ref('')
const customEnd = ref('')
const eventRange = computed(() =>
  scopeType.value === 'custom' && (customStart.value || customEnd.value)
    ? { start_date: customStart.value, end_date: customEnd.value }
    : undefined
)
const rangeKey = computed(() => eventRange.value ? customStart.value + '/' + customEnd.value : '')
let loadedRange = ''

function eventDateQuery() {
  const range = eventRange.value
  return range && { event_start_date: range.start_date, event_end_date: range.end_date }
}

function readProjects(readMode: ListRead) {
  const query = eventDateQuery()
  return query
    ? apiRequest<Project[]>('/api/projects', { query })
    : api.listProjects(readMode)
}

function resolveGroupKind(p: { group_kind?: GroupKind; group_id: number | null }): GroupKind {
  if (p.group_kind === 'events') return 'events'
  if (p.group_kind === 'standard') return 'standard'
  if (p.group_id !== null && p.group_id !== undefined) {
    const g = store.state.groups.find((item) => item.id === p.group_id)
    if (g?.kind === 'events') return 'events'
  }
  return 'standard'
}

function isEventProject(p: Pick<ScreenProjectView, 'group_kind'> | null | undefined): boolean {
  return p?.group_kind === 'events'
}

function formatEventTimeCompact(iso: string | null | undefined): string {
  if (!iso) return '暂无'
  const full = formatDateTime(iso)
  if (full === '—') return '暂无'
  const thisYear = `${new Date().getFullYear()}-`
  return full.startsWith(thisYear) ? full.slice(5, 16) : full.slice(0, 16)
}

function formatEventOccurredAt(iso: string | null | undefined): string {
  if (!iso) return ''
  const full = formatDateTime(iso)
  return full === '—' ? '' : full.slice(0, 16)
}

function safeExternalUrl(url: string | null | undefined): string {
  const raw = (url || '').trim()
  if (!raw) return ''
  return /^https?:\/\//i.test(raw) ? raw : ''
}

function eventLevelTagClass(level: string | null | undefined): string {
  const v = (level || '').trim().toUpperCase()
  if (!v) return 'tag-default'
  if (
    v.includes('P0') ||
    v.includes('P1') ||
    v.includes('S0') ||
    v.includes('S1') ||
    v.includes('严重') ||
    v.includes('紧急') ||
    v.includes('高')
  ) {
    return 'tag-error'
  }
  if (v.includes('P2') || v.includes('S2') || v.includes('中') || v.includes('警告')) {
    return 'tag-warning'
  }
  return 'tag-default'
}

const meetings = ref<Meeting[]>([])
const selectedMeeting = ref<Meeting | null>(null)
const rawProjects = ref<Project[]>([])
const rawMilestones = ref<Milestone[]>([])
const rawTodos = ref<Todo[]>([])
const rawWorkItems = ref<WorkItem[]>([])
const analyticsData = ref<AnalyticsOverviewResponse | null>(null)

// 身份快照与加载/刷新异常状态（禁止静默回退旧接口或不完整估算；401/403 或切号立即清空）
const generalSnapshotUserId = ref('')
const meetingSnapshotUserId = ref('')
const generalLoadError = ref('')
const generalStaleError = ref('')
const meetingLoadError = ref('')
const meetingStaleError = ref('')

// 总览下钻与跟进人筛选
const drillType = ref<DrillType>(null)
const drillWorkTab = ref<DrillWorkTab>('open')
const filterAssignee = ref<string>('')
const drillHeading = ref<HTMLElement | null>(null)

// 汇报模式当前项目与标签状态
type ReportTab = 'todos' | 'milestones' | 'carry' | 'events'
const currentProjectId = ref<number | null>(null)
const screenHeading = ref<HTMLElement | null>(null)
const activeReportTab = ref<ReportTab>('todos')
const reportTabBtnRefs = ref<Partial<Record<ReportTab, HTMLButtonElement | null>>>({})

function setReportTabRef(tab: ReportTab, el: unknown) {
  if (el instanceof HTMLButtonElement) {
    reportTabBtnRefs.value[tab] = el
  } else {
    reportTabBtnRefs.value[tab] = null
  }
}

function computeStatsForTodos(todoList: Todo[]): StatsSummary & { rate: number | null; noJira: number } {
  let done = 0
  let overdue = 0
  let blocked = 0
  let noJira = 0
  for (const t of todoList) {
    if (t.status === 'done') {
      done += 1
    } else {
      if (t.overdue) overdue += 1
      if (t.block_reason) blocked += 1
      if (!t.jira_key) noJira += 1
    }
  }
  const total = todoList.length
  const open = total - done
  return {
    total,
    open,
    done,
    overdue,
    blocked,
    noJira,
    rate: calcRate(done, total)
  }
}

function todoMatchesCustomRange(t: Todo, start: string, end: string): boolean {
  if (!start && !end) return true
  const s = start || '0000-01-01'
  const e = end || '9999-12-31'
  if (t.status === 'done') {
    const comp = toDatetimeLocalInput(t.completed_at).slice(0, 10)
    if (!comp) return false
    return comp >= s && comp <= e
  }
  // Open/doing todo: include if its date window overlaps [s, e] or has no dates yet
  if (!t.start_date && !t.end_date) {
    return !t.created_at || toDatetimeLocalInput(t.created_at).slice(0, 10) <= e
  }
  return (!t.start_date || t.start_date <= e) && (!t.end_date || t.end_date >= s)
}

const scopeProjects = computed<ScreenProjectView[]>(() => {
  if (scopeType.value === 'meeting') {
    if (!selectedMeeting.value || selectedMeeting.value.id !== selectedMeetingId.value) return []
    const mProjs: MeetingProject[] = selectedMeeting.value.projects || []
    return mProjs.map((mp) => {
      const mTodos = Array.isArray(mp.todos) ? mp.todos : []
      const msMap = new Map<number, Todo[]>()
      for (const t of mTodos) {
        const arr = msMap.get(t.milestone_id) || []
        arr.push(t)
        msMap.set(t.milestone_id, arr)
      }
      const milestones = (mp.milestones || []).map((ms) => ({
        ...ms,
        stats: ms.stats || computeStatsForTodos(msMap.get(ms.id) || [])
      }))
      return {
        id: mp.id,
        name: mp.name,
        group_id: mp.group_id,
        group_kind: resolveGroupKind(mp),
        meeting_events: mp.meeting_events,
        event_count: mp.meeting_events?.length ?? Number(mp.event_count ?? 0),
        last_occurred_at: mp.meeting_events
          ? mp.meeting_events.reduce<string | null>((latest, ev) =>
              ev.occurred_at && (!latest || ev.occurred_at > latest) ? ev.occurred_at : latest, null)
          : mp.last_occurred_at ?? null,
        event_system_ids: Array.isArray(mp.event_system_ids) ? mp.event_system_ids : [],
        reporter: mp.reporter,
        followers: mp.followers || [],
        status: mp.status,
        archived_at: mp.archived_at,
        start_date: mp.start_date,
        end_date: mp.end_date,
        risk: mp.risk || '',
        version: mp.version,
        health: mp.health,
        health_reasons: mp.health_reasons,
        days_since_update: mp.days_since_update ?? null,
        milestones,
        todos: mTodos,
        stats: computeStatsForTodos(mTodos),
        minutes: mp.minutes || 10,
        report: mp.report || { progress: '', risk: '', plans: '', conclusion: '', submitted: false }
      }
    })
  }

  // all / active / custom scope
  const candidateProjs =
    scopeType.value === 'all'
      ? rawProjects.value.filter((p) => !p.deleted)
      : rawProjects.value.filter((p) => !p.deleted && p.status === 'active' && !store.isArchivedProject(p))

  const msByProj = new Map<number, Milestone[]>()
  for (const ms of rawMilestones.value) {
    const arr = msByProj.get(ms.project_id) || []
    arr.push(ms)
    msByProj.set(ms.project_id, arr)
  }

  const todosByProj = new Map<number, Todo[]>()
  for (const t of rawTodos.value) {
    if (scopeType.value === 'custom' && (customStart.value || customEnd.value)) {
      if (!todoMatchesCustomRange(t, customStart.value, customEnd.value)) continue
    }
    const arr = todosByProj.get(t.project_id) || []
    arr.push(t)
    todosByProj.set(t.project_id, arr)
  }

  const customWorkProjIds = new Set<number>()
  if (scopeType.value === 'custom' && (customStart.value || customEnd.value)) {
    for (const w of rawWorkItems.value) {
      if (!workItemMatchesCustomRange(w, customStart.value, customEnd.value)) continue
      if (w.project_id) customWorkProjIds.add(w.project_id)
      if (Array.isArray(w.project_ids)) {
        for (const pid of w.project_ids) customWorkProjIds.add(pid)
      }
    }
  }

  const out: ScreenProjectView[] = []
  for (const p of candidateProjs) {
    const pTodos = todosByProj.get(p.id) || []
    const groupKind = resolveGroupKind(p)
    if (scopeType.value === 'custom' && (customStart.value || customEnd.value)) {
      const s = customStart.value || '0000-01-01'
      const e = customEnd.value || '9999-12-31'
      const projOverlaps =
        Boolean(p.start_date || p.end_date) &&
        (!p.start_date || p.start_date <= e) &&
        (!p.end_date || p.end_date >= s)
      const lastEvDay = (p.last_occurred_at || '').slice(0, 10)
      const eventOverlaps = groupKind === 'events' && Boolean(lastEvDay && lastEvDay >= s && lastEvDay <= e)
      if (pTodos.length === 0 && !customWorkProjIds.has(p.id) && !projOverlaps && !eventOverlaps) continue
    }

    const pMsRaw = (msByProj.get(p.id) || []).slice().sort((a, b) => a.order - b.order || a.id - b.id)
    const msTodosMap = new Map<number, Todo[]>()
    for (const t of pTodos) {
      const arr = msTodosMap.get(t.milestone_id) || []
      arr.push(t)
      msTodosMap.set(t.milestone_id, arr)
    }
    const milestones = pMsRaw.map((ms) => ({
      ...ms,
      stats: computeStatsForTodos(msTodosMap.get(ms.id) || [])
    }))

    out.push({
      id: p.id,
      name: p.name,
      group_id: p.group_id,
      group_kind: groupKind,
      event_count: Number(p.event_count ?? 0),
      last_occurred_at: p.last_occurred_at ?? null,
      event_system_ids: Array.isArray(p.event_system_ids) ? p.event_system_ids : [],
      reporter: p.reporter,
      followers: p.followers || [],
      status: p.status,
      archived_at: p.archived_at,
      start_date: p.start_date,
      end_date: p.end_date,
      risk: p.risk || '',
      version: p.version,
      health: p.health,
      health_reasons: p.health_reasons,
      days_since_update: p.days_since_update ?? null,
      milestones,
      todos: pTodos,
      stats: computeStatsForTodos(pTodos),
      minutes: 10,
      report: { progress: '', risk: p.risk || '', plans: '', conclusion: '', submitted: false }
    })
  }
  return out
})

const scopeBadgeText = computed(() => {
  if (scopeType.value === 'meeting' && selectedMeeting.value) {
    const m = selectedMeeting.value
    return `${m.title || meetingKindLabel(m.kind)} (${shortMd(m.start_date)}–${shortMd(m.end_date)})`
  }
  if (scopeType.value === 'custom') {
    if (customStart.value || customEnd.value) {
      return `${customStart.value || '不限'} ~ ${customEnd.value || '不限'}`
    }
    return '自定义日期'
  }
  if (scopeType.value === 'active') {
    return '进行中项目'
  }
  return '全部项目'
})

// ==================== 3. 总览模式聚合计算（统一事项口径 + 健康度分析 + 整改进度） ====================
function parseYmdUtc(dateStr: string | null | undefined): number | null {
  if (!dateStr) return null
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(dateStr.trim())
  if (!m) return null
  return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
}

function signedDaysBetween(
  fromDateStr: string | null | undefined,
  toDateStr: string | null | undefined
): number | null {
  const t1 = parseYmdUtc(fromDateStr)
  const t2 = parseYmdUtc(toDateStr)
  if (t1 === null || t2 === null) return null
  return Math.round((t2 - t1) / 86400000)
}

function daysBetween(fromDateStr: string | null | undefined, toDateStr: string): number {
  const diff = signedDaysBetween(fromDateStr, toDateStr)
  return diff === null ? 0 : Math.max(0, diff)
}

function isWorkItemDone(w: WorkItem): boolean {
  return w.status === 'done' || Boolean((w as { done?: boolean }).done)
}

function workItemDueDate(w: WorkItem): string | null {
  const raw = w.end_date || w.due_date || null
  return raw ? raw.slice(0, 10) : null
}

function isWorkItemOverdue(w: WorkItem): boolean {
  if (isWorkItemDone(w)) return false
  if (typeof w.overdue === 'boolean') return w.overdue
  const due = workItemDueDate(w)
  return Boolean(due && due < todayStr())
}

function isWorkItemBlocked(w: WorkItem): boolean {
  return !isWorkItemDone(w) && Boolean((w.block_reason || '').trim())
}

function workItemDaysUntilDue(w: WorkItem, refDay: string): number | null {
  if (isWorkItemDone(w)) return null
  const due = workItemDueDate(w)
  if (!due) return null
  return signedDaysBetween(refDay, due)
}

function isWorkItemDueSoon(w: WorkItem, refDay: string): boolean {
  if (isWorkItemDone(w) || isWorkItemOverdue(w)) return false
  const diff = workItemDaysUntilDue(w, refDay)
  return diff !== null && diff >= 0 && diff <= 3
}

function workItemMatchesCustomRange(w: WorkItem, start: string, end: string): boolean {
  if (!start && !end) return true
  const s = start || '0000-01-01'
  const e = end || '9999-12-31'
  const due = workItemDueDate(w)
  if (isWorkItemDone(w)) {
    const comp = w.completed_at ? toDatetimeLocalInput(w.completed_at).slice(0, 10) : due || ''
    if (!comp) return false
    return comp >= s && comp <= e
  }
  if (!w.start_date && !due) {
    return !w.created_at || toDatetimeLocalInput(w.created_at).slice(0, 10) <= e
  }
  return (!w.start_date || w.start_date.slice(0, 10) <= e) && (!due || due >= s)
}

function workItemKey(w: WorkItem): string {
  return `${w.item_kind || 'todo'}-${w.id}`
}

function workItemProjectIds(w: WorkItem): number[] {
  if (Array.isArray(w.project_ids) && w.project_ids.length > 0) {
    return w.project_ids
  }
  return w.project_id ? [w.project_id] : []
}

function workItemKindLabel(kind: WorkItemKind | string | undefined): string {
  if (kind === 'short_remediation') return '短期整改'
  if (kind === 'long_remediation') return '长期整改'
  return '普通待办'
}

function workItemKindClass(kind: WorkItemKind | string | undefined): string {
  if (kind === 'short_remediation') return 'is-short-fix'
  if (kind === 'long_remediation') return 'is-long-fix'
  return 'is-todo'
}

const allKnownProjectsMap = computed(() => {
  const m = new Map<
    number,
    { id: number; name: string; deleted?: boolean; status: Project['status']; group_kind: GroupKind }
  >()
  for (const p of rawProjects.value) {
    m.set(p.id, {
      id: p.id,
      name: p.name,
      deleted: p.deleted,
      status: p.status,
      group_kind: resolveGroupKind(p)
    })
  }
  for (const sp of scopeProjects.value) {
    if (!m.has(sp.id)) {
      m.set(sp.id, {
        id: sp.id,
        name: sp.name,
        status: sp.status,
        group_kind: sp.group_kind
      })
    }
  }
  return m
})

function isWorkItemInEventGroupProject(w: WorkItem, targetPid: number): boolean {
  const inlineKind = (w as { group_kind?: GroupKind }).group_kind
  if (inlineKind === 'events') return true
  return allKnownProjectsMap.value.get(targetPid)?.group_kind === 'events'
}

function isEventGroupLegacyTodo(w: WorkItem): boolean {
  if (w.item_kind !== 'todo') return false
  const targetPid = w.project_id || workItemProjectIds(w)[0] || 0
  return Boolean(targetPid && isWorkItemInEventGroupProject(w, targetPid))
}

const legacyTodoModalTarget = ref<WorkItem | null>(null)
const expandedScreenProjectIds = ref<Set<number>>(new Set())
const expandedScreenWorkKeys = ref<Set<string>>(new Set())
const reportAnalyticsOpen = ref(false)

function toggleScreenProjectExpand(projectId: number) {
  const next = new Set(expandedScreenProjectIds.value)
  if (next.has(projectId)) next.delete(projectId)
  else next.add(projectId)
  expandedScreenProjectIds.value = next
}

function toggleScreenWorkExpand(w: WorkItem) {
  const key = workItemKey(w)
  const next = new Set(expandedScreenWorkKeys.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  expandedScreenWorkKeys.value = next
}

function projectWorkItemsInScreen(projectId: number): WorkItem[] {
  return scopedWorkItems.value.filter((w) => workItemProjectIds(w).includes(projectId))
}

function handleWorkItemActivate(w: WorkItem, event?: MouseEvent) {
  if (event && (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0)) {
    return
  }
  event?.preventDefault()
  if (isEventGroupLegacyTodo(w)) {
    legacyTodoModalTarget.value = w
    return
  }
  toggleScreenWorkExpand(w)
}

function workItemProjectName(w: WorkItem): string {
  if (Array.isArray(w.project_names)) {
    const joined = w.project_names
      .map((name) => (name || '').trim())
      .filter(Boolean)
      .join('、')
    if (joined) return joined
  }
  if (w.project_name && w.project_name.trim()) return w.project_name.trim()
  const pids = workItemProjectIds(w)
  const names = pids
    .map((pid) => allKnownProjectsMap.value.get(pid)?.name || '')
    .filter(Boolean)
  if (names.length > 0) return names.join('、')
  return '关联项目'
}

function workItemAssigneeName(w: WorkItem): string {
  if (w.assignee) {
    const resolved = store.personName(w.assignee)
    if (resolved && resolved !== '—' && resolved !== w.assignee) return resolved
  }
  if (w.assignee_name && w.assignee_name.trim()) return w.assignee_name.trim()
  return w.assignee ? store.personName(w.assignee) : '未指派'
}

function workItemDetailLocation(w: WorkItem): { path: string; query: Record<string, string> } {
  const targetPid = w.project_id || workItemProjectIds(w)[0] || 0
  if (!targetPid) {
    return { path: '/todos', query: { tab: 'team' } }
  }
  const mid = scopeType.value === 'meeting' ? selectedMeetingId.value : null
  const isRemediation = w.item_kind === 'short_remediation' || w.item_kind === 'long_remediation'
  if (isRemediation) {
    return buildProjectDetailLocation(targetPid, {
      from: route.fullPath,
      mid,
      event: w.event_id && w.event_id > 0 ? w.event_id : null,
      tab: 'events'
    })
  }
  const history = isWorkItemInEventGroupProject(w, targetPid)
  const location = buildProjectDetailLocation(targetPid, {
    from: route.fullPath,
    mid,
    ms: history ? null : w.milestone_id,
    tab: history ? 'overview' : 'milestones'
  })
  location.query.todo_id = String(w.id)
  return location
}

function assigneeTodosLocation(assignee: string): { path: string; query: Record<string, string> } {
  return {
    path: '/todos',
    query: store.state.user?.id === assignee
      ? { scope: 'mine', filter: 'pending' }
      : { scope: 'all', assignee, filter: 'pending' }
  }
}

// 统一全站事项（严格使用 /api/work-items?scope=all 真实数据，严禁静默降级至 /api/todos 漏算事件整改）
const effectiveGeneralWorkItems = computed<WorkItem[]>(() =>
  rawWorkItems.value.filter((w) => {
    const p = allKnownProjectsMap.value.get(w.project_id)
    return !p?.deleted
  })
)

// 会议快照下的统一事项（涵盖会议普通待办 + 会议关联事件短期/长期整改任务，按整改任务 ID 去重）
const meetingWorkItems = computed<WorkItem[]>(() => {
  const m = selectedMeeting.value
  if (!m || m.id !== selectedMeetingId.value) return []
  const refDay = m.status === 'ended' && m.end_date ? m.end_date.slice(0, 10) : todayStr()
  const out: WorkItem[] = []
  const remByTaskId = new Map<number, WorkItem>()

  for (const mp of m.projects || []) {
    for (const t of mp.todos || []) {
      out.push({
        ...t,
        item_kind: 'todo',
        project_name: mp.name,
        project_names: [mp.name]
      })
    }
    for (const ev of mp.meeting_events || []) {
      for (const task of ev.tasks || []) {
        const existing = remByTaskId.get(task.id)
        if (existing) {
          const pids = existing.project_ids ? existing.project_ids.slice() : [existing.project_id]
          if (!pids.includes(mp.id)) {
            pids.push(mp.id)
            existing.project_ids = pids
            const pNames = pids
              .map((pid) => (m.projects || []).find((x) => x.id === pid)?.name || '')
              .filter(Boolean)
            existing.project_names = pNames
            existing.project_name = pNames.join('、')
          }
          continue
        }
        const rawAssignee = (task as { assignee?: string }).assignee || ''
        const matchedPerson =
          !rawAssignee && task.assignee_name
            ? store.state.people.find((person) => person.name === task.assignee_name)
            : undefined
        const resolvedAssignee = rawAssignee || matchedPerson?.id || task.assignee_name || ''
        const due = task.due_date ? task.due_date.slice(0, 10) : null
        const isOverdue = !task.done && Boolean(due && due < refDay)
        const item: WorkItem = {
          id: task.id,
          milestone_id: 0,
          project_id: mp.id,
          project_ids: [mp.id],
          project_name: mp.name,
          project_names: [mp.name],
          event_id: ev.id,
          event_title: ev.title,
          item_kind: task.plan === 'long' ? 'long_remediation' : 'short_remediation',
          plan: task.plan,
          title: task.title,
          description: '',
          assignee: resolvedAssignee,
          assignee_name: task.assignee_name,
          start_date: ev.occurred_at ? toDatetimeLocalInput(ev.occurred_at).slice(0, 10) : null,
          end_date: due,
          due_date: due,
          created_at: ev.occurred_at || ev.updated_at || null,
          completed_at: null,
          status: task.done ? 'done' : 'open',
          priority: 'high',
          block_reason: task.block_reason || '',
          overdue: isOverdue,
          version: 1,
          ...jiraFields(task)
        }
        remByTaskId.set(task.id, item)
      }
    }
  }

  for (const rem of remByTaskId.values()) {
    out.push(rem)
  }
  return out
})

const analyticsProjectMap = computed(() => {
  const map = new Map<number, AnalyticsProjectItem>()
  for (const ap of analyticsData.value?.projects || []) {
    map.set(ap.id, ap)
  }
  return map
})

// 总览评估范围内的项目集合（在默认全部在办范围下与 /api/work-items 及 /api/analytics 保持完全一致的在办口径）
const overviewScopeProjects = computed<ScreenProjectView[]>(() => {
  if (scopeType.value === 'meeting' || scopeType.value === 'active' || scopeType.value === 'custom') {
    return scopeProjects.value
  }
  if (analyticsProjectMap.value.size > 0) {
    const matched = scopeProjects.value.filter((sp) => analyticsProjectMap.value.has(sp.id))
    if (matched.length > 0) return matched
  }
  return scopeProjects.value.filter((sp) => !store.isArchivedProject(sp))
})

const overviewScopeProjectIdSet = computed(
  () => new Set(overviewScopeProjects.value.map((p) => p.id))
)

const scopedWorkItems = computed<WorkItem[]>(() => {
  if (scopeType.value === 'meeting') {
    return meetingWorkItems.value
  }
  const base = effectiveGeneralWorkItems.value
  if (scopeType.value === 'all') {
    return base
  }
  const allowedIds = overviewScopeProjectIdSet.value
  return base.filter((w) => {
    const pids = workItemProjectIds(w)
    const inProj = pids.some((id) => allowedIds.has(id))
    if (!inProj) return false
    if (scopeType.value === 'custom' && (customStart.value || customEnd.value)) {
      return workItemMatchesCustomRange(w, customStart.value, customEnd.value)
    }
    return true
  })
})

interface OverviewProjectCard {
  project: ScreenProjectView
  id: number
  name: string
  group_id: number | null
  group_kind: GroupKind
  reporter: string
  status: Project['status']
  health: ProjectHealthLevel
  health_reasons: string[]
  days_since_update: number | null
  event_count: number
  last_occurred_at: string | null
  event_system_ids: string[]
  workTotal: number
  workOpen: number
  workDone: number
  workOverdue: number
  workBlocked: number
  workDueSoon: number
  workRate: number | null
}

function healthLabel(level: ProjectHealthLevel): string {
  switch (level) {
    case 'severe':
      return '严重'
    case 'risk':
      return '风险'
    case 'attention':
      return '关注'
    default:
      return '正常'
  }
}

function healthClass(level: ProjectHealthLevel): string {
  return `health-${level}`
}

function evaluateFallbackProjectHealth(
  sp: ScreenProjectView,
  counts: { open: number; overdue: number; blocked: number; dueSoon: number },
  today: string
): { health: ProjectHealthLevel; reasons: string[] } {
  if (store.isArchivedProject(sp) && counts.overdue === 0 && counts.blocked === 0) {
    return {
      health: 'normal',
      reasons: [sp.status === 'completed' ? '已完成归档' : '暂缓归档']
    }
  }
  const reasons: string[] = []
  let rank = 0 // 0=normal, 1=attention, 2=risk, 3=severe
  const bump = (next: number) => {
    if (next > rank) rank = next
  }

  if (sp.status !== 'completed' && sp.end_date && sp.end_date.slice(0, 10) < today) {
    const delayDays = daysBetween(sp.end_date, today)
    if (delayDays >= 14) {
      bump(3)
      reasons.push(`项目延期 ${delayDays} 天`)
    } else {
      bump(2)
      reasons.push(`项目延期 ${delayDays} 天`)
    }
  }

  if (counts.blocked > 0) {
    bump(counts.blocked >= 2 || counts.overdue > 0 ? 3 : 2)
    reasons.push(`阻塞 ${counts.blocked} 项`)
  }

  if (counts.overdue > 0) {
    bump(counts.overdue >= 5 ? 3 : 2)
    reasons.push(`逾期 ${counts.overdue} 项`)
  }

  const delayedMs = sp.milestones.filter(
    (ms) => ms.end_date && ms.end_date.slice(0, 10) < today && (ms.stats?.open || 0) > 0
  ).length
  if (delayedMs > 0) {
    bump(2)
    reasons.push(`里程碑延期 ${delayedMs} 个`)
  }

  if (counts.dueSoon > 0) {
    bump(1)
    reasons.push(`临期 ${counts.dueSoon} 项`)
  }

  if ((sp.days_since_update ?? 0) >= 14) {
    bump(1)
    reasons.push(`${sp.days_since_update} 天未更新`)
  }

  if (rank === 0 && sp.risk && sp.risk.trim()) {
    bump(1)
    reasons.push('已登记项目风险')
  }

  const levels: ProjectHealthLevel[] = ['normal', 'attention', 'risk', 'severe']
  return {
    health: levels[rank] || 'normal',
    reasons: reasons.length > 0 ? reasons : ['进度正常']
  }
}

const overviewProjects = computed<OverviewProjectCard[]>(() => {
  const today = todayStr()
  const workByProj = new Map<
    number,
    { total: number; done: number; open: number; overdue: number; blocked: number; dueSoon: number }
  >()

  for (const w of scopedWorkItems.value) {
    const done = isWorkItemDone(w)
    const overdue = isWorkItemOverdue(w)
    const blocked = isWorkItemBlocked(w)
    const dueSoon = isWorkItemDueSoon(w, today)
    for (const pid of workItemProjectIds(w)) {
      const bucket = workByProj.get(pid) || {
        total: 0,
        done: 0,
        open: 0,
        overdue: 0,
        blocked: 0,
        dueSoon: 0
      }
      bucket.total += 1
      if (done) {
        bucket.done += 1
      } else {
        bucket.open += 1
        if (overdue) bucket.overdue += 1
        if (blocked) bucket.blocked += 1
        if (dueSoon) bucket.dueSoon += 1
      }
      workByProj.set(pid, bucket)
    }
  }

  const useBackendHealth = scopeType.value === 'all' || scopeType.value === 'active'

  return overviewScopeProjects.value.map((sp) => {
    const ap = useBackendHealth ? analyticsProjectMap.value.get(sp.id) : undefined
    const bucket = workByProj.get(sp.id)
    const workTotal = bucket ? bucket.total : ap?.total ?? sp.stats.total
    const workDone = bucket ? bucket.done : ap?.done ?? sp.stats.done
    const workOpen = bucket ? bucket.open : Math.max(0, workTotal - workDone)
    const workOverdue = bucket ? bucket.overdue : ap?.overdue ?? sp.stats.overdue
    const workBlocked = bucket ? bucket.blocked : ap?.blocked ?? sp.stats.blocked
    const workDueSoon = bucket ? bucket.dueSoon : ap?.due_soon ?? 0
    const workRate = calcRate(workDone, workTotal)

    let health: ProjectHealthLevel
    let reasons: string[]
    if (ap) {
      health = ap.health
      reasons = ap.health_reasons?.length ? ap.health_reasons : [health === 'normal' ? '进度正常' : healthLabel(ap.health)]
    } else if (sp.health && scopeType.value !== 'custom') {
      health = sp.health
      reasons = sp.health_reasons?.length ? sp.health_reasons : [health === 'normal' ? '进度正常' : healthLabel(sp.health)]
    } else {
      const evaluated = evaluateFallbackProjectHealth(
        sp,
        { open: workOpen, overdue: workOverdue, blocked: workBlocked, dueSoon: workDueSoon },
        today
      )
      health = evaluated.health
      reasons = evaluated.reasons
    }

    return {
      project: sp,
      id: sp.id,
      name: sp.name,
      group_id: sp.group_id,
      group_kind: sp.group_kind,
      reporter: sp.reporter,
      status: sp.status,
      health,
      health_reasons: reasons,
      days_since_update: ap?.days_since_update ?? sp.days_since_update ?? null,
      event_count: sp.event_count,
      last_occurred_at: sp.last_occurred_at,
      event_system_ids: sp.event_system_ids,
      workTotal,
      workOpen,
      workDone,
      workOverdue,
      workBlocked,
      workDueSoon,
      workRate
    }
  })
})

const healthDist = computed(() => {
  let normal = 0
  let attention = 0
  let risk = 0
  let severe = 0
  for (const p of overviewProjects.value) {
    if (p.health === 'severe') severe += 1
    else if (p.health === 'risk') risk += 1
    else if (p.health === 'attention') attention += 1
    else normal += 1
  }
  const total = normal + attention + risk + severe
  const pct = (n: number) => (total > 0 ? Math.round((n / total) * 100) : 0)
  return {
    total,
    normal,
    attention,
    risk,
    severe,
    abnormal: attention + risk + severe,
    normalPct: pct(normal),
    attentionPct: pct(attention),
    riskPct: pct(risk),
    severePct: pct(severe)
  }
})

const eventOverview = computed(() => {
  const projects = overviewScopeProjects.value.filter((p) => p.group_kind === 'events')
  const projectCount = projects.length
  if (scopeType.value === 'meeting') {
    const sources = new Set<string>()
    for (const p of projects) {
      if (!p.meeting_events) return { projectCount, eventCount: null }
      for (const event of p.meeting_events) {
        sources.add(event.jira_key ? 'incident:' + event.jira_key : 'event:' + event.id)
      }
    }
    return { projectCount, eventCount: sources.size }
  }
  const scope = scopeType.value === 'all' ? 'all' : 'active'
  return { projectCount, eventCount: analyticsData.value?.event_counts?.[scope] ?? null }
})

const remediationSummary = computed(() => {
  let shortTotal = 0
  let shortDone = 0
  let longTotal = 0
  let longDone = 0
  let overdue = 0
  let blocked = 0

  for (const w of scopedWorkItems.value) {
    if (w.item_kind !== 'short_remediation' && w.item_kind !== 'long_remediation') continue
    const done = isWorkItemDone(w)
    if (w.item_kind === 'short_remediation') {
      shortTotal += 1
      if (done) shortDone += 1
    } else {
      longTotal += 1
      if (done) longDone += 1
    }
    if (!done) {
      if (isWorkItemOverdue(w)) overdue += 1
      if (isWorkItemBlocked(w)) blocked += 1
    }
  }

  const backendRem = scopeType.value === 'all' ? analyticsData.value?.remediation : null
  if (backendRem && shortTotal + longTotal === 0 && backendRem.total > 0) {
    shortTotal = backendRem.short_total
    shortDone = backendRem.short_done
    longTotal = backendRem.long_total
    longDone = backendRem.long_done
  }

  const total = shortTotal + longTotal
  const done = shortDone + longDone
  return {
    total,
    done,
    open: Math.max(0, total - done),
    overdue,
    blocked,
    rate: calcRate(done, total),
    shortTotal,
    shortDone,
    shortRate: calcRate(shortDone, shortTotal),
    longTotal,
    longDone,
    longRate: calcRate(longDone, longTotal)
  }
})

const overviewKpi = computed(() => {
  let open = 0
  let done = 0
  let overdue = 0
  let blocked = 0
  const today = todayStr()
  let dueSoon = 0
  for (const w of scopedWorkItems.value) {
    if (isWorkItemDone(w)) {
      done += 1
    } else {
      open += 1
      if (isWorkItemOverdue(w)) overdue += 1
      if (isWorkItemBlocked(w)) blocked += 1
      if (isWorkItemDueSoon(w, today)) dueSoon += 1
    }
  }
  const total = open + done
  return {
    projects: overviewProjects.value.length,
    normalProjects: healthDist.value.normal,
    riskProjects: healthDist.value.abnormal,
    total,
    open,
    done,
    overdue,
    blocked,
    dueSoon,
    rate: calcRate(done, total)
  }
})

const completionRanking = computed(() => {
  return overviewProjects.value.slice().sort((a, b) => {
    const aHasRate = a.workRate !== null ? 1 : 0
    const bHasRate = b.workRate !== null ? 1 : 0
    if (aHasRate !== bHasRate) return bHasRate - aHasRate
    const ra = a.workRate ?? -1
    const rb = b.workRate ?? -1
    if (rb !== ra) return rb - ra
    if (b.workOpen !== a.workOpen) return b.workOpen - a.workOpen
    if (b.event_count !== a.event_count) return b.event_count - a.event_count
    return a.id - b.id
  })
})

const focusRiskProjects = computed(() => {
  const rankMap: Record<ProjectHealthLevel, number> = {
    severe: 0,
    risk: 1,
    attention: 2,
    normal: 3
  }
  return overviewProjects.value
    .filter(
      (p) =>
        p.health === 'severe' ||
        p.health === 'risk' ||
        p.workOverdue > 0 ||
        p.workBlocked > 0
    )
    .slice()
    .sort((a, b) => {
      const hr = rankMap[a.health] - rankMap[b.health]
      if (hr !== 0) return hr
      if (b.workOverdue !== a.workOverdue) return b.workOverdue - a.workOverdue
      if (b.workBlocked !== a.workBlocked) return b.workBlocked - a.workBlocked
      return a.id - b.id
    })
})

const overdueWorkItems = computed(() =>
  scopedWorkItems.value
    .filter((w) => isWorkItemOverdue(w))
    .slice()
    .sort((a, b) => {
      const da = workItemDueDate(a) || '9999-99-99'
      const db = workItemDueDate(b) || '9999-99-99'
      if (da !== db) return da < db ? -1 : 1
      const pw = priorityWeight(a.priority) - priorityWeight(b.priority)
      if (pw !== 0) return pw
      return a.id - b.id
    })
)

const blockedWorkItems = computed(() =>
  scopedWorkItems.value
    .filter((w) => isWorkItemBlocked(w))
    .slice()
    .sort((a, b) => {
      const oa = isWorkItemOverdue(a) ? 0 : 1
      const ob = isWorkItemOverdue(b) ? 0 : 1
      if (oa !== ob) return oa - ob
      const pw = priorityWeight(a.priority) - priorityWeight(b.priority)
      if (pw !== 0) return pw
      return a.id - b.id
    })
)

const dueSoonWorkItems = computed(() => {
  const today = todayStr()
  return scopedWorkItems.value
    .filter((w) => isWorkItemDueSoon(w, today))
    .map((item) => {
      const daysLeft = workItemDaysUntilDue(item, today) ?? 0
      const dueText =
        daysLeft <= 0 ? '今天到期' : daysLeft === 1 ? '明天到期' : `${daysLeft} 天后`
      return {
        item,
        daysLeft,
        dueText,
        projectName: workItemProjectName(item),
        assigneeName: workItemAssigneeName(item)
      }
    })
    .sort((a, b) => {
      if (a.daysLeft !== b.daysLeft) return a.daysLeft - b.daysLeft
      const pw = priorityWeight(a.item.priority) - priorityWeight(b.item.priority)
      if (pw !== 0) return pw
      return a.item.id - b.item.id
    })
})

const assigneeLoadRanking = computed(() => {
  const counts = new Map<
    string,
    { assignee: string; name: string; open: number; overdue: number; blocked: number }
  >()
  for (const w of scopedWorkItems.value) {
    if (isWorkItemDone(w)) continue
    const key = w.assignee || w.assignee_name || 'unassigned'
    const cur = counts.get(key) || {
      assignee: key,
      name: workItemAssigneeName(w),
      open: 0,
      overdue: 0,
      blocked: 0
    }
    cur.open += 1
    if (isWorkItemOverdue(w)) cur.overdue += 1
    if (isWorkItemBlocked(w)) cur.blocked += 1
    counts.set(key, cur)
  }
  const arr = Array.from(counts.values()).sort(
    (a, b) => b.open - a.open || b.overdue - a.overdue || a.assignee.localeCompare(b.assignee)
  )
  const maxOpen = arr[0]?.open || 1
  return arr.map((item) => ({
    ...item,
    pct: Math.round((item.open / maxOpen) * 100)
  }))
})

// 滞留最久真正截取 TOP 10，供独立滚动容器渲染（无分页器）
const oldestTop10List = computed(() => {
  const today = todayStr()
  return scopedWorkItems.value
    .filter((w) => !isWorkItemDone(w))
    .map((item) => {
      const createdDay = item.created_at ? toDatetimeLocalInput(item.created_at).slice(0, 10) : ''
      const anchor = createdDay || item.start_date || workItemDueDate(item) || ''
      const ageDays = anchor ? daysBetween(anchor, today) : 0
      return {
        item,
        anchor: anchor || '—',
        ageDays,
        projectName: workItemProjectName(item),
        assigneeName: workItemAssigneeName(item)
      }
    })
    .sort((a, b) => {
      if (b.ageDays !== a.ageDays) return b.ageDays - a.ageDays
      if (a.anchor !== b.anchor) return a.anchor < b.anchor ? -1 : 1
      return a.item.id - b.item.id
    })
    .slice(0, 10)
})

// 中栏指标下钻与跟进人筛选结果
const drillMeta = computed(() => {
  const dt = drillType.value
  if (!dt) return null

  const severityOrder: Record<ProjectHealthLevel, number> = {
    severe: 0,
    risk: 1,
    attention: 2,
    normal: 3
  }
  const sortProjects = (rows: OverviewProjectCard[]) =>
    rows.slice().sort((a, b) => {
      const sr = severityOrder[a.health] - severityOrder[b.health]
      if (sr !== 0) return sr
      if (b.workOverdue !== a.workOverdue) return b.workOverdue - a.workOverdue
      return a.id - b.id
    })

  if (
    dt === 'projects' ||
    dt === 'health_normal' ||
    dt === 'health_abnormal' ||
    dt === 'health_attention' ||
    dt === 'health_risk' ||
    dt === 'health_severe'
  ) {
    const mapCfg: Record<
      | 'projects'
      | 'health_normal'
      | 'health_abnormal'
      | 'health_attention'
      | 'health_risk'
      | 'health_severe',
      { title: string; rows: OverviewProjectCard[] }
    > = {
      projects: { title: '项目健康与进度明细', rows: sortProjects(overviewProjects.value) },
      health_normal: {
        title: '正常项目明细',
        rows: overviewProjects.value.filter((p) => p.health === 'normal')
      },
      health_abnormal: {
        title: '风险与关注项目明细',
        rows: sortProjects(overviewProjects.value.filter((p) => p.health !== 'normal'))
      },
      health_attention: {
        title: '关注项目明细',
        rows: sortProjects(overviewProjects.value.filter((p) => p.health === 'attention'))
      },
      health_risk: {
        title: '风险项目明细',
        rows: sortProjects(overviewProjects.value.filter((p) => p.health === 'risk'))
      },
      health_severe: {
        title: '严重风险项目明细',
        rows: sortProjects(overviewProjects.value.filter((p) => p.health === 'severe'))
      }
    }
    const cfg = mapCfg[dt]
    return {
      title: cfg.title,
      kind: 'projects' as const,
      projectRows: cfg.rows,
      workRows: [] as WorkItem[]
    }
  }

  if (dt === 'assignee' && filterAssignee.value) {
    const rows = scopedWorkItems.value.filter(
      (w) =>
        !isWorkItemDone(w) &&
        (w.assignee || w.assignee_name || 'unassigned') === filterAssignee.value
    )
    const displayName =
      rows[0] ? workItemAssigneeName(rows[0]) : store.personName(filterAssignee.value)
    return {
      title: `${displayName} 的在制事项`,
      kind: 'work_items' as const,
      projectRows: [] as OverviewProjectCard[],
      workRows: rows
    }
  }

  if (dt === 'work_all') {
    const tab = drillWorkTab.value
    const rows = scopedWorkItems.value.filter((w) => {
      if (tab === 'open') return !isWorkItemDone(w)
      if (tab === 'done') return isWorkItemDone(w)
      return true
    })
    return {
      title: tab === 'open' ? '未完成事项明细' : tab === 'done' ? '已完成事项明细' : '全部事项明细',
      kind: 'work_items' as const,
      projectRows: [] as OverviewProjectCard[],
      workRows: rows
    }
  }

  if (dt === 'overdue') {
    return {
      title: '逾期事项明细',
      kind: 'work_items' as const,
      projectRows: [] as OverviewProjectCard[],
      workRows: overdueWorkItems.value
    }
  }

  if (dt === 'blocked') {
    return {
      title: '阻塞事项明细',
      kind: 'work_items' as const,
      projectRows: [] as OverviewProjectCard[],
      workRows: blockedWorkItems.value
    }
  }

  if (dt === 'due_soon') {
    return {
      title: '即将到期事项明细',
      kind: 'work_items' as const,
      projectRows: [] as OverviewProjectCard[],
      workRows: dueSoonWorkItems.value.map((x) => x.item)
    }
  }

  const remRows = scopedWorkItems.value.filter((w) => {
    if (dt === 'remediation_short') return w.item_kind === 'short_remediation'
    if (dt === 'remediation_long') return w.item_kind === 'long_remediation'
    return w.item_kind === 'short_remediation' || w.item_kind === 'long_remediation'
  })
  const remTitleMap: Record<string, string> = {
    remediation_all: '事件整改事项明细',
    remediation_short: '短期整改事项明细',
    remediation_long: '长期整改事项明细'
  }
  return {
    title: remTitleMap[dt] || '事项明细',
    kind: 'work_items' as const,
    projectRows: [] as OverviewProjectCard[],
    workRows: remRows
  }
})

const drillProjectRows = computed(() =>
  drillMeta.value?.kind === 'projects' ? drillMeta.value.projectRows : []
)

const drillWorkRows = computed(() =>
  drillMeta.value?.kind === 'work_items' ? drillMeta.value.workRows : []
)

const drillProjectPager = useClientPagination(drillProjectRows, 14)
const drillWorkPager = useClientPagination(drillWorkRows, 14)

watch(
  [drillType, drillWorkTab, filterAssignee, scopeType, selectedMeetingId, customStart, customEnd],
  () => {
    drillProjectPager.resetPage()
    drillWorkPager.resetPage()
  }
)

async function toggleDrill(target: Exclude<DrillType, null | 'assignee'>) {
  filterAssignee.value = ''
  if (drillType.value === target) {
    drillType.value = null
  } else {
    if (target === 'work_all') {
      drillWorkTab.value = 'open'
    }
    drillType.value = target
    await nextTick()
    drillHeading.value?.scrollIntoView({ block: 'nearest' })
  }
}

async function toggleAssigneeFilter(assignee: string) {
  if (drillType.value === 'assignee' && filterAssignee.value === assignee) {
    drillType.value = null
    filterAssignee.value = ''
  } else {
    filterAssignee.value = assignee
    drillType.value = 'assignee'
    await nextTick()
    drillHeading.value?.scrollIntoView({ block: 'nearest' })
  }
}

function clearDrill() {
  drillType.value = null
  filterAssignee.value = ''
}

// ==================== 4. 汇报模式与投屏联动 ====================
const currentIndex = computed(() => {
  const list = scopeProjects.value
  if (!list.length) return -1
  if (currentProjectId.value !== null) {
    const idx = list.findIndex((p) => p.id === currentProjectId.value)
    if (idx >= 0) return idx
  }
  return 0
})

const currentProject = computed<ScreenProjectView | null>(() => {
  const idx = currentIndex.value
  if (idx < 0) return null
  return scopeProjects.value[idx] || null
})

watch(
  scopeProjects,
  (list) => {
    if (!list.length) {
      currentProjectId.value = null
      return
    }
    if (
      currentProjectId.value === null ||
      !list.some((p) => p.id === currentProjectId.value)
    ) {
      const mCur = selectedMeeting.value?.current_project_id
      if (mCur && list.some((p) => p.id === mCur)) {
        currentProjectId.value = mCur
      } else {
        currentProjectId.value = list[0]!.id
      }
    }
  },
  { immediate: true }
)

watch(
  [() => currentProject.value?.id, selectedMeetingId, () => selectedMeeting.value?.status === 'ended'],
  ([pid, mid, ended], [prevPid, prevMid]) => {
    createMsOpen.value = false
    createTodoOpen.value = false
    blockModalOpen.value = false
    deleteTargetTodo.value = null
    if (!ended || pid !== prevPid || mid !== prevMid || !isReportDraftDirty.value) reportModalOpen.value = false
    eventTimeModalOpen.value = false
    jiraModalOpen.value = false
    selectedTodoIds.value = []
    cancelEditTitle()
  }
)

const presentingProject = ref(false)

const canPresentCurrentProject = computed(() => {
  const m = selectedMeeting.value
  return Boolean(
    scopeType.value === 'meeting' &&
      m &&
      (m.status === 'locked' || m.status === 'live') &&
      store.canControlMeeting(m) &&
      mode.value === 'report' &&
      currentProject.value
  )
})

const isCurrentProjectPresented = computed(() =>
  Boolean(
    canPresentCurrentProject.value &&
      selectedMeeting.value &&
      currentProject.value &&
      selectedMeeting.value.current_project_id === currentProject.value.id
  )
)

function projectDetailLocation(projectId: number) {
  return buildProjectDetailLocation(projectId, {
    from: route.fullPath,
    mid: scopeType.value === 'meeting' ? selectedMeetingId.value : null
  })
}

async function presentCurrentProject() {
  const m = selectedMeeting.value
  const proj = currentProject.value
  if (!m || !proj || !canPresentCurrentProject.value || presentingProject.value) return
  if (m.current_project_id === proj.id) return

  presentingProject.value = true
  try {
    let updated: Meeting
    try {
      updated = await api.presentProject(m.id, proj.id, m.version)
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        const fresh = await api.getMeeting(m.id)
        if (activeMeetingId.value !== m.id || currentProject.value?.id !== proj.id) return
        if (selectedMeeting.value && fresh.version < selectedMeeting.value.version) return
        selectedMeeting.value = fresh
        if (fresh.status === 'locked' || fresh.status === 'live') {
          updated = await api.presentProject(fresh.id, proj.id, fresh.version)
        } else {
          store.toast('当前会议状态已变更，无法投屏此项目', 'error')
          return
        }
      } else {
        throw err
      }
    }
    if (activeMeetingId.value !== m.id || currentProject.value?.id !== proj.id) return
    if (selectedMeeting.value && updated.version < selectedMeeting.value.version) return
    selectedMeeting.value = updated
    store.emitLiveSync('present', { meetingId: updated.id, projectId: proj.id })
    store.toast(`已投屏项目「${proj.name}」`, 'success')
  } catch (err) {
    store.notifyError(err, '投屏项目失败')
  } finally {
    presentingProject.value = false
  }
}

async function enterProjectReport(projectId: number) {
  currentProjectId.value = projectId
  mode.value = 'report'
  await nextTick()
  screenHeading.value?.scrollIntoView({ block: 'nearest' })
}

function stepProject(delta: -1 | 1) {
  const list = scopeProjects.value
  if (!list.length) return
  const nextIdx = (currentIndex.value + delta + list.length) % list.length
  const target = list[nextIdx]
  if (!target) return
  currentProjectId.value = target.id
}

function jumpToProject(projectId: number) {
  if (!projectId) return
  currentProjectId.value = projectId
}

function switchMode(nextMode: ScreenMode) {
  mode.value = nextMode
}

// ==================== 5. 汇报模式：事件项目列表、就地编辑与待办操作 ====================
const isCurrentEventProject = computed(() => isEventProject(currentProject.value))
const screenHeaderExtrasOpen = ref(false)
const activeScreenEventId = ref<number | null>(null)

const activeScreenMeetingEvents = computed(() => currentProject.value?.meeting_events || [])

const activeScreenEvent = computed(() => {
  const list = activeScreenMeetingEvents.value
  if (!list.length) return null
  return list.find((ev) => ev.id === activeScreenEventId.value) || list[0] || null
})

watch(
  [() => currentProject.value?.id, () => activeScreenMeetingEvents.value],
  ([, list]) => {
    screenHeaderExtrasOpen.value = false
    if (!list.length) {
      activeScreenEventId.value = null
      return
    }
    if (!activeScreenEventId.value || !list.some((ev) => ev.id === activeScreenEventId.value)) {
      activeScreenEventId.value = list[0]!.id
    }
  },
  { immediate: true }
)

const activeScreenEventSortedTasks = computed(() => {
  const ev = activeScreenEvent.value
  if (!ev || !Array.isArray(ev.tasks)) return []
  const today = todayStr()
  return ev.tasks
    .map((t) => ({
      ...t,
      ...jiraFields(t),
      overdue: Boolean(!t.done && t.due_date && t.due_date < today)
    }))
    .sort((a, b) => {
      const pa = a.plan === 'short' ? 0 : 1
      const pb = b.plan === 'short' ? 0 : 1
      if (pa !== pb) return pa - pb
      return a.id - b.id
    })
})

const activeScreenShortTasks = computed(() =>
  activeScreenEventSortedTasks.value.filter((t) => t.plan === 'short')
)
const activeScreenLongTasks = computed(() =>
  activeScreenEventSortedTasks.value.filter((t) => t.plan !== 'short')
)
const activeScreenShortPager = useClientPagination(activeScreenShortTasks, 10)
const activeScreenLongPager = useClientPagination(activeScreenLongTasks, 10)

watch([() => currentProject.value?.id, activeScreenEventId], () => {
  activeScreenShortPager.resetPage()
  activeScreenLongPager.resetPage()
})

const activeScreenEventMetrics = computed(() => {
  const shortList = activeScreenShortTasks.value
  const longList = activeScreenLongTasks.value
  const all = activeScreenEventSortedTasks.value
  const total = all.length
  const done = all.filter((t) => t.done).length
  const open = total - done
  const overdue = all.filter((t) => t.overdue).length
  const blocked = all.filter((t) => !t.done && Boolean(t.block_reason)).length
  const shortDone = shortList.filter((t) => t.done).length
  const longDone = longList.filter((t) => t.done).length
  return {
    total,
    done,
    open,
    overdue,
    blocked,
    rate: calcRate(done, total),
    shortTotal: shortList.length,
    shortDone,
    longTotal: longList.length,
    longDone
  }
})

const hasAnyReportNarrative = computed(() => {
  const r = currentProject.value?.report
  if (!r) return false
  return Boolean(
    (r.progress || '').trim() ||
      (r.plans || '').trim() ||
      (r.risk || '').trim() ||
      (r.conclusion || '').trim()
  )
})

const availableReportTabs = computed<ReportTab[]>(() =>
  isCurrentEventProject.value ? ['events', 'carry'] : ['todos', 'milestones', 'carry']
)

watch(
  [() => currentProject.value?.id, isCurrentEventProject],
  ([, isEvent]) => {
    activeReportTab.value = isEvent ? 'events' : 'todos'
  },
  { immediate: true }
)

function selectReportTab(tab: ReportTab) {
  if (!availableReportTabs.value.includes(tab)) return
  activeReportTab.value = tab
}

function onReportTabKeydown(event: KeyboardEvent) {
  const tabs = availableReportTabs.value
  if (tabs.length <= 1) return
  const currentIdx = Math.max(0, tabs.indexOf(activeReportTab.value))
  let nextIdx = -1
  if (event.key === 'ArrowRight') {
    nextIdx = (currentIdx + 1) % tabs.length
  } else if (event.key === 'ArrowLeft') {
    nextIdx = (currentIdx - 1 + tabs.length) % tabs.length
  } else if (event.key === 'Home') {
    nextIdx = 0
  } else if (event.key === 'End') {
    nextIdx = tabs.length - 1
  }
  if (nextIdx < 0) return
  event.preventDefault()
  const nextTab = tabs[nextIdx]!
  activeReportTab.value = nextTab
  void nextTick(() => {
    reportTabBtnRefs.value[nextTab]?.focus()
  })
}

const currentProjectFollowersNames = computed(() => {
  const proj = currentProject.value
  if (!proj || !proj.followers.length) return []
  return proj.followers.map((f) => store.personName(f))
})

const currentProjectFollowersPreview = computed(() => {
  const names = currentProjectFollowersNames.value
  if (!names.length) return '—'
  if (names.length <= 3) return names.join('、')
  return `${names.slice(0, 3).join('、')} 等 ${names.length} 人`
})

const hasCurrentProjectDetails = computed(() =>
  Boolean(currentProjectFollowersNames.value.length > 0 || currentProject.value?.risk)
)

function eventRecorderLabel(ev: ProjectEvent): string {
  if (ev.source === 'collected') {
    const rawId = (ev.recorder || '').trim()
    if (!rawId || rawId.toLowerCase() === 'admin' || rawId.toLowerCase() === 'system') {
      return '系统自动采集'
    }
    const resolved = (ev.recorder_name || store.personName(rawId) || '').trim()
    if (!resolved || resolved === '—' || resolved === '系统管理员' || resolved.toLowerCase() === 'admin') {
      return '系统自动采集'
    }
    return resolved
  }
  return ev.recorder_name || (ev.recorder ? store.personName(ev.recorder) : '—')
}

const currentProjectEvents = ref<ProjectEvent[]>([])
const currentProjectEventsLoading = ref(false)
const currentProjectEventsError = ref('')
let eventsReqSeq = 0

async function loadCurrentProjectEvents(projectId: number, silent = false) {
  if (unmounted || scopeType.value === 'meeting' || mode.value !== 'report' || currentProject.value?.id !== projectId) return
  const seq = ++eventsReqSeq
  if (!silent) {
    currentProjectEventsLoading.value = true
    currentProjectEventsError.value = ''
  }
  try {
    const list = await api.listProjectEvents(projectId, eventRange.value)
    if (unmounted || seq !== eventsReqSeq) return
    currentProjectEvents.value = Array.isArray(list) ? list : []
    currentProjectEventsError.value = ''
  } catch (err) {
    if (unmounted || seq !== eventsReqSeq) return
    if (!silent) {
      currentProjectEvents.value = []
      currentProjectEventsError.value =
        err instanceof ApiError && err.message ? err.message : '加载事件列表失败'
    }
  } finally {
    if (!unmounted && seq === eventsReqSeq) {
      currentProjectEventsLoading.value = false
    }
  }
}

const sortedCurrentEvents = computed<ProjectEvent[]>(() => {
  return currentProjectEvents.value.slice().sort((a, b) => {
    const ta = a.occurred_at || ''
    const tb = b.occurred_at || ''
    if (ta && tb && ta !== tb) return tb.localeCompare(ta)
    if (Boolean(ta) !== Boolean(tb)) return ta ? -1 : 1
    return (b.updated_at || '').localeCompare(a.updated_at || '') || b.id - a.id
  })
})

const currentEventStats = computed(() => {
  const inMeeting = scopeType.value === 'meeting'
  const list = inMeeting ? currentProject.value?.meeting_events ?? [] : currentProjectEvents.value
  let collected = 0
  let manual = 0
  let pendingTime = 0
  let latestOccurred: string | null = null
  for (const ev of list) {
    if (ev.source === 'collected') collected += 1
    else manual += 1
    if (!ev.occurred_at) {
      pendingTime += 1
    } else if (!latestOccurred || ev.occurred_at > latestOccurred) {
      latestOccurred = ev.occurred_at
    }
  }
  const fallbackCount = currentProject.value?.event_count || 0
  return {
    total: inMeeting ? list.length : list.length || fallbackCount,
    collected,
    manual,
    pendingTime,
    latestAt: latestOccurred || (inMeeting ? null : currentProject.value?.last_occurred_at) || null
  }
})

const reportEventsPager = useClientPagination(sortedCurrentEvents, 8)

// 采集事件缺失故障发生时间补录弹窗（仅管理员或参与项目的 SRE 且非已结束只读会议）
const eventTimeModalOpen = ref(false)
const eventTimeTarget = ref<ProjectEvent | null>(null)
const eventTimeInput = ref('')
const eventTimeError = ref('')
const savingEventTime = ref(false)

function canFillCollectedEventTime(ev: ProjectEvent): boolean {
  return Boolean(
    !isReadOnly.value &&
      ev.project_id === currentProject.value?.id &&
      ev.source === 'collected' &&
      !ev.occurred_at &&
      store.canEditCollectedEventOccurredAt(currentProject.value)
  )
}

function openEventTimeModal(ev: ProjectEvent) {
  if (!canFillCollectedEventTime(ev)) return
  eventTimeTarget.value = ev
  eventTimeInput.value = ''
  eventTimeError.value = ''
  savingEventTime.value = false
  eventTimeModalOpen.value = true
}

function closeEventTimeModal() {
  if (savingEventTime.value) return
  eventTimeModalOpen.value = false
  eventTimeTarget.value = null
  eventTimeError.value = ''
}

async function submitEventTime() {
  const proj = currentProject.value
  const target = eventTimeTarget.value
  if (!proj || !target || savingEventTime.value) return
  if (!canFillCollectedEventTime(target)) {
    store.toast('当前账号无权补录故障发生时间', 'error')
    return
  }
  const raw = eventTimeInput.value.trim()
  if (!raw) {
    eventTimeError.value = '请选择故障发生时间'
    return
  }
  const occurredAtIso = toIsoWithLocalOffset(raw)
  if (!occurredAtIso) {
    eventTimeError.value = '请填写有效的故障发生时间'
    return
  }
  eventTimeError.value = ''
  savingEventTime.value = true
  try {
    await api.updateProjectEvent(proj.id, target.id, {
      version: target.version,
      occurred_at: occurredAtIso
    })
    eventTimeModalOpen.value = false
    eventTimeTarget.value = null
    store.toast('故障发生时间已补录', 'success')
    store.emitLiveSync('event')
    await Promise.all([
      loadCurrentProjectEvents(proj.id, true),
      reloadAfterMutation('event')
    ])
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      store.toast(err.message || '事件记录已被修改，已刷新最新数据', 'error', 3600)
      eventTimeModalOpen.value = false
      eventTimeTarget.value = null
      await Promise.all([loadCurrentProjectEvents(proj.id, true), reloadAfterMutation('event')])
    } else {
      store.notifyError(err, '补录故障发生时间失败')
    }
  } finally {
    savingEventTime.value = false
  }
}

watch(
  [() => mode.value, () => currentProject.value?.id, () => currentProject.value?.group_kind, () => scopeType.value, rangeKey],
  ([nextMode, projId, groupKind]) => {
    reportEventsPager.resetPage()
    currentProjectEvents.value = []
    if (scopeType.value !== 'meeting' && nextMode === 'report' && projId && groupKind === 'events') {
      void loadCurrentProjectEvents(projId, false)
    } else {
      eventsReqSeq += 1
      currentProjectEventsLoading.value = false
      currentProjectEventsError.value = ''
    }
  },
  { immediate: true }
)

const showCompletedInReport = ref(false)
const selectedTodoIds = ref<number[]>([])
const jiraModalOpen = ref(false)
const singleJiraTodo = ref<Todo | null>(null)
const retryingTodoId = ref<number | null>(null)
const rowSavingId = ref<number | null>(null)

const isMeetingEnded = computed(
  () => Boolean(scopeType.value === 'meeting' && selectedMeeting.value?.status === 'ended')
)
const isReadOnly = isMeetingEnded

const activeLiveMeeting = computed(() =>
  scopeType.value === 'meeting' && selectedMeeting.value ? selectedMeeting.value : null
)

const activeMeetingId = computed(() =>
  scopeType.value === 'meeting' && selectedMeeting.value ? selectedMeeting.value.id : undefined
)

const activeProjectId = computed<number | null>(() => currentProject.value?.id ?? null)

const screenDraftFilters = computed(() => {
  const filters: Record<string, string> = { scope: scopeType.value }
  if (scopeType.value === 'custom') {
    if (customStart.value) filters.date_from = customStart.value
    if (customEnd.value) filters.date_to = customEnd.value
  }
  return filters
})
const isPresentingScreen = ref(false)
let layoutObserver: MutationObserver | null = null

function syncPresentingState() {
  if (typeof document === 'undefined') return
  const inFs = Boolean(document.fullscreenElement)
  const layoutEl = document.querySelector('.layout')
  const hasPresentingClass = Boolean(layoutEl?.classList.contains('is-presenting'))
  isPresentingScreen.value = inFs || hasPresentingClass
}

const canCreateMilestone = computed(() =>
  store.canCreateMilestone(currentProject.value, activeLiveMeeting.value)
)

const canCreateTodoInCurrent = computed(
  () =>
    !isMeetingEnded.value &&
    !isCurrentEventProject.value &&
    store.canCreateTodoInProject(currentProject.value, activeLiveMeeting.value)
)

const canAssignOthersOnCreate = computed(() =>
  store.canAssignOthersOnTodoCreate(currentProject.value, activeLiveMeeting.value)
)

function canEditTodoRow(t: Todo): boolean {
  return (
    !isMeetingEnded.value &&
    !isCurrentEventProject.value &&
    store.canEditTodoInProject(t, currentProject.value, activeLiveMeeting.value)
  )
}

function canDeleteTodoRow(t: Todo): boolean {
  return (
    !isMeetingEnded.value &&
    !isCurrentEventProject.value &&
    store.canDeleteTodoInProject(t, currentProject.value, activeLiveMeeting.value)
  )
}

function canCompleteTodoRow(t: Todo): boolean {
  return (
    !isMeetingEnded.value &&
    !isCurrentEventProject.value &&
    store.canCompleteTodoInProject(t, currentProject.value, activeLiveMeeting.value)
  )
}

function canInlineCreateJira(t: Todo): boolean {
  return !isReadOnly.value && store.canCreateTodoJira(t, currentProject.value, activeLiveMeeting.value)
}

function canSelectJira(t: Todo): boolean {
  return t.status !== 'done' && canInlineCreateJira(t)
}

function canRetryJira(t: Todo): boolean {
  return canRetryJiraTodo(t, store.canManageTodoJira(t, currentProject.value), isReadOnly.value)
}

const reportVisibleTodos = computed(() => {
  const proj = currentProject.value
  if (!proj) return []
  const list = proj.todos.filter((t) => showCompletedInReport.value || t.status !== 'done')
  return list.slice().sort((a, b) => {
    if ((a.status === 'done') !== (b.status === 'done')) {
      return a.status === 'done' ? 1 : -1
    }
    if (a.overdue !== b.overdue) return a.overdue ? -1 : 1
    const pw = priorityWeight(a.priority) - priorityWeight(b.priority)
    if (pw !== 0) return pw
    const da = a.end_date || '9999-99-99'
    const db = b.end_date || '9999-99-99'
    if (da !== db) return da < db ? -1 : 1
    return a.id - b.id
  })
})

const currentProjectMilestones = computed(() => currentProject.value?.milestones || [])
const reportMilestonesPager = useClientPagination(currentProjectMilestones, 6)
const reportTodosPager = useClientPagination(reportVisibleTodos, 10)

watch(showCompletedInReport, () => {
  reportTodosPager.resetPage()
})

const eligibleReportTodos = computed(() => reportVisibleTodos.value.filter(canSelectJira))

watch(eligibleReportTodos, (rows) => {
  const allowed = new Set(rows.map((t) => t.id))
  selectedTodoIds.value = selectedTodoIds.value.filter((id) => allowed.has(id))
})

const selectedJiraTodos = computed(() => {
  const idSet = new Set(selectedTodoIds.value)
  return eligibleReportTodos.value.filter((t) => idSet.has(t.id))
})

const selectedJiraButtonLabel = computed(() =>
  formatJiraActionLabel(selectedJiraTodos.value.length)
)

const pageSelectableReportTodos = computed(() =>
  reportTodosPager.items.value.filter(canSelectJira)
)

const showReportCheckCol = computed(
  () => eligibleReportTodos.value.length > 0
)

const showReportOpsCol = computed(
  () =>
    !isReadOnly.value &&
    reportVisibleTodos.value.some(
      (t) => canCompleteTodoRow(t) || canEditTodoRow(t) || canDeleteTodoRow(t)
    )
)

const reportTodoColSpan = computed(
  () => 5 + (showReportCheckCol.value ? 1 : 0) + (showReportOpsCol.value ? 1 : 0)
)

const isReportPageAllSelected = computed(() => {
  const rows = pageSelectableReportTodos.value
  if (!rows.length) return false
  return rows.every((r) => selectedTodoIds.value.includes(r.id))
})

function toggleSelectAllReportPage() {
  if (isReadOnly.value || pageSelectableReportTodos.value.length === 0) return
  const pageIds = new Set(pageSelectableReportTodos.value.map((r) => r.id))
  if (isReportPageAllSelected.value) {
    selectedTodoIds.value = selectedTodoIds.value.filter((id) => !pageIds.has(id))
  } else {
    const merged = new Set(selectedTodoIds.value)
    for (const id of pageIds) merged.add(id)
    selectedTodoIds.value = Array.from(merged)
  }
}

function toggleTodoCheck(t: Todo) {
  if (!canSelectJira(t)) {
    return
  }
  const idx = selectedTodoIds.value.indexOf(t.id)
  if (idx >= 0) {
    selectedTodoIds.value.splice(idx, 1)
  } else {
    selectedTodoIds.value.push(t.id)
  }
}

function activeProjectFollowers(proj: ScreenProjectView): string[] {
  const list = store.filterSelectableMemberIds(proj.followers || [])
  if (!store.state.people.length) return list
  return list.filter((id) => {
    const p = store.personOf(id)
    return Boolean(p && p.active && p.role !== 'pending')
  })
}

function followerOptionsFor(proj: ScreenProjectView, currentAssignee?: string) {
  const selectableIds = activeProjectFollowers(proj)
  const options = selectableIds.map((id) => ({
    id,
    name: store.personName(id),
    disabled: false
  }))
  if (currentAssignee && !selectableIds.includes(currentAssignee)) {
    const hidden = store.isPickerHiddenPerson(currentAssignee)
    options.unshift({
      id: currentAssignee,
      name: hidden ? `${store.personName(currentAssignee)}（历史只读）` : store.personName(currentAssignee),
      disabled: hidden
    })
  }
  return options
}

async function handleInlineAssigneeChange(t: Todo, nextAssignee: string) {
  if (!nextAssignee || nextAssignee === t.assignee) return
  if (store.isPickerHiddenPerson(nextAssignee)) return
  await patchTodoInline(
    t,
    { assignee: nextAssignee },
    t.jira_key
      ? '本地跟进人已更新（Jira 工单经办人不变）'
      : '跟进人已更新'
  )
}

// 行内改标题
const editingTitleTodo = ref<Pick<Todo, 'id' | 'version' | 'title'> | null>(null)
const editingTitleValue = ref('')
const titleInputRef = ref<HTMLInputElement[]>([])

async function startEditTitle(t: Todo) {
  if (!canEditTodoRow(t) || t.status === 'done') return
  editingTitleTodo.value = { id: t.id, version: t.version, title: t.title }
  editingTitleValue.value = t.title
  await nextTick()
  titleInputRef.value[0]?.focus()
  titleInputRef.value[0]?.select()
}

function cancelEditTitle() {
  editingTitleTodo.value = null
  editingTitleValue.value = ''
}

async function commitEditTitle(t: Todo, confirmed = false) {
  const base = editingTitleTodo.value
  if (base?.id !== t.id || rowSavingId.value === t.id) return
  const nextTitle = editingTitleValue.value.trim()
  if (!nextTitle || nextTitle === t.title || nextTitle === base.title) return cancelEditTitle()
  // 同步后渲染行可能已经是新版本，失焦时不能拿它替旧草稿提交。
  if ((!confirmed && base.version !== t.version) || !canEditTodoRow(t) || t.status === 'done') return
  const saved = await patchTodoInline(t, { title: nextTitle }, '待办标题已保存')
  if (saved && editingTitleTodo.value === base) cancelEditTitle()
}

async function patchTodoInline(
  t: Todo,
  patch: {
    title?: string
    assignee?: string
    priority?: TodoPriority
    end_date?: string | null
    status?: Todo['status']
    block_reason?: string
  },
  successMsg: string
) {
  const mid = activeMeetingId.value
  if (isMeetingEnded.value || rowSavingId.value === t.id) return
  if (!(await confirmLinkedCompletion(t, patch.status, currentProject.value))) return
  if (activeMeetingId.value !== mid || isMeetingEnded.value || currentProject.value?.id !== t.project_id) return
  rowSavingId.value = t.id
  try {
    await api.updateTodo(t.id, {
      version: t.version,
      ...patch,
      meeting_id: mid
    })
    await reloadAfterMutation('todo')
    store.emitLiveSync('todo', {
      meetingId: mid,
      projectId: t.project_id
    })
    store.toast(successMsg, 'success')
    return true
  } catch (err) {
    store.notifyError(err, '保存待办修改失败')
    await reloadAfterMutation('todo')
  } finally {
    rowSavingId.value = null
  }
}

async function handleToggleComplete(t: Todo) {
  if (isMeetingEnded.value) return
  if (!canCompleteTodoRow(t)) {
    store.toast('仅待办跟进人本人、项目参与 SRE/管理员或进行中会议主持人可标记完成', 'error')
    return
  }
  const nextStatus = t.status === 'done' ? 'open' : 'done'
  await patchTodoInline(
    t,
    { status: nextStatus },
    nextStatus === 'done' ? '待办已完成' : '已取消完成，恢复为未开始'
  )
}

// 标阻塞 / 解除阻塞弹窗
const blockModalOpen = ref(false)
const blockTargetTodo = ref<Todo | null>(null)
const blockReasonInput = ref('')
const blockError = ref('')

function openBlockModal(t: Todo) {
  if (!canEditTodoRow(t)) return
  if (t.block_reason) {
    // 已有阻塞原因时弹窗可修改或直接解除
    blockTargetTodo.value = t
    blockReasonInput.value = t.block_reason
    blockError.value = ''
    blockModalOpen.value = true
    return
  }
  blockTargetTodo.value = t
  blockReasonInput.value = ''
  blockError.value = ''
  blockModalOpen.value = true
}

async function submitBlockReason(clear = false) {
  const t = blockTargetTodo.value
  if (!t) return
  if (!clear) {
    const r = blockReasonInput.value.trim()
    if (!r) {
      blockError.value = '请填写阻塞原因'
      return
    }
    blockModalOpen.value = false
    await patchTodoInline(t, { block_reason: r }, '已标记阻塞并同步总览清单')
  } else {
    blockModalOpen.value = false
    await patchTodoInline(t, { block_reason: '' }, '已解除阻塞')
  }
}

// 删除待办二次确认弹窗
const deleteTargetTodo = ref<Todo | null>(null)
const deletingTodo = ref(false)

async function confirmDeleteTodo() {
  const t = deleteTargetTodo.value
  if (!t || !canDeleteTodoRow(t)) return
  deletingTodo.value = true
  try {
    await api.deleteTodo(t.id, t.version, activeMeetingId.value)
    selectedTodoIds.value = selectedTodoIds.value.filter((id) => id !== t.id)
    deleteTargetTodo.value = null
    await reloadAfterMutation('todo')
    store.emitLiveSync('todo', {
      meetingId: activeMeetingId.value,
      projectId: t.project_id
    })
    store.toast(
      t.jira_key ? `已提交删除（将异步联动删除 Jira ${t.jira_key}）` : '待办已删除',
      'success'
    )
  } catch (err) {
    store.notifyError(err, '删除待办失败')
  } finally {
    deletingTodo.value = false
  }
}

// 单条行内转 Jira（严禁清空或改动 selectedTodoIds）
function openSingleJira(t: Todo) {
  if (!canInlineCreateJira(t)) return
  if (jiraModalOpen.value || retryingTodoId.value === t.id || rowSavingId.value === t.id) return
  singleJiraTodo.value = t
  jiraModalOpen.value = true
}

// 勾选批量/单条转 Jira
function openSelectedJira() {
  if (isReadOnly.value || jiraModalOpen.value) return
  if (selectedJiraTodos.value.length === 0) {
    store.toast('所选待办均已关联 Jira 或无建单权限', 'info')
    return
  }
  singleJiraTodo.value = null
  jiraModalOpen.value = true
}

function closeJiraModal() {
  jiraModalOpen.value = false
}

// 单条重试 Jira
async function retrySingleJira(t: Todo) {
  if (!canRetryJira(t)) return
  if (retryingTodoId.value === t.id || rowSavingId.value === t.id) return
  retryingTodoId.value = t.id
  rowSavingId.value = t.id
  try {
    const res = await api.retryJira([t.id])
    const item = res?.[0]
    if (item && item.state === 'failed' && item.error) {
      store.toast(item.error, 'error')
    } else {
      store.toast('已提交 Jira 重试队列', 'info')
    }
    await reloadAfterMutation('todo')
    if (currentProject.value) {
      store.emitLiveSync('todo', {
        meetingId: activeMeetingId.value,
        projectId: currentProject.value.id
      })
    }
    scheduleRetryRefresh()
  } catch (err) {
    store.notifyError(err, '重试 Jira 同步失败')
  } finally {
    retryingTodoId.value = null
    rowSavingId.value = null
  }
}

async function onJiraModalUpdated() {
  await reloadAfterMutation('todo')
  if (currentProject.value) {
    const submittableIdSet = new Set(
      currentProject.value.todos
        .filter(canSelectJira)
        .map((t) => t.id)
    )
    selectedTodoIds.value = selectedTodoIds.value.filter((id) => submittableIdSet.has(id))
    store.emitLiveSync('todo', {
      meetingId: activeMeetingId.value,
      projectId: currentProject.value.id
    })
  }
}

// 新增待办弹窗（及无里程碑时快捷创建里程碑）
const createTodoOpen = ref(false)
const newTodoMsId = ref<number | ''>('')
const newTodoTitle = ref('')
const newTodoAssignee = ref('')
const newTodoPriority = ref<TodoPriority>('medium')
const newTodoStart = ref('')
const newTodoEnd = ref('')
const newTodoDesc = ref('')
const newTodoErr = ref('')
const creatingTodo = ref(false)
const creatingTodoMode = ref<'save' | 'jira'>('save')

const resolvedNewTodoAssignee = computed(() =>
  canAssignOthersOnCreate.value ? newTodoAssignee.value : store.state.user?.id || ''
)

const canSaveAndSyncJiraOnCreate = computed(() => {
  const proj = currentProject.value
  if (!proj || isReadOnly.value || !canCreateTodoInCurrent.value) return false
  if (!resolvedNewTodoAssignee.value) return false
  return store.canCreateTodoJira({ assignee: resolvedNewTodoAssignee.value }, proj, activeLiveMeeting.value)
})

const createMsOpen = ref(false)
const newMsTitle = ref('')
const newMsErr = ref('')
const creatingMs = ref(false)
const openTodoAfterCreateMs = ref(false)

function openCreateMilestoneModal(autoOpenTodo = false) {
  if (!canCreateMilestone.value) return
  openTodoAfterCreateMs.value = autoOpenTodo
  newMsTitle.value = ''
  newMsErr.value = ''
  createMsOpen.value = true
}

function openAddTodoModal() {
  const proj = currentProject.value
  if (!proj || isMeetingEnded.value || !canCreateTodoInCurrent.value) return
  if (proj.milestones.length === 0) {
    if (canCreateMilestone.value) {
      openCreateMilestoneModal(true)
    } else {
      store.toast('该项目尚无里程碑，请先由项目汇报人、参与该项目的 SRE 或管理员创建里程碑', 'error')
    }
    return
  }
  newTodoMsId.value = proj.milestones[0]!.id
  const activeFollowers = activeProjectFollowers(proj)
  const uid = store.state.user?.id || ''
  if (!canAssignOthersOnCreate.value) {
    newTodoAssignee.value = uid
  } else {
    newTodoAssignee.value = activeFollowers.includes(uid)
      ? uid
      : activeFollowers[0] || ''
  }
  newTodoTitle.value = ''
  newTodoPriority.value = 'medium'
  newTodoStart.value = todayStr()
  newTodoEnd.value = ''
  newTodoDesc.value = ''
  newTodoErr.value = ''
  createTodoOpen.value = true
}

async function submitCreateMilestone() {
  const proj = currentProject.value
  if (!proj || creatingMs.value || !canCreateMilestone.value) return
  const title = newMsTitle.value.trim()
  if (!title) {
    newMsErr.value = '请输入里程碑标题'
    return
  }
  const mid = activeMeetingId.value
  creatingMs.value = true
  try {
    const created = await api.createMilestone({
      project_id: proj.id,
      title,
      meeting_id: mid,
      order: proj.milestones.length + 1
    })
    store.emitLiveSync('project', { projectId: proj.id, meetingId: mid })
    if (currentProject.value?.id !== proj.id || activeMeetingId.value !== mid) return
    createMsOpen.value = false
    await reloadAfterMutation('milestone')
    if (currentProject.value?.id !== proj.id || activeMeetingId.value !== mid) return
    const createdIdx = currentProjectMilestones.value.findIndex((m) => m.id === created.id)
    if (createdIdx >= 0) reportMilestonesPager.goToIndex(createdIdx)
    if (createdIdx < 0) {
      store.toast('里程碑已创建，请刷新查看', 'info')
      return
    }
    if (openTodoAfterCreateMs.value) {
      openTodoAfterCreateMs.value = false
      store.toast('里程碑已创建，现在可新增待办', 'success')
      openAddTodoModal()
      newTodoMsId.value = created.id
    } else {
      store.toast('里程碑已创建', 'success')
    }
  } catch (err) {
    store.notifyError(err, '创建里程碑失败')
  } finally {
    creatingMs.value = false
  }
}

async function submitCreateTodo(andSyncJira = false) {
  const proj = currentProject.value
  if (!proj || creatingTodo.value || !canCreateTodoInCurrent.value) return
  newTodoErr.value = ''
  const title = newTodoTitle.value.trim()
  const resolvedAssignee = resolvedNewTodoAssignee.value
  if (!proj.milestones.some(ms => ms.id === newTodoMsId.value)) {
    newTodoErr.value = '请选择所属里程碑'
    return
  }
  if (!title) {
    newTodoErr.value = '请输入待办标题'
    return
  }
  if (!resolvedAssignee || store.isPickerHiddenPerson(resolvedAssignee)) {
    newTodoErr.value = '请选择本项目跟进人'
    return
  }
  if (newTodoStart.value && newTodoEnd.value && newTodoStart.value > newTodoEnd.value) {
    newTodoErr.value = '开始日期不能晚于截止日期'
    return
  }

  const mid = activeMeetingId.value
  creatingTodo.value = true
  creatingTodoMode.value = andSyncJira ? 'jira' : 'save'
  try {
    const saved = await api.createTodo({
      milestone_id: Number(newTodoMsId.value),
      title,
      assignee: resolvedAssignee,
      priority: newTodoPriority.value,
      start_date: newTodoStart.value || null,
      end_date: newTodoEnd.value || null,
      description: newTodoDesc.value.trim(),
      meeting_id: mid
    })
    store.emitLiveSync('todo', { meetingId: mid, projectId: proj.id })
    if (currentProject.value?.id !== proj.id || activeMeetingId.value !== mid) return
    createTodoOpen.value = false
    await reloadAfterMutation('todo')
    if (currentProject.value?.id !== proj.id || activeMeetingId.value !== mid) return
    if (andSyncJira && canInlineCreateJira(saved)) {
      store.toast('待办已保存，请确认转 Jira 信息', 'success')
      openSingleJira(saved)
    } else {
      store.toast('已新增待办并写入项目数据', 'success')
    }
  } catch (err) {
    store.notifyError(err, '新增待办失败')
  } finally {
    creatingTodo.value = false
  }
}

// 汇报结论快捷编辑弹窗（会中支持直接补充结论/进展）
const reportModalOpen = ref(false)
const editProgress = ref('')
const editRisk = ref('')
const editPlans = ref('')
const editConclusion = ref('')
const editReportVersion = ref(0)
const editMeetingVersion = ref(0)
const reportDraftBase = ref({ progress: '', risk: '', plans: '', conclusion: '' })
const savingReport = ref(false)
const reportConflictMsg = ref('')
const reportConflictLatest = ref<MeetingReport | null>(null)
const refreshingReportConflict = ref(false)

const canEditMeetingReport = computed(() => {
  if (
    scopeType.value !== 'meeting' ||
    !selectedMeeting.value ||
    isMeetingEnded.value ||
    !currentProject.value
  ) {
    return false
  }
  return store.canEditMeetingReport(selectedMeeting.value, currentProject.value)
})

const isReportDraftDirty = computed(
  () =>
    reportModalOpen.value &&
    (editProgress.value !== reportDraftBase.value.progress ||
      editRisk.value !== reportDraftBase.value.risk ||
      editPlans.value !== reportDraftBase.value.plans ||
      editConclusion.value !== reportDraftBase.value.conclusion)
)

function openEditReportModal() {
  const proj = currentProject.value
  const meeting = selectedMeeting.value
  if (!proj || !meeting || !canEditMeetingReport.value) return
  const baseProgress = proj.report.progress || ''
  const baseRisk = proj.report.risk || ''
  const basePlans = proj.report.plans || ''
  const baseConclusion = proj.report.conclusion || ''
  editProgress.value = baseProgress
  editRisk.value = baseRisk
  editPlans.value = basePlans
  editConclusion.value = baseConclusion
  editReportVersion.value = proj.report.version ?? 0
  editMeetingVersion.value = meeting.version
  reportDraftBase.value = {
    progress: baseProgress,
    risk: baseRisk,
    plans: basePlans,
    conclusion: baseConclusion
  }
  reportConflictMsg.value = ''
  reportConflictLatest.value = null
  reportModalOpen.value = true
}

function closeReportModal() {
  if (savingReport.value) return
  if (isReportDraftDirty.value) {
    const ok = window.confirm('当前汇报弹窗存在未保存的草稿，确认放弃修改并关闭吗？')
    if (!ok) return
  }
  reportModalOpen.value = false
  reportConflictMsg.value = ''
  reportConflictLatest.value = null
}

async function refreshLatestReportForConflict(meetingId: number, projectId: number) {
  refreshingReportConflict.value = true
  try {
    const fresh = await api.getMeeting(meetingId)
    if (unmounted || activeMeetingId.value !== meetingId || currentProject.value?.id !== projectId) return
    selectedMeeting.value = fresh
    const latestProj = (fresh.projects || []).find((p) => p.id === projectId)
    if (latestProj?.report) {
      reportConflictLatest.value = { ...latestProj.report }
      editReportVersion.value = latestProj.report.version ?? 0
      editMeetingVersion.value = fresh.version
    }
  } catch (err) {
    store.notifyError(err, '刷新最新版汇报失败')
  } finally {
    refreshingReportConflict.value = false
  }
}

async function handleRefreshConflictReport() {
  const m = selectedMeeting.value
  const proj = currentProject.value
  if (!m || !proj || refreshingReportConflict.value) return
  await refreshLatestReportForConflict(m.id, proj.id)
  store.toast('已刷新服务器最新版汇报，当前草稿保持不变', 'info')
}

async function submitEditReport() {
  const m = selectedMeeting.value
  const proj = currentProject.value
  if (!m || !proj || !reportModalOpen.value || !canEditMeetingReport.value || savingReport.value) return
  savingReport.value = true
  try {
    const updated = await api.submitReport(m.id, {
      project_id: proj.id,
      progress: editProgress.value,
      risk: editRisk.value,
      plans: editPlans.value,
      conclusion: editConclusion.value,
      submitted: true,
      version: editMeetingVersion.value,
      report_version: editReportVersion.value
    })
    if (activeMeetingId.value !== m.id || currentProject.value?.id !== proj.id) return
    selectedMeeting.value = updated
    reportDraftBase.value = {
      progress: editProgress.value,
      risk: editRisk.value,
      plans: editPlans.value,
      conclusion: editConclusion.value
    }
    reportConflictMsg.value = ''
    reportConflictLatest.value = null
    reportModalOpen.value = false
    store.emitLiveSync('meeting', { meetingId: m.id, projectId: proj.id })
    store.toast('本期汇报与会议结论已保存', 'success')
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      if (activeMeetingId.value !== m.id || currentProject.value?.id !== proj.id) return
      // 409 冲突：不关闭弹窗、不覆盖用户输入草稿
      reportConflictMsg.value =
        err.message || '本期汇报已被其他人更新，当前输入的草稿已保留。请核对最新版后重提。'
      await refreshLatestReportForConflict(m.id, proj.id)
    } else {
      store.notifyError(err, '保存汇报与结论失败')
    }
  } finally {
    savingReport.value = false
  }
}

function leaveReportEditor() {
  if (isReportDraftDirty.value && !window.confirm('汇报有未保存的修改，确认放弃并离开？')) return false
  reportModalOpen.value = false
  return true
}

onBeforeRouteLeave(leaveReportEditor)
onBeforeRouteUpdate((to, from) => {
  if (to.query.p !== from.query.p || to.query.mid !== from.query.mid ||
      to.query.mode !== from.query.mode || to.query.scope !== from.query.scope) return leaveReportEditor()
})

function protectReportOnReload(event: BeforeUnloadEvent) {
  if (!isReportDraftDirty.value) return
  event.preventDefault()
  event.returnValue = ''
}

// ==================== 6. 右栏：上期遗留与会议链接 ====================
interface ScreenCarryOverItem {
  id: number
  project_id: number
  title: string
  assignee: string
  assignee_name?: string
  end_date: string | null
  current_status: string
  plan?: 'short' | 'long'
  jira_key?: string | null
  block_reason?: string
  overdue?: boolean
}

const projectCarryOverItems = computed<ScreenCarryOverItem[]>(() => {
  const proj = currentProject.value
  if (!proj) return []
  if (isCurrentEventProject.value && scopeType.value === 'meeting') {
    return activeScreenEventSortedTasks.value.map((t) => ({
      id: t.id,
      project_id: proj.id,
      title: t.title,
      assignee: t.assignee_name || '',
      assignee_name: t.assignee_name || '—',
      end_date: t.due_date || null,
      plan: t.plan,
      jira_key: t.jira_key || null,
      block_reason: t.block_reason || '',
      overdue: t.overdue,
      current_status: t.done ? 'done' : 'open'
    }))
  }
  const rev = selectedMeeting.value?.review
  if (!rev || !Array.isArray(rev.items)) return []
  return rev.items
    .filter((it) => it.project_id === proj.id)
    .map((it) => ({
      id: it.id,
      project_id: it.project_id,
      title: it.title,
      assignee: it.assignee,
      end_date: it.end_date,
      current_status: it.current_status
    }))
})

const reportCarryPager = useClientPagination(projectCarryOverItems, 8)

watch(
  [() => currentProject.value?.id, activeScreenEventId, scopeType, selectedMeetingId, customStart, customEnd],
  () => {
    reportMilestonesPager.resetPage()
    reportTodosPager.resetPage()
    reportEventsPager.resetPage()
    reportCarryPager.resetPage()
  }
)

const meetingCarrySummary = computed(() => {
  const items = projectCarryOverItems.value
  const total = items.length
  const closed = items.filter((it) => it.current_status === 'done').length
  const deleted = items.filter((it) => it.current_status === 'deleted').length
  const remaining = total - closed - deleted
  return { total, closed, remaining }
})

function carryStatusBadge(status: string) {
  if (status === 'done') return { cls: 'badge s', text: '已关闭' }
  if (status === 'deleted') return { cls: 'badge', text: '已删除' }
  if (status === 'doing') return { cls: 'badge a', text: '进行中' }
  return { cls: 'badge r', text: '未完成' }
}

const meetingReportRelativePath = computed(() => {
  if (!selectedMeeting.value) return ''
  return buildMeetingPath(selectedMeeting.value.id, { view: 'reporter' })
})

const canShareMeetingReport = computed(() => {
  const m = selectedMeeting.value
  return Boolean(
    scopeType.value === 'meeting' && m && (m.status === 'locked' || m.status === 'live')
  )
})

const meetingReportUrl = computed(() =>
  meetingReportRelativePath.value ? toAbsoluteAppUrl(meetingReportRelativePath.value) : ''
)

const manualCopyModalOpen = ref(false)
const manualCopyUrl = ref('')
const manualCopyInputRef = ref<HTMLTextAreaElement | null>(null)

function selectManualCopyUrl() {
  const el = manualCopyInputRef.value
  if (!el) return
  el.focus()
  el.select()
  try {
    el.setSelectionRange(0, el.value.length)
  } catch {
    // ignore selection errors
  }
}

function closeManualCopyModal() {
  manualCopyModalOpen.value = false
}

async function copyMeetingReportLink() {
  const fullUrl = meetingReportUrl.value
  if (!fullUrl) return
  const copied = await copyText(fullUrl)
  if (copied) {
    store.toast('已复制会议汇报链接', 'success')
    return
  }
  manualCopyUrl.value = fullUrl
  manualCopyModalOpen.value = true
  await nextTick()
  selectManualCopyUrl()
}

// ==================== 7. 数据加载、范围切换与 URL 查询双向同步 ====================
const generalLoaded = ref(false)
const routeSyncReady = ref(false)
let lastSyncedQuerySig = ''
let unmounted = false
let scopeReqSeq = 0
let retryRefreshTimer: ReturnType<typeof setTimeout> | null = null
let todoRefreshInFlight: Promise<void> | null = null
let todoRefreshQueued = false

function firstQueryString(raw: unknown): string {
  if (typeof raw === 'string') return raw
  if (Array.isArray(raw) && typeof raw[0] === 'string') return raw[0]
  return ''
}

function isValidDateParam(raw: string): boolean {
  return /^\d{4}-\d{2}-\d{2}$/.test(raw)
}

function buildScreenQuery(): Record<string, string> {
  const query: Record<string, string> = {
    scope: scopeType.value,
    mode: mode.value
  }
  if (scopeType.value === 'meeting' && selectedMeetingId.value) {
    query.mid = String(selectedMeetingId.value)
  }
  if (scopeType.value === 'custom') {
    if (customStart.value) query.start = customStart.value
    if (customEnd.value) query.end = customEnd.value
  }
  if (currentProjectId.value) {
    query.p = String(currentProjectId.value)
  }
  const safeBack = parseSafeReturnPath(route.query.back)
  if (safeBack) {
    query.back = safeBack
  }
  return query
}

function screenQuerySignature(rawQuery: Record<string, unknown>): string {
  const keys = ['scope', 'mid', 'mode', 'p', 'start', 'end', 'back']
  const parts: string[] = []
  for (const k of keys) {
    const v = firstQueryString(rawQuery[k]).trim()
    if (v) parts.push(`${k}=${v}`)
  }
  return parts.join('&')
}

function syncQueryToRoute() {
  if (!routeSyncReady.value || unmounted) return
  const nextQuery = buildScreenQuery()
  const nextSig = screenQuerySignature(nextQuery)
  const curSig = screenQuerySignature(route.query as Record<string, unknown>)
  if (nextSig === curSig) {
    lastSyncedQuerySig = nextSig
    return
  }
  lastSyncedQuerySig = nextSig
  void router.replace({ path: '/screen', query: nextQuery })
}

watch([scopeType, selectedMeetingId, mode, currentProjectId, customStart, customEnd], () => {
  syncQueryToRoute()
})

watch([customStart, customEnd], () => {
  if (!routeSyncReady.value || scopeType.value !== 'custom') return
  if (customStart.value && customEnd.value && customStart.value > customEnd.value) {
    store.toast('开始日期不能晚于结束日期', 'error')
    return
  }
  void loadGeneralData(false, 'navigation', false, currentProjectId.value)
})

function scheduleRetryRefresh() {
  if (retryRefreshTimer) clearTimeout(retryRefreshTimer)
  retryRefreshTimer = setTimeout(() => {
    retryRefreshTimer = null
    void reloadAfterMutation('todo')
  }, 1200)
}

function isAuthError(err: unknown): boolean {
  return err instanceof ApiError && (err.status === 401 || err.status === 403)
}

function formatScreenErrorReason(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.message) return err.message
  if (err instanceof Error && err.message) return err.message
  return fallback
}

function clearGeneralSnapshot() {
  generalLoaded.value = false
  loadedRange = ''
  generalSnapshotUserId.value = ''
  rawProjects.value = []
  rawMilestones.value = []
  rawTodos.value = []
  rawWorkItems.value = []
  analyticsData.value = null
}

function clearAllScreenData() {
  clearGeneralSnapshot()
  meetingSnapshotUserId.value = ''
  selectedMeeting.value = null
  meetings.value = []
  currentProjectEvents.value = []
  legacyTodoModalTarget.value = null
  drillType.value = null
  filterAssignee.value = ''
}

const activeBlockingError = computed(() =>
  scopeType.value === 'meeting' ? meetingLoadError.value : generalLoadError.value
)

const activeStaleRefreshError = computed(() =>
  scopeType.value === 'meeting' ? meetingStaleError.value : generalStaleError.value
)

function handleGeneralRefreshFailure(err: unknown, reqUserId: string) {
  if (unmounted) return
  if (isAuthError(err) || (store.state.user?.id || '') !== reqUserId || !reqUserId) {
    clearAllScreenData()
    generalStaleError.value = ''
    generalLoadError.value = formatScreenErrorReason(err, '登录状态已变更或权限不足，请重新加载')
    return
  }
  const canKeep =
    generalLoaded.value &&
    generalSnapshotUserId.value === reqUserId &&
    loadedRange === rangeKey.value &&
    analyticsData.value !== null
  if (canKeep) {
    generalLoadError.value = ''
    generalStaleError.value = formatScreenErrorReason(err, '大屏数据刷新失败')
  } else {
    clearGeneralSnapshot()
    generalStaleError.value = ''
    generalLoadError.value = formatScreenErrorReason(err, '加载大屏数据失败')
  }
}

async function loadGeneralData(
  silent = false,
  readMode: ListRead = silent ? 'fresh' : 'navigation',
  includeMeetings = true,
  preferredProjectId: number | null = null
) {
  const seq = ++scopeReqSeq
  const reqUserId = store.state.user?.id || ''
  if (!reqUserId) {
    clearAllScreenData()
    loading.value = false
    return
  }
  if (generalSnapshotUserId.value && generalSnapshotUserId.value !== reqUserId) {
    clearGeneralSnapshot()
  }
  if (!silent) loading.value = true
  try {
    const needMeetings = includeMeetings || meetings.value.length === 0
    const [projList, msList, todoList, workList, analyticsRes, mtgList] = await Promise.all([
      readProjects(readMode),
      api.listMilestones(undefined, readMode),
      api.listTodos(undefined, readMode),
      api.listWorkItems({ scope: 'all' }),
      api.getAnalyticsOverview(eventDateQuery()),
      needMeetings ? api.listMeetings(readMode) : Promise.resolve(meetings.value)
    ])
    if (seq !== scopeReqSeq || unmounted) return
    if ((store.state.user?.id || '') !== reqUserId) {
      clearAllScreenData()
      return
    }
    if (
      !Array.isArray(projList) ||
      !Array.isArray(workList) ||
      !analyticsRes ||
      typeof analyticsRes !== 'object' ||
      !Array.isArray(analyticsRes.projects)
    ) {
      throw new Error('大屏统计接口返回数据格式异常')
    }
    rawProjects.value = projList
    rawMilestones.value = Array.isArray(msList) ? msList : []
    rawTodos.value = Array.isArray(todoList) ? todoList : []
    rawWorkItems.value = workList
    analyticsData.value = analyticsRes
    if (needMeetings) {
      meetings.value = Array.isArray(mtgList) ? mtgList : []
    }
    loadedRange = rangeKey.value
    generalSnapshotUserId.value = reqUserId
    generalLoaded.value = true
    generalLoadError.value = ''
    generalStaleError.value = ''
    if (preferredProjectId && scopeProjects.value.some((p) => p.id === preferredProjectId)) {
      currentProjectId.value = preferredProjectId
    }
  } catch (err) {
    if (seq !== scopeReqSeq || unmounted) return
    handleGeneralRefreshFailure(err, reqUserId)
  } finally {
    if (seq === scopeReqSeq) loading.value = false
  }
}

async function handleUnavailableMeeting(error: unknown, mid: number | null) {
  meetingStaleError.value = ''
  if (error instanceof ApiError && error.status === 404) {
    selectedMeeting.value = null
    meetingSnapshotUserId.value = ''
    meetings.value = meetings.value.filter(m => m.id !== mid)
    store.toast('该会议已不在有效列表中', 'info')
    await router.replace('/meetings')
    return
  }
  clearAllScreenData()
  meetingLoadError.value = formatScreenErrorReason(error, '登录状态已变更或权限不足，请重新加载')
}

const presentationBlocked = computed(() =>
  reportModalOpen.value || blockModalOpen.value || createTodoOpen.value || createMsOpen.value ||
  jiraModalOpen.value || eventTimeModalOpen.value || editingTitleTodo.value !== null ||
  deleteTargetTodo.value !== null
)
let pendingPresentation: number | null = null

// A refresh with the same presenter selection must preserve a viewer's local navigation.
watch([() => selectedMeeting.value?.id, () => selectedMeeting.value?.current_project_id, presentationBlocked],
  ([id, next, blocked], [previousId, previous]) => {
    if (id !== previousId || !next || scopeType.value !== 'meeting' ||
        selectedMeeting.value?.status === 'ended') {
      pendingPresentation = null
      return
    }
    if (next !== previous) pendingPresentation = next
    if (!blocked && pendingPresentation === next && selectedMeeting.value?.projects?.some(p => p.id === next)) {
      currentProjectId.value = next
      pendingPresentation = null
    }
  })

const pendingMeetingRead = ref(0)
useLiveMeetingRefresh(
  () => !pendingMeetingRead.value && scopeType.value === 'meeting' &&
    selectedMeeting.value?.id === selectedMeetingId.value && meetingSnapshotUserId.value === store.state.user?.id
    ? selectedMeeting.value : null,
  next => {
    selectedMeeting.value = next
    const { status, version, current_project_id } = next
    meetings.value = meetings.value.map(m => m.id === next.id ? { ...m, status, version, current_project_id } : m)
    meetingStaleError.value = ''
    generalLoaded.value = false
  },
  error => { void handleUnavailableMeeting(error, selectedMeetingId.value) }
)

async function loadMeetingScope(
  mid: number,
  silent = false,
  targetMode: ScreenMode | null = null,
  preferredProjectId: number | null = null,
  refreshMeetingsList = false
) {
  const seq = ++scopeReqSeq
  const reqUserId = store.state.user?.id || ''
  if (!reqUserId) {
    clearAllScreenData()
    loading.value = false
    return
  }
  if (meetingSnapshotUserId.value && meetingSnapshotUserId.value !== reqUserId) {
    selectedMeeting.value = null
    meetingSnapshotUserId.value = ''
  }
  pendingMeetingRead.value = seq
  if (!silent) loading.value = true
  try {
    const needMeetings = refreshMeetingsList || meetings.value.length === 0
    const readMode: ListRead = silent || refreshMeetingsList ? 'fresh' : 'navigation'
    const [mtgDetail, mtgList] = await Promise.all([
      api.getMeeting(mid),
      needMeetings ? api.listMeetings(readMode) : Promise.resolve(meetings.value)
    ])
    if (seq !== scopeReqSeq || unmounted) return
    if ((store.state.user?.id || '') !== reqUserId) {
      clearAllScreenData()
      return
    }
    if (needMeetings) {
      meetings.value = Array.isArray(mtgList) ? mtgList : []
    }
    const isSameMeeting = selectedMeeting.value?.id === mtgDetail.id
    if (isSameMeeting && selectedMeeting.value && mtgDetail.version < selectedMeeting.value.version) {
      meetingLoadError.value = ''
      meetingStaleError.value = ''
      return
    }
    selectedMeeting.value = mtgDetail
    selectedMeetingId.value = mtgDetail.id
    meetingSnapshotUserId.value = reqUserId
    meetingLoadError.value = ''
    meetingStaleError.value = ''
    scopeType.value = 'meeting'

    const mProjs = mtgDetail.projects || []
    if (preferredProjectId && mProjs.some((p) => p.id === preferredProjectId)) {
      currentProjectId.value = preferredProjectId
    } else if (
      (silent || isSameMeeting) &&
      currentProjectId.value &&
      mProjs.some((p) => p.id === currentProjectId.value)
    ) {
      // Preserve current focused project on refresh
    } else if (
      mtgDetail.current_project_id &&
      mProjs.some((p) => p.id === mtgDetail.current_project_id)
    ) {
      currentProjectId.value = mtgDetail.current_project_id
    } else if (mProjs.length > 0) {
      currentProjectId.value = mProjs[0]!.id
    } else {
      currentProjectId.value = null
    }

    if (targetMode) {
      mode.value = targetMode
    }
  } catch (err) {
    if (seq !== scopeReqSeq || unmounted) return
    if (isAuthError(err) || (store.state.user?.id || '') !== reqUserId || (err instanceof ApiError && err.status === 404)) {
      await handleUnavailableMeeting(err, mid)
      return
    }
    const canKeepMeeting = Boolean(
      selectedMeeting.value &&
        selectedMeeting.value.id === mid &&
        meetingSnapshotUserId.value === reqUserId
    )
    if (canKeepMeeting) {
      meetingLoadError.value = ''
      meetingStaleError.value = formatScreenErrorReason(err, '会议投屏数据刷新失败')
    } else {
      selectedMeeting.value = null
      meetingSnapshotUserId.value = ''
      meetingStaleError.value = ''
      meetingLoadError.value = formatScreenErrorReason(err, '加载会议投屏数据失败')
    }
  } finally {
    if (pendingMeetingRead.value === seq) pendingMeetingRead.value = 0
    if (seq === scopeReqSeq) loading.value = false
  }
}

async function reloadAfterMutation(kind: 'todo' | 'milestone' | 'project' | 'event') {
  if (unmounted) return
  if (scopeType.value === 'meeting' && selectedMeetingId.value) {
    generalLoaded.value = false
    await loadMeetingScope(selectedMeetingId.value, true)
    return
  }

  const reqUserId = store.state.user?.id || ''
  if (!reqUserId) {
    clearAllScreenData()
    return
  }

  if (kind === 'todo') {
    if (todoRefreshInFlight) {
      todoRefreshQueued = true
      return todoRefreshInFlight
    }
    const seq = scopeReqSeq
    const scope = scopeType.value
    const range = rangeKey.value
    const current = () => !unmounted && seq === scopeReqSeq && scopeType.value === scope &&
      rangeKey.value === range && (store.state.user?.id || '') === reqUserId
    const run = (async () => {
      try {
        const [todoList, workList, analyticsRes] = await Promise.all([
          api.listTodos(undefined, 'fresh'),
          api.listWorkItems({ scope: 'all' }),
          api.getAnalyticsOverview(eventDateQuery())
        ])
        if (!current()) return
        if (
          !Array.isArray(workList) ||
          !analyticsRes ||
          typeof analyticsRes !== 'object' ||
          !Array.isArray(analyticsRes.projects)
        ) {
          throw new Error('大屏统计接口返回数据格式异常')
        }
        rawTodos.value = Array.isArray(todoList) ? todoList : []
        rawWorkItems.value = workList
        analyticsData.value = analyticsRes
        generalSnapshotUserId.value = reqUserId
        generalLoadError.value = ''
        generalStaleError.value = ''
      } catch (err) {
        if (current()) handleGeneralRefreshFailure(err, reqUserId)
      }
    })()
    todoRefreshInFlight = run
    try {
      await run
    } finally {
      todoRefreshInFlight = null
      if (!unmounted && todoRefreshQueued) {
        todoRefreshQueued = false
        void reloadAfterMutation('todo')
      }
    }
    return
  }

  if (kind === 'milestone') {
    try {
      const list = await api.listMilestones(undefined, 'fresh')
      if (!unmounted && (store.state.user?.id || '') === reqUserId) {
        rawMilestones.value = Array.isArray(list) ? list : []
        generalStaleError.value = ''
      }
    } catch (err) {
      handleGeneralRefreshFailure(err, reqUserId)
    }
    return
  }

  if (kind === 'event') {
    try {
      const seq = scopeReqSeq
      const [list, workList, analyticsRes] = await Promise.all([
        readProjects('fresh'),
        api.listWorkItems({ scope: 'all' }),
        api.getAnalyticsOverview(eventDateQuery())
      ])
      if (unmounted || seq !== scopeReqSeq || (store.state.user?.id || '') !== reqUserId) return
      if (
        !Array.isArray(list) ||
        !Array.isArray(workList) ||
        !analyticsRes ||
        typeof analyticsRes !== 'object' ||
        !Array.isArray(analyticsRes.projects)
      ) {
        throw new Error('大屏统计接口返回数据格式异常')
      }
      rawProjects.value = list
      rawWorkItems.value = workList
      analyticsData.value = analyticsRes
      generalSnapshotUserId.value = reqUserId
      generalLoadError.value = ''
      generalStaleError.value = ''
    } catch (err) {
      handleGeneralRefreshFailure(err, reqUserId)
    }
    return
  }

  // Project-level change in general scope: refresh projects + milestones + todos + work-items + analytics
  await loadGeneralData(true, 'fresh', false)
}

async function reloadCurrentScope(silent = false) {
  if (scopeType.value === 'meeting' && selectedMeetingId.value) {
    await loadMeetingScope(selectedMeetingId.value, silent, null, currentProjectId.value, !silent)
  } else {
    await loadGeneralData(silent, 'fresh', true, currentProjectId.value)
  }
  if (mode.value === 'report' && currentProject.value && isEventProject(currentProject.value)) {
    await loadCurrentProjectEvents(currentProject.value.id, silent)
  }
}

async function handleScopeSelectChange(nextScope: ScopeType) {
  clearDrill()
  if (nextScope === 'meeting') {
    const targetId = selectedMeetingId.value || meetings.value[0]?.id || null
    if (targetId) {
      scopeType.value = 'meeting'
      selectedMeetingId.value = targetId
      await loadMeetingScope(targetId, false, mode.value, null, false)
    } else {
      store.toast('当前暂无可选会议', 'info')
      scopeType.value = 'all'
    }
    return
  }

  selectedMeeting.value = null
  selectedMeetingId.value = null
  scopeType.value = nextScope
  if (nextScope === 'custom' && !customStart.value && !customEnd.value) {
    const end = todayStr()
    const d = new Date()
    d.setDate(d.getDate() - 13)
    const y = d.getFullYear()
    const m = String(d.getMonth() + 1).padStart(2, '0')
    const day = String(d.getDate()).padStart(2, '0')
    customStart.value = `${y}-${m}-${day}`
    customEnd.value = end
  }
  if (
    !generalLoaded.value ||
    generalSnapshotUserId.value !== (store.state.user?.id || '') ||
    loadedRange !== rangeKey.value
  ) {
    await loadGeneralData(false, 'navigation', false)
  } else {
    ++scopeReqSeq
    loading.value = false
  }
}

async function handleMeetingDropdownChange(event: Event) {
  const val = Number((event.target as HTMLSelectElement).value)
  if (!val) return
  clearDrill()
  selectedMeetingId.value = val
  await loadMeetingScope(val, false, mode.value, null, false)
}

async function applyRouteQuery() {
  const rawScope = firstQueryString(route.query.scope)
  const rawMode = firstQueryString(route.query.mode)
  const midParam = parsePositiveIntQuery(route.query.mid)
  const pParam = parsePositiveIntQuery(route.query.p)
  const startParam = firstQueryString(route.query.start)
  const endParam = firstQueryString(route.query.end)

  if (midParam) {
    const targetMode: ScreenMode = rawMode === 'overview' ? 'overview' : 'report'
    scopeType.value = 'meeting'
    selectedMeetingId.value = midParam
    mode.value = targetMode
    await loadMeetingScope(midParam, false, targetMode, pParam, false)
    return
  }

  const nextScope: ScopeType =
    rawScope === 'custom' ? 'custom' : rawScope === 'active' ? 'active' : 'all'
  const nextMode: ScreenMode = rawMode === 'report' ? 'report' : 'overview'
  selectedMeeting.value = null
  selectedMeetingId.value = null
  scopeType.value = nextScope
  mode.value = nextMode
  if (nextScope === 'custom') {
    customStart.value = isValidDateParam(startParam) ? startParam : ''
    customEnd.value = isValidDateParam(endParam) ? endParam : ''
    if (customEnd.value && customStart.value > customEnd.value) {
      customEnd.value = ''
      store.toast('结束日期早于开始日期，请重新选择', 'info')
    }
  }

  if (
    !generalLoaded.value ||
    generalSnapshotUserId.value !== (store.state.user?.id || '') ||
    loadedRange !== rangeKey.value
  ) {
    await loadGeneralData(false, 'navigation', true, pParam)
  } else {
    loading.value = false
  }
  if (unmounted) return

  const list = scopeProjects.value
  if (pParam && list.some((p) => p.id === pParam)) {
    currentProjectId.value = pParam
  } else if (list.length > 0) {
    if (
      currentProjectId.value === null ||
      !list.some((p) => p.id === currentProjectId.value)
    ) {
      currentProjectId.value = list[0]!.id
    }
  } else {
    currentProjectId.value = null
  }
}

watch(
  () => route.fullPath,
  async () => {
    if (!routeSyncReady.value || unmounted) return
    const curSig = screenQuerySignature(route.query as Record<string, unknown>)
    if (curSig === lastSyncedQuerySig || curSig === screenQuerySignature(buildScreenQuery())) {
      return
    }
    routeSyncReady.value = false
    try {
      await applyRouteQuery()
    } finally {
      if (!unmounted) {
        routeSyncReady.value = true
        lastSyncedQuerySig = screenQuerySignature(route.query as Record<string, unknown>)
      }
    }
  }
)

watch(
  () => store.state.user?.id || '',
  (nextUid, prevUid) => {
    if (nextUid !== prevUid) {
      scopeReqSeq += 1
      clearAllScreenData()
      generalLoadError.value = ''
      generalStaleError.value = ''
      meetingLoadError.value = ''
      meetingStaleError.value = ''
      if (nextUid && routeSyncReady.value && !unmounted) {
        void reloadCurrentScope(false)
      }
    }
  }
)

function handleSessionUnauthorized() {
  scopeReqSeq += 1
  clearAllScreenData()
  generalStaleError.value = ''
  meetingStaleError.value = ''
  generalLoadError.value = '登录会话已失效，请重新登录'
  meetingLoadError.value = '登录会话已失效，请重新登录'
}

let offSync: (() => void) | null = null

onMounted(async () => {
  window.addEventListener('beforeunload', protectReportOnReload)
  window.addEventListener(sessionUnauthorizedEvent, handleSessionUnauthorized)
  syncPresentingState()
  document.addEventListener('fullscreenchange', syncPresentingState)
  const layoutEl = document.querySelector('.layout')
  if (layoutEl && typeof MutationObserver !== 'undefined') {
    layoutObserver = new MutationObserver(syncPresentingState)
    layoutObserver.observe(layoutEl, { attributes: true, attributeFilter: ['class'] })
  }
  updateClock()
  clockTimer = setInterval(updateClock, 1000)

  await applyRouteQuery()
  if (unmounted) return
  routeSyncReady.value = true
  syncQueryToRoute()

  offSync = store.onLiveSync((ev) => {
    if (ev.kind === 'present') {
      if (
        scopeType.value === 'meeting' &&
        ev.meetingId === selectedMeetingId.value &&
        ev.projectId
      ) {
        if (selectedMeeting.value) {
          selectedMeeting.value = {
            ...selectedMeeting.value,
            current_project_id: ev.projectId
          }
        }
        // A presentation change must not move an open editor onto another project.
        if (presentationBlocked.value) return
        if (ev.projectId !== currentProjectId.value) {
          currentProjectId.value = ev.projectId
        }
        void loadMeetingScope(ev.meetingId, true, null, ev.projectId, false)
      }
      return
    }
    if (ev.kind === 'event') {
      if (scopeType.value === 'meeting' && selectedMeetingId.value) {
        generalLoaded.value = false
        if (selectedMeeting.value?.status !== 'ended') {
          void reloadAfterMutation('event')
        }
      } else {
        void reloadAfterMutation('event')
      }
      if (
        mode.value === 'report' &&
        currentProject.value &&
        isEventProject(currentProject.value)
      ) {
        void loadCurrentProjectEvents(currentProject.value.id, true)
      }
      return
    }
    if (ev.kind === 'catalog') {
      void store.refreshCatalog()
      return
    }
    if (scopeType.value === 'meeting' && selectedMeetingId.value) {
      if (ev.kind === 'meeting') {
        const sharesProject = ev.projectId && selectedMeeting.value?.status !== 'ended' &&
          selectedMeeting.value?.projects?.some((p) => p.id === ev.projectId)
        if (ev.meetingId && ev.meetingId !== selectedMeetingId.value && !sharesProject) {
          void api.listMeetings('fresh').then((list) => {
            if (!unmounted) meetings.value = Array.isArray(list) ? list : []
          }).catch((err) => {
            if (isAuthError(err)) {
              clearAllScreenData()
              meetingLoadError.value = formatScreenErrorReason(err, '登录状态已变更或权限不足')
            }
          })
        } else {
          void loadMeetingScope(selectedMeetingId.value, true, null, currentProjectId.value, true)
        }
        return
      }
      // Ended meeting snapshots are frozen; todo/project mutations do not alter them
      generalLoaded.value = false
      if (selectedMeeting.value?.status === 'ended') return
      void reloadAfterMutation('todo')
      return
    }
    if (ev.kind === 'todo') {
      void reloadAfterMutation('todo')
    } else if (ev.kind === 'meeting') {
      void api.listMeetings('fresh').then((list) => {
        if (!unmounted) meetings.value = Array.isArray(list) ? list : []
      }).catch((err) => {
        if (isAuthError(err)) {
          clearAllScreenData()
          generalLoadError.value = formatScreenErrorReason(err, '登录状态已变更或权限不足')
        }
      })
    } else if (ev.kind === 'project') {
      void reloadAfterMutation('project')
    }
  })
})

watch(
  () => ({
    meeting: selectedMeeting.value ? { id: selectedMeeting.value.id, title: selectedMeeting.value.title } : null,
    project: currentProject.value ? { id: currentProject.value.id, name: currentProject.value.name } : null
  }),
  (ctx) => {
    ;(store as unknown as { setActiveEntityContext?: (c: Record<string, unknown>) => void })
      .setActiveEntityContext?.(ctx)
  },
  { immediate: true }
)

onBeforeUnmount(() => {
  ;(store as unknown as { clearActiveEntityContext?: () => void }).clearActiveEntityContext?.()
  window.removeEventListener('beforeunload', protectReportOnReload)
  window.removeEventListener(sessionUnauthorizedEvent, handleSessionUnauthorized)
  document.removeEventListener('fullscreenchange', syncPresentingState)
  if (layoutObserver) {
    layoutObserver.disconnect()
    layoutObserver = null
  }
  unmounted = true
  scopeReqSeq += 1
  if (clockTimer) clearInterval(clockTimer)
  if (retryRefreshTimer) clearTimeout(retryRefreshTimer)
  if (offSync) offSync()
})
</script>

<template>
  <div class="ops-screen-root">
    <div class="screen-viewport">
      <div class="screen" :class="{ 'is-report': mode === 'report' }">
        <header class="hd-bar">
          <div class="hd-left">
            <div class="scope-switcher">
              <select
                class="select scope-select"
                :value="scopeType"
                aria-label="数据范围选择"
                @change="handleScopeSelectChange(($event.target as HTMLSelectElement).value as ScopeType)"
              >
                <option value="all">全部项目</option>
                <option value="active">进行中项目</option>
                <option value="meeting">指定会议</option>
                <option value="custom">自定义日期</option>
              </select>

              <select
                v-if="scopeType === 'meeting'"
                class="select scope-meeting-select"
                :value="selectedMeetingId || ''"
                aria-label="选择会议"
                @change="handleMeetingDropdownChange"
              >
                <option v-for="m in meetings" :key="m.id" :value="m.id">
                  {{ m.title || `${meetingKindLabel(m.kind)} ${m.start_date}` }} ({{ meetingStatusLabel(m.status) }})
                </option>
              </select>

              <div v-else-if="scopeType === 'custom'" class="custom-dates">
                <ConfirmedDateTime v-model="customStart" :max="customEnd" type="date" class="input date-mini" />
                <span class="t-3">~</span>
                <ConfirmedDateTime v-model="customEnd" :min="customStart" type="date" class="input date-mini" />
              </div>

              <span
                v-if="scopeType === 'meeting' && selectedMeeting"
                class="tag"
                :class="meetingStatusTagClass(selectedMeeting.status)"
              >
                {{ meetingStatusLabel(selectedMeeting.status) }}
              </span>
            </div>
          </div>

          <!-- 模式切换 -->
          <div class="mode" role="group" aria-label="大屏显示模式">
            <button
              type="button"
              class="mode-btn"
              :class="{ on: mode === 'overview' }"
              :aria-pressed="mode === 'overview'"
              @click="switchMode('overview')"
            >
              总览模式
            </button>
            <button
              type="button"
              class="mode-btn"
              :class="{ on: mode === 'report' }"
              :aria-pressed="mode === 'report'"
              @click="switchMode('report')"
            >
              汇报模式
            </button>
          </div>

          <div class="hd-right">
            <template v-if="mode === 'report' && canShareMeetingReport && !currentProject">
              <RouterLink class="btn btn-sm" :to="meetingReportRelativePath">打开会议汇报</RouterLink>
              <button type="button" class="btn btn-sm" @click="copyMeetingReportLink">复制汇报链接</button>
            </template>
            <AiSummaryTrigger
              v-if="!isPresentingScreen"
              scene="screen"
              button-label="AI 态势分析"
              modal-title="AI 态势分析"
              :meeting-id="activeMeetingId || null"
              :project-id="mode === 'report' ? activeProjectId : null"
              :filters="screenDraftFilters"
              :context-ready="scopeType !== 'meeting' || Boolean(activeMeetingId && activeMeetingId === selectedMeetingId)"
              disabled-reason="请选择会议并等候议程加载完成。"
              screen-scale
            />
            <span class="rng t-num">{{ clockText }}</span>
            <button
              type="button"
              class="btn btn-sm"
              :disabled="loading"
              @click="reloadCurrentScope(false)"
            >
              刷新
            </button>
          </div>
        </header>

        <div
          v-if="activeStaleRefreshError && !loading && !activeBlockingError"
          class="ov-stale-banner"
          role="status"
        >
          <div class="ov-stale-banner-main">
            <span class="ov-stale-dot" aria-hidden="true" />
            <span class="ov-stale-text">
              <b>数据刷新失败，当前显示上次成功结果</b>
              <span class="ov-stale-reason">（{{ activeStaleRefreshError }}）</span>
            </span>
          </div>
          <button
            type="button"
            class="btn btn-sm btn-primary"
            :disabled="loading"
            @click="reloadCurrentScope(false)"
          >
            重试
          </button>
        </div>

        <div v-if="mode === 'overview'" ref="screenHeading" class="screen-hd">
          <div class="screen-hd-main">
            <span class="overview-mark" aria-hidden="true"><i></i><i></i><i></i></span>
            <h1>OPS 总览</h1>
            <span class="overview-scope">{{ scopeBadgeText }}</span>
          </div>
          <div v-if="drillMeta && !loading && !activeBlockingError" class="screen-hd-extra">
            <span class="ov-drill-indicator">当前筛选：{{ drillMeta.title }}</span>
            <button type="button" class="btn btn-sm" @click="clearDrill">清除筛选</button>
          </div>
        </div>

        <div v-if="loading" class="ov-loading-wrap">
          <div v-if="mode === 'overview'" class="ov-kpi-strip" aria-hidden="true">
            <div v-for="n in 6" :key="n" class="ov-panel ov-kpi-skeleton">
              <div class="skeleton" style="width: 45%" />
              <div class="skeleton" style="width: 65%" />
            </div>
          </div>
          <div class="screen-bd ov-grid">
            <div class="scol scol-l">
              <div class="dpanel" style="flex: 1">
                <div class="skeleton" style="width: 50%" />
                <div class="skeleton" style="width: 80%" />
                <div class="skeleton" style="width: 65%" />
              </div>
            </div>
            <div class="scol scol-c">
              <div class="dpanel" style="flex: 1">
                <div class="skeleton" style="width: 40%" />
                <div class="skeleton" style="width: 90%" />
                <div class="skeleton" style="width: 75%" />
              </div>
            </div>
            <div class="scol scol-r">
              <div class="dpanel" style="flex: 1">
                <div class="skeleton" style="width: 55%" />
                <div class="skeleton" style="width: 85%" />
                <div class="skeleton" style="width: 70%" />
              </div>
            </div>
          </div>
        </div>

        <div v-else-if="activeBlockingError" class="ov-error-wrap" role="alert">
          <div class="ov-error-card">
            <span class="ov-error-dot" aria-hidden="true" />
            <h2 class="ov-error-title">大屏数据加载失败</h2>
            <p class="ov-error-desc">
              {{ activeBlockingError }}
            </p>
            <p class="ov-error-hint">
              为避免漏算事件整改或健康度统计导致数据失真，当前未展示残缺估算数据。
            </p>
            <div class="ov-error-actions">
              <button
                type="button"
                class="btn btn-primary"
                :disabled="loading"
                @click="reloadCurrentScope(false)"
              >
                重试
              </button>
            </div>
          </div>
        </div>

        <!-- ==================== 模式一：总览模式 ==================== -->
        <div v-else-if="mode === 'overview'" class="ov-main">
          <!-- 顶部核心指标带：项目总数、正常项目、风险项目、待办总数、逾期、阻塞 -->
          <section class="ov-kpi-strip" aria-label="核心运行指标">
            <button
              type="button"
              class="ov-kpi-card"
              :class="{ active: drillType === 'projects' }"
              :aria-pressed="drillType === 'projects'"
              @click="toggleDrill('projects')"
            >
              <span class="ov-kpi-lbl">项目总数</span>
              <span class="ov-kpi-val">{{ overviewKpi.projects }}</span>
              <small class="ov-kpi-sub">{{ scopeBadgeText }}</small>
            </button>

            <button
              type="button"
              class="ov-kpi-card"
              :class="{ active: drillType === 'health_normal' }"
              :aria-pressed="drillType === 'health_normal'"
              @click="toggleDrill('health_normal')"
            >
              <span class="ov-kpi-lbl">正常项目</span>
              <span class="ov-kpi-val is-green">{{ overviewKpi.normalProjects }}</span>
              <small class="ov-kpi-sub">健康占比 {{ healthDist.normalPct }}%</small>
            </button>

            <button
              type="button"
              class="ov-kpi-card"
              :class="{ active: drillType === 'health_abnormal' }"
              :aria-pressed="drillType === 'health_abnormal'"
              @click="toggleDrill('health_abnormal')"
            >
              <span class="ov-kpi-lbl">风险项目</span>
              <span
                class="ov-kpi-val"
                :class="{
                  'is-red': healthDist.severe > 0,
                  'is-orange': healthDist.severe === 0 && overviewKpi.riskProjects > 0
                }"
              >
                {{ overviewKpi.riskProjects }}
              </span>
              <small class="ov-kpi-sub">
                关注 {{ healthDist.attention }} · 风险 {{ healthDist.risk }} · 严重 {{ healthDist.severe }}
              </small>
            </button>

            <button
              type="button"
              class="ov-kpi-card"
              :class="{ active: drillType === 'work_all' }"
              :aria-pressed="drillType === 'work_all'"
              @click="toggleDrill('work_all')"
            >
              <span class="ov-kpi-lbl">待办总数</span>
              <span class="ov-kpi-val">
                {{ overviewKpi.open }}<span class="ov-kpi-slash"> / {{ overviewKpi.total }}</span>
              </span>
              <small class="ov-kpi-sub">
                未完成 / 总计{{ overviewKpi.rate !== null ? ` · 完成率 ${overviewKpi.rate}%` : '' }}
              </small>
            </button>

            <button
              type="button"
              class="ov-kpi-card"
              :class="{ active: drillType === 'overdue' }"
              :aria-pressed="drillType === 'overdue'"
              @click="toggleDrill('overdue')"
            >
              <span class="ov-kpi-lbl">逾期</span>
              <span class="ov-kpi-val" :class="{ 'is-red': overviewKpi.overdue > 0 }">
                {{ overviewKpi.overdue }}
              </span>
              <small class="ov-kpi-sub">
                {{ overviewKpi.overdue > 0 ? '需优先跟进闭环' : '当前无逾期事项' }}
              </small>
            </button>

            <button
              type="button"
              class="ov-kpi-card"
              :class="{ active: drillType === 'blocked' }"
              :aria-pressed="drillType === 'blocked'"
              @click="toggleDrill('blocked')"
            >
              <span class="ov-kpi-lbl">阻塞</span>
              <span class="ov-kpi-val" :class="{ 'is-amber': overviewKpi.blocked > 0 }">
                {{ overviewKpi.blocked }}
              </span>
              <small class="ov-kpi-sub">
                {{ overviewKpi.blocked > 0 ? '待协调资源解除' : '当前无阻塞事项' }}
              </small>
            </button>
          </section>

          <!-- 主体三栏信息布局 -->
          <div class="screen-bd ov-grid">
            <!-- 左栏：项目健康分布 + 项目完成排行 + 事件整改概览 -->
            <div class="scol scol-l">
              <!-- 1. 项目健康分布 -->
              <section class="ov-panel ov-panel-static">
                <div class="ov-head">
                  <h2 class="ov-title">项目健康分布</h2>
                  <span class="ov-badge">{{ healthDist.total }} 个项目</span>
                </div>

                <div
                  class="health-prop-bar"
                  role="img"
                  :aria-label="`正常 ${healthDist.normal}，关注 ${healthDist.attention}，风险 ${healthDist.risk}，严重 ${healthDist.severe}`"
                >
                  <template v-if="healthDist.total > 0">
                    <i
                      v-if="healthDist.normal > 0"
                      class="seg-normal"
                      :style="{ flexGrow: healthDist.normal }"
                    />
                    <i
                      v-if="healthDist.attention > 0"
                      class="seg-attention"
                      :style="{ flexGrow: healthDist.attention }"
                    />
                    <i
                      v-if="healthDist.risk > 0"
                      class="seg-risk"
                      :style="{ flexGrow: healthDist.risk }"
                    />
                    <i
                      v-if="healthDist.severe > 0"
                      class="seg-severe"
                      :style="{ flexGrow: healthDist.severe }"
                    />
                  </template>
                </div>

                <div class="health-list" role="group" aria-label="按健康度筛选项目">
                  <button
                    type="button"
                    class="health-row"
                    :class="{ active: drillType === 'health_normal' }"
                    :aria-pressed="drillType === 'health_normal'"
                    @click="toggleDrill('health_normal')"
                  >
                    <span class="health-dot is-normal" />
                    <span class="health-name">正常</span>
                    <span class="u-bar"><i class="is-green" :style="{ width: `${healthDist.normalPct}%` }" /></span>
                    <span class="u-qty">
                      <b>{{ healthDist.normal }}</b>
                      <small>{{ healthDist.normalPct }}%</small>
                    </span>
                  </button>

                  <button
                    type="button"
                    class="health-row"
                    :class="{ active: drillType === 'health_attention' }"
                    :aria-pressed="drillType === 'health_attention'"
                    @click="toggleDrill('health_attention')"
                  >
                    <span class="health-dot is-attention" />
                    <span class="health-name">关注</span>
                    <span class="u-bar"><i class="is-amber" :style="{ width: `${healthDist.attentionPct}%` }" /></span>
                    <span class="u-qty">
                      <b>{{ healthDist.attention }}</b>
                      <small>{{ healthDist.attentionPct }}%</small>
                    </span>
                  </button>

                  <button
                    type="button"
                    class="health-row"
                    :class="{ active: drillType === 'health_risk' }"
                    :aria-pressed="drillType === 'health_risk'"
                    @click="toggleDrill('health_risk')"
                  >
                    <span class="health-dot is-risk" />
                    <span class="health-name">风险</span>
                    <span class="u-bar"><i class="is-orange" :style="{ width: `${healthDist.riskPct}%` }" /></span>
                    <span class="u-qty">
                      <b>{{ healthDist.risk }}</b>
                      <small>{{ healthDist.riskPct }}%</small>
                    </span>
                  </button>

                  <button
                    type="button"
                    class="health-row"
                    :class="{ active: drillType === 'health_severe' }"
                    :aria-pressed="drillType === 'health_severe'"
                    @click="toggleDrill('health_severe')"
                  >
                    <span class="health-dot is-severe" />
                    <span class="health-name">严重</span>
                    <span class="u-bar"><i class="is-red" :style="{ width: `${healthDist.severePct}%` }" /></span>
                    <span class="u-qty">
                      <b>{{ healthDist.severe }}</b>
                      <small>{{ healthDist.severePct }}%</small>
                    </span>
                  </button>
                </div>
              </section>

              <!-- 2. 项目完成排行 -->
              <section
                class="ov-panel ov-panel-grow"
                :class="{ 'is-empty': completionRanking.length === 0 }"
              >
                <div class="ov-head">
                  <h2 class="ov-title">项目完成排行</h2>
                  <span class="ov-note">完成进度</span>
                </div>

                <div v-if="completionRanking.length > 0" class="u-scroll u-list">
                  <button
                    v-for="(p, idx) in completionRanking"
                    :key="p.id"
                    type="button"
                    class="u-row u-row-bar"
                    @click="enterProjectReport(p.id)"
                  >
                    <span class="u-num" :class="{ 'is-top': idx < 3 }">
                      {{ String(idx + 1).padStart(2, '0') }}
                    </span>
                    <span class="u-who" :title="p.name">{{ p.name }}</span>
                    <template v-if="p.workTotal > 0">
                      <span class="u-bar">
                        <i
                          :class="{
                            'is-red': p.health === 'severe',
                            'is-orange': p.health === 'risk',
                            'is-green': p.workRate === 100
                          }"
                          :style="{ width: `${p.workRate ?? 0}%` }"
                        />
                      </span>
                      <span class="u-qty" :title="`已完成 ${p.workDone} / 总计 ${p.workTotal}`">
                        <b>{{ p.workRate ?? 0 }}</b>
                        <small>%</small>
                      </span>
                    </template>
                    <template v-else-if="p.group_kind === 'events'">
                      <span class="u-pill is-info">
                        <b>{{ p.event_count }}</b>
                        <small>起事件</small>
                      </span>
                    </template>
                    <template v-else>
                      <span class="u-bar"><i style="width: 0%" /></span>
                      <span class="u-qty"><small>无事项</small></span>
                    </template>
                  </button>
                </div>
                <div v-else class="ov-empty-line">当前范围暂无项目</div>
              </section>

              <!-- 3. 事件整改概览（仅展示整改进度，采集即视为已恢复） -->
              <section
                class="ov-panel ov-panel-static"
                :class="{
                  'is-empty': remediationSummary.total === 0 && eventOverview.eventCount === 0
                }"
              >
                <div class="ov-head">
                  <h2 class="ov-title">事件整改概览</h2>
                  <button
                    v-if="remediationSummary.total > 0"
                    type="button"
                    class="ov-link-btn"
                    :class="{ active: drillType === 'remediation_all' }"
                    @click="toggleDrill('remediation_all')"
                  >
                    {{ remediationSummary.done }}/{{ remediationSummary.total }} 已完成 ›
                  </button>
                  <span v-else-if="eventOverview.eventCount === null" class="ov-note">缺少事件明细</span>
                  <span v-else class="ov-note">
                    {{ eventOverview.eventCount > 0 ? `累计 ${eventOverview.eventCount} 起事件` : '暂无记录' }}
                  </span>
                </div>

                <div
                  v-if="remediationSummary.total === 0 && eventOverview.eventCount === 0"
                  class="ov-empty-line"
                >
                  当前范围暂无事件整改事项
                </div>
                <div v-else class="rem-box">
                  <button
                    type="button"
                    class="rem-row"
                    :class="{ active: drillType === 'remediation_short' }"
                    :aria-pressed="drillType === 'remediation_short'"
                    @click="toggleDrill('remediation_short')"
                  >
                    <span class="rem-lbl">短期整改</span>
                    <span class="u-bar">
                      <i
                        :class="{ 'is-green': remediationSummary.shortRate === 100 }"
                        :style="{ width: `${remediationSummary.shortRate ?? 0}%` }"
                      />
                    </span>
                    <span class="u-qty">
                      <b>{{ remediationSummary.shortDone }}/{{ remediationSummary.shortTotal }}</b>
                      <small>{{
                        remediationSummary.shortRate !== null
                          ? `${remediationSummary.shortRate}%`
                          : '—'
                      }}</small>
                    </span>
                  </button>

                  <button
                    type="button"
                    class="rem-row"
                    :class="{ active: drillType === 'remediation_long' }"
                    :aria-pressed="drillType === 'remediation_long'"
                    @click="toggleDrill('remediation_long')"
                  >
                    <span class="rem-lbl">长期整改</span>
                    <span class="u-bar">
                      <i
                        :class="{ 'is-green': remediationSummary.longRate === 100 }"
                        :style="{ width: `${remediationSummary.longRate ?? 0}%` }"
                      />
                    </span>
                    <span class="u-qty">
                      <b>{{ remediationSummary.longDone }}/{{ remediationSummary.longTotal }}</b>
                      <small>{{
                        remediationSummary.longRate !== null
                          ? `${remediationSummary.longRate}%`
                          : '—'
                      }}</small>
                    </span>
                  </button>

                  <div class="rem-foot">
                    <span>事件项目 <b>{{ eventOverview.projectCount }}</b> 个</span>
                    <span>生产事件 <b>{{ eventOverview.eventCount ?? '—' }}</b> 起</span>
                    <span :class="{ 'is-danger-text': remediationSummary.overdue > 0 }">
                      逾期整改 <b>{{ remediationSummary.overdue }}</b> 项
                    </span>
                  </div>
                </div>
              </section>
            </div>

            <!-- 中栏：下钻明细面板 或 默认三卡（重点风险项目 + 逾期待办清单 + 阻塞事项清单） -->
            <div class="scol scol-c">
              <section v-if="drillMeta" class="ov-panel ov-panel-drill">
                <div ref="drillHeading" class="ov-drill-head">
                  <div class="ov-drill-title-group">
                    <h2 class="ov-title">{{ drillMeta.title }}</h2>
                    <span class="ov-badge">
                      {{
                        drillMeta.kind === 'projects'
                          ? `${drillMeta.projectRows.length} 个`
                          : `${drillMeta.workRows.length} 项`
                      }}
                    </span>
                  </div>

                  <div class="ov-drill-actions">
                    <div
                      v-if="drillType === 'work_all'"
                      class="ov-seg-pills"
                      role="group"
                      aria-label="事项状态切换"
                    >
                      <button
                        type="button"
                        class="ov-seg-btn"
                        :class="{ on: drillWorkTab === 'open' }"
                        @click="drillWorkTab = 'open'"
                      >
                        未完成 ({{ overviewKpi.open }})
                      </button>
                      <button
                        type="button"
                        class="ov-seg-btn"
                        :class="{ on: drillWorkTab === 'all' }"
                        @click="drillWorkTab = 'all'"
                      >
                        全部 ({{ overviewKpi.total }})
                      </button>
                      <button
                        type="button"
                        class="ov-seg-btn"
                        :class="{ on: drillWorkTab === 'done' }"
                        @click="drillWorkTab = 'done'"
                      >
                        已完成 ({{ overviewKpi.done }})
                      </button>
                    </div>

                    <button type="button" class="btn btn-sm" @click="clearDrill">
                      ← 返回概览
                    </button>
                  </div>
                </div>

                <div class="u-scroll ov-drill-body">
                  <table v-if="drillMeta.kind === 'projects'" class="ov-table">
                    <thead>
                      <tr>
                        <th class="col-p-name">项目名称</th>
                        <th class="col-p-health">健康度</th>
                        <th class="col-p-reason">原因摘要</th>
                        <th class="col-p-owner">汇报人</th>
                        <th class="col-p-rate">进度</th>
                        <th class="col-p-nums">未完 / 逾 / 阻</th>
                        <th class="col-p-ops">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      <template v-for="p in drillProjectPager.items.value" :key="p.id">
                        <tr
                          class="click-tr"
                          :class="{ 'is-row-expanded': expandedScreenProjectIds.has(p.id) }"
                          @click="toggleScreenProjectExpand(p.id)"
                        >
                          <td class="cell-wrap">
                            <div class="drill-proj-name">
                              <span class="ov-caret">{{ expandedScreenProjectIds.has(p.id) ? '▾' : '▸' }}</span>
                              <span class="ov-cell-strong">{{ p.name }}</span>
                              <span v-if="p.group_kind === 'events'" class="u-kind-tag is-short-fix">
                                事件项目
                              </span>
                            </div>
                          </td>
                          <td class="cell-nowrap">
                            <span class="u-health-tag" :class="healthClass(p.health)">
                              {{ healthLabel(p.health) }}
                            </span>
                          </td>
                          <td class="cell-wrap ov-cell-sub">
                            {{ p.health_reasons.join(' · ') }}
                          </td>
                          <td class="cell-nowrap" data-label="汇报人">{{ store.personName(p.reporter) }}</td>
                          <td class="cell-nowrap" data-label="进度">
                            <span v-if="p.workTotal === 0 && p.group_kind === 'events'" class="ov-cell-sub">
                              {{ p.event_count }} 起事件
                            </span>
                            <ProgressBar v-else :rate="p.workRate" width="3.8em" />
                          </td>
                          <td class="cell-nowrap ov-num" data-label="未完 / 逾 / 阻">
                            <span>{{ p.workOpen }}</span>
                            <span class="ov-sep">/</span>
                            <span :class="{ 'is-danger-text': p.workOverdue > 0 }">{{ p.workOverdue }}</span>
                            <span class="ov-sep">/</span>
                            <span :class="{ 'is-warn-text': p.workBlocked > 0 }">{{ p.workBlocked }}</span>
                          </td>
                          <td class="cell-nowrap" @click.stop>
                            <div class="ov-table-links">
                              <button
                                type="button"
                                class="ov-row-link"
                                @click="toggleScreenProjectExpand(p.id)"
                              >
                                {{ expandedScreenProjectIds.has(p.id) ? '收起' : '待办' }}
                              </button>
                              <button
                                type="button"
                                class="ov-row-link"
                                @click="enterProjectReport(p.id)"
                              >
                                汇报
                              </button>
                            </div>
                          </td>
                        </tr>
                        <tr v-if="expandedScreenProjectIds.has(p.id)" class="ov-inline-expand-tr">
                          <td colspan="7" class="ov-inline-expand-td">
                            <div v-if="projectWorkItemsInScreen(p.id).length === 0" class="ov-cell-sub">
                              该项目当前筛选范围内暂无待办事项
                            </div>
                            <div v-else class="ov-inline-task-list">
                              <div
                                v-for="tw in projectWorkItemsInScreen(p.id).slice(0, 12)"
                                :key="workItemKey(tw)"
                                class="ov-inline-task-row"
                              >
                                <span class="tag" :class="todoStatusMeta(tw).cls">{{ todoStatusMeta(tw).label }}</span>
                                <span class="ov-inline-task-title">{{ tw.title }}</span>
                                <span v-if="tw.block_reason && !isWorkItemDone(tw)" class="is-warn-text">阻塞：{{ tw.block_reason }}</span>
                                <span class="ov-cell-sub">{{ workItemAssigneeName(tw) }}</span>
                                <span class="ov-num" :class="{ 'is-danger-text': isWorkItemOverdue(tw) }">
                                  {{ shortDate(workItemDueDate(tw)) }}
                                </span>
                              </div>
                            </div>
                          </td>
                        </tr>
                      </template>
                      <tr v-if="drillMeta.projectRows.length === 0">
                        <td colspan="7" class="ov-table-empty">当前筛选下暂无项目</td>
                      </tr>
                    </tbody>
                  </table>

                  <table v-else class="ov-table">
                    <thead>
                      <tr>
                        <th class="col-w-title">事项名称</th>
                        <th class="col-w-kind">类型</th>
                        <th class="col-w-proj">所属项目</th>
                        <th class="col-w-who">跟进人</th>
                        <th class="col-w-due">截止日期</th>
                        <th class="col-w-st">状态 / Jira</th>
                      </tr>
                    </thead>
                    <tbody>
                      <template v-for="w in drillWorkPager.items.value" :key="workItemKey(w)">
                        <tr
                          class="click-tr"
                          :class="{ 'is-row-expanded': expandedScreenWorkKeys.has(workItemKey(w)) }"
                          @click="handleWorkItemActivate(w)"
                        >
                          <td class="cell-wrap">
                            <div class="ov-cell-strong">
                              <span class="ov-caret">{{ expandedScreenWorkKeys.has(workItemKey(w)) ? '▾' : '▸' }}</span>
                              {{ w.title }}
                            </div>
                            <div v-if="w.block_reason && !isWorkItemDone(w)" class="ov-cell-block">
                              阻塞：{{ w.block_reason }}
                            </div>
                          </td>
                          <td class="cell-nowrap">
                            <span class="u-kind-tag" :class="workItemKindClass(w.item_kind)">
                              {{ workItemKindLabel(w.item_kind) }}
                            </span>
                          </td>
                          <td class="cell-wrap ov-cell-sub" data-label="所属项目">{{ workItemProjectName(w) }}</td>
                          <td class="cell-nowrap" data-label="跟进人">{{ workItemAssigneeName(w) }}</td>
                          <td
                            class="cell-nowrap ov-num"
                            data-label="截止日期"
                            :class="{ 'is-danger-text': isWorkItemOverdue(w) }"
                          >
                            {{ shortDate(workItemDueDate(w)) }}
                          </td>
                          <td class="cell-wrap">
                            <div class="ov-st-cell">
                              <span class="tag" :class="todoStatusMeta(w).cls">
                                {{ todoStatusMeta(w).label }}
                              </span>
                              <JiraStatus v-if="w.jira_key || (w.sync_state && w.sync_state !== 'unlinked')" :item="w" />
                            </div>
                          </td>
                        </tr>
                        <tr v-if="expandedScreenWorkKeys.has(workItemKey(w))" class="ov-inline-expand-tr">
                          <td colspan="6" class="ov-inline-expand-td">
                            <div class="ov-work-expand-grid">
                              <span><b>所属项目：</b>{{ workItemProjectName(w) }}</span>
                              <span><b>跟进人：</b>{{ workItemAssigneeName(w) }}</span>
                              <span><b>计划起止：</b>{{ shortDate(w.start_date) }} ~ {{ shortDate(workItemDueDate(w)) }}</span>
                              <span v-if="w.event_title">
                                <b>归属事件：</b>{{ w.event_title }}
                              </span>
                              <span v-if="w.block_reason && !isWorkItemDone(w)" class="is-warn-text">
                                <b>阻塞原因：</b>{{ w.block_reason }}
                              </span>
                              <span v-if="w.description"><b>说明：</b>{{ w.description }}</span>
                            </div>
                          </td>
                        </tr>
                      </template>
                      <tr v-if="drillMeta.workRows.length === 0">
                        <td colspan="6" class="ov-table-empty">当前筛选下暂无事项</td>
                      </tr>
                    </tbody>
                  </table>
                </div>

                <div
                  v-if="
                    (drillMeta.kind === 'projects' && drillProjectPager.totalPages.value > 1) ||
                    (drillMeta.kind === 'work_items' && drillWorkPager.totalPages.value > 1)
                  "
                  class="screen-pager"
                >
                  <CompactPagination
                    v-if="drillMeta.kind === 'projects'"
                    v-model:page="drillProjectPager.page.value"
                    :page-size="drillProjectPager.pageSize.value"
                    :total="drillProjectPager.total.value"
                    compact
                    hide-single-page
                    unit="个项目"
                  />
                  <CompactPagination
                    v-else
                    v-model:page="drillWorkPager.page.value"
                    :page-size="drillWorkPager.pageSize.value"
                    :total="drillWorkPager.total.value"
                    compact
                    hide-single-page
                    unit="项"
                  />
                </div>
              </section>

              <template v-else>
                <!-- 1. 重点风险项目（点击进入项目详情带 from=/screen...） -->
                <section
                  class="ov-panel ov-panel-grow"
                  :class="{ 'is-empty': focusRiskProjects.length === 0 }"
                >
                  <div class="ov-head">
                    <h2 class="ov-title is-risk">重点风险项目</h2>
                    <div class="ov-head-right">
                      <button
                        v-if="healthDist.attention > 0"
                        type="button"
                        class="ov-link-btn"
                        @click="toggleDrill('health_attention')"
                      >
                        关注 {{ healthDist.attention }} 个 ›
                      </button>
                      <span
                        class="ov-badge"
                        :class="{ 'is-danger': focusRiskProjects.length > 0 }"
                      >
                        {{ focusRiskProjects.length }} 个
                      </span>
                    </div>
                  </div>

                  <div v-if="focusRiskProjects.length > 0" class="u-scroll u-list">
                    <div
                      v-for="(p, idx) in focusRiskProjects"
                      :key="p.id"
                      class="ov-accordion-item"
                    >
                      <button
                        type="button"
                        class="u-row u-row-btn"
                        :aria-expanded="expandedScreenProjectIds.has(p.id)"
                        @click="toggleScreenProjectExpand(p.id)"
                      >
                        <span class="u-num" :class="{ 'is-top': idx < 3 }">
                          {{ String(idx + 1).padStart(2, '0') }}
                        </span>
                        <span class="u-health-tag" :class="healthClass(p.health)">
                          {{ healthLabel(p.health) }}
                        </span>
                        <span class="u-txt">
                          <strong :title="p.name">{{ p.name }}</strong>
                          <small :title="`${p.health_reasons.join(' · ')} · 汇报人 ${store.personName(p.reporter)}`">
                            {{ p.health_reasons.join(' · ') }} · 汇报人 {{ store.personName(p.reporter) }}
                          </small>
                        </span>
                        <span
                          class="u-pill"
                          :class="
                            p.health === 'severe' || p.workOverdue > 0 ? 'is-danger' : 'is-warn'
                          "
                        >
                          <template v-if="p.workOverdue > 0">
                            <b>{{ p.workOverdue }}</b>
                            <small>逾期</small>
                          </template>
                          <template v-else-if="p.workBlocked > 0">
                            <b>{{ p.workBlocked }}</b>
                            <small>阻塞</small>
                          </template>
                          <template v-else>
                            <small>{{ expandedScreenProjectIds.has(p.id) ? '收起' : '展开' }}</small>
                          </template>
                        </span>
                      </button>
                      <div v-if="expandedScreenProjectIds.has(p.id)" class="ov-row-inline-drawer">
                        <div class="ov-drawer-top">
                          <span class="ov-cell-sub">在制 {{ p.workOpen }} · 逾期 {{ p.workOverdue }} · 阻塞 {{ p.workBlocked }}</span>
                          <button type="button" class="ov-row-link" @click="enterProjectReport(p.id)">
                            切至大屏汇报 ›
                          </button>
                        </div>
                        <div v-if="projectWorkItemsInScreen(p.id).length === 0" class="ov-cell-sub">暂无待办明细</div>
                        <div v-else class="ov-inline-task-list">
                          <div
                            v-for="tw in projectWorkItemsInScreen(p.id).filter(x => !isWorkItemDone(x)).slice(0, 6)"
                            :key="workItemKey(tw)"
                            class="ov-inline-task-row"
                          >
                            <span class="tag" :class="todoStatusMeta(tw).cls">{{ todoStatusMeta(tw).label }}</span>
                            <span class="ov-inline-task-title">{{ tw.title }}</span>
                            <span class="ov-cell-sub">{{ workItemAssigneeName(tw) }}</span>
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>
                  <div v-else class="ov-empty-line">当前无重点风险或严重异常项目</div>
                </section>

                <!-- 2. 逾期待办清单 -->
                <section
                  class="ov-panel ov-panel-grow"
                  :class="{ 'is-empty': overdueWorkItems.length === 0 }"
                >
                  <div class="ov-head">
                    <h2 class="ov-title is-danger">逾期待办清单</h2>
                    <span
                      class="ov-badge"
                      :class="{ 'is-danger': overdueWorkItems.length > 0 }"
                    >
                      {{ overdueWorkItems.length }} 项
                    </span>
                  </div>

                  <div v-if="overdueWorkItems.length > 0" class="u-scroll u-list">
                    <div
                      v-for="(w, idx) in overdueWorkItems"
                      :key="workItemKey(w)"
                      class="ov-accordion-item"
                    >
                      <button
                        type="button"
                        class="u-row u-row-btn"
                        :aria-expanded="expandedScreenWorkKeys.has(workItemKey(w))"
                        @click="handleWorkItemActivate(w, $event)"
                      >
                        <span class="u-num" :class="{ 'is-top': idx < 3 }">
                          {{ String(idx + 1).padStart(2, '0') }}
                        </span>
                        <span class="u-txt">
                          <strong :title="w.title">
                            <span
                              v-if="w.item_kind !== 'todo'"
                              class="u-kind-tag"
                              :class="workItemKindClass(w.item_kind)"
                            >
                              {{ workItemKindLabel(w.item_kind) }}
                            </span>
                            {{ w.title }}
                          </strong>
                          <small :title="`${workItemProjectName(w)} · ${workItemAssigneeName(w)}`">
                            {{ workItemProjectName(w) }} · {{ workItemAssigneeName(w) }} · 截止
                            {{ shortMd(workItemDueDate(w)) }}
                          </small>
                        </span>
                        <span class="u-pill is-danger">
                          <b>{{ daysBetween(workItemDueDate(w), todayStr()) }}</b>
                          <small>天逾期</small>
                        </span>
                      </button>
                      <div v-if="expandedScreenWorkKeys.has(workItemKey(w))" class="ov-row-inline-drawer">
                        <div class="ov-work-expand-grid">
                          <span><b>状态：</b>{{ todoStatusMeta(w).label }}</span>
                          <span><b>跟进人：</b>{{ workItemAssigneeName(w) }}</span>
                          <span><b>截止：</b>{{ shortDate(workItemDueDate(w)) }}</span>
                          <span v-if="w.block_reason" class="is-warn-text"><b>阻塞：</b>{{ w.block_reason }}</span>
                          <span v-if="w.jira_key"><b>Jira：</b>{{ w.jira_key }}</span>
                          <span v-if="w.description"><b>说明：</b>{{ w.description }}</span>
                        </div>
                      </div>
                    </div>
                  </div>
                  <div v-else class="ov-empty-line">当前无逾期待办事项</div>
                </section>

                <!-- 3. 阻塞事项清单 -->
                <section
                  class="ov-panel ov-panel-grow"
                  :class="{ 'is-empty': blockedWorkItems.length === 0 }"
                >
                  <div class="ov-head">
                    <h2 class="ov-title is-warn">阻塞事项清单</h2>
                    <span
                      class="ov-badge"
                      :class="{ 'is-warn': blockedWorkItems.length > 0 }"
                    >
                      {{ blockedWorkItems.length }} 项
                    </span>
                  </div>

                  <div v-if="blockedWorkItems.length > 0" class="u-scroll u-list">
                    <div
                      v-for="(w, idx) in blockedWorkItems"
                      :key="workItemKey(w)"
                      class="ov-accordion-item"
                    >
                      <button
                        type="button"
                        class="u-row u-row-btn"
                        :aria-expanded="expandedScreenWorkKeys.has(workItemKey(w))"
                        @click="handleWorkItemActivate(w, $event)"
                      >
                        <span class="u-num" :class="{ 'is-top': idx < 3 }">
                          {{ String(idx + 1).padStart(2, '0') }}
                        </span>
                        <span class="u-txt">
                          <strong :title="w.title">
                            <span
                              v-if="w.item_kind !== 'todo'"
                              class="u-kind-tag"
                              :class="workItemKindClass(w.item_kind)"
                            >
                              {{ workItemKindLabel(w.item_kind) }}
                            </span>
                            {{ w.title }}
                          </strong>
                          <small :title="`${workItemProjectName(w)} · ${workItemAssigneeName(w)} · ${w.block_reason}`">
                            {{ workItemProjectName(w) }} · {{ workItemAssigneeName(w) }} · 阻塞：{{
                              w.block_reason
                            }}
                          </small>
                        </span>
                        <span class="u-pill is-warn">
                          <small>阻塞中</small>
                        </span>
                      </button>
                      <div v-if="expandedScreenWorkKeys.has(workItemKey(w))" class="ov-row-inline-drawer">
                        <div class="ov-work-expand-grid">
                          <span><b>项目：</b>{{ workItemProjectName(w) }}</span>
                          <span><b>跟进人：</b>{{ workItemAssigneeName(w) }}</span>
                          <span><b>截止：</b>{{ shortDate(workItemDueDate(w)) }}</span>
                          <span class="is-warn-text"><b>阻塞原因：</b>{{ w.block_reason }}</span>
                          <span v-if="w.jira_key"><b>Jira：</b>{{ w.jira_key }}</span>
                        </div>
                      </div>
                    </div>
                  </div>
                  <div v-else class="ov-empty-line">当前无阻塞事项</div>
                </section>
              </template>
            </div>

            <!-- 右栏：跟进人负载 + 滞留最久 TOP10 + 即将到期事项 -->
            <div class="scol scol-r">
              <!-- 1. 跟进人负载 -->
              <section
                class="ov-panel ov-panel-grow"
                :class="{ 'is-empty': assigneeLoadRanking.length === 0 }"
              >
                <div class="ov-head">
                  <h2 class="ov-title">跟进人负载</h2>
                  <span class="ov-note">在制数量</span>
                </div>

                <div v-if="assigneeLoadRanking.length > 0" class="u-scroll u-list">
                  <button
                    v-for="(item, idx) in assigneeLoadRanking"
                    :key="item.assignee"
                    type="button"
                    class="u-row u-row-bar"
                    :class="{
                      active: drillType === 'assignee' && filterAssignee === item.assignee
                    }"
                    :aria-pressed="drillType === 'assignee' && filterAssignee === item.assignee"
                    @click="toggleAssigneeFilter(item.assignee)"
                  >
                    <span class="u-num" :class="{ 'is-top': idx < 3 }">
                      {{ String(idx + 1).padStart(2, '0') }}
                    </span>
                    <span class="u-who" :title="item.name">
                      <span class="u-who-name">{{ item.name }}</span>
                      <span v-if="item.overdue > 0" class="u-inline-alert">逾{{ item.overdue }}</span>
                    </span>
                    <span class="u-bar">
                      <i
                        :class="{ 'is-red': item.overdue > 0 }"
                        :style="{ width: `${item.pct}%` }"
                      />
                    </span>
                    <span class="u-qty">
                      <b>{{ item.open }}</b>
                      <small>条</small>
                    </span>
                  </button>
                </div>
                <div v-else class="ov-empty-line">暂无在制待办事项</div>
              </section>

              <!-- 2. 滞留最久 TOP10（废除分页器，独立滚动容器） -->
              <section
                class="ov-panel ov-panel-grow"
                :class="{ 'is-empty': oldestTop10List.length === 0 }"
              >
                <div class="ov-head">
                  <h2 class="ov-title">滞留最久 TOP10</h2>
                  <span class="ov-badge">
                    {{ oldestTop10List.length === 10 ? '前 10 项' : `${oldestTop10List.length} 项` }}
                  </span>
                </div>

                <div v-if="oldestTop10List.length > 0" class="u-scroll u-list">
                  <div
                    v-for="(x, idx) in oldestTop10List"
                    :key="workItemKey(x.item)"
                    class="ov-accordion-item"
                  >
                    <button
                      type="button"
                      class="u-row u-row-btn"
                      :aria-expanded="expandedScreenWorkKeys.has(workItemKey(x.item))"
                      @click="handleWorkItemActivate(x.item, $event)"
                    >
                      <span class="u-num" :class="{ 'is-top': idx < 3 }">
                        {{ String(idx + 1).padStart(2, '0') }}
                      </span>
                      <span class="u-txt">
                        <strong :title="x.item.title">
                          <span
                            v-if="x.item.item_kind !== 'todo'"
                            class="u-kind-tag"
                            :class="workItemKindClass(x.item.item_kind)"
                          >
                            {{ workItemKindLabel(x.item.item_kind) }}
                          </span>
                          {{ x.item.title }}
                        </strong>
                        <small :title="`${x.projectName} · ${x.assigneeName}`">
                          {{ x.projectName }} · {{ x.assigneeName }}
                        </small>
                      </span>
                      <span class="u-pill">
                        <b>{{ x.ageDays }}</b>
                        <small>天</small>
                      </span>
                    </button>
                    <div v-if="expandedScreenWorkKeys.has(workItemKey(x.item))" class="ov-row-inline-drawer">
                      <div class="ov-work-expand-grid">
                        <span><b>状态：</b>{{ todoStatusMeta(x.item).label }}</span>
                        <span><b>截止：</b>{{ shortDate(workItemDueDate(x.item)) }}</span>
                        <span v-if="x.item.block_reason" class="is-warn-text"><b>阻塞：</b>{{ x.item.block_reason }}</span>
                        <span v-if="x.item.jira_key"><b>Jira：</b>{{ x.item.jira_key }}</span>
                      </div>
                    </div>
                  </div>
                </div>
                <div v-else class="ov-empty-line">暂无在制待办事项</div>
              </section>

              <!-- 3. 即将到期事项（今天及未来 3 天到期） -->
              <section
                class="ov-panel ov-panel-grow"
                :class="{ 'is-empty': dueSoonWorkItems.length === 0 }"
              >
                <div class="ov-head">
                  <h2 class="ov-title is-warn">即将到期事项</h2>
                  <button
                    v-if="dueSoonWorkItems.length > 0"
                    type="button"
                    class="ov-link-btn"
                    :class="{ active: drillType === 'due_soon' }"
                    @click="toggleDrill('due_soon')"
                  >
                    今起 3 天 · {{ dueSoonWorkItems.length }} 项 ›
                  </button>
                  <span v-else class="ov-badge">0 项</span>
                </div>

                <div v-if="dueSoonWorkItems.length > 0" class="u-scroll u-list">
                  <div
                    v-for="(x, idx) in dueSoonWorkItems"
                    :key="workItemKey(x.item)"
                    class="ov-accordion-item"
                  >
                    <button
                      type="button"
                      class="u-row u-row-btn"
                      :aria-expanded="expandedScreenWorkKeys.has(workItemKey(x.item))"
                      @click="handleWorkItemActivate(x.item, $event)"
                    >
                      <span class="u-num" :class="{ 'is-top': idx < 3 }">
                        {{ String(idx + 1).padStart(2, '0') }}
                      </span>
                      <span class="u-txt">
                        <strong :title="x.item.title">
                          <span
                            v-if="x.item.item_kind !== 'todo'"
                            class="u-kind-tag"
                            :class="workItemKindClass(x.item.item_kind)"
                          >
                            {{ workItemKindLabel(x.item.item_kind) }}
                          </span>
                          {{ x.item.title }}
                        </strong>
                        <small :title="`${x.projectName} · ${x.assigneeName}`">
                          {{ x.projectName }} · {{ x.assigneeName }} · 截止
                          {{ shortMd(workItemDueDate(x.item)) }}
                        </small>
                      </span>
                      <span
                        class="u-pill"
                        :class="x.daysLeft === 0 ? 'is-danger' : 'is-warn'"
                      >
                        <template v-if="x.daysLeft === 0">
                          <b>今天</b>
                          <small>到期</small>
                        </template>
                        <template v-else-if="x.daysLeft === 1">
                          <b>明天</b>
                          <small>到期</small>
                        </template>
                        <template v-else>
                          <b>{{ x.daysLeft }}</b>
                          <small>天后</small>
                        </template>
                      </span>
                    </button>
                    <div v-if="expandedScreenWorkKeys.has(workItemKey(x.item))" class="ov-row-inline-drawer">
                      <div class="ov-work-expand-grid">
                        <span><b>状态：</b>{{ todoStatusMeta(x.item).label }}</span>
                        <span><b>截止：</b>{{ shortDate(workItemDueDate(x.item)) }}</span>
                        <span v-if="x.item.block_reason" class="is-warn-text"><b>阻塞：</b>{{ x.item.block_reason }}</span>
                        <span v-if="x.item.jira_key"><b>Jira：</b>{{ x.item.jira_key }}</span>
                      </div>
                    </div>
                  </div>
                </div>
                <div v-else class="ov-empty-line">今天及未来 3 天无到期事项</div>
              </section>
            </div>
          </div>
        </div>

        <!-- ==================== 模式二：汇报模式 ==================== -->
        <div v-else ref="screenHeading" class="screen-report-wrap">
          <div v-if="!currentProject" class="dpanel report-empty-card">
            <div class="empty">
              <p>暂无可汇报项目</p>
              <button type="button" class="btn" @click="switchMode('overview')">
                返回总览
              </button>
            </div>
          </div>

          <div v-else class="report-flow">
            <!-- 1. 会议投屏重构版头部：聚焦项目标题 + 关键 KPI 指标带，次要链接收入「更多」折叠面板 -->
            <section class="dpanel report-header-card">
              <div class="report-control-bar">
                <div class="report-ctrl-left">
                  <button
                    type="button"
                    class="navbtn"
                    :disabled="scopeProjects.length <= 1"
                    @click="stepProject(-1)"
                  >
                    ‹ 上一项
                  </button>
                  <span class="report-index-text t-num">
                    {{ currentIndex + 1 }} / {{ scopeProjects.length }}
                  </span>
                  <select
                    v-if="scopeProjects.length > 1"
                    class="select quick-proj-select"
                    :value="currentProject.id"
                    aria-label="快速切换汇报项目"
                    @change="jumpToProject(Number(($event.target as HTMLSelectElement).value))"
                  >
                    <option v-for="(sp, i) in scopeProjects" :key="sp.id" :value="sp.id">
                      {{ i + 1 }}. {{ sp.name }}{{ isEventProject(sp) ? ' [事件]' : '' }}
                    </option>
                  </select>
                  <button
                    type="button"
                    class="navbtn"
                    :disabled="scopeProjects.length <= 1"
                    @click="stepProject(1)"
                  >
                    下一项 ›
                  </button>
                </div>

                <div class="report-ctrl-right">
                  <button
                    v-if="canPresentCurrentProject"
                    type="button"
                    class="btn btn-sm"
                    :class="isCurrentProjectPresented ? 'present-btn-active' : 'btn-primary'"
                    :disabled="presentingProject || isCurrentProjectPresented"
                    @click="presentCurrentProject"
                  >
                    {{
                      presentingProject
                        ? '投屏中…'
                        : isCurrentProjectPresented
                          ? '当前已投屏'
                          : '投屏此项目'
                    }}
                  </button>

                  <button
                    type="button"
                    class="btn btn-sm"
                    :class="{ 'btn-primary': reportAnalyticsOpen }"
                    :aria-expanded="reportAnalyticsOpen"
                    @click="reportAnalyticsOpen = !reportAnalyticsOpen"
                  >
                    {{ reportAnalyticsOpen ? '收起待办分析 ▴' : '项目待办分析 ▾' }}
                  </button>

                  <button
                    type="button"
                    class="btn btn-sm"
                    :class="{ 'btn-primary': screenHeaderExtrasOpen }"
                    :aria-expanded="screenHeaderExtrasOpen"
                    @click="screenHeaderExtrasOpen = !screenHeaderExtrasOpen"
                  >
                    {{ screenHeaderExtrasOpen ? '收起更多 ▴' : '更多信息 ▾' }}
                  </button>

                  <span v-if="isMeetingEnded" class="tag tag-default">已结束 · 只读快照</span>
                </div>
              </div>

              <div class="report-identity">
                <div class="screen-hero-main">
                  <div class="screen-hero-left">
                    <div class="report-title-main">
                      <h1 class="report-proj-heading">{{ currentProject.name }}</h1>
                      <span v-if="isCurrentEventProject" class="tag tag-processing">事件维护</span>
                      <span v-else class="tag" :class="projectStatusTagClass(currentProject.status)">
                        {{ projectStatusLabel(currentProject.status) }}
                      </span>
                      <span class="tag tag-default">
                        {{ store.groupName(currentProject.group_id) }}
                      </span>
                      <span
                        v-if="scopeType === 'meeting'"
                        class="tag"
                        :class="currentProject.report.submitted ? 'tag-success' : 'tag-default'"
                      >
                        {{ currentProject.report.submitted ? '汇报已提交' : '待补充汇报' }}
                      </span>
                    </div>
                    <div class="report-meta-strip">
                      <span class="report-meta-item">
                        <span class="meta-k">汇报人</span>
                        <span class="meta-v">{{ store.personName(currentProject.reporter) }}</span>
                      </span>
                      <span class="report-meta-item">
                        <span class="meta-k">周期</span>
                        <span class="meta-v t-num">
                          {{
                            currentProject.start_date || currentProject.end_date
                              ? `${shortDate(currentProject.start_date)} ~ ${shortDate(currentProject.end_date)}`
                              : '未设置'
                          }}
                        </span>
                      </span>
                      <span v-if="scopeType === 'meeting'" class="report-meta-item">
                        <span class="meta-k">预计用时</span>
                        <span class="meta-v t-num">{{ currentProject.minutes }} 分钟</span>
                      </span>
                    </div>
                  </div>

                  <!-- 高对比度投屏核心 KPI 指标带（5米外一眼清晰可读） -->
                  <div class="screen-kpi-pills">
                    <template v-if="isCurrentEventProject && scopeType === 'meeting'">
                      <div class="skpi-card">
                        <span class="skpi-lbl">本场事件</span>
                        <b class="skpi-val t-num">{{ currentEventStats.total }} 起</b>
                      </div>
                      <div class="skpi-card is-primary">
                        <span class="skpi-lbl">当前事件闭环</span>
                        <b class="skpi-val t-num">
                          {{ activeScreenEventMetrics.done }}/{{ activeScreenEventMetrics.total }}
                          <small v-if="activeScreenEventMetrics.rate !== null">
                            ({{ activeScreenEventMetrics.rate }}%)
                          </small>
                        </b>
                      </div>
                      <div class="skpi-card">
                        <span class="skpi-lbl">短期 / 长期</span>
                        <b class="skpi-val t-num">
                          {{ activeScreenEventMetrics.shortDone }}/{{ activeScreenEventMetrics.shortTotal }}
                          <span class="skpi-sep">·</span>
                          {{ activeScreenEventMetrics.longDone }}/{{ activeScreenEventMetrics.longTotal }}
                        </b>
                      </div>
                      <div
                        class="skpi-card"
                        :class="{ 'is-danger': activeScreenEventMetrics.overdue > 0 }"
                      >
                        <span class="skpi-lbl">逾期整改</span>
                        <b class="skpi-val t-num">{{ activeScreenEventMetrics.overdue }} 项</b>
                      </div>
                    </template>
                    <template v-else-if="isCurrentEventProject">
                      <div class="skpi-card">
                        <span class="skpi-lbl">关联事件</span>
                        <b class="skpi-val t-num">{{ currentEventStats.total }} 条</b>
                      </div>
                      <div class="skpi-card">
                        <span class="skpi-lbl">最近事件</span>
                        <b class="skpi-val t-num">{{ formatEventTimeCompact(currentEventStats.latestAt) }}</b>
                      </div>
                    </template>
                    <template v-else>
                      <div class="skpi-card is-primary">
                        <span class="skpi-lbl">完成率</span>
                        <b class="skpi-val t-num">
                          {{ currentProject.stats.rate === null ? '—' : `${currentProject.stats.rate}%` }}
                          <small>({{ currentProject.stats.done }}/{{ currentProject.stats.total }})</small>
                        </b>
                      </div>
                      <div class="skpi-card">
                        <span class="skpi-lbl">未完成</span>
                        <b class="skpi-val t-num">{{ currentProject.stats.open }} 条</b>
                      </div>
                      <div
                        class="skpi-card"
                        :class="{ 'is-danger': currentProject.stats.overdue > 0 }"
                      >
                        <span class="skpi-lbl">逾期</span>
                        <b class="skpi-val t-num">{{ currentProject.stats.overdue }} 条</b>
                      </div>
                      <div
                        class="skpi-card"
                        :class="{ 'is-warn': currentProject.stats.blocked > 0 }"
                      >
                        <span class="skpi-lbl">阻塞</span>
                        <b class="skpi-val t-num">{{ currentProject.stats.blocked }} 条</b>
                      </div>
                    </template>
                  </div>
                </div>

                <!-- 折叠的次要操作与项目背景资料（默认隐藏，避免挤占大屏空间） -->
                <div v-if="screenHeaderExtrasOpen" class="screen-extras-drawer">
                  <div v-if="canShareMeetingReport" class="flex items-center gap-2 flex-wrap">
                    <RouterLink class="btn btn-sm" :to="meetingReportRelativePath">
                      打开会议汇报页
                    </RouterLink>
                    <button type="button" class="btn btn-sm" @click="copyMeetingReportLink">
                      复制汇报链接
                    </button>
                  </div>
                  <div v-if="currentProjectFollowersNames.length > 0" class="report-details-row">
                    <span class="meta-k">全部跟进人</span>
                    <span class="meta-v">{{ currentProjectFollowersNames.join('、') }}</span>
                  </div>
                  <div v-if="currentProject.risk" class="report-details-row">
                    <span class="meta-k">项目长期风险</span>
                    <span class="meta-v report-details-risk">{{ currentProject.risk }}</span>
                  </div>
                  <div
                    v-if="isCurrentEventProject && currentProject.event_system_ids.length > 0"
                    class="report-details-row"
                  >
                    <span class="meta-k">采集系统</span>
                    <span class="sys-chips">
                      <span
                        v-for="sysId in currentProject.event_system_ids"
                        :key="sysId"
                        class="sys-chip"
                      >
                        {{ sysId }}
                      </span>
                    </span>
                  </div>
                </div>

                <div v-if="reportAnalyticsOpen && currentProject" class="mt-3">
                  <ProjectSingleAnalyticsPanel :project="(currentProject as unknown as Project)" compact />
                </div>
              </div>
            </section>

            <!-- 2. 智能汇报摘要区：无内容时自动收成单行提示条，有内容时以高对比度分块呈现 -->
            <section v-if="hasAnyReportNarrative" class="dpanel report-reading-card">
              <div class="report-reading-head">
                <h2 class="report-reading-title">
                  <span class="title-accent" />
                  <span>本期汇报与会议结论</span>
                </h2>
                <button
                  v-if="canEditMeetingReport"
                  type="button"
                  class="btn btn-sm"
                  @click="openEditReportModal"
                >
                  编辑汇报
                </button>
              </div>

              <div class="screen-narrative-grid">
                <div v-if="(currentProject.report.progress || '').trim()" class="sn-card is-progress">
                  <div class="sn-label">本期进展</div>
                  <div class="sn-text">{{ currentProject.report.progress }}</div>
                </div>
                <div v-if="(currentProject.report.plans || '').trim()" class="sn-card is-plans">
                  <div class="sn-label">后续计划</div>
                  <div class="sn-text">{{ currentProject.report.plans }}</div>
                </div>
                <div v-if="(currentProject.report.risk || '').trim()" class="sn-card is-risk">
                  <div class="sn-label">风险与需协调事项</div>
                  <div class="sn-text">{{ currentProject.report.risk }}</div>
                </div>
                <div v-if="(currentProject.report.conclusion || '').trim()" class="sn-card is-conclusion">
                  <div class="sn-label">会议结论与行动要求</div>
                  <div class="sn-text">{{ currentProject.report.conclusion }}</div>
                </div>
              </div>
            </section>
            <div v-else class="dpanel screen-narrative-empty-bar">
              <span class="t-sm t-3">
                {{ scopeType === 'meeting' ? '本期汇报暂未填写进展、风险或结论' : '选择指定会议查看本期进展与结论' }}
              </span>
              <button
                v-if="canEditMeetingReport"
                type="button"
                class="btn btn-sm"
                @click="openEditReportModal"
              >
                + 填写本期汇报
              </button>
            </div>

            <!-- 3. 宽明细工作区（按项目类型单面板标签切换） -->
            <section class="dpanel report-workspace-card">
              <div class="report-tabbar">
                <div
                  class="report-tabs"
                  role="tablist"
                  :aria-label="isCurrentEventProject ? '事件项目明细切换' : '项目明细切换'"
                  @keydown="onReportTabKeydown"
                >
                  <template v-if="isCurrentEventProject">
                    <button
                      id="report-tab-events"
                      :ref="(el) => setReportTabRef('events', el)"
                      type="button"
                      class="report-tab-btn"
                      :class="{ active: activeReportTab === 'events' }"
                      role="tab"
                      :aria-selected="activeReportTab === 'events'"
                      :tabindex="activeReportTab === 'events' ? 0 : -1"
                      aria-controls="report-panel-events"
                      data-report-tab="events"
                      @click="selectReportTab('events')"
                    >
                      <span>关联生产事件</span>
                      <span class="report-tab-count t-num">{{ currentEventStats.total }}</span>
                    </button>
                    <button
                      id="report-tab-carry"
                      :ref="(el) => setReportTabRef('carry', el)"
                      type="button"
                      class="report-tab-btn"
                      :class="{ active: activeReportTab === 'carry' }"
                      role="tab"
                      :aria-selected="activeReportTab === 'carry'"
                      :tabindex="activeReportTab === 'carry' ? 0 : -1"
                      aria-controls="report-panel-carry"
                      data-report-tab="carry"
                      @click="selectReportTab('carry')"
                    >
                      <span>上期遗留</span>
                      <span class="report-tab-count t-num">{{ projectCarryOverItems.length }}</span>
                    </button>
                  </template>

                  <template v-else>
                    <button
                      id="report-tab-todos"
                      :ref="(el) => setReportTabRef('todos', el)"
                      type="button"
                      class="report-tab-btn"
                      :class="{ active: activeReportTab === 'todos' }"
                      role="tab"
                      :aria-selected="activeReportTab === 'todos'"
                      :tabindex="activeReportTab === 'todos' ? 0 : -1"
                      aria-controls="report-panel-todos"
                      data-report-tab="todos"
                      @click="selectReportTab('todos')"
                    >
                      <span>待办清单</span>
                      <span class="report-tab-count t-num">{{ reportVisibleTodos.length }}</span>
                    </button>
                    <button
                      id="report-tab-milestones"
                      :ref="(el) => setReportTabRef('milestones', el)"
                      type="button"
                      class="report-tab-btn"
                      :class="{ active: activeReportTab === 'milestones' }"
                      role="tab"
                      :aria-selected="activeReportTab === 'milestones'"
                      :tabindex="activeReportTab === 'milestones' ? 0 : -1"
                      aria-controls="report-panel-milestones"
                      data-report-tab="milestones"
                      @click="selectReportTab('milestones')"
                    >
                      <span>里程碑</span>
                      <span class="report-tab-count t-num">{{ currentProject.milestones.length }}</span>
                    </button>
                    <button
                      id="report-tab-carry"
                      :ref="(el) => setReportTabRef('carry', el)"
                      type="button"
                      class="report-tab-btn"
                      :class="{ active: activeReportTab === 'carry' }"
                      role="tab"
                      :aria-selected="activeReportTab === 'carry'"
                      :tabindex="activeReportTab === 'carry' ? 0 : -1"
                      aria-controls="report-panel-carry"
                      data-report-tab="carry"
                      @click="selectReportTab('carry')"
                    >
                      <span>上期遗留</span>
                      <span class="report-tab-count t-num">{{ projectCarryOverItems.length }}</span>
                    </button>
                  </template>
                </div>

                <!-- 与标签同一行的上下文操作与已完成开关 -->
                <div class="report-tabbar-actions">
                  <template v-if="!isCurrentEventProject && activeReportTab === 'todos'">
                    <label class="chk-inline">
                      <input v-model="showCompletedInReport" type="checkbox" />
                      <span>显示已完成 ({{ currentProject.stats.done }})</span>
                    </label>
                    <template v-if="!isReadOnly">
                      <button
                        v-if="selectedJiraTodos.length > 0"
                        type="button"
                        class="btn btn-sm"
                        :disabled="jiraModalOpen"
                        @click="openSelectedJira"
                      >
                        {{ selectedJiraButtonLabel }}
                      </button>
                      <button
                        v-if="canCreateTodoInCurrent"
                        type="button"
                        class="btn btn-primary btn-sm"
                        @click="openAddTodoModal"
                      >
                        + 新增待办
                      </button>
                    </template>
                  </template>

                  <template v-else-if="!isCurrentEventProject && activeReportTab === 'milestones'">
                    <button
                      v-if="canCreateMilestone"
                      type="button"
                      class="btn btn-sm"
                      @click="openCreateMilestoneModal(false)"
                    >
                      + 里程碑
                    </button>
                  </template>

                  <template v-else-if="isCurrentEventProject && activeReportTab === 'events' && scopeType !== 'meeting'">
                    <button
                      type="button"
                      class="btn btn-sm"
                      :disabled="currentProjectEventsLoading"
                      @click="loadCurrentProjectEvents(currentProject.id, false)"
                    >
                      {{ currentProjectEventsLoading ? '刷新中…' : '刷新事件' }}
                    </button>
                  </template>
                </div>
              </div>

              <!-- 面板：事件项目 · 会议大屏清晰投屏看板（自动展开当前事件，短期与长期方案分栏有序编号展示） -->
              <section
                v-if="isCurrentEventProject"
                id="report-panel-events"
                class="report-panel"
                role="tabpanel"
                aria-labelledby="report-tab-events"
                data-report-panel="events"
                :hidden="activeReportTab !== 'events'"
              >
                <div v-if="scopeType === 'meeting'" class="proj-ev-stage">
                  <div v-if="!currentProject.meeting_events" class="panel-empty">
                    这场会议的历史快照未保存事件明细
                  </div>
                  <div v-else-if="activeScreenMeetingEvents.length === 0" class="panel-empty">
                    本周期没有符合拉取条件的事件
                  </div>
                  <template v-else>
                    <!-- 多事件快速切换条 -->
                    <div
                      v-if="activeScreenMeetingEvents.length > 1"
                      class="proj-ev-switcher"
                      role="tablist"
                      aria-label="切换本场投屏事件"
                    >
                      <button
                        v-for="ev in activeScreenMeetingEvents"
                        :key="ev.id"
                        type="button"
                        role="tab"
                        class="proj-ev-tab"
                        :class="{ active: activeScreenEvent?.id === ev.id }"
                        :aria-selected="activeScreenEvent?.id === ev.id"
                        @click="activeScreenEventId = ev.id"
                      >
                        <span v-if="ev.level" class="tag" :class="eventLevelTagClass(ev.level)">{{ ev.level }}</span>
                        <b class="t-num">{{ ev.jira_key || `INC-${ev.id}` }}</b>
                        <span v-if="normalizeEventSystemText(ev.system)" class="tag tag-default">
                          {{ normalizeEventSystemText(ev.system) }}
                        </span>
                        <span class="tag t-num" :class="ev.overdue > 0 ? 'tag-error' : 'tag-default'">
                          {{ ev.done }}/{{ ev.total }}
                        </span>
                      </button>
                    </div>

                    <!-- 当前投屏事件核心聚焦区 -->
                    <div v-if="activeScreenEvent" class="proj-ev-spotlight">
                      <div class="proj-ev-hero">
                        <div class="proj-ev-hero-top">
                          <div class="proj-ev-hero-id">
                            <span
                              v-if="activeScreenEvent.level"
                              class="tag"
                              :class="eventLevelTagClass(activeScreenEvent.level)"
                            >
                              {{ activeScreenEvent.level }}
                            </span>
                            <h2 class="proj-ev-code t-num">
                              {{ activeScreenEvent.jira_key || `INC-${activeScreenEvent.id}` }}
                            </h2>
                            <span
                              v-if="normalizeEventSystemText(activeScreenEvent.system)"
                              class="tag tag-processing"
                            >
                              {{ normalizeEventSystemText(activeScreenEvent.system) }}
                            </span>
                            <span
                              v-for="reason in activeScreenEvent.reasons"
                              :key="reason"
                              class="tag"
                              :class="reason === '仍有逾期待办' ? 'tag-error' : 'tag-default'"
                            >
                              {{ reason }}
                            </span>
                          </div>
                          <div class="proj-ev-hero-right">
                            <button
                              v-if="canFillCollectedEventTime(activeScreenEvent)"
                              type="button"
                              class="btn btn-sm btn-primary"
                              @click="openEventTimeModal(activeScreenEvent)"
                            >
                              补录发生时间
                            </button>
                            <div class="proj-ev-progress-box">
                              <span class="t-xs t-3">整改闭环</span>
                              <ProgressBar :rate="activeScreenEventMetrics.rate" width="96px" />
                              <b class="t-num t-sm">
                                {{ activeScreenEventMetrics.done }}/{{ activeScreenEventMetrics.total }}
                              </b>
                            </div>
                          </div>
                        </div>

                        <div class="proj-ev-facts">
                          <span>
                            <em class="meta-k">发生时间</em>
                            <b class="t-num">
                              {{
                                activeScreenEvent.occurred_at
                                  ? formatDateTime(activeScreenEvent.occurred_at)
                                  : '待补录'
                              }}
                            </b>
                          </span>
                          <span>
                            <em class="meta-k">事件负责人</em>
                            <b>{{ activeScreenEvent.owner_name || '待指派' }}</b>
                          </span>
                          <span v-if="activeScreenEvent.affected_service">
                            <em class="meta-k">影响服务</em>
                            <b>{{ activeScreenEvent.affected_service }}</b>
                          </span>
                        </div>

                        <div v-if="activeScreenEvent.handle_process" class="proj-ev-handle">
                          <div class="proj-ev-sub-lbl">现场应急处置摘要</div>
                          <div class="proj-ev-handle-text">{{ activeScreenEvent.handle_process }}</div>
                        </div>
                      </div>

                      <!-- 短期 / 长期方案分栏有序展示（先短期 1,2,3… 后长期 1,2,3…） -->
                      <div class="proj-ev-plans">
                        <!-- 区块一：短期解决方案与整改待办 -->
                        <section class="proj-plan-block is-short">
                          <div class="proj-plan-hd">
                            <div class="flex items-center gap-2">
                              <span class="proj-plan-pill is-short">短期解决方案</span>
                              <span class="t-sm t-2 t-num">
                                已完成 <b>{{ activeScreenEventMetrics.shortDone }}</b> /
                                {{ activeScreenEventMetrics.shortTotal }} 项
                              </span>
                            </div>
                            <span
                              v-if="activeScreenShortTasks.some((t) => t.overdue)"
                              class="tag tag-error t-num"
                            >
                              逾期 {{ activeScreenShortTasks.filter((t) => t.overdue).length }} 项
                            </span>
                          </div>

                          <div v-if="(activeScreenEvent.short_plan || '').trim()" class="proj-plan-summary">
                            {{ activeScreenEvent.short_plan }}
                          </div>

                          <div v-if="activeScreenShortTasks.length > 0" class="proj-plan-table-wrap">
                            <table class="dtable proj-plan-table">
                              <thead>
                                <tr>
                                  <th style="width: 3.5em; text-align: center">序号</th>
                                  <th>短期整改事项</th>
                                  <th style="width: 7em">跟进人</th>
                                  <th style="width: 8em">截止日期</th>
                                  <th style="width: 11em">状态 / Jira</th>
                                </tr>
                              </thead>
                              <tbody>
                                <tr
                                  v-for="(t, i) in activeScreenShortPager.items.value"
                                  :key="t.id"
                                  :class="{ 'row-done': t.done, 'row-overdue': t.overdue }"
                                >
                                  <td class="t-num text-center proj-seq-cell">
                                    {{
                                      (activeScreenShortPager.page.value - 1) *
                                        activeScreenShortPager.pageSize.value +
                                      i +
                                      1
                                    }}
                                  </td>
                                  <td class="cell-wrap">
                                    <div class="proj-task-title">{{ t.title }}</div>
                                    <div v-if="t.block_reason && !t.done" class="proj-task-block">
                                      ⛔ 阻塞：{{ t.block_reason }}
                                    </div>
                                  </td>
                                  <td class="cell-nowrap">{{ t.assignee_name || '—' }}</td>
                                  <td class="cell-nowrap t-num" :class="{ 't-error font-medium': t.overdue }">
                                    {{ shortDate(t.due_date) }}
                                  </td>
                                  <td>
                                    <div class="report-jira-cell">
                                      <span
                                        class="tag"
                                        :class="
                                          t.done
                                            ? 'tag-success'
                                            : t.overdue
                                              ? 'tag-error'
                                              : 'tag-warning'
                                        "
                                      >
                                        {{ t.done ? '已完成' : t.overdue ? '已逾期' : '未完成' }}
                                      </span>
                                      <JiraStatus v-if="t.jira_key" :item="t" />
                                    </div>
                                  </td>
                                </tr>
                              </tbody>
                            </table>
                          </div>
                          <div v-else class="proj-plan-empty">暂无短期整改待办</div>
                          <div v-if="activeScreenShortPager.totalPages.value > 1" class="screen-pager">
                            <CompactPagination
                              v-model:page="activeScreenShortPager.page.value"
                              :page-size="activeScreenShortPager.pageSize.value"
                              :total="activeScreenShortTasks.length"
                              compact
                              hide-single-page
                              unit="条短期待办"
                            />
                          </div>
                        </section>

                        <!-- 区块二：长期解决方案与整改待办 -->
                        <section class="proj-plan-block is-long">
                          <div class="proj-plan-hd">
                            <div class="flex items-center gap-2">
                              <span class="proj-plan-pill is-long">长期解决方案</span>
                              <span class="t-sm t-2 t-num">
                                已完成 <b>{{ activeScreenEventMetrics.longDone }}</b> /
                                {{ activeScreenEventMetrics.longTotal }} 项
                              </span>
                            </div>
                            <span
                              v-if="activeScreenLongTasks.some((t) => t.overdue)"
                              class="tag tag-error t-num"
                            >
                              逾期 {{ activeScreenLongTasks.filter((t) => t.overdue).length }} 项
                            </span>
                          </div>

                          <div v-if="(activeScreenEvent.long_plan || '').trim()" class="proj-plan-summary">
                            {{ activeScreenEvent.long_plan }}
                          </div>

                          <div v-if="activeScreenLongTasks.length > 0" class="proj-plan-table-wrap">
                            <table class="dtable proj-plan-table">
                              <thead>
                                <tr>
                                  <th style="width: 3.5em; text-align: center">序号</th>
                                  <th>长期整改事项</th>
                                  <th style="width: 7em">跟进人</th>
                                  <th style="width: 8em">截止日期</th>
                                  <th style="width: 11em">状态 / Jira</th>
                                </tr>
                              </thead>
                              <tbody>
                                <tr
                                  v-for="(t, i) in activeScreenLongPager.items.value"
                                  :key="t.id"
                                  :class="{ 'row-done': t.done, 'row-overdue': t.overdue }"
                                >
                                  <td class="t-num text-center proj-seq-cell">
                                    {{
                                      (activeScreenLongPager.page.value - 1) *
                                        activeScreenLongPager.pageSize.value +
                                      i +
                                      1
                                    }}
                                  </td>
                                  <td class="cell-wrap">
                                    <div class="proj-task-title">{{ t.title }}</div>
                                    <div v-if="t.block_reason && !t.done" class="proj-task-block">
                                      ⛔ 阻塞：{{ t.block_reason }}
                                    </div>
                                  </td>
                                  <td class="cell-nowrap">{{ t.assignee_name || '—' }}</td>
                                  <td class="cell-nowrap t-num" :class="{ 't-error font-medium': t.overdue }">
                                    {{ shortDate(t.due_date) }}
                                  </td>
                                  <td>
                                    <div class="report-jira-cell">
                                      <span
                                        class="tag"
                                        :class="
                                          t.done
                                            ? 'tag-success'
                                            : t.overdue
                                              ? 'tag-error'
                                              : 'tag-processing'
                                        "
                                      >
                                        {{ t.done ? '已完成' : t.overdue ? '已逾期' : '未完成' }}
                                      </span>
                                      <JiraStatus v-if="t.jira_key" :item="t" />
                                    </div>
                                  </td>
                                </tr>
                              </tbody>
                            </table>
                          </div>
                          <div v-else class="proj-plan-empty">暂无长期整改待办</div>
                          <div v-if="activeScreenLongPager.totalPages.value > 1" class="screen-pager">
                            <CompactPagination
                              v-model:page="activeScreenLongPager.page.value"
                              :page-size="activeScreenLongPager.pageSize.value"
                              :total="activeScreenLongTasks.length"
                              compact
                              hide-single-page
                              unit="条长期待办"
                            />
                          </div>
                        </section>
                      </div>
                    </div>
                  </template>
                </div>
                <div
                  v-else-if="currentProjectEventsLoading && sortedCurrentEvents.length === 0"
                  class="panel-empty"
                >
                  正在加载事件记录…
                </div>
                <div v-else-if="currentProjectEventsError" class="panel-empty t-error">
                  {{ currentProjectEventsError }}
                </div>
                <template v-else>
                  <div class="report-table-wrap">
                    <ResponsiveTable :stack-below="680" class="dtable report-event-table">
                      <thead>
                        <tr>
                          <th class="col-ev-level">级别</th>
                          <th class="col-ev-source">来源</th>
                          <th class="col-ev-key">Jira Key</th>
                          <th data-full class="col-ev-title">影响服务与处置过程</th>
                          <th class="col-ev-time">故障发生时间</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="ev in reportEventsPager.items.value" :key="ev.id">
                          <td>
                            <span v-if="ev.level" class="tag" :class="eventLevelTagClass(ev.level)">{{ ev.level }}</span>
                            <span v-else class="t-3">—</span>
                          </td>
                          <td class="cell-nowrap">
                            <span
                              class="tag"
                              :title="eventRecorderLabel(ev)"
                              :class="ev.source === 'collected' ? 'tag-processing' : 'tag-default'"
                            >
                              {{ ev.source === 'collected' ? '自动采集' : '人工登记' }}
                            </span>
                            <div v-if="ev.source === 'manual'" class="ev-sub-meta t-xs t-2">
                              {{ eventRecorderLabel(ev) }}
                            </div>
                          </td>
                          <td class="cell-wrap t-num">
                            <b v-if="ev.jira_key">{{ ev.jira_key }}</b>
                            <span v-else class="t-3">—</span>
                          </td>
                          <td class="cell-wrap">
                            <div class="ev-title-line">
                              <a
                                v-if="safeExternalUrl(ev.detail_url)"
                                :href="safeExternalUrl(ev.detail_url)"
                                target="_blank"
                                rel="noopener noreferrer"
                                class="ev-title-link"
                              >
                                {{ ev.title }}
                              </a>
                              <span v-else class="ev-title-text">{{ ev.title }}</span>
                              <span v-if="normalizeEventSystemText(ev.system)" class="badge event-system" :title="normalizeEventSystemText(ev.system)">
                                {{ normalizeEventSystemText(ev.system) }}
                              </span>
                            </div>
                            <div
                              v-if="ev.affected_service || ev.event_reason_type"
                              class="ev-sub-meta t-xs t-2"
                            >
                              <span v-if="ev.affected_service">影响服务：{{ ev.affected_service }}</span>
                              <span v-if="ev.affected_service && ev.event_reason_type"> · </span>
                              <span v-if="ev.event_reason_type">原因分类：{{ ev.event_reason_type }}</span>
                            </div>
                            <div v-if="ev.description" class="ev-desc t-xs t-2">
                              {{ ev.description }}
                            </div>
                            <div v-if="ev.handle_process" class="ev-desc t-xs t-3">
                              处置：{{ ev.handle_process }}
                            </div>
                          </td>
                          <td class="cell-nowrap">
                            <span
                              v-if="ev.occurred_at"
                              class="t-num"
                              :title="formatDateTime(ev.occurred_at)"
                            >
                              {{ formatEventOccurredAt(ev.occurred_at) }}
                            </span>
                            <div v-else class="ev-time-missing">
                              <span class="tag tag-warning">待补录</span>
                              <button
                                v-if="canFillCollectedEventTime(ev)"
                                type="button"
                                class="btn btn-sm ev-fill-btn"
                                @click="openEventTimeModal(ev)"
                              >
                                补录时间
                              </button>
                            </div>
                          </td>
                        </tr>
                        <tr v-if="sortedCurrentEvents.length === 0">
                          <td colspan="5" class="t-3 text-center">暂无事件记录</td>
                        </tr>
                      </tbody>
                    </ResponsiveTable>
                  </div>
                  <div v-if="reportEventsPager.totalPages.value > 1" class="screen-pager">
                    <CompactPagination
                      v-model:page="reportEventsPager.page.value"
                      :page-size="reportEventsPager.pageSize.value"
                      :total="reportEventsPager.total.value"
                      compact
                      hide-single-page
                      unit="条事件"
                    />
                  </div>
                </template>
              </section>

              <!-- 面板：普通项目 · 待办清单 & 里程碑 -->
              <template v-else>
                <section
                  id="report-panel-todos"
                  class="report-panel"
                  role="tabpanel"
                  aria-labelledby="report-tab-todos"
                  data-report-panel="todos"
                  :hidden="activeReportTab !== 'todos'"
                >
                  <div class="report-table-wrap">
                    <ResponsiveTable :stack-below="740" class="dtable report-dtable">
                      <thead :class="{ 'with-select-all': showReportCheckCol }">
                        <tr>
                          <th v-if="showReportCheckCol" class="col-check">
                            <label class="report-select-all">
                              <input
                                type="checkbox"
                                class="table-checkbox"
                                :checked="isReportPageAllSelected"
                                :disabled="pageSelectableReportTodos.length === 0"
                                :title="
                                  pageSelectableReportTodos.length > 0
                                    ? reportTodosPager.totalPages.value > 1
                                      ? '全选本页可转 Jira 待办'
                                      : '全选可转 Jira 待办'
                                    : '无权限或本页无可转 Jira 待办'
                                "
                                aria-label="全选本页可转 Jira 待办"
                                @change="toggleSelectAllReportPage"
                              />
                              <span>全选本页可转 Jira 待办</span>
                            </label>
                          </th>
                          <th data-full class="todo-title-col">待办标题</th>
                          <th class="col-assignee">跟进人</th>
                          <th class="col-prio">优先级</th>
                          <th class="col-due">截止日期</th>
                          <th class="col-jira">状态 / Jira</th>
                          <th v-if="showReportOpsCol" data-full class="col-ops">操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr
                          v-for="t in reportTodosPager.items.value"
                          :key="t.id"
                          :class="{ 'row-done': t.status === 'done' }"
                        >
                          <td v-if="showReportCheckCol" class="col-check">
                            <input
                              type="checkbox"
                              class="table-checkbox"
                              :checked="canSelectJira(t) && selectedTodoIds.includes(t.id)"
                              :disabled="!canSelectJira(t)"
                              :title="
                                t.status === 'done' ? '已完成待办不可勾选' : canInlineCreateJira(t)
                                  ? '勾选用于批量转 Jira'
                                  : t.sync_state === 'unlinked' && !t.jira_key
                                    ? '无该待办 Jira 建单权限'
                                    : '已关联 Jira 或同步中，不可勾选'
                              "
                              @change="toggleTodoCheck(t)"
                            />
                          </td>

                          <!-- 标题：点击原地编辑 -->
                          <td class="cell-wrap">
                            <div v-if="editingTitleTodo?.id === t.id">
                              <input
                                ref="titleInputRef"
                                v-model="editingTitleValue"
                                type="text"
                                maxlength="60"
                                class="inline-input"
                                :readonly="rowSavingId === t.id || !canEditTodoRow(t) || t.status === 'done'"
                                @blur="commitEditTitle(t)"
                                @keydown.enter.prevent="($event.target as HTMLInputElement).blur()"
                                @keydown.esc.prevent="cancelEditTitle"
                              />
                              <div v-if="editingTitleTodo.version !== t.version && rowSavingId !== t.id" role="alert">
                                <div class="t-xs">最新标题　{{ t.title }}</div>
                                <button type="button" class="btn btn-sm" @click="cancelEditTitle">放弃修改</button>
                                <button
                                  v-if="canEditTodoRow(t) && t.status !== 'done'"
                                  type="button" class="btn btn-sm" @click="commitEditTitle(t, true)"
                                >提交我的标题</button>
                              </div>
                            </div>
                            <div
                              v-else
                              class="title-cell"
                              :class="{ editable: canEditTodoRow(t) && t.status !== 'done' }"
                              :title="
                                canEditTodoRow(t) && t.status !== 'done'
                                  ? '点击就地修改标题'
                                  : t.title
                              "
                              @click="startEditTitle(t)"
                            >
                              <span>{{ t.title }}</span>
                              <span v-if="t.block_reason && t.status !== 'done'" class="badge a todo-block-badge">
                                ⛔ {{ t.block_reason }}
                              </span>
                            </div>
                          </td>

                          <!-- 跟进人（仅限本项目 followers，非 admin 过滤 admin 候选、历史值只读保留） -->
                          <td>
                            <select
                              v-if="canEditTodoRow(t) && t.status !== 'done'"
                              class="inline-select"
                              :value="t.assignee"
                              :disabled="rowSavingId === t.id"
                              :title="
                                t.jira_key
                                  ? '修改仅更新本地跟进人，已建 Jira 工单经办人保持原值'
                                  : '修改跟进人'
                              "
                              @change="
                                handleInlineAssigneeChange(
                                  t,
                                  ($event.target as HTMLSelectElement).value
                                )
                              "
                            >
                              <option
                                v-for="opt in followerOptionsFor(currentProject, t.assignee)"
                                :key="opt.id"
                                :value="opt.id"
                                :disabled="opt.disabled"
                              >
                                {{ opt.name }}
                              </option>
                            </select>
                            <span v-else>{{ store.personName(t.assignee) }}</span>
                          </td>

                          <!-- 优先级 -->
                          <td>
                            <select
                              v-if="canEditTodoRow(t) && t.status !== 'done'"
                              class="inline-select"
                              :value="t.priority"
                              :disabled="rowSavingId === t.id"
                              @change="
                                patchTodoInline(
                                  t,
                                  {
                                    priority: ($event.target as HTMLSelectElement)
                                      .value as TodoPriority
                                  },
                                  '优先级已更新'
                                )
                              "
                            >
                              <option value="urgent">紧急</option>
                              <option value="high">高</option>
                              <option value="medium">中</option>
                              <option value="low">低</option>
                            </select>
                            <span v-else class="tag" :class="priorityTagClass(t.priority)">
                              {{ priorityLabel(t.priority) }}
                            </span>
                          </td>

                          <!-- 截止日期 -->
                          <td>
                            <ConfirmedDateTime
                              v-if="canEditTodoRow(t) && t.status !== 'done'"
                              type="date"
                              class="inline-date"
                              :class="{ 'is-overdue': t.overdue }"
                              :model-value="t.end_date || ''"
                              :disabled="rowSavingId === t.id"
                              @update:model-value="patchTodoInline(t, { end_date: $event || null }, '截止日期已更新')"
                            />
                            <span v-else class="t-num" :class="{ 't-error': t.overdue }">
                              {{ shortDate(t.end_date) }}
                            </span>
                          </td>

                          <!-- 状态与 Jira 同步状态 -->
                          <td>
                            <div class="report-jira-cell">
                              <span class="tag" :class="todoStatusMeta(t).cls">
                                {{ todoStatusMeta(t).label }}
                              </span>
                              <button
                                v-if="canInlineCreateJira(t)"
                                type="button"
                                class="btn btn-sm inline-jira-btn"
                                :disabled="jiraModalOpen || retryingTodoId === t.id"
                                @click.stop="openSingleJira(t)"
                              >
                                转 Jira
                              </button>
                              <template v-else>
                                <JiraStatus v-if="t.jira_key || (t.sync_state && t.sync_state !== 'unlinked')" :item="t" />
                                <button
                                  v-if="canRetryJira(t)"
                                  type="button"
                                  class="btn btn-sm inline-jira-retry"
                                  :disabled="retryingTodoId === t.id || rowSavingId === t.id"
                                  @click.stop="retrySingleJira(t)"
                                >
                                  重试
                                </button>
                              </template>
                            </div>
                          </td>

                          <!-- 行内操作 -->
                          <td v-if="showReportOpsCol">
                            <div class="op-actions">
                              <template v-if="t.status !== 'done'">
                                <button
                                  v-if="canCompleteTodoRow(t)"
                                  type="button"
                                  class="op-btn"
                                  :disabled="rowSavingId === t.id"
                                  title="标记完成"
                                  @click="handleToggleComplete(t)"
                                >
                                  完成
                                </button>
                                <button
                                  v-if="canEditTodoRow(t)"
                                  type="button"
                                  class="op-btn warn"
                                  :disabled="rowSavingId === t.id"
                                  @click="openBlockModal(t)"
                                >
                                  {{ t.block_reason ? '解除阻塞' : '阻塞' }}
                                </button>
                                <button
                                  v-if="canDeleteTodoRow(t)"
                                  type="button"
                                  class="op-btn danger"
                                  :disabled="rowSavingId === t.id"
                                  @click="deleteTargetTodo = t"
                                >
                                  删除
                                </button>
                                <span
                                  v-if="!canCompleteTodoRow(t) && !canEditTodoRow(t) && !canDeleteTodoRow(t)"
                                  class="t-xs t-3"
                                >
                                  —
                                </span>
                              </template>
                              <template v-else>
                                <button
                                  v-if="canCompleteTodoRow(t)"
                                  type="button"
                                  class="op-btn"
                                  :disabled="rowSavingId === t.id"
                                  @click="handleToggleComplete(t)"
                                >
                                  取消完成
                                </button>
                                <span v-else class="t-xs t-3">已完成</span>
                              </template>
                            </div>
                          </td>
                        </tr>

                        <tr v-if="reportVisibleTodos.length === 0">
                          <td :colspan="reportTodoColSpan" class="t-3 text-center">
                            当前筛选下无待办
                          </td>
                        </tr>
                      </tbody>
                    </ResponsiveTable>
                  </div>
                  <div v-if="reportTodosPager.totalPages.value > 1" class="screen-pager">
                    <CompactPagination
                      v-model:page="reportTodosPager.page.value"
                      :page-size="reportTodosPager.pageSize.value"
                      :total="reportTodosPager.total.value"
                      compact
                      hide-single-page
                      unit="条"
                    />
                  </div>
                </section>

                <section
                  id="report-panel-milestones"
                  class="report-panel"
                  role="tabpanel"
                  aria-labelledby="report-tab-milestones"
                  data-report-panel="milestones"
                  :hidden="activeReportTab !== 'milestones'"
                >
                  <div v-if="currentProject.milestones.length > 0" class="ms-grid">
                    <div
                      v-for="ms in reportMilestonesPager.items.value"
                      :key="ms.id"
                      class="ms-card"
                    >
                      <div class="ms-top">
                        <span class="ms-nm ellipsis" :title="ms.title">{{ ms.title }}</span>
                        <span class="ms-meta t-num">
                          {{ shortMd(ms.start_date) }}–{{ shortMd(ms.end_date) }}
                          <template v-if="ms.assignee">
                            · {{ store.personName(ms.assignee) }}
                          </template>
                        </span>
                      </div>
                      <div class="ms-bar">
                        <span class="track">
                          <span
                            class="fill"
                            :class="{
                              'fill-danger': (ms.stats?.overdue || 0) > 0,
                              'fill-done':
                                (ms.stats?.overdue || 0) === 0 &&
                                (ms.stats?.total || 0) > 0 &&
                                (ms.stats?.done || 0) === (ms.stats?.total || 0)
                            }"
                            :style="{
                              width: `${calcRate(ms.stats?.done || 0, ms.stats?.total || 0) ?? 0}%`
                            }"
                          />
                        </span>
                        <span class="v t-num">
                          {{ ms.stats?.done || 0 }}/{{ ms.stats?.total || 0 }}
                          <span v-if="(ms.stats?.overdue || 0) > 0" class="t-error">
                            逾期 {{ ms.stats?.overdue }}
                          </span>
                        </span>
                      </div>
                    </div>
                  </div>
                  <div v-else class="panel-empty panel-empty-compact">
                    暂无里程碑
                  </div>
                  <div v-if="reportMilestonesPager.totalPages.value > 1" class="screen-pager">
                    <CompactPagination
                      v-model:page="reportMilestonesPager.page.value"
                      :page-size="reportMilestonesPager.pageSize.value"
                      :total="reportMilestonesPager.total.value"
                      compact
                      hide-single-page
                      unit="个里程碑"
                    />
                  </div>
                </section>
              </template>

              <!-- 面板：上期遗留（事件项目仅回顾当前事件本身的整改待办；普通项目回顾本项目上期遗留） -->
              <section
                id="report-panel-carry"
                class="report-panel"
                role="tabpanel"
                aria-labelledby="report-tab-carry"
                data-report-panel="carry"
                :hidden="activeReportTab !== 'carry'"
              >
                <template v-if="scopeType === 'meeting' && selectedMeeting">
                  <template v-if="isCurrentEventProject">
                    <div class="report-panel-toolbar">
                      <div class="report-panel-metrics">
                        <span v-if="activeScreenEvent" class="tag tag-processing t-num">
                          仅当前事件 {{ activeScreenEvent.jira_key || `INC-${activeScreenEvent.id}` }}
                        </span>
                        <span class="t-num">
                          待办总数 <b>{{ meetingCarrySummary.total }}</b>
                        </span>
                        <span class="t-num">
                          已闭环 <b class="t-success">{{ meetingCarrySummary.closed }}</b>
                        </span>
                        <span class="t-num">
                          未闭环
                          <b :class="{ 't-error': meetingCarrySummary.remaining > 0 }">
                            {{ meetingCarrySummary.remaining }}
                          </b>
                        </span>
                      </div>
                    </div>

                    <template v-if="projectCarryOverItems.length > 0">
                      <div class="report-table-wrap">
                        <ResponsiveTable :stack-below="600" class="dtable report-carry-table">
                          <thead>
                            <tr>
                              <th style="width: 3.5em; text-align: center">序号</th>
                              <th style="width: 6.5em">方案类型</th>
                              <th data-full class="col-carry-title">本事件整改待办</th>
                              <th class="col-carry-assignee">跟进人</th>
                              <th class="col-carry-due">截止日期</th>
                              <th class="col-carry-status">状态</th>
                            </tr>
                          </thead>
                          <tbody>
                            <tr
                              v-for="(item, idx) in reportCarryPager.items.value"
                              :key="item.id"
                              :class="{ 'row-done': item.current_status === 'done' }"
                            >
                              <td class="t-num text-center">
                                {{ (reportCarryPager.page.value - 1) * reportCarryPager.pageSize.value + idx + 1 }}
                              </td>
                              <td class="cell-nowrap">
                                <span
                                  class="tag"
                                  :class="(item as { plan?: string }).plan === 'short' ? 'tag-warning' : 'tag-processing'"
                                >
                                  {{ (item as { plan?: string }).plan === 'short' ? '短期方案' : '长期方案' }}
                                </span>
                              </td>
                              <td class="cell-wrap carry-title-cell">{{ item.title }}</td>
                              <td class="cell-nowrap">{{ (item as { assignee_name?: string }).assignee_name || store.personName(item.assignee) }}</td>
                              <td class="cell-nowrap t-num t-2">{{ shortDate(item.end_date) }}</td>
                              <td class="cell-nowrap">
                                <span :class="carryStatusBadge(item.current_status).cls">
                                  {{ carryStatusBadge(item.current_status).text }}
                                </span>
                              </td>
                            </tr>
                          </tbody>
                        </ResponsiveTable>
                      </div>
                      <div v-if="reportCarryPager.totalPages.value > 1" class="screen-pager">
                        <CompactPagination
                          v-model:page="reportCarryPager.page.value"
                          :page-size="reportCarryPager.pageSize.value"
                          :total="reportCarryPager.total.value"
                          compact
                          hide-single-page
                          unit="条"
                        />
                      </div>
                    </template>
                    <div v-else class="panel-empty">
                      当前事件暂无整改待办任务
                    </div>
                  </template>
                  <template v-else-if="selectedMeeting.review?.meeting_id">
                    <div class="report-panel-toolbar">
                      <div class="report-panel-metrics">
                        <span class="t-num">
                          遗留总数 <b>{{ meetingCarrySummary.total }}</b>
                        </span>
                        <span class="t-num">
                          已闭环 <b class="t-success">{{ meetingCarrySummary.closed }}</b>
                        </span>
                        <span class="t-num">
                          未闭环
                          <b :class="{ 't-error': meetingCarrySummary.remaining > 0 }">
                            {{ meetingCarrySummary.remaining }}
                          </b>
                        </span>
                      </div>
                    </div>

                    <template v-if="projectCarryOverItems.length > 0">
                      <div class="report-table-wrap">
                        <ResponsiveTable :stack-below="600" class="dtable report-carry-table">
                          <thead>
                            <tr>
                              <th class="col-carry-status">状态</th>
                              <th data-full class="col-carry-title">上期遗留事项</th>
                              <th class="col-carry-assignee">跟进人</th>
                              <th class="col-carry-due">原计划截止</th>
                            </tr>
                          </thead>
                          <tbody>
                            <tr
                              v-for="item in reportCarryPager.items.value"
                              :key="item.id"
                              :class="{ 'row-done': item.current_status === 'done' }"
                            >
                              <td class="cell-nowrap">
                                <span :class="carryStatusBadge(item.current_status).cls">
                                  {{ carryStatusBadge(item.current_status).text }}
                                </span>
                              </td>
                              <td class="cell-wrap carry-title-cell">{{ item.title }}</td>
                              <td class="cell-nowrap">{{ store.personName(item.assignee) }}</td>
                              <td class="cell-nowrap t-num t-2">{{ shortDate(item.end_date) }}</td>
                            </tr>
                          </tbody>
                        </ResponsiveTable>
                      </div>
                      <div v-if="reportCarryPager.totalPages.value > 1" class="screen-pager">
                        <CompactPagination
                          v-model:page="reportCarryPager.page.value"
                          :page-size="reportCarryPager.pageSize.value"
                          :total="reportCarryPager.total.value"
                          compact
                          hide-single-page
                          unit="条"
                        />
                      </div>
                    </template>
                    <div v-else class="panel-empty">
                      该项目上期无遗留待办
                    </div>
                  </template>
                  <div v-else class="panel-empty">
                    首期会议，无上期遗留
                  </div>
                </template>
                <div v-else class="panel-empty">
                  选择指定会议后可核对上期遗留
                </div>
              </section>
            </section>
          </div>
        </div>
      </div>
    </div>

    <!-- 新增待办弹窗 -->
    <AppModal
      :open="createTodoOpen"
      :dismissible="!creatingTodo"
      title="新增待办"
      width="540px"
      screen-scale
      @close="createTodoOpen = false"
    >
      <template v-if="currentProject">
        <div class="form-item">
          <label class="form-label">所属里程碑<span class="req">*</span></label>
          <select v-model="newTodoMsId" class="select">
            <option v-for="ms in currentProject.milestones" :key="ms.id" :value="ms.id">
              {{ ms.title }}
            </option>
          </select>
        </div>
        <div class="form-item">
          <label class="form-label">待办标题<span class="req">*</span></label>
          <input
            v-model="newTodoTitle"
            type="text"
            maxlength="60"
            class="input"
            placeholder="待办标题（≤60字）"
          />
        </div>
        <div class="flex gap-3 modal-row-wrap">
          <div class="form-item flex-1">
            <label class="form-label">
              {{ canAssignOthersOnCreate ? '跟进人（本项目成员）' : '跟进人（仅本人）' }}<span class="req">*</span>
            </label>
            <select v-if="canAssignOthersOnCreate" v-model="newTodoAssignee" class="select">
              <option v-if="!newTodoAssignee" value="" disabled>请选择本项目跟进人</option>
              <option
                v-for="opt in followerOptionsFor(currentProject)"
                :key="opt.id"
                :value="opt.id"
                :disabled="opt.disabled"
              >
                {{ opt.name }}
              </option>
            </select>
            <input
              v-else
              type="text"
              class="input"
              :value="store.personName(newTodoAssignee)"
              disabled
            />
          </div>
          <div class="form-item modal-prio-col">
            <label class="form-label">优先级</label>
            <select v-model="newTodoPriority" class="select">
              <option value="urgent">紧急</option>
              <option value="high">高</option>
              <option value="medium">中</option>
              <option value="low">低</option>
            </select>
          </div>
        </div>
        <div class="flex gap-3 modal-row-wrap">
          <div class="form-item flex-1">
            <label class="form-label">开始日期</label>
            <ConfirmedDateTime v-model="newTodoStart" type="date" class="input" />
          </div>
          <div class="form-item flex-1">
            <label class="form-label">截止日期</label>
            <ConfirmedDateTime v-model="newTodoEnd" type="date" class="input" />
          </div>
        </div>
        <div class="form-item" style="margin-bottom: 0">
          <label class="form-label">说明</label>
          <textarea
            v-model="newTodoDesc"
            class="textarea"
            rows="2"
            placeholder="选填"
          />
        </div>
        <div class="form-error mt-2" :class="{ show: Boolean(newTodoErr) }">
          {{ newTodoErr }}
        </div>
      </template>
      <template #footer>
        <button type="button" class="btn" :disabled="creatingTodo" @click="createTodoOpen = false">
          取消
        </button>
        <button
          v-if="canSaveAndSyncJiraOnCreate"
          type="button"
          class="btn inline-jira-btn"
          :disabled="creatingTodo"
          @click="submitCreateTodo(true)"
        >
          {{ creatingTodo && creatingTodoMode === 'jira' ? '保存中…' : '保存并转 Jira' }}
        </button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="creatingTodo"
          @click="submitCreateTodo(false)"
        >
          {{ creatingTodo && creatingTodoMode === 'save' ? '保存中…' : '确认新增' }}
        </button>
      </template>
    </AppModal>

    <!-- 新建里程碑弹窗 -->
    <AppModal
      :open="createMsOpen"
      :dismissible="!creatingMs"
      title="新建里程碑"
      width="440px"
      screen-scale
      @close="createMsOpen = false"
    >
      <div class="form-item" style="margin-bottom: 0">
        <label class="form-label">里程碑名称<span class="req">*</span></label>
        <input
          v-model="newMsTitle"
          type="text"
          maxlength="30"
          class="input"
          placeholder="里程碑名称（≤30字）"
          @keydown.enter.prevent="submitCreateMilestone"
        />
        <div class="form-error" :class="{ show: Boolean(newMsErr) }">
          {{ newMsErr }}
        </div>
      </div>
      <template #footer>
        <button type="button" class="btn" :disabled="creatingMs" @click="createMsOpen = false">取消</button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="creatingMs"
          @click="submitCreateMilestone"
        >
          {{ creatingMs ? '创建中…' : '确认创建' }}
        </button>
      </template>
    </AppModal>

    <!-- 标阻塞 / 解除阻塞弹窗 -->
    <AppModal
      :open="blockModalOpen"
      :title="blockTargetTodo?.block_reason ? '阻塞原因' : '标记阻塞'"
      width="480px"
      screen-scale
      @close="blockModalOpen = false"
    >
      <template v-if="blockTargetTodo">
        <p class="t-sm t-2 mb-3">待办：<b>{{ blockTargetTodo.title }}</b></p>
        <div class="form-item" style="margin-bottom: 0">
          <label class="form-label">阻塞原因<span class="req">*</span></label>
          <textarea
            v-model="blockReasonInput"
            class="textarea"
            maxlength="200"
            rows="3"
            placeholder="阻塞原因或需协调资源（≤200字）"
          />
          <div class="form-error" :class="{ show: Boolean(blockError) }">
            {{ blockError }}
          </div>
        </div>
      </template>
      <template #footer>
        <button
          v-if="blockTargetTodo?.block_reason"
          type="button"
          class="btn"
          style="margin-right: auto; color: var(--success-text); border-color: var(--success-border)"
          @click="submitBlockReason(true)"
        >
          解除阻塞
        </button>
        <button type="button" class="btn" @click="blockModalOpen = false">取消</button>
        <button type="button" class="btn btn-primary" @click="submitBlockReason(false)">
          保存阻塞原因
        </button>
      </template>
    </AppModal>

    <!-- 删除待办二次确认弹窗 -->
    <AppModal
      :open="Boolean(deleteTargetTodo)"
      title="确认删除待办"
      width="460px"
      screen-scale
      @close="deleteTargetTodo = null"
    >
      <template v-if="deleteTargetTodo">
        <p class="t-body t-1">
          确认删除待办「<b>{{ deleteTargetTodo.title }}</b>」吗？
        </p>
        <p v-if="deleteTargetTodo.jira_key" class="t-sm t-error mt-2">
          注意：该待办已关联 Jira 任务 <b>{{ deleteTargetTodo.jira_key }}</b>，确认后将排队联动删除对应的 Jira 任务。
        </p>
        <p v-else class="t-sm t-3 mt-2">删除后不可恢复，操作将记入审计日志。</p>
      </template>
      <template #footer>
        <button type="button" class="btn" @click="deleteTargetTodo = null">取消</button>
        <button
          type="button"
          class="btn btn-danger"
          :disabled="deletingTodo"
          @click="confirmDeleteTodo"
        >
          {{ deletingTodo ? '删除中…' : '确认删除' }}
        </button>
      </template>
    </AppModal>

    <!-- 编辑本期汇报与结论弹窗 -->
    <AppModal
      :open="reportModalOpen"
      :dismissible="!savingReport"
      title="编辑本期汇报"
      width="560px"
      screen-scale
      @close="closeReportModal"
    >
      <div v-if="isMeetingEnded" class="report-conflict-box mb-3" role="status">
        会议已结束，未提交的草稿可复制保存。
      </div>
      <div v-else-if="reportConflictMsg" class="report-conflict-box mb-3">
        <div class="report-conflict-hd">
          <span>⚠ {{ reportConflictMsg }}</span>
          <button
            type="button"
            class="btn btn-sm"
            :disabled="refreshingReportConflict"
            @click="handleRefreshConflictReport"
          >
            {{ refreshingReportConflict ? '刷新中…' : '刷新最新版核对' }}
          </button>
        </div>
        <div v-if="reportConflictLatest" class="report-conflict-latest">
          <div class="t-xs t-3" style="margin-bottom: 4px">
            服务器最新版（当前草稿已保留，核对后可重提）：
          </div>
          <div class="t-xs"><b>本期进展：</b>{{ reportConflictLatest.progress || '（空）' }}</div>
          <div class="t-xs"><b>风险说明：</b>{{ reportConflictLatest.risk || '（空）' }}</div>
          <div v-if="reportConflictLatest.plans !== undefined" class="t-xs">
            <b>后续计划：</b>{{ reportConflictLatest.plans || '（空）' }}
          </div>
          <div class="t-xs"><b>会议结论：</b>{{ reportConflictLatest.conclusion || '（空）' }}</div>
        </div>
      </div>

      <div class="form-item">
        <label class="form-label">本期进展</label>
        <textarea v-model="editProgress" :readonly="isMeetingEnded" class="textarea" rows="3" placeholder="本期关键进展" />
      </div>
      <div class="form-item">
        <label class="form-label">风险说明</label>
        <textarea v-model="editRisk" :readonly="isMeetingEnded" class="textarea" rows="2" placeholder="风险或需协调事项" />
      </div>
      <div class="form-item">
        <label class="form-label">后续计划</label>
        <textarea v-model="editPlans" :readonly="isMeetingEnded" class="textarea" rows="2" placeholder="后续工作计划" />
      </div>
      <div class="form-item" style="margin-bottom: 0">
        <label class="form-label">会议结论</label>
        <textarea v-model="editConclusion" :readonly="isMeetingEnded" class="textarea" rows="3" placeholder="会议结论与决议" />
      </div>
      <template #footer>
        <button type="button" class="btn" :disabled="savingReport" @click="closeReportModal">
          {{ isMeetingEnded ? '关闭' : '取消' }}
        </button>
        <button
          v-if="!isMeetingEnded"
          type="button"
          class="btn btn-primary"
          :disabled="savingReport || refreshingReportConflict"
          @click="submitEditReport"
        >
          {{
            savingReport
              ? '保存中…'
              : reportConflictMsg
                ? '基于最新版重新提交'
                : '保存并提交'
          }}
        </button>
      </template>
    </AppModal>

    <!-- 手动复制会议链接兜底弹窗 -->
    <AppModal
      :open="manualCopyModalOpen"
      title="手动复制会议汇报链接"
      width="560px"
      screen-scale
      @close="closeManualCopyModal"
    >
      <p class="t-sm t-2 mb-3">
        未能自动复制到剪贴板，请按 Ctrl/Cmd+C 复制下方链接
      </p>
      <div class="form-item" style="margin-bottom: 0">
        <textarea
          ref="manualCopyInputRef"
          :value="manualCopyUrl"
          readonly
          rows="2"
          class="textarea t-num"
          style="word-break: break-all"
          aria-label="会议汇报链接"
          @click="selectManualCopyUrl"
        />
      </div>
      <template #footer>
        <button type="button" class="btn" @click="selectManualCopyUrl">全选</button>
        <button type="button" class="btn btn-primary" @click="closeManualCopyModal">关闭</button>
      </template>
    </AppModal>

    <!-- 采集事件故障发生时间补录弹窗 -->
    <AppModal
      :open="eventTimeModalOpen"
      title="补录故障发生时间"
      width="520px"
      screen-scale
      @close="closeEventTimeModal"
    >
      <template v-if="eventTimeTarget">
        <div class="event-time-summary mb-3">
          <div class="flex items-center gap-2 flex-wrap mb-2">
            <span class="tag tag-processing">自动采集</span>
            <span v-if="eventTimeTarget.level" class="tag" :class="eventLevelTagClass(eventTimeTarget.level)">
              {{ eventTimeTarget.level }}
            </span>
            <span v-if="eventTimeTarget.jira_key" class="tag tag-success t-num">
              {{ eventTimeTarget.jira_key }}
            </span>
            <span v-if="normalizeEventSystemText(eventTimeTarget.system)" class="badge event-system" :title="normalizeEventSystemText(eventTimeTarget.system)">
              {{ normalizeEventSystemText(eventTimeTarget.system) }}
            </span>
          </div>
          <div class="t-body t-1" style="font-weight: 500; word-break: break-word">
            {{ eventTimeTarget.title }}
          </div>
          <div
            v-if="eventTimeTarget.affected_service || eventTimeTarget.event_reason_type"
            class="t-xs t-3 mt-2"
          >
            <span v-if="eventTimeTarget.affected_service">
              影响服务：{{ eventTimeTarget.affected_service }}
            </span>
            <span
              v-if="eventTimeTarget.affected_service && eventTimeTarget.event_reason_type"
              style="margin: 0 6px"
            >
              ·
            </span>
            <span v-if="eventTimeTarget.event_reason_type">
              原因分类：{{ eventTimeTarget.event_reason_type }}
            </span>
          </div>
          <div class="t-xs t-3 mt-2">
            采集字段由上游系统同步，仅系统管理员或本人参与项目的 SRE 可补录缺失的故障发生时间。
          </div>
        </div>

        <div class="form-item" style="margin-bottom: 0">
          <div class="form-label-row">
            <label class="form-label" for="screen-collected-occurred-input">
              故障发生时间<span class="req">*</span>
            </label>
            <button
              v-if="!eventTimeInput"
              type="button"
              class="op-btn"
              @click="
                eventTimeInput = toDatetimeLocalInput(new Date().toISOString());
                eventTimeError = ''
              "
            >
              设为当前时间
            </button>
          </div>
          <ConfirmedDateTime
            id="screen-collected-occurred-input"
            v-model="eventTimeInput"
            type="datetime-local"
            class="input"
            :class="{ 'input-error': Boolean(eventTimeError) }"
            required
            @update:model-value="eventTimeError = ''"
          />
          <div class="form-error mt-1" :class="{ show: Boolean(eventTimeError) }">
            {{ eventTimeError }}
          </div>
        </div>
      </template>
      <template #footer>
        <button
          type="button"
          class="btn"
          :disabled="savingEventTime"
          @click="closeEventTimeModal"
        >
          取消
        </button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="savingEventTime"
          @click="submitEventTime"
        >
          {{ savingEventTime ? '保存中…' : '确认补录' }}
        </button>
      </template>
    </AppModal>

    <!-- 已转事件维护组项目的历史普通待办只读详情弹窗（不提供重开，跳项目概览不带 ms） -->
    <AppModal
      :open="Boolean(legacyTodoModalTarget)"
      title="历史待办详情（只读）"
      width="500px"
      screen-scale
      @close="legacyTodoModalTarget = null"
    >
      <template v-if="legacyTodoModalTarget">
        <div class="event-time-summary mb-3">
          <div class="flex items-center gap-2 flex-wrap mb-2">
            <span class="tag" :class="todoStatusMeta(legacyTodoModalTarget).cls">
              {{ todoStatusMeta(legacyTodoModalTarget).label }}
            </span>
            <span class="tag tag-processing">事件维护组项目 · 历史普通待办</span>
            <span class="tag" :class="priorityTagClass(legacyTodoModalTarget.priority)">
              {{ priorityLabel(legacyTodoModalTarget.priority) }}
            </span>
            <JiraStatus v-if="legacyTodoModalTarget.jira_key" :item="legacyTodoModalTarget" />
          </div>
          <div class="t-body t-1" style="font-weight: 600; word-break: break-word">
            {{ legacyTodoModalTarget.title }}
          </div>
          <div class="t-xs t-2 mt-2" style="display: grid; gap: 4px">
            <div>所属项目：{{ workItemProjectName(legacyTodoModalTarget) }}</div>
            <div>跟进人：{{ workItemAssigneeName(legacyTodoModalTarget) }}</div>
            <div>截止日期：{{ shortDate(workItemDueDate(legacyTodoModalTarget)) }}</div>
            <div v-if="legacyTodoModalTarget.completed_at">
              完成时间：{{ formatDateTime(legacyTodoModalTarget.completed_at) }}
            </div>
            <div v-if="legacyTodoModalTarget.description" style="white-space: pre-wrap">
              说明：{{ legacyTodoModalTarget.description }}
            </div>
          </div>
        </div>
        <p class="t-xs t-3" style="margin: 0">
          所属项目已转为事件维护组，历史普通待办仅保留只读记录，不支持重新开启。
        </p>
      </template>
      <template #footer>
        <button type="button" class="btn" @click="legacyTodoModalTarget = null">关闭</button>
      </template>
    </AppModal>

    <!-- 复用共享转 Jira 弹窗（单条或批量） -->
    <JiraSyncModal
      :open="jiraModalOpen"
      :todos="singleJiraTodo ? [singleJiraTodo] : selectedJiraTodos"
      :open-only="!singleJiraTodo"
      :meeting="activeLiveMeeting"
      @close="closeJiraModal"
      @updated="onJiraModalUpdated"
    />
  </div>
</template>

<style scoped>
.ops-screen-root {
  background: var(--bg-page);
}

.screen-viewport {
  container-type: inline-size;
}

/* ==================== 投屏自适应字号与控件体系（rem + cqi） ====================
   按实际内容区宽度（浏览模式含侧栏 / 进入投屏全屏）平滑缩放，同时兼容浏览器缩放：
   --fs-body 基准：1267px≈16px, 1440px≈18px, 1920px≈23px, 2560px≈30px, 3840px≈44px
   --fs-ctrl 温和放大：1440px≈14.5px, 1920px≈17.5px, 2560px≈21.5px, 3840px≈29.4px
*/
.screen {
  --fs-h1: clamp(1.5rem, 0.35rem + 1.72cqi, 4.375rem);
  --fs-h2: clamp(1.25rem, 0.25rem + 1.48cqi, 3.75rem);
  --fs-h3: clamp(1.0625rem, 0.2rem + 1.24cqi, 3.125rem);
  --fs-body: clamp(0.9375rem, 0.15rem + 1.08cqi, 2.75rem);
  --fs-sm: clamp(0.875rem, 0.14rem + 0.96cqi, 2.4375rem);
  --fs-xs: clamp(0.8125rem, 0.14rem + 0.82cqi, 2.0625rem);
  --fs-kpi: clamp(1.75rem, 0.35rem + 2.15cqi, 5.25rem);
  --fs-ctrl: clamp(0.875rem, 0.35rem + 0.62cqi, 1.875rem);
  --fs-table-ctl: clamp(0.8125rem, 0.25rem + 0.68cqi, 1.875rem);
  --fs-tag: clamp(0.75rem, 0.22rem + 0.64cqi, 1.75rem);

  --ctl-xs: clamp(1.375rem, 0.35rem + 1.05cqi, 2.625rem);
  --ctl-sm: clamp(1.75rem, 0.55rem + 1.1cqi, 3.125rem);
  --ctl-md: clamp(2.125rem, 0.7rem + 1.25cqi, 3.625rem);
  --ctl-lg: clamp(2.5rem, 0.85rem + 1.45cqi, 4.25rem);

  --sp-1: clamp(4px, 0.3cqi, 10px);
  --sp-2: clamp(7px, 0.55cqi, 18px);
  --sp-3: clamp(10px, 0.8cqi, 26px);
  --sp-4: clamp(14px, 1.05cqi, 34px);
  --sp-5: clamp(18px, 1.3cqi, 42px);
  --screen-gap: clamp(10px, 0.95cqi, 30px);

  width: 100%;
  height: auto;
  display: flex;
  flex-direction: column;
  color: var(--text-1);
  font-size: var(--fs-body);
  background: var(--bg-page);
}

/* 投屏内部通用控件温和缩放，防止 4K 裁切/挤压/占半屏 */
.screen .btn {
  font-size: var(--fs-ctrl);
  min-height: var(--ctl-md);
  height: auto;
  padding: 0.25em 0.85em;
  line-height: 1.25;
}

.screen .btn-sm {
  font-size: var(--fs-ctrl);
  min-height: var(--ctl-sm);
  height: auto;
  padding: 0.2em 0.68em;
  line-height: 1.25;
}

.screen .tag {
  font-size: var(--fs-tag);
  min-height: var(--ctl-xs);
  height: auto;
  padding: 0.14em 0.55em;
  line-height: 1.25;
}

.screen .select,
.screen .input,
.screen :deep(.date-trigger.input) {
  min-height: var(--ctl-sm);
  height: auto;
  font-size: var(--fs-ctrl);
  padding: 0.22em 0.6em;
  line-height: 1.3;
}

/* ==================== 顶部控制栏 ==================== */
.hd-bar {
  flex-shrink: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-4);
  padding: var(--sp-2) var(--screen-gap);
  background: var(--bg-card);
  border-bottom: 1px solid var(--border);
  font-size: var(--fs-ctrl);
}

.hd-left,
.hd-right {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  min-width: 0;
  flex-wrap: wrap;
}

.hd-right {
  justify-content: flex-end;
}

.scope-switcher {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.scope-select {
  width: auto;
  min-width: 8.5em;
}

.scope-meeting-select {
  width: auto;
  min-width: 12em;
  max-width: min(26em, 48cqi);
}

.custom-dates {
  display: flex;
  align-items: center;
  gap: var(--sp-1);
}

:deep(.date-mini) {
  width: 9.5em;
  font-family: var(--font-num);
}

.mode {
  display: flex;
  background: var(--bg-page);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 0.16em;
  gap: 0.16em;
}

.mode-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 0.22em 0.9em;
  min-height: var(--ctl-sm);
  height: auto;
  line-height: 1.25;
  font-size: var(--fs-ctrl);
  color: var(--text-2);
  cursor: pointer;
  border: none;
  background: transparent;
  border-radius: var(--radius-sm);
  white-space: nowrap;
}

.mode-btn.on {
  background: var(--bg-card);
  color: var(--primary);
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.rng {
  font-size: var(--fs-ctrl);
  color: var(--text-3);
  white-space: nowrap;
}

/* 总览抬头与当前范围 */
.screen-hd {
  flex-shrink: 0;
  height: auto;
  padding: var(--sp-2) var(--screen-gap);
  scroll-margin-block-start: var(--screen-shell-height, 56px);
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-3);
}
.screen-hd-main {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  min-width: 0;
}
.screen-hd-extra {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
}
.ov-drill-indicator {
  font-size: clamp(0.75rem, 0.55rem + 0.22cqi, 1.05rem);
  color: var(--primary-active);
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-full);
  padding: 0.2em 0.72em;
  font-weight: 550;
}
.overview-mark {
  display: inline-flex;
  flex: none;
  align-items: flex-end;
  justify-content: center;
  gap: .12em;
  width: 1.75em;
  height: 1.75em;
  padding-block: .38em;
  border-radius: var(--radius);
  color: var(--primary-active);
  background: var(--primary-bg);
}
.overview-mark i { width: .22em; height: 48%; border-radius: .1em; background: currentColor; }
.overview-mark i:nth-child(2) { height: 82%; }
.overview-mark i:nth-child(3) { height: 64%; }
.screen-hd h1 {
  margin: 0;
  flex: none;
  font-size: clamp(1.15rem, 0.88rem + 0.45cqi, 1.85rem);
  color: var(--text-1);
  font-weight: 650;
  letter-spacing: -.015em;
  text-shadow: none;
  line-height: 1.25;
}
.overview-scope {
  min-width: 0;
  padding-inline-start: var(--sp-3);
  border-inline-start: 1px solid var(--border);
  color: var(--text-2);
  font-size: clamp(0.8125rem, 0.6rem + 0.26cqi, 1.2rem);
  overflow-wrap: anywhere;
}
.report-hd-bar {
  width: 100%;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-4);
}

.report-nav-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
  min-width: 0;
  flex: 1 1 auto;
}

.navbtn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: var(--ctl-md);
  height: auto;
  padding: 0.25em 0.8em;
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background: var(--bg-card);
  color: var(--text-1);
  font-size: var(--fs-ctrl);
  line-height: 1.25;
  cursor: pointer;
  transition: 0.15s;
  white-space: nowrap;
}

.navbtn:hover:not([disabled]) {
  border-color: var(--primary);
  color: var(--primary);
}

.navbtn[disabled] {
  opacity: 0.45;
  cursor: not-allowed;
}

.report-title-box {
  display: flex;
  flex-wrap: wrap;
  max-width: 100%;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
}

.report-idx {
  font-size: var(--fs-h3);
  color: var(--primary);
  font-weight: 600;
  white-space: nowrap;
}

.report-sep {
  color: var(--text-4);
  font-size: var(--fs-h3);
}

.report-proj-title {
  font-size: var(--fs-h2) !important;
  max-width: min(24em, 100%);
  line-height: 1.25;
}

.quick-proj-select {
  width: auto;
  min-width: 10em;
  max-width: min(20em, 36cqi);
  margin-left: var(--sp-1);
}

.report-hd-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
  flex-shrink: 0;
}

.present-btn-active {
  color: var(--success-text);
  border-color: var(--success-border);
  background: var(--success-bg);
}

/* ==================== 主内容三栏网格与面板防压扁 ==================== */
.screen-bd {
  height: auto;
  min-height: 0;
  flex: 1 1 auto;
  padding: 0 var(--screen-gap) var(--screen-gap);
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  grid-template-areas: "center" "left" "right";
  gap: var(--screen-gap);
}

.scol {
  display: flex;
  flex-direction: column;
  gap: var(--screen-gap);
  min-height: 0;
  min-width: 0;
}

.scol-l { grid-area: left; width: auto; }
.scol-c { grid-area: center; }
.scol-r { grid-area: right; width: auto; }

.screen-bd > .dpanel:only-child {
  grid-area: 1 / 1 / -1 / -1;
}

.dpanel {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: var(--screen-gap);
  position: relative;
  box-shadow: var(--shadow-1);
  min-height: 0;
  min-width: 0;
}

.dpanel-static {
  flex: 0 0 auto;
}

/* 所有可滚动列表/明细/表格面板在 <1360px height:auto 下使用 flex-basis:auto + 最小高度兜底，
   防止因 flex:1 (flex-basis:0%) 在 125%/150% 缩放下被同排长卡片挤成 0px */
.dpanel-fill {
  display: flex;
  flex-direction: column;
  flex: 1 0 auto;
  min-height: clamp(220px, 28dvh, 460px);
  overflow: hidden;
}

.dpanel-todos,
.dpanel-drill {
  min-height: clamp(280px, 38dvh, 640px);
}

/* 汇报模式左侧「本期汇报」面板：确保即使上方项目信息含 8 位跟进人+90字风险，
   在任何缩放下都不会把 .report-text-area 压成 height:0 */
.dpanel-report-content {
  display: flex;
  flex-direction: column;
  flex: 1 0 auto;
  min-height: clamp(260px, 36dvh, 560px);
  overflow: hidden;
}

/* 里程碑卡片：按视口高度弹性缩放，4K 下不再被 270px 压扁 */
.dpanel-ms {
  display: flex;
  flex-direction: column;
  flex: 0 0 auto;
  max-height: clamp(190px, 28dvh, 520px);
  overflow: hidden;
}

.screen-pager {
  --fs-xs: var(--fs-ctrl);
  --fs-sm: var(--fs-ctrl);
  --ctl-sm: clamp(1.65rem, 0.5rem + 0.95cqi, 2.75rem);
  flex-shrink: 0;
  margin-top: var(--sp-2);
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}

.panel-empty {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  text-align: center;
  color: var(--text-3);
  font-size: var(--fs-sm);
  padding: var(--sp-4) var(--sp-3);
}

.panel-empty-compact {
  padding: var(--sp-3) 0;
}

.t-warning {
  color: var(--warning-text);
}

.drill-proj-name {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35em;
}

/* 汇报模式：事件项目列表表格 */
.report-event-table .col-ev-time {
  width: 17%;
  min-width: 8.8em;
}

.report-event-table .col-ev-source {
  width: 11%;
  min-width: 5.5em;
}

.report-event-table .col-ev-title {
  min-width: 12em;
}

.report-event-table .col-ev-key {
  width: 14%;
  min-width: 7.5em;
}

.report-event-table .col-ev-level {
  width: 7%;
  min-width: 4em;
}

.ev-title-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35em;
}

.ev-title-text {
  font-weight: 500;
  color: var(--text-1);
}

.ev-title-link {
  font-weight: 500;
  color: var(--primary);
}

.ev-title-link:hover {
  text-decoration: underline;
}

.ev-sub-meta {
  margin-top: 0.2em;
  line-height: 1.4;
}

.ev-desc {
  margin-top: 0.2em;
  line-height: 1.45;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

/* ==================== 徽标 ==================== */
.badge {
  display: inline-flex;
  align-items: center;
  min-height: var(--ctl-xs);
  height: auto;
  border-radius: var(--radius-sm);
  font-size: var(--fs-tag);
  padding: 0.14em 0.55em;
  line-height: 1.25;
  background: var(--border-2);
  color: var(--text-2);
  white-space: nowrap;
}

.badge.event-system {
  display: inline-block;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
}

.badge.r {
  background: var(--error-bg);
  color: var(--error-text);
}

.badge.a {
  background: var(--warning-bg);
  color: var(--warning-text);
}

.badge.s {
  background: var(--success-bg);
  color: var(--success-text);
}

/* ==================== 表格（弹性列宽 + 自然换行） ==================== */
.dtable {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--fs-body);
}

.dtable th {
  text-align: left;
  color: var(--text-3);
  font-weight: 500;
  font-size: var(--fs-xs);
  white-space: nowrap;
  padding: 0.45em 0.6em;
  background: var(--bg-card);
  border-bottom: 1px solid var(--border);
  position: sticky;
  top: 0;
  z-index: 1;
}

.dtable td {
  padding: 0.48em 0.6em;
  color: var(--text-1);
  border-bottom: 1px solid var(--border-2);
  vertical-align: middle;
  line-height: 1.45;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.dtable tr:hover td {
  background: var(--bg-hover);
}

.click-tr {
  cursor: pointer;
}

.cell-wrap {
  overflow-wrap: anywhere;
  word-break: break-word;
}

.cell-nowrap {
  white-space: nowrap;
}

/* 汇报模式待办表列宽与行内控件 */
.report-dtable .col-check {
  width: 2.2em;
  text-align: center;
}

.report-select-all span,
.record-rows.report-dtable td.col-check::before {
  display: none;
}
.report-dtable.record-rows .with-select-all,
.report-dtable.record-rows .with-select-all tr,
.report-dtable.record-rows th.col-check {
  display: block;
  width: auto;
  text-align: left;
}
.record-rows .report-select-all {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-1) var(--sp-2);
}
.record-rows .report-select-all span { display: inline; }
.report-dtable.record-rows td.col-check {
  position: absolute;
  top: var(--sp-3);
  left: var(--sp-4);
}
.report-dtable.record-rows td.col-check + td[data-field] {
  padding-inline-start: 2em;
}
.report-dtable.record-rows .inline-select,
.report-dtable.record-rows .inline-input {
  max-width: 100%;
}

.report-dtable .todo-title-col {
  min-width: 10.5em;
}

.report-dtable .col-assignee {
  width: 13%;
  min-width: 6.2em;
}

.report-dtable .col-prio {
  width: 9%;
  min-width: 4.6em;
}

.report-dtable .col-due {
  width: 15%;
  min-width: 8.6em;
}

.report-dtable .col-jira {
  width: 17%;
  min-width: 8.5em;
}

.report-dtable .col-ops {
  width: 14%;
  min-width: 7.5em;
}

.table-checkbox {
  width: 1.05em;
  height: 1.05em;
  vertical-align: middle;
  accent-color: var(--primary);
  cursor: pointer;
}

.row-done {
  opacity: 0.58;
}

/* ==================== 汇报模式：单主阅读区 + 宽明细标签工作区 ==================== */
.screen-report-wrap {
  flex: 1 1 auto;
  min-width: 0;
  padding: var(--screen-gap);
  scroll-margin-block-start: var(--screen-shell-height, 56px);
}

.report-empty-card {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: clamp(240px, 42dvh, 480px);
}

.report-flow {
  display: flex;
  flex-direction: column;
  gap: var(--screen-gap);
  min-width: 0;
}

/* 顶部：控制条与项目标题分离，白底细线无大面积着色 */
.report-header-card {
  padding: 0;
  overflow: hidden;
}

.report-control-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-4);
  padding: var(--sp-2) var(--screen-gap);
  background: var(--bg-page);
  border-bottom: 1px solid var(--border-2);
}

.report-ctrl-left,
.report-ctrl-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
}

.report-index-text {
  font-size: var(--fs-ctrl);
  color: var(--text-3);
  font-weight: 600;
  padding: 0 0.2em;
  white-space: nowrap;
}

.report-identity {
  padding: var(--sp-4) var(--screen-gap);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.report-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-3);
}

.report-title-main {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
}

.report-title-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  flex-shrink: 0;
}

.report-proj-heading {
  margin: 0;
  font-size: var(--fs-h1);
  font-weight: 700;
  color: var(--text-1);
  line-height: 1.26;
  overflow-wrap: anywhere;
}

.report-meta-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1) var(--sp-4);
  font-size: var(--fs-sm);
  color: var(--text-2);
}

.report-meta-item {
  display: inline-flex;
  align-items: center;
  gap: 0.45em;
  min-width: 0;
  flex-wrap: wrap;
}

.report-meta-item .meta-k {
  color: var(--text-3);
  white-space: nowrap;
}

.report-meta-item .meta-v {
  color: var(--text-1);
  font-weight: 500;
}

.sys-chips {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35em;
}

.sys-chip {
  display: inline-flex;
  align-items: center;
  padding: 0.1em 0.5em;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-page);
  color: var(--text-2);
  font-size: var(--fs-tag);
  font-family: var(--font-num);
  line-height: 1.3;
}

/* 跟进人与项目长期风险收为原生 details 折叠资料 */
.report-meta-details {
  margin-top: var(--sp-1);
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}

.report-meta-details > summary {
  list-style: none;
  cursor: pointer;
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-2);
  font-weight: 500;
  user-select: none;
  padding: 0.12em 0;
}

.report-meta-details > summary::before {
  content: var(--disclosure-closed, none);
  display: inline-block;
  color: var(--text-3);
  transition: transform 0.15s ease;
}

.report-meta-details[open] > summary::before {
  transform: rotate(90deg);
}

.report-meta-details > summary:hover {
  color: var(--primary);
}

.report-details-body {
  margin-top: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border-left: 2px solid var(--border);
  background: var(--bg-page);
  border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
}

.report-details-row {
  display: grid;
  grid-template-columns: 6.5em minmax(0, 1fr);
  gap: var(--sp-2);
  align-items: baseline;
}

.report-details-row .meta-k {
  color: var(--text-3);
  font-size: var(--fs-xs);
  white-space: nowrap;
}

.report-details-row .meta-v {
  color: var(--text-1);
  line-height: 1.55;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.report-details-risk {
  color: var(--error-text);
}

/* 第一阅读区：本期进展（去重标题）、风险与协调、会议结论 */
.report-reading-card {
  padding: var(--sp-4) var(--screen-gap);
}

.report-reading-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
}

.report-reading-title {
  margin: 0;
  font-size: var(--fs-h2);
  font-weight: 700;
  color: var(--text-1);
  display: inline-flex;
  align-items: center;
  gap: 0.45em;
  line-height: 1.25;
}

.title-accent {
  width: 0.22em;
  height: 1em;
  border-radius: 2px;
  background: var(--primary);
  flex-shrink: 0;
}

.report-primary-progress {
  margin-bottom: var(--sp-4);
}

.report-progress-text {
  font-size: var(--fs-body);
  color: var(--text-1);
  white-space: pre-wrap;
  line-height: 1.72;
  overflow-wrap: anywhere;
  word-break: break-word;
  max-height: clamp(220px, 36dvh, 520px);
  overflow-y: auto;
}

.report-progress-text.is-empty {
  color: var(--text-3);
  border-left-color: var(--border);
}

.report-secondary-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-3) var(--sp-5);
  padding-top: var(--sp-3);
  border-top: 1px solid var(--border-2);
}

.report-secondary-grid.has-plans-col {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}

.report-secondary-item {
  padding-left: var(--sp-3);
  border-left: 3px solid var(--border);
  min-width: 0;
}

.report-secondary-item.has-plans {
  border-left-color: var(--success);
}

.report-secondary-item.has-risk {
  border-left-color: var(--warning);
}

.report-secondary-item.has-conclusion {
  border-left-color: var(--primary);
}

.report-section-label {
  font-size: var(--fs-xs);
  font-weight: 700;
  color: var(--text-3);
  margin-bottom: var(--sp-1);
}

.report-secondary-text {
  font-size: var(--fs-body);
  color: var(--text-1);
  white-space: pre-wrap;
  line-height: 1.62;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.report-secondary-text.is-empty {
  color: var(--text-3);
}

/* 宽明细工作区（单卡片 + 标签切换） */
.report-workspace-card {
  padding: 0;
  overflow: hidden;
}

.report-tabbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-3);
  padding: 0 var(--screen-gap);
  border-bottom: 1px solid var(--border-2);
  background: var(--bg-card);
}

.report-tabs {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1);
  min-width: 0;
}

.report-tabbar-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-1) 0;
}

.report-tab-btn {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 0.45em;
  border: none;
  border-bottom: 2px solid transparent;
  margin-bottom: -1px;
  background: transparent;
  color: var(--text-2);
  padding: 0.65em 0.9em;
  font-size: var(--fs-body);
  font-weight: 500;
  line-height: 1.3;
  cursor: pointer;
  white-space: nowrap;
  transition: color 0.15s ease, border-color 0.15s ease;
}

.report-tab-btn:hover {
  color: var(--primary);
}

.report-tab-btn:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: -2px;
  border-radius: var(--radius-sm);
}

.report-tab-btn.active,
.report-tab-btn[aria-selected='true'] {
  color: var(--primary);
  font-weight: 700;
  border-bottom-color: var(--primary);
}

.report-tab-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 1.55em;
  padding: 0.06em 0.48em;
  border-radius: 999px;
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  color: var(--text-3);
  font-size: var(--fs-xs);
  font-weight: 600;
  line-height: 1.3;
}

.report-tab-btn.active .report-tab-count,
.report-tab-btn[aria-selected='true'] .report-tab-count {
  background: var(--primary-bg);
  border-color: var(--primary-border);
  color: var(--primary);
}

.report-panel {
  padding: var(--sp-3) var(--screen-gap) var(--screen-gap);
}

.report-panel[hidden] {
  display: none !important;
}

.report-table-wrap {
  width: 100%;
  overflow-x: auto;
  -webkit-overflow-scrolling: touch;
}

.report-panel-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: var(--sp-2);
  font-size: var(--fs-sm);
  color: var(--text-2);
}

.report-panel-metrics {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-4);
}

.report-panel-metrics b {
  color: var(--text-1);
}

.report-panel-metrics .t-success {
  color: var(--success-text);
}

.report-panel-metrics .t-error {
  color: var(--error-text);
}

.ev-time-missing {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4em;
}

.ev-fill-btn {
  min-height: var(--ctl-xs);
  font-size: var(--fs-table-ctl);
  padding: 0.14em 0.55em;
}

/* ==================== 里程碑双列进度卡片 ==================== */
.ms-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-2) var(--sp-4);
}

.ms-card {
  padding: var(--sp-2) var(--sp-1) var(--sp-3);
  border-bottom: 1px solid var(--border-2);
  min-width: 0;
}

.ms-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: var(--sp-2);
}

.ms-nm {
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-1);
  min-width: 0;
}

.ms-meta {
  font-size: var(--fs-xs);
  color: var(--text-3);
  white-space: nowrap;
  flex-shrink: 0;
}

.ms-bar {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.ms-bar .track {
  flex: 1;
  height: clamp(6px, 0.42em, 14px);
  background: var(--border-2);
  border-radius: var(--radius-sm);
  overflow: hidden;
}

.ms-bar .fill {
  display: block;
  height: 100%;
  background: var(--primary);
  border-radius: var(--radius-sm);
}

.ms-bar .fill.fill-danger {
  background: var(--error);
}

.ms-bar .fill.fill-done {
  background: var(--success);
}

.ms-bar .v {
  font-size: var(--fs-xs);
  color: var(--text-2);
  white-space: nowrap;
}

/* ==================== 就地编辑控件 ==================== */
.chk-inline {
  display: inline-flex;
  align-items: center;
  gap: 0.4em;
  font-size: var(--fs-ctrl);
  font-weight: 400;
  color: var(--text-2);
  cursor: pointer;
}

.chk-inline input[type='checkbox'] {
  width: 1em;
  height: 1em;
  accent-color: var(--primary);
}

.title-cell {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35em;
  font-size: var(--fs-body);
}

.title-cell.editable {
  cursor: pointer;
  border-radius: var(--radius-sm);
  padding: 0.15em 0.3em;
  margin: -0.15em -0.3em;
}

.record-rows .title-cell.editable {
  margin-inline: 0;
  padding-inline: 0;
}

.title-cell.editable:hover {
  background: var(--primary-bg);
  color: var(--primary);
}

.todo-block-badge {
  white-space: normal;
  height: auto;
  overflow-wrap: anywhere;
}

.inline-input {
  width: 100%;
  min-height: var(--ctl-sm);
  height: auto;
  padding: 0.2em 0.5em;
  border: 1px solid var(--primary);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  font-size: var(--fs-body);
  outline: none;
}

.inline-select {
  width: 100%;
  min-height: var(--ctl-sm);
  height: auto;
  padding: 0.2em 0.35em;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  font-size: var(--fs-table-ctl);
  color: var(--text-1);
}

.inline-select:focus,
:deep(.inline-date:focus) {
  outline: none;
  border-color: var(--primary);
}

:deep(.inline-date) {
  width: 100%;
  min-width: 8.2em;
  min-height: var(--ctl-sm);
  height: auto;
  padding: 0.2em 0.4em;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  font-family: var(--font-num);
  font-size: var(--fs-table-ctl);
  color: var(--text-1);
}

:deep(.inline-date.is-overdue) {
  color: var(--error);
  border-color: var(--error-border);
}

.op-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.25em 0.65em;
}

.op-btn {
  border: none;
  background: transparent;
  color: var(--primary);
  cursor: pointer;
  font-size: var(--fs-table-ctl);
  padding: 0.15em 0;
  white-space: nowrap;
}

.op-btn:hover:not([disabled]) {
  text-decoration: underline;
}

.op-btn.warn {
  color: var(--warning-text);
}

.op-btn.danger {
  color: var(--error);
}

.op-btn[disabled] {
  color: var(--text-4);
  cursor: not-allowed;
}

.report-jira-cell {
  display: flex;
  align-items: center;
  gap: 0.35em;
  flex-wrap: wrap;
}

.report-dtable .inline-jira-btn,
.report-dtable .inline-jira-retry {
  font-size: var(--fs-table-ctl);
  min-height: var(--ctl-xs);
  padding: 0.15em 0.55em;
  white-space: nowrap;
}

.inline-jira-btn {
  color: var(--primary);
  border-color: var(--primary-border);
  background: var(--bg-card);
}

.inline-jira-btn:hover:not([disabled]) {
  border-color: var(--primary);
  background: var(--primary-bg);
  color: var(--primary);
}


/* ==================== 上期遗留表格 ==================== */
.report-carry-table .col-carry-status {
  width: 11%;
  min-width: 5.5em;
}

.report-carry-table .col-carry-title {
  min-width: 14em;
}

.report-carry-table .col-carry-assignee {
  width: 15%;
  min-width: 6em;
}

.report-carry-table .col-carry-due {
  width: 16%;
  min-width: 7.5em;
}

.carry-title-cell {
  font-weight: 500;
}

/* ==================== 弹窗局部样式 ==================== */
.event-time-summary {
  padding: var(--sp-3);
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
}

.form-label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: 6px;
}

.form-label-row .form-label {
  margin-bottom: 0;
}
.modal-row-wrap {
  flex-wrap: wrap;
}

.modal-row-wrap > .flex-1 {
  min-width: min(100%, 10.5em);
}

.modal-prio-col {
  width: 9.5em;
  flex-shrink: 0;
}

.report-conflict-box {
  padding: var(--sp-3);
  border-radius: var(--radius);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
}

.report-conflict-hd {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
  font-weight: 500;
}

.report-conflict-latest {
  margin-top: var(--sp-2);
  padding-top: var(--sp-2);
  border-top: 1px dashed var(--warning-border);
  color: var(--text-1);
  display: flex;
  flex-direction: column;
  gap: 4px;
  white-space: pre-wrap;
}

/* ==================== 总览模式：统一排版令牌、顶栏核心指标带、三栏自适应与精细滚动 ==================== */
.ov-main,
.ov-loading-wrap {
  --ov-fs-title: clamp(0.9375rem, 0.64rem + 0.34cqi, 1.4rem);
  --ov-fs-item: clamp(0.8125rem, 0.58rem + 0.27cqi, 1.1875rem);
  --ov-fs-sub: clamp(0.75rem, 0.54rem + 0.21cqi, 1.03125rem);
  --ov-fs-num: clamp(0.875rem, 0.6rem + 0.31cqi, 1.28125rem);
  --ov-fs-kpi: clamp(1.35rem, 0.85rem + 0.64cqi, 2.25rem);
  --ov-gap: clamp(10px, 0.82cqi, 22px);
  --ov-pad-y: clamp(11px, 0.82cqi, 20px);
  --ov-pad-x: clamp(12px, 0.92cqi, 22px);
  --ov-risk: color-mix(in srgb, var(--warning) 46%, var(--error));
  --ov-risk-text: color-mix(in srgb, var(--warning-text) 44%, var(--error-text));
  --ov-risk-bg: color-mix(in srgb, var(--warning-bg) 52%, var(--error-bg));
  --ov-risk-border: color-mix(in srgb, var(--warning-border) 50%, var(--error-border));

  flex: 1 1 auto;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: var(--ov-gap);
  font-variant-numeric: tabular-nums;
}

/* 顶部核心指标带（6 卡等宽横向排布，带悬停光晕与按压反馈） */
.ov-kpi-strip {
  flex-shrink: 0;
  padding: 0 var(--screen-gap);
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--ov-gap);
}

.ov-kpi-skeleton {
  min-height: 76px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 8px;
}

.ov-kpi-card {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  justify-content: space-between;
  gap: 2px;
  min-width: 0;
  padding: clamp(9px, 0.7cqi, 16px) clamp(11px, 0.88cqi, 20px);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: linear-gradient(180deg, var(--bg-card) 0%, color-mix(in srgb, var(--bg-card) 82%, var(--primary-bg)) 100%);
  box-shadow: var(--shadow-1);
  text-align: left;
  cursor: pointer;
  color: var(--text-1);
  font-family: inherit;
  font-variant-numeric: tabular-nums;
  transition:
    border-color 0.15s ease,
    box-shadow 0.15s ease,
    background-color 0.15s ease,
    transform 0.12s ease;
}

.ov-kpi-card::after {
  content: '›';
  position: absolute;
  top: clamp(8px, 0.65cqi, 14px);
  right: clamp(10px, 0.8cqi, 16px);
  font-size: var(--ov-fs-title);
  line-height: 1;
  color: var(--text-3);
  transition: color 0.15s ease, transform 0.15s ease;
}

.ov-kpi-card:hover {
  border-color: var(--primary-border);
  box-shadow:
    0 4px 14px color-mix(in srgb, var(--primary) 14%, transparent),
    0 1px 3px color-mix(in srgb, var(--primary) 8%, transparent);
}

.ov-kpi-card:hover::after {
  color: var(--primary);
  transform: translateX(2px);
}

.ov-kpi-card:active {
  transform: translateY(1px);
  box-shadow: inset 0 2px 4px color-mix(in srgb, var(--primary-active) 16%, transparent);
}

.ov-kpi-card.active,
.ov-kpi-card[aria-pressed='true'] {
  border-color: var(--primary);
  background: linear-gradient(180deg, var(--primary-bg) 0%, var(--bg-card) 78%);
  box-shadow:
    0 0 0 1px var(--primary),
    0 4px 12px color-mix(in srgb, var(--primary) 14%, transparent);
}

.ov-kpi-card.active::after,
.ov-kpi-card[aria-pressed='true']::after {
  content: '✓';
  font-size: var(--ov-fs-sub);
  font-weight: 700;
  color: var(--primary);
  transform: none;
}

.ov-kpi-card:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}

.ov-kpi-lbl {
  font-size: var(--ov-fs-sub);
  font-weight: 550;
  color: var(--text-2);
  line-height: 1.3;
  padding-inline-end: 1.2em;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 100%;
}

.ov-kpi-val {
  font-size: var(--ov-fs-kpi);
  font-weight: 700;
  line-height: 1.18;
  color: var(--primary-active);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.ov-kpi-val.is-green {
  color: var(--success-text);
}

.ov-kpi-val.is-orange {
  color: var(--ov-risk-text);
}

.ov-kpi-val.is-amber {
  color: var(--warning-text);
}

.ov-kpi-val.is-red {
  color: var(--error-text);
}

.ov-kpi-slash {
  font-size: 0.64em;
  font-weight: 550;
  color: var(--text-3);
}

.ov-kpi-sub {
  font-size: var(--ov-fs-sub);
  color: var(--text-3);
  line-height: 1.32;
  white-space: normal;
  overflow-wrap: anywhere;
  max-width: 100%;
}

/* 刷新失败保留上次成功结果提示条 & 首次加载失败显式重试面板 */
.ov-stale-banner {
  flex-shrink: 0;
  margin: var(--sp-2) var(--screen-gap) 0;
  padding: 0.52em 0.9em;
  border-radius: var(--radius);
  border: 1px solid var(--warning-border);
  background: var(--warning-bg);
  color: var(--text-1);
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 14px;
  font-size: clamp(0.8125rem, 0.58rem + 0.25cqi, 1.125rem);
}

.ov-stale-banner-main {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.ov-stale-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--warning);
  flex-shrink: 0;
}

.ov-stale-text {
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.ov-stale-text b {
  color: var(--warning-text);
  font-weight: 650;
}

.ov-stale-reason {
  color: var(--text-2);
}

.ov-error-wrap {
  flex: 1 1 auto;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: clamp(24px, 4dvh, 56px) var(--screen-gap);
}

.ov-error-card {
  width: min(480px, 100%);
  padding: clamp(22px, 2.2cqi, 36px);
  border-radius: var(--radius-lg);
  border: 1px solid var(--error-border);
  background: var(--bg-card);
  box-shadow: var(--shadow-2);
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 10px;
}

.ov-error-dot {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: var(--error);
  box-shadow: 0 0 0 5px var(--error-bg);
}

.ov-error-title {
  margin: 4px 0 0;
  font-size: clamp(1.05rem, 0.78rem + 0.38cqi, 1.5rem);
  font-weight: 650;
  color: var(--text-1);
}

.ov-error-desc {
  margin: 0;
  font-size: clamp(0.875rem, 0.65rem + 0.26cqi, 1.1875rem);
  color: var(--error-text);
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.ov-error-hint {
  margin: 0;
  font-size: clamp(0.78rem, 0.58rem + 0.22cqi, 1.05rem);
  color: var(--text-3);
  line-height: 1.5;
}

.ov-error-actions {
  margin-top: 6px;
  display: flex;
  gap: 10px;
}

/* 总览三栏主网格与卡片面板 */
.ov-grid.screen-bd {
  gap: var(--ov-gap);
  padding: 0 var(--screen-gap) var(--screen-gap);
  align-items: stretch;
}

.ov-grid .scol {
  gap: var(--ov-gap);
}

/* The overview overrides the shared screen-bd flex layout with a grid.
   Its columns already get a native grid gap even on Chrome 80. */
.no-flex-gap .ov-grid.screen-bd > .scol {
  margin-right: 0;
}

.ov-panel {
  min-width: 0;
  min-height: 0;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  box-shadow: var(--shadow-1);
  padding: var(--ov-pad-y) var(--ov-pad-x);
  display: flex;
  flex-direction: column;
}

.ov-panel-static {
  flex: 0 0 auto;
}

.ov-panel-grow {
  flex: 1 1 auto;
}

/* 无数据空态压缩：零留白，不撑高面板 */
.ov-panel.is-empty {
  flex: 0 0 auto !important;
  min-height: 0 !important;
}

.ov-empty-line {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0.45em 0.7em;
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px dashed var(--border);
  color: var(--text-3);
  font-size: var(--ov-fs-sub);
  line-height: 1.35;
}

.ov-empty-line::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--border);
  flex-shrink: 0;
}

.ov-panel-drill {
  flex: 1 1 auto;
  min-height: clamp(280px, 46dvh, 680px);
}

.ov-head {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: clamp(8px, 0.6cqi, 14px);
}

.ov-panel.is-empty .ov-head {
  margin-bottom: 6px;
}

.ov-head-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.ov-title {
  margin: 0;
  display: inline-flex;
  align-items: center;
  gap: 0.45em;
  font-size: var(--ov-fs-title);
  font-weight: 650;
  line-height: 1.35;
  color: var(--text-1);
  min-width: 0;
}

.ov-title::before {
  content: '';
  width: 4px;
  height: 1.02em;
  border-radius: var(--radius-full);
  background: var(--primary);
  flex-shrink: 0;
}

.no-flex-gap .ov-title::before {
  margin-right: 0.45em;
}

.ov-title.is-risk::before {
  background: var(--ov-risk);
}

.ov-title.is-danger::before {
  background: var(--error);
}

.ov-title.is-warn::before {
  background: var(--warning);
}

.ov-note {
  font-size: var(--ov-fs-sub);
  color: var(--text-3);
  white-space: nowrap;
  flex-shrink: 0;
}

.ov-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0.16em 0.62em;
  border-radius: var(--radius);
  background: var(--primary-bg);
  color: var(--primary-active);
  font-size: var(--ov-fs-sub);
  font-weight: 600;
  line-height: 1.3;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}

.ov-badge.is-danger {
  background: var(--error-bg);
  color: var(--error-text);
}

.ov-badge.is-warn {
  background: var(--warning-bg);
  color: var(--warning-text);
}

.ov-link-btn {
  border: 1px solid transparent;
  background: var(--bg-page);
  color: var(--primary);
  border-radius: var(--radius);
  padding: 0.16em 0.58em;
  font-size: var(--ov-fs-sub);
  font-weight: 550;
  line-height: 1.3;
  cursor: pointer;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
  transition: background-color 0.14s ease, border-color 0.14s ease, transform 0.12s ease;
}

.ov-link-btn:hover,
.ov-link-btn.active {
  background: var(--primary-bg);
  border-color: var(--primary-border);
  color: var(--primary-active);
}

.ov-link-btn:active {
  transform: translateY(1px);
}

/* 精细独立滚动容器（overscroll-behavior: contain，右栏/中栏/左栏完全统一） */
.u-scroll {
  overflow-y: auto;
  overflow-x: hidden;
  overscroll-behavior: contain;
  scrollbar-gutter: stable;
  scrollbar-width: thin;
  scrollbar-color: var(--primary-border) transparent;
}

.u-scroll::-webkit-scrollbar {
  width: 6px;
  height: 6px;
}

.u-scroll::-webkit-scrollbar-track {
  background: transparent;
}

.u-scroll::-webkit-scrollbar-thumb {
  background: color-mix(in srgb, var(--text-3) 42%, var(--primary-border));
  border-radius: var(--radius-full);
}

.u-scroll::-webkit-scrollbar-thumb:hover {
  background: var(--primary);
}

.u-list {
  flex: 1 1 auto;
  min-height: 0;
  max-height: clamp(190px, 27dvh, 295px);
  margin-inline: -4px;
  padding-inline: 4px;
}

/* 统一列表行排版层级：序号、姓名/标题、所属项目副标题、进度条、右侧数字徽标 */
.u-row {
  width: 100%;
  display: flex;
  align-items: center;
  gap: clamp(8px, 0.62cqi, 13px);
  padding: clamp(7px, 0.55cqi, 11px) 6px;
  min-height: clamp(44px, 3.2cqi, 60px);
  border: 0;
  border-bottom: 1px solid var(--border-2);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-1);
  text-align: left;
  text-decoration: none;
  font-family: inherit;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  transition:
    background-color 0.14s ease,
    box-shadow 0.14s ease,
    transform 0.12s ease;
}

.u-row-bar {
  min-height: clamp(40px, 2.85cqi, 54px);
  font-size: var(--ov-fs-item);
}

.u-row:last-child {
  border-bottom-color: transparent;
}

.u-row::after {
  content: '›';
  flex-shrink: 0;
  font-size: calc(var(--ov-fs-item) * 1.2);
  line-height: 1;
  color: var(--text-3);
  transition: color 0.14s ease, transform 0.14s ease;
}

.u-row:hover {
  background: color-mix(in srgb, var(--primary-bg) 68%, var(--bg-card));
}

.u-row:hover::after {
  color: var(--primary);
  transform: translateX(1px);
}

.u-row:active {
  transform: translateY(1px);
  background: var(--primary-bg);
}

.u-row.active,
.u-row[aria-pressed='true'] {
  background: var(--primary-bg);
  box-shadow: inset 0 0 0 1px var(--primary-border);
}

.u-row:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: -2px;
}

.u-num {
  flex-shrink: 0;
  min-width: 1.85em;
  padding: 0.12em 0.3em;
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  color: var(--text-2);
  font-size: var(--ov-fs-sub);
  font-weight: 600;
  line-height: 1.3;
  text-align: center;
  font-variant-numeric: tabular-nums;
}

.u-num.is-top {
  background: var(--primary-bg);
  color: var(--primary-active);
}

.u-who {
  width: 34%;
  min-width: 0;
  flex-shrink: 1;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: var(--ov-fs-item);
  font-weight: 550;
  line-height: 1.35;
  color: var(--text-1);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.u-who-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.u-inline-alert {
  flex-shrink: 0;
  padding: 0.05em 0.36em;
  border-radius: var(--radius-sm);
  background: var(--error-bg);
  color: var(--error-text);
  font-size: calc(var(--ov-fs-sub) * 0.92);
  font-weight: 600;
  line-height: 1.25;
}

.u-bar {
  flex: 1 1 auto;
  min-width: 1.8em;
  height: clamp(6px, 0.45cqi, 9px);
  border-radius: var(--radius-full);
  background: var(--border-2);
  overflow: hidden;
}

.u-bar i {
  display: block;
  height: 100%;
  border-radius: var(--radius-full);
  background: var(--primary);
  transition: width 0.22s ease;
}

.u-bar i.is-green {
  background: var(--success);
}

.u-bar i.is-amber {
  background: var(--warning);
}

.u-bar i.is-orange {
  background: var(--ov-risk);
}

.u-bar i.is-red {
  background: var(--error);
}

.u-txt {
  display: grid;
  min-width: 0;
  flex: 1 1 auto;
  gap: 2px;
}

.u-txt strong {
  font-size: var(--ov-fs-item);
  font-weight: 550;
  line-height: 1.35;
  color: var(--text-1);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.u-txt small {
  font-size: var(--ov-fs-sub);
  font-weight: 400;
  line-height: 1.35;
  color: var(--text-2);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.u-qty {
  flex-shrink: 0;
  min-width: 3.5em;
  display: inline-flex;
  align-items: baseline;
  justify-content: flex-end;
  gap: 3px;
  text-align: right;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.u-qty b {
  font-size: var(--ov-fs-num);
  font-weight: 650;
  line-height: 1.25;
  color: var(--text-1);
}

.u-qty small {
  font-size: var(--ov-fs-sub);
  font-weight: 400;
  color: var(--text-3);
}

.u-pill {
  flex-shrink: 0;
  display: inline-flex;
  align-items: baseline;
  gap: 3px;
  padding: 0.2em 0.58em;
  border-radius: var(--radius);
  background: var(--bg-page);
  color: var(--text-2);
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.u-pill b {
  font-size: var(--ov-fs-num);
  font-weight: 650;
  line-height: 1.2;
}

.u-pill small {
  font-size: var(--ov-fs-sub);
  font-weight: 400;
  color: inherit;
}

.u-pill.is-danger {
  background: var(--error-bg);
  color: var(--error-text);
}

.u-pill.is-warn {
  background: var(--warning-bg);
  color: var(--warning-text);
}

.u-pill.is-info {
  background: var(--primary-bg);
  color: var(--primary-active);
}

/* 健康状态标签与事项类型短签 */
.u-health-tag {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 0.14em 0.52em;
  border-radius: var(--radius-sm);
  font-size: var(--ov-fs-sub);
  font-weight: 600;
  line-height: 1.3;
  white-space: nowrap;
}

.u-health-tag.health-normal {
  background: var(--success-bg);
  color: var(--success-text);
  border: 1px solid var(--success-border);
}

.u-health-tag.health-attention {
  background: var(--warning-bg);
  color: var(--warning-text);
  border: 1px solid var(--warning-border);
}

.u-health-tag.health-risk {
  background: var(--ov-risk-bg);
  color: var(--ov-risk-text);
  border: 1px solid var(--ov-risk-border);
}

.u-health-tag.health-severe {
  background: var(--error-bg);
  color: var(--error-text);
  border: 1px solid var(--error-border);
}

.u-kind-tag {
  display: inline-block;
  vertical-align: baseline;
  margin-inline-end: 5px;
  padding: 0.08em 0.44em;
  border-radius: var(--radius-sm);
  font-size: calc(var(--ov-fs-sub) * 0.94);
  font-weight: 550;
  line-height: 1.25;
  background: var(--bg-page);
  color: var(--text-2);
}

.u-kind-tag.is-short-fix {
  background: var(--primary-bg);
  color: var(--primary-active);
}

.u-kind-tag.is-long-fix {
  background: var(--warning-bg);
  color: var(--warning-text);
}

/* 左栏：项目健康分布四态比例条与可点击行 */
.health-prop-bar {
  display: flex;
  width: 100%;
  height: clamp(7px, 0.52cqi, 10px);
  border-radius: var(--radius-full);
  background: var(--border-2);
  overflow: hidden;
  gap: 2px;
  margin-bottom: clamp(8px, 0.6cqi, 12px);
}

.health-prop-bar i {
  display: block;
  height: 100%;
  min-width: 4px;
}

.health-prop-bar .seg-normal { background: var(--success); }
.health-prop-bar .seg-attention { background: var(--warning); }
.health-prop-bar .seg-risk { background: var(--ov-risk); }
.health-prop-bar .seg-severe { background: var(--error); }

.health-list {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.health-row,
.rem-row {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0.34em 0.48em;
  border: 1px solid transparent;
  border-radius: var(--radius);
  background: transparent;
  color: var(--text-1);
  font-family: inherit;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  text-align: left;
  transition:
    background-color 0.14s ease,
    border-color 0.14s ease,
    transform 0.12s ease;
}

.health-row:hover,
.rem-row:hover {
  background: var(--bg-page);
  border-color: var(--primary-border);
}

.health-row:active,
.rem-row:active {
  transform: translateY(1px);
}

.health-row.active,
.rem-row.active {
  background: var(--primary-bg);
  border-color: var(--primary);
}

.health-row:focus-visible,
.rem-row:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: -1px;
}

.health-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}

.health-dot.is-normal { background: var(--success); }
.health-dot.is-attention { background: var(--warning); }
.health-dot.is-risk { background: var(--ov-risk); }
.health-dot.is-severe { background: var(--error); }

.health-name,
.rem-lbl {
  font-size: var(--ov-fs-item);
  font-weight: 550;
  color: var(--text-1);
  white-space: nowrap;
  flex-shrink: 0;
}

.health-row .u-qty,
.rem-row .u-qty {
  min-width: 4.5em;
}

/* 左栏：事件整改概览 */
.rem-box {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.rem-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 4px 10px;
  margin-top: 4px;
  padding-top: 7px;
  border-top: 1px solid var(--border-2);
  font-size: var(--ov-fs-sub);
  color: var(--text-2);
}

.rem-foot b {
  color: var(--text-1);
  font-weight: 650;
}

.is-danger-text {
  color: var(--error-text) !important;
  font-weight: 600;
}

.is-warn-text {
  color: var(--warning-text) !important;
  font-weight: 600;
}

/* 中栏下钻明细面板与表格 */
.ov-drill-head {
  flex-shrink: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  margin-bottom: 10px;
  scroll-margin-block-start: var(--screen-shell-height, 56px);
}

.ov-drill-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.ov-drill-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.ov-seg-pills {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background: var(--bg-page);
}

.ov-seg-btn {
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-2);
  font-size: var(--ov-fs-sub);
  font-weight: 500;
  padding: 0.24em 0.65em;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.ov-seg-btn:hover {
  color: var(--primary);
}

.ov-seg-btn.on {
  background: var(--bg-card);
  color: var(--primary-active);
  font-weight: 650;
  box-shadow: var(--shadow-1);
}

.ov-drill-body {
  flex: 1 1 auto;
  min-height: 0;
  container-type: inline-size;
  overflow-x: auto;
  max-height: clamp(300px, 56dvh, 720px);
}

.ov-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--ov-fs-item);
  font-variant-numeric: tabular-nums;
}

.ov-table th {
  position: sticky;
  top: 0;
  z-index: 1;
  text-align: left;
  padding: 0.52em 0.62em;
  background: var(--bg-page);
  color: var(--text-2);
  font-size: var(--ov-fs-sub);
  font-weight: 600;
  white-space: nowrap;
  border-bottom: 1px solid var(--border);
}

.ov-table td {
  padding: 0.54em 0.62em;
  border-bottom: 1px solid var(--border-2);
  color: var(--text-1);
  vertical-align: middle;
  line-height: 1.4;
}

.ov-table tbody tr:hover td {
  background: color-mix(in srgb, var(--primary-bg) 55%, var(--bg-card));
}

.ov-cell-strong {
  font-weight: 550;
  color: var(--text-1);
}

.ov-cell-sub {
  font-size: var(--ov-fs-sub);
  color: var(--text-2);
}

.ov-cell-block {
  margin-top: 2px;
  font-size: var(--ov-fs-sub);
  color: var(--warning-text);
}

.ov-num {
  font-variant-numeric: tabular-nums;
}

.ov-sep {
  margin-inline: 2px;
  color: var(--text-4);
}

.ov-table-links {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.ov-row-link {
  border: 0;
  background: transparent;
  padding: 0;
  color: var(--primary);
  font-size: var(--ov-fs-sub);
  font-weight: 550;
  text-decoration: none;
  cursor: pointer;
}

.ov-row-link:hover {
  text-decoration: underline;
  text-underline-offset: 2px;
}

.ov-st-cell {
  display: inline-flex;
  max-width: 100%;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
}

.ov-table .col-p-name { min-width: 9em; }
.ov-table .col-p-health { width: 10%; min-width: 4.4em; }
.ov-table .col-p-reason { min-width: 10em; }
.ov-table .col-p-owner { width: 11%; min-width: 4.8em; }
.ov-table .col-p-rate { width: 15%; min-width: 6.5em; }
.ov-table .col-p-nums { width: 14%; min-width: 6.2em; }
.ov-table .col-p-ops { width: 12%; min-width: 5.5em; }

.ov-table .col-w-title { min-width: 11em; }
.ov-table .col-w-kind { width: 12%; min-width: 5.4em; }
.ov-table .col-w-proj { width: 18%; min-width: 7em; }
.ov-table .col-w-who { width: 12%; min-width: 4.8em; }
.ov-table .col-w-due { width: 14%; min-width: 6.6em; }
.ov-table .col-w-st { width: 16%; min-width: 6.4em; }

/* The centre column can be narrower than a tablet even on a wide display. */
@container (max-width: 48em) {
  .ov-table, .ov-table tbody { display: block; }
  .ov-table thead {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
  .ov-table .click-tr {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    gap: 0.45em 0.8em;
    padding: 0.85em;
    border-bottom: 1px solid var(--border-2);
  }
  .ov-table .click-tr td {
    padding: 0;
    border: 0;
    white-space: normal;
    overflow-wrap: anywhere;
  }
  .ov-table .click-tr td:nth-child(3) {
    grid-column: 1 / -1;
  }
  .ov-table .click-tr td:nth-child(3):empty { display: none; }
  .ov-table [data-label]::before {
    content: attr(data-label);
    margin-right: 0.5em;
    color: var(--text-2);
    font-size: var(--ov-fs-sub);
  }
  .ov-table .ov-table-links { gap: 1.2em; }
  .ov-table .ov-row-link { padding-block: 0.3em; }
}

.ov-table-empty {
  text-align: center;
  padding: 1.8em 1em !important;
  color: var(--text-3) !important;
  font-size: var(--ov-fs-sub);
}

/* ==================== 容器与视口断点（覆盖 1366×768、1440×900、1920×1080、2560×1440 及 80%~125% 缩放） ==================== */
@container (min-width: 600px) {
  .ov-kpi-strip {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@container (min-width: 760px) {
  .screen-bd {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    grid-template-areas: "center center" "left right";
  }
}

/* 920px 容器宽度以上启用标准顶栏 6 指标卡 + 左中右三栏布局（兼容 1366×768 在 100% 与 125% 缩放下带侧栏展示） */
@container (min-width: 920px) {
  .ov-kpi-strip {
    grid-template-columns: repeat(6, minmax(0, 1fr));
  }

  .ov-grid.screen-bd {
    grid-template-columns: minmax(0, 1.02fr) minmax(0, 1.44fr) minmax(0, 1.08fr);
    grid-template-areas: "left center right";
  }
}

/* 九块总览共享剩余高度。小窗口或高缩放下保留页面滚动，不裁切表头或操作项。 */
@media (min-height: 700px) {
  @container (min-width: 920px) {
    .screen:not(.is-report) {
      height: calc(100dvh - var(--screen-shell-height, 56px));
    }

    .ov-main,
    .ov-loading-wrap {
      flex: 1 1 0%;
      min-height: 455px;
    }

    .ov-grid.screen-bd {
      flex: 1 1 0%;
      grid-template-rows: minmax(0, 1fr);
      min-height: 0;
    }

    .ov-grid .scol {
      overflow-y: auto;
      overflow-x: hidden;
      overscroll-behavior: contain;
    }

    .ov-grid .ov-panel:not(.is-empty) {
      flex: 1 1 0%;
      min-height: 0;
      overflow: auto;
      scrollbar-width: thin;
    }

    .health-list, .rem-box {
      flex: 1;
      justify-content: space-evenly;
    }

    .ov-panel-grow:not(.is-empty) .u-list, .ov-drill-body {
      flex: 1 1 0%;
      max-height: none;
    }
  }
}

@media (min-height: 700px) and (max-height: 879px) {
  @container (min-width: 920px) {
    .screen:not(.is-report) {
      --screen-gap: 9px;
    }
    .ov-main {
      --ov-gap: 8px;
      --ov-pad-y: 8px;
    }
    .screen-hd, .screen:not(.is-report) .hd-bar {
      padding-block: 5px;
    }
    .ov-kpi-card {
      padding-block: 6px;
    }
    .ov-head, .health-prop-bar {
      margin-bottom: 4px;
    }
    .health-list {
      gap: 1px;
    }
    .health-row, .rem-row {
      padding-block: 2px;
    }
    .u-row {
      padding-block: 2px;
      min-height: 36px;
    }
  }
}

@container (max-width: 860px) {
  .report-secondary-grid,
  .report-secondary-grid.has-plans-col {
    grid-template-columns: minmax(0, 1fr);
    gap: var(--sp-3);
  }

  .report-details-row {
    grid-template-columns: minmax(0, 1fr);
    gap: 0.2em;
  }

  .ms-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@container (max-width: 655px) {
  .ms-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (prefers-reduced-motion: reduce) {
  .ov-kpi-card,
  .ov-kpi-card::after,
  .u-row,
  .u-row::after,
  .u-bar i,
  .health-row,
  .rem-row,
  .ov-link-btn {
    transition: none !important;
    transform: none !important;
  }
}

.ov-accordion-item {
  display: flex;
  flex-direction: column;
}
.u-row-btn {
  width: 100%;
  border: 0;
  background: transparent;
  text-align: left;
  font: inherit;
  cursor: pointer;
}
.ov-caret {
  display: inline-block;
  width: 14px;
  color: var(--text-3);
}
.ov-row-inline-drawer {
  margin: 2px 6px 6px;
  padding: 8px 10px;
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background: var(--bg-card);
  font-size: var(--fs-xs);
}
.ov-drawer-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}
.ov-inline-expand-tr td.ov-inline-expand-td {
  padding: 8px 14px;
  background: var(--bg-page);
}
.ov-inline-task-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.ov-inline-task-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: var(--fs-xs);
}
.ov-inline-task-title {
  flex: 1 1 160px;
  min-width: 0;
  color: var(--text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ov-work-expand-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}

/* ==================== 会议 OPS 投屏清晰度重构样式（Chrome 80+ 兼容） ==================== */
.screen-hero-main {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-4);
  flex-wrap: wrap;
}
.screen-hero-left {
  flex: 1 1 360px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.screen-kpi-pills {
  display: flex;
  align-items: stretch;
  gap: 10px;
  flex-wrap: wrap;
}
.skpi-card {
  min-width: 108px;
  padding: 8px 14px;
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background: var(--bg-page);
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.skpi-card.is-primary {
  border-color: var(--primary-border);
  background: var(--primary-bg);
}
.skpi-card.is-danger {
  border-color: var(--error-border, #fecaca);
  background: var(--error-bg, #fef2f2);
}
.skpi-card.is-warn {
  border-color: var(--warning-border, #fde68a);
  background: var(--warning-bg, #fffbeb);
}
.skpi-lbl {
  font-size: 12px;
  color: var(--text-3);
  font-weight: 500;
}
.skpi-val {
  font-size: 18px;
  line-height: 1.25;
  color: var(--text-1);
  font-weight: 700;
}
.skpi-card.is-primary .skpi-val {
  color: var(--primary-active, var(--primary));
}
.skpi-card.is-danger .skpi-val {
  color: var(--error-text, var(--error));
}
.skpi-card.is-warn .skpi-val {
  color: var(--warning-text, var(--warning));
}
.skpi-val small {
  font-size: 12px;
  font-weight: 500;
  margin-left: 3px;
}
.skpi-sep {
  margin: 0 3px;
  color: var(--text-3);
}
.screen-extras-drawer {
  margin-top: var(--sp-2);
  padding: var(--sp-3);
  border-radius: var(--radius);
  border: 1px solid var(--border-2);
  background: var(--bg-page);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.screen-narrative-empty-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px var(--screen-gap);
  border-style: dashed;
}
.screen-narrative-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-3);
}
.sn-card {
  padding: 12px 14px;
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  border-left: 4px solid var(--border);
}
.sn-card.is-progress {
  border-left-color: var(--primary);
}
.sn-card.is-plans {
  border-left-color: var(--success);
}
.sn-card.is-risk {
  border-left-color: var(--error);
  background: var(--error-bg, #fff7f7);
}
.sn-card.is-conclusion {
  border-left-color: var(--primary-active, var(--primary));
  background: var(--primary-bg);
}
.sn-label {
  font-size: 12px;
  font-weight: 700;
  color: var(--text-2);
  margin-bottom: 6px;
}
.sn-text {
  font-size: var(--fs-body);
  color: var(--text-1);
  line-height: 1.68;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

/* 事件投屏聚焦舞台 */
.proj-ev-stage {
  padding: var(--sp-4) var(--screen-gap);
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}
.proj-ev-switcher {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.proj-ev-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 12px;
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background: var(--bg-page);
  color: var(--text-1);
  font-size: var(--fs-sm);
  cursor: pointer;
  transition: border-color 0.14s, background 0.14s, box-shadow 0.14s;
}
.proj-ev-tab:hover {
  border-color: var(--primary);
  background: var(--primary-bg);
}
.proj-ev-tab.active {
  border-color: var(--primary);
  background: var(--primary-bg);
  box-shadow: 0 0 0 2px rgba(22, 119, 255, 0.16);
}
.proj-ev-spotlight {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}
.proj-ev-hero {
  padding: 16px 18px;
  border-radius: var(--radius-lg, var(--radius));
  border: 1px solid var(--border);
  background: var(--bg-page);
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.proj-ev-hero-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.proj-ev-hero-id {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.proj-ev-code {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  color: var(--text-1);
  line-height: 1.25;
}
.proj-ev-hero-right {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.proj-ev-progress-box {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 5px 12px;
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background: var(--bg-card);
}
.proj-ev-facts {
  display: flex;
  align-items: center;
  gap: 10px 24px;
  flex-wrap: wrap;
  font-size: var(--fs-sm);
  color: var(--text-1);
}
.proj-ev-facts .meta-k {
  font-style: normal;
  color: var(--text-3);
  margin-right: 6px;
}
.proj-ev-handle {
  padding: 10px 14px;
  border-radius: var(--radius);
  border: 1px solid var(--border-2);
  background: var(--bg-card);
}
.proj-ev-sub-lbl {
  font-size: 12px;
  font-weight: 700;
  color: var(--text-3);
  margin-bottom: 4px;
}
.proj-ev-handle-text {
  font-size: var(--fs-sm);
  color: var(--text-1);
  line-height: 1.65;
  white-space: pre-wrap;
}
.proj-ev-plans {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}
.proj-plan-block {
  border-radius: var(--radius-lg, var(--radius));
  border: 1px solid var(--border);
  border-left: 4px solid var(--border);
  background: var(--bg-card);
  overflow: hidden;
}
.proj-plan-block.is-short {
  border-left-color: var(--warning);
}
.proj-plan-block.is-long {
  border-left-color: var(--primary);
}
.proj-plan-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 12px 16px;
  background: var(--bg-page);
  border-bottom: 1px solid var(--border-2);
}
.proj-plan-pill {
  display: inline-flex;
  align-items: center;
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 700;
}
.proj-plan-pill.is-short {
  background: var(--warning-bg, #fffbeb);
  color: var(--warning-text, #b45309);
  border: 1px solid var(--warning-border, #fde68a);
}
.proj-plan-pill.is-long {
  background: var(--primary-bg);
  color: var(--primary-active, var(--primary));
  border: 1px solid var(--primary-border);
}
.proj-plan-summary {
  padding: 10px 16px;
  font-size: var(--fs-sm);
  color: var(--text-2);
  background: var(--bg-card);
  border-bottom: 1px solid var(--border-2);
  white-space: pre-wrap;
  line-height: 1.6;
}
.proj-plan-table-wrap {
  overflow-x: auto;
}
.proj-plan-table th,
.proj-plan-table td {
  padding: 11px 14px;
  font-size: var(--fs-body);
}
.proj-plan-table tr.row-overdue td {
  background: rgba(239, 68, 68, 0.04);
}
.proj-seq-cell {
  font-weight: 700;
  color: var(--text-2);
}
.proj-task-title {
  font-weight: 600;
  color: var(--text-1);
  line-height: 1.5;
}
.proj-task-block {
  margin-top: 4px;
  font-size: 12px;
  color: var(--error-text, var(--error));
}
.proj-plan-empty {
  padding: 18px 16px;
  text-align: center;
  color: var(--text-3);
  font-size: var(--fs-sm);
}
@media (max-width: 960px) {
  .screen-narrative-grid {
    grid-template-columns: 1fr;
  }
}
</style>
