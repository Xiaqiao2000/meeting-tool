<script setup lang="ts">
import ResponsiveTable from '@/components/ResponsiveTable.vue'
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { confirmLinkedCompletion } from '@/stores/jiraCompletion'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import AppModal from '@/components/AppModal.vue'
import ActionDropdown, { type DropdownMenuItem } from '@/components/ActionDropdown.vue'
import AiMark from '@/components/AiMark.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import JiraStatus from '@/components/JiraStatus.vue'
import JiraVerificationAction from '@/components/JiraVerificationAction.vue'
import JiraSyncModal from '@/components/JiraSyncModal.vue'
import ProgressBar from '@/components/ProgressBar.vue'
import UnifiedDateFilterBar from '@/components/UnifiedDateFilterBar.vue'
import ProjectEventRemediationPanel from './ProjectEventRemediationPanel.vue'
import ProjectFormDrawer from './ProjectFormDrawer.vue'
import ProjectNotesPanel from './ProjectNotesPanel.vue'
import ProjectSingleAnalyticsPanel from './ProjectSingleAnalyticsPanel.vue'
import ProjectSprintPanel from './ProjectSprintPanel.vue'
import ProjectSummariesPanel from './ProjectSummariesPanel.vue'
import ProjectTimelinePanel from './ProjectTimelinePanel.vue'
import TodoFormDrawer from './TodoFormDrawer.vue'
import TodoExcelImportModal from '@/views/todos/TodoExcelImportModal.vue'
import { api, ApiError } from '@/api/client'
import type {
  EventRemediationProjectRef,
  Meeting,
  Milestone,
  Project,
  ProjectHealthLevel,
  StatsSummary,
  Todo,
  WorkItem
} from '@/api/types'
import { useClientPagination, useKeyedPagination } from '@/composables/useClientPagination'
import { useLiveMeetingRefresh } from '@/composables/useLiveMeetingRefresh'
import { useJiraStatusRefresh } from '@/composables/useJiraStatusRefresh'
import {
  extractMeetingIdFromPath,
  parsePositiveIntQuery,
  parseSafeReturnPath,
  returnLabelForPath
} from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import {
  defaultDateFilterState,
  isCompletedDateFilterActive,
  isDateFilterActive,
  parseDateFilterFromQuery,
  serializeDateFilterToQuery,
  toWorkItemDateQuery,
  type UnifiedDateFilterState
} from '@/utils/dateRangeFilter'
import {
  calcRate,
  formatDateTime,
  priorityLabel,
  priorityTagClass,
  priorityWeight,
  projectStatusLabel,
  projectStatusTagClass,
  shortMd,
  mergeJiraFields,
  todoStatusMeta
} from '@/utils/format'
import {
  canDeleteJiraTodo,
  canRetryJiraTodo,
  needsVerification,
  formatJiraActionLabel
} from '@/utils/jiraActions'

const route = useRoute()
const router = useRouter()
const store = useAppStore()

const returnPath = computed(() => {
  return (
    parseSafeReturnPath(route.query.from) ||
    parseSafeReturnPath(window.history.state?.projectListReturn) ||
    '/projects'
  )
})

const returnLabel = computed(() => returnLabelForPath(returnPath.value))

const returnButtonLabel = computed(() =>
  returnLabel.value.startsWith('返回') ? returnLabel.value : `返回${returnLabel.value}`
)

const contextMeeting = ref<Meeting | null>(null)
let meetingRequestSeq = 0

const pendingTimers = new Set<ReturnType<typeof setTimeout>>()
let unmounted = false

function scheduleTimer(fn: () => void, delayMs: number) {
  if (unmounted) return
  const timer = setTimeout(() => {
    pendingTimers.delete(timer)
    if (unmounted) return
    fn()
  }, delayMs)
  pendingTimers.add(timer)
}

function clearPendingTimers() {
  for (const timer of pendingTimers) {
    clearTimeout(timer)
  }
  pendingTimers.clear()
}

const contextMeetingId = computed<number | null>(
  () => parsePositiveIntQuery(route.query.mid) || extractMeetingIdFromPath(returnPath.value)
)

const timelineLocation = computed(() => {
  const query: Record<string, string> = {}
  const safeFrom = parseSafeReturnPath(route.query.from)
  if (safeFrom) query.from = safeFrom
  const mid = parsePositiveIntQuery(route.query.mid)
  if (mid) query.mid = String(mid)
  return {
    path: `/projects/${projectId.value}/timeline`,
    query
  }
})

const loading = ref(true)
const notFound = ref(false)
const projectError = ref('')
const project = ref<Project | null>(null)
let projectRequestSeq = 0

type DetailTab = 'events' | 'milestones' | 'sprint' | 'analytics' | 'summaries' | 'board' | 'overview' | 'timeline'
const activeTab = ref<DetailTab>('milestones')
const initializedTab = ref(false)
const headerExpanded = ref(false)
const activeTabLabel = computed(() => {
  if (activeTab.value === 'events') return `事件 (${project.value?.event_count ?? 0})`
  if (activeTab.value === 'milestones') return `里程碑与待办 (${rawAllTodos.value.length})`
  if (activeTab.value === 'sprint') return '冲刺看板'
  if (activeTab.value === 'analytics') return '管理分析'
  if (activeTab.value === 'summaries') return '项目总结'
  if (activeTab.value === 'board') return '项目留言板'
  if (activeTab.value === 'overview') return '概览'
  return '时间线'
})

const projectViewMenuItems = computed<DropdownMenuItem[]>(() => {
  const p = project.value
  if (!p) return []
  const items: DropdownMenuItem[] = [
    isEventsProject.value
      ? { key: 'events', label: `事件 (${p.event_count ?? 0})`, active: activeTab.value === 'events' }
      : { key: 'milestones', label: `里程碑与待办 (${rawAllTodos.value.length})`, active: activeTab.value === 'milestones' },
    { key: 'sprint', label: p.sprint_active ? '冲刺看板 · 进行中' : '冲刺看板', active: activeTab.value === 'sprint' },
    { key: 'analytics', label: '管理分析', active: activeTab.value === 'analytics' },
    { key: 'summaries', label: '项目总结', active: activeTab.value === 'summaries', dividerBefore: true },
    { key: 'board', label: '项目留言板', active: activeTab.value === 'board' },
    { key: 'overview', label: '概览', active: activeTab.value === 'overview' },
    { key: 'timeline', label: '时间线', active: activeTab.value === 'timeline' }
  ]
  return items
})

const projectActionMenuItems = computed<DropdownMenuItem[]>(() => {
  const p = project.value
  if (!p) return []
  const items: DropdownMenuItem[] = [
    { key: 'summary', label: 'AI 一键总结', primary: true, title: '调用工具助手一键总结该项目（里程碑、待办、临期、逾期与行动建议）' },
    { key: 'export', label: '项目导出', href: api.projectExportUrl(p.id), download: true }
  ]
  if (store.canEditProjectMeta(p)) {
    items.push({ key: 'edit', label: '编辑项目', dividerBefore: true })
  }
  if (store.canDeleteProject(p)) {
    items.push({ key: 'delete', label: '删除项目', danger: true, dividerBefore: !store.canEditProjectMeta(p) })
  }
  return items
})

function onProjectActionSelect(key: string) {
  const p = project.value
  if (!p) return
  if (key === 'summary') store.requestProjectSummary(p)
  else if (key === 'edit') projectDrawerOpen.value = true
  else if (key === 'delete') openDeleteProjectModal()
}

const msMoreActionItems = computed<DropdownMenuItem[]>(() => {
  const items: DropdownMenuItem[] = []
  if (canCreateMs.value) {
    items.push({ key: 'add_ms', label: '+ 新增里程碑', primary: true })
  }
  if (filteredTodosWithDetails.value.length > 0) {
    items.push({
      key: 'toggle_details',
      label: allTodoDetailsExpanded.value ? '收起全部进展详情' : '展开全部进展详情',
      dividerBefore: items.length > 0
    })
  }
  if (canCreateTodo.value) {
    items.push({
      key: 'import_todo',
      label: '批量导入待办',
      disabled: !milestones.value.length,
      dividerBefore: items.length > 0,
      title: milestones.value.length ? '导入到当前项目' : '请先新增里程碑'
    })
    items.push({
      key: 'download_tpl',
      label: '下载待办模板',
      href: api.todosTemplateUrl(todoImportScope.value),
      download: '待办导入模板.xlsx'
    })
  }
  items.push({
    key: 'export_todo',
    label: '导出待办',
    href: todoExportHref.value,
    download: '待办清单.xlsx',
    dividerBefore: items.length > 0 && !canCreateTodo.value,
    title: isTodoDateActive.value ? '按所选日期导出全部待办，不限搜索和状态' : '导出本项目全部待办，不限搜索和状态'
  })
  return items
})

function onMsMoreActionSelect(key: string) {
  if (key === 'add_ms') openCreateMilestone()
  else if (key === 'toggle_details') toggleAllTodoDetails()
  else if (key === 'import_todo') todoImportOpen.value = true
}
const selectedRemediationEventId = computed<number | null>(() =>
  parsePositiveIntQuery(route.query.event)
)
const eventPanel = ref<InstanceType<typeof ProjectEventRemediationPanel> | null>(null)
function confirmLeaveEvent() {
  return !eventPanel.value?.hasUnsavedDraft() ||
    window.confirm('当前事件有未保存的报告、质检或评审修改，离开将丢失这些内容。确认继续？')
}

onBeforeRouteLeave(confirmLeaveEvent)
onBeforeRouteUpdate((to, from) => {
  const sameEvent = to.params.id === from.params.id &&
    parsePositiveIntQuery(to.query.event) === selectedRemediationEventId.value &&
    (!to.query.tab || to.query.tab === 'events') && !to.query.noteId && !to.query.todo_id
  return sameEvent || confirmLeaveEvent()
})

function handleBeforeUnload(event: BeforeUnloadEvent) {
  if (!eventPanel.value?.hasUnsavedDraft()) return
  event.preventDefault()
  event.returnValue = ''
}
const selectedNoteId = computed<number | null>(() =>
  parsePositiveIntQuery(route.query.noteId)
)

const todoDateFilter = ref<UnifiedDateFilterState>(
  parseDateFilterFromQuery(route.query as Record<string, unknown>)
)
const isTodoDateActive = computed(() => isDateFilterActive(todoDateFilter.value))
const isTodoCompletedDateActive = computed(() =>
  isCompletedDateFilterActive(todoDateFilter.value)
)
const todoDateQuerySignature = computed(() =>
  JSON.stringify(toWorkItemDateQuery(todoDateFilter.value))
)
const todoDateLoading = ref(false)
const todoDateError = ref('')
const dateMatchedWorkItems = ref<WorkItem[] | null>(null)
let todoDateReqSeq = 0
let todoDateAbortCtrl: AbortController | null = null

function buildProjectTabQuery(tab: DetailTab, eventId: number | null = null): Record<string, string> {
  const query: Record<string, string> = {}
  const safeFrom = parseSafeReturnPath(route.query.from)
  if (safeFrom) query.from = safeFrom
  const mid = parsePositiveIntQuery(route.query.mid)
  if (mid) query.mid = String(mid)
  query.tab = tab
  if (tab === 'events') {
    if (eventId) {
      query.event = String(eventId)
    }
    const remParsed = parseDateFilterFromQuery(route.query as Record<string, unknown>, 'rem_')
    Object.assign(query, serializeDateFilterToQuery(remParsed, 'rem_'))
  } else {
    Object.assign(query, serializeDateFilterToQuery(todoDateFilter.value))
  }
  return query
}

function selectDetailTab(tab: DetailTab) {
  // Let the route watcher switch panels only after leave guards accept the change.
  void router.replace({
    path: `/projects/${projectId.value}`,
    query: buildProjectTabQuery(tab, null)
  }).then((failure) => {
    if (!failure) headerExpanded.value = false
  })
}

function onSelectRemediationEvent(eventId: number | null) {
  activeTab.value = 'events'
  void router.replace({
    path: `/projects/${projectId.value}`,
    query: buildProjectTabQuery('events', eventId)
  })
}

function onJumpProjectEvent(target: EventRemediationProjectRef) {
  void router.push({
    path: `/projects/${target.id}`,
    query: buildProjectTabQuery('events', target.event_id)
  })
}

const collapsedMilestones = reactive(new Set<number>())
const todoScope = ref<'all' | 'open' | 'done'>('all')
const todoKeyword = ref('')
const recentCompletionId = ref<number | null>(null)
let locatedTodoId: number | null = null
let completionNoticeSeq = 0
const highlightedMsId = ref<number | null>(null)

const selectedTodoIds = ref<Set<number>>(new Set())

// Drawers & Modals
const projectDrawerOpen = ref(false)
const todoImportOpen = ref(false)

const todoDrawer = reactive({
  open: false,
  todo: null as Todo | null,
  defaultMilestoneId: null as number | null
})

const msModal = reactive({
  open: false,
  editing: null as Milestone | null,
  title: '',
  assignee: '',
  start_date: '',
  end_date: '',
  description: '',
  order: 0,
  titleError: '',
  dateError: '',
  saving: false
})

const deleteMsModal = reactive({
  open: false,
  milestone: null as Milestone | null,
  submitting: false
})

const deleteTodoModal = reactive({
  open: false,
  todo: null as Todo | null,
  submitting: false
})

const deleteProjectModal = reactive({
  open: false,
  openedVersion: 0,
  confirmName: '',
  error: '',
  submitting: false
})

const canConfirmDeleteProject = computed(() =>
  Boolean(
    project.value &&
      deleteProjectModal.confirmName.trim() === project.value.name.trim() &&
      !deleteProjectModal.submitting
  )
)

const blockModal = reactive({
  open: false,
  todos: [] as Todo[],
  review: false,
  reason: '',
  error: '',
  submitting: false
})

const jiraModalOpen = ref(false)
const singleJiraTodo = ref<Todo | null>(null)
const busyTodoIds = ref<Set<number>>(new Set())

const projectId = computed(() => Number(route.params.id))

const isEventsProject = computed(() => project.value?.group_kind === 'events')

const milestones = computed<Milestone[]>(() => {
  if (!project.value?.milestones) return []
  return project.value.milestones.slice().sort((a, b) => a.order - b.order || a.id - b.id)
})

const rawAllTodos = computed<Todo[]>(() => {
  return project.value?.todos || []
})

const allTodos = computed<Todo[]>(() => {
  if (!isTodoDateActive.value) {
    return rawAllTodos.value
  }
  if (!dateMatchedWorkItems.value) {
    return []
  }
  const rawMap = new Map<number, Todo>()
  for (const t of rawAllTodos.value) {
    rawMap.set(t.id, t)
  }
  const merged: Todo[] = []
  const seen = new Set<number>()
  for (const wi of dateMatchedWorkItems.value) {
    if (wi.item_kind !== 'todo' || seen.has(wi.id)) continue
    seen.add(wi.id)
    const base = rawMap.get(wi.id)
    if (base) {
      merged.push({
        ...wi,
        ...base,
        progress: base.progress ?? wi.progress,
        outcome: base.outcome ?? wi.outcome,
        impact: base.impact ?? wi.impact,
        next_steps: base.next_steps ?? wi.next_steps,
        created_at: base.created_at ?? wi.created_at,
        completed_at: base.completed_at ?? wi.completed_at
      })
    } else if (wi.project_id === projectId.value) {
      merged.push(wi)
    }
  }
  return merged
})

const TODO_EXTRA_FIELD_DEFS = [
  { key: 'description', label: '待办说明' },
  { key: 'progress', label: '当前进展' },
  { key: 'outcome', label: '交付成果' },
  { key: 'impact', label: '影响评估' },
  { key: 'next_steps', label: '后续推进' }
] as const

const expandedTodoExtraIds = ref<Set<number>>(new Set())

function todoExtraEntries(todo: Todo): Array<{ key: string; label: string; value: string }> {
  const out: Array<{ key: string; label: string; value: string }> = []
  for (const def of TODO_EXTRA_FIELD_DEFS) {
    const val = (todo[def.key] || '').trim()
    if (val) out.push({ key: def.key, label: def.label, value: val })
  }
  return out
}

function hasTodoDetails(todo: Todo): boolean {
  return todoExtraEntries(todo).length > 0
}

function toggleTodoExtra(todoId: number) {
  const next = new Set(expandedTodoExtraIds.value)
  if (next.has(todoId)) next.delete(todoId)
  else next.add(todoId)
  expandedTodoExtraIds.value = next
}

function isTodoExtraExpanded(todoId: number): boolean {
  return expandedTodoExtraIds.value.has(todoId)
}

const filteredTodosWithDetails = computed(() =>
  filteredTodos.value.filter((t) => hasTodoDetails(t))
)

const allTodoDetailsExpanded = computed(
  () =>
    filteredTodosWithDetails.value.length > 0 &&
    filteredTodosWithDetails.value.every((t) => expandedTodoExtraIds.value.has(t.id))
)

function toggleAllTodoDetails() {
  if (allTodoDetailsExpanded.value) {
    expandedTodoExtraIds.value = new Set()
  } else {
    expandedTodoExtraIds.value = new Set(filteredTodosWithDetails.value.map((t) => t.id))
  }
}

function milestoneTableColspan(msId: number): number {
  return (
    6 +
    (hasAnyBatchableTodoInMilestone(msId) ? 1 : 0) +
    (hasAnyTodoActionInMilestone(msId) ? 1 : 0)
  )
}

const todoExportHref = computed(() => {
  if (!project.value) return '#'
  return api.todosExportUrl({
    project_id: project.value.id,
    include_done: true,
    ...toWorkItemDateQuery(todoDateFilter.value)
  })
})

function cancelTodoDateRequest() {
  todoDateReqSeq += 1
  if (todoDateAbortCtrl) {
    todoDateAbortCtrl.abort()
    todoDateAbortCtrl = null
  }
  todoDateLoading.value = false
}

async function loadTodoDateMatches(silent = false) {
  const proj = project.value
  if (!isDateFilterActive(todoDateFilter.value) || !proj || proj.group_kind === 'events') {
    cancelTodoDateRequest()
    todoDateError.value = ''
    dateMatchedWorkItems.value = null
    return
  }

  if (todoDateAbortCtrl) {
    todoDateAbortCtrl.abort()
  }
  const ctrl = new AbortController()
  todoDateAbortCtrl = ctrl
  const seq = ++todoDateReqSeq
  const targetPid = proj.id

  if (!silent) {
    todoDateLoading.value = true
    todoDateError.value = ''
    dateMatchedWorkItems.value = null
  }

  try {
    const rows = await api.listWorkItems(
      {
        scope: 'all',
        project_id: targetPid,
        archived: store.isArchivedProject(proj) ? 1 : undefined,
        kind: 'todo',
        ...toWorkItemDateQuery(todoDateFilter.value)
      },
      ctrl.signal
    )
    if (ctrl.signal.aborted || seq !== todoDateReqSeq || projectId.value !== targetPid) return
    const items = (Array.isArray(rows) ? rows : []).filter((r) => r.item_kind === 'todo')
    // 同步更新详情中的 Jira 字段，清除日期筛选后也保留这次回查结果。
    if (project.value === proj && proj.todos) proj.todos = mergeJiraFields(proj.todos, items)
    dateMatchedWorkItems.value = items
    todoDateError.value = ''

    if (!silent && (focusedTodo.value || route.query.ms)) applyRouteQueryBehavior()
  } catch (err) {
    if (ctrl.signal.aborted || seq !== todoDateReqSeq || projectId.value !== targetPid) return
    if (!silent || (err instanceof ApiError && (err.status === 401 || err.status === 403))) {
      dateMatchedWorkItems.value = null
    }
    todoDateError.value =
      err instanceof ApiError && err.message
        ? err.message
        : err instanceof Error && err.message
          ? err.message
          : '按任务日期筛选项目待办失败，请重试'
  } finally {
    if (seq === todoDateReqSeq) {
      todoDateLoading.value = false
      todoDateAbortCtrl = null
    }
  }
}

function syncTodoDateToUrl() {
  const nextQuery: Record<string, string> = {}
  for (const [k, v] of Object.entries(route.query)) {
    if (['date_by', 'date_preset', 'date_from', 'date_to', 'todo_id', 'ms'].includes(k)) continue
    if (typeof v === 'string' && v !== '') nextQuery[k] = v
    else if (Array.isArray(v) && typeof v[0] === 'string' && v[0] !== '') nextQuery[k] = v[0]
  }
  Object.assign(nextQuery, serializeDateFilterToQuery(todoDateFilter.value))
  void router.replace({
    path: `/projects/${projectId.value}`,
    query: nextQuery
  })
}

function onTodoDateFilterChange(next: UnifiedDateFilterState) {
  todoDateFilter.value = next
  syncTodoDateToUrl()
}

function resetTodoFilters() {
  todoScope.value = 'all'
  todoKeyword.value = ''
  if (isTodoDateActive.value) onTodoDateFilterChange(defaultDateFilterState())
}

const focusedTodo = computed(() => {
  const id = parsePositiveIntQuery(route.query.todo_id)
  if (!id) return null
  return rawAllTodos.value.find((todo) => todo.id === id) ?? null
})

const recentCompletion = computed(() =>
  rawAllTodos.value.find(t => t.id === recentCompletionId.value && t.status === 'done')
)
const milestoneMap = computed(() => new Map(milestones.value.map(m => [m.id, m])))
const keyword = computed(() => todoKeyword.value.trim().toLowerCase())
const hasTodoFilters = computed(() => isTodoDateActive.value || !!keyword.value || todoScope.value !== 'all')
const searchedTodos = computed(() => {
  if (!keyword.value) return allTodos.value
  return allTodos.value.filter(t => [
    t.title, t.jira_key, t.assignee, store.personName(t.assignee), milestoneMap.value.get(t.milestone_id)?.title
  ].some(value => value?.toLowerCase().includes(keyword.value)))
})
const todoScopes = computed(() => {
  const total = searchedTodos.value.length
  const done = searchedTodos.value.filter(t => t.status === 'done').length
  return [
    { key: 'all', label: '全部', count: total },
    { key: 'open', label: '未完成', count: total - done },
    { key: 'done', label: '已完成', count: done }
  ] as const
})
const filteredTodos = computed(() => {
  if (todoScope.value === 'all') return searchedTodos.value
  return searchedTodos.value.filter(t => (t.status === 'done') === (todoScope.value === 'done'))
})

function compareTodos(a: Todo, b: Todo) {
  if (a.status === 'done' && b.status === 'done') {
    const ca = a.completed_at || ''
    const cb = b.completed_at || ''
    return ca === cb ? b.id - a.id : ca < cb ? 1 : -1
  }
  if (a.status === 'done') return 1
  if (b.status === 'done') return -1
  const priority = priorityWeight(a.priority) - priorityWeight(b.priority)
  if (priority !== 0) return priority
  const ea = a.end_date || '9999-99-99'
  const eb = b.end_date || '9999-99-99'
  return ea === eb ? a.id - b.id : ea < eb ? -1 : 1
}

// The table, pagination, direct links and Jira polling all use the same row order.
const todosByMilestone = computed(() => {
  const groups = new Map<number, Todo[]>()
  for (const t of filteredTodos.value) {
    const rows = groups.get(t.milestone_id)
    if (rows) rows.push(t)
    else groups.set(t.milestone_id, [t])
  }
  for (const rows of groups.values()) rows.sort(compareTodos)
  return groups
})

function milestoneTodos(msId: number) {
  return todosByMilestone.value.get(msId) ?? []
}

const visibleMilestones = computed(() => hasTodoFilters.value
  ? milestones.value.filter(m => todosByMilestone.value.has(m.id))
  : milestones.value)
const MS_TODO_PAGE_SIZE = 10
const msPagination = useClientPagination(visibleMilestones, 8)
const msTodoPagination = useKeyedPagination(MS_TODO_PAGE_SIZE)
const overviewMsPagination = useClientPagination(milestones, 10)

function visibleMilestoneTodos() {
  return msPagination.items.value
    .filter(m => !collapsedMilestones.has(m.id))
    .flatMap(m => msTodoPagination.slice(m.id, milestoneTodos(m.id), MS_TODO_PAGE_SIZE))
}

useJiraStatusRefresh(() => {
  if (loading.value || !store.state.user || project.value?.id !== projectId.value) return {}
  if (activeTab.value === 'overview' && isEventsProject.value && focusedTodo.value?.status === 'done') {
    return { todos: [focusedTodo.value] }
  }
  if (activeTab.value !== 'milestones' || isEventsProject.value) return {}
  const visible = visibleMilestoneTodos()
  // 日期筛选时表格使用合并后的副本，更新时需落到原始详情行。
  const originals = isTodoDateActive.value ? new Map(rawAllTodos.value.map(t => [t.id, t])) : null
  return {
    todos: visible.filter(t => !busyTodoIds.value.has(t.id)).map(t => originals?.get(t.id) ?? t)
  }
}, () => projectRequestSeq + todoDateReqSeq)

function locateMilestonePage(msId: number) {
  const realIdx = visibleMilestones.value.findIndex((m) => m.id === msId)
  if (realIdx >= 0) {
    msPagination.goToIndex(realIdx)
  }
}

const projectStats = computed<StatsSummary>(() => {
  if (project.value?.stats) return project.value.stats
  const list = rawAllTodos.value
  const total = list.length
  const done = list.filter((t) => t.status === 'done').length
  const open = total - done
  const overdue = list.filter((t) => t.overdue && t.status !== 'done').length
  const blocked = list.filter((t) => Boolean(t.block_reason) && t.status !== 'done').length
  return { total, open, done, overdue, blocked }
})

const projectRate = computed(() => calcRate(projectStats.value.done, projectStats.value.total))

const healthReasonsOpen = ref(false)

const DETAIL_HEALTH_LABELS: Record<ProjectHealthLevel, string> = {
  normal: '正常',
  attention: '关注',
  risk: '风险',
  severe: '严重'
}

function isDetailHealthLevel(raw: unknown): raw is ProjectHealthLevel {
  return raw === 'normal' || raw === 'attention' || raw === 'risk' || raw === 'severe'
}

const projectHealth = computed(() => {
  const proj = project.value
  if (!proj || !isDetailHealthLevel(proj.health)) {
    return null
  }

  const level = proj.health
  const days = typeof proj.days_since_update === 'number' ? proj.days_since_update : null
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
    label: DETAIL_HEALTH_LABELS[level],
    reasons,
    daysSinceUpdate: days
  }
})

const liveHostMeeting = computed<Meeting | null>(() =>
  contextMeeting.value &&
  contextMeeting.value.id === contextMeetingId.value &&
  project.value &&
  store.isLiveHostOfMeeting(contextMeeting.value, project.value.id)
    ? contextMeeting.value
    : null
)

const showLiveHostBanner = computed(() =>
  Boolean(
    project.value &&
      liveHostMeeting.value &&
      !store.isDedicatedAdmin.value &&
      !store.involvesProject(project.value)
  )
)

const canCreateTodo = computed(() =>
  store.canCreateTodoInProject(project.value, liveHostMeeting.value)
)
const todoImportScope = computed(() => ({
  project_id: projectId.value,
  meeting_id: liveHostMeeting.value?.id
}))
const canCreateMs = computed(() => store.canCreateMilestone(project.value, liveHostMeeting.value))

function canOperateTodo(todo: Todo): boolean {
  return store.canEditTodoInProject(todo, project.value, liveHostMeeting.value)
}

function canCompleteTodo(todo: Todo): boolean {
  return store.canCompleteTodoInProject(todo, project.value, liveHostMeeting.value)
}

function canDeleteTodo(todo: Todo): boolean {
  return store.canDeleteTodoInProject(todo, project.value)
}

function canSelectTodoForBatch(todo: Todo): boolean {
  return todo.status !== 'done' && (canOperateTodo(todo) || canInlineCreateJira(todo))
}

function hasAnyBatchableTodoInMilestone(msId: number): boolean {
  return milestoneTodos(msId).some((t) => canSelectTodoForBatch(t))
}

function hasAnyTodoAction(todo: Todo): boolean {
  return canCompleteTodo(todo) || canOperateTodo(todo) || canDeleteTodo(todo)
}

function hasAnyTodoActionInMilestone(msId: number): boolean {
  return milestoneTodos(msId).some((t) => hasAnyTodoAction(t))
}

const milestoneAssigneeOptions = computed(() => {
  const followers = store.filterSelectableMemberIds(project.value?.followers || [])
  const options = followers
    .filter((uid) => {
      const p = store.personOf(uid)
      return Boolean(p && p.active && p.role !== 'pending')
    })
    .map((uid) => ({
      id: uid,
      name: store.personName(uid),
      disabled: false,
      inactive: false,
      historical: false
    }))
  if (
    msModal.editing &&
    msModal.assignee &&
    !options.some((item) => item.id === msModal.assignee)
  ) {
    const current = store.personOf(msModal.assignee)
    if (!current || current.role !== 'pending') {
      options.unshift({
        id: msModal.assignee,
        name: store.personName(msModal.assignee),
        disabled: true,
        inactive: Boolean(current && !current.active),
        historical: store.isPickerHiddenPerson(msModal.assignee)
      })
    }
  }
  return options
})

function canInlineCreateJira(todo: Todo): boolean {
  return store.canCreateTodoJira(todo, project.value, liveHostMeeting.value)
}

function canRetryJira(todo: Todo): boolean {
  return canRetryJiraTodo(todo, store.canManageTodoJira(todo, project.value))
}

function milestoneStats(m: Milestone, useRaw = false): StatsSummary & { rate: number | null } {
  const source = useRaw ? rawAllTodos.value : allTodos.value
  const list = source.filter((t) => t.milestone_id === m.id)
  const total = list.length
  const done = list.filter((t) => t.status === 'done').length
  const open = total - done
  const overdue = list.filter((t) => t.overdue && t.status !== 'done').length
  const blocked = list.filter((t) => Boolean(t.block_reason) && t.status !== 'done').length
  return {
    total,
    open,
    done,
    overdue,
    blocked,
    rate: calcRate(done, total)
  }
}

function showTodoPage(todo: Todo): boolean {
  const rows = milestoneTodos(todo.milestone_id)
  const index = rows.findIndex(t => t.id === todo.id)
  if (index < 0) return false
  locateMilestonePage(todo.milestone_id)
  collapsedMilestones.delete(todo.milestone_id)
  msTodoPagination.setPage(todo.milestone_id, Math.floor(index / MS_TODO_PAGE_SIZE) + 1, rows.length)
  return true
}

async function locateRecentCompletion(todo: Todo) {
  if (!showTodoPage(todo)) {
    resetTodoFilters()
    await nextTick()
    if (!showTodoPage(todo)) return
  }
  locatedTodoId = todo.id
  await nextTick()
  const row = document.querySelector(`[data-todo-id="${todo.id}"]`)
  row?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

function applyRouteQueryBehavior(applyDefault = false) {
  if (project.value?.id !== projectId.value) return
  locatedTodoId = null
  const isEvents = project.value.group_kind === 'events'
  const tabQ = route.query.tab
  const todo = focusedTodo.value
  const msId = todo?.milestone_id ?? parsePositiveIntQuery(route.query.ms)

  if (isEvents && todo?.status === 'done') {
    activeTab.value = 'overview'
    return
  }
  if (isEvents && (tabQ === 'event_records' || tabQ === 'milestones' || msId)) {
    onSelectRemediationEvent(selectedRemediationEventId.value)
    return
  }
  if (msId) {
    activeTab.value = 'milestones'
    if (isTodoDateActive.value && !dateMatchedWorkItems.value) return
    if (todo) {
      if (!showTodoPage(todo)) return
    } else {
      locateMilestonePage(msId)
      collapsedMilestones.delete(msId)
    }
    highlightedMsId.value = msId
    scheduleTimer(() => {
      const el = todo
        ? document.querySelector(`[data-todo-id="${todo.id}"]`)
        : document.querySelector(`[data-ms-id="${msId}"]`)
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
    }, 80)
    return
  }

  if (
    tabQ === 'overview' ||
    tabQ === 'timeline' ||
    tabQ === 'milestones' ||
    tabQ === 'sprint' ||
    tabQ === 'analytics' ||
    tabQ === 'summaries' ||
    tabQ === 'board'
  ) {
    activeTab.value = tabQ
    return
  }

  if (selectedNoteId.value) {
    activeTab.value = 'board'
    return
  }

  if (tabQ === 'events' || tabQ === 'event_records' || selectedRemediationEventId.value) {
    activeTab.value = isEvents ? 'events' : 'milestones'
    return
  }

  if (applyDefault) {
    activeTab.value = isEvents ? 'events' : 'milestones'
  } else if (!isEvents && activeTab.value === 'events') {
    activeTab.value = 'milestones'
  }
}

const readingContextMeeting = ref(false)
useLiveMeetingRefresh(
  () => !readingContextMeeting.value && store.state.user && contextMeeting.value?.id === contextMeetingId.value &&
    contextMeeting.value?.projects?.some(p => p.id === projectId.value) ? contextMeeting.value : null,
  updated => {
    contextMeeting.value = updated
    void loadProject(true)
  },
  () => { contextMeeting.value = null }
)

async function loadContextMeeting() {
  const seq = ++meetingRequestSeq
  const mid = contextMeetingId.value
  readingContextMeeting.value = Boolean(mid)
  if (!mid) {
    contextMeeting.value = null
    return
  }
  try {
    const data = await api.getMeeting(mid)
    if (seq !== meetingRequestSeq || mid !== contextMeetingId.value) return
    contextMeeting.value = data
  } catch {
    if (seq === meetingRequestSeq) {
      contextMeeting.value = null
    }
  } finally {
    if (seq === meetingRequestSeq) readingContextMeeting.value = false
  }
}

async function loadProject(silent = false) {
  const seq = ++projectRequestSeq
  const id = projectId.value
  if (project.value?.id !== id) project.value = null
  projectError.value = ''
  if (!id || Number.isNaN(id)) {
    notFound.value = true
    loading.value = false
    return false
  }
  if (!silent) loading.value = true
  notFound.value = false
  try {
    const data = await api.getProject(id)
    if (seq !== projectRequestSeq || id !== projectId.value) return true
    // 先检查用户是否还停留在目标行所在页，避免后台同步打断手动翻页、折叠或筛选。
    const focusId = locatedTodoId ?? focusedTodo.value?.id ?? recentCompletion.value?.id
    const follow = silent && focusId && activeTab.value === 'milestones' && data.group_kind !== 'events'
      && visibleMilestoneTodos().some(t => t.id === focusId)
    project.value = data
    if (follow && !visibleMilestoneTodos().some(t => t.id === focusId)) {
      const fresh = rawAllTodos.value.find(t => t.id === focusId)
      if (fresh) showTodoPage(fresh)
    }
    if (!recentCompletion.value) recentCompletionId.value = null

    // Clean up selected todo IDs that are no longer active or batch-operable
    const validIds = new Set(
      (data.todos || [])
        .filter(canSelectTodoForBatch)
        .map((t) => t.id)
    )
    const nextSel = new Set<number>()
    selectedTodoIds.value.forEach((id) => {
      if (validIds.has(id)) nextSel.add(id)
    })
    selectedTodoIds.value = nextSel

    if (!initializedTab.value) {
      applyRouteQueryBehavior(true)
      initializedTab.value = true
    } else if (data.group_kind === 'events' && activeTab.value === 'milestones') {
      onSelectRemediationEvent(null)
    } else if (data.group_kind !== 'events' && activeTab.value === 'events') {
      selectDetailTab('milestones')
    }
    if (isDateFilterActive(todoDateFilter.value) && data.group_kind !== 'events') {
      await loadTodoDateMatches(silent && dateMatchedWorkItems.value !== null)
    }
    return true
  } catch (err) {
    if (seq !== projectRequestSeq || id !== projectId.value) return true
    if (err instanceof ApiError && [401, 403, 404].includes(err.status)) {
      project.value = null
      notFound.value = true
    } else {
      projectError.value = project.value?.id === id
        ? '刷新项目详情失败，当前显示上次加载结果。'
        : '加载项目详情失败。'
    }
    return false
  } finally {
    if (seq === projectRequestSeq) loading.value = false
  }
}

function onProjectSaved(saved: Project) {
  if (saved.id !== projectId.value) return
  if (project.value && !isEventsProject.value && saved.group_kind === 'events') {
    project.value = { ...project.value, ...saved }
    onSelectRemediationEvent(null)
  }
  loadProject(true)
}

function openDeleteProjectModal() {
  if (!project.value || !store.canDeleteProject(project.value)) return
  deleteProjectModal.openedVersion = project.value.version
  deleteProjectModal.confirmName = ''
  deleteProjectModal.error = ''
  deleteProjectModal.open = true
}

async function confirmDeleteProject() {
  if (!project.value || !canConfirmDeleteProject.value || deleteProjectModal.submitting) return
  const target = project.value
  const targetProjectId = target.id
  deleteProjectModal.submitting = true
  deleteProjectModal.error = ''
  try {
    await api.deleteProject(targetProjectId, deleteProjectModal.openedVersion)
    store.emitLiveSync('project', { projectId: targetProjectId })
    if (unmounted || projectId.value !== targetProjectId) return
    deleteProjectModal.open = false
    store.toast('项目已删除，可在归档管理回收站恢复', 'success')
    router.replace(returnPath.value)
  } catch (err) {
    if (unmounted || projectId.value !== targetProjectId) return
    const msg =
      err instanceof ApiError
        ? err.message
        : err instanceof Error && err.message
          ? err.message
          : '删除项目失败'
    deleteProjectModal.error = msg
    store.notifyError(err, '删除项目失败')
  } finally {
    deleteProjectModal.submitting = false
  }
}

function toggleMilestone(msId: number) {
  if (collapsedMilestones.has(msId)) collapsedMilestones.delete(msId)
  else collapsedMilestones.add(msId)
}

function jumpToMilestone(msId: number) {
  if (!visibleMilestones.value.some(m => m.id === msId)) resetTodoFilters()
  activeTab.value = 'milestones'
  void router.replace({
    path: `/projects/${projectId.value}`,
    query: buildProjectTabQuery('milestones', null)
  })
  locateMilestonePage(msId)
  collapsedMilestones.delete(msId)
  highlightedMsId.value = msId
  nextTick(() => {
    const el = document.querySelector(`[data-ms-id="${msId}"]`)
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  })
}

function followersDisplay(followers: string[]) {
  const names = (followers || []).map((uid) => store.personName(uid))
  if (names.length === 0) return { short: '—', full: '' }
  const short = names.slice(0, 3).join('、') + (names.length > 3 ? ` +${names.length - 3}` : '')
  return { short, full: names.join('、') }
}

const followerWorkloads = computed(() => {
  const followers = project.value?.followers || []
  return followers.map((uid) => {
    const list = rawAllTodos.value.filter((t) => t.assignee === uid)
    const done = list.filter((t) => t.status === 'done').length
    const open = list.length - done
    const overdue = list.filter((t) => t.overdue && t.status !== 'done').length
    const blocked = list.filter((t) => Boolean(t.block_reason) && t.status !== 'done').length
    return {
      id: uid,
      name: store.personName(uid),
      total: list.length,
      open,
      done,
      overdue,
      blocked
    }
  })
})

const followerWorkloadsPagination = useClientPagination(followerWorkloads, 10)

// ---- Milestone CRUD ----
function openCreateMilestone() {
  if (!canCreateMs.value) return
  msModal.editing = null
  msModal.title = ''
  msModal.assignee = ''
  msModal.start_date = ''
  msModal.end_date = ''
  msModal.description = ''
  msModal.order = milestones.value.length
  msModal.titleError = ''
  msModal.dateError = ''
  msModal.open = true
}

function openEditMilestone(m: Milestone) {
  msModal.editing = m
  msModal.title = m.title || ''
  msModal.assignee = m.assignee || ''
  msModal.start_date = m.start_date || ''
  msModal.end_date = m.end_date || ''
  msModal.description = m.description || ''
  msModal.order = m.order ?? 0
  msModal.titleError = ''
  msModal.dateError = ''
  msModal.open = true
}

async function saveMilestone() {
  if (msModal.saving) return
  msModal.titleError = ''
  msModal.dateError = ''
  const title = msModal.title.trim()
  if (!title) {
    msModal.titleError = '请输入里程碑标题'
    return
  }
  if (title.length > 30) {
    msModal.titleError = '里程碑标题不能超过 30 个字'
    return
  }
  if (msModal.start_date && msModal.end_date && msModal.start_date > msModal.end_date) {
    msModal.dateError = '开始日期不能晚于结束日期'
    return
  }
  if (!project.value) return
  const targetProjectId = project.value.id

  msModal.saving = true
  try {
    let createdId: number | null = null
    if (msModal.editing) {
      const prevAssignee = msModal.editing.assignee || ''
      const patch: {
        version: number
        title: string
        description: string
        assignee?: string | null
        start_date: string | null
        end_date: string | null
        order: number
      } = {
        version: msModal.editing.version,
        title,
        description: msModal.description.trim(),
        start_date: msModal.start_date ? msModal.start_date : null,
        end_date: msModal.end_date ? msModal.end_date : null,
        order: Math.max(0, Math.floor(Number(msModal.order) || 0))
      }
      if (msModal.assignee !== prevAssignee) {
        patch.assignee = msModal.assignee ? msModal.assignee : null
      }
      await api.updateMilestone(msModal.editing.id, patch)
      store.toast('里程碑已更新', 'success')
    } else {
      const created = await api.createMilestone({
        project_id: targetProjectId,
        meeting_id: liveHostMeeting.value?.id,
        title,
        description: msModal.description.trim(),
        assignee: msModal.assignee ? msModal.assignee : null,
        start_date: msModal.start_date ? msModal.start_date : null,
        end_date: msModal.end_date ? msModal.end_date : null,
        order: Math.max(0, Math.floor(Number(msModal.order) || 0))
      })
      createdId = created.id
      store.toast('里程碑已创建', 'success')
    }

    store.emitLiveSync('project', { projectId: targetProjectId })
    if (unmounted || projectId.value !== targetProjectId) return
    msModal.open = false
    await loadProject(true)
    if (createdId !== null && projectId.value === targetProjectId) {
      resetTodoFilters()
      locateMilestonePage(createdId)
    }
  } catch (err) {
    if (!unmounted && projectId.value === targetProjectId) {
      store.notifyError(err, '保存里程碑失败')
    }
  } finally {
    msModal.saving = false
  }
}

function askDeleteMilestone(m: Milestone) {
  const existingTodos = rawAllTodos.value.filter((t) => t.milestone_id === m.id)
  if (existingTodos.length > 0) {
    store.toast(
      `该里程碑下仍有 ${existingTodos.length} 条待办（含已完成），请先移走或删除待办后再删除里程碑`,
      'error'
    )
    return
  }
  deleteMsModal.milestone = m
  deleteMsModal.open = true
}

async function confirmDeleteMilestone() {
  const m = deleteMsModal.milestone
  if (!m || !project.value || deleteMsModal.submitting) return
  const targetProjectId = project.value.id
  deleteMsModal.submitting = true
  try {
    await api.deleteMilestone(m.id, m.version)
    store.emitLiveSync('project', { projectId: targetProjectId })
    if (unmounted || projectId.value !== targetProjectId) return
    deleteMsModal.open = false
    collapsedMilestones.delete(m.id)
    store.toast('里程碑已删除', 'success')
    await loadProject(true)
  } catch (err) {
    if (!unmounted && projectId.value === targetProjectId) {
      store.notifyError(err, '删除里程碑失败')
    }
  } finally {
    deleteMsModal.submitting = false
  }
}

// ---- Todo CRUD & Inline Actions ----
function openCreateTodo(msId?: number) {
  if (milestones.value.length === 0) {
    store.toast('请先新增至少一个里程碑', 'info')
    return
  }
  todoDrawer.todo = null
  todoDrawer.defaultMilestoneId = msId || milestones.value[0]?.id || null
  todoDrawer.open = true
}

function openEditTodo(todo: Todo) {
  todoDrawer.todo = todo
  todoDrawer.defaultMilestoneId = todo.milestone_id
  todoDrawer.open = true
}

function notifyCompletion(id: number) {
  const seq = ++completionNoticeSeq
  recentCompletionId.value = id
  scheduleTimer(() => {
    if (seq === completionNoticeSeq) recentCompletionId.value = null
  }, 12000)
}

async function onTodoSaved(saved: Todo) {
  const targetProjectId = projectId.value
  const completed = saved.status === 'done' && todoDrawer.todo?.status !== 'done'
  if (!await loadProject(true) || unmounted || targetProjectId !== projectId.value) return
  const fresh = rawAllTodos.value.find(t => t.id === saved.id)
  if (!fresh) return
  if (completed && fresh.status === 'done') notifyCompletion(saved.id)
  else showTodoPage(fresh)
  return fresh
}

async function onTodoSavedAndJira(saved: Todo) {
  const fresh = await onTodoSaved(saved)
  if (fresh) openSingleJira(fresh)
}

function markTodoBusy(id: number, busy: boolean) {
  const next = new Set(busyTodoIds.value)
  if (busy) next.add(id)
  else next.delete(id)
  busyTodoIds.value = next
}

async function handleCompleteTodo(todo: Todo) {
  if (!canCompleteTodo(todo)) {
    store.toast('仅待办跟进人本人、项目参与 SRE/管理员或进行中会议主持人可勾选完成', 'info')
    return
  }
  if (busyTodoIds.value.has(todo.id)) return
  if (!(await confirmLinkedCompletion(todo, 'done', project.value))) return
  const targetProjectId = projectId.value
  markTodoBusy(todo.id, true)
  try {
    const saved = await api.updateTodo(todo.id, {
      status: 'done',
      version: todo.version,
      ...(liveHostMeeting.value ? { meeting_id: liveHostMeeting.value.id } : {})
    })
    store.emitLiveSync('todo', { projectId: targetProjectId })
    if (unmounted || projectId.value !== targetProjectId) return
    notifyCompletion(todo.id)
    await loadProject(true)
    if (saved.sync_state === 'queued' && projectId.value === targetProjectId) {
      scheduleTimer(() => {
        if (projectId.value === targetProjectId) loadProject(true)
      }, 1500)
    }
  } catch (err) {
    store.notifyError(err, '完成待办失败')
  } finally {
    markTodoBusy(todo.id, false)
  }
}

async function handleReopenTodo(todo: Todo) {
  if (!canCompleteTodo(todo)) {
    store.toast('仅待办跟进人本人、项目参与 SRE/管理员或进行中会议主持人可取消完成', 'info')
    return
  }
  if (busyTodoIds.value.has(todo.id)) return
  const targetProjectId = projectId.value
  markTodoBusy(todo.id, true)
  try {
    await api.updateTodo(todo.id, {
      status: 'open',
      version: todo.version,
      ...(liveHostMeeting.value ? { meeting_id: liveHostMeeting.value.id } : {})
    })
    store.emitLiveSync('todo', { projectId: targetProjectId })
    if (unmounted || projectId.value !== targetProjectId) return
    if (recentCompletionId.value === todo.id) recentCompletionId.value = null
    store.toast('已取消完成', 'success')
    await loadProject(true)
    if (unmounted || projectId.value !== targetProjectId) return
    showTodoPage(todo)
    if (todo.jira_key && !todo.jira_gateway && projectId.value === targetProjectId) {
      scheduleTimer(() => {
        if (projectId.value === targetProjectId) loadProject(true)
      }, 1500)
    }
  } catch (err) {
    store.notifyError(err, '取消完成失败')
  } finally {
    markTodoBusy(todo.id, false)
  }
}

function openBlockTodoModal(todo: Todo) {
  blockModal.todos = [todo]
  blockModal.reason = todo.block_reason || ''
  blockModal.error = ''
  blockModal.review = false
  blockModal.open = true
}

function openBatchBlockModal() {
  const list = selectedTodos.value.filter((t) => canOperateTodo(t))
  if (list.length === 0) {
    store.toast('所选待办中没有您可编辑标记阻塞的条目', 'error')
    return
  }
  blockModal.todos = list
  blockModal.reason = ''
  blockModal.error = ''
  blockModal.review = false
  blockModal.open = true
}

async function confirmBlockModal() {
  if (blockModal.submitting || !blockModal.todos.length) return
  const reason = blockModal.reason.trim()
  if (!reason) {
    blockModal.error = '请填写阻塞原因'
    return
  }
  if (reason.length > 200) {
    blockModal.error = '阻塞原因不能超过 200 字'
    return
  }
  const targetProjectId = projectId.value
  const meetingExtra = liveHostMeeting.value ? { meeting_id: liveHostMeeting.value.id } : {}
  blockModal.submitting = true
  blockModal.error = ''
  const succeededIds = new Set<number>()
  const failedTodos: Todo[] = []
  let firstErr: unknown = null
  try {
    for (const t of blockModal.todos) {
      try {
        await api.updateTodo(t.id, {
          block_reason: reason,
          version: t.version,
          ...meetingExtra
        })
        succeededIds.add(t.id)
      } catch (err) {
        failedTodos.push(t)
        if (!firstErr) firstErr = err
      }
    }
    if (succeededIds.size) store.emitLiveSync('todo', { projectId: targetProjectId })
    if (unmounted || projectId.value !== targetProjectId) return
    succeededIds.forEach(id => selectedTodoIds.value.delete(id))
    const refreshed = await loadProject(true)
    if (unmounted || projectId.value !== targetProjectId) return
    if (failedTodos.length === 0) {
      blockModal.open = false
      blockModal.todos = []
      store.toast(
        succeededIds.size > 1
          ? `已批量标记 ${succeededIds.size} 条待办为阻塞`
          : '已标记阻塞',
        'success'
      )
    } else if (!refreshed) {
      blockModal.todos = []
      blockModal.review = false
      const prefix = succeededIds.size ? `已成功标记 ${succeededIds.size} 条。` : ''
      const reason = firstErr instanceof Error ? firstErr.message : '标记阻塞失败'
      blockModal.error = `${prefix}${reason}；刷新最新待办状态失败，请关闭弹窗并手动刷新页面后重试。`
    } else {
      const failed = new Set(failedTodos.map(t => t.id))
      blockModal.todos = filteredTodos.value.filter(
        t => failed.has(t.id) && t.status !== 'done' && canOperateTodo(t)
      )
      blockModal.review = true
      const count = blockModal.todos.length
      const prefix = succeededIds.size ? `已成功标记 ${succeededIds.size} 条。` : ''
      const reason = firstErr instanceof Error ? firstErr.message : '标记阻塞失败'
      blockModal.error = prefix + (count
        ? `${reason}。请核对后重试 ${count} 条。`
        : '剩余待办已完成、已移除或无权编辑，请关闭后查看。')
    }
  } finally {
    blockModal.submitting = false
  }
}

async function handleUnblockTodo(todo: Todo) {
  if (busyTodoIds.value.has(todo.id)) return
  const targetProjectId = projectId.value
  markTodoBusy(todo.id, true)
  try {
    await api.updateTodo(todo.id, {
      block_reason: '',
      version: todo.version,
      ...(liveHostMeeting.value ? { meeting_id: liveHostMeeting.value.id } : {})
    })
    store.emitLiveSync('todo', { projectId: targetProjectId })
    if (unmounted || projectId.value !== targetProjectId) return
    store.toast('已解除阻塞', 'success')
    await loadProject(true)
  } catch (err) {
    if (!unmounted && projectId.value === targetProjectId) {
      store.notifyError(err, '解除阻塞失败')
    }
  } finally {
    markTodoBusy(todo.id, false)
  }
}

function askDeleteTodo(todo: Todo) {
  if (!canDeleteTodo(todo)) {
    if (!canDeleteJiraTodo(todo)) {
      store.toast('生产 Jira 尚未接入联动删除', 'info')
    } else {
      store.toast('当前账号无权删除该待办', 'info')
    }
    return
  }
  deleteTodoModal.todo = todo
  deleteTodoModal.open = true
}

async function confirmDeleteTodo() {
  const t = deleteTodoModal.todo
  if (!t || deleteTodoModal.submitting) return
  const targetProjectId = projectId.value
  deleteTodoModal.submitting = true
  try {
    const res = await api.deleteTodo(t.id, t.version)
    deleteTodoModal.open = false
    if (res && typeof res === 'object') {
      store.toast('已提交删除请求，正在排队同步删除 Jira 任务', 'info')
      if (projectId.value === targetProjectId) {
        scheduleTimer(() => {
          if (projectId.value === targetProjectId) loadProject(true)
        }, 1500)
        scheduleTimer(() => {
          if (projectId.value === targetProjectId) loadProject(true)
        }, 3200)
      }
    } else {
      store.toast('待办已删除', 'success')
    }
    store.emitLiveSync('todo', { projectId: targetProjectId })
    await loadProject(true)
  } catch (err) {
    store.notifyError(err, '删除待办失败')
  } finally {
    deleteTodoModal.submitting = false
  }
}

// ---- Jira Selection & Retry ----
function toggleSelectTodo(todoId: number, checked: boolean) {
  const next = new Set(selectedTodoIds.value)
  if (checked) next.add(todoId)
  else next.delete(todoId)
  selectedTodoIds.value = next
}

function isMilestoneAllSelected(msId: number): boolean {
  const selectable = milestoneTodos(msId).filter((t) => canSelectTodoForBatch(t))
  if (selectable.length === 0) return false
  return selectable.every((t) => selectedTodoIds.value.has(t.id))
}

function isMilestonePartiallySelected(msId: number): boolean {
  const selectable = milestoneTodos(msId).filter((t) => canSelectTodoForBatch(t))
  if (selectable.length === 0) return false
  const count = selectable.filter((t) => selectedTodoIds.value.has(t.id)).length
  return count > 0 && count < selectable.length
}

function toggleSelectMilestoneAll(msId: number, checked: boolean) {
  const selectable = milestoneTodos(msId).filter((t) => canSelectTodoForBatch(t))
  const next = new Set(selectedTodoIds.value)
  for (const t of selectable) {
    if (checked) next.add(t.id)
    else next.delete(t.id)
  }
  selectedTodoIds.value = next
}

function clearSelection() {
  selectedTodoIds.value = new Set()
}

const selectedTodos = computed<Todo[]>(() => {
  return filteredTodos.value.filter(
    (t) => selectedTodoIds.value.has(t.id) && canSelectTodoForBatch(t)
  )
})

const selectedOperableTodos = computed<Todo[]>(() => {
  return selectedTodos.value.filter((t) => canOperateTodo(t))
})

const selectedJiraTodos = computed(() => selectedTodos.value.filter(canInlineCreateJira))

const showBatchBar = computed(
  () =>
    activeTab.value === 'milestones' &&
    selectedTodos.value.length > 0 &&
    (selectedOperableTodos.value.length > 0 || selectedJiraTodos.value.length > 0)
)

const selectedJiraButtonLabel = computed(() => {
  return formatJiraActionLabel(selectedJiraTodos.value.length)
})

function openSingleJira(todo: Todo) {
  if (!canInlineCreateJira(todo) || busyTodoIds.value.has(todo.id) || jiraModalOpen.value) return
  singleJiraTodo.value = todo
  jiraModalOpen.value = true
}

function openSelectedJira() {
  if (jiraModalOpen.value) return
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

function onJiraUpdated() {
  const targetProjectId = projectId.value
  store.emitLiveSync('todo', { projectId: targetProjectId })
  if (!unmounted && projectId.value === targetProjectId) {
    loadProject(true)
  }
}

async function refreshJiraResult(targetProjectId: number, queued: boolean) {
  store.emitLiveSync('todo', { projectId: targetProjectId })
  if (unmounted || projectId.value !== targetProjectId) return
  await loadProject(true)
  if (queued && projectId.value === targetProjectId) {
    for (const delay of [1500, 3000]) {
      scheduleTimer(() => {
        if (projectId.value === targetProjectId) void loadProject(true)
      }, delay)
    }
  }
}

async function handleRetryJira(todo: Todo) {
  if (!canRetryJira(todo) || busyTodoIds.value.has(todo.id)) return
  const targetProjectId = projectId.value
  markTodoBusy(todo.id, true)
  try {
    const res = await api.retryJira([todo.id])
    const item = res?.[0]
    if (item && item.state === 'failed' && item.error) {
      store.toast(item.error, 'error')
    } else {
      store.toast('已提交 Jira 同步重试', 'info')
    }
    await refreshJiraResult(targetProjectId, true)
  } catch (err) {
    store.notifyError(err, '重试 Jira 同步失败')
  } finally {
    markTodoBusy(todo.id, false)
  }
}

watch([todoScope, keyword, todoDateQuerySignature], () => {
  locatedTodoId = null
  msPagination.resetPage()
  msTodoPagination.reset()
  clearSelection()
  if (hasTodoFilters.value) collapsedMilestones.clear()
}, { flush: 'sync' })

watch(
  todoDateQuerySignature,
  () => {
    if (isTodoCompletedDateActive.value && todoScope.value === 'open') todoScope.value = 'all'
    if (project.value && project.value.group_kind !== 'events') {
      void loadTodoDateMatches(false)
    } else if (!isDateFilterActive(todoDateFilter.value)) {
      cancelTodoDateRequest()
      todoDateError.value = ''
      dateMatchedWorkItems.value = null
    }
  },
  { immediate: true }
)

watch(
  () => route.params.id,
  () => {
    clearPendingTimers()
    cancelTodoDateRequest()
    todoDateError.value = ''
    dateMatchedWorkItems.value = null
    expandedTodoExtraIds.value = new Set()
    todoDateFilter.value = parseDateFilterFromQuery(route.query as Record<string, unknown>)
    collapsedMilestones.clear()
    todoScope.value = 'all'
    todoKeyword.value = ''
    recentCompletionId.value = null
    locatedTodoId = null
    initializedTab.value = false
    highlightedMsId.value = null
    selectedTodoIds.value = new Set()
    projectDrawerOpen.value = false
    todoImportOpen.value = false
    todoDrawer.open = false
    todoDrawer.todo = null
    todoDrawer.defaultMilestoneId = null
    msModal.open = false
    msModal.editing = null
    deleteMsModal.open = false
    deleteMsModal.milestone = null
    deleteTodoModal.open = false
    deleteTodoModal.todo = null
    deleteProjectModal.open = false
    deleteProjectModal.confirmName = ''
    deleteProjectModal.error = ''
    blockModal.open = false
    blockModal.todos = []
    blockModal.reason = ''
    blockModal.error = ''
    jiraModalOpen.value = false
    singleJiraTodo.value = null
    healthReasonsOpen.value = false
    headerExpanded.value = false
    msPagination.resetPage()
    msTodoPagination.reset()
    overviewMsPagination.resetPage()
    followerWorkloadsPagination.resetPage()
    loadProject()
  }
)

watch(
  () => route.query,
  (q) => {
    const parsedDate = parseDateFilterFromQuery(q as Record<string, unknown>)
    if (isDateFilterActive(parsedDate) || isDateFilterActive(todoDateFilter.value)) {
      const curSer = JSON.stringify(serializeDateFilterToQuery(todoDateFilter.value))
      const nextSer = JSON.stringify(serializeDateFilterToQuery(parsedDate))
      if (curSer !== nextSer) {
        todoDateFilter.value = parsedDate
      }
    }
    applyRouteQueryBehavior(false)
  }
)

watch(contextMeetingId, () => {
  loadContextMeeting()
})

let offSync: (() => void) | null = null

onMounted(() => {
  window.addEventListener('beforeunload', handleBeforeUnload)
  loadProject()
  loadContextMeeting()
  offSync = store.onLiveSync((ev) => {
    if (ev.kind === 'meeting') {
      if (!ev.meetingId || ev.meetingId === contextMeetingId.value) {
        loadContextMeeting()
      }
    }
    if (ev.kind === 'todo' || ev.kind === 'project' || ev.kind === 'meeting' || ev.kind === 'event' || ev.kind === 'summary') {
      const isSharedEventSync = ev.kind === 'event' && project.value?.group_kind === 'events'
      if (isSharedEventSync || !ev.projectId || ev.projectId === projectId.value) {
        loadProject(true)
      }
    }
  })
})

watch(
  () => (project.value ? { id: project.value.id, name: project.value.name } : null),
  (p) => {
    ;(store as unknown as { setActiveEntityContext?: (ctx: Record<string, unknown>) => void })
      .setActiveEntityContext?.({ project: p })
  },
  { immediate: true }
)

onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', handleBeforeUnload)
  ;(store as unknown as { clearActiveEntityContext?: () => void }).clearActiveEntityContext?.()
  unmounted = true
  clearPendingTimers()
  cancelTodoDateRequest()
  ++projectRequestSeq
  ++meetingRequestSeq
  if (offSync) offSync()
})
</script>

<template>
  <div style="padding-bottom: 72px">
    <div v-if="projectError" class="panel mb-3 flex items-center gap-2" role="alert">
      <span>{{ projectError }}</span>
      <button class="btn btn-sm" type="button" @click="loadProject()">重试</button>
    </div>
    <!-- 加载态 -->
    <div v-if="loading" class="panel">
      <div class="skeleton" style="width: 30%; height: 1.4em" />
      <div class="skeleton" style="width: 85%" />
      <div class="skeleton" style="width: 70%" />
      <div class="skeleton" style="width: 60%" />
    </div>

    <!-- 404 空态 -->
    <div v-else-if="notFound || !project" class="panel empty">
      <div class="ico">▢</div>
      <p v-if="!projectError">该项目不存在或无权访问</p>
      <RouterLink :to="returnPath" class="btn btn-primary btn-sm">{{ returnButtonLabel }}</RouterLink>
    </div>

    <template v-else>
      <!-- 默认向上收起的紧凑顶条：点击展开项目头部概览与导航页签，未展开时主内容直接上顶 -->
      <div class="proj-compact-dock" :class="{ 'is-expanded': headerExpanded }">
        <div class="pcd-left">
          <RouterLink :to="returnPath" class="pcd-back">‹ {{ returnLabel }}</RouterLink>
          <span class="crumb-sep">/</span>
          <button
            type="button"
            class="pcd-title-trigger"
            :aria-expanded="headerExpanded"
            title="点击展开或收起项目详情头部与导航页签"
            @click="headerExpanded = !headerExpanded"
          >
            <span class="pcd-name ellipsis">{{ project.name }}</span>
            <span class="tag pcd-tab-tag">{{ activeTabLabel }}</span>
            <span
              v-if="projectHealth && projectHealth.level !== 'normal'"
              class="health-dot"
              :class="`hd-${projectHealth.level}`"
              :title="`健康度：${projectHealth.label}`"
            />
          </button>
        </div>
        <div class="pcd-right">
          <ActionDropdown
            :label="`视图：${activeTabLabel}`"
            :items="projectViewMenuItems"
            align="right"
            button-class="btn btn-sm"
            title="切换项目子视图"
            @select="(k) => selectDetailTab(k as DetailTab)"
          />
          <ActionDropdown
            label="项目操作"
            :items="projectActionMenuItems"
            align="right"
            button-class="btn btn-sm"
            title="项目导出、总结、编辑与删除"
            @select="onProjectActionSelect"
          />
          <button
            type="button"
            class="btn btn-sm pcd-toggle-btn"
            :class="{ active: headerExpanded }"
            :aria-expanded="headerExpanded"
            @click="headerExpanded = !headerExpanded"
          >
            <span>{{ headerExpanded ? '收起信息' : '项目信息' }}</span>
            <span class="pcd-caret" :class="{ open: headerExpanded }" aria-hidden="true">▾</span>
          </button>
        </div>
      </div>

      <!-- 隐藏式项目头部概览卡片（点击上方「项目信息」展开，不重复堆叠按钮与多行页签） -->
      <div v-if="headerExpanded" class="proj-header-collapsible">
        <section class="proj-hero-card" aria-label="项目概览">
          <div class="proj-hero-top">
            <div class="t-xs t-3 proj-hero-crumb">
              <RouterLink :to="returnPath">‹ {{ returnLabel }}</RouterLink>
              <span class="crumb-sep">/</span>
              <span class="t-2">{{ store.groupName(project.group_id) }}</span>
              <span class="crumb-sep">/</span>
              <span class="t-1">{{ project.name }}</span>
            </div>
          </div>

          <div class="proj-hero-main">
            <div class="proj-hero-identity">
              <div class="flex items-center gap-2 flex-wrap">
                <h1 class="t-h1 proj-hero-title">{{ project.name }}</h1>
                <span v-if="isEventsProject" class="tag tag-processing">事件维护</span>
                <span class="tag" :class="projectStatusTagClass(project.status)">
                  {{ projectStatusLabel(project.status) }}
                </span>
                <button
                  v-if="projectHealth"
                  type="button"
                  class="detail-health-badge"
                  :class="`dhb-${projectHealth.level}`"
                  :aria-expanded="healthReasonsOpen"
                  :title="projectHealth.reasons.join('；')"
                  @click="healthReasonsOpen = !healthReasonsOpen"
                >
                  <span
                    class="health-dot"
                    :class="`hd-${projectHealth.level}`"
                    aria-hidden="true"
                  />
                  <span>健康度：{{ projectHealth.label }}</span>
                  <span
                    class="dhb-caret"
                    :class="{ open: healthReasonsOpen }"
                    aria-hidden="true"
                  >
                    ▾
                  </span>
                </button>
              </div>

              <div class="proj-hero-meta">
                <span class="ph-meta-item">
                  <span class="ph-meta-lbl">所属分组</span>
                  <b>{{ store.groupName(project.group_id) }}</b>
                </span>
                <span class="ph-meta-dot" aria-hidden="true">·</span>
                <span class="ph-meta-item">
                  <span class="ph-meta-lbl">汇报人</span>
                  <b>{{ store.personName(project.reporter) }}</b>
                </span>
                <span class="ph-meta-dot" aria-hidden="true">·</span>
                <span class="ph-meta-item" :title="followersDisplay(project.followers).full">
                  <span class="ph-meta-lbl">跟进人 ({{ project.followers.length }})</span>
                  <b>{{ followersDisplay(project.followers).short }}</b>
                </span>
                <span class="ph-meta-dot" aria-hidden="true">·</span>
                <span class="ph-meta-item">
                  <span class="ph-meta-lbl">计划起止</span>
                  <b class="t-num">
                    {{
                      project.start_date || project.end_date
                        ? `${project.start_date || '—'} ~ ${project.end_date || '—'}`
                        : '未设置'
                    }}
                  </b>
                </span>
              </div>
            </div>

            <dl class="proj-hero-kpis" :class="{ 'is-events': isEventsProject }">
              <template v-if="isEventsProject">
                <div class="ph-kpi-cell">
                  <dt>事件总数</dt>
                  <dd class="t-num" :class="{ 't-primary': (project.event_count ?? 0) > 0 }">
                    <strong>{{ project.event_count ?? 0 }}</strong> <span class="ph-kpi-unit">条</span>
                  </dd>
                </div>
                <div class="ph-kpi-cell">
                  <dt>最近更新</dt>
                  <dd class="t-num ph-kpi-time" :class="{ 't-3': !project.last_event_at }">
                    {{ project.last_event_at ? formatDateTime(project.last_event_at) : '暂无更新' }}
                  </dd>
                </div>
                <div v-if="project.event_system_ids && project.event_system_ids.length > 0" class="ph-kpi-cell">
                  <dt>关联系统 ID</dt>
                  <dd class="flex gap-1 flex-wrap mt-1">
                    <span
                      v-for="sid in project.event_system_ids"
                      :key="sid"
                      class="tag tag-processing t-num"
                    >
                      {{ sid }}
                    </span>
                  </dd>
                </div>
              </template>
              <template v-else>
                <div class="ph-kpi-cell">
                  <dt>完成率 ({{ projectStats.done }}/{{ projectStats.total }})</dt>
                  <dd class="ph-kpi-bar">
                    <ProgressBar :rate="projectRate" width="68px" />
                  </dd>
                </div>
                <div class="ph-kpi-cell">
                  <dt>逾期</dt>
                  <dd class="t-num" :class="{ 't-error': projectStats.overdue > 0 }">
                    <strong>{{ projectStats.overdue }}</strong> <span class="ph-kpi-unit">条</span>
                  </dd>
                </div>
                <div class="ph-kpi-cell">
                  <dt>阻塞</dt>
                  <dd
                    class="t-num"
                    :style="{ color: projectStats.blocked > 0 ? 'var(--warning-text)' : undefined }"
                  >
                    <strong>{{ projectStats.blocked }}</strong> <span class="ph-kpi-unit">条</span>
                  </dd>
                </div>
              </template>
            </dl>
          </div>

          <div v-if="project.risk" class="info-risk proj-hero-risk">
            <span class="t-xs">⚠ 风险与需协调：</span>
            <span>{{ project.risk }}</span>
          </div>

          <div
            v-if="healthReasonsOpen && projectHealth"
            class="detail-health-panel proj-hero-health-panel"
            :class="`dhp-${projectHealth.level}`"
            role="region"
            aria-label="项目健康度判断依据"
          >
            <div class="dhp-hd">
              <span class="dhp-title">
                <span
                  class="health-dot"
                  :class="`hd-${projectHealth.level}`"
                  aria-hidden="true"
                />
                <span>健康度判断依据（{{ projectHealth.label }}）</span>
              </span>
              <div class="flex items-center gap-3">
                <span v-if="projectHealth.daysSinceUpdate !== null" class="dhp-age t-num">
                  {{
                    projectHealth.daysSinceUpdate <= 0
                      ? '今天已更新'
                      : `距上次更新 ${projectHealth.daysSinceUpdate} 天`
                  }}
                </span>
                <button
                  type="button"
                  class="btn btn-text btn-sm dhp-close"
                  @click="healthReasonsOpen = false"
                >
                  收起
                </button>
              </div>
            </div>
            <ul v-if="projectHealth.reasons.length > 0" class="dhp-list">
              <li v-for="(reason, rIdx) in projectHealth.reasons" :key="rIdx">
                {{ reason }}
              </li>
            </ul>
            <div v-else class="t-xs t-3">暂无具体判断依据</div>
          </div>
        </section>
      </div>

      <div v-if="showLiveHostBanner && liveHostMeeting" class="live-host-banner">
        本项目在您主持的「{{ liveHostMeeting.title }}」议程中。
        <template v-if="isEventsProject">会中可为已有整改待办代建 Jira。</template>
        <template v-else>会中可新增里程碑，新建、编辑、转交或完成待办，也可为项目成员代建 Jira。</template>
      </div>

      <!-- ==================== 标签页 0：事件 ==================== -->
      <div v-if="activeTab === 'events' && isEventsProject && project">
        <ProjectEventRemediationPanel
          ref="eventPanel"
          :project="project"
          :selected-event-id="selectedRemediationEventId"
          :live-meeting="liveHostMeeting"
          :refresh-project="() => loadProject(true)"
          @select-event="onSelectRemediationEvent"
          @jump-project-event="onJumpProjectEvent"
          @open-summaries="selectDetailTab('summaries')"
        />
      </div>

      <!-- ==================== 标签页 1：里程碑与待办 ==================== -->
      <div v-else-if="activeTab === 'milestones' && !isEventsProject">
        <div class="ms-toolbar-surface">
          <div class="ms-toolbar-row">
            <div class="todo-filters">
              <div class="todo-scopes" role="group" aria-label="待办状态">
                <button
                  v-for="scope in todoScopes"
                  :key="scope.key"
                  type="button"
                  :aria-pressed="todoScope === scope.key"
                  :disabled="scope.key === 'open' && isTodoCompletedDateActive"
                  @click="todoScope = scope.key"
                >
                  {{ scope.label }} <span class="t-num">{{ scope.count }}</span>
                </button>
              </div>
              <input v-model="todoKeyword" type="search" class="input input-sm todo-search"
                aria-label="搜索待办、Jira 单号、里程碑或跟进人" placeholder="待办、Jira 单号、里程碑或跟进人" />
              <UnifiedDateFilterBar
                v-model="todoDateFilter"
                label="任务日期"
                hover-popover
                compact
                @change="onTodoDateFilterChange"
              />
            </div>
            <div class="flex gap-2 ms-toolbar-actions">
              <button
                v-if="selectedJiraTodos.length > 0"
                type="button"
                class="btn btn-sm btn-primary"
                :disabled="jiraModalOpen"
                @click="openSelectedJira"
              >
                {{ selectedJiraButtonLabel }}
              </button>
              <button
                v-if="canCreateTodo && milestones.length > 0"
                type="button"
                class="btn btn-sm btn-primary"
                @click="openCreateTodo()"
              >
                + 新增待办
              </button>
              <button
                v-else-if="canCreateMs && milestones.length === 0"
                type="button"
                class="btn btn-sm btn-primary"
                @click="openCreateMilestone"
              >
                + 新增里程碑
              </button>
              <ActionDropdown
                label="更多操作"
                :items="msMoreActionItems"
                align="right"
                button-class="btn btn-sm"
                @select="onMsMoreActionSelect"
              />
            </div>
          </div>
        </div>

        <div
          v-if="isTodoDateActive && todoDateLoading && !dateMatchedWorkItems"
          class="panel mb-3 flex items-center gap-2 t-xs t-2"
          role="status"
        >
          <span>正在按任务日期筛选项目待办…</span>
        </div>

        <div
          v-else-if="isTodoDateActive && todoDateError"
          class="panel mb-3 flex items-center justify-between gap-2 delete-error-banner"
          role="alert"
        >
          <span>{{ todoDateError }}</span>
          <button
            type="button"
            class="btn btn-sm"
            :disabled="todoDateLoading"
            @click="loadTodoDateMatches(false)"
          >
            {{ todoDateLoading ? '重试中…' : '重试' }}
          </button>
        </div>

        <div v-else-if="hasTodoFilters" class="todo-filter-summary mb-3 t-xs" role="status">
          <span>匹配 {{ visibleMilestones.length }} 个里程碑 · {{ filteredTodos.length }} 条待办</span>
          <button type="button" class="btn btn-sm btn-ghost" @click="resetTodoFilters">查看全部待办</button>
        </div>

        <div v-if="recentCompletion" class="recent-completion" role="status">
          <span class="ellipsis">已完成「{{ recentCompletion.title }}」</span>
          <button type="button" class="link" @click="locateRecentCompletion(recentCompletion)">
            {{ filteredTodos.some(t => t.id === recentCompletion?.id) ? '定位' : '清除筛选并定位' }}
          </button>
          <button type="button" class="link" aria-label="关闭完成提示" @click="recentCompletionId = null">×</button>
        </div>

        <!-- 里程碑空态 -->
        <div v-if="milestones.length === 0" class="panel empty">
          <div class="ico">▢</div>
          <p>暂无里程碑</p>
          <button
            v-if="canCreateMs"
            type="button"
            class="btn btn-primary btn-sm"
            @click="openCreateMilestone"
          >
            + 新增里程碑
          </button>
        </div>

        <div v-else-if="!visibleMilestones.length && !todoDateLoading && !todoDateError" class="panel empty">
          没有符合筛选条件的待办
        </div>
        <!-- 里程碑折叠面板列表 -->
        <div v-else>
          <div
            v-for="m in msPagination.items.value"
            :key="m.id"
            :data-ms-id="m.id"
            class="ms-card"
            :class="{
              open: !collapsedMilestones.has(m.id),
              highlighted: highlightedMsId === m.id,
              'is-ms-done': milestoneStats(m).total > 0 && milestoneStats(m).done === milestoneStats(m).total,
              'is-ms-overdue': milestoneStats(m).overdue > 0
            }"
          >
            <div class="ms-hd" @click="toggleMilestone(m.id)">
              <span class="caret">▶</span>
              <div class="ms-hd-main">
                <div class="flex items-center gap-2 ms-title-row">
                  <span class="t-xs t-3 t-num ms-seq">#{{ milestones.indexOf(m) + 1 }}</span>
                  <span class="ms-title">{{ m.title }}</span>
                  <span v-if="m.description" class="t-xs t-3 ellipsis ms-desc">
                    — {{ m.description }}
                  </span>
                </div>
                <div class="ms-meta">
                  <span>负责人：{{ m.assignee ? store.personName(m.assignee) : '未指定' }}</span>
                  <template v-if="m.start_date || m.end_date">
                    <span>·</span>
                    <span class="t-num">{{ shortMd(m.start_date) }} ~ {{ shortMd(m.end_date) }}</span>
                  </template>
                </div>
              </div>

              <div class="ms-right" @click.stop>
                <span class="t-num">
                  {{ milestoneStats(m).done }}/{{ milestoneStats(m).total }} 完成
                </span>
                <span v-if="milestoneStats(m).overdue > 0" class="t-error t-num">
                  {{ milestoneStats(m).overdue }} 逾期
                </span>
                <ProgressBar :rate="milestoneStats(m).rate" width="56px" />
                <template v-if="store.canManageProject(project)">
                  <span class="link t-xs" @click="openEditMilestone(m)">编辑</span>
                  <span
                    class="link link-danger t-xs"
                    style="margin-right: 0"
                    @click="askDeleteMilestone(m)"
                  >
                    删除
                  </span>
                </template>
              </div>
            </div>

            <div v-if="!collapsedMilestones.has(m.id)" class="ms-bd">
              <div v-if="milestoneTodos(m.id).length === 0" class="empty" style="padding: 24px">
                <p style="margin-bottom: 0" class="t-sm">
                  暂无待办
                </p>
              </div>

              <template v-else>
                <div class="table-wrap">
                  <table class="table ms-todo-table">
                    <thead>
                      <tr>
                        <th v-if="hasAnyBatchableTodoInMilestone(m.id)" class="col-check">
                          <input
                            type="checkbox"
                            :checked="isMilestoneAllSelected(m.id)"
                            :indeterminate="isMilestonePartiallySelected(m.id)"
                            :disabled="!hasAnyBatchableTodoInMilestone(m.id)"
                            title="全选本里程碑符合筛选条件的可操作未完成待办"
                            @change="
                              toggleSelectMilestoneAll(
                                m.id,
                                ($event.target as HTMLInputElement).checked
                              )
                            "
                          />
                        </th>
                        <th class="col-todo">待办标题</th>
                        <th class="col-assignee col-compact-hide">跟进人</th>
                        <th class="col-priority col-compact-hide">优先级</th>
                        <th class="col-date col-compact-hide">起止日期</th>
                        <th class="col-status col-compact-hide">状态</th>
                        <th class="col-jira">Jira 状态</th>
                        <th v-if="hasAnyTodoActionInMilestone(m.id)" class="col-op">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      <template
                        v-for="t in msTodoPagination.slice(m.id, milestoneTodos(m.id), MS_TODO_PAGE_SIZE)"
                        :key="t.id"
                      >
                      <tr
                        :data-todo-id="t.id"
                        :class="{
                          selected: selectedTodoIds.has(t.id),
                          'done-row': t.status === 'done',
                          'focused-todo': (recentCompletion?.id ?? focusedTodo?.id) === t.id,
                          'has-detail-open': hasTodoDetails(t) && isTodoExtraExpanded(t.id)
                        }"
                      >
                      <td v-if="hasAnyBatchableTodoInMilestone(m.id)" class="col-check">
                        <input
                          v-if="canSelectTodoForBatch(t)"
                          type="checkbox"
                          :checked="selectedTodoIds.has(t.id)"
                          title="勾选用于批量操作"
                          @change="
                            toggleSelectTodo(t.id, ($event.target as HTMLInputElement).checked)
                          "
                        />
                      </td>

                      <td class="col-todo">
                        <div class="flex items-center gap-1" style="flex-wrap: wrap">
                          <span class="t-1" style="font-weight: 500">{{ t.title }}</span>
                          <button
                            v-if="hasTodoDetails(t)"
                            type="button"
                            class="todo-detail-trigger"
                            :class="{ open: isTodoExtraExpanded(t.id) }"
                            :aria-expanded="isTodoExtraExpanded(t.id)"
                            @click.stop="toggleTodoExtra(t.id)"
                          >
                            <span class="todo-detail-caret" aria-hidden="true">▸</span>
                            <span>{{ isTodoExtraExpanded(t.id) ? '收起详情' : `进展详情 (${todoExtraEntries(t).length})` }}</span>
                          </button>
                        </div>
                        <div v-if="t.status === 'done' && t.completed_at" class="t-xs t-3 t-num mt-1">
                          完成于 {{ formatDateTime(t.completed_at) }}
                        </div>
                        <div
                          v-if="t.status !== 'done' && t.block_reason"
                          class="t-xs mt-1"
                          style="color: var(--warning-text)"
                        >
                          ⛔ 阻塞原因：{{ t.block_reason }}
                        </div>
                        <div class="todo-compact-meta">
                          <span>{{ store.personName(t.assignee) }}</span>
                          <span class="tag" :class="priorityTagClass(t.priority)">
                            {{ priorityLabel(t.priority) }}
                          </span>
                          <span class="t-num">
                            <span>{{ shortMd(t.start_date) }}</span>
                            <span class="t-3"> ~ </span>
                            <span
                              :class="{ 't-error': t.overdue }"
                              :style="{ fontWeight: t.overdue ? 600 : 400 }"
                            >
                              {{ shortMd(t.end_date) }}
                            </span>
                          </span>
                          <span class="tag" :class="todoStatusMeta(t).cls">
                            {{ todoStatusMeta(t).label }}
                          </span>
                        </div>
                      </td>

                      <td class="col-assignee col-compact-hide">{{ store.personName(t.assignee) }}</td>

                      <td class="col-priority col-compact-hide">
                        <span class="tag" :class="priorityTagClass(t.priority)">
                          {{ priorityLabel(t.priority) }}
                        </span>
                      </td>

                      <td class="col-date col-compact-hide t-num t-sm">
                        <span>{{ shortMd(t.start_date) }}</span>
                        <span class="t-3"> ~ </span>
                        <span :class="{ 't-error': t.overdue }" :style="{ fontWeight: t.overdue ? 600 : 400 }">
                          {{ shortMd(t.end_date) }}
                        </span>
                      </td>

                      <td class="col-status col-compact-hide">
                        <span class="tag" :class="todoStatusMeta(t).cls">
                          {{ todoStatusMeta(t).label }}
                        </span>
                      </td>

                      <td class="col-jira">
                        <template v-if="canInlineCreateJira(t)">
                          <button
                            type="button"
                            class="btn btn-sm inline-jira-btn"
                            :disabled="busyTodoIds.has(t.id) || jiraModalOpen"
                            @click="openSingleJira(t)"
                          >
                            转 Jira
                          </button>
                        </template>
                        <template v-else>
                          <JiraVerificationAction
                            v-if="needsVerification(t)" inline
                            :todo="t" :project="project" :busy="busyTodoIds.has(t.id) || jiraModalOpen"
                            @resolved="refreshJiraResult(t.project_id, $event.state === 'queued')" @refresh="loadProject(true)"
                          />
                          <div v-else class="jira-cell-row">
                            <JiraStatus :item="t" />
                            <button
                              v-if="canRetryJira(t)"
                              type="button"
                              class="btn btn-sm inline-jira-retry"
                              :disabled="busyTodoIds.has(t.id)"
                              @click="handleRetryJira(t)"
                            >
                              重试
                            </button>
                          </div>
                        </template>
                      </td>

                      <td v-if="hasAnyTodoActionInMilestone(m.id)" class="col-op">
                        <div class="op-actions">
                          <button
                            v-if="canCompleteTodo(t)"
                            type="button"
                            class="link"
                            :disabled="busyTodoIds.has(t.id)"
                            @click="t.status === 'done' ? handleReopenTodo(t) : handleCompleteTodo(t)"
                          >
                            {{ t.status === 'done' ? '取消完成' : '完成' }}
                          </button>

                          <template v-if="canOperateTodo(t)">
                            <template v-if="t.status !== 'done'">
                              <span v-if="t.block_reason" class="link" @click="handleUnblockTodo(t)">解除阻塞</span>
                              <span v-else class="link" @click="openBlockTodoModal(t)">标阻塞</span>
                            </template>
                            <span class="link" @click="openEditTodo(t)">编辑</span>
                          </template>

                          <span
                            v-if="canDeleteTodo(t)"
                            class="link link-danger"
                            @click="askDeleteTodo(t)"
                          >
                            删除
                          </span>

                          <span v-if="!hasAnyTodoAction(t)" class="t-3">—</span>
                        </div>
                      </td>
                    </tr>
                    <tr
                      v-if="hasTodoDetails(t) && isTodoExtraExpanded(t.id)"
                      class="todo-detail-row"
                    >
                      <td :colspan="milestoneTableColspan(m.id)" class="todo-detail-cell">
                        <div class="todo-detail-panel">
                          <div
                            v-for="entry in todoExtraEntries(t)"
                            :key="entry.key"
                            class="todo-detail-item"
                          >
                            <span class="todo-detail-label">{{ entry.label }}</span>
                            <span class="todo-detail-val">{{ entry.value }}</span>
                          </div>
                        </div>
                      </td>
                    </tr>
                    </template>
                    </tbody>
                  </table>
                </div>
                <CompactPagination
                  :page="msTodoPagination.getPage(m.id, milestoneTodos(m.id).length, MS_TODO_PAGE_SIZE)"
                  :page-size="MS_TODO_PAGE_SIZE"
                  :total="milestoneTodos(m.id).length"
                  :slider-label="m.title + '待办页码'"
                  unit="条待办"
                  compact
                  class="ms-todo-pagination"
                  @update:page="(p) => msTodoPagination.setPage(m.id, p, milestoneTodos(m.id).length, MS_TODO_PAGE_SIZE)"
                />
              </template>

              <div v-if="canCreateTodo" class="ms-ft">
                <button type="button" class="btn btn-sm" @click="openCreateTodo(m.id)">
                  + 在此里程碑下新增待办
                </button>
              </div>
            </div>
          </div>

          <CompactPagination
            v-model:page="msPagination.page.value"
            v-model:page-size="msPagination.pageSize.value"
            :total="msPagination.total.value"
            :page-sizes="[8, 15, 30]"
            slider-label="里程碑页码"
            unit="个里程碑"
            class="mt-3"
          />
        </div>

      </div>

      <!-- ==================== 标签页 1.2：冲刺看板 ==================== -->
      <div v-else-if="activeTab === 'sprint' && project">
        <ProjectSprintPanel :project-id="project.id" :project="project" @updated="loadProject(true)" />
      </div>

      <!-- ==================== 标签页 1.5：项目总结 ==================== -->
      <div v-else-if="activeTab === 'summaries' && project">
        <ProjectSummariesPanel :project="project" />
      </div>

      <!-- ==================== 标签页 1.5：单项目管理分析 ==================== -->
      <div v-else-if="activeTab === 'analytics' && project">
        <ProjectSingleAnalyticsPanel :project="project" />
      </div>

      <!-- ==================== 标签页 1.8：项目留言板 ==================== -->
      <div v-else-if="activeTab === 'board' && project">
        <ProjectNotesPanel :project="project" :initial-note-id="selectedNoteId" />
      </div>

      <!-- ==================== 标签页 2：概览 ==================== -->
      <div v-else-if="activeTab === 'overview'">
        <div v-if="isEventsProject && focusedTodo?.status === 'done'" class="card mb-4">
          <div class="card-hd">
            <h3>历史普通待办</h3>
            <span class="tag tag-default">已完成 · 只读</span>
          </div>
          <div class="card-bd t-sm">
            <b>{{ focusedTodo.title }}</b>
            <div class="t-2 mt-1">
              {{ milestoneMap.get(focusedTodo.milestone_id)?.title }} ·
              跟进人 {{ store.personName(focusedTodo.assignee) }}
              <template v-if="focusedTodo.completed_at">
                · 完成于 {{ formatDateTime(focusedTodo.completed_at) }}
              </template>
            </div>
            <div v-if="focusedTodo.description" class="mt-2">{{ focusedTodo.description }}</div>
            <div
              v-if="todoExtraEntries(focusedTodo).length > 0"
              class="todo-extra-strip expanded mt-2"
            >
              <div
                v-for="entry in todoExtraEntries(focusedTodo)"
                :key="entry.key"
                class="todo-extra-row"
              >
                <span class="todo-extra-label">{{ entry.label }}</span>
                <span class="todo-extra-val">{{ entry.value }}</span>
              </div>
            </div>
            <div class="mt-2"><JiraStatus :item="focusedTodo" /></div>
          </div>
        </div>
        <div v-if="!isEventsProject" class="overview-kpis mb-4">
          <div class="kpi-card">
            <div class="t-xs t-3">总待办数</div>
            <div class="kpi-val t-num">{{ projectStats.total }}</div>
          </div>
          <div class="kpi-card">
            <div class="t-xs t-3">未完成待办</div>
            <div class="kpi-val t-num t-primary">{{ projectStats.open }}</div>
          </div>
          <div class="kpi-card">
            <div class="t-xs t-3">已逾期待办</div>
            <div class="kpi-val t-num" :class="{ 't-error': projectStats.overdue > 0 }">
              {{ projectStats.overdue }}
            </div>
          </div>
          <div class="kpi-card">
            <div class="t-xs t-3">阻塞待办</div>
            <div
              class="kpi-val t-num"
              :style="{ color: projectStats.blocked > 0 ? 'var(--warning-text)' : undefined }"
            >
              {{ projectStats.blocked }}
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-hd">
            <h3>风险与需协调说明</h3>
          </div>
          <div class="card-bd t-sm">
            <div v-if="project.risk" style="color: var(--warning-text); line-height: 1.7">
              {{ project.risk }}
            </div>
            <div v-else class="t-3">暂无风险说明</div>
          </div>
        </div>

        <div v-if="!isEventsProject" class="card">
          <div class="card-hd">
            <h3>里程碑推进进度</h3>
          </div>
          <div v-if="milestones.length === 0" class="t-sm t-3">暂无里程碑</div>
          <template v-else>
            <div class="table-wrap">
              <ResponsiveTable :stack-below="645" class="overview-table">
                <thead>
                  <tr>
                    <th data-full>里程碑</th>
                    <th class="ov-col-assignee">负责人</th>
                    <th class="ov-col-date">起止日期</th>
                    <th class="ov-col-num">完成/总数</th>
                    <th class="ov-col-narrow-num">逾期</th>
                    <th class="ov-col-rate">完成率</th>
                    <th class="ov-col-op col-op">定位</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="{ item: m, index: msRealIdx } in overviewMsPagination.indexedItems.value" :key="m.id">
                    <td style="font-weight: 500">
                      <span class="t-xs t-3 t-num" style="margin-right: 6px">#{{ msRealIdx + 1 }}</span>
                      {{ m.title }}
                    </td>
                    <td>{{ m.assignee ? store.personName(m.assignee) : '未指定' }}</td>
                    <td class="t-num t-sm">{{ shortMd(m.start_date) }} ~ {{ shortMd(m.end_date) }}</td>
                    <td class="t-num" style="text-align: right">
                      {{ milestoneStats(m, true).done }} / {{ milestoneStats(m, true).total }}
                    </td>
                    <td class="t-num" style="text-align: right">
                      <b v-if="milestoneStats(m, true).overdue > 0" class="t-error">
                        {{ milestoneStats(m, true).overdue }}
                      </b>
                      <span v-else class="t-3">0</span>
                    </td>
                    <td>
                      <ProgressBar :rate="milestoneStats(m, true).rate" width="68px" />
                    </td>
                    <td class="col-op">
                      <span class="link" style="margin-right: 0" @click="jumpToMilestone(m.id)">
                        查看待办
                      </span>
                    </td>
                  </tr>
                </tbody>
              </ResponsiveTable>
            </div>
            <CompactPagination
              v-model:page="overviewMsPagination.page.value"
              v-model:page-size="overviewMsPagination.pageSize.value"
              :total="overviewMsPagination.total.value"
              :page-sizes="[10, 20, 50]"
              unit="个里程碑"
              compact
              class="card-pagination"
            />
          </template>
        </div>

        <div v-if="!isEventsProject" class="card">
          <div class="card-hd">
            <h3>跟进人任务分布</h3>
          </div>
          <div class="table-wrap">
            <table class="table overview-table">
              <thead>
                <tr>
                  <th>跟进人</th>
                  <th class="ov-col-num">未完成</th>
                  <th class="ov-col-num">已完成</th>
                  <th class="ov-col-num">逾期</th>
                  <th class="ov-col-num">阻塞</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="fw in followerWorkloadsPagination.items.value" :key="fw.id">
                  <td>{{ fw.name }} ({{ fw.id }})</td>
                  <td class="t-num" style="text-align: right">{{ fw.open }}</td>
                  <td class="t-num" style="text-align: right">{{ fw.done }}</td>
                  <td class="t-num" style="text-align: right">
                    <b v-if="fw.overdue > 0" class="t-error">{{ fw.overdue }}</b>
                    <span v-else class="t-3">0</span>
                  </td>
                  <td class="t-num" style="text-align: right">
                    <b v-if="fw.blocked > 0" style="color: var(--warning-text)">{{ fw.blocked }}</b>
                    <span v-else class="t-3">0</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <CompactPagination
            v-model:page="followerWorkloadsPagination.page.value"
            v-model:page-size="followerWorkloadsPagination.pageSize.value"
            :total="followerWorkloadsPagination.total.value"
            :page-sizes="[10, 20, 50]"
            unit="人"
            compact
            class="card-pagination"
          />
        </div>
      </div>

      <!-- ==================== 标签页 3：内嵌时间线 ==================== -->
      <div v-else-if="activeTab === 'timeline'">
        <ProjectTimelinePanel :project-id="project.id" :embedded="true" />
      </div>

      <!-- 底部批量操作条 -->
      <div v-if="showBatchBar" class="batch-bar">
        <span class="t-sm t-2">
          已选 <b class="t-primary t-num">{{ selectedTodos.length }}</b> 条待办
        </span>
        <button type="button" class="btn btn-sm" @click="clearSelection">取消选择</button>
        <button
          v-if="selectedOperableTodos.length > 0"
          type="button"
          class="btn btn-sm"
          @click="openBatchBlockModal"
        >
          批量标阻塞
        </button>
        <button
          v-if="selectedJiraTodos.length > 0"
          type="button"
          class="btn btn-sm btn-primary"
          :disabled="jiraModalOpen"
          @click="openSelectedJira"
        >
          {{ selectedJiraButtonLabel }}
        </button>
      </div>

      <!-- 编辑项目抽屉 -->
      <ProjectFormDrawer
        :open="projectDrawerOpen"
        :project="project"
        :project-todos="rawAllTodos"
        @close="projectDrawerOpen = false"
        @saved="onProjectSaved"
      />

      <TodoExcelImportModal v-if="todoImportOpen" :key="project.id" :open="todoImportOpen" :scope="todoImportScope"
        @close="todoImportOpen = false" @imported="loadProject(true)" />

      <!-- 新增/编辑待办抽屉 -->
      <TodoFormDrawer
        :open="todoDrawer.open"
        :todo="todoDrawer.todo"
        :project="project"
        :milestones="milestones"
        :default-milestone-id="todoDrawer.defaultMilestoneId"
        :live-meeting="liveHostMeeting"
        @close="todoDrawer.open = false"
        @saved="onTodoSaved"
        @saved-and-jira="onTodoSavedAndJira"
      />

      <!-- 新增/编辑里程碑弹窗 -->
      <AppModal
        :open="msModal.open"
        :title="msModal.editing ? '编辑里程碑' : '新增里程碑'"
        width="520px"
        :dismissible="!msModal.saving"
        @close="!msModal.saving && (msModal.open = false)"
      >
        <form @submit.prevent="saveMilestone">
          <div class="form-item">
            <label class="form-label">里程碑标题<span class="req">*</span></label>
            <input
              v-model="msModal.title"
              type="text"
              class="input"
              :class="{ 'input-error': msModal.titleError }"
              maxlength="30"
              placeholder="如：割接方案评审"
              @input="msModal.titleError = ''"
            />
            <div class="flex justify-between items-center">
              <div class="form-error" :class="{ show: Boolean(msModal.titleError) }">
                {{ msModal.titleError }}
              </div>
              <div class="form-tip" style="margin-left: auto">
                {{ msModal.title.trim().length }}/30
              </div>
            </div>
          </div>

          <div class="modal-form-row">
            <div class="form-item flex-1">
              <label class="form-label">负责人</label>
              <select v-model="msModal.assignee" class="select">
                <option value="">未指定</option>
                <option
                  v-for="opt in milestoneAssigneeOptions"
                  :key="opt.id"
                  :value="opt.id"
                  :disabled="opt.disabled"
                >
                  {{ opt.name }} ({{ opt.id }}){{
                    opt.historical ? ' · 历史保留' : opt.inactive ? ' · 已停用' : ''
                  }}
                </option>
              </select>
            </div>
            <div class="form-item modal-order-item">
              <label class="form-label">排序号</label>
              <input v-model.number="msModal.order" type="number" min="0" class="input t-num" />
            </div>
          </div>

          <div class="modal-form-row">
            <div class="form-item flex-1">
              <label class="form-label">计划开始日期</label>
              <ConfirmedDateTime
                v-model="msModal.start_date"
                :min="project?.start_date || undefined"
                :max="project?.end_date || undefined"
                type="date"
                class="input"
                @update:model-value="msModal.dateError = ''"
              />
            </div>
            <div class="form-item flex-1">
              <label class="form-label">计划结束日期</label>
              <ConfirmedDateTime
                v-model="msModal.end_date"
                :min="project?.start_date || undefined"
                :max="project?.end_date || undefined"
                type="date"
                class="input"
                @update:model-value="msModal.dateError = ''"
              />
            </div>
          </div>
          <div
            v-if="msModal.dateError"
            class="form-error show"
            style="margin-top: calc(-1 * var(--sp-3)); margin-bottom: var(--sp-3)"
          >
            {{ msModal.dateError }}
          </div>

          <div class="form-item" style="margin-bottom: 0">
            <label class="form-label">里程碑说明</label>
            <textarea
              v-model="msModal.description"
              class="textarea ms-desc-textarea"
              placeholder="选填"
            />
          </div>
        </form>
        <template #footer>
          <button type="button" class="btn" :disabled="msModal.saving" @click="msModal.open = false">
            取消
          </button>
          <button
            type="button"
            class="btn btn-primary"
            :disabled="msModal.saving"
            @click="saveMilestone"
          >
            {{ msModal.saving ? '保存中…' : '保存' }}
          </button>
        </template>
      </AppModal>

      <!-- 删除里程碑二次确认弹窗 -->
      <AppModal
        :open="deleteMsModal.open"
        title="删除里程碑"
        width="480px"
        :dismissible="!deleteMsModal.submitting"
        @close="!deleteMsModal.submitting && (deleteMsModal.open = false)"
      >
        <p class="t-sm t-2">
          确认删除空里程碑 <b>{{ deleteMsModal.milestone?.title }}</b> 吗？
        </p>
        <template #footer>
          <button
            type="button"
            class="btn"
            :disabled="deleteMsModal.submitting"
            @click="deleteMsModal.open = false"
          >
            取消
          </button>
          <button
            type="button"
            class="btn btn-danger"
            :disabled="deleteMsModal.submitting"
            @click="confirmDeleteMilestone"
          >
            {{ deleteMsModal.submitting ? '删除中…' : '确认删除' }}
          </button>
        </template>
      </AppModal>

      <!-- 删除待办二次确认弹窗（Jira 联动提示） -->
      <AppModal
        :open="deleteTodoModal.open"
        title="删除待办确认"
        width="520px"
        :dismissible="!deleteTodoModal.submitting"
        @close="!deleteTodoModal.submitting && (deleteTodoModal.open = false)"
      >
        <template v-if="deleteTodoModal.todo?.jira_key">
          <p class="t-sm t-2 mb-2">
            待办 <b>{{ deleteTodoModal.todo.title }}</b> 已关联 Jira 任务
            <b class="t-error t-num">{{ deleteTodoModal.todo.jira_key }}</b>。
          </p>
          <p class="t-sm t-error">
            确认删除后，系统将联动同步删除 Jira 任务 {{ deleteTodoModal.todo.jira_key }}，该操作不可恢复，是否继续？
          </p>
        </template>
        <template v-else>
          <p class="t-sm t-2">
            确认删除待办 <b>{{ deleteTodoModal.todo?.title }}</b> 吗？
          </p>
        </template>
        <template #footer>
          <button
            type="button"
            class="btn"
            :disabled="deleteTodoModal.submitting"
            @click="deleteTodoModal.open = false"
          >
            取消
          </button>
          <button
            type="button"
            class="btn btn-danger"
            :disabled="deleteTodoModal.submitting"
            @click="confirmDeleteTodo"
          >
            {{ deleteTodoModal.submitting ? '删除中…' : '确认删除' }}
          </button>
        </template>
      </AppModal>

      <!-- 标记阻塞弹窗 -->
      <AppModal
        :open="blockModal.open"
        :title="blockModal.todos.length > 1 ? `批量标记阻塞 (${blockModal.todos.length} 条)` : '标记阻塞'"
        width="520px"
        :dismissible="!blockModal.submitting"
        @close="!blockModal.submitting && (blockModal.open = false)"
      >
        <div class="form-item" style="margin-bottom: 0">
          <div v-if="blockModal.review && blockModal.todos.length" class="t-sm mb-3"
            style="max-height: 140px; overflow: auto; overflow-wrap: anywhere">
            <div v-for="todo in blockModal.todos" :key="todo.id">
              <b>{{ todo.title }}</b> · {{ todo.block_reason || '当前无阻塞' }}
            </div>
          </div>
          <label class="form-label">阻塞原因<span class="req">*</span></label>
          <textarea
            v-model="blockModal.reason"
            :disabled="blockModal.submitting || !blockModal.todos.length"
            class="textarea"
            :class="{ 'input-error': blockModal.error }"
            maxlength="200"
            placeholder="如：等待第三方设备到货 / 跨团队防火墙策略未开通"
            @input="blockModal.error = ''"
          />
          <div class="flex justify-between items-center">
            <div class="form-error" :class="{ show: Boolean(blockModal.error) }">
              {{ blockModal.error }}
            </div>
            <div class="form-tip" style="margin-left: auto">
              {{ blockModal.reason.trim().length }}/200
            </div>
          </div>
        </div>
        <template #footer>
          <button
            type="button"
            class="btn"
            :disabled="blockModal.submitting"
            @click="blockModal.open = false"
          >
            取消
          </button>
          <button
            type="button"
            class="btn btn-primary"
            :disabled="blockModal.submitting || !blockModal.todos.length"
            @click="confirmBlockModal"
          >
            {{ blockModal.submitting ? '保存中…' : '确认标记阻塞' }}
          </button>
        </template>
      </AppModal>

      <!-- 转 Jira 弹窗（单条或批量） -->
      <JiraSyncModal
        :open="jiraModalOpen"
        :todos="singleJiraTodo ? [singleJiraTodo] : selectedJiraTodos"
        :open-only="!singleJiraTodo"
        :meeting="liveHostMeeting"
        @close="closeJiraModal"
        @updated="onJiraUpdated"
      />

      <!-- 专用 admin 删除项目防误删确认弹窗 -->
      <AppModal
        :open="deleteProjectModal.open"
        title="删除项目确认"
        width="520px"
        :dismissible="!deleteProjectModal.submitting"
        @close="!deleteProjectModal.submitting && (deleteProjectModal.open = false)"
      >
        <p class="t-sm t-2 mb-3">
          确认删除项目「<b>{{ project.name }}</b>」？删除后项目将移入「归档管理 · 已删除项目（回收站）」，仅管理员可恢复。若该项目存在未结束的会议议程或在途 Jira 任务，系统将阻断删除。
        </p>
        <div v-if="deleteProjectModal.error" class="delete-error-banner mb-3" role="alert">
          {{ deleteProjectModal.error }}
        </div>
        <div class="form-item" style="margin-bottom: 0">
          <label class="form-label">
            请输入项目名称「<b>{{ project.name }}</b>」以确认删除<span class="req">*</span>
          </label>
          <input
            v-model="deleteProjectModal.confirmName"
            type="text"
            class="input"
            :placeholder="project.name"
            @input="deleteProjectModal.error = ''"
            @keydown.enter.prevent="confirmDeleteProject"
          />
        </div>
        <template #footer>
          <button
            type="button"
            class="btn"
            :disabled="deleteProjectModal.submitting"
            @click="deleteProjectModal.open = false"
          >
            取消
          </button>
          <button
            type="button"
            class="btn btn-danger"
            :disabled="!canConfirmDeleteProject"
            @click="confirmDeleteProject"
          >
            {{ deleteProjectModal.submitting ? '删除中…' : '确认删除' }}
          </button>
        </template>
      </AppModal>
    </template>
  </div>
</template>

<style scoped>
.sprint-indicator {
  display: inline-block;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--primary);
  vertical-align: middle;
}

.page-hd {
  flex-wrap: wrap;
  gap: var(--sp-2);
}
.detail-health-badge {
  --dh-risk-dot: color-mix(in srgb, var(--warning) 52%, var(--error) 48%);
  --dh-risk-bg: color-mix(in srgb, var(--warning-bg) 55%, var(--error-bg) 45%);
  --dh-risk-border: color-mix(in srgb, var(--warning-border) 50%, var(--error-border) 50%);
  --dh-risk-text: color-mix(in srgb, var(--warning-text) 46%, var(--error-text) 54%);
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: var(--ctl-xs);
  padding: 0.16em var(--sp-2);
  border-radius: var(--radius-full);
  border: 1px solid transparent;
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 1.25;
  white-space: nowrap;
  cursor: pointer;
  transition: box-shadow 0.15s ease, transform 0.12s ease;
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
  background: color-mix(in srgb, var(--warning) 52%, var(--error) 48%);
}
.health-dot.hd-severe {
  background: var(--error);
}
.detail-health-badge:hover {
  box-shadow: var(--shadow-1);
  transform: translateY(-1px);
}
.detail-health-badge:active {
  transform: translateY(0);
}
.detail-health-badge:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}
.detail-health-badge.dhb-normal {
  background: var(--success-bg);
  border-color: var(--success-border);
  color: var(--success-text);
}
.detail-health-badge.dhb-attention {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--warning-text);
}
.detail-health-badge.dhb-risk {
  background: var(--dh-risk-bg);
  border-color: var(--dh-risk-border);
  color: var(--dh-risk-text);
}
.detail-health-badge.dhb-severe {
  background: var(--error-bg);
  border-color: var(--error-border);
  color: var(--error-text);
}
.dhb-caret {
  font-size: var(--fs-xs);
  transition: transform 0.15s ease;
}
.dhb-caret.open {
  transform: rotate(180deg);
}
.detail-health-panel {
  --dhp-risk-bg: color-mix(in srgb, var(--warning-bg) 55%, var(--error-bg) 45%);
  --dhp-risk-border: color-mix(in srgb, var(--warning-border) 50%, var(--error-border) 50%);
  --dhp-risk-text: color-mix(in srgb, var(--warning-text) 46%, var(--error-text) 54%);
  border-radius: var(--radius-lg);
  border: 1px solid var(--border);
  background: var(--bg-card);
  padding: var(--sp-3) var(--sp-4);
  margin-bottom: var(--sp-3);
  font-size: var(--fs-xs);
  line-height: 1.55;
}
.detail-health-panel.dhp-normal {
  background: color-mix(in srgb, var(--success-bg) 65%, var(--bg-card));
  border-color: var(--success-border);
}
.detail-health-panel.dhp-attention {
  background: color-mix(in srgb, var(--warning-bg) 70%, var(--bg-card));
  border-color: var(--warning-border);
}
.detail-health-panel.dhp-risk {
  background: color-mix(in srgb, var(--dhp-risk-bg) 70%, var(--bg-card));
  border-color: var(--dhp-risk-border);
}
.detail-health-panel.dhp-severe {
  background: color-mix(in srgb, var(--error-bg) 70%, var(--bg-card));
  border-color: var(--error-border);
}
.dhp-hd {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: var(--sp-1);
}
.dhp-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
}
.dhp-age {
  color: var(--text-2);
}
.dhp-close {
  padding: 0 var(--sp-1);
  min-height: var(--ctl-xs);
}
.dhp-list {
  list-style: disc;
  padding-left: var(--sp-5);
  color: var(--text-2);
}
.dhp-list li + li {
  margin-top: 2px;
}
.live-host-banner {
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--primary);
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-4);
  font-size: var(--fs-sm);
  line-height: 1.6;
  margin-bottom: var(--sp-4);
}
.detail-tabs .tab {
  white-space: nowrap;
}
.project-header-actions, .ms-toolbar-actions {
  flex-wrap: wrap;
}

/* ==================== 紧凑顶条与可折叠项目头部 ==================== */
.proj-compact-dock {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-3);
  padding: 6px var(--sp-3);
  margin-bottom: var(--sp-3);
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background: var(--bg-card);
  box-shadow: var(--shadow-1);
  flex-wrap: wrap;
}
.proj-compact-dock.is-expanded {
  margin-bottom: var(--sp-2);
  border-color: var(--primary-border);
}
.pcd-left,
.pcd-right {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex-wrap: wrap;
}
.pcd-back {
  font-size: var(--fs-xs);
  color: var(--text-2);
  text-decoration: none;
  white-space: nowrap;
}
.pcd-back:hover {
  color: var(--primary);
}
.pcd-title-trigger {
  appearance: none;
  border: none;
  background: transparent;
  padding: 2px 6px;
  border-radius: var(--radius-sm);
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  cursor: pointer;
  color: var(--text-1);
  transition: background-color 0.14s ease;
}
.pcd-title-trigger:hover {
  background: var(--bg-hover, var(--bg-page));
}
.pcd-name {
  font-size: var(--fs-sm);
  font-weight: 600;
  max-width: min(360px, 42vw);
}
.pcd-tab-tag {
  background: var(--primary-bg);
  border-color: var(--primary-border);
  color: var(--primary-active, var(--primary));
  font-size: 11px;
}
.pcd-toggle-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
}
.pcd-toggle-btn.active {
  border-color: var(--primary-border);
  background: var(--primary-bg);
  color: var(--primary-active, var(--primary));
}
.pcd-caret {
  font-size: 11px;
  transition: transform 0.16s ease;
}
.pcd-caret.open {
  transform: rotate(180deg);
}
.proj-header-collapsible {
  margin-bottom: var(--sp-3);
}
.proj-header-collapsible .detail-tabs {
  margin-bottom: 0;
}

/* ==================== 项目头部概览卡片 ==================== */
.proj-hero-card {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: var(--sp-4) var(--sp-5);
  margin-bottom: var(--sp-3);
  box-shadow: var(--shadow-1);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}
.proj-hero-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-4);
  flex-wrap: wrap;
  padding-bottom: var(--sp-2);
  border-bottom: 1px solid var(--border-2);
}
.proj-hero-crumb {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.proj-hero-crumb a {
  color: var(--text-2);
  text-decoration: none;
}
.proj-hero-crumb a:hover {
  color: var(--primary);
}
.crumb-sep {
  color: var(--text-4);
}
.proj-hero-main {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-4) var(--sp-5);
  flex-wrap: wrap;
}
.proj-hero-identity {
  flex: 1 1 320px;
  min-inline-size: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}
.proj-hero-title {
  margin: 0;
}
.proj-hero-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 10px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}
.ph-meta-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-inline-size: 0;
}
.ph-meta-lbl {
  color: var(--text-3);
}
.ph-meta-item b {
  font-weight: 500;
  color: var(--text-1);
}
.ph-meta-dot {
  color: var(--text-4);
}
.proj-hero-kpis {
  display: flex;
  align-items: stretch;
  flex-wrap: wrap;
  gap: var(--sp-4);
  margin: 0;
  padding: 10px 16px;
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  flex-shrink: 0;
}
.ph-kpi-cell {
  min-inline-size: 72px;
}
.ph-kpi-cell + .ph-kpi-cell {
  border-inline-start: 1px solid var(--border);
  padding-inline-start: var(--sp-4);
}
.ph-kpi-cell dt {
  font-size: var(--fs-xs);
  color: var(--text-3);
  line-height: 1.35;
  white-space: nowrap;
}
.ph-kpi-cell dd {
  margin: 4px 0 0;
  font-size: var(--fs-body);
  color: var(--text-1);
  line-height: 1.35;
}
.ph-kpi-cell strong {
  font-size: var(--fs-h3);
  font-weight: 600;
}
.ph-kpi-unit {
  font-size: var(--fs-xs);
  color: var(--text-2);
}
.ph-kpi-time {
  font-size: var(--fs-sm);
  font-weight: 500;
}
.ph-kpi-bar {
  display: flex;
  align-items: center;
  min-block-size: 22px;
}
.proj-hero-risk {
  margin: 0;
}
.proj-hero-health-panel {
  margin-bottom: 0;
}

/* ==================== 里程碑与待办统一工具栏 ==================== */
.ms-toolbar-surface {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: var(--sp-3) var(--sp-4);
  margin-bottom: var(--sp-4);
  box-shadow: var(--shadow-1);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}
.ms-toolbar-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
}
.ms-toolbar-date-row {
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}
.ms-toolbar-date-row :deep(.udf-bar) {
  margin-bottom: 0;
  padding: 0;
  border: none;
  background: transparent;
  box-shadow: none;
}

.info-risk {
  flex: 1 1 100%;
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-3);
  font-size: var(--fs-xs);
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.ms-card {
  border: 1px solid var(--border);
  border-inline-start: 3px solid var(--primary-border);
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  box-shadow: var(--shadow-1);
  margin-bottom: var(--sp-4);
  overflow: hidden;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}
.ms-card.open {
  border-inline-start-color: var(--primary);
}
.ms-card.is-ms-done {
  border-inline-start-color: var(--success);
}
.ms-card.is-ms-overdue {
  border-inline-start-color: var(--error);
}
.ms-card.highlighted {
  border-color: var(--primary-border);
  box-shadow: 0 0 0 2px var(--primary-bg);
}
.ms-seq {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 1px 6px;
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  color: var(--text-2);
  font-weight: 600;
}
.ms-hd {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  min-height: clamp(50px, 3.2em, 64px);
  cursor: pointer;
  transition: background 0.15s;
}
.ms-hd:hover {
  background: var(--bg-hover);
}
.ms-hd-main {
  flex: 1 1 220px;
  min-width: 0;
}
.ms-title-row {
  flex-wrap: wrap;
}
.ms-desc {
  max-width: clamp(220px, 24em, 520px);
}
.ms-hd .caret {
  color: var(--text-3);
  font-size: calc(var(--fs-xs) * 0.92);
  width: 1.2em;
  flex-shrink: 0;
  transition: transform 0.15s;
}
.ms-card.open .ms-hd .caret {
  transform: rotate(90deg);
}
.ms-title {
  font-weight: 600;
  font-size: var(--fs-body);
  color: var(--text-1);
  overflow-wrap: anywhere;
}
.ms-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: 2px;
}
.ms-right {
  margin-left: auto;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-4);
  font-size: var(--fs-xs);
  color: var(--text-2);
  flex-shrink: 0;
}
.ms-bd {
  border-top: 1px solid var(--border-2);
}
.ms-todo-table th {
  padding: 9px var(--sp-3);
  font-size: var(--fs-xs);
  font-weight: 500;
  color: var(--text-2);
}
.ms-todo-table td {
  padding: 10px var(--sp-3);
  font-size: var(--fs-sm);
  vertical-align: middle;
}
.ms-todo-table .col-check {
  width: clamp(38px, 2.6em, 52px);
}
.ms-todo-table .col-todo {
  min-width: 0;
  word-break: break-word;
  overflow-wrap: anywhere;
}
.ms-todo-table .col-assignee {
  width: clamp(96px, 6.8em, 148px);
}
.ms-todo-table .col-priority {
  width: clamp(76px, 5.2em, 112px);
}
.ms-todo-table .col-date {
  width: clamp(148px, 10em, 210px);
}
.ms-todo-table .col-status {
  width: clamp(88px, 6em, 130px);
}
.ms-todo-table .col-jira {
  width: clamp(180px, 12.5em, 260px);
}
.ms-todo-table .col-op {
  width: clamp(200px, 14em, 290px);
}
.overview-table .ov-col-assignee {
  width: clamp(104px, 7.5em, 160px);
}
.overview-table .ov-col-date {
  width: clamp(156px, 11em, 224px);
}
.overview-table .ov-col-num {
  width: clamp(100px, 7em, 148px);
  text-align: right;
}
.overview-table .ov-col-narrow-num {
  width: clamp(76px, 5.5em, 116px);
  text-align: right;
}
.overview-table .ov-col-rate {
  width: clamp(150px, 10.5em, 220px);
}
.overview-table .ov-col-op {
  width: clamp(92px, 6.5em, 136px);
}
.modal-form-row {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-4);
}
.modal-form-row > .form-item.flex-1 {
  flex: 1 1 180px;
  min-width: 0;
}
.modal-order-item {
  width: clamp(110px, 8em, 160px);
  flex: 0 0 auto;
}
.ms-desc-textarea {
  min-height: clamp(64px, 4.5em, 96px);
}
.todo-compact-meta {
  display: none;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
  margin-top: 6px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}
.compact-sep {
  color: var(--text-4);
}
.inline-jira-btn {
  color: var(--primary);
  border-color: var(--primary-border);
  background: var(--bg-card);
  white-space: nowrap;
}
.inline-jira-btn:hover:not([disabled]) {
  border-color: var(--primary);
  background: var(--primary-bg);
  color: var(--primary);
}
.jira-cell-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.inline-jira-retry {
  min-height: var(--ctl-xs);
  height: auto;
  padding: 0.15em 0.55em;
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
.ms-ft {
  padding: var(--sp-2) var(--sp-3);
  border-top: 1px dashed var(--border-2);
  background: var(--bg-card);
}
.ms-todo-pagination {
  padding: 6px var(--sp-3);
  border-top: 1px solid var(--border-2);
  background: var(--bg-card);
}
.card-pagination {
  margin-top: var(--sp-2);
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}

.todo-filters, .todo-scopes, .recent-completion {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}
.todo-filters {
  flex-wrap: wrap;
}
.todo-search {
  width: 270px;
}
.todo-scopes {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  gap: 0;
  overflow: hidden;
}
.todo-scopes button,
.recent-completion button,
.op-actions button.link {
  border: 0;
  padding: 0;
  background: transparent;
  font: inherit;
  cursor: pointer;
}
.todo-scopes button {
  padding: 5px 12px;
  color: var(--text-2);
  font-size: var(--fs-sm);
  white-space: nowrap;
}
.todo-scopes button + button { border-left: 1px solid var(--border); }
.todo-scopes button:not(:disabled):hover { background: var(--bg-hover); }
.todo-scopes button[aria-pressed="true"] {
  background: var(--primary-bg);
  color: var(--primary);
  font-weight: 600;
}
.todo-scopes button:disabled { opacity: .5; cursor: default; }
.todo-scopes button:focus-visible { outline-offset: -3px; }
.recent-completion {
  position: fixed;
  z-index: 61;
  bottom: 84px;
  right: 32px;
  padding: 12px 16px;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  box-shadow: 0 4px 16px rgba(0, 0, 0, .12);
  font-size: var(--fs-sm);
}
.recent-completion span { max-width: 24em; }
.focused-todo > td {
  background: var(--primary-bg);
}

.done-row .col-todo .t-1 {
  text-decoration: line-through;
  color: var(--text-3);
}

.todo-filter-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: 6px 10px;
  border-radius: var(--radius);
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--primary-active, var(--primary));
}

.todo-extra-strip {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 5px 8px;
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  font-size: var(--fs-xs);
  line-height: 1.45;
  color: var(--text-2);
}

.todo-extra-row {
  display: flex;
  align-items: baseline;
  gap: 6px;
  min-width: 0;
}

.todo-extra-label {
  flex-shrink: 0;
  font-weight: 600;
  color: var(--text-2);
  background: var(--bg-card);
  border: 1px solid var(--border-2);
  border-radius: var(--radius-sm);
  padding: 0 5px;
  line-height: 1.35;
}

.todo-extra-val {
  flex: 1;
  min-width: 0;
  color: var(--text-1);
  white-space: pre-wrap;
  word-break: break-word;
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  overflow: hidden;
}

.todo-extra-strip.expanded .todo-extra-val {
  display: block;
  -webkit-line-clamp: unset;
  overflow: visible;
}

.todo-extra-toggle {
  align-self: flex-start;
  padding: 0;
  margin-top: 2px;
  border: none;
  background: transparent;
  color: var(--primary);
  font-size: var(--fs-xs);
  cursor: pointer;
}

.todo-extra-toggle:hover {
  text-decoration: underline;
}

.todo-detail-trigger {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1px 7px;
  border-radius: var(--radius-full);
  border: 1px solid var(--border);
  background: var(--bg-page);
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 1.5;
  cursor: pointer;
  white-space: nowrap;
  transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}
.todo-detail-trigger:hover,
.todo-detail-trigger.open {
  border-color: var(--primary-border);
  background: var(--primary-bg);
  color: var(--primary-active, var(--primary));
}
.todo-detail-caret {
  display: inline-block;
  font-size: 10px;
  transition: transform 0.15s ease;
}
.todo-detail-trigger.open .todo-detail-caret {
  transform: rotate(90deg);
}
.ms-todo-table tr.has-detail-open > td {
  border-bottom-color: transparent;
}
.ms-todo-table tr.todo-detail-row:hover > td {
  background: transparent;
}
.ms-todo-table td.todo-detail-cell {
  padding: 0 var(--sp-4) 12px var(--sp-4);
  background: transparent;
}
.todo-detail-panel {
  width: 100%;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 14px;
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  border-left: 3px solid var(--primary);
  font-size: var(--fs-sm);
  line-height: 1.55;
}
.todo-detail-item {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  min-width: 0;
}
.todo-detail-label {
  flex-shrink: 0;
  padding: 1px 8px;
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  border: 1px solid var(--border);
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 600;
  line-height: 1.5;
  white-space: nowrap;
}
.todo-detail-val {
  flex: 1;
  min-width: 0;
  color: var(--text-1);
  white-space: pre-wrap;
  word-break: break-word;
  overflow-wrap: anywhere;
}

.delete-error-banner {
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-3);
  font-size: var(--fs-sm);
  line-height: 1.5;
}

.batch-bar {
  position: fixed;
  left: var(--sidebar-w);
  right: 0;
  bottom: 0;
  min-height: clamp(52px, 3.4em, 66px);
  background: var(--bg-card);
  border-top: 1px solid var(--border);
  box-shadow: var(--shadow-2);
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-2) var(--sp-6);
  z-index: 60;
}

.overview-kpis {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(clamp(160px, 11em, 240px), 1fr));
  gap: var(--sp-4);
}
.btn-ai-summary {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: var(--primary-bg);
  border-color: var(--primary-border);
  color: var(--primary-active);
  font-weight: 500;
}
.btn-ai-summary:hover {
  background: var(--bg-card);
  border-color: var(--primary);
  color: var(--primary);
}
.kpi-card {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: var(--sp-4);
}
.kpi-val {
  font-size: var(--fs-kpi);
  font-weight: 600;
  line-height: 1.2;
  margin-top: 4px;
}

@container (max-width: 920px) {
  .ms-todo-table th,
  .ms-todo-table td {
    padding: 10px 8px;
  }
  .ms-todo-table .col-compact-hide {
    display: none;
  }
  .ms-todo-table .todo-compact-meta {
    display: flex;
  }
  .ms-todo-table .col-check {
    width: 32px;
    padding-left: 8px;
    padding-right: 4px;
  }
  .ms-todo-table .col-jira {
    width: clamp(108px, 7.8em, 152px);
  }
  .ms-todo-table .col-op {
    width: clamp(112px, 8em, 160px);
    white-space: normal;
  }
  .ms-todo-table .op-actions {
    flex-wrap: wrap;
    gap: 4px 8px;
  }
}

@media (max-width: 1024px) {
  .batch-bar {
    padding: var(--sp-2) var(--sp-4);
    gap: var(--sp-2);
  }
}
</style>
