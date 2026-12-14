<script setup lang="ts">
import { confirmLinkedCompletion } from '@/stores/jiraCompletion'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import JiraSyncModal from '@/components/JiraSyncModal.vue'
import { useClientPagination } from '@/composables/useClientPagination'
import TodoFormDrawer from '@/views/projects/TodoFormDrawer.vue'
import TodoExcelImportModal from '@/views/todos/TodoExcelImportModal.vue'
import { api } from '@/api/client'
import type {
  Milestone,
  Project,
  Todo,
  TodoListQuery,
  TodoPriority,
  TodoScope,
  TodoStatus
} from '@/api/types'
import { buildProjectDetailLocation } from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import {
  priorityLabel,
  priorityTagClass,
  priorityWeight,
  shortDate,
  syncStateMeta,
  todoStatusMeta
} from '@/utils/format'
import {
  canInlineCreateJiraTodo,
  canRetryJiraTodo,
  filterJiraSubmittableTodos,
  formatJiraActionLabel
} from '@/utils/jiraActions'

const store = useAppStore()
const route = useRoute()
const router = useRouter()

const loading = ref(true)
const activeScope = ref<TodoScope>('mine')
const teamMemberMode = ref<'all' | 'others'>('all')
const mineTodos = ref<Todo[]>([])
const teamTodos = ref<Todo[]>([])
const projects = ref<Project[]>([])
const milestones = ref<Milestone[]>([])

const pendingTimers = new Set<ReturnType<typeof setTimeout>>()
let unmounted = false
let internalRouteSync = false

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

const draftFilter = reactive({
  keyword: '',
  assignee: '',
  project_id: '' as string | number,
  status: '' as '' | TodoStatus,
  priority: '' as '' | TodoPriority
})

const appliedFilter = reactive({
  keyword: '',
  assignee: '',
  project_id: '' as string | number,
  status: '' as '' | TodoStatus,
  priority: '' as '' | TodoPriority
})

const quickOverdue = ref(false)
const quickBlocked = ref(false)
const includeArchived = ref(false)

const selectedIds = ref<Set<number>>(new Set())
const busyTodoIds = ref<Set<number>>(new Set())

const jiraModalOpen = ref(false)
const jiraModalTodos = ref<Todo[]>([])
const importModalOpen = ref(false)

const editDrawer = reactive({
  open: false,
  todo: null as Todo | null
})

const blockModal = reactive({
  open: false,
  todos: [] as Todo[],
  review: false,
  reason: '',
  error: '',
  submitting: false
})

interface SavedFilterView {
  id: string
  name: string
  scope?: TodoScope
  teamMemberMode?: 'all' | 'others'
  keyword: string
  assignee: string
  project_id: string | number
  status: '' | TodoStatus
  priority: '' | TodoPriority
  quickMine?: boolean
  quickOverdue: boolean
  quickBlocked: boolean
  includeArchived: boolean
}

const savedViews = ref<SavedFilterView[]>([])
const saveViewModal = reactive({
  open: false,
  name: '',
  error: ''
})

function storageKey(): string {
  const uid = store.state.user?.id || 'guest'
  return `ops_todo_saved_views_${uid}`
}

function loadSavedViews() {
  if (typeof window === 'undefined') return
  try {
    const raw = window.localStorage.getItem(storageKey())
    if (raw) {
      const parsed = JSON.parse(raw)
      if (Array.isArray(parsed)) savedViews.value = parsed
    }
  } catch {
    savedViews.value = []
  }
}

function persistSavedViews() {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(storageKey(), JSON.stringify(savedViews.value))
  } catch {
    // ignore storage quota errors
  }
}

const projectMap = computed(() => {
  const map = new Map<number, Project>()
  for (const p of projects.value) map.set(p.id, p)
  return map
})

const milestoneMap = computed(() => {
  const map = new Map<number, Milestone>()
  for (const m of milestones.value) map.set(m.id, m)
  return map
})

function milestonesOfProject(projectId: number): Milestone[] {
  return milestones.value
    .filter((m) => m.project_id === projectId)
    .slice()
    .sort((a, b) => a.order - b.order || a.id - b.id)
}

function canOperateTodo(todo: Todo): boolean {
  return store.canEditTodoInProject(todo, projectMap.value.get(todo.project_id))
}

function canCompleteTodo(todo: Todo): boolean {
  return store.canCompleteTodoInProject(todo, projectMap.value.get(todo.project_id))
}

function canCreateJira(todo: Todo): boolean {
  return store.canManageTodoJira(todo, projectMap.value.get(todo.project_id))
}

function canInlineCreateJira(todo: Todo): boolean {
  return canInlineCreateJiraTodo(todo, canCreateJira(todo))
}

function canRetryJira(todo: Todo): boolean {
  return canRetryJiraTodo(todo, canCreateJira(todo))
}

function canSelectRow(todo: Todo): boolean {
  if (todo.status === 'done') return false
  return canOperateTodo(todo) || canInlineCreateJira(todo)
}

function hasAnyRowWriteAction(todo: Todo): boolean {
  return canCompleteTodo(todo) || canOperateTodo(todo)
}

function projectDetailLocationForTodo(todo: Todo) {
  return buildProjectDetailLocation(todo.project_id, {
    from: route.fullPath,
    ms: todo.milestone_id
  })
}

const activeTodos = computed(() => (activeScope.value === 'mine' ? mineTodos.value : teamTodos.value))

const mineRelatedProjects = computed(() => {
  const ids = new Set(mineTodos.value.map((t) => t.project_id))
  return projects.value.filter((p) => ids.has(p.id))
})

const teamRelatedProjects = computed(() => {
  const ids = new Set(teamTodos.value.map((t) => t.project_id))
  return projects.value.filter(
    (p) => p.group_kind !== 'events' && (store.involvesProject(p) || ids.has(p.id))
  )
})

const filterProjectOptions = computed(() =>
  activeScope.value === 'mine' ? mineRelatedProjects.value : teamRelatedProjects.value
)

// Summary card stats for both zones (live across loaded datasets)
const mineStats = computed(() => {
  let open = 0
  let overdue = 0
  let blocked = 0
  let pendingJira = 0
  let done = 0
  for (const t of mineTodos.value) {
    if (t.status === 'done') {
      done++
      continue
    }
    open++
    if (t.overdue) overdue++
    if (t.block_reason) blocked++
    if (canInlineCreateJira(t)) pendingJira++
  }
  return { open, overdue, blocked, pendingJira, done }
})

const teamStats = computed(() => {
  let open = 0
  let overdue = 0
  let blocked = 0
  let operable = 0
  for (const t of teamTodos.value) {
    if (t.status === 'done') continue
    open++
    if (t.overdue) overdue++
    if (t.block_reason) blocked++
    if (canOperateTodo(t) || canCompleteTodo(t) || canCreateJira(t)) operable++
  }
  return {
    projectCount: teamRelatedProjects.value.length,
    open,
    overdue,
    blocked,
    operable
  }
})

// Capsule counters for active zone
const overdueCount = computed(() => {
  return activeTodos.value.filter((t) => t.overdue && t.status !== 'done').length
})

const blockedCount = computed(() => {
  return activeTodos.value.filter((t) => Boolean(t.block_reason) && t.status !== 'done').length
})

const archivedDoneCount = computed(() => {
  return activeTodos.value.filter((t) => t.status === 'done').length
})

async function replaceRouteQuery(nextQuery: Record<string, string | undefined>) {
  const cleaned: Record<string, string> = {}
  for (const [k, v] of Object.entries(nextQuery)) {
    if (v !== undefined && v !== '') cleaned[k] = v
  }
  internalRouteSync = true
  try {
    await router.replace({ path: '/todos', query: cleaned })
  } finally {
    internalRouteSync = false
  }
}

function syncRouteQuery() {
  const q = route.query
  const tabVal = typeof q.tab === 'string' ? q.tab : ''
  const filterVal = typeof q.filter === 'string' ? q.filter : ''
  const who = typeof q.assignee === 'string' ? q.assignee : ''
  const uid = store.state.user?.id || ''

  if (tabVal === 'team') {
    activeScope.value = 'team'
  } else if (
    tabVal === 'personal' ||
    tabVal === 'mine' ||
    filterVal === 'mine' ||
    q.mine === '1' ||
    q.mine === 'true'
  ) {
    activeScope.value = 'mine'
  } else if (who && uid && who !== uid) {
    activeScope.value = 'team'
  } else {
    activeScope.value = 'mine'
  }

  teamMemberMode.value = 'all'
  quickOverdue.value = filterVal === 'overdue' || q.overdue === '1' || q.overdue === 'true'
  quickBlocked.value = filterVal === 'blocked' || q.blocked === '1' || q.blocked === 'true'
  includeArchived.value =
    filterVal === 'archived' || q.archived === '1' || q.include_done === '1' || q.status === 'done'

  const kw = typeof q.q === 'string' ? q.q : typeof q.keyword === 'string' ? q.keyword : ''
  const pid =
    typeof q.project_id === 'string' && q.project_id !== '' ? Number(q.project_id) : ''
  const st =
    q.status === 'open' || q.status === 'doing' || q.status === 'done'
      ? (q.status as TodoStatus)
      : ''
  const pri =
    q.priority === 'urgent' ||
    q.priority === 'high' ||
    q.priority === 'medium' ||
    q.priority === 'low'
      ? (q.priority as TodoPriority)
      : ''

  draftFilter.keyword = kw
  draftFilter.assignee = activeScope.value === 'team' ? who : ''
  draftFilter.project_id = pid !== '' && !Number.isNaN(pid) ? pid : ''
  draftFilter.status = st
  draftFilter.priority = pri

  appliedFilter.keyword = draftFilter.keyword
  appliedFilter.assignee = draftFilter.assignee
  appliedFilter.project_id = draftFilter.project_id
  appliedFilter.status = draftFilter.status
  appliedFilter.priority = draftFilter.priority

  selectedIds.value = new Set()
  resetPage()
}

function switchScope(nextScope: TodoScope) {
  if (activeScope.value === nextScope) return
  activeScope.value = nextScope
  selectedIds.value = new Set()
  teamMemberMode.value = 'all'

  if (nextScope === 'mine') {
    draftFilter.assignee = ''
    appliedFilter.assignee = ''
  }

  if (
    draftFilter.project_id !== '' &&
    !filterProjectOptions.value.some((p) => p.id === Number(draftFilter.project_id))
  ) {
    draftFilter.project_id = ''
    appliedFilter.project_id = ''
  }

  resetPage()

  const nextQuery: Record<string, string | undefined> = {}
  for (const [k, v] of Object.entries(route.query)) {
    if (typeof v === 'string') nextQuery[k] = v
  }
  nextQuery.tab = nextScope === 'team' ? 'team' : 'personal'
  if (nextScope === 'team' && nextQuery.filter === 'mine') {
    delete nextQuery.filter
  }
  if (nextScope === 'mine') {
    delete nextQuery.assignee
  }
  void replaceRouteQuery(nextQuery)
}

function setTeamMemberMode(mode: 'all' | 'others') {
  teamMemberMode.value = mode
  if (mode === 'others' && draftFilter.assignee && draftFilter.assignee === store.state.user?.id) {
    draftFilter.assignee = ''
    appliedFilter.assignee = ''
  }
  resetPage()
}

let loadSeq = 0

async function loadData(silent = false): Promise<boolean> {
  const seq = ++loadSeq
  if (!silent) loading.value = true
  try {
    const mode = silent ? 'fresh' : 'navigation'
    const [mineRes, teamRes, projRes, msRes] = await Promise.all([
      api.listTodos({ scope: 'mine' }, mode),
      api.listTodos({ scope: 'team' }, mode),
      api.listProjects(mode),
      api.listMilestones(undefined, mode).catch(() => [] as Milestone[])
    ])
    if (unmounted || seq !== loadSeq) return false

    mineTodos.value = Array.isArray(mineRes) ? mineRes : []
    teamTodos.value = Array.isArray(teamRes) ? teamRes : []
    projects.value = Array.isArray(projRes) ? projRes : []
    milestones.value = Array.isArray(msRes) ? msRes : []

    pruneSelectedIds()
    return true
  } catch (err) {
    if (!silent && !unmounted && seq === loadSeq) store.notifyError(err, '加载待办列表失败')
    return false
  } finally {
    if (!unmounted && seq === loadSeq) loading.value = false
  }
}

function applySearch() {
  appliedFilter.keyword = draftFilter.keyword.trim()
  appliedFilter.assignee = activeScope.value === 'team' ? draftFilter.assignee : ''
  appliedFilter.project_id = draftFilter.project_id
  appliedFilter.status = draftFilter.status
  appliedFilter.priority = draftFilter.priority
  if (
    activeScope.value === 'team' &&
    appliedFilter.assignee &&
    appliedFilter.assignee === store.state.user?.id
  ) {
    teamMemberMode.value = 'all'
  }
  if (appliedFilter.status === 'done') {
    includeArchived.value = true
  }
  resetPage()
}

function resetFilters() {
  draftFilter.keyword = ''
  draftFilter.assignee = ''
  draftFilter.project_id = ''
  draftFilter.status = ''
  draftFilter.priority = ''

  appliedFilter.keyword = ''
  appliedFilter.assignee = ''
  appliedFilter.project_id = ''
  appliedFilter.status = ''
  appliedFilter.priority = ''

  teamMemberMode.value = 'all'
  quickOverdue.value = false
  quickBlocked.value = false
  includeArchived.value = false
  resetPage()

  const tabParam = activeScope.value === 'team' ? 'team' : 'personal'
  if (Object.keys(route.query).some((k) => k !== 'tab') || route.query.tab !== tabParam) {
    void replaceRouteQuery({ tab: tabParam })
  }
}

const hasAnyFilter = computed(() => {
  return Boolean(
    appliedFilter.keyword ||
      (activeScope.value === 'team' && appliedFilter.assignee) ||
      (activeScope.value === 'team' && teamMemberMode.value === 'others') ||
      appliedFilter.project_id !== '' ||
      appliedFilter.status ||
      appliedFilter.priority ||
      quickOverdue.value ||
      quickBlocked.value ||
      includeArchived.value
  )
})

const exportExcelUrl = computed(() => {
  const query: TodoListQuery = {
    scope: activeScope.value,
    others_only: activeScope.value === 'team' && teamMemberMode.value === 'others' ? true : undefined,
    project_id: appliedFilter.project_id !== '' ? Number(appliedFilter.project_id) : undefined,
    status: appliedFilter.status || undefined,
    assignee: activeScope.value === 'team' ? appliedFilter.assignee || undefined : undefined,
    priority: appliedFilter.priority || undefined,
    q: appliedFilter.keyword.trim() || undefined,
    overdue: quickOverdue.value ? 1 : undefined,
    blocked: quickBlocked.value ? 1 : undefined,
    include_done: includeArchived.value || appliedFilter.status === 'done' ? 1 : undefined
  }
  return api.todosExportUrl(query)
})

const filteredTodos = computed(() => {
  const uid = store.state.user?.id || ''
  const kw = appliedFilter.keyword.trim().toLowerCase()
  const showDone = includeArchived.value || appliedFilter.status === 'done'

  const list = activeTodos.value.filter((t) => {
    if (!showDone && t.status === 'done') return false
    if (quickOverdue.value && (!t.overdue || t.status === 'done')) return false
    if (quickBlocked.value && (!t.block_reason || t.status === 'done')) return false

    if (activeScope.value === 'team') {
      if (teamMemberMode.value === 'others' && uid && t.assignee === uid) return false
      if (appliedFilter.assignee && t.assignee !== appliedFilter.assignee) return false
    }

    if (
      appliedFilter.project_id !== '' &&
      Number(t.project_id) !== Number(appliedFilter.project_id)
    ) {
      return false
    }
    if (appliedFilter.status && t.status !== appliedFilter.status) return false
    if (appliedFilter.priority && t.priority !== appliedFilter.priority) return false

    if (kw) {
      const msTitle = milestoneMap.value.get(t.milestone_id)?.title?.toLowerCase() || ''
      const projName = projectMap.value.get(t.project_id)?.name?.toLowerCase() || ''
      const hit =
        t.title.toLowerCase().includes(kw) ||
        (t.description && t.description.toLowerCase().includes(kw)) ||
        msTitle.includes(kw) ||
        projName.includes(kw)
      if (!hit) return false
    }
    return true
  })

  // Sort: priority (urgent -> high -> medium -> low) -> end_date asc -> id asc
  return list.slice().sort((a, b) => {
    const pw = priorityWeight(a.priority) - priorityWeight(b.priority)
    if (pw !== 0) return pw
    const ea = a.end_date || '9999-99-99'
    const eb = b.end_date || '9999-99-99'
    if (ea !== eb) return ea < eb ? -1 : 1
    return a.id - b.id
  })
})

const {
  page,
  pageSize,
  total: filteredTotal,
  items: pagedTodos,
  resetPage
} = useClientPagination(filteredTodos, 20)

watch([activeScope, teamMemberMode, quickOverdue, quickBlocked, includeArchived], () => {
  resetPage()
})

function pruneSelectedIds() {
  if (selectedIds.value.size === 0) return
  const visibleSelectable = new Set(
    filteredTodos.value.filter((t) => canSelectRow(t)).map((t) => t.id)
  )
  let changed = false
  const nextSel = new Set<number>()
  selectedIds.value.forEach((id) => {
    if (visibleSelectable.has(id)) nextSel.add(id)
    else changed = true
  })
  if (changed) selectedIds.value = nextSel
}

watch(filteredTodos, pruneSelectedIds)

// ---- Selection & Batch Operations ----
const pageSelectableTodos = computed(() => pagedTodos.value.filter((t) => canSelectRow(t)))

const isPageAllSelected = computed(() => {
  if (pageSelectableTodos.value.length === 0) return false
  return pageSelectableTodos.value.every((t) => selectedIds.value.has(t.id))
})

function toggleSelectAllPage(checked: boolean) {
  const next = new Set(selectedIds.value)
  for (const t of pageSelectableTodos.value) {
    if (checked) next.add(t.id)
    else next.delete(t.id)
  }
  selectedIds.value = next
}

function toggleSelectRow(todo: Todo, checked: boolean) {
  if (!canSelectRow(todo)) return
  const next = new Set(selectedIds.value)
  if (checked) next.add(todo.id)
  else next.delete(todo.id)
  selectedIds.value = next
}

function clearSelection() {
  selectedIds.value = new Set()
}

const selectedTodos = computed(() => {
  return filteredTodos.value.filter((t) => selectedIds.value.has(t.id) && canSelectRow(t))
})

const selectedBlockableTodos = computed(() => {
  return selectedTodos.value.filter((t) => canOperateTodo(t))
})

const selectedJiraTodos = computed(() => {
  return filterJiraSubmittableTodos(selectedTodos.value, canCreateJira)
})

const selectedJiraButtonLabel = computed(() => {
  return formatJiraActionLabel(selectedJiraTodos.value.length)
})

function openSingleJira(todo: Todo) {
  if (!canInlineCreateJira(todo)) return
  if (busyTodoIds.value.has(todo.id) || jiraModalOpen.value) return
  jiraModalTodos.value = [todo]
  jiraModalOpen.value = true
}

function handleSavedAndJira(saved: Todo) {
  void loadData(true)
  if (jiraModalOpen.value) return
  jiraModalTodos.value = [saved]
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
  store.emitLiveSync('todo')
  void loadData(true)
}

function onExcelImported() {
  void loadData(true)
}

function openBatchBlock() {
  if (selectedTodos.value.length === 0) {
    store.toast('请先勾选待办', 'info')
    return
  }
  const operable = selectedBlockableTodos.value
  if (operable.length === 0) {
    store.toast('所选待办中没有您有权限标记阻塞的条目', 'error')
    return
  }
  blockModal.todos = operable
  blockModal.reason = ''
  blockModal.error = ''
  blockModal.review = false
  blockModal.open = true
}

function openSingleBlock(todo: Todo) {
  if (!canOperateTodo(todo)) return
  blockModal.todos = [todo]
  blockModal.reason = todo.block_reason || ''
  blockModal.error = ''
  blockModal.review = false
  blockModal.open = true
}

async function confirmBlock() {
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
  blockModal.submitting = true
  blockModal.error = ''
  const succeededIds = new Set<number>()
  const failedTodos: Todo[] = []
  const touchedProjects = new Set<number>()
  let firstErr: unknown = null
  try {
    for (const t of blockModal.todos) {
      try {
        await api.updateTodo(t.id, {
          block_reason: reason,
          version: t.version
        })
        succeededIds.add(t.id)
        touchedProjects.add(t.project_id)
      } catch (err) {
        failedTodos.push(t)
        if (!firstErr) firstErr = err
      }
    }
    touchedProjects.forEach((pid) => store.emitLiveSync('todo', { projectId: pid }))
    if (unmounted) return
    succeededIds.forEach(id => selectedIds.value.delete(id))
    const refreshed = await loadData(true)
    if (unmounted) return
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

function markBusy(id: number, busy: boolean) {
  const next = new Set(busyTodoIds.value)
  if (busy) next.add(id)
  else next.delete(id)
  busyTodoIds.value = next
}

async function handleUnblock(todo: Todo) {
  if (!canOperateTodo(todo) || busyTodoIds.value.has(todo.id)) return
  markBusy(todo.id, true)
  try {
    await api.updateTodo(todo.id, {
      block_reason: '',
      version: todo.version
    })
    store.toast('已解除阻塞', 'success')
    store.emitLiveSync('todo', { projectId: todo.project_id })
    await loadData(true)
  } catch (err) {
    store.notifyError(err, '解除阻塞失败')
  } finally {
    markBusy(todo.id, false)
  }
}

async function handleComplete(todo: Todo) {
  if (!canCompleteTodo(todo) || busyTodoIds.value.has(todo.id)) return
  if (!(await confirmLinkedCompletion(todo, 'done', projectMap.value.get(todo.project_id)))) return
  markBusy(todo.id, true)
  try {
    const saved = await api.updateTodo(todo.id, {
      status: 'done',
      version: todo.version
    })
    store.toast('已完成并归档', 'success')
    store.emitLiveSync('todo', { projectId: todo.project_id })
    await loadData(true)
    if (saved.sync_state === 'queued') {
      scheduleTimer(() => loadData(true), 1500)
    }
  } catch (err) {
    store.notifyError(err, '完成待办失败')
  } finally {
    markBusy(todo.id, false)
  }
}

async function handleReopen(todo: Todo) {
  if (!canCompleteTodo(todo) || busyTodoIds.value.has(todo.id)) return
  markBusy(todo.id, true)
  try {
    await api.updateTodo(todo.id, {
      status: 'open',
      version: todo.version
    })
    store.toast('已取消完成', 'success')
    store.emitLiveSync('todo', { projectId: todo.project_id })
    await loadData(true)
    if (todo.jira_key && !todo.jira_gateway) {
      scheduleTimer(() => loadData(true), 1500)
    }
  } catch (err) {
    store.notifyError(err, '取消完成失败')
  } finally {
    markBusy(todo.id, false)
  }
}

async function handleRetryJira(todo: Todo) {
  if (!canRetryJira(todo) || busyTodoIds.value.has(todo.id)) return
  markBusy(todo.id, true)
  try {
    const res = await api.retryJira([todo.id])
    const item = res?.[0]
    if (item && item.state === 'failed' && item.error) {
      store.toast(item.error, 'error')
    } else {
      store.toast('已提交 Jira 重试', 'info')
    }
    store.emitLiveSync('todo', { projectId: todo.project_id })
    await loadData(true)
    scheduleTimer(() => loadData(true), 1500)
    scheduleTimer(() => loadData(true), 3000)
  } catch (err) {
    store.notifyError(err, '重试 Jira 失败')
  } finally {
    markBusy(todo.id, false)
  }
}

function openEditTodo(todo: Todo) {
  if (!canOperateTodo(todo)) return
  editDrawer.todo = todo
  editDrawer.open = true
}

const editingProject = computed(() => {
  if (!editDrawer.todo) return null
  return projectMap.value.get(editDrawer.todo.project_id) || null
})

const editingMilestones = computed(() => {
  if (!editDrawer.todo) return []
  return milestonesOfProject(editDrawer.todo.project_id)
})

// ---- Saved Filter Views ----
function openSaveViewModal() {
  saveViewModal.name = ''
  saveViewModal.error = ''
  saveViewModal.open = true
}

function confirmSaveView() {
  const name = saveViewModal.name.trim()
  if (!name) {
    saveViewModal.error = '请输入筛选视图名称'
    return
  }
  if (name.length > 12) {
    saveViewModal.error = '视图名称不能超过 12 个字'
    return
  }
  applySearch()
  const view: SavedFilterView = {
    id: `${Date.now()}`,
    name,
    scope: activeScope.value,
    teamMemberMode: activeScope.value === 'team' ? teamMemberMode.value : 'all',
    keyword: appliedFilter.keyword,
    assignee: appliedFilter.assignee,
    project_id: appliedFilter.project_id,
    status: appliedFilter.status,
    priority: appliedFilter.priority,
    quickOverdue: quickOverdue.value,
    quickBlocked: quickBlocked.value,
    includeArchived: includeArchived.value
  }
  savedViews.value = [...savedViews.value, view]
  persistSavedViews()
  saveViewModal.open = false
  store.toast(`筛选视图「${name}」已保存`, 'success')
}

function applySavedView(v: SavedFilterView) {
  const targetScope: TodoScope = v.scope ?? (v.quickMine ? 'mine' : 'team')
  if (activeScope.value !== targetScope) {
    activeScope.value = targetScope
    selectedIds.value = new Set()
    void replaceRouteQuery({ tab: targetScope === 'team' ? 'team' : 'personal' })
  }

  teamMemberMode.value = targetScope === 'team' ? v.teamMemberMode || 'all' : 'all'
  draftFilter.keyword = v.keyword
  draftFilter.assignee = targetScope === 'team' ? v.assignee : ''
  draftFilter.project_id = v.project_id
  draftFilter.status = v.status
  draftFilter.priority = v.priority

  appliedFilter.keyword = v.keyword
  appliedFilter.assignee = draftFilter.assignee
  appliedFilter.project_id = v.project_id
  appliedFilter.status = v.status
  appliedFilter.priority = v.priority

  quickOverdue.value = v.quickOverdue
  quickBlocked.value = v.quickBlocked
  includeArchived.value = v.includeArchived
  resetPage()
}

function removeSavedView(id: string) {
  savedViews.value = savedViews.value.filter((v) => v.id !== id)
  persistSavedViews()
}

watch(
  () => route.query,
  () => {
    if (internalRouteSync) return
    syncRouteQuery()
  }
)

let offSync: (() => void) | null = null

onMounted(() => {
  loadSavedViews()
  syncRouteQuery()
  loadData()
  offSync = store.onLiveSync((ev) => {
    if (ev.kind === 'todo' || ev.kind === 'project' || ev.kind === 'meeting') {
      void loadData(true)
    }
  })
})

onBeforeUnmount(() => {
  unmounted = true
  ++loadSeq
  clearPendingTimers()
  if (offSync) offSync()
})
</script>

<template>
  <div class="todo-page">
    <div class="page-hd">
      <h1 class="t-h1">待办列表</h1>
      <div class="flex gap-2 page-hd-actions">
        <button type="button" class="btn btn-file-import" @click="importModalOpen = true">批量导入待办</button>
        <a class="btn btn-file-template" :href="api.todosTemplateUrl()" download="待办导入模板.xlsx">下载待办模板</a>
        <a class="btn btn-file-export" :href="exportExcelUrl" download="待办清单.xlsx">导出待办</a>
        <button type="button" class="btn" @click="openSaveViewModal">保存当前筛选</button>
        <button
          v-if="selectedJiraTodos.length > 0"
          type="button"
          class="btn btn-primary"
          :disabled="jiraModalOpen"
          @click="openSelectedJira"
        >
          {{ selectedJiraButtonLabel }}
        </button>
      </div>
    </div>

    <!-- 个人待办 / 项目团队待办 双区汇总切换卡 -->
    <div class="scope-cards mb-4" role="tablist" aria-label="待办视角切换">
      <button
        type="button"
        role="tab"
        class="scope-card"
        :class="{ active: activeScope === 'mine' }"
        :aria-selected="activeScope === 'mine'"
        @click="switchScope('mine')"
      >
        <div class="scope-card-hd">
          <div class="scope-card-title-wrap">
            <span class="scope-card-title">个人待办</span>
            <span class="scope-card-sub">我负责跟进的全部待办</span>
          </div>
          <span v-if="activeScope === 'mine'" class="tag tag-processing">当前视角</span>
        </div>
        <div class="scope-metrics">
          <div class="scope-metric">
            <span class="scope-metric-val t-num metric-primary">{{ mineStats.open }}</span>
            <span class="scope-metric-lbl">未完成</span>
          </div>
          <div class="scope-metric">
            <span
              class="scope-metric-val t-num"
              :class="mineStats.overdue > 0 ? 'metric-error' : 't-2'"
            >
              {{ mineStats.overdue }}
            </span>
            <span class="scope-metric-lbl">逾期</span>
          </div>
          <div class="scope-metric">
            <span
              class="scope-metric-val t-num"
              :class="mineStats.blocked > 0 ? 'metric-warn' : 't-2'"
            >
              {{ mineStats.blocked }}
            </span>
            <span class="scope-metric-lbl">阻塞</span>
          </div>
          <div class="scope-metric">
            <span class="scope-metric-val t-num t-1">{{ mineStats.pendingJira }}</span>
            <span class="scope-metric-lbl">待转 Jira</span>
          </div>
          <div class="scope-metric">
            <span class="scope-metric-val t-num metric-success">{{ mineStats.done }}</span>
            <span class="scope-metric-lbl">已完成</span>
          </div>
        </div>
      </button>

      <button
        type="button"
        role="tab"
        class="scope-card"
        :class="{ active: activeScope === 'team' }"
        :aria-selected="activeScope === 'team'"
        @click="switchScope('team')"
      >
        <div class="scope-card-hd">
          <div class="scope-card-title-wrap">
            <span class="scope-card-title">项目团队待办</span>
            <span class="scope-card-sub">我汇报或跟进项目的所有待办</span>
          </div>
          <span v-if="activeScope === 'team'" class="tag tag-processing">当前视角</span>
        </div>
        <div class="scope-metrics">
          <div class="scope-metric">
            <span class="scope-metric-val t-num t-1">{{ teamStats.projectCount }}</span>
            <span class="scope-metric-lbl">关联项目</span>
          </div>
          <div class="scope-metric">
            <span class="scope-metric-val t-num metric-primary">{{ teamStats.open }}</span>
            <span class="scope-metric-lbl">团队未完成</span>
          </div>
          <div class="scope-metric">
            <span
              class="scope-metric-val t-num"
              :class="teamStats.overdue > 0 ? 'metric-error' : 't-2'"
            >
              {{ teamStats.overdue }}
            </span>
            <span class="scope-metric-lbl">逾期</span>
          </div>
          <div class="scope-metric">
            <span
              class="scope-metric-val t-num"
              :class="teamStats.blocked > 0 ? 'metric-warn' : 't-2'"
            >
              {{ teamStats.blocked }}
            </span>
            <span class="scope-metric-lbl">阻塞</span>
          </div>
          <div class="scope-metric">
            <span class="scope-metric-val t-num metric-success">{{ teamStats.operable }}</span>
            <span class="scope-metric-lbl">本人可操作</span>
          </div>
        </div>
      </button>
    </div>

    <!-- 快捷胶囊筛选 -->
    <div class="chip-group mb-3">
      <button
        type="button"
        class="chip"
        :class="{ active: quickOverdue }"
        @click="quickOverdue = !quickOverdue"
      >
        <span>逾期</span>
        <span class="cnt">{{ overdueCount }}</span>
      </button>

      <button
        type="button"
        class="chip"
        :class="{ active: quickBlocked }"
        @click="quickBlocked = !quickBlocked"
      >
        <span>阻塞</span>
        <span class="cnt">{{ blockedCount }}</span>
      </button>

      <button
        type="button"
        class="chip"
        :class="{ active: includeArchived }"
        @click="includeArchived = !includeArchived"
      >
        <span>含已完成</span>
        <span class="cnt">{{ archivedDoneCount }}</span>
      </button>

      <template v-if="savedViews.length > 0">
        <span class="t-xs t-3 saved-views-label">个人视图：</span>
        <span
          v-for="v in savedViews"
          :key="v.id"
          class="chip saved-view-chip"
          @click="applySavedView(v)"
        >
          <span>{{ v.name }}</span>
          <span
            class="t-xs t-3"
            title="删除该视图"
            @click.stop="removeSavedView(v.id)"
          >
            ✕
          </span>
        </span>
      </template>
    </div>

    <!-- 筛选栏 -->
    <form class="filter-bar" @submit.prevent="applySearch">
      <input
        v-model="draftFilter.keyword"
        type="text"
        class="input filter-kw"
        placeholder="搜索待办标题 / 里程碑 / 项目"
        @input="applySearch"
      />

      <div v-if="activeScope === 'team'" class="tabs-pill team-member-pill" role="group" aria-label="成员范围">
        <button
          type="button"
          class="tab team-pill-btn"
          :class="{ active: teamMemberMode === 'all' }"
          @click="setTeamMemberMode('all')"
        >
          全部成员
        </button>
        <button
          type="button"
          class="tab team-pill-btn"
          :class="{ active: teamMemberMode === 'others' }"
          @click="setTeamMemberMode('others')"
        >
          仅看他人
        </button>
      </div>

      <select
        v-if="activeScope === 'team'"
        v-model="draftFilter.assignee"
        class="select filter-assignee"
        @change="applySearch"
      >
        <option value="">全部跟进人</option>
        <option v-for="p in store.selectableBusinessPeople.value" :key="p.id" :value="p.id">
          {{ p.name }}
        </option>
      </select>

      <select v-model="draftFilter.project_id" class="select filter-project" @change="applySearch">
        <option value="">{{ activeScope === 'team' ? '全部相关项目' : '全部项目' }}</option>
        <option v-for="p in filterProjectOptions" :key="p.id" :value="p.id">
          {{ p.name }}
        </option>
      </select>

      <select v-model="draftFilter.status" class="select filter-status" @change="applySearch">
        <option value="">全部状态</option>
        <option value="open">未开始</option>
        <option value="doing">进行中</option>
        <option value="done">已完成</option>
      </select>

      <select v-model="draftFilter.priority" class="select filter-priority" @change="applySearch">
        <option value="">全部优先级</option>
        <option value="urgent">紧急</option>
        <option value="high">高</option>
        <option value="medium">中</option>
        <option value="low">低</option>
      </select>

      <button type="submit" class="btn btn-primary">查询</button>
      <button type="button" class="btn" @click="resetFilters">重置</button>
    </form>

    <!-- 待办总表 -->
    <div class="panel todo-panel">
      <div v-if="loading" class="todo-skeleton">
        <div class="skeleton" style="width: 40%" />
        <div class="skeleton" style="width: 90%" />
        <div class="skeleton" style="width: 80%" />
        <div class="skeleton" style="width: 65%" />
      </div>

      <div v-else-if="filteredTodos.length === 0" class="empty">
        <div class="ico">☑</div>
        <p v-if="activeScope === 'mine' && !hasAnyFilter">
          您名下暂无未完成待办
        </p>
        <p v-else-if="activeScope === 'team' && !hasAnyFilter">
          您参与的项目中暂无未完成待办
        </p>
        <p v-else>没有符合条件的待办</p>
        <button v-if="hasAnyFilter" type="button" class="btn btn-sm" @click="resetFilters">
          清除筛选
        </button>
      </div>

      <div v-else class="table-wrap">
        <table class="table todo-table">
          <thead>
            <tr>
              <th class="col-check">
                <input
                  type="checkbox"
                  :checked="isPageAllSelected"
                  :disabled="pageSelectableTodos.length === 0"
                  title="全选本页可批量操作的待办"
                  @change="toggleSelectAllPage(($event.target as HTMLInputElement).checked)"
                />
              </th>
              <th class="col-todo">待办</th>
              <th class="col-project col-compact-hide">所属项目</th>
              <th v-if="activeScope === 'team'" class="col-assignee col-compact-hide">跟进人</th>
              <th class="col-priority col-compact-hide">优先级</th>
              <th class="col-date col-compact-hide">截止日期</th>
              <th class="col-status col-compact-hide">状态</th>
              <th class="col-jira">Jira 同步</th>
              <th class="col-op">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="t in pagedTodos"
              :key="t.id"
              :class="{
                selected: selectedIds.has(t.id),
                'done-row': t.status === 'done'
              }"
            >
              <td class="col-check">
                <input
                  type="checkbox"
                  :checked="selectedIds.has(t.id)"
                  :disabled="!canSelectRow(t)"
                  :title="
                    t.status === 'done'
                      ? '已完成待办不可勾选'
                      : !canSelectRow(t)
                        ? '当前待办为只读，无批量操作权限'
                        : '勾选用于批量操作'
                  "
                  @change="toggleSelectRow(t, ($event.target as HTMLInputElement).checked)"
                />
              </td>

              <td class="col-todo">
                <RouterLink
                  :to="projectDetailLocationForTodo(t)"
                  class="todo-title-link"
                  :class="{ 'is-done': t.status === 'done' }"
                >
                  {{ t.title }}
                </RouterLink>
                <div class="todo-sub">
                  <span>{{ milestoneMap.get(t.milestone_id)?.title || `里程碑 #${t.milestone_id}` }}</span>
                  <span v-if="t.block_reason" class="todo-block-note">
                    阻塞：{{ t.block_reason }}
                  </span>
                </div>
                <div class="todo-compact-meta">
                  <RouterLink
                    :to="projectDetailLocationForTodo(t)"
                    class="compact-project-link"
                  >
                    {{ projectMap.get(t.project_id)?.name || `项目 #${t.project_id}` }}
                  </RouterLink>
                  <template v-if="activeScope === 'team'">
                    <span class="compact-sep">·</span>
                    <span>{{ store.personName(t.assignee) }}</span>
                  </template>
                  <span class="tag" :class="priorityTagClass(t.priority)">
                    {{ priorityLabel(t.priority) }}
                  </span>
                  <span
                    class="t-num"
                    :class="{ 'overdue-date': t.overdue && t.status !== 'done' }"
                  >
                    {{ shortDate(t.end_date) }}
                  </span>
                  <span class="tag" :class="todoStatusMeta(t).cls">
                    {{ todoStatusMeta(t).label }}
                  </span>
                </div>
              </td>

              <td class="col-project col-compact-hide">
                <RouterLink
                  :to="projectDetailLocationForTodo(t)"
                  class="link project-cell-link"
                >
                  {{ projectMap.get(t.project_id)?.name || `项目 #${t.project_id}` }}
                </RouterLink>
              </td>

              <td v-if="activeScope === 'team'" class="col-assignee col-compact-hide">
                {{ store.personName(t.assignee) }}
              </td>

              <td class="col-priority col-compact-hide">
                <span class="tag" :class="priorityTagClass(t.priority)">
                  {{ priorityLabel(t.priority) }}
                </span>
              </td>

              <td
                class="col-date col-compact-hide t-num t-sm"
                :class="{ 'overdue-date': t.overdue && t.status !== 'done' }"
              >
                {{ shortDate(t.end_date) }}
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
                    v-if="(t.sync_state === 'failed' || t.sync_state === 'uncertain') && t.sync_error"
                    class="t-xs mt-1 jira-sync-error"
                    :class="t.sync_state === 'failed' ? 't-error' : 't-2'"
                  >
                    {{ t.sync_error }}
                  </div>
                </template>
              </td>

              <td class="col-op">
                <div class="op-actions">
                  <template v-if="hasAnyRowWriteAction(t)">
                    <template v-if="t.status !== 'done'">
                      <span
                        v-if="canCompleteTodo(t)"
                        class="link"
                        @click="handleComplete(t)"
                      >
                        完成
                      </span>

                      <template v-if="canOperateTodo(t)">
                        <span v-if="t.block_reason" class="link" @click="handleUnblock(t)">
                          解除阻塞
                        </span>
                        <span v-else class="link" @click="openSingleBlock(t)">标阻塞</span>

                        <span class="link" @click="openEditTodo(t)">编辑</span>
                      </template>
                    </template>

                    <template v-else>
                      <span
                        v-if="canCompleteTodo(t)"
                        class="link"
                        @click="handleReopen(t)"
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
                    </template>
                  </template>
                  <span v-else class="readonly-hint">只读</span>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 分页 -->
    <CompactPagination
      v-if="filteredTodos.length > 0"
      v-model:page="page"
      v-model:page-size="pageSize"
      :total="filteredTotal"
      :page-sizes="[20, 50]"
      :hide-single-page="false"
      unit="条"
      class="todo-pagination"
    />

    <!-- 底部批量操作条 -->
    <div v-if="selectedTodos.length > 0" class="batch-bar">
      <span class="t-sm t-2">
        已选 <b class="t-primary t-num">{{ selectedTodos.length }}</b> 条待办
      </span>
      <button type="button" class="btn btn-sm" @click="clearSelection">取消选择</button>
      <button
        v-if="selectedBlockableTodos.length > 0"
        type="button"
        class="btn btn-sm"
        @click="openBatchBlock"
      >
        {{
          selectedBlockableTodos.length < selectedTodos.length
            ? `批量标阻塞（${selectedBlockableTodos.length}）`
            : '批量标阻塞'
        }}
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
      <span v-else class="t-xs t-3 batch-jira-hint">所选待办均已关联 Jira 或无建单权限</span>
    </div>

    <!-- 编辑待办抽屉 -->
    <TodoFormDrawer
      :open="editDrawer.open"
      :todo="editDrawer.todo"
      :project="editingProject"
      :milestones="editingMilestones"
      @close="editDrawer.open = false"
      @saved="loadData(true)"
      @saved-and-jira="handleSavedAndJira"
    />

    <!-- 标记阻塞弹窗（单条或批量） -->
    <AppModal
      :open="blockModal.open"
      :title="blockModal.todos.length > 1 ? `批量标记阻塞 (${blockModal.todos.length} 条)` : '标记阻塞'"
      width="520px"
      :dismissible="!blockModal.submitting"
      @close="!blockModal.submitting && (blockModal.open = false)"
    >
      <div class="form-item modal-form-last">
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
          placeholder="如：依赖上游接口尚未就绪 / 等待硬件排期"
          @input="blockModal.error = ''"
        />
        <div class="flex justify-between items-center">
          <div class="form-error" :class="{ show: Boolean(blockModal.error) }">
            {{ blockModal.error }}
          </div>
          <div class="form-tip tip-count">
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
          @click="confirmBlock"
        >
          {{ blockModal.submitting ? '保存中…' : '确认标记阻塞' }}
        </button>
      </template>
    </AppModal>

    <!-- 保存筛选视图弹窗 -->
    <AppModal
      :open="saveViewModal.open"
      title="保存筛选视图"
      width="480px"
      @close="saveViewModal.open = false"
    >
      <div class="form-item modal-form-last">
        <label class="form-label">视图名称<span class="req">*</span></label>
        <input
          v-model="saveViewModal.name"
          type="text"
          class="input"
          :class="{ 'input-error': saveViewModal.error }"
          maxlength="12"
          placeholder="如：我名下逾期"
          @input="saveViewModal.error = ''"
          @keydown.enter.prevent="confirmSaveView"
        />
        <div class="form-tip">仅保存在当前浏览器，不共享给他人</div>
        <div class="form-error" :class="{ show: Boolean(saveViewModal.error) }">
          {{ saveViewModal.error }}
        </div>
      </div>
      <template #footer>
        <button type="button" class="btn" @click="saveViewModal.open = false">取消</button>
        <button type="button" class="btn btn-primary" @click="confirmSaveView">保存</button>
      </template>
    </AppModal>

    <!-- 导入待办 Excel 弹窗 -->
    <TodoExcelImportModal
      :open="importModalOpen"
      @close="importModalOpen = false"
      @imported="onExcelImported"
    />

    <!-- 转 Jira 弹窗（单条或批量） -->
    <JiraSyncModal
      :open="jiraModalOpen"
      :todos="jiraModalTodos"
      @close="closeJiraModal"
      @updated="onJiraUpdated"
    />
  </div>
</template>

<style scoped>
.todo-page {
  padding-bottom: calc(var(--ctl-lg) + var(--sp-8));
}
.page-hd {
  flex-wrap: wrap;
  gap: var(--sp-2);
}
.page-hd-actions {
  flex-wrap: wrap;
}
.scope-cards {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-4);
}
.scope-card {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-4) var(--sp-5);
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-1);
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s, background 0.15s;
}
.scope-card:hover {
  border-color: var(--primary-border);
  box-shadow: var(--shadow-2);
}
.scope-card.active {
  border-color: var(--primary);
  box-shadow: 0 0 0 1px var(--primary), var(--shadow-1);
  background: linear-gradient(180deg, var(--primary-bg) 0%, var(--bg-card) 38%);
}
.scope-card-hd {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-2);
}
.scope-card-title-wrap {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  min-width: 0;
}
.scope-card-title {
  font-size: var(--fs-h3);
  font-weight: 600;
  color: var(--text-1);
}
.scope-card-sub {
  font-size: var(--fs-xs);
  color: var(--text-3);
}
.scope-metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(4.6em, 1fr));
  gap: var(--sp-2);
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}
.scope-metric {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  min-width: 0;
}
.scope-metric-val {
  font-size: var(--fs-h2);
  font-weight: 600;
  line-height: var(--lh-tight);
}
.scope-metric-lbl {
  font-size: var(--fs-xs);
  color: var(--text-3);
  white-space: nowrap;
}
.metric-primary {
  color: var(--primary);
}
.metric-success {
  color: var(--success-text);
}
.metric-warn {
  color: var(--warning-text);
}
.metric-error {
  color: var(--error-text);
}
.saved-views-label {
  margin-left: var(--sp-2);
}
.saved-view-chip {
  padding-right: var(--sp-2);
}
.team-member-pill {
  flex-shrink: 0;
  min-height: var(--ctl-md);
  align-items: center;
}
.team-pill-btn {
  border: none;
  background: transparent;
}
.team-pill-btn:hover:not(.active) {
  color: var(--primary);
}
.team-pill-btn.active {
  background: var(--bg-card);
  color: var(--text-1);
  font-weight: 500;
  box-shadow: var(--shadow-1);
}
.filter-kw {
  width: clamp(190px, 13.5em, 280px);
}
.filter-assignee {
  width: clamp(148px, 10em, 220px);
}
.filter-project {
  width: clamp(180px, 12.5em, 280px);
}
.filter-status {
  width: clamp(136px, 9.2em, 200px);
}
.filter-priority {
  width: clamp(144px, 9.8em, 210px);
}
.todo-panel {
  padding: 0;
  overflow: hidden;
  box-shadow: var(--shadow-1);
}
.todo-skeleton {
  padding: var(--sp-6);
}
.todo-table td {
  font-size: var(--fs-sm);
  vertical-align: middle;
}
.todo-table .col-check {
  width: clamp(38px, 2.6em, 52px);
}
.todo-table .col-todo {
  min-width: 0;
  word-break: break-word;
  overflow-wrap: anywhere;
}
.todo-table .col-project {
  width: clamp(165px, 11.5em, 250px);
}
.todo-table .col-assignee {
  width: clamp(96px, 6.8em, 148px);
}
.todo-table .col-priority {
  width: clamp(76px, 5.2em, 112px);
}
.todo-table .col-date {
  width: clamp(112px, 7.8em, 162px);
}
.todo-table .col-status {
  width: clamp(88px, 6em, 130px);
}
.todo-table .col-jira {
  width: clamp(180px, 12.5em, 260px);
}
.todo-table .col-op {
  width: clamp(168px, 12em, 250px);
}
.todo-title-link {
  color: var(--text-1);
  font-weight: 500;
  font-size: var(--fs-body);
  overflow-wrap: anywhere;
}
.todo-title-link:hover {
  color: var(--primary);
  text-decoration: underline;
}
.todo-title-link.is-done {
  text-decoration: line-through;
  color: var(--text-3);
  font-weight: 400;
}
.todo-sub {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: var(--sp-1);
  overflow-wrap: anywhere;
}
.todo-block-note {
  color: var(--warning-text);
  margin-left: var(--sp-2);
}
.overdue-date {
  color: var(--error-text);
  font-weight: 600;
}
.project-cell-link {
  margin-right: 0;
}
.todo-compact-meta {
  display: none;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1) var(--sp-2);
  margin-top: var(--sp-1);
  font-size: var(--fs-xs);
  color: var(--text-2);
}
.compact-project-link {
  color: var(--primary);
}
.compact-project-link:hover {
  text-decoration: underline;
}
.compact-sep {
  color: var(--text-4);
}
.inline-jira-btn:not([disabled]) {
  color: var(--primary);
  border-color: var(--primary-border);
  background: var(--bg-card);
}
.inline-jira-btn:hover:not([disabled]) {
  border-color: var(--primary);
  background: var(--primary-bg);
  color: var(--primary);
}
.jira-cell-row {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
}
.inline-jira-retry {
  min-height: var(--ctl-xs);
  height: auto;
  padding: 0.15em var(--sp-2);
}
.jira-sync-error {
  line-height: var(--lh-tight);
  word-break: break-word;
  overflow-wrap: anywhere;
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
.readonly-hint {
  font-size: var(--fs-xs);
  color: var(--text-4);
  user-select: none;
}
.done-row td {
  color: var(--text-3);
}
.todo-pagination {
  margin-top: var(--sp-3);
}
.modal-form-last {
  margin-bottom: 0;
}
.tip-count {
  margin-left: auto;
}
.batch-bar {
  position: fixed;
  left: var(--sidebar-w);
  right: 0;
  bottom: 0;
  min-height: calc(var(--ctl-lg) + var(--sp-3));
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
.batch-jira-hint {
  white-space: nowrap;
}

@container (max-width: 920px) {
  .todo-table th,
  .todo-table td {
    padding: var(--sp-2);
  }
  .todo-table .col-compact-hide {
    display: none;
  }
  .todo-table .todo-compact-meta {
    display: flex;
  }
  .todo-table .col-check {
    width: clamp(32px, 2.4em, 44px);
    padding-inline: var(--sp-2) var(--sp-1);
  }
  .todo-table .col-jira {
    width: clamp(108px, 7.8em, 152px);
  }
  .todo-table .col-op {
    width: clamp(112px, 8em, 160px);
    white-space: normal;
  }
  .todo-table .op-actions {
    flex-wrap: wrap;
    gap: var(--sp-1) var(--sp-2);
  }
}

@media (max-width: 900px) {
  .scope-cards {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 1024px) {
  .batch-bar {
    padding: var(--sp-2) var(--sp-4);
    gap: var(--sp-2);
  }
  .batch-jira-hint {
    white-space: normal;
  }
}
</style>
