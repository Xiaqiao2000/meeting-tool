<script setup lang="ts">
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { confirmLinkedCompletion } from '@/stores/jiraCompletion'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import JiraSyncModal from '@/components/JiraSyncModal.vue'
import ProgressBar from '@/components/ProgressBar.vue'
import ProjectEventRemediationPanel from './ProjectEventRemediationPanel.vue'
import ProjectFormDrawer from './ProjectFormDrawer.vue'
import ProjectNotesPanel from './ProjectNotesPanel.vue'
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
  StatsSummary,
  Todo
} from '@/api/types'
import { useClientPagination, useKeyedPagination } from '@/composables/useClientPagination'
import {
  extractMeetingIdFromPath,
  parsePositiveIntQuery,
  parseSafeReturnPath,
  returnLabelForPath
} from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import {
  calcRate,
  formatDateTime,
  priorityLabel,
  priorityTagClass,
  priorityWeight,
  projectStatusLabel,
  projectStatusTagClass,
  shortMd,
  syncStateMeta,
  todoStatusMeta
} from '@/utils/format'
import {
  canDeleteJiraTodo,
  canRetryJiraTodo,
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
const project = ref<Project | null>(null)
let projectRequestSeq = 0

type DetailTab = 'events' | 'milestones' | 'summaries' | 'board' | 'overview' | 'timeline'
const activeTab = ref<DetailTab>('milestones')
const initializedTab = ref(false)
const selectedRemediationEventId = computed<number | null>(() =>
  parsePositiveIntQuery(route.query.event)
)
const selectedNoteId = computed<number | null>(() =>
  parsePositiveIntQuery(route.query.noteId)
)

function buildProjectTabQuery(tab: DetailTab, eventId: number | null = null): Record<string, string> {
  const query: Record<string, string> = {}
  const safeFrom = parseSafeReturnPath(route.query.from)
  if (safeFrom) query.from = safeFrom
  const mid = parsePositiveIntQuery(route.query.mid)
  if (mid) query.mid = String(mid)
  query.tab = tab
  if (tab === 'events' && eventId) {
    query.event = String(eventId)
  }
  return query
}

function selectDetailTab(tab: DetailTab) {
  activeTab.value = tab
  void router.replace({
    path: `/projects/${projectId.value}`,
    query: buildProjectTabQuery(tab, null)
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

const expandedMilestones = ref<Set<number>>(new Set())
const initializedExpansion = ref(false)
const archivedOpen = ref(false)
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
const jiraModalTodos = ref<Todo[]>([])
const busyTodoIds = ref<Set<number>>(new Set())

const projectId = computed(() => Number(route.params.id))

const isEventsProject = computed(() => project.value?.group_kind === 'events')

const milestones = computed<Milestone[]>(() => {
  if (!project.value?.milestones) return []
  return project.value.milestones.slice().sort((a, b) => a.order - b.order || a.id - b.id)
})

const allTodos = computed<Todo[]>(() => {
  return project.value?.todos || []
})

const activeTodos = computed<Todo[]>(() => {
  return allTodos.value.filter((t) => t.status !== 'done')
})

const archivedTodos = computed<Todo[]>(() => {
  return allTodos.value
    .filter((t) => t.status === 'done')
    .slice()
    .sort((a, b) => {
      const ca = a.completed_at || ''
      const cb = b.completed_at || ''
      if (ca !== cb) return ca < cb ? 1 : -1
      return b.id - a.id
    })
})

const MS_TODO_PAGE_SIZE = 10
const msPagination = useClientPagination(milestones, 8)
const msTodoPagination = useKeyedPagination(MS_TODO_PAGE_SIZE)
const archivedPagination = useClientPagination(archivedTodos, 10)
const overviewMsPagination = useClientPagination(milestones, 10)

function locateMilestonePage(msId: number) {
  const realIdx = milestones.value.findIndex((m) => m.id === msId)
  if (realIdx >= 0) {
    msPagination.goToIndex(realIdx)
  }
}

const milestoneMap = computed(() => {
  const map = new Map<number, Milestone>()
  for (const m of milestones.value) map.set(m.id, m)
  return map
})

const projectStats = computed<StatsSummary>(() => {
  if (project.value?.stats) return project.value.stats
  const list = allTodos.value
  const total = list.length
  const done = list.filter((t) => t.status === 'done').length
  const open = total - done
  const overdue = list.filter((t) => t.overdue && t.status !== 'done').length
  const blocked = list.filter((t) => Boolean(t.block_reason) && t.status !== 'done').length
  return { total, open, done, overdue, blocked }
})

const projectRate = computed(() => calcRate(projectStats.value.done, projectStats.value.total))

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
  return canOperateTodo(todo) || canInlineCreateJira(todo)
}

function hasAnyBatchableTodoInMilestone(msId: number): boolean {
  return activeTodosOfMilestone(msId).some((t) => canSelectTodoForBatch(t))
}

function hasAnyTodoAction(todo: Todo): boolean {
  return canCompleteTodo(todo) || canOperateTodo(todo) || canDeleteTodo(todo)
}

function hasAnyTodoActionInMilestone(msId: number): boolean {
  return activeTodosOfMilestone(msId).some((t) => hasAnyTodoAction(t))
}

function hasAnyArchivedTodoAction(todo: Todo): boolean {
  return canCompleteTodo(todo) || canOperateTodo(todo) || canDeleteTodo(todo)
}

const showArchivedOpCol = computed(() =>
  archivedTodos.value.some((t) => hasAnyArchivedTodoAction(t))
)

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

function todosOfMilestoneAll(msId: number): Todo[] {
  return allTodos.value.filter((t) => t.milestone_id === msId)
}

function activeTodosOfMilestone(msId: number): Todo[] {
  return activeTodos.value
    .filter((t) => t.milestone_id === msId)
    .slice()
    .sort((a, b) => {
      const pw = priorityWeight(a.priority) - priorityWeight(b.priority)
      if (pw !== 0) return pw
      const ea = a.end_date || '9999-99-99'
      const eb = b.end_date || '9999-99-99'
      if (ea !== eb) return ea < eb ? -1 : 1
      return a.id - b.id
    })
}

function doneCountOfMilestone(msId: number): number {
  return allTodos.value.filter((t) => t.milestone_id === msId && t.status === 'done').length
}

function milestoneStats(m: Milestone): StatsSummary & { rate: number | null } {
  const list = todosOfMilestoneAll(m.id)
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

function applyRouteQueryBehavior(applyDefault = false) {
  if (project.value?.id !== projectId.value) return
  const isEvents = project.value.group_kind === 'events'
  const tabQ = route.query.tab
  const msParam = route.query.ms
  const msId =
    msParam !== undefined && msParam !== null && String(msParam) !== '' ? Number(msParam) : NaN
  const hasValidMs = !Number.isNaN(msId) && msId > 0

  if (isEvents && (tabQ === 'event_records' || tabQ === 'milestones' || hasValidMs)) {
    onSelectRemediationEvent(selectedRemediationEventId.value)
    return
  }
  if (hasValidMs) {
    activeTab.value = 'milestones'
    locateMilestonePage(msId)
    const next = new Set(expandedMilestones.value)
    next.add(msId)
    expandedMilestones.value = next
    highlightedMsId.value = msId
    // If the targeted milestone only has archived todos, stay helpful
    scheduleTimer(() => {
      const el = document.querySelector(`[data-ms-id="${msId}"]`)
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
    }, 80)
    return
  }

  if (
    tabQ === 'overview' ||
    tabQ === 'timeline' ||
    tabQ === 'milestones' ||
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

async function loadContextMeeting() {
  const seq = ++meetingRequestSeq
  const mid = contextMeetingId.value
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
  }
}

async function loadProject(silent = false) {
  const seq = ++projectRequestSeq
  const id = projectId.value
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
    project.value = data

    // Clean up selected todo IDs that are no longer active or batch-operable
    const validIds = new Set(
      (data.todos || [])
        .filter((t) => t.status !== 'done' && canSelectTodoForBatch(t))
        .map((t) => t.id)
    )
    const nextSel = new Set<number>()
    selectedTodoIds.value.forEach((id) => {
      if (validIds.has(id)) nextSel.add(id)
    })
    selectedTodoIds.value = nextSel

    if (!initializedExpansion.value && data.group_kind !== 'events') {
      const next = new Set<number>()
      const msList = data.milestones || []
      const msFromQuery = Number(route.query.ms)
      if (!Number.isNaN(msFromQuery) && msFromQuery > 0) {
        next.add(msFromQuery)
      } else {
        // Expand milestones that have active todos, or the first milestone by default
        for (const m of msList) {
          const hasOpen = (data.todos || []).some((t) => t.milestone_id === m.id && t.status !== 'done')
          if (hasOpen) next.add(m.id)
        }
        if (next.size === 0 && msList[0]) {
          next.add(msList[0].id)
        }
      }
      expandedMilestones.value = next
      initializedExpansion.value = true
    }

    if (!initializedTab.value) {
      applyRouteQueryBehavior(true)
      initializedTab.value = true
    } else if (data.group_kind === 'events' && activeTab.value === 'milestones') {
      onSelectRemediationEvent(null)
    } else if (data.group_kind !== 'events' && activeTab.value === 'events') {
      selectDetailTab('milestones')
    }
    return true
  } catch (err) {
    if (seq !== projectRequestSeq || id !== projectId.value) return true
    if (!silent || project.value?.id !== id) {
      notFound.value = true
      store.notifyError(err, '加载项目详情失败')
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
  const next = new Set(expandedMilestones.value)
  if (next.has(msId)) next.delete(msId)
  else next.add(msId)
  expandedMilestones.value = next
}

function jumpToMilestone(msId: number) {
  activeTab.value = 'milestones'
  void router.replace({
    path: `/projects/${projectId.value}`,
    query: buildProjectTabQuery('milestones', null)
  })
  locateMilestonePage(msId)
  const next = new Set(expandedMilestones.value)
  next.add(msId)
  expandedMilestones.value = next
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
    const list = allTodos.value.filter((t) => t.assignee === uid)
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
      if (projectId.value === targetProjectId) {
        const next = new Set(expandedMilestones.value)
        next.add(created.id)
        expandedMilestones.value = next
      }
      store.toast('里程碑已创建', 'success')
    }

    store.emitLiveSync('project', { projectId: targetProjectId })
    if (unmounted || projectId.value !== targetProjectId) return
    msModal.open = false
    await loadProject(true)
    if (createdId !== null && projectId.value === targetProjectId) {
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
  const existingTodos = todosOfMilestoneAll(m.id)
  if (existingTodos.length > 0) {
    store.toast(
      `该里程碑下仍有 ${existingTodos.length} 条待办（含已归档），请先移走或删除待办后再删除里程碑`,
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
    const next = new Set(expandedMilestones.value)
    next.delete(m.id)
    expandedMilestones.value = next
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

function onTodoSaved(saved: Todo) {
  locateMilestonePage(saved.milestone_id)
  const next = new Set(expandedMilestones.value)
  next.add(saved.milestone_id)
  expandedMilestones.value = next
  loadProject(true)
}

async function onTodoSavedAndJira(saved: Todo) {
  locateMilestonePage(saved.milestone_id)
  const next = new Set(expandedMilestones.value)
  next.add(saved.milestone_id)
  expandedMilestones.value = next
  await loadProject(true)
  const fresh = allTodos.value.find((t) => t.id === saved.id) || saved
  openSingleJira(fresh)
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
    store.toast('已完成并归入已归档待办', 'success')
    store.emitLiveSync('todo', { projectId: targetProjectId })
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
    locateMilestonePage(todo.milestone_id)
    const next = new Set(expandedMilestones.value)
    next.add(todo.milestone_id)
    expandedMilestones.value = next
    store.toast('已取消完成，恢复至对应里程碑', 'success')
    store.emitLiveSync('todo', { projectId: targetProjectId })
    await loadProject(true)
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
      blockModal.todos = activeTodos.value.filter(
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
  const selectable = activeTodosOfMilestone(msId).filter((t) => canSelectTodoForBatch(t))
  if (selectable.length === 0) return false
  return selectable.every((t) => selectedTodoIds.value.has(t.id))
}

function isMilestonePartiallySelected(msId: number): boolean {
  const selectable = activeTodosOfMilestone(msId).filter((t) => canSelectTodoForBatch(t))
  if (selectable.length === 0) return false
  const count = selectable.filter((t) => selectedTodoIds.value.has(t.id)).length
  return count > 0 && count < selectable.length
}

function toggleSelectMilestoneAll(msId: number, checked: boolean) {
  const selectable = activeTodosOfMilestone(msId).filter((t) => canSelectTodoForBatch(t))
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
  return activeTodos.value.filter(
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
  jiraModalTodos.value = [todo]
  jiraModalOpen.value = true
}

function openSelectedJira() {
  if (jiraModalOpen.value) return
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

function onJiraUpdated() {
  const targetProjectId = projectId.value
  store.emitLiveSync('todo', { projectId: targetProjectId })
  if (!unmounted && projectId.value === targetProjectId) {
    loadProject(true)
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
    store.emitLiveSync('todo', { projectId: targetProjectId })
    await loadProject(true)
    if (projectId.value === targetProjectId) {
      scheduleTimer(() => {
        if (projectId.value === targetProjectId) loadProject(true)
      }, 1500)
      scheduleTimer(() => {
        if (projectId.value === targetProjectId) loadProject(true)
      }, 3000)
    }
  } catch (err) {
    store.notifyError(err, '重试 Jira 同步失败')
  } finally {
    markTodoBusy(todo.id, false)
  }
}

watch(
  () => route.params.id,
  () => {
    clearPendingTimers()
    initializedExpansion.value = false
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
    jiraModalTodos.value = []
    archivedOpen.value = false
    msPagination.resetPage()
    msTodoPagination.reset()
    archivedPagination.resetPage()
    overviewMsPagination.resetPage()
    followerWorkloadsPagination.resetPage()
    loadProject()
  }
)

watch(
  () => route.query,
  () => {
    applyRouteQueryBehavior(false)
  }
)

watch(contextMeetingId, () => {
  loadContextMeeting()
})

let offSync: (() => void) | null = null

onMounted(() => {
  loadProject()
  loadContextMeeting()
  offSync = store.onLiveSync((ev) => {
    if (ev.kind === 'meeting') {
      if (!ev.meetingId || ev.meetingId === contextMeetingId.value) {
        loadContextMeeting()
      }
    }
    if (ev.kind === 'todo' || ev.kind === 'project' || ev.kind === 'meeting' || ev.kind === 'event') {
      const isSharedEventSync = ev.kind === 'event' && project.value?.group_kind === 'events'
      if (isSharedEventSync || !ev.projectId || ev.projectId === projectId.value) {
        loadProject(true)
      }
    }
  })
})

onBeforeUnmount(() => {
  unmounted = true
  clearPendingTimers()
  ++projectRequestSeq
  ++meetingRequestSeq
  if (offSync) offSync()
})
</script>

<template>
  <div style="padding-bottom: 72px">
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
      <p>该项目不存在或无权访问</p>
      <RouterLink :to="returnPath" class="btn btn-primary btn-sm">{{ returnButtonLabel }}</RouterLink>
    </div>

    <template v-else>
      <!-- 页头与面包屑 -->
      <div class="page-hd">
        <div>
          <div class="t-sm t-3 mb-2">
            <RouterLink :to="returnPath">‹ {{ returnLabel }}</RouterLink>
            <span> / </span>
            <span class="t-1">{{ project.name }}</span>
          </div>
          <div class="flex items-center gap-3" style="flex-wrap: wrap">
            <h1 class="t-h1">{{ project.name }}</h1>
            <span v-if="isEventsProject" class="tag tag-processing">事件维护</span>
            <span class="tag" :class="projectStatusTagClass(project.status)">
              {{ projectStatusLabel(project.status) }}
            </span>
          </div>
        </div>

        <div class="flex gap-2 project-header-actions">
          <a class="btn btn-file-export" :href="api.projectExportUrl(project.id)" download>项目导出</a>
          <RouterLink :to="timelineLocation" class="btn">
            项目时间线
          </RouterLink>
          <button
            v-if="store.canEditProjectMeta(project)"
            type="button"
            class="btn"
            @click="projectDrawerOpen = true"
          >
            编辑项目
          </button>
          <button
            v-if="store.canDeleteProject(project)"
            type="button"
            class="btn btn-danger"
            @click="openDeleteProjectModal"
          >
            删除项目
          </button>
        </div>
      </div>

      <div v-if="showLiveHostBanner && liveHostMeeting" class="live-host-banner">
        本项目在您主持的「{{ liveHostMeeting.title }}」议程中。
        <template v-if="isEventsProject">会中可为已有整改待办代建 Jira。</template>
        <template v-else>会中可新增里程碑，新建、编辑、转交或完成待办，也可为项目成员代建 Jira。</template>
      </div>

      <!-- 项目信息条 -->
      <div class="info-strip">
        <div class="info-item">
          <span class="lbl">所属分组</span>
          <b>{{ store.groupName(project.group_id) }}</b>
        </div>
        <div class="info-item">
          <span class="lbl">汇报人</span>
          <b>{{ store.personName(project.reporter) }}</b>
        </div>
        <div class="info-item" :title="followersDisplay(project.followers).full">
          <span class="lbl">跟进人 ({{ project.followers.length }})</span>
          <b>{{ followersDisplay(project.followers).short }}</b>
        </div>
        <div class="info-item">
          <span class="lbl">计划起止</span>
          <b class="t-num">
            {{
              project.start_date || project.end_date
                ? `${project.start_date || '—'} ~ ${project.end_date || '—'}`
                : '未设置'
            }}
          </b>
        </div>
        <template v-if="isEventsProject">
          <div class="info-item">
            <span class="lbl">事件总数</span>
            <b class="t-num" :class="{ 't-primary': (project.event_count ?? 0) > 0 }">
              {{ project.event_count ?? 0 }} 条
            </b>
          </div>
          <div class="info-item">
            <span class="lbl">最近更新</span>
            <b class="t-num" :class="{ 't-3': !project.last_event_at }">
              {{ project.last_event_at ? formatDateTime(project.last_event_at) : '暂无更新' }}
            </b>
          </div>
          <div v-if="project.event_system_ids && project.event_system_ids.length > 0" class="info-item">
            <span class="lbl">关联系统 ID</span>
            <div class="flex gap-1 mt-1" style="flex-wrap: wrap">
              <span
                v-for="sid in project.event_system_ids"
                :key="sid"
                class="tag tag-processing t-num"
              >
                {{ sid }}
              </span>
            </div>
          </div>
        </template>
        <template v-else>
          <div class="info-item">
            <span class="lbl">完成率 ({{ projectStats.done }}/{{ projectStats.total }})</span>
            <div style="margin-top: 4px">
              <ProgressBar :rate="projectRate" width="64px" />
            </div>
          </div>
          <div class="info-item">
            <span class="lbl">逾期</span>
            <b class="t-num" :class="{ 't-error': projectStats.overdue > 0 }">
              {{ projectStats.overdue }} 条
            </b>
          </div>
          <div class="info-item">
            <span class="lbl">阻塞</span>
            <b
              class="t-num"
              :style="{ color: projectStats.blocked > 0 ? 'var(--warning-text)' : undefined }"
            >
              {{ projectStats.blocked }} 条
            </b>
          </div>
        </template>
        <div v-if="project.risk" class="info-risk">
          <span class="t-xs">⚠ 风险与需协调：</span>
          <span>{{ project.risk }}</span>
        </div>
      </div>

      <!-- 顶部标签切换 -->
      <div class="tabs detail-tabs" role="tablist" aria-label="项目详情视图切换">
        <button
          v-if="isEventsProject"
          type="button"
          role="tab"
          class="tab"
          :class="{ active: activeTab === 'events' }"
          :aria-selected="activeTab === 'events'"
          @click="selectDetailTab('events')"
        >
          事件 ({{ project.event_count ?? 0 }})
        </button>
        <button
          v-else
          type="button"
          role="tab"
          class="tab"
          :class="{ active: activeTab === 'milestones' }"
          :aria-selected="activeTab === 'milestones'"
          @click="selectDetailTab('milestones')"
        >
          里程碑与待办 ({{ activeTodos.length }})
        </button>
        <button
          type="button"
          role="tab"
          class="tab"
          :class="{ active: activeTab === 'summaries' }"
          :aria-selected="activeTab === 'summaries'"
          @click="selectDetailTab('summaries')"
        >
          项目总结
        </button>
        <button
          type="button"
          role="tab"
          class="tab"
          :class="{ active: activeTab === 'board' }"
          :aria-selected="activeTab === 'board'"
          @click="selectDetailTab('board')"
        >
          项目留言板
        </button>
        <button
          type="button"
          role="tab"
          class="tab"
          :class="{ active: activeTab === 'overview' }"
          :aria-selected="activeTab === 'overview'"
          @click="selectDetailTab('overview')"
        >
          概览
        </button>
        <button
          type="button"
          role="tab"
          class="tab"
          :class="{ active: activeTab === 'timeline' }"
          :aria-selected="activeTab === 'timeline'"
          @click="selectDetailTab('timeline')"
        >
          时间线
        </button>
      </div>

      <!-- ==================== 标签页 0：事件 ==================== -->
      <div v-if="activeTab === 'events' && isEventsProject && project">
        <ProjectEventRemediationPanel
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
        <div class="flex items-center justify-between mb-3" style="flex-wrap: wrap; gap: var(--sp-2)">
          <div class="t-sm t-2">
            共 <b class="t-num">{{ milestones.length }}</b> 个里程碑 · 在制待办
            <b class="t-num">{{ activeTodos.length }}</b> 条 · 已归档
            <b class="t-num">{{ archivedTodos.length }}</b> 条
          </div>
          <div class="flex gap-2 ms-toolbar-actions">
            <button
              v-if="canCreateTodo" type="button" class="btn btn-sm btn-file-import"
              :disabled="!milestones.length" :title="milestones.length ? '导入到当前项目' : '请先新增里程碑'"
              @click="todoImportOpen = true"
            >批量导入待办</button>
            <a v-if="canCreateTodo" class="btn btn-sm btn-file-template"
              :href="api.todosTemplateUrl(todoImportScope)" download="待办导入模板.xlsx">下载待办模板</a>
            <a class="btn btn-sm btn-file-export"
              :href="api.todosExportUrl({ project_id: project.id, include_done: true })"
              download="待办清单.xlsx">导出待办</a>
            <button
              v-if="canCreateMs"
              type="button"
              class="btn btn-sm"
              @click="openCreateMilestone"
            >
              + 新增里程碑
            </button>
            <button
              v-if="canCreateTodo && milestones.length > 0"
              type="button"
              class="btn btn-sm"
              @click="openCreateTodo()"
            >
              + 新增待办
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
        </div>

        <!-- 里程碑空态 -->
        <div v-if="milestones.length === 0" class="panel empty">
          <div class="ico">▢</div>
          <p>暂无里程碑，请先新增里程碑</p>
          <button
            v-if="canCreateMs"
            type="button"
            class="btn btn-primary btn-sm"
            @click="openCreateMilestone"
          >
            + 新增里程碑
          </button>
        </div>

        <!-- 里程碑折叠面板列表 -->
        <div v-else>
          <div
            v-for="{ item: m, index: msRealIdx } in msPagination.indexedItems.value"
            :key="m.id"
            :data-ms-id="m.id"
            class="ms-card"
            :class="{
              open: expandedMilestones.has(m.id),
              highlighted: highlightedMsId === m.id
            }"
          >
            <div class="ms-hd" @click="toggleMilestone(m.id)">
              <span class="caret">▶</span>
              <div class="ms-hd-main">
                <div class="flex items-center gap-2 ms-title-row">
                  <span class="t-xs t-3 t-num ms-seq">#{{ msRealIdx + 1 }}</span>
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

            <div v-if="expandedMilestones.has(m.id)" class="ms-bd">
              <div v-if="activeTodosOfMilestone(m.id).length === 0" class="empty" style="padding: 24px">
                <p style="margin-bottom: 0" class="t-sm">
                  暂无未完成待办
                  <template v-if="doneCountOfMilestone(m.id) > 0">
                    （已完成 {{ doneCountOfMilestone(m.id) }} 条见底部已归档区）
                  </template>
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
                            title="全选本里程碑可操作未完成待办"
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
                        <th class="col-jira">Jira 同步</th>
                        <th v-if="hasAnyTodoActionInMilestone(m.id)" class="col-op">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr
                        v-for="t in msTodoPagination.slice(m.id, activeTodosOfMilestone(m.id), MS_TODO_PAGE_SIZE)"
                        :key="t.id"
                        :class="{ selected: selectedTodoIds.has(t.id) }"
                      >
                      <td v-if="hasAnyBatchableTodoInMilestone(m.id)" class="col-check">
                        <input
                          v-if="canSelectTodoForBatch(t)"
                          type="checkbox"
                          :checked="selectedTodoIds.has(t.id)"
                          :disabled="t.status === 'done'"
                          title="勾选用于批量操作"
                          @change="
                            toggleSelectTodo(t.id, ($event.target as HTMLInputElement).checked)
                          "
                        />
                      </td>

                      <td class="col-todo">
                        <div class="t-1" style="font-weight: 500">{{ t.title }}</div>
                        <div v-if="t.description" class="t-xs t-3 mt-1">{{ t.description }}</div>
                        <div
                          v-if="t.block_reason"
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
                          <div class="jira-cell-row">
                            <span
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
                              :disabled="busyTodoIds.has(t.id)"
                              @click="handleRetryJira(t)"
                            >
                              重试
                            </button>
                          </div>
                          <div
                            v-if="
                              (t.sync_state === 'failed' || t.sync_state === 'uncertain') &&
                              t.sync_error
                            "
                            class="t-xs mt-1 jira-sync-error"
                            :class="t.sync_state === 'failed' ? 't-error' : 't-2'"
                          >
                            {{ t.sync_error }}
                          </div>
                        </template>
                      </td>

                      <td v-if="hasAnyTodoActionInMilestone(m.id)" class="col-op">
                        <div class="op-actions">
                          <span
                            v-if="canCompleteTodo(t)"
                            class="link"
                            @click="handleCompleteTodo(t)"
                          >
                            完成
                          </span>

                          <template v-if="canOperateTodo(t)">
                            <span
                              v-if="t.block_reason"
                              class="link"
                              @click="handleUnblockTodo(t)"
                            >
                              解除阻塞
                            </span>
                            <span
                              v-else
                              class="link"
                              @click="openBlockTodoModal(t)"
                            >
                              标阻塞
                            </span>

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
                    </tbody>
                  </table>
                </div>
                <CompactPagination
                  :page="msTodoPagination.getPage(m.id, activeTodosOfMilestone(m.id).length, MS_TODO_PAGE_SIZE)"
                  :page-size="MS_TODO_PAGE_SIZE"
                  :total="activeTodosOfMilestone(m.id).length"
                  unit="条待办"
                  compact
                  class="ms-todo-pagination"
                  @update:page="(p) => msTodoPagination.setPage(m.id, p, activeTodosOfMilestone(m.id).length, MS_TODO_PAGE_SIZE)"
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
            unit="个里程碑"
            class="mt-3"
          />
        </div>

        <!-- 底部默认折叠：已归档待办（已完成） -->
        <div class="arch-card" :class="{ open: archivedOpen }">
          <div class="arch-hd" @click="archivedOpen = !archivedOpen">
            <span>
              <b>已归档待办（已完成）</b>
              <span class="t-num t-3" style="margin-left: 6px">共 {{ archivedTodos.length }} 条</span>
            </span>
            <span class="t-xs t-3">{{ archivedOpen ? '收起 ▴' : '展开 ▾' }}</span>
          </div>

          <div v-if="archivedOpen" class="arch-bd">
            <div v-if="archivedTodos.length === 0" class="empty" style="padding: 24px">
              <p style="margin-bottom: 0" class="t-sm">暂无已归档待办</p>
            </div>

            <template v-else>
              <div class="table-wrap">
                <table class="table arch-todo-table">
                  <thead>
                    <tr>
                      <th class="col-todo">待办标题</th>
                      <th class="col-ms col-compact-hide">所属里程碑</th>
                      <th class="col-assignee col-compact-hide">跟进人</th>
                      <th class="col-completed col-compact-hide">完成时间</th>
                      <th class="col-jira">Jira 同步</th>
                      <th v-if="showArchivedOpCol" class="col-op">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="t in archivedPagination.items.value" :key="t.id" class="done-row">
                    <td class="col-todo">
                      <span class="done-title">{{ t.title }}</span>
                      <div class="todo-compact-meta">
                        <span>{{ milestoneMap.get(t.milestone_id)?.title || '—' }}</span>
                        <span class="compact-sep">·</span>
                        <span>{{ store.personName(t.assignee) }}</span>
                        <span class="compact-sep">·</span>
                        <span class="t-num">{{ formatDateTime(t.completed_at) }}</span>
                      </div>
                    </td>
                    <td class="col-ms col-compact-hide t-sm t-3">
                      {{ milestoneMap.get(t.milestone_id)?.title || '—' }}
                    </td>
                    <td class="col-assignee col-compact-hide">{{ store.personName(t.assignee) }}</td>
                    <td class="col-completed col-compact-hide t-num t-xs t-3">
                      {{ formatDateTime(t.completed_at) }}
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
                        <div class="jira-cell-row">
                          <span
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
                            :disabled="busyTodoIds.has(t.id)"
                            @click="handleRetryJira(t)"
                          >
                            重试
                          </button>
                        </div>
                        <div
                          v-if="
                            (t.sync_state === 'failed' || t.sync_state === 'uncertain') &&
                            t.sync_error
                          "
                          class="t-xs mt-1 jira-sync-error"
                          :class="t.sync_state === 'failed' ? 't-error' : 't-2'"
                        >
                          {{ t.sync_error }}
                        </div>
                      </template>
                    </td>
                    <td v-if="showArchivedOpCol" class="col-op">
                      <div class="op-actions">
                        <span
                          v-if="canCompleteTodo(t)"
                          class="link"
                          @click="handleReopenTodo(t)"
                        >
                          取消完成
                        </span>

                        <span
                          v-if="canOperateTodo(t)"
                          class="link"
                          @click="openEditTodo(t)"
                        >
                          编辑
                        </span>

                        <span
                          v-if="canDeleteTodo(t)"
                          class="link link-danger"
                          @click="askDeleteTodo(t)"
                        >
                          删除
                        </span>

                        <span v-if="!hasAnyArchivedTodoAction(t)" class="t-3">—</span>
                      </div>
                    </td>
                  </tr>
                    </tbody>
                  </table>
                </div>
                <CompactPagination
                  v-model:page="archivedPagination.page.value"
                  v-model:page-size="archivedPagination.pageSize.value"
                  :total="archivedPagination.total.value"
                  :page-sizes="[10, 20, 50]"
                  unit="条"
                  compact
                  class="arch-pagination"
                />
              </template>
          </div>
        </div>
      </div>

      <!-- ==================== 标签页 1.5：项目总结 ==================== -->
      <div v-else-if="activeTab === 'summaries' && project">
        <ProjectSummariesPanel :project="project" />
      </div>

      <!-- ==================== 标签页 1.8：项目留言板 ==================== -->
      <div v-else-if="activeTab === 'board' && project">
        <ProjectNotesPanel :project="project" :initial-note-id="selectedNoteId" />
      </div>

      <!-- ==================== 标签页 2：概览 ==================== -->
      <div v-else-if="activeTab === 'overview'">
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
              <table class="table overview-table">
                <thead>
                  <tr>
                    <th>里程碑</th>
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
                      {{ milestoneStats(m).done }} / {{ milestoneStats(m).total }}
                    </td>
                    <td class="t-num" style="text-align: right">
                      <b v-if="milestoneStats(m).overdue > 0" class="t-error">
                        {{ milestoneStats(m).overdue }}
                      </b>
                      <span v-else class="t-3">0</span>
                    </td>
                    <td>
                      <ProgressBar :rate="milestoneStats(m).rate" width="68px" />
                    </td>
                    <td class="col-op">
                      <span class="link" style="margin-right: 0" @click="jumpToMilestone(m.id)">
                        查看待办
                      </span>
                    </td>
                  </tr>
                </tbody>
              </table>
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
        :project-todos="allTodos"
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
        :todos="jiraModalTodos"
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
.page-hd {
  flex-wrap: wrap;
  gap: var(--sp-2);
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
.info-strip {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-5) var(--sp-6);
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: var(--sp-4) var(--sp-5);
  margin-bottom: var(--sp-4);
  align-items: center;
}
.info-item {
  min-width: 0;
  max-width: 100%;
}
.info-item .lbl {
  display: block;
  font-size: var(--fs-xs);
  color: var(--text-3);
}
.info-item b {
  display: block;
  font-size: var(--fs-body);
  font-weight: 500;
  color: var(--text-1);
  margin-top: 2px;
  overflow-wrap: anywhere;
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
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  margin-bottom: var(--sp-3);
  overflow: hidden;
}
.ms-card.highlighted {
  border-color: var(--primary-border);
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
.ms-todo-table th,
.arch-todo-table th {
  padding: var(--sp-2) var(--sp-3);
  font-size: var(--fs-xs);
}
.ms-todo-table td,
.arch-todo-table td {
  padding: var(--sp-2) var(--sp-3);
  font-size: var(--fs-sm);
  vertical-align: middle;
}
.ms-todo-table .col-check {
  width: clamp(38px, 2.6em, 52px);
}
.ms-todo-table .col-todo,
.arch-todo-table .col-todo {
  min-width: 0;
  word-break: break-word;
  overflow-wrap: anywhere;
}
.ms-todo-table .col-assignee,
.arch-todo-table .col-assignee {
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
.ms-todo-table .col-jira,
.arch-todo-table .col-jira {
  width: clamp(180px, 12.5em, 260px);
}
.ms-todo-table .col-op {
  width: clamp(200px, 14em, 290px);
}
.arch-todo-table .col-ms {
  width: clamp(150px, 11em, 240px);
}
.arch-todo-table .col-completed {
  width: clamp(168px, 11.5em, 240px);
}
.arch-todo-table .col-op {
  width: clamp(140px, 9.8em, 210px);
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
.jira-sync-error {
  line-height: 1.4;
  word-break: break-word;
  overflow-wrap: anywhere;
  white-space: normal;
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
.ms-seq {
  flex-shrink: 0;
}
.ms-todo-pagination,
.arch-pagination {
  padding: 6px var(--sp-3);
  border-top: 1px solid var(--border-2);
  background: var(--bg-card);
}
.card-pagination {
  margin-top: var(--sp-2);
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}

.arch-card {
  margin-top: var(--sp-5);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  overflow: hidden;
}
.arch-hd {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  min-height: clamp(44px, 2.8em, 60px);
  height: auto;
  padding: var(--sp-2) var(--sp-4);
  cursor: pointer;
  font-size: var(--fs-sm);
  color: var(--text-2);
}
.arch-hd:hover {
  background: var(--bg-hover);
}
.arch-bd {
  border-top: 1px solid var(--border-2);
}
.done-row td {
  color: var(--text-3);
}
.done-title {
  text-decoration: line-through;
  color: var(--text-3);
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
  .ms-todo-table td,
  .arch-todo-table th,
  .arch-todo-table td {
    padding: 10px 8px;
  }
  .ms-todo-table .col-compact-hide,
  .arch-todo-table .col-compact-hide {
    display: none;
  }
  .ms-todo-table .todo-compact-meta,
  .arch-todo-table .todo-compact-meta {
    display: flex;
  }
  .ms-todo-table .col-check {
    width: 32px;
    padding-left: 8px;
    padding-right: 4px;
  }
  .ms-todo-table .col-jira,
  .arch-todo-table .col-jira {
    width: clamp(108px, 7.8em, 152px);
  }
  .ms-todo-table .col-op,
  .arch-todo-table .col-op {
    width: clamp(112px, 8em, 160px);
    white-space: normal;
  }
  .ms-todo-table .op-actions,
  .arch-todo-table .op-actions {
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
