<script setup lang="ts">
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { confirmLinkedCompletion } from '@/stores/jiraCompletion'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, RouterLink, useRoute, useRouter } from 'vue-router'
import { api, apiRequest, ApiError } from '@/api/client'
import type { ListRead } from '@/api/listReads'
import type {
  GroupKind,
  Meeting,
  MeetingProject,
  MeetingReport,
  Milestone,
  Project,
  ProjectEvent,
  StatsSummary,
  Todo,
  TodoPriority
} from '@/api/types'
import AppModal from '@/components/AppModal.vue'
import MeetingEventList from '../meetings/MeetingEventList.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import JiraSyncModal from '@/components/JiraSyncModal.vue'
import ProgressBar from '@/components/ProgressBar.vue'
import { useClientPagination } from '@/composables/useClientPagination'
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
  syncStateMeta,
  toDatetimeLocalInput,
  toIsoWithLocalOffset,
  todayStr,
  todoStatusMeta
} from '@/utils/format'
import {
  canRetryJiraTodo,
  formatJiraActionLabel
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
  | 'proj_active'
  | 'proj_not_started'
  | 'proj_completed'
  | 'proj_paused'
  | 'proj_events'
  | 'open'
  | 'done'
  | 'overdue'
  | 'blocked'
  | 'nojira'
  | 'assignee'

interface ScreenProjectView {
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

function readProjects(readMode: ListRead) {
  const range = eventRange.value
  return range
    ? apiRequest<Project[]>('/api/projects', {
        query: { event_start_date: range.start_date, event_end_date: range.end_date }
      })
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

// 总览下钻与跟进人筛选
const drillType = ref<DrillType>(null)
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

// 倒计时状态
const remainingSeconds = ref(600)
const countdownPaused = ref(false)
let countdownTimer: ReturnType<typeof setInterval> | null = null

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
        start_date: mp.start_date,
        end_date: mp.end_date,
        risk: mp.risk || '',
        version: mp.version,
        milestones,
        todos: mTodos,
        stats: computeStatsForTodos(mTodos),
        minutes: mp.minutes || 10,
        report: mp.report || { progress: '', risk: '', conclusion: '', submitted: false }
      }
    })
  }

  // all / active / custom scope
  const candidateProjs =
    scopeType.value === 'all'
      ? rawProjects.value.filter((p) => !p.deleted)
      : rawProjects.value.filter((p) => !p.deleted && p.status === 'active')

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
      if (pTodos.length === 0 && !projOverlaps && !eventOverlaps) continue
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
      start_date: p.start_date,
      end_date: p.end_date,
      risk: p.risk || '',
      version: p.version,
      milestones,
      todos: pTodos,
      stats: computeStatsForTodos(pTodos),
      minutes: 10,
      report: { progress: '', risk: p.risk || '', conclusion: '', submitted: false }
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

// ==================== 3. 总览模式聚合计算 ====================
interface TodoWithProject {
  todo: Todo
  project: ScreenProjectView
}

const standardScopeProjects = computed(() =>
  scopeProjects.value.filter((p) => !isEventProject(p))
)

const eventScopeProjects = computed(() =>
  scopeProjects.value.filter((p) => isEventProject(p))
)

const projectStatusDist = computed(() => {
  let active = 0
  let notStarted = 0
  let completed = 0
  let paused = 0
  for (const p of standardScopeProjects.value) {
    if (p.status === 'active') active += 1
    else if (p.status === 'not_started') notStarted += 1
    else if (p.status === 'completed') completed += 1
    else if (p.status === 'paused') paused += 1
  }
  return {
    active,
    not_started: notStarted,
    completed,
    paused,
    events: eventScopeProjects.value.length
  }
})

const eventOverview = computed(() => {
  let eventCount = 0
  let lastEventAt: string | null = null
  for (const p of eventScopeProjects.value) {
    eventCount += p.event_count || 0
    if (p.last_occurred_at && (!lastEventAt || p.last_occurred_at > lastEventAt)) {
      lastEventAt = p.last_occurred_at
    }
  }
  return {
    projectCount: eventScopeProjects.value.length,
    eventCount,
    lastEventAt
  }
})

const allScopedTodos = computed<TodoWithProject[]>(() => {
  const list: TodoWithProject[] = []
  for (const p of standardScopeProjects.value) {
    for (const t of p.todos) {
      list.push({ todo: t, project: p })
    }
  }
  return list
})

const overviewKpi = computed(() => {
  let open = 0
  let done = 0
  let overdue = 0
  let blocked = 0
  let noJira = 0
  for (const { todo: t } of allScopedTodos.value) {
    if (t.status === 'done') {
      done += 1
    } else {
      open += 1
      if (t.overdue) overdue += 1
      if (t.block_reason) blocked += 1
      if (!t.jira_key) noJira += 1
    }
  }
  const total = open + done
  return {
    projects: scopeProjects.value.length,
    standardProjects: standardScopeProjects.value.length,
    eventProjects: eventScopeProjects.value.length,
    total,
    open,
    done,
    overdue,
    blocked,
    noJira,
    rate: calcRate(done, total)
  }
})

const completionRanking = computed(() => {
  return scopeProjects.value
    .slice()
    .sort((a, b) => {
      const aEv = isEventProject(a) ? 1 : 0
      const bEv = isEventProject(b) ? 1 : 0
      if (aEv !== bEv) return aEv - bEv
      if (aEv && bEv) return (b.event_count || 0) - (a.event_count || 0) || a.id - b.id
      const ra = a.stats.rate ?? -1
      const rb = b.stats.rate ?? -1
      if (rb !== ra) return rb - ra
      return b.stats.open - a.stats.open
    })
})

const blockedList = computed(() =>
  allScopedTodos.value
    .filter(({ todo }) => todo.status !== 'done' && Boolean(todo.block_reason))
    .sort((a, b) => priorityWeight(a.todo.priority) - priorityWeight(b.todo.priority))
)

const overdueList = computed(() =>
  allScopedTodos.value
    .filter(({ todo }) => todo.status !== 'done' && todo.overdue)
    .sort((a, b) => {
      const da = a.todo.end_date || '9999-99-99'
      const db = b.todo.end_date || '9999-99-99'
      if (da !== db) return da < db ? -1 : 1
      return priorityWeight(a.todo.priority) - priorityWeight(b.todo.priority)
    })
)

function daysBetween(fromDateStr: string | null | undefined, toDateStr: string): number {
  if (!fromDateStr) return 0
  const d1 = new Date(fromDateStr.slice(0, 10))
  const d2 = new Date(toDateStr.slice(0, 10))
  if (Number.isNaN(d1.getTime()) || Number.isNaN(d2.getTime())) return 0
  return Math.max(0, Math.floor((d2.getTime() - d1.getTime()) / 86400000))
}

const assigneeLoadRanking = computed(() => {
  const counts = new Map<string, { assignee: string; open: number; overdue: number }>()
  for (const { todo } of allScopedTodos.value) {
    if (todo.status === 'done') continue
    const cur = counts.get(todo.assignee) || { assignee: todo.assignee, open: 0, overdue: 0 }
    cur.open += 1
    if (todo.overdue) cur.overdue += 1
    counts.set(todo.assignee, cur)
  }
  const arr = Array.from(counts.values()).sort(
    (a, b) => b.open - a.open || b.overdue - a.overdue
  )
  const maxOpen = arr[0]?.open || 1
  return arr.map((item) => ({
    ...item,
    pct: Math.round((item.open / maxOpen) * 100)
  }))
})

const oldestOpenList = computed(() => {
  const today = todayStr()
  return allScopedTodos.value
    .filter(({ todo }) => todo.status !== 'done')
    .map(({ todo, project }) => {
      const anchor = (todo.created_at ? toDatetimeLocalInput(todo.created_at).slice(0, 10) : null) || todo.start_date
      const ageDays = anchor ? daysBetween(anchor, today) : 0
      return {
        todo,
        project,
        anchor: anchor || '—',
        ageDays
      }
    })
    .sort((a, b) => {
      if (b.ageDays !== a.ageDays) return b.ageDays - a.ageDays
      if (a.anchor !== b.anchor) return a.anchor < b.anchor ? -1 : 1
      return a.todo.id - b.todo.id
    })
})

// 中栏指标下钻与跟进人筛选结果
const drillMeta = computed(() => {
  const dt = drillType.value
  if (!dt) return null

  if (
    dt === 'projects' ||
    dt === 'proj_active' ||
    dt === 'proj_not_started' ||
    dt === 'proj_completed' ||
    dt === 'proj_paused' ||
    dt === 'proj_events'
  ) {
    const projectDrillMap: Record<
      'projects' | 'proj_active' | 'proj_not_started' | 'proj_completed' | 'proj_paused' | 'proj_events',
      { title: string; isEventOnly: boolean; rows: ScreenProjectView[] }
    > = {
      projects: { title: '项目明细', isEventOnly: false, rows: scopeProjects.value },
      proj_active: {
        title: '进行中项目',
        isEventOnly: false,
        rows: standardScopeProjects.value.filter((p) => p.status === 'active')
      },
      proj_not_started: {
        title: '未开始项目',
        isEventOnly: false,
        rows: standardScopeProjects.value.filter((p) => p.status === 'not_started')
      },
      proj_completed: {
        title: '已完成归档项目',
        isEventOnly: false,
        rows: standardScopeProjects.value.filter((p) => p.status === 'completed')
      },
      proj_paused: {
        title: '暂缓项目',
        isEventOnly: false,
        rows: standardScopeProjects.value.filter((p) => p.status === 'paused')
      },
      proj_events: {
        title: '事件维护项目',
        isEventOnly: true,
        rows: eventScopeProjects.value
      }
    }
    const cfg = projectDrillMap[dt]
    return {
      title: cfg.title,
      kind: 'projects' as const,
      isEventOnly: cfg.isEventOnly,
      projectRows: cfg.rows,
      todoRows: [] as TodoWithProject[]
    }
  }

  if (dt === 'assignee' && filterAssignee.value) {
    return {
      title: `${store.personName(filterAssignee.value)} 的在制待办`,
      kind: 'todos' as const,
      isEventOnly: false,
      projectRows: [] as ScreenProjectView[],
      todoRows: allScopedTodos.value.filter(
        ({ todo }) => todo.status !== 'done' && todo.assignee === filterAssignee.value
      )
    }
  }

  const labelMap: Record<string, string> = {
    open: '在制待办',
    done: '已完成待办',
    overdue: '逾期待办',
    blocked: '阻塞待办',
    nojira: '未转 Jira 待办'
  }

  const rows = allScopedTodos.value.filter(({ todo }) => {
    if (dt === 'open') return todo.status !== 'done'
    if (dt === 'done') return todo.status === 'done'
    if (dt === 'overdue') return todo.status !== 'done' && todo.overdue
    if (dt === 'blocked') return todo.status !== 'done' && Boolean(todo.block_reason)
    if (dt === 'nojira') return todo.status !== 'done' && !todo.jira_key
    return false
  })

  return {
    title: labelMap[dt] || '待办明细',
    kind: 'todos' as const,
    isEventOnly: false,
    projectRows: [] as ScreenProjectView[],
    todoRows: rows
  }
})

const drillProjectRows = computed(() =>
  drillMeta.value?.kind === 'projects' ? drillMeta.value.projectRows : []
)

const drillTodoRows = computed(() =>
  drillMeta.value?.kind === 'todos' ? drillMeta.value.todoRows : []
)

const completionRankingPager = useClientPagination(completionRanking, 12)
const drillProjectPager = useClientPagination(drillProjectRows, 12)
const drillTodoPager = useClientPagination(drillTodoRows, 12)
const blockedListPager = useClientPagination(blockedList, 8)
const overdueListPager = useClientPagination(overdueList, 8)
const assigneeLoadPager = useClientPagination(assigneeLoadRanking, 10)
const oldestOpenPager = useClientPagination(oldestOpenList, 8)

watch([drillType, filterAssignee, scopeType, selectedMeetingId, customStart, customEnd], () => {
  drillProjectPager.resetPage()
  drillTodoPager.resetPage()
})

watch([scopeType, selectedMeetingId, customStart, customEnd], () => {
  completionRankingPager.resetPage()
  blockedListPager.resetPage()
  overdueListPager.resetPage()
  assigneeLoadPager.resetPage()
  oldestOpenPager.resetPage()
})

async function toggleDrill(target: Exclude<DrillType, null | 'assignee'>) {
  filterAssignee.value = ''
  if (drillType.value === target) {
    drillType.value = null
  } else {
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

function resetCountdownForProject(proj: ScreenProjectView | null) {
  const mins = proj?.minutes || 10
  remainingSeconds.value = mins * 60
  countdownPaused.value = false
}

watch(
  [() => currentProject.value?.id, selectedMeetingId, () => selectedMeeting.value?.status === 'ended'],
  () => {
    createMsOpen.value = false
    createTodoOpen.value = false
    blockModalOpen.value = false
    deleteTargetTodo.value = null
    reportModalOpen.value = false
    eventTimeModalOpen.value = false
    jiraModalOpen.value = false
    selectedTodoIds.value = []
    editingTitleTodoId.value = null
    resetCountdownForProject(currentProject.value)
  }
)

const countdownDisplay = computed(() => {
  const sec = remainingSeconds.value
  const isOver = sec < 0
  const abs = Math.abs(sec)
  const mm = String(Math.floor(abs / 60)).padStart(2, '0')
  const ss = String(abs % 60).padStart(2, '0')
  return {
    text: `${isOver ? '+' : ''}${mm}:${ss}`,
    cls: isOver ? 'over' : sec <= 120 ? 'warn' : ''
  }
})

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
  if (nextMode === 'report' && currentProject.value) {
    resetCountdownForProject(currentProject.value)
  }
}

// ==================== 5. 汇报模式：事件项目列表、就地编辑与待办操作 ====================
const isCurrentEventProject = computed(() => isEventProject(currentProject.value))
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
const jiraModalTodos = ref<Todo[]>([])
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
    store.canEditTodoInProject(t, currentProject.value, activeLiveMeeting.value)
  )
}

function canDeleteTodoRow(t: Todo): boolean {
  return (
    !isMeetingEnded.value &&
    store.canDeleteTodoInProject(t, currentProject.value, activeLiveMeeting.value)
  )
}

function canCompleteTodoRow(t: Todo): boolean {
  return (
    !isMeetingEnded.value &&
    store.canCompleteTodoInProject(t, currentProject.value, activeLiveMeeting.value)
  )
}

function canInlineCreateJira(t: Todo): boolean {
  return !isReadOnly.value && store.canCreateTodoJira(t, currentProject.value, activeLiveMeeting.value)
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

const eligibleReportTodos = computed(() => reportVisibleTodos.value.filter(canInlineCreateJira))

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
  reportTodosPager.items.value.filter((t) => canInlineCreateJira(t))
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
  if (!canInlineCreateJira(t)) {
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
const editingTitleTodoId = ref<number | null>(null)
const editingTitleValue = ref('')
const titleInputRef = ref<HTMLInputElement | null>(null)

async function startEditTitle(t: Todo) {
  if (!canEditTodoRow(t) || t.status === 'done') return
  editingTitleTodoId.value = t.id
  editingTitleValue.value = t.title
  await nextTick()
  titleInputRef.value?.focus()
  titleInputRef.value?.select()
}

function cancelEditTitle() {
  editingTitleTodoId.value = null
  editingTitleValue.value = ''
}

async function commitEditTitle(t: Todo) {
  if (editingTitleTodoId.value !== t.id) return
  const nextTitle = editingTitleValue.value.trim()
  editingTitleTodoId.value = null
  if (!nextTitle || nextTitle === t.title) return
  await patchTodoInline(t, { title: nextTitle }, '待办标题已保存')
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
  jiraModalTodos.value = [t]
  jiraModalOpen.value = true
}

// 勾选批量/单条转 Jira
function openSelectedJira() {
  if (isReadOnly.value || jiraModalOpen.value) return
  if (selectedJiraTodos.value.length === 0) {
    store.toast('所选待办均已关联 Jira 或无建单权限', 'info')
    return
  }
  jiraModalTodos.value = selectedJiraTodos.value.slice()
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
        .filter((t) => canInlineCreateJira(t))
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
const editConclusion = ref('')
const editReportVersion = ref(0)
const editMeetingVersion = ref(0)
const reportDraftBase = ref({ progress: '', risk: '', conclusion: '' })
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
      editConclusion.value !== reportDraftBase.value.conclusion)
)

function openEditReportModal() {
  const proj = currentProject.value
  const meeting = selectedMeeting.value
  if (!proj || !meeting || !canEditMeetingReport.value) return
  const baseProgress = proj.report.progress || ''
  const baseRisk = proj.report.risk || ''
  const baseConclusion = proj.report.conclusion || ''
  editProgress.value = baseProgress
  editRisk.value = baseRisk
  editConclusion.value = baseConclusion
  editReportVersion.value = proj.report.version ?? 0
  editMeetingVersion.value = meeting.version
  reportDraftBase.value = {
    progress: baseProgress,
    risk: baseRisk,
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
const projectCarryOverItems = computed(() => {
  const proj = currentProject.value
  const rev = selectedMeeting.value?.review
  if (!proj || !rev || !Array.isArray(rev.items)) return []
  return rev.items.filter((it) => it.project_id === proj.id)
})

const reportCarryPager = useClientPagination(projectCarryOverItems, 8)

watch(
  [() => currentProject.value?.id, scopeType, selectedMeetingId, customStart, customEnd],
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

async function loadGeneralData(
  silent = false,
  readMode: ListRead = silent ? 'fresh' : 'navigation',
  includeMeetings = true,
  preferredProjectId: number | null = null
) {
  const seq = ++scopeReqSeq
  if (!silent) loading.value = true
  try {
    const needMeetings = includeMeetings || meetings.value.length === 0
    const [projList, msList, todoList, mtgList] = await Promise.all([
      readProjects(readMode),
      api.listMilestones(undefined, readMode),
      api.listTodos(undefined, readMode),
      needMeetings ? api.listMeetings(readMode) : Promise.resolve(meetings.value)
    ])
    if (seq !== scopeReqSeq) return
    rawProjects.value = Array.isArray(projList) ? projList : []
    rawMilestones.value = Array.isArray(msList) ? msList : []
    rawTodos.value = Array.isArray(todoList) ? todoList : []
    if (needMeetings) {
      meetings.value = Array.isArray(mtgList) ? mtgList : []
    }
    loadedRange = rangeKey.value
    generalLoaded.value = true
    if (preferredProjectId && scopeProjects.value.some((p) => p.id === preferredProjectId)) {
      currentProjectId.value = preferredProjectId
    }
  } catch (err) {
    if (seq === scopeReqSeq && loadedRange !== rangeKey.value) {
      generalLoaded.value = false
      rawProjects.value = []
    }
    if (seq === scopeReqSeq && !silent) store.notifyError(err, '加载大屏数据失败')
  } finally {
    if (seq === scopeReqSeq) loading.value = false
  }
}

async function loadMeetingScope(
  mid: number,
  silent = false,
  targetMode: ScreenMode | null = null,
  preferredProjectId: number | null = null,
  refreshMeetingsList = false
) {
  const seq = ++scopeReqSeq
  if (!silent) loading.value = true
  try {
    const needMeetings = refreshMeetingsList || meetings.value.length === 0
    const readMode: ListRead = silent || refreshMeetingsList ? 'fresh' : 'navigation'
    const [mtgDetail, mtgList] = await Promise.all([
      api.getMeeting(mid),
      needMeetings ? api.listMeetings(readMode) : Promise.resolve(meetings.value)
    ])
    if (seq !== scopeReqSeq) return
    if (needMeetings) {
      meetings.value = Array.isArray(mtgList) ? mtgList : []
    }
    const isSameMeeting = selectedMeeting.value?.id === mtgDetail.id
    if (isSameMeeting && selectedMeeting.value && mtgDetail.version < selectedMeeting.value.version) return
    selectedMeeting.value = mtgDetail
    selectedMeetingId.value = mtgDetail.id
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
    if (mode.value === 'report' && !silent) {
      resetCountdownForProject(currentProject.value)
    }
  } catch (err) {
    if (seq !== scopeReqSeq) return
    if (err instanceof ApiError && err.status === 404) {
      selectedMeeting.value = null
      meetings.value = meetings.value.filter(m => m.id !== mid)
      store.toast('该会议已不在有效列表中', 'info')
      await router.replace('/meetings')
    } else if (!silent) {
      if (selectedMeeting.value && selectedMeeting.value.id !== mid) {
        selectedMeetingId.value = selectedMeeting.value.id
      }
      store.notifyError(err, '加载会议投屏数据失败')
    }
  } finally {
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

  if (kind === 'todo') {
    if (todoRefreshInFlight) {
      todoRefreshQueued = true
      return todoRefreshInFlight
    }
    const run = (async () => {
      try {
        const list = await api.listTodos(undefined, 'fresh')
        if (!unmounted) rawTodos.value = Array.isArray(list) ? list : []
      } catch {
        // ignore silent refresh error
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
      if (!unmounted) rawMilestones.value = Array.isArray(list) ? list : []
    } catch {
      // ignore silent refresh error
    }
    return
  }

  if (kind === 'event') {
    try {
      const seq = scopeReqSeq
      const list = await readProjects('fresh')
      if (!unmounted && seq === scopeReqSeq) rawProjects.value = Array.isArray(list) ? list : []
    } catch {
      // ignore silent refresh error
    }
    return
  }

  // Project-level change in general scope: refresh projects + milestones + todos without re-fetching meetings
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
  if (!generalLoaded.value || loadedRange !== rangeKey.value) {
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

  if (!generalLoaded.value || loadedRange !== rangeKey.value) {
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

let offSync: (() => void) | null = null

onMounted(async () => {
  window.addEventListener('beforeunload', protectReportOnReload)
  updateClock()
  clockTimer = setInterval(updateClock, 1000)

  countdownTimer = setInterval(() => {
    if (mode.value === 'report' && !countdownPaused.value && currentProject.value) {
      remainingSeconds.value -= 1
    }
  }, 1000)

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
        if (reportModalOpen.value || blockModalOpen.value || createTodoOpen.value ||
            createMsOpen.value || jiraModalOpen.value || eventTimeModalOpen.value ||
            editingTitleTodoId.value !== null) return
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
            meetings.value = Array.isArray(list) ? list : []
          }).catch(() => {})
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
      }).catch(() => {})
    } else if (ev.kind === 'project') {
      void reloadAfterMutation('project')
    }
  })
})

onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', protectReportOnReload)
  unmounted = true
  scopeReqSeq += 1
  if (clockTimer) clearInterval(clockTimer)
  if (countdownTimer) clearInterval(countdownTimer)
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

        <div v-if="mode === 'overview'" ref="screenHeading" class="screen-hd">
          <span class="overview-mark" aria-hidden="true"><i></i><i></i><i></i></span>
          <h1>OPS 总览</h1>
          <span class="overview-scope">{{ scopeBadgeText }}</span>
        </div>

        <div v-if="loading" class="screen-bd">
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

        <!-- ==================== 模式一：总览模式 ==================== -->
        <div v-else-if="mode === 'overview'" class="screen-bd">
          <!-- 左栏：项目总览 + 项目完成率排行条 -->
          <div class="scol scol-l">
            <div class="dpanel dpanel-static">
              <h2 class="overview-section-title">项目总览</h2>
              <div class="scope-summary">
                <div class="sum-title">{{ scopeBadgeText }}</div>
                <div class="sum-grid">
                  <div class="sum-cell">
                    <span class="lbl">项目</span>
                    <b class="val t-num">{{ overviewKpi.projects }}</b>
                  </div>
                  <div class="sum-cell">
                    <span class="lbl">待办</span>
                    <b class="val t-num">{{ overviewKpi.total }}</b>
                  </div>
                  <div
                    class="sum-cell sum-cell-rate"
                    title="按标准项目待办完成数 / 总待办数计算，不被无待办事件项目稀释"
                  >
                    <span class="lbl">完成率</span>
                    <ProgressBar :rate="overviewKpi.rate" />
                  </div>
                </div>

                <!-- 紧凑状态分布明细条（点击下钻对应项目明细） -->
                <div class="status-dist-grid" role="group" aria-label="项目状态分布">
                  <button
                    type="button"
                    class="status-chip"
                    :class="{ active: drillType === 'proj_active' }"
                    @click="toggleDrill('proj_active')"
                  >
                    <span class="status-dot dot-active" />
                    <span class="status-lbl">进行中</span>
                    <b class="status-val t-num">{{ projectStatusDist.active }}</b>
                  </button>
                  <button
                    type="button"
                    class="status-chip"
                    :class="{ active: drillType === 'proj_not_started' }"
                    @click="toggleDrill('proj_not_started')"
                  >
                    <span class="status-dot dot-not-started" />
                    <span class="status-lbl">未开始</span>
                    <b class="status-val t-num">{{ projectStatusDist.not_started }}</b>
                  </button>
                  <button
                    type="button"
                    class="status-chip"
                    :class="{ active: drillType === 'proj_completed' }"
                    @click="toggleDrill('proj_completed')"
                  >
                    <span class="status-dot dot-completed" />
                    <span class="status-lbl">已完成归档</span>
                    <b class="status-val t-num">{{ projectStatusDist.completed }}</b>
                  </button>
                  <button
                    type="button"
                    class="status-chip"
                    :class="{ active: drillType === 'proj_paused' }"
                    @click="toggleDrill('proj_paused')"
                  >
                    <span class="status-dot dot-paused" />
                    <span class="status-lbl">暂缓</span>
                    <b class="status-val t-num">{{ projectStatusDist.paused }}</b>
                  </button>
                  <button
                    type="button"
                    class="status-chip status-chip-events"
                    :class="{ active: drillType === 'proj_events' }"
                    @click="toggleDrill('proj_events')"
                  >
                    <span class="status-dot dot-events" />
                    <span class="status-lbl">事件项目</span>
                    <b class="status-val t-num">{{ projectStatusDist.events }}</b>
                  </button>
                </div>

                <!-- 事件项目汇总指标（点击下钻事件项目列表） -->
                <button
                  type="button"
                  class="event-overview-bar"
                  :class="{ active: drillType === 'proj_events' }"
                  @click="toggleDrill('proj_events')"
                >
                  <div class="ev-bar-hd">
                    <span class="ev-bar-title">事件维护汇总</span>
                    <span class="ev-bar-link">查看明细 ›</span>
                  </div>
                  <div class="ev-bar-metrics">
                    <div class="ev-metric">
                      <span class="ev-lbl">事件项目</span>
                      <b class="ev-val t-num">{{ eventOverview.projectCount }}</b>
                    </div>
                    <div class="ev-metric">
                      <span class="ev-lbl">累计事件</span>
                      <b class="ev-val t-num">{{ eventOverview.eventCount }}</b>
                    </div>
                    <div
                      class="ev-metric ev-metric-time"
                      :title="eventOverview.lastEventAt ? formatDateTime(eventOverview.lastEventAt) : eventOverview.eventCount ? '发生时间待补录' : '暂无事件记录'"
                    >
                      <span class="ev-lbl">最近事件</span>
                      <b class="ev-val ev-val-time t-num">
                        {{ formatEventTimeCompact(eventOverview.lastEventAt) }}
                      </b>
                    </div>
                  </div>
                </button>
              </div>
            </div>

            <div class="dpanel dpanel-fill">
              <h2 class="overview-section-title">项目完成率排行</h2>
              <div v-if="completionRanking.length > 0" class="rank scroll-area">
                <div
                  v-for="p in completionRankingPager.items.value"
                  :key="p.id"
                  class="row"
                  @click="enterProjectReport(p.id)"
                >
                  <span class="nm" :title="p.name">{{ p.name }}</span>
                  <template v-if="isEventProject(p)">
                    <span class="rank-event-pill t-num">
                      事件维护 · {{ p.event_count }} 条事件
                    </span>
                  </template>
                  <template v-else>
                    <span class="track">
                      <span class="fill" :style="{ width: `${p.stats.rate ?? 0}%` }" />
                    </span>
                    <span class="v">
                      {{ p.stats.rate === null ? '—' : `${p.stats.rate}%` }}
                    </span>
                  </template>
                </div>
              </div>
              <div v-else class="panel-empty">暂无项目</div>
              <div v-if="completionRankingPager.totalPages.value > 1" class="screen-pager">
                <CompactPagination
                  v-model:page="completionRankingPager.page.value"
                  :page-size="completionRankingPager.pageSize.value"
                  :total="completionRankingPager.total.value"
                  compact
                  hide-single-page
                  unit="个项目"
                />
              </div>
            </div>
          </div>

          <!-- 中栏：顶部 6 格指标卡 + 下钻明细表 或 默认置顶阻塞/逾期清单 -->
          <div class="scol scol-c">
            <div class="dpanel dpanel-static">
              <div class="kpi6">
                <button
                  type="button"
                  class="box"
                  :class="{ active: drillType === 'projects' }"
                  @click="toggleDrill('projects')"
                >
                  <div class="num">{{ overviewKpi.projects }}</div>
                  <div class="lbl">项目数</div>
                </button>
                <button
                  type="button"
                  class="box"
                  :class="{ active: drillType === 'open' }"
                  @click="toggleDrill('open')"
                >
                  <div class="num">{{ overviewKpi.open }}</div>
                  <div class="lbl">在制待办</div>
                </button>
                <button
                  type="button"
                  class="box"
                  :class="{ active: drillType === 'done' }"
                  @click="toggleDrill('done')"
                >
                  <div class="num green">{{ overviewKpi.done }}</div>
                  <div class="lbl">已完成</div>
                </button>
                <button
                  type="button"
                  class="box"
                  :class="{ active: drillType === 'overdue' }"
                  @click="toggleDrill('overdue')"
                >
                  <div class="num" :class="{ red: overviewKpi.overdue > 0 }">
                    {{ overviewKpi.overdue }}
                  </div>
                  <div class="lbl">逾期</div>
                </button>
                <button
                  type="button"
                  class="box"
                  :class="{ active: drillType === 'blocked' }"
                  @click="toggleDrill('blocked')"
                >
                  <div class="num" :class="{ amber: overviewKpi.blocked > 0 }">
                    {{ overviewKpi.blocked }}
                  </div>
                  <div class="lbl">阻塞</div>
                </button>
                <button
                  type="button"
                  class="box"
                  :class="{ active: drillType === 'nojira' }"
                  @click="toggleDrill('nojira')"
                >
                  <div class="num">{{ overviewKpi.noJira }}</div>
                  <div class="lbl">未转 Jira</div>
                </button>
              </div>
            </div>

            <!-- 指标卡或跟进人下钻明细视图 -->
            <div
              v-if="drillMeta"
              class="dpanel dpanel-fill dpanel-drill"
            >
              <div ref="drillHeading" class="overview-drill-heading">
                <h2 class="overview-section-title">
                  {{ drillMeta.title }} <span class="overview-count">{{
                    drillMeta.kind === 'projects'
                      ? drillMeta.projectRows.length
                      : drillMeta.todoRows.length
                  }} {{ drillMeta.kind === 'projects' ? '个' : '项' }}</span>
                </h2>
                <button type="button" class="btn btn-sm" @click="clearDrill">
                  ← 返回概览
                </button>
              </div>

              <div class="scroll-area">
                <table v-if="drillMeta.kind === 'projects' && drillMeta.isEventOnly" class="dtable drill-proj-table">
                  <thead>
                    <tr>
                      <th class="col-title">事件项目名称</th>
                      <th class="col-group">分组</th>
                      <th class="col-group">关联系统</th>
                      <th class="col-person">汇报人</th>
                      <th class="col-num">事件数</th>
                      <th class="col-rate">最近事件时间</th>
                      <th class="col-link">详情</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr
                      v-for="p in drillProjectPager.items.value"
                      :key="p.id"
                      class="click-tr"
                      @click="enterProjectReport(p.id)"
                    >
                      <td class="cell-wrap">
                        <div class="drill-proj-name">
                          <span>{{ p.name }}</span>
                          <span class="tag" :class="projectStatusTagClass(p.status)">
                            {{ projectStatusLabel(p.status) }}
                          </span>
                        </div>
                      </td>
                      <td class="t-2 cell-wrap">{{ store.groupName(p.group_id) }}</td>
                      <td class="t-2 cell-wrap">
                        {{ p.event_system_ids.length ? p.event_system_ids.join('、') : '—' }}
                      </td>
                      <td class="cell-nowrap">{{ store.personName(p.reporter) }}</td>
                      <td class="t-num">{{ p.event_count }}</td>
                      <td
                        class="t-num cell-nowrap"
                        :title="p.last_occurred_at ? formatDateTime(p.last_occurred_at) : ''"
                      >
                        {{ p.last_occurred_at ? formatEventOccurredAt(p.last_occurred_at) : p.event_count ? '时间待补录' : '暂无事件' }}
                      </td>
                      <td class="cell-nowrap">
                        <RouterLink
                          class="t-xs t-primary"
                          :to="projectDetailLocation(p.id)"
                          @click.stop
                        >
                          项目详情
                        </RouterLink>
                      </td>
                    </tr>
                    <tr v-if="drillMeta.projectRows.length === 0">
                      <td colspan="7" class="t-3 text-center">暂无事件维护项目</td>
                    </tr>
                  </tbody>
                </table>

                <table v-else-if="drillMeta.kind === 'projects'" class="dtable drill-proj-table">
                  <thead>
                    <tr>
                      <th class="col-title">项目名称</th>
                      <th class="col-group">分组</th>
                      <th class="col-person">汇报人</th>
                      <th class="col-rate">完成率 / 事件</th>
                      <th class="col-num">在制</th>
                      <th class="col-num">逾期</th>
                      <th class="col-link">详情</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr
                      v-for="p in drillProjectPager.items.value"
                      :key="p.id"
                      class="click-tr"
                      @click="enterProjectReport(p.id)"
                    >
                      <td class="cell-wrap">
                        <div class="drill-proj-name">
                          <span>{{ p.name }}</span>
                          <span class="tag" :class="projectStatusTagClass(p.status)">
                            {{ projectStatusLabel(p.status) }}
                          </span>
                        </div>
                      </td>
                      <td class="t-2 cell-wrap">{{ store.groupName(p.group_id) }}</td>
                      <td class="cell-nowrap">{{ store.personName(p.reporter) }}</td>
                      <td>
                        <span v-if="isEventProject(p)" class="rank-event-pill t-num">
                          事件维护 · {{ p.event_count }} 条事件
                        </span>
                        <ProgressBar v-else :rate="p.stats.rate" width="4em" />
                      </td>
                      <td class="t-num">{{ isEventProject(p) ? '—' : p.stats.open }}</td>
                      <td
                        class="t-num"
                        :class="{ 't-error': !isEventProject(p) && p.stats.overdue > 0 }"
                      >
                        {{ isEventProject(p) ? '—' : p.stats.overdue }}
                      </td>
                      <td class="cell-nowrap">
                        <RouterLink
                          class="t-xs t-primary"
                          :to="projectDetailLocation(p.id)"
                          @click.stop
                        >
                          项目详情
                        </RouterLink>
                      </td>
                    </tr>
                    <tr v-if="drillMeta.projectRows.length === 0">
                      <td colspan="7" class="t-3 text-center">暂无项目</td>
                    </tr>
                  </tbody>
                </table>

                <table v-else class="dtable drill-todo-table">
                  <thead>
                    <tr>
                      <th class="col-title">待办标题</th>
                      <th class="col-proj">所属项目</th>
                      <th class="col-person">跟进人</th>
                      <th class="col-prio">优先级</th>
                      <th class="col-date">截止日期</th>
                      <th class="col-status">状态 / Jira</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr
                      v-for="{ todo: t, project: p } in drillTodoPager.items.value"
                      :key="t.id"
                      class="click-tr"
                      @click="enterProjectReport(p.id)"
                    >
                      <td class="cell-wrap">
                        <div>{{ t.title }}</div>
                        <div v-if="t.block_reason" class="t-xs drill-block-reason">
                          阻塞：{{ t.block_reason }}
                        </div>
                      </td>
                      <td class="t-2 cell-wrap">{{ p.name }}</td>
                      <td class="cell-nowrap">{{ store.personName(t.assignee) }}</td>
                      <td>
                        <span class="tag" :class="priorityTagClass(t.priority)">
                          {{ priorityLabel(t.priority) }}
                        </span>
                      </td>
                      <td class="t-num cell-nowrap" :class="{ 't-error': t.overdue }">
                        {{ shortDate(t.end_date) }}
                      </td>
                      <td>
                        <span v-if="drillType === 'nojira'" class="badge">
                          {{ syncStateMeta(t).label }}
                        </span>
                        <span v-else class="tag" :class="todoStatusMeta(t).cls">
                          {{ todoStatusMeta(t).label }}
                        </span>
                      </td>
                    </tr>
                    <tr v-if="drillMeta.todoRows.length === 0">
                      <td colspan="6" class="t-3 text-center">暂无待办</td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <div
                v-if="
                  (drillMeta.kind === 'projects' && drillProjectPager.totalPages.value > 1) ||
                  (drillMeta.kind === 'todos' && drillTodoPager.totalPages.value > 1)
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
                  v-model:page="drillTodoPager.page.value"
                  :page-size="drillTodoPager.pageSize.value"
                  :total="drillTodoPager.total.value"
                  compact
                  hide-single-page
                  unit="条"
                />
              </div>
            </div>

            <!-- 默认态：置顶阻塞清单 + 置顶逾期清单 -->
            <template v-else>
              <div class="dpanel dpanel-fill">
                <h2 class="overview-section-title blocked">
                  阻塞清单 <span class="overview-count">{{ blockedList.length }} 项</span>
                </h2>
                <div v-if="blockedList.length > 0" class="dlist scroll-area">
                  <div
                    v-for="{ todo: t, project: p } in blockedListPager.items.value"
                    :key="t.id"
                    class="row"
                    @click="enterProjectReport(p.id)"
                  >
                    <span class="badge a">阻塞</span>
                    <span class="nm">{{ t.title }}</span>
                    <span class="meta-warn">
                      {{ t.block_reason }}
                    </span>
                    <span class="meta">
                      {{ p.name }} · {{ store.personName(t.assignee) }}
                    </span>
                  </div>
                </div>
                <div v-else class="panel-empty">暂无阻塞待办</div>
                <div v-if="blockedListPager.totalPages.value > 1" class="screen-pager">
                  <CompactPagination
                    v-model:page="blockedListPager.page.value"
                    :page-size="blockedListPager.pageSize.value"
                    :total="blockedListPager.total.value"
                    compact
                    hide-single-page
                    unit="条"
                  />
                </div>
              </div>

              <div class="dpanel dpanel-fill">
                <h2 class="overview-section-title overdue">
                  逾期清单 <span class="overview-count">{{ overdueList.length }} 项</span>
                </h2>
                <div v-if="overdueList.length > 0" class="dlist scroll-area">
                  <div
                    v-for="{ todo: t, project: p } in overdueListPager.items.value"
                    :key="t.id"
                    class="row"
                    @click="enterProjectReport(p.id)"
                  >
                    <span class="badge r">逾期</span>
                    <span class="nm">{{ t.title }}</span>
                    <span class="meta">
                      {{ p.name }} · {{ store.personName(t.assignee) }} ·
                      <b class="t-error t-num">
                        {{ shortMd(t.end_date) }} (逾期 {{ daysBetween(t.end_date, todayStr()) }} 天)
                      </b>
                    </span>
                  </div>
                </div>
                <div v-else class="panel-empty">暂无逾期待办</div>
                <div v-if="overdueListPager.totalPages.value > 1" class="screen-pager">
                  <CompactPagination
                    v-model:page="overdueListPager.page.value"
                    :page-size="overdueListPager.pageSize.value"
                    :total="overdueListPager.total.value"
                    compact
                    hide-single-page
                    unit="条"
                  />
                </div>
              </div>
            </template>
          </div>

          <!-- 右栏：跟进人负载 + 滞留最久 Top 10 -->
          <div class="scol scol-r">
            <div class="dpanel dpanel-fill">
              <h2 class="overview-section-title">跟进人负载</h2>
              <div v-if="assigneeLoadRanking.length > 0" class="rank scroll-area">
                <div
                  v-for="item in assigneeLoadPager.items.value"
                  :key="item.assignee"
                  class="row"
                  :class="{
                    selected:
                      drillType === 'assignee' && filterAssignee === item.assignee
                  }"
                  @click="toggleAssigneeFilter(item.assignee)"
                >
                  <span class="nm">
                    {{ store.personName(item.assignee) }}
                    <span v-if="item.overdue > 0" class="t-error t-xs t-num">
                      (逾期{{ item.overdue }})
                    </span>
                  </span>
                  <span class="track">
                    <span class="fill" :style="{ width: `${item.pct}%` }" />
                  </span>
                  <span class="v">{{ item.open }} 条</span>
                </div>
              </div>
              <div v-else class="panel-empty">暂无在制待办</div>
              <div v-if="assigneeLoadPager.totalPages.value > 1" class="screen-pager">
                <CompactPagination
                  v-model:page="assigneeLoadPager.page.value"
                  :page-size="assigneeLoadPager.pageSize.value"
                  :total="assigneeLoadPager.total.value"
                  compact
                  hide-single-page
                  unit="人"
                />
              </div>
            </div>

            <div class="dpanel dpanel-fill">
              <h2 class="overview-section-title">
                  滞留最久 <span class="overview-count">{{ oldestOpenList.length }} 项</span>
                </h2>
              <div v-if="oldestOpenList.length > 0" class="dlist scroll-area">
                <div
                  v-for="x in oldestOpenPager.items.value"
                  :key="x.todo.id"
                  class="row"
                  @click="enterProjectReport(x.project.id)"
                >
                  <span class="nm" :title="x.todo.title">{{ x.todo.title }}</span>
                  <span class="meta">
                    {{ store.personName(x.todo.assignee) }} ·
                    <b class="t-num">{{ x.ageDays }} 天</b>
                  </span>
                </div>
              </div>
              <div v-else class="panel-empty">暂无待办</div>
              <div v-if="oldestOpenPager.totalPages.value > 1" class="screen-pager">
                <CompactPagination
                  v-model:page="oldestOpenPager.page.value"
                  :page-size="oldestOpenPager.pageSize.value"
                  :total="oldestOpenPager.total.value"
                  compact
                  hide-single-page
                  unit="条"
                />
              </div>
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
            <!-- 1. 控制条与项目标题分离 -->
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
                  <template v-if="canShareMeetingReport">
                    <RouterLink class="btn btn-sm" :to="meetingReportRelativePath">
                      打开会议汇报
                    </RouterLink>
                    <button type="button" class="btn btn-sm" @click="copyMeetingReportLink">
                      复制汇报链接
                    </button>
                  </template>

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

                  <div class="report-cd-bar">
                    <div class="cd-meta">
                      <span class="t-xs t-3">{{ currentProject.minutes }} 分钟</span>
                      <span v-if="isMeetingEnded" class="tag tag-default cd-readonly-tag">
                        已结束 · 只读快照
                      </span>
                    </div>
                    <div class="cd-num" :class="countdownDisplay.cls">
                      {{ countdownDisplay.text }}
                    </div>
                    <div class="cd-actions">
                      <button
                        type="button"
                        class="btn btn-sm"
                        @click="countdownPaused = !countdownPaused"
                      >
                        {{ countdownPaused ? '继续' : '暂停' }}
                      </button>
                      <button
                        type="button"
                        class="btn btn-sm"
                        @click="resetCountdownForProject(currentProject)"
                      >
                        重置
                      </button>
                    </div>
                  </div>
                </div>
              </div>

              <div class="report-identity">
                <div class="report-title-row">
                  <div class="report-title-main">
                    <h1 class="report-proj-heading">{{ currentProject.name }}</h1>
                    <span v-if="isCurrentEventProject" class="tag tag-processing">事件项目</span>
                    <span v-else class="tag" :class="projectStatusTagClass(currentProject.status)">
                      {{ projectStatusLabel(currentProject.status) }}
                    </span>
                    <span class="tag tag-default">
                      {{ store.groupName(currentProject.group_id) }}
                    </span>
                  </div>

                  <div class="report-title-actions">
                    <span
                      v-if="scopeType === 'meeting'"
                      class="tag"
                      :class="currentProject.report.submitted ? 'tag-success' : 'tag-default'"
                    >
                      {{ currentProject.report.submitted ? '汇报已提交' : '草稿 / 待补充' }}
                    </span>
                    <RouterLink
                      class="btn btn-sm"
                      :to="projectDetailLocation(currentProject.id)"
                    >
                      项目详情
                    </RouterLink>
                  </div>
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

                  <template v-if="isCurrentEventProject">
                    <span class="report-meta-item">
                      <span class="meta-k">关联事件</span>
                      <span class="meta-v t-num">{{ currentEventStats.total }} 条</span>
                    </span>
                    <span class="report-meta-item">
                      <span class="meta-k">最近事件</span>
                      <span
                        class="meta-v t-num"
                        :title="currentEventStats.latestAt ? formatDateTime(currentEventStats.latestAt) : ''"
                      >
                        {{ formatEventTimeCompact(currentEventStats.latestAt) }}
                      </span>
                    </span>
                    <span v-if="currentEventStats.pendingTime > 0" class="report-meta-item">
                      <span class="meta-k">待补录</span>
                      <span class="meta-v t-num t-warning">{{ currentEventStats.pendingTime }}</span>
                    </span>
                    <span
                      v-if="currentProject.event_system_ids.length > 0"
                      class="report-meta-item"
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
                    </span>
                  </template>

                  <template v-else>
                    <span class="report-meta-item">
                      <span class="meta-k">进度</span>
                      <span class="meta-v t-num">
                        <b class="t-primary">
                          {{
                            currentProject.stats.rate === null
                              ? '—'
                              : `${currentProject.stats.rate}%`
                          }}
                        </b>
                        （{{ currentProject.stats.done }}/{{ currentProject.stats.total }}）
                      </span>
                    </span>
                    <span class="report-meta-item">
                      <span class="meta-k">逾期</span>
                      <span
                        class="meta-v t-num"
                        :class="{ 't-error': currentProject.stats.overdue > 0 }"
                      >
                        {{ currentProject.stats.overdue }}
                      </span>
                    </span>
                    <span class="report-meta-item">
                      <span class="meta-k">阻塞</span>
                      <span
                        class="meta-v t-num"
                        :class="{ 't-warning': currentProject.stats.blocked > 0 }"
                      >
                        {{ currentProject.stats.blocked }}
                      </span>
                    </span>
                  </template>
                </div>

                <details
                  v-if="hasCurrentProjectDetails"
                  :key="`details-${currentProject.id}`"
                  class="report-meta-details"
                >
                  <summary>
                    <span>跟进人：{{ currentProjectFollowersPreview }}</span>
                    <span v-if="currentProject.risk" class="tag tag-error">含长期风险说明</span>
                  </summary>
                  <div class="report-details-body">
                    <div v-if="currentProjectFollowersNames.length > 0" class="report-details-row">
                      <span class="meta-k">全部跟进人</span>
                      <span class="meta-v">{{ currentProjectFollowersNames.join('、') }}</span>
                    </div>
                    <div v-if="currentProject.risk" class="report-details-row">
                      <span class="meta-k">项目长期风险</span>
                      <span class="meta-v report-details-risk">{{ currentProject.risk }}</span>
                    </div>
                  </div>
                </details>
              </div>
            </section>

            <!-- 2. 第一阅读区：本期进展（标题去重）、风险与协调、会议结论 -->
            <section class="dpanel report-reading-card">
              <div class="report-reading-head">
                <h2 class="report-reading-title">
                  <span class="title-accent" />
                  <span>本期进展</span>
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

              <div class="report-primary-progress">
                <div
                  class="report-progress-text"
                  :class="{ 'is-empty': !currentProject.report.progress }"
                >
                  {{
                    currentProject.report.progress ||
                    (scopeType === 'meeting' ? '暂无本期进展记录' : '选择指定会议查看本期进展')
                  }}
                </div>
              </div>

              <div class="report-secondary-grid">
                <div
                  class="report-secondary-item"
                  :class="{ 'has-risk': Boolean(currentProject.report.risk) }"
                >
                  <div class="report-section-label">风险与需协调事项</div>
                  <div
                    class="report-secondary-text"
                    :class="{ 'is-empty': !currentProject.report.risk }"
                  >
                    {{ currentProject.report.risk || '暂无风险说明' }}
                  </div>
                </div>
                <div
                  class="report-secondary-item"
                  :class="{ 'has-conclusion': Boolean(currentProject.report.conclusion) }"
                >
                  <div class="report-section-label">会议结论与行动要求</div>
                  <div
                    class="report-secondary-text"
                    :class="{ 'is-empty': !currentProject.report.conclusion }"
                  >
                    {{ currentProject.report.conclusion || '暂无会议结论' }}
                  </div>
                </div>
              </div>
            </section>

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
                    <RouterLink
                      class="btn btn-sm"
                      :to="projectDetailLocation(currentProject.id)"
                    >
                      维护事件 ›
                    </RouterLink>
                  </template>
                </div>
              </div>

              <!-- 面板：事件项目 · 关联生产事件（去除重复统计条） -->
              <section
                v-if="isCurrentEventProject"
                id="report-panel-events"
                class="report-panel"
                role="tabpanel"
                aria-labelledby="report-tab-events"
                data-report-panel="events"
                :hidden="activeReportTab !== 'events'"
              >
                <MeetingEventList v-if="scopeType === 'meeting'" :key="currentProject.id" :events="currentProject.meeting_events">
                  <template #event-actions="{ event }">
                    <button v-if="canFillCollectedEventTime(event)" type="button" class="btn btn-sm" @click="openEventTimeModal(event)">补录发生时间</button>
                  </template>
                </MeetingEventList>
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
                    <table class="dtable report-event-table">
                      <thead>
                        <tr>
                          <th class="col-ev-level">级别</th>
                          <th class="col-ev-source">来源</th>
                          <th class="col-ev-key">Jira Key</th>
                          <th class="col-ev-title">影响服务与处置过程</th>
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
                              <span
                                v-for="sysId in ev.system_ids || []"
                                :key="sysId"
                                class="badge"
                              >
                                {{ sysId }}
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
                    </table>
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
                    <table class="dtable report-dtable">
                      <thead>
                        <tr>
                          <th v-if="showReportCheckCol" class="col-check">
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
                          </th>
                          <th class="todo-title-col">待办标题</th>
                          <th class="col-assignee">跟进人</th>
                          <th class="col-prio">优先级</th>
                          <th class="col-due">截止日期</th>
                          <th class="col-jira">状态 / Jira</th>
                          <th v-if="showReportOpsCol" class="col-ops">操作</th>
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
                              :checked="canInlineCreateJira(t) && selectedTodoIds.includes(t.id)"
                              :disabled="isReadOnly || !canInlineCreateJira(t)"
                              :title="
                                canInlineCreateJira(t)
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
                            <div v-if="editingTitleTodoId === t.id">
                              <input
                                ref="titleInputRef"
                                v-model="editingTitleValue"
                                type="text"
                                maxlength="60"
                                class="inline-input"
                                @blur="commitEditTitle(t)"
                                @keydown.enter.prevent="($event.target as HTMLInputElement).blur()"
                                @keydown.esc.prevent="cancelEditTitle"
                              />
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
                                <span
                                  v-if="t.jira_key || (t.sync_state && t.sync_state !== 'unlinked')"
                                  class="tag"
                                  :class="syncStateMeta(t).cls"
                                  :title="syncStateMeta(t).tip"
                                >
                                  {{ syncStateMeta(t).label }}
                                </span>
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
                            <div
                              v-if="
                                (t.sync_state === 'failed' || t.sync_state === 'uncertain') &&
                                t.sync_error
                              "
                              class="t-xs report-jira-error"
                              :class="t.sync_state === 'failed' ? 't-error' : 't-2'"
                              :title="t.sync_error"
                            >
                              {{ t.sync_error }}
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
                                <span v-else class="t-xs t-3">已归档</span>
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
                    </table>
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

              <!-- 面板：上期遗留（普通项目与事件项目通用） -->
              <section
                id="report-panel-carry"
                class="report-panel"
                role="tabpanel"
                aria-labelledby="report-tab-carry"
                data-report-panel="carry"
                :hidden="activeReportTab !== 'carry'"
              >
                <template v-if="scopeType === 'meeting' && selectedMeeting">
                  <template v-if="selectedMeeting.review?.meeting_id">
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
                        <table class="dtable report-carry-table">
                          <thead>
                            <tr>
                              <th class="col-carry-status">状态</th>
                              <th class="col-carry-title">上期遗留事项</th>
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
                        </table>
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
      <div v-if="reportConflictMsg" class="report-conflict-box mb-3">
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
          <div class="t-xs"><b>会议结论：</b>{{ reportConflictLatest.conclusion || '（空）' }}</div>
        </div>
      </div>

      <div class="form-item">
        <label class="form-label">本期进展</label>
        <textarea v-model="editProgress" class="textarea" rows="3" placeholder="本期关键进展" />
      </div>
      <div class="form-item">
        <label class="form-label">风险说明</label>
        <textarea v-model="editRisk" class="textarea" rows="2" placeholder="风险或需协调事项" />
      </div>
      <div class="form-item" style="margin-bottom: 0">
        <label class="form-label">会议结论</label>
        <textarea v-model="editConclusion" class="textarea" rows="3" placeholder="会议结论与决议" />
      </div>
      <template #footer>
        <button type="button" class="btn" :disabled="savingReport" @click="closeReportModal">
          取消
        </button>
        <button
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
            <span
              v-for="sysId in eventTimeTarget.system_ids || []"
              :key="sysId"
              class="badge"
            >
              {{ sysId }}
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

    <!-- 复用共享转 Jira 弹窗（单条或批量） -->
    <JiraSyncModal
      :open="jiraModalOpen"
      :todos="jiraModalTodos"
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
  --fs-timer: clamp(1.5rem, 0.3rem + 1.65cqi, 4.125rem);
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
  padding: var(--sp-3) var(--screen-gap);
  scroll-margin-block-start: var(--screen-shell-height, 56px);
  display: flex;
  align-items: center;
  justify-content: flex-start;
  gap: var(--sp-3);
}
.overview-mark {
  display: inline-flex;
  flex: none;
  align-items: flex-end;
  justify-content: center;
  gap: .12em;
  width: 1.95em;
  height: 1.95em;
  padding-block: .43em;
  border-radius: var(--radius-lg);
  color: var(--primary-active);
  background: var(--primary-bg);
}
.overview-mark i { width: .24em; height: 48%; border-radius: .1em; background: currentColor; }
.overview-mark i:nth-child(2) { height: 82%; }
.overview-mark i:nth-child(3) { height: 64%; }
.screen-hd h1 {
  margin: 0;
  flex: none;
  font-size: clamp(1.35rem, 1rem + .6vw, 2.2rem);
  color: var(--text-1);
  font-weight: 600;
  letter-spacing: -.015em;
  text-shadow: none;
  line-height: 1.25;
}
.overview-scope {
  min-width: 0;
  padding-inline-start: var(--sp-3);
  border-inline-start: 1px solid var(--border);
  color: var(--text-2);
  font-size: var(--fs-sm);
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

.report-cd-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: var(--sp-1) var(--sp-3);
  box-shadow: var(--shadow-1);
}

.cd-meta {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
  flex-wrap: wrap;
}

.cd-meta .t-xs {
  font-size: var(--fs-ctrl);
}

.cd-readonly-tag {
  margin-left: var(--sp-1);
}

.cd-num {
  font-size: var(--fs-timer);
  font-weight: 700;
  font-family: var(--font-num);
  color: var(--primary);
  line-height: 1;
  min-width: 3.4em;
  text-align: center;
}

.cd-num.warn {
  color: var(--warning-text);
}

.cd-num.over {
  color: var(--error);
}

.cd-actions {
  display: flex;
  gap: var(--sp-1);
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

.overview-section-title {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin: 0 0 var(--sp-3);
  color: var(--text-1);
  font-size: var(--fs-h3);
  font-weight: 600;
  line-height: 1.4;
  flex-shrink: 0;
}
.overview-section-title::before {
  content: '';
  flex: none;
  width: .2em;
  height: .95em;
  border-radius: var(--radius-full);
  background: var(--primary);
}
.overview-section-title.blocked::before { background: var(--warning-text); }
.overview-section-title.overdue::before { background: var(--error); }
.overview-count {
  padding: .12em .58em;
  border-radius: var(--radius-full);
  background: var(--bg-page);
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.blocked .overview-count { background: var(--warning-bg); color: var(--text-2); }
.overdue .overview-count { background: var(--error-bg); color: var(--error-text); }
.overview-drill-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
  scroll-margin-block-start: var(--screen-shell-height, 56px);
}
.overview-drill-heading .overview-section-title { margin: 0; }

.dt-link {
  font-size: var(--fs-ctrl);
  font-weight: 400;
  white-space: nowrap;
}

.scroll-area {
  flex: 1 1 auto;
  overflow: auto;
  min-height: 0;
  max-height: clamp(240px, 44dvh, 640px);
}

.dpanel-ms .scroll-area {
  max-height: none;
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

/* ==================== 范围摘要 ==================== */
.scope-summary .sum-title {
  font-size: var(--fs-sm);
  color: var(--text-2);
  margin-bottom: var(--sp-3);
  overflow-wrap: anywhere;
}

.sum-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--sp-2);
}

.sum-cell {
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-1);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: flex-start;
  text-align: center;
  gap: var(--sp-1);
  min-width: 0;
  overflow: hidden;
}

.sum-cell .lbl {
  font-size: var(--fs-xs);
  color: var(--text-3);
  line-height: 1.25;
  white-space: nowrap;
}

.sum-cell .val {
  font-size: clamp(1.05rem, 0.2rem + 1.32cqi, 3.25rem);
  color: var(--primary);
  line-height: 1.15;
  white-space: nowrap;
  max-width: 100%;
}

.sum-cell-rate :deep(.pbar-wrap) {
  display: flex;
  flex-direction: column-reverse;
  align-items: center;
  justify-content: center;
  gap: var(--sp-1);
  width: 100%;
  max-width: 100%;
  min-width: 0;
}

.sum-cell-rate :deep(.pbar-track) {
  width: 85% !important;
  max-width: 100%;
  min-width: 0;
  height: clamp(5px, 0.34cqi, 12px);
}

.sum-cell-rate :deep(.t-num) {
  font-size: clamp(1.05rem, 0.2rem + 1.32cqi, 3.25rem);
  font-weight: 700;
  color: var(--primary);
  line-height: 1.15;
  white-space: nowrap;
  max-width: 100%;
}

.sum-cell-rate :deep(.t-3) {
  font-size: clamp(1.05rem, 0.2rem + 1.32cqi, 3.25rem);
  font-weight: 700;
  line-height: 1.15;
}

/* 紧凑项目状态分布条 */
.status-dist-grid {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1);
  margin-top: var(--sp-2);
}

.status-chip {
  display: inline-flex;
  align-items: center;
  gap: 0.32em;
  padding: 0.22em 0.52em;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-2);
  background: var(--bg-page);
  color: var(--text-2);
  font-size: var(--fs-xs);
  line-height: 1.25;
  cursor: pointer;
  transition: 0.15s;
}

.status-chip:hover,
.status-chip.active {
  border-color: var(--primary);
  background: var(--primary-bg);
  color: var(--primary);
}

.status-dot {
  width: 0.48em;
  height: 0.48em;
  border-radius: 50%;
  flex-shrink: 0;
}

.dot-active {
  background: var(--primary);
}

.dot-not-started {
  background: var(--text-4);
}

.dot-completed {
  background: var(--success);
}

.dot-paused {
  background: var(--warning);
}

.dot-events {
  background: var(--info);
  box-shadow: 0 0 0 2px var(--info-bg);
}

.status-lbl {
  white-space: nowrap;
}

.status-val {
  color: var(--text-1);
  font-weight: 600;
}

.status-chip.active .status-val,
.status-chip:hover .status-val {
  color: var(--primary);
}

/* 事件项目汇总卡片 */
.event-overview-bar {
  width: 100%;
  margin-top: var(--sp-2);
  padding: var(--sp-2) var(--sp-2);
  border-radius: var(--radius);
  border: 1px solid var(--border-2);
  background: var(--bg-page);
  text-align: left;
  cursor: pointer;
  transition: 0.15s;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.event-overview-bar:hover,
.event-overview-bar.active {
  border-color: var(--primary);
  background: var(--primary-bg);
}

.ev-bar-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
}

.ev-bar-title {
  color: var(--text-2);
  font-weight: 600;
}

.ev-bar-link {
  color: var(--primary);
  white-space: nowrap;
}

.ev-bar-metrics {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr)) minmax(0, 1.5fr);
  gap: var(--sp-1);
}

.ev-metric {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.ev-lbl {
  font-size: var(--fs-tag);
  color: var(--text-3);
  line-height: 1.2;
  white-space: nowrap;
}

.ev-val {
  font-size: var(--fs-sm);
  color: var(--text-1);
  line-height: 1.3;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.ev-val-time {
  font-size: var(--fs-xs);
  font-weight: 600;
}

.rank-event-pill {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  padding: 0.14em 0.55em;
  border-radius: var(--radius-sm);
  background: var(--info-bg);
  border: 1px solid var(--primary-border);
  color: var(--info-text);
  font-size: var(--fs-tag);
  line-height: 1.25;
  white-space: nowrap;
  flex-shrink: 0;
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

/* ==================== 中栏顶部 6 格指标卡 ==================== */
.kpi6 {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(clamp(88px, 6.2cqi, 210px), 1fr));
  gap: var(--sp-3);
}

.kpi6 .box {
  background: var(--bg-page);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: var(--sp-3) var(--sp-2);
  text-align: center;
  cursor: pointer;
  transition: 0.15s;
}

.kpi6 .box:hover,
.kpi6 .box.active {
  border-color: var(--primary);
  background: var(--primary-bg);
}

.kpi6 .num {
  font-size: var(--fs-kpi);
  font-weight: 700;
  color: var(--primary);
  font-family: var(--font-num);
  line-height: 1.12;
}

.kpi6 .num.red {
  color: var(--error);
}

.kpi6 .num.amber {
  color: var(--warning-text);
}

.kpi6 .num.green {
  color: var(--success-text);
}

.kpi6 .lbl {
  font-size: var(--fs-xs);
  color: var(--text-2);
  margin-top: var(--sp-1);
}

/* ==================== 排行条 ==================== */
.rank .row {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: 0.42em var(--sp-2);
  border-radius: var(--radius-sm);
  font-size: var(--fs-sm);
  color: var(--text-2);
  cursor: pointer;
}

.rank .row:hover,
.rank .row.selected {
  background: var(--primary-bg);
  color: var(--primary);
}

.rank .nm {
  flex: 0 1 48%;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rank .track {
  flex: 1 1 25%;
  min-width: 2.5em;
  height: clamp(6px, 0.42em, 16px);
  background: var(--border-2);
  border-radius: var(--radius-sm);
  overflow: hidden;
}

.rank .fill {
  display: block;
  height: 100%;
  background: var(--primary);
  border-radius: var(--radius-sm);
}

.rank .v {
  min-width: 3.4em;
  width: auto;
  flex-shrink: 0;
  text-align: right;
  font-family: var(--font-num);
  color: var(--text-1);
  font-size: var(--fs-xs);
  white-space: nowrap;
}

/* ==================== 清单 ==================== */
.dlist .row {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: 0.48em var(--sp-2);
  border-bottom: 1px dashed var(--border-2);
  color: var(--text-2);
  font-size: var(--fs-sm);
  cursor: pointer;
}

.dlist .row:hover {
  background: var(--bg-hover);
}

.dlist .row .nm {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-1);
  font-size: var(--fs-body);
}

.dlist .row .meta {
  color: var(--text-3);
  font-size: var(--fs-xs);
  white-space: nowrap;
  flex-shrink: 0;
}

.dlist .row .meta-warn {
  color: var(--warning-text);
  font-size: var(--fs-xs);
  overflow-wrap: anywhere;
}

.scol-c .dlist .row {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: var(--sp-1) var(--sp-2);
  align-items: start;
}

.scol-c .dlist .badge {
  grid-column: 1;
  grid-row: 1;
}

.scol-c .dlist .nm,
.scol-c .dlist .meta,
.scol-c .dlist .meta-warn {
  grid-column: 2;
  white-space: normal;
  overflow-wrap: anywhere;
  word-break: break-word;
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

.drill-block-reason {
  color: var(--warning-text);
  margin-top: 0.2em;
}

/* 下钻项目表列宽 */
.drill-proj-table .col-title { min-width: 10em; }
.drill-proj-table .col-group { width: 13%; min-width: 5.5em; }
.drill-proj-table .col-person { width: 11%; min-width: 5em; }
.drill-proj-table .col-rate { width: 18%; min-width: 7.5em; }
.drill-proj-table .col-num { width: 8%; min-width: 3.5em; }
.drill-proj-table .col-link { width: 11%; min-width: 5em; }

/* 下钻待办表列宽 */
.drill-todo-table .col-title { min-width: 11em; }
.drill-todo-table .col-proj { width: 19%; min-width: 7.5em; }
.drill-todo-table .col-person { width: 11%; min-width: 5em; }
.drill-todo-table .col-prio { width: 9%; min-width: 4.5em; }
.drill-todo-table .col-date { width: 13%; min-width: 6.8em; }
.drill-todo-table .col-status { width: 14%; min-width: 6.5em; }

/* 汇报模式待办表列宽与行内控件 */
.report-dtable .col-check {
  width: 2.2em;
  text-align: center;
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

.report-meta-details > summary::-webkit-details-marker {
  display: none;
}

.report-meta-details > summary::before {
  content: '▸';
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

.report-secondary-item {
  padding-left: var(--sp-3);
  border-left: 3px solid var(--border);
  min-width: 0;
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

.report-jira-error {
  font-size: var(--fs-tag);
  max-width: 14em;
  margin-top: 0.25em;
  overflow-wrap: anywhere;
  word-break: break-word;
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

/* ==================== 容器断点 ==================== */
@container (min-width: 820px) {
  .screen-bd {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    grid-template-areas: "center center" "left right";
  }
}

@container (max-width: 860px) {
  .report-secondary-grid {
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

@container (min-width: 1360px) {
  .screen:not(.is-report) {
    height: max(640px, calc(100dvh - var(--screen-shell-height, 56px)));
  }

  .screen.is-report {
    height: auto;
    min-height: calc(100dvh - var(--screen-shell-height, 56px));
  }

  .screen-bd {
    flex: 1 1 0%;
    grid-template-columns: minmax(0, 1fr) minmax(0, 2.4fr) minmax(0, 1fr);
    grid-template-areas: "left center right";
    grid-template-rows: minmax(0, 1fr);
  }

  /* 三栏固定视口高度下，给每一栏外层纵向滚动兜底，防止任意长内容把下方面板挤归零 */
  .scol {
    overflow-y: auto;
    overflow-x: hidden;
    overscroll-behavior: contain;
  }

  .dpanel-fill {
    flex: 1 1 0%;
    min-height: clamp(220px, 28dvh, 520px);
  }

  .dpanel-todos,
  .dpanel-drill {
    min-height: clamp(300px, 42dvh, 760px);
  }

  .scroll-area {
    flex: 1 1 0%;
    min-height: 0;
    max-height: none;
  }

  .scol-c .dlist .row {
    grid-template-columns: auto minmax(0, 1fr) minmax(0, 42%);
  }

  .scol-c .dlist .meta {
    grid-column: 3;
    grid-row: 1;
    text-align: right;
  }
}

@container (max-width: 655px) {
  .kpi6 {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }

  .ms-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
