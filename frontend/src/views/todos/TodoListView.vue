<script setup lang="ts">
import { confirmLinkedCompletion } from '@/stores/jiraCompletion'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import AiSummaryTrigger from '@/components/AiSummaryTrigger.vue'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import JiraStatus from '@/components/JiraStatus.vue'
import JiraVerificationAction from '@/components/JiraVerificationAction.vue'
import JiraSyncModal from '@/components/JiraSyncModal.vue'
import UnifiedDateFilterBar from '@/components/UnifiedDateFilterBar.vue'
import { useClientPagination } from '@/composables/useClientPagination'
import { useJiraStatusRefresh } from '@/composables/useJiraStatusRefresh'
import TodoFormDrawer from '@/views/projects/TodoFormDrawer.vue'
import TodoExcelImportModal from '@/views/todos/TodoExcelImportModal.vue'
import { api, ApiError } from '@/api/client'
import type {
  DateFilterBy,
  DateFilterPreset,
  JiraTodo,
  Milestone,
  Project,
  Todo,
  TodoPriority,
  TodoStatus,
  WorkItem,
  WorkItemKind,
  WorkItemListQuery
} from '@/api/types'
import { buildProjectDetailLocation, parsePositiveIntQuery } from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import {
  beijingTodayIso,
  defaultDateFilterState,
  isCompletedDateFilterActive,
  isDateFilterActive,
  normalizeIsoDay,
  parseDateFilterFromQuery,
  serializeDateFilterToQuery,
  toWorkItemDateQuery,
  type UnifiedDateFilterState
} from '@/utils/dateRangeFilter'
import {
  formatDateTime,
  priorityLabel,
  priorityTagClass,
  priorityWeight,
  shortDate,
  jiraFields,
  jiraReadFailed,
  todoStatusMeta
} from '@/utils/format'
import {
  canInlineCreateJiraTodo,
  canRetryJiraTodo,
  needsVerification,
  filterJiraSubmittableTodos,
  formatJiraActionLabel,
  normalizeEventSystemText
} from '@/utils/jiraActions'

type ViewScope = 'mine' | 'team' | 'all'
type KindTab = 'all' | WorkItemKind
type QuickFilterKey =
  | 'all'
  | 'pending'
  | 'today'
  | 'due_soon'
  | 'overdue'
  | 'blocked'
  | 'jira_error'
  | 'done'

interface EnrichedWorkItem extends WorkItem {
  milestone_title?: string
  done?: boolean
}

interface RemediationModalContext {
  projectId: number
  eventId: number
  taskId: number
  version: number
  canRetry: boolean
  eventSystem?: string
}

interface SavedFilterView {
  id: string
  name: string
  scope?: ViewScope
  teamMemberMode?: 'all' | 'others'
  kind?: KindTab
  quickFilter?: QuickFilterKey
  archivedOnly?: boolean
  keyword: string
  assignee: string
  project_id: string | number
  status: '' | TodoStatus
  priority: '' | TodoPriority
  dateBy?: DateFilterBy
  datePreset?: DateFilterPreset
  customFrom?: string
  customTo?: string
  // Legacy fields kept for backward-compatible localStorage hydration
  quickMine?: boolean
  quickOverdue?: boolean
  quickBlocked?: boolean
  includeArchived?: boolean
}

const KIND_META: Record<WorkItemKind, { label: string; cls: string }> = {
  todo: { label: '普通待办', cls: 'tag-default' },
  short_remediation: { label: '短期整改', cls: 'tag-warning' },
  long_remediation: { label: '长期整改', cls: 'tag-processing' }
}

const store = useAppStore()
const route = useRoute()
const router = useRouter()

const loading = ref(true)
const refreshing = ref(false)
const initialLoadError = ref('')
const refreshError = ref('')
const loadedUserId = ref<string | null>(null)
const loadedArchived = ref<boolean | null>(null)
const loadedDateSig = ref<string | null>(null)
const hasLoadedAllScope = ref(false)
const activeScope = ref<ViewScope>('mine')
const activeKind = ref<KindTab>('all')
const quickFilter = ref<QuickFilterKey>('pending')
const archivedOnly = ref(false)
const teamMemberMode = ref<'all' | 'others'>('all')
const dateFilter = ref<UnifiedDateFilterState>(defaultDateFilterState())

const UNFINISHED_ONLY_QUICK_FILTERS = new Set<QuickFilterKey>([
  'pending',
  'today',
  'due_soon',
  'overdue',
  'blocked'
])

function dateQuerySignature(
  q: Pick<WorkItemListQuery, 'date_by' | 'date_from' | 'date_to'>
): string {
  return `${q.date_by || ''}|${q.date_from || ''}|${q.date_to || ''}`
}

const mineItems = ref<EnrichedWorkItem[]>([])
const teamItems = ref<EnrichedWorkItem[]>([])
const allScopeItems = ref<EnrichedWorkItem[]>([])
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

function addDaysYmd(baseYmd: string, days: number): string {
  const parts = baseYmd.split('-').map((n) => Number(n))
  const dt = new Date(parts[0] || 2026, (parts[1] || 1) - 1, (parts[2] || 1) + days)
  const y = dt.getFullYear()
  const m = String(dt.getMonth() + 1).padStart(2, '0')
  const d = String(dt.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

function resolveKind(raw: Partial<EnrichedWorkItem>): WorkItemKind {
  if (
    raw.item_kind === 'todo' ||
    raw.item_kind === 'short_remediation' ||
    raw.item_kind === 'long_remediation'
  ) {
    return raw.item_kind
  }
  if (raw.plan === 'short') return 'short_remediation'
  if (raw.plan === 'long') return 'long_remediation'
  return 'todo'
}

function effectiveDueDate(item: Pick<WorkItem, 'end_date' | 'due_date'>): string | null {
  const raw = item.end_date || item.due_date || null
  return raw ? raw.slice(0, 10) : null
}

function normalizeWorkItem(
  raw: Partial<EnrichedWorkItem> & Pick<Todo, 'id' | 'project_id' | 'title'>
): EnrichedWorkItem {
  const kind = resolveKind(raw)
  const rawDue = raw.end_date || raw.due_date || null
  const dueYmd = rawDue ? rawDue.slice(0, 10) : null
  const status: TodoStatus =
    raw.status === 'done' || raw.status === 'doing' || raw.status === 'open'
      ? raw.status
      : raw.done
        ? 'done'
        : 'open'
  const today = beijingTodayIso()
  const overdue =
    typeof raw.overdue === 'boolean'
      ? raw.overdue && status !== 'done'
      : Boolean(status !== 'done' && dueYmd && dueYmd < today)
  const rawProjIds = Array.isArray(raw.project_ids)
    ? Array.from(new Set(raw.project_ids.map((n) => Number(n)).filter((n) => n > 0)))
    : []
  const rawProjNames = Array.isArray(raw.project_names)
    ? raw.project_names.map((s) => (typeof s === 'string' ? s.trim() : '')).filter(Boolean)
    : undefined
  const projectId = Number(raw.project_id)

  return {
    id: Number(raw.id),
    milestone_id: typeof raw.milestone_id === 'number' ? raw.milestone_id : 0,
    project_id: projectId,
    title: raw.title || '',
    description: raw.description || '',
    progress: raw.progress || '',
    outcome: raw.outcome || '',
    impact: raw.impact || '',
    next_steps: raw.next_steps || '',
    assignee: raw.assignee || '',
    assignee_name: raw.assignee_name,
    start_date: raw.start_date ?? null,
    end_date: dueYmd,
    due_date: raw.due_date ? raw.due_date.slice(0, 10) : dueYmd,
    created_at: raw.created_at ?? null,
    completed_at: raw.completed_at ?? null,
    status,
    priority: raw.priority || 'medium',
    block_reason: raw.block_reason || '',
    overdue,
    version: typeof raw.version === 'number' ? raw.version : 1,
    ...jiraFields(raw),
    item_kind: kind,
    project_name: raw.project_name,
    project_names: rawProjNames,
    project_ids: rawProjIds.length > 0 ? rawProjIds : projectId > 0 ? [projectId] : [],
    event_id: raw.event_id ?? null,
    event_title: raw.event_title,
    system: kind === 'todo' ? undefined : normalizeEventSystemText(raw.system) || undefined,
    plan:
      raw.plan ??
      (kind === 'short_remediation' ? 'short' : kind === 'long_remediation' ? 'long' : undefined),
    can_toggle: raw.can_toggle,
    can_edit: raw.can_edit,
    can_create_jira: raw.can_create_jira,
    milestone_title: raw.milestone_title,
    done: status === 'done'
  }
}

function itemKey(item: Pick<EnrichedWorkItem, 'item_kind' | 'id'>): string {
  return `${item.item_kind}:${item.id}`
}

function isOrdinaryTodo(item: Pick<EnrichedWorkItem, 'item_kind'>): boolean {
  return item.item_kind === 'todo'
}

const TODO_EXTENDED_FIELDS: ReadonlyArray<{
  key: 'progress' | 'outcome' | 'impact' | 'next_steps'
  label: string
  shortLabel: string
}> = [
  { key: 'progress', label: '当前进展', shortLabel: '进展' },
  { key: 'outcome', label: '交付成果', shortLabel: '成果' },
  { key: 'impact', label: '影响评估', shortLabel: '影响' },
  { key: 'next_steps', label: '后续推进', shortLabel: '后续' }
]

const expandedExtTodoIds = ref<Set<number>>(new Set())

function getFilledExtendedFields(
  item: Pick<Todo, 'progress' | 'outcome' | 'impact' | 'next_steps'>
) {
  return TODO_EXTENDED_FIELDS.map((f) => ({
    key: f.key,
    label: f.label,
    shortLabel: f.shortLabel,
    value: (item[f.key] || '').trim()
  })).filter((f) => Boolean(f.value))
}

function isTodoExtExpanded(todoId: number): boolean {
  return expandedExtTodoIds.value.has(todoId)
}

function toggleTodoExt(todoId: number) {
  const next = new Set(expandedExtTodoIds.value)
  if (next.has(todoId)) next.delete(todoId)
  else next.add(todoId)
  expandedExtTodoIds.value = next
}

function isItemOverdue(item: EnrichedWorkItem, today = beijingTodayIso()): boolean {
  if (item.status === 'done') return false
  if (item.overdue) return true
  const due = effectiveDueDate(item)
  return Boolean(due && due < today)
}

function isItemDueToday(item: EnrichedWorkItem, today = beijingTodayIso()): boolean {
  if (item.status === 'done') return false
  return effectiveDueDate(item) === today
}

function isItemDueSoon(
  item: EnrichedWorkItem,
  today = beijingTodayIso(),
  endWindow = addDaysYmd(today, 3)
): boolean {
  if (item.status === 'done') return false
  const due = effectiveDueDate(item)
  return Boolean(due && due >= today && due <= endWindow)
}

function isItemBlocked(item: EnrichedWorkItem): boolean {
  return item.status !== 'done' && Boolean(item.block_reason && item.block_reason.trim())
}

function isItemJiraError(item: EnrichedWorkItem): boolean {
  return item.sync_state === 'failed' || item.sync_state === 'uncertain' || jiraReadFailed(item)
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

function reconcileCompletedDateConflict() {
  if (!isCompletedDateFilterActive(dateFilter.value)) return
  if (UNFINISHED_ONLY_QUICK_FILTERS.has(quickFilter.value)) {
    quickFilter.value = 'all'
  }
  if (draftFilter.status === 'open' || draftFilter.status === 'doing') {
    draftFilter.status = ''
  }
  if (appliedFilter.status === 'open' || appliedFilter.status === 'doing') {
    appliedFilter.status = ''
  }
}

// selectedIds stores ordinary Todo IDs only (batch operations apply strictly to item_kind === 'todo')
const selectedIds = ref<Set<number>>(new Set())
const busyItemKeys = ref<Set<string>>(new Set())

const jiraModalOpen = ref(false)
const singleJiraTodo = ref<JiraTodo | null>(null)
const jiraModalRemediation = ref<RemediationModalContext | undefined>(undefined)
const importModalOpen = ref(false)

const editDrawer = reactive({
  open: false,
  todo: null as Todo | null
})

const historyModal = reactive({
  open: false,
  item: null as EnrichedWorkItem | null
})

const blockModal = reactive({
  open: false,
  todos: [] as EnrichedWorkItem[],
  review: false,
  reason: '',
  error: '',
  submitting: false
})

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
  savedViews.value = []
  if (typeof window === 'undefined' || !store.state.user || store.state.user.role === 'pending') return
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

function isItemBusy(item: Pick<EnrichedWorkItem, 'item_kind' | 'id'>): boolean {
  return busyItemKeys.value.has(itemKey(item))
}

function markItemBusy(item: Pick<EnrichedWorkItem, 'item_kind' | 'id'>, busy: boolean) {
  const key = itemKey(item)
  const next = new Set(busyItemKeys.value)
  if (busy) next.add(key)
  else next.delete(key)
  busyItemKeys.value = next
}

// ---- Permissions per WorkItem kind ----
function isProjectInEventsGroup(projectId: number): boolean {
  const p = projectMap.value.get(projectId)
  if (!p) return false
  if (p.group_kind !== undefined) return p.group_kind === 'events'
  if (p.group_id !== null && p.group_id !== undefined) {
    return store.state.groups.find((g) => g.id === p.group_id)?.kind === 'events'
  }
  return false
}

function isLockedEventsGroupDoneTodo(item: EnrichedWorkItem): boolean {
  return isOrdinaryTodo(item) && item.status === 'done' && isProjectInEventsGroup(item.project_id)
}

function canOperateOrdinaryTodo(item: EnrichedWorkItem): boolean {
  if (!isOrdinaryTodo(item) || isLockedEventsGroupDoneTodo(item)) return false
  if (typeof item.can_edit === 'boolean') return item.can_edit
  return store.canEditTodoInProject(item, projectMap.value.get(item.project_id))
}

function canCompleteOrdinaryTodo(item: EnrichedWorkItem): boolean {
  if (!isOrdinaryTodo(item)) return false
  if (typeof item.can_toggle === 'boolean') return item.can_toggle
  return store.canCompleteTodoInProject(item, projectMap.value.get(item.project_id))
}

function canReopenOrdinaryTodo(item: EnrichedWorkItem): boolean {
  if (!isOrdinaryTodo(item) || item.status !== 'done') return false
  if (isLockedEventsGroupDoneTodo(item)) return false
  return canCompleteOrdinaryTodo(item)
}

function canToggleRemediation(item: EnrichedWorkItem): boolean {
  if (isOrdinaryTodo(item) || !item.event_id) return false
  return Boolean(item.can_toggle)
}

function canCompleteAnyItem(item: EnrichedWorkItem): boolean {
  return isOrdinaryTodo(item) ? canCompleteOrdinaryTodo(item) : canToggleRemediation(item)
}

function canEditAnyItem(item: EnrichedWorkItem): boolean {
  return isOrdinaryTodo(item) ? canOperateOrdinaryTodo(item) : Boolean(item.can_edit)
}

function canManageOrdinaryJira(item: EnrichedWorkItem): boolean {
  if (!isOrdinaryTodo(item)) return false
  return (
    store.canManageTodoJira(item, projectMap.value.get(item.project_id)) ||
    Boolean(item.can_create_jira)
  )
}

function canCreateItemJira(item: EnrichedWorkItem): boolean {
  if (isOrdinaryTodo(item)) {
    const allowed =
      typeof item.can_create_jira === 'boolean'
        ? item.can_create_jira
        : store.canManageTodoJira(item, projectMap.value.get(item.project_id))
    return allowed
  }
  return Boolean(item.event_id && item.can_create_jira)
}

function canInlineCreateItemJira(item: EnrichedWorkItem): boolean {
  return canInlineCreateJiraTodo(item, canCreateItemJira(item))
}

function canRetryItemJira(item: EnrichedWorkItem): boolean {
  if (isOrdinaryTodo(item)) {
    return canRetryJiraTodo(item, canManageOrdinaryJira(item))
  }
  return Boolean(item.event_id && canRetryJiraTodo(item, Boolean(item.can_create_jira)))
}

function canSelectRow(item: EnrichedWorkItem): boolean {
  if (!isOrdinaryTodo(item)) return false
  if (item.status === 'done') return false
  return canOperateOrdinaryTodo(item) || canInlineCreateItemJira(item)
}

function rowCheckboxTip(item: EnrichedWorkItem): string {
  if (!isOrdinaryTodo(item)) {
    return '仅普通待办可批量勾选。整改事项可在右侧或事件整改页操作。'
  }
  if (item.status === 'done') return '已完成待办不可勾选'
  if (!canSelectRow(item)) return '当前待办为只读，无批量操作权限'
  return '勾选用于批量标阻塞或批量转 Jira'
}

function projectDisplayName(item: EnrichedWorkItem): string {
  return item.project_name || projectMap.value.get(item.project_id)?.name || `项目 #${item.project_id}`
}

function assigneeDisplayName(item: EnrichedWorkItem): string {
  return (item.assignee_name || '').trim() || store.personName(item.assignee)
}

function uniqueProjectIds(item: EnrichedWorkItem): number[] {
  if (item.project_ids && item.project_ids.length > 0) {
    return item.project_ids
  }
  return item.project_id ? [item.project_id] : []
}

function sharedProjectsExtraCount(item: EnrichedWorkItem): number {
  if (isOrdinaryTodo(item)) return 0
  const count = Math.max(uniqueProjectIds(item).length, item.project_names?.length || 0)
  return Math.max(0, count - 1)
}

function sharedProjectsTooltip(item: EnrichedWorkItem): string {
  const explicitNames = (item.project_names || []).filter(Boolean)
  if (explicitNames.length > 1) {
    return `共享事件关联 ${explicitNames.length} 个项目：${explicitNames.join('、')}`
  }
  const ids = uniqueProjectIds(item)
  if (ids.length <= 1) return ''
  const names = ids.map((id) => projectMap.value.get(id)?.name || `项目 #${id}`)
  return `共享事件关联 ${ids.length} 个项目：${names.join('、')}`
}

function itemSubTitle(item: EnrichedWorkItem): string {
  if (isOrdinaryTodo(item)) {
    return (
      item.milestone_title ||
      milestoneMap.value.get(item.milestone_id)?.title ||
      (item.milestone_id ? `里程碑 #${item.milestone_id}` : '项目待办')
    )
  }
  const evTitle = (item.event_title || item.description || '').trim()
  return evTitle ? `事件：${evTitle}` : item.event_id ? `关联事件 #${item.event_id}` : '事件整改'
}

const listReturnPath = computed(() =>
  router.resolve({ path: '/todos', query: buildCurrentRouteQuery() }).fullPath
)

function projectDetailLocationForItem(item: EnrichedWorkItem) {
  const fromPath = listReturnPath.value
  if (!isOrdinaryTodo(item)) {
    return buildProjectDetailLocation(item.project_id, {
      from: fromPath,
      tab: 'events',
      event: item.event_id ?? undefined
    })
  }
  const history = isProjectInEventsGroup(item.project_id)
  const location = buildProjectDetailLocation(item.project_id, {
    from: fromPath,
    tab: history ? 'overview' : undefined,
    ms: history ? undefined : item.milestone_id || undefined
  })
  location.query.todo_id = String(item.id)
  return location
}

const scopeItems = computed<EnrichedWorkItem[]>(() => {
  if (activeScope.value === 'all') return allScopeItems.value
  return activeScope.value === 'mine' ? mineItems.value : teamItems.value
})

// 一条共享整改在不同项目的事件 ID 和可操作权限都可能不同。保留总览统计，
// 仅在范围内有共享整改时，按导出使用的项目条件重新取得明细。
const projectItems = ref<EnrichedWorkItem[] | null>(null)
const projectLoading = ref(false)
const projectError = ref('')
const activeItems = computed(() => projectItems.value ?? scopeItems.value)
watch(activeItems, (items) => {
  const selected = historyModal.item
  if (!selected) return
  const latest = items.find(item => itemKey(item) === itemKey(selected))
  if (latest) historyModal.item = latest
})
watch(
  [
    scopeItems,
    () => appliedFilter.project_id,
    activeScope,
    archivedOnly,
    () => dateQuerySignature(toWorkItemDateQuery(dateFilter.value))
  ],
  async ([rows, selected, scope, archived, currentDateSig], _, onCleanup) => {
    projectError.value = ''
    projectLoading.value = false
    const projectId = Number(selected)
    if (
      !projectId ||
      loadedArchived.value !== archived ||
      loadedDateSig.value !== currentDateSig ||
      !rows.some(
        (item) =>
          item.project_ids && item.project_ids.length > 1 && item.project_ids.includes(projectId)
      )
    ) {
      projectItems.value = null
      return
    }
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    projectLoading.value = true
    projectItems.value = []
    try {
      const dateQuery = toWorkItemDateQuery(dateFilter.value)
      const list = await api.listWorkItems(
        { scope, archived: archived ? 1 : undefined, project_id: projectId, ...dateQuery },
        controller.signal
      )
      if (!controller.signal.aborted) projectItems.value = list.map(normalizeWorkItem)
    } catch (err) {
      if (controller.signal.aborted) return
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        clearLoadedDataset()
        initialLoadError.value = formatLoadError(err, '登录状态或访问权限已变更，请刷新重试')
      } else {
        projectError.value = formatLoadError(err, '加载所选项目的待办失败，请重试')
      }
    } finally {
      if (!controller.signal.aborted) projectLoading.value = false
    }
  }
)

function matchesProjectArchiveMode(p: Project): boolean {
  const isArch = store.isArchivedProject(p)
  return archivedOnly.value ? isArch : !isArch
}

const mineRelatedProjects = computed(() => {
  const ids = new Set<number>()
  for (const t of mineItems.value) {
    for (const pid of uniqueProjectIds(t)) ids.add(pid)
  }
  return projects.value.filter((p) => ids.has(p.id))
})

const teamRelatedProjects = computed(() => {
  const ids = new Set<number>()
  for (const t of teamItems.value) {
    for (const pid of uniqueProjectIds(t)) ids.add(pid)
  }
  return projects.value.filter(
    (p) => matchesProjectArchiveMode(p) && (store.involvesProject(p) || ids.has(p.id))
  )
})

const allRelatedProjects = computed(() => {
  const ids = new Set<number>()
  for (const t of allScopeItems.value) {
    for (const pid of uniqueProjectIds(t)) ids.add(pid)
  }
  return projects.value.filter((p) => matchesProjectArchiveMode(p) || ids.has(p.id))
})

const scopeProjects = computed(() => {
  if (activeScope.value === 'all') return allRelatedProjects.value
  return activeScope.value === 'mine' ? mineRelatedProjects.value : teamRelatedProjects.value
})

const filterProjectOptions = computed(() => {
  const base = scopeProjects.value
  const selectedPid = appliedFilter.project_id !== '' ? Number(appliedFilter.project_id) : 0
  if (selectedPid > 0 && !base.some((p) => p.id === selectedPid)) {
    const extra = projectMap.value.get(selectedPid)
    if (extra) return [extra, ...base]
  }
  return base
})

// Summary card stats for top dual cards (unified across todo + short + long remediation)
const mineStats = computed(() => {
  const today = beijingTodayIso()
  let open = 0
  let overdue = 0
  let blocked = 0
  let pendingJira = 0
  let done = 0
  for (const t of mineItems.value) {
    if (t.status === 'done') {
      done++
      continue
    }
    open++
    if (isItemOverdue(t, today)) overdue++
    if (isItemBlocked(t)) blocked++
    if (canInlineCreateItemJira(t)) pendingJira++
  }
  return { open, overdue, blocked, pendingJira, done }
})

const teamStats = computed(() => {
  const today = beijingTodayIso()
  let open = 0
  let overdue = 0
  let blocked = 0
  let operable = 0
  for (const t of teamItems.value) {
    if (t.status === 'done') continue
    open++
    if (isItemOverdue(t, today)) overdue++
    if (isItemBlocked(t)) blocked++
    if (canCompleteAnyItem(t) || canEditAnyItem(t) || canCreateItemJira(t)) operable++
  }
  return {
    projectCount: teamRelatedProjects.value.length,
    open,
    overdue,
    blocked,
    operable
  }
})

// Shared matching helpers for faceted counts and table rows
function matchesBaseFormFilters(item: EnrichedWorkItem): boolean {
  const uid = store.state.user?.id || ''
  const kw = appliedFilter.keyword.trim().toLowerCase()

  if (activeScope.value !== 'mine') {
    if (activeScope.value === 'team' && teamMemberMode.value === 'others' && uid && item.assignee === uid) {
      return false
    }
    if (appliedFilter.assignee && item.assignee !== appliedFilter.assignee) return false
  }

  if (appliedFilter.project_id !== '') {
    const targetPid = Number(appliedFilter.project_id)
    if (item.project_id !== targetPid && !uniqueProjectIds(item).includes(targetPid)) {
      return false
    }
  }

  if (appliedFilter.priority && item.priority !== appliedFilter.priority) return false

  if (kw) {
    // 与 /work-items/export 使用相同字段，避免“事件：”等界面前缀命中。
    const fields = [
      ...(item.project_names ?? [item.project_name]),
      item.title,
      item.milestone_title,
      !isOrdinaryTodo(item) ? item.system : undefined,
      item.description,
      item.progress,
      item.outcome,
      item.impact,
      item.next_steps,
      item.assignee,
      item.assignee_name,
      item.jira_key
    ]
    if (!fields.some((field) => field?.toLowerCase().includes(kw))) return false
  }

  return true
}

function matchesQuickAndStatus(
  item: EnrichedWorkItem,
  qf: QuickFilterKey,
  statusFilter: '' | TodoStatus,
  today: string,
  dueSoonEnd: string
): boolean {
  if (statusFilter && item.status !== statusFilter) return false
  switch (qf) {
    case 'all':
      return true
    case 'pending':
      return item.status !== 'done'
    case 'today':
      return isItemDueToday(item, today)
    case 'due_soon':
      return isItemDueSoon(item, today, dueSoonEnd)
    case 'overdue':
      return isItemOverdue(item, today)
    case 'blocked':
      return isItemBlocked(item)
    case 'jira_error':
      return isItemJiraError(item)
    case 'done':
      return item.status === 'done'
    default:
      return true
  }
}

// Counts for the 4 item-kind tabs (respecting current quickFilter & form filters)
const kindCounts = computed(() => {
  const today = beijingTodayIso()
  const dueSoonEnd = addDaysYmd(today, 3)
  let all = 0
  let todo = 0
  let shortRem = 0
  let longRem = 0
  for (const item of activeItems.value) {
    if (!matchesBaseFormFilters(item)) continue
    if (!matchesQuickAndStatus(item, quickFilter.value, appliedFilter.status, today, dueSoonEnd)) {
      continue
    }
    all++
    if (item.item_kind === 'short_remediation') shortRem++
    else if (item.item_kind === 'long_remediation') longRem++
    else todo++
  }
  return {
    all,
    todo,
    short_remediation: shortRem,
    long_remediation: longRem
  }
})

// Counts for quick filter capsules (respecting current activeKind & base form filters)
const capsuleCounts = computed(() => {
  const today = beijingTodayIso()
  const dueSoonEnd = addDaysYmd(today, 3)
  let all = 0
  let pending = 0
  let todayDue = 0
  let dueSoon = 0
  let overdue = 0
  let blocked = 0
  let jiraError = 0
  let done = 0

  for (const item of activeItems.value) {
    if (activeKind.value !== 'all' && item.item_kind !== activeKind.value) continue
    if (!matchesBaseFormFilters(item)) continue
    // 选择「已完成」会清除未开始/进行中限制，其余快捷筛选沿用当前细分状态。
    if (item.status === 'done') done++
    if (appliedFilter.status && appliedFilter.status !== 'done' && item.status !== appliedFilter.status) {
      continue
    }
    all++
    if (isItemJiraError(item) && (appliedFilter.status !== 'done' || item.status === 'done')) jiraError++
    if (item.status === 'done') continue
    pending++
    if (isItemDueToday(item, today)) todayDue++
    if (isItemDueSoon(item, today, dueSoonEnd)) dueSoon++
    if (isItemOverdue(item, today)) overdue++
    if (isItemBlocked(item)) blocked++
  }

  return {
    all,
    pending,
    today: todayDue,
    due_soon: dueSoon,
    overdue,
    blocked,
    jira_error: jiraError,
    done
  }
})

// ---- URL Query Sync ----
function buildCurrentRouteQuery(): Record<string, string | undefined> {
  const next: Record<string, string | undefined> = {
    scope: activeScope.value,
    others_only:
      activeScope.value === 'team' && teamMemberMode.value === 'others' ? '1' : undefined,
    kind: activeKind.value !== 'all' ? activeKind.value : undefined,
    archived: archivedOnly.value ? '1' : undefined,
    project_id: appliedFilter.project_id !== '' ? String(appliedFilter.project_id) : undefined,
    assignee:
      activeScope.value !== 'mine' && appliedFilter.assignee ? appliedFilter.assignee : undefined,
    priority: appliedFilter.priority || undefined,
    q: appliedFilter.keyword.trim() || undefined,
    ...serializeDateFilterToQuery(dateFilter.value)
  }

  if (quickFilter.value === 'done') {
    next.status = 'done'
  } else if (quickFilter.value === 'all') {
    if (appliedFilter.status) {
      next.status = appliedFilter.status
    } else if (!archivedOnly.value) {
      next.filter = 'all'
    }
  } else if (quickFilter.value === 'pending') {
    if (appliedFilter.status) {
      next.status = appliedFilter.status
    } else if (archivedOnly.value) {
      next.filter = 'pending'
    }
  } else {
    next.filter = quickFilter.value
    if (appliedFilter.status) next.status = appliedFilter.status
  }

  return next
}

async function replaceRouteQuery(nextQuery: Record<string, string | undefined>) {
  const cleaned: Record<string, string> = {}
  for (const [k, v] of Object.entries(nextQuery)) {
    if (v !== undefined && v !== '') cleaned[k] = v
  }
  internalRouteSync = true
  try {
    await router.replace({ path: '/todos', query: cleaned })
    await nextTick()
  } finally {
    internalRouteSync = false
  }
}

function syncRouteQuery(): { scopeChanged: boolean; archivedChanged: boolean; dateChanged: boolean } {
  const prevScope = activeScope.value
  const prevArchived = archivedOnly.value
  const prevDateSig = dateQuerySignature(toWorkItemDateQuery(dateFilter.value))

  const q = route.query
  const scopeVal = typeof q.scope === 'string' ? q.scope : ''
  const tabVal = typeof q.tab === 'string' ? q.tab : ''
  const filterVal = typeof q.filter === 'string' ? q.filter : ''
  const kindVal = typeof q.kind === 'string' ? q.kind : ''
  const who = typeof q.assignee === 'string' ? q.assignee : ''
  const uid = store.state.user?.id || ''

  if (scopeVal === 'all') {
    activeScope.value = 'all'
  } else if (scopeVal === 'team' || tabVal === 'team') {
    activeScope.value = 'team'
  } else if (
    scopeVal === 'mine' ||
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

  archivedOnly.value =
    q.archived === '1' || q.archived === 'true' || filterVal === 'archived'

  if (kindVal === 'todo') {
    activeKind.value = 'todo'
  } else if (kindVal === 'short_remediation' || kindVal === 'short') {
    activeKind.value = 'short_remediation'
  } else if (kindVal === 'long_remediation' || kindVal === 'long') {
    activeKind.value = 'long_remediation'
  } else {
    activeKind.value = 'all'
  }

  const st =
    q.status === 'open' || q.status === 'doing' || q.status === 'done'
      ? (q.status as TodoStatus)
      : ''

  if (
    filterVal === 'pending' ||
    filterVal === 'today' ||
    filterVal === 'due_soon' ||
    filterVal === 'overdue' ||
    filterVal === 'blocked' ||
    filterVal === 'jira_error'
  ) {
    quickFilter.value = filterVal
  } else if (filterVal === 'done' || st === 'done') {
    quickFilter.value = 'done'
  } else if (filterVal === 'all' || q.include_done === '1' || q.include_done === 'true') {
    quickFilter.value = 'all'
  } else if (q.overdue === '1' || q.overdue === 'true') {
    quickFilter.value = 'overdue'
  } else if (q.blocked === '1' || q.blocked === 'true') {
    quickFilter.value = 'blocked'
  } else if (st === 'open' || st === 'doing') {
    quickFilter.value = 'pending'
  } else {
    quickFilter.value = archivedOnly.value ? 'all' : 'pending'
  }

  teamMemberMode.value = q.others_only === '1' || q.others_only === 'true' ? 'others' : 'all'

  const kw = typeof q.q === 'string' ? q.q : typeof q.keyword === 'string' ? q.keyword : ''
  const pid = parsePositiveIntQuery(q.project_id) ?? ''
  const pri =
    q.priority === 'urgent' ||
    q.priority === 'high' ||
    q.priority === 'medium' ||
    q.priority === 'low'
      ? (q.priority as TodoPriority)
      : ''

  const effectiveStatus: '' | TodoStatus = quickFilter.value === 'done' ? '' : st

  draftFilter.keyword = kw
  draftFilter.assignee = activeScope.value !== 'mine' ? who : ''
  draftFilter.project_id = pid
  draftFilter.status = effectiveStatus
  draftFilter.priority = pri

  appliedFilter.keyword = draftFilter.keyword
  appliedFilter.assignee = draftFilter.assignee
  appliedFilter.project_id = draftFilter.project_id
  appliedFilter.status = draftFilter.status
  appliedFilter.priority = draftFilter.priority

  dateFilter.value = parseDateFilterFromQuery(q as Record<string, unknown>)
  reconcileCompletedDateConflict()

  selectedIds.value = new Set()
  resetPage()

  const nextDateSig = dateQuerySignature(toWorkItemDateQuery(dateFilter.value))

  return {
    scopeChanged: prevScope !== activeScope.value,
    archivedChanged: prevArchived !== archivedOnly.value,
    dateChanged: prevDateSig !== nextDateSig
  }
}

function onDateFilterChange(next: UnifiedDateFilterState) {
  const prevSig = dateQuerySignature(toWorkItemDateQuery(dateFilter.value))
  dateFilter.value = { ...next }
  reconcileCompletedDateConflict()
  const nextSig = dateQuerySignature(toWorkItemDateQuery(dateFilter.value))
  resetPage()
  void replaceRouteQuery(buildCurrentRouteQuery())
  if (prevSig !== nextSig || loadedDateSig.value !== nextSig) {
    void loadData(false)
  }
}

function switchScope(nextScope: 'mine' | 'team') {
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
    !scopeProjects.value.some((p) => p.id === Number(draftFilter.project_id))
  ) {
    draftFilter.project_id = ''
    appliedFilter.project_id = ''
  }

  resetPage()
  void replaceRouteQuery(buildCurrentRouteQuery())
}

function selectKind(nextKind: KindTab) {
  if (activeKind.value === nextKind) return
  activeKind.value = nextKind
  resetPage()
  void replaceRouteQuery(buildCurrentRouteQuery())
}

function selectQuickFilter(nextFilter: QuickFilterKey) {
  if (quickFilter.value === nextFilter) return
  quickFilter.value = nextFilter
  if (nextFilter === 'done' || appliedFilter.status === 'done') {
    draftFilter.status = ''
    appliedFilter.status = ''
  }
  resetPage()
  void replaceRouteQuery(buildCurrentRouteQuery())
}

function setArchivedMode(nextArchived: boolean) {
  if (archivedOnly.value === nextArchived) return
  archivedOnly.value = nextArchived
  draftFilter.project_id = ''
  appliedFilter.project_id = ''
  selectedIds.value = new Set()
  if (nextArchived && quickFilter.value === 'pending') {
    quickFilter.value = 'all'
  } else if (
    !nextArchived &&
    quickFilter.value === 'all' &&
    !appliedFilter.status &&
    !isCompletedDateFilterActive(dateFilter.value)
  ) {
    quickFilter.value = 'pending'
  }
  resetPage()
  void replaceRouteQuery(buildCurrentRouteQuery())
  void loadData(false)
}

function setTeamMemberMode(mode: 'all' | 'others') {
  if (teamMemberMode.value === mode) return
  teamMemberMode.value = mode
  if (mode === 'others' && draftFilter.assignee && draftFilter.assignee === store.state.user?.id) {
    draftFilter.assignee = ''
    appliedFilter.assignee = ''
  }
  resetPage()
  void replaceRouteQuery(buildCurrentRouteQuery())
}

let loadSeq = 0

function clearLoadedDataset() {
  mineItems.value = []
  teamItems.value = []
  allScopeItems.value = []
  projects.value = []
  milestones.value = []
  selectedIds.value = new Set()
  busyItemKeys.value = new Set()
  editDrawer.open = false
  editDrawer.todo = null
  historyModal.open = false
  historyModal.item = null
  projectItems.value = null
  jiraModalOpen.value = false
  singleJiraTodo.value = null
  jiraModalRemediation.value = undefined
  importModalOpen.value = false
  blockModal.open = false
  blockModal.todos = []
  saveViewModal.open = false
  expandedExtTodoIds.value = new Set()
  loadedUserId.value = null
  loadedArchived.value = null
  loadedDateSig.value = null
  hasLoadedAllScope.value = false
}

function formatLoadError(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.message) return err.message
  if (err instanceof Error && err.message) return err.message
  return fallback
}

async function loadData(silent = false): Promise<boolean> {
  const seq = ++loadSeq
  const reqUid = store.state.user?.id || ''
  if (!reqUid) {
    clearLoadedDataset()
    initialLoadError.value = ''
    refreshError.value = ''
    loading.value = false
    refreshing.value = false
    return false
  }

  // Account identity switch: immediately wipe previous user's items and selections
  if (loadedUserId.value !== null && loadedUserId.value !== reqUid) {
    clearLoadedDataset()
    initialLoadError.value = ''
    refreshError.value = ''
  }

  const targetArchived = archivedOnly.value
  const needAllScope = activeScope.value === 'all'
  const dateQuery = toWorkItemDateQuery(dateFilter.value)
  const targetDateSig = dateQuerySignature(dateQuery)
  const canRetainPreviousOnError =
    loadedUserId.value === reqUid &&
    loadedArchived.value === targetArchived &&
    loadedDateSig.value === targetDateSig &&
    (!needAllScope || hasLoadedAllScope.value)

  if (!canRetainPreviousOnError) {
    loading.value = true
    initialLoadError.value = ''
  } else if (!silent) {
    refreshing.value = true
  }

  try {
    const mode = silent ? 'fresh' : 'navigation'
    const archivedParam = targetArchived ? 1 : undefined
    const [mineRes, teamRes, allRes, projRes, msRes] = await Promise.all([
      api.listWorkItems({ scope: 'mine', archived: archivedParam, ...dateQuery }),
      api.listWorkItems({ scope: 'team', archived: archivedParam, ...dateQuery }),
      needAllScope
        ? api.listWorkItems({ scope: 'all', archived: archivedParam, ...dateQuery })
        : Promise.resolve(null),
      api.listProjects(mode),
      api.listMilestones(undefined, mode)
    ])
    if (unmounted || seq !== loadSeq) return false
    if ((store.state.user?.id || '') !== reqUid) {
      clearLoadedDataset()
      return false
    }
    projects.value = Array.isArray(projRes) ? projRes : []
    milestones.value = Array.isArray(msRes) ? msRes : []
    mineItems.value = Array.isArray(mineRes) ? mineRes.map((row) => normalizeWorkItem(row)) : []
    teamItems.value = Array.isArray(teamRes) ? teamRes.map((row) => normalizeWorkItem(row)) : []
    allScopeItems.value = Array.isArray(allRes) ? allRes.map((row) => normalizeWorkItem(row)) : []

    loadedUserId.value = reqUid
    loadedArchived.value = targetArchived
    loadedDateSig.value = targetDateSig
    hasLoadedAllScope.value = needAllScope
    initialLoadError.value = ''
    refreshError.value = ''

    pruneSelectedIds()
    return true
  } catch (err) {
    if (unmounted || seq !== loadSeq) return false
    const curUid = store.state.user?.id || ''
    const isAuthError = err instanceof ApiError && (err.status === 401 || err.status === 403)
    if (isAuthError || !curUid || curUid !== reqUid) {
      clearLoadedDataset()
      refreshError.value = ''
      initialLoadError.value = formatLoadError(err, '登录状态或访问权限已变更，请刷新重试')
      return false
    }

    if (canRetainPreviousOnError) {
      refreshError.value = formatLoadError(err, '网络或服务暂不可用')
      initialLoadError.value = ''
    } else {
      clearLoadedDataset()
      refreshError.value = ''
      initialLoadError.value = formatLoadError(err, '待办事项加载失败，请稍后重试')
      if (!silent) store.notifyError(err, '加载待办列表失败')
    }
    return false
  } finally {
    if (!unmounted && seq === loadSeq) {
      loading.value = false
      refreshing.value = false
    }
  }
}

function retryLoad() {
  void loadData(false)
}

function applySearch(syncUrl = true) {
  appliedFilter.keyword = draftFilter.keyword.trim()
  appliedFilter.assignee = activeScope.value !== 'mine' ? draftFilter.assignee : ''
  appliedFilter.project_id = draftFilter.project_id
  appliedFilter.priority = draftFilter.priority

  if (draftFilter.status === 'done' && quickFilter.value !== 'jira_error') {
    quickFilter.value = 'done'
    draftFilter.status = ''
    appliedFilter.status = ''
  } else {
    appliedFilter.status = draftFilter.status
    if (appliedFilter.status && quickFilter.value === 'done') {
      quickFilter.value = 'pending'
    }
  }

  if (
    activeScope.value === 'team' &&
    appliedFilter.assignee &&
    appliedFilter.assignee === store.state.user?.id
  ) {
    teamMemberMode.value = 'all'
  }
  resetPage()
  if (syncUrl) {
    void replaceRouteQuery(buildCurrentRouteQuery())
  }
}

function resetFilters() {
  const wasArchived = archivedOnly.value
  const prevDateSig = dateQuerySignature(toWorkItemDateQuery(dateFilter.value))
  activeKind.value = 'all'
  archivedOnly.value = false
  quickFilter.value = 'pending'
  teamMemberMode.value = 'all'
  dateFilter.value = defaultDateFilterState()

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

  resetPage()
  void replaceRouteQuery(buildCurrentRouteQuery())
  const nextDateSig = dateQuerySignature(toWorkItemDateQuery(dateFilter.value))
  if (wasArchived || prevDateSig !== nextDateSig) {
    void loadData(false)
  }
}

const hasAnyFilter = computed(() => {
  const defaultQf: QuickFilterKey = archivedOnly.value ? 'all' : 'pending'
  return Boolean(
    activeKind.value !== 'all' ||
      quickFilter.value !== defaultQf ||
      archivedOnly.value ||
      isDateFilterActive(dateFilter.value) ||
      dateFilter.value.dateBy !== 'period' ||
      appliedFilter.keyword ||
      (activeScope.value !== 'mine' && appliedFilter.assignee) ||
      (activeScope.value === 'team' && teamMemberMode.value === 'others') ||
      appliedFilter.project_id !== '' ||
      appliedFilter.status ||
      appliedFilter.priority
  )
})

const exportExcelUrl = computed(() => {
  const query: WorkItemListQuery = {
    scope: activeScope.value,
    others_only:
      activeScope.value === 'team' && teamMemberMode.value === 'others' ? true : undefined,
    archived: archivedOnly.value ? 1 : undefined,
    kind: activeKind.value !== 'all' ? activeKind.value : undefined,
    project_id: appliedFilter.project_id !== '' ? Number(appliedFilter.project_id) : undefined,
    assignee:
      activeScope.value !== 'mine' && appliedFilter.assignee
        ? appliedFilter.assignee
        : undefined,
    status: quickFilter.value === 'done' ? 'done' : appliedFilter.status || undefined,
    priority: appliedFilter.priority || undefined,
    filter:
      quickFilter.value !== 'all' && quickFilter.value !== 'done'
        ? quickFilter.value
        : undefined,
    q: appliedFilter.keyword.trim() || undefined,
    ...toWorkItemDateQuery(dateFilter.value)
  }
  return api.workItemsExportUrl(query)
})

const aiTodosFilters = computed<Record<string, string>>(() => {
  const dateQuery = toWorkItemDateQuery(dateFilter.value)
  const raw: Record<string, string | undefined> = {
    scope: activeScope.value,
    others_only:
      activeScope.value === 'team' && teamMemberMode.value === 'others' ? '1' : undefined,
    archived: archivedOnly.value ? '1' : undefined,
    project_id: appliedFilter.project_id !== '' ? String(appliedFilter.project_id) : undefined,
    kind: activeKind.value !== 'all' ? activeKind.value : undefined,
    status: quickFilter.value === 'done' ? 'done' : appliedFilter.status || undefined,
    priority: appliedFilter.priority || undefined,
    filter:
      quickFilter.value !== 'all' && quickFilter.value !== 'done'
        ? quickFilter.value
        : undefined,
    assignee:
      activeScope.value !== 'mine' && appliedFilter.assignee ? appliedFilter.assignee : undefined,
    q: appliedFilter.keyword.trim() || undefined,
    date_by: dateQuery.date_by,
    date_from: dateQuery.date_by === 'unscheduled' ? undefined : dateQuery.date_from,
    date_to: dateQuery.date_by === 'unscheduled' ? undefined : dateQuery.date_to
  }
  const out: Record<string, string> = {}
  for (const [k, v] of Object.entries(raw)) {
    if (v !== undefined && v !== '') {
      out[k] = v
    }
  }
  return out
})

const filteredTodos = computed<EnrichedWorkItem[]>(() => {
  const today = beijingTodayIso()
  const dueSoonEnd = addDaysYmd(today, 3)

  const list = activeItems.value.filter((item) => {
    if (activeKind.value !== 'all' && item.item_kind !== activeKind.value) return false
    if (!matchesBaseFormFilters(item)) return false
    return matchesQuickAndStatus(item, quickFilter.value, appliedFilter.status, today, dueSoonEnd)
  })

  // Unfinished items first when viewing 'all', then priority -> due date asc -> item_kind -> id
  return list.slice().sort((a, b) => {
    const doneDiff = (a.status === 'done' ? 1 : 0) - (b.status === 'done' ? 1 : 0)
    if (doneDiff !== 0) return doneDiff
    const pw = priorityWeight(a.priority) - priorityWeight(b.priority)
    if (pw !== 0) return pw
    const ea = effectiveDueDate(a) || '9999-12-31'
    const eb = effectiveDueDate(b) || '9999-12-31'
    if (ea !== eb) return ea < eb ? -1 : 1
    if (a.item_kind !== b.item_kind) return a.item_kind.localeCompare(b.item_kind)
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

useJiraStatusRefresh(() => {
  if (loading.value || projectLoading.value || loadedUserId.value !== store.state.user?.id) return {}
  const rows = pagedTodos.value.filter(item => !isItemBusy(item))
  return {
    todos: rows.filter(item => item.item_kind === 'todo'),
    tasks: rows.filter(item => item.item_kind !== 'todo')
  }
}, () => loadSeq)

watch([activeScope, activeKind, quickFilter, archivedOnly, teamMemberMode], () => {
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

// ---- Selection & Batch Operations (Ordinary Todos) ----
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

function toggleSelectRow(item: EnrichedWorkItem, checked: boolean) {
  if (!canSelectRow(item)) return
  const next = new Set(selectedIds.value)
  if (checked) next.add(item.id)
  else next.delete(item.id)
  selectedIds.value = next
}

function clearSelection() {
  selectedIds.value = new Set()
}

const selectedTodos = computed(() => {
  return filteredTodos.value.filter((t) => canSelectRow(t) && selectedIds.value.has(t.id))
})

const selectedBlockableTodos = computed(() => {
  return selectedTodos.value.filter((t) => canOperateOrdinaryTodo(t))
})

const selectedJiraTodos = computed(() => {
  return filterJiraSubmittableTodos(selectedTodos.value, (t) =>
    canCreateItemJira(t as EnrichedWorkItem)
  )
})

const selectedJiraButtonLabel = computed(() => {
  return formatJiraActionLabel(selectedJiraTodos.value.length)
})

function openSingleJira(item: EnrichedWorkItem) {
  if (!canInlineCreateItemJira(item)) return
  if (isItemBusy(item) || jiraModalOpen.value) return
  if (isOrdinaryTodo(item)) {
    jiraModalRemediation.value = undefined
    singleJiraTodo.value = item
  } else {
    if (!item.event_id) return
    const eventSystem = normalizeEventSystemText(item.system)
    jiraModalRemediation.value = {
      projectId: item.project_id,
      eventId: item.event_id,
      taskId: item.id,
      version: item.version,
      canRetry: Boolean(item.can_create_jira),
      eventSystem
    }
    singleJiraTodo.value = {
      ...item,
      end_date: effectiveDueDate(item),
      system: eventSystem || undefined
    }
  }
  jiraModalOpen.value = true
}

function handleSavedAndJira(saved: Todo) {
  void loadData(true)
  if (jiraModalOpen.value) return
  jiraModalRemediation.value = undefined
  singleJiraTodo.value = saved
  jiraModalOpen.value = true
}

function openSelectedJira() {
  if (jiraModalOpen.value) return
  if (selectedJiraTodos.value.length === 0) {
    store.toast('所选普通待办均已关联 Jira 或无建单权限', 'info')
    return
  }
  jiraModalRemediation.value = undefined
  singleJiraTodo.value = null
  jiraModalOpen.value = true
}

function closeJiraModal() {
  jiraModalOpen.value = false
  jiraModalRemediation.value = undefined
}

function onJiraUpdated() {
  if (jiraModalRemediation.value) {
    store.emitLiveSync('event', { projectId: jiraModalRemediation.value.projectId })
  } else {
    store.emitLiveSync('todo')
  }
  void loadData(true)
}

function onExcelImported() {
  void loadData(true)
}

function openBatchBlock() {
  if (selectedTodos.value.length === 0) {
    store.toast('请先勾选普通待办', 'info')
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

function openSingleBlock(item: EnrichedWorkItem) {
  if (!canOperateOrdinaryTodo(item)) return
  blockModal.todos = [item]
  blockModal.reason = item.block_reason || ''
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
  const failedTodos: EnrichedWorkItem[] = []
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
    if (succeededIds.size > 0) {
      const nextSel = new Set(selectedIds.value)
      succeededIds.forEach((id) => nextSel.delete(id))
      selectedIds.value = nextSel
    }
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
      const errText = firstErr instanceof Error ? firstErr.message : '标记阻塞失败'
      blockModal.error = `${prefix}${errText}；刷新最新待办状态失败，请关闭弹窗并手动刷新页面后重试。`
    } else {
      const failed = new Set(failedTodos.map((t) => t.id))
      blockModal.todos = activeItems.value.filter(
        (t) =>
          isOrdinaryTodo(t) &&
          failed.has(t.id) &&
          t.status !== 'done' &&
          canOperateOrdinaryTodo(t)
      )
      blockModal.review = true
      const count = blockModal.todos.length
      const prefix = succeededIds.size ? `已成功标记 ${succeededIds.size} 条。` : ''
      const errText = firstErr instanceof Error ? firstErr.message : '标记阻塞失败'
      blockModal.error =
        prefix +
        (count
          ? `${errText}。请核对后重试 ${count} 条。`
          : '剩余待办已完成、已移除或无权编辑，请关闭后查看。')
    }
  } finally {
    blockModal.submitting = false
  }
}

async function handleUnblock(item: EnrichedWorkItem) {
  if (!canOperateOrdinaryTodo(item) || isItemBusy(item)) return
  markItemBusy(item, true)
  try {
    await api.updateTodo(item.id, {
      block_reason: '',
      version: item.version
    })
    store.toast('已解除阻塞', 'success')
    store.emitLiveSync('todo', { projectId: item.project_id })
    await loadData(true)
  } catch (err) {
    store.notifyError(err, '解除阻塞失败')
  } finally {
    markItemBusy(item, false)
  }
}

async function handleCompleteOrdinary(item: EnrichedWorkItem) {
  if (!canCompleteOrdinaryTodo(item) || isItemBusy(item)) return
  if (!(await confirmLinkedCompletion(item, 'done', projectMap.value.get(item.project_id)))) return
  markItemBusy(item, true)
  try {
    const saved = await api.updateTodo(item.id, {
      status: 'done',
      version: item.version
    })
    store.toast('已完成待办', 'success')
    store.emitLiveSync('todo', { projectId: item.project_id })
    await loadData(true)
    if (saved.sync_state === 'queued') {
      scheduleTimer(() => loadData(true), 1500)
    }
  } catch (err) {
    store.notifyError(err, '完成待办失败')
  } finally {
    markItemBusy(item, false)
  }
}

async function handleReopenOrdinary(item: EnrichedWorkItem) {
  if (!canReopenOrdinaryTodo(item) || isItemBusy(item)) return
  markItemBusy(item, true)
  try {
    await api.updateTodo(item.id, {
      status: 'open',
      version: item.version
    })
    store.toast('已取消完成', 'success')
    store.emitLiveSync('todo', { projectId: item.project_id })
    await loadData(true)
    if (item.jira_key && !item.jira_gateway) {
      scheduleTimer(() => loadData(true), 1500)
    }
  } catch (err) {
    store.notifyError(err, '取消完成失败')
  } finally {
    markItemBusy(item, false)
  }
}

async function handleToggleRemediation(item: EnrichedWorkItem) {
  if (!canToggleRemediation(item) || !item.event_id || isItemBusy(item)) return
  const nextDone = item.status !== 'done'
  markItemBusy(item, true)
  try {
    await api.updateEventRemediationTask(item.project_id, item.event_id, item.id, {
      version: item.version,
      done: nextDone
    })
    store.toast(nextDone ? '整改事项已标记完成' : '整改事项已重新打开', 'success')
    store.emitLiveSync('event', { projectId: item.project_id })
    await loadData(true)
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      store.toast(err.message || '该整改事项已被更新，已刷新最新状态', 'error', 3600)
      await loadData(true)
    } else {
      store.notifyError(err, nextDone ? '完成整改事项失败' : '重开整改事项失败')
    }
  } finally {
    markItemBusy(item, false)
  }
}

function onJiraVerified(projectId: number, queued: boolean) {
  store.emitLiveSync('todo', { projectId })
  void refreshJiraRows(queued)
}

async function refreshJiraRows(queued: boolean) {
  await loadData(true)
  if (queued) {
    scheduleTimer(() => loadData(true), 1500)
    scheduleTimer(() => loadData(true), 3000)
  }
}

async function handleRetryJira(item: EnrichedWorkItem) {
  if (!canRetryItemJira(item) || isItemBusy(item)) return
  markItemBusy(item, true)
  try {
    if (isOrdinaryTodo(item)) {
      const res = await api.retryJira([item.id])
      const first = res?.[0]
      if (first && first.state === 'failed' && first.error) {
        store.toast(first.error, 'error')
      } else {
        store.toast('已提交 Jira 重试', 'info')
      }
      store.emitLiveSync('todo', { projectId: item.project_id })
    } else if (item.event_id) {
      const res = await api.submitRemediationJira(
        item.project_id,
        item.event_id,
        item.id,
        item.version,
        true
      )
      if (res && res.state === 'failed' && res.error) {
        store.toast(res.error, 'error')
      } else {
        store.toast('已提交整改 Jira 重试', 'info')
      }
      store.emitLiveSync('event', { projectId: item.project_id })
    }
    await refreshJiraRows(true)
  } catch (err) {
    store.notifyError(err, '重试 Jira 失败')
  } finally {
    markItemBusy(item, false)
  }
}

function openHistoryDetail(item: EnrichedWorkItem) {
  historyModal.item = item
  historyModal.open = true
}

function closeHistoryDetail() {
  historyModal.open = false
  historyModal.item = null
}

function openEditTodo(item: EnrichedWorkItem) {
  if (isLockedEventsGroupDoneTodo(item)) {
    openHistoryDetail(item)
    return
  }
  if (!canOperateOrdinaryTodo(item)) return
  editDrawer.todo = item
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
  const targetScope = activeScope.value
  const df = dateFilter.value
  const isCustomDate = df.dateBy !== 'unscheduled' && df.preset === 'custom'
  const view: SavedFilterView = {
    id: `${Date.now()}`,
    name,
    scope: targetScope,
    teamMemberMode: targetScope === 'team' ? teamMemberMode.value : 'all',
    kind: activeKind.value,
    quickFilter: quickFilter.value,
    archivedOnly: archivedOnly.value,
    keyword: appliedFilter.keyword,
    assignee: appliedFilter.assignee,
    project_id: appliedFilter.project_id,
    status: appliedFilter.status,
    priority: appliedFilter.priority,
    dateBy: df.dateBy,
    datePreset: df.dateBy === 'unscheduled' ? 'all' : df.preset,
    ...(isCustomDate
      ? {
           customFrom: normalizeIsoDay(df.customFrom),
           customTo: normalizeIsoDay(df.customTo)
        }
      : {})
  }
  savedViews.value = [...savedViews.value, view]
  persistSavedViews()
  saveViewModal.open = false
  store.toast(`筛选视图「${name}」已保存`, 'success')
}

function applySavedView(v: SavedFilterView) {
  const targetScope = v.scope ?? (v.quickMine ? 'mine' : 'team')
  const prevArchived = archivedOnly.value
  const prevDateSig = dateQuerySignature(toWorkItemDateQuery(dateFilter.value))

  activeScope.value = targetScope
  selectedIds.value = new Set()
  activeKind.value = v.kind ?? 'all'
  archivedOnly.value = Boolean(v.archivedOnly)

  if (v.quickFilter) {
    quickFilter.value = v.quickFilter
  } else if (v.quickOverdue) {
    quickFilter.value = 'overdue'
  } else if (v.quickBlocked) {
    quickFilter.value = 'blocked'
  } else if (v.includeArchived) {
    quickFilter.value = 'all'
  } else {
    quickFilter.value = 'pending'
  }

  teamMemberMode.value = targetScope === 'team' ? v.teamMemberMode || 'all' : 'all'
  draftFilter.keyword = v.keyword
  draftFilter.assignee = targetScope !== 'mine' ? v.assignee : ''
  draftFilter.project_id = v.project_id
  draftFilter.status = v.status
  draftFilter.priority = v.priority

  appliedFilter.keyword = v.keyword
  appliedFilter.assignee = draftFilter.assignee
  appliedFilter.project_id = v.project_id
  appliedFilter.status = v.status
  appliedFilter.priority = v.priority

  if (v.dateBy) {
    dateFilter.value = parseDateFilterFromQuery({
      date_by: v.dateBy,
      date_preset: v.datePreset || 'all',
      date_from: v.datePreset === 'custom' ? v.customFrom || '' : '',
      date_to: v.datePreset === 'custom' ? v.customTo || '' : ''
    })
  } else {
    dateFilter.value = defaultDateFilterState()
  }
  reconcileCompletedDateConflict()

  const nextDateSig = dateQuerySignature(toWorkItemDateQuery(dateFilter.value))
  resetPage()
  void replaceRouteQuery(buildCurrentRouteQuery())
  // 团队刷新不含全站数据。恢复全站收藏时使仍在途的团队响应失效。
  if (prevArchived !== archivedOnly.value || prevDateSig !== nextDateSig || targetScope === 'all') {
    void loadData(false)
  }
}

function removeSavedView(id: string) {
  savedViews.value = savedViews.value.filter((v) => v.id !== id)
  persistSavedViews()
}

watch(
  [() => store.state.user?.id, () => store.state.user?.role],
  ([nextUid, role]) => {
    ++loadSeq
    clearPendingTimers()
    clearLoadedDataset()
    initialLoadError.value = ''
    refreshError.value = ''
    loadSavedViews()
    if (nextUid && role !== 'pending') {
      syncRouteQuery()
      void loadData(false)
    }
  }
)

watch(
  () => route.query,
  () => {
    if (internalRouteSync) return
    const { scopeChanged, archivedChanged, dateChanged } = syncRouteQuery()
    if (archivedChanged || dateChanged || (scopeChanged && activeScope.value === 'all')) {
      void loadData(false)
    }
  }
)

let offSync: (() => void) | null = null

onMounted(() => {
  loadSavedViews()
  syncRouteQuery()
  void loadData()
  offSync = store.onLiveSync((ev) => {
    if (
      ev.kind === 'todo' ||
      ev.kind === 'event' ||
      ev.kind === 'project' ||
      ev.kind === 'meeting'
    ) {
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
      <div class="page-hd-title">
        <h1 class="t-h1">待办中心</h1>
      </div>
      <div class="flex items-center gap-2 page-hd-actions">
        <AiSummaryTrigger
          scene="todos"
          button-label="AI 待办分析"
          modal-title="AI 待办分析"
          :scope="activeScope === 'mine' ? 'personal' : 'team'"
          :filters="aiTodosFilters"
        />
        <button
          type="button"
          class="btn btn-file-import"
          title="仅限普通项目的里程碑待办。整改待办请在项目事件页维护。"
          @click="importModalOpen = true"
        >
          批量导入普通待办
        </button>
        <a
          class="btn btn-file-template"
          :href="api.todosTemplateUrl()"
          download="待办导入模板.xlsx"
          title="下载普通项目里程碑待办导入模板"
        >
          下载待办模板
        </a>
        <a class="btn btn-file-export" :href="exportExcelUrl" download="统一待办清单.xlsx">
          导出事项
        </a>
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

    <!-- 个人待办 / 项目团队待办 紧凑双视角切换卡 -->
    <div class="scope-cards mb-3" role="group" aria-label="待办视角切换">
      <button
        type="button"
        class="scope-card"
        :class="{ active: activeScope === 'mine' }"
        :aria-pressed="activeScope === 'mine'"
        @click="switchScope('mine')"
      >
        <span class="scope-card-hd">
          <span class="scope-card-title-wrap">
            <span class="scope-card-title">个人待办</span>
            <small class="scope-card-sub">
              我负责的普通待办和事件整改{{ archivedOnly ? '（归档项目）' : '' }}
            </small>
          </span>
          <span v-if="activeScope === 'mine'" class="scope-badge">✓ 当前视角</span>
          <span v-else class="scope-chevron" aria-hidden="true">›</span>
        </span>
        <span class="scope-metrics">
          <span class="scope-metric">
            <b class="scope-metric-val t-num metric-primary">{{ mineStats.open }}</b>
            <small class="scope-metric-lbl">未完成</small>
          </span>
          <span class="scope-metric">
            <b
              class="scope-metric-val t-num"
              :class="mineStats.overdue > 0 ? 'metric-error' : 't-2'"
            >
              {{ mineStats.overdue }}
            </b>
            <small class="scope-metric-lbl">逾期</small>
          </span>
          <span class="scope-metric">
            <b
              class="scope-metric-val t-num"
              :class="mineStats.blocked > 0 ? 'metric-warn' : 't-2'"
            >
              {{ mineStats.blocked }}
            </b>
            <small class="scope-metric-lbl">阻塞</small>
          </span>
          <span class="scope-metric">
            <b class="scope-metric-val t-num t-1">{{ mineStats.pendingJira }}</b>
            <small class="scope-metric-lbl">待转 Jira</small>
          </span>
          <span class="scope-metric">
            <b class="scope-metric-val t-num metric-success">{{ mineStats.done }}</b>
            <small class="scope-metric-lbl">已完成</small>
          </span>
        </span>
      </button>

      <button
        type="button"
        class="scope-card"
        :class="{ active: activeScope === 'team' }"
        :aria-pressed="activeScope === 'team'"
        @click="switchScope('team')"
      >
        <span class="scope-card-hd">
          <span class="scope-card-title-wrap">
            <span class="scope-card-title">项目团队待办</span>
            <small class="scope-card-sub">
              我汇报或跟进的项目中所有待办和整改{{ archivedOnly ? '（归档项目）' : '' }}
            </small>
          </span>
          <span v-if="activeScope === 'team'" class="scope-badge">✓ 当前视角</span>
          <span v-else class="scope-chevron" aria-hidden="true">›</span>
        </span>
        <span class="scope-metrics">
          <span class="scope-metric">
            <b class="scope-metric-val t-num t-1">{{ teamStats.projectCount }}</b>
            <small class="scope-metric-lbl">关联项目</small>
          </span>
          <span class="scope-metric">
            <b class="scope-metric-val t-num metric-primary">{{ teamStats.open }}</b>
            <small class="scope-metric-lbl">团队未完成</small>
          </span>
          <span class="scope-metric">
            <b
              class="scope-metric-val t-num"
              :class="teamStats.overdue > 0 ? 'metric-error' : 't-2'"
            >
              {{ teamStats.overdue }}
            </b>
            <small class="scope-metric-lbl">逾期</small>
          </span>
          <span class="scope-metric">
            <b
              class="scope-metric-val t-num"
              :class="teamStats.blocked > 0 ? 'metric-warn' : 't-2'"
            >
              {{ teamStats.blocked }}
            </b>
            <small class="scope-metric-lbl">阻塞</small>
          </span>
          <span class="scope-metric">
            <b class="scope-metric-val t-num metric-success">{{ teamStats.operable }}</b>
            <small class="scope-metric-lbl">本人可操作</small>
          </span>
        </span>
      </button>
    </div>

    <!-- 统一筛选与快捷视图工具栏 -->
    <section class="todo-toolbar-surface mb-3" aria-label="待办筛选工具栏">
      <!-- 事项类型切换条 + 在办/归档项目范围切换 -->
      <div class="kind-bar">
        <div class="kind-tabs" role="group" aria-label="事项类型筛选">
          <button
            type="button"
            class="kind-tab"
            :class="{ active: activeKind === 'all' }"
            :aria-pressed="activeKind === 'all'"
            @click="selectKind('all')"
          >
            <span>全部事项</span>
            <span class="kind-cnt t-num">{{ kindCounts.all }}</span>
          </button>
          <button
            type="button"
            class="kind-tab"
            :class="{ active: activeKind === 'todo' }"
            :aria-pressed="activeKind === 'todo'"
            @click="selectKind('todo')"
          >
            <span>普通待办</span>
            <span class="kind-cnt t-num">{{ kindCounts.todo }}</span>
          </button>
          <button
            type="button"
            class="kind-tab"
            :class="{ active: activeKind === 'short_remediation' }"
            :aria-pressed="activeKind === 'short_remediation'"
            @click="selectKind('short_remediation')"
          >
            <span>短期整改</span>
            <span class="kind-cnt t-num">{{ kindCounts.short_remediation }}</span>
          </button>
          <button
            type="button"
            class="kind-tab"
            :class="{ active: activeKind === 'long_remediation' }"
            :aria-pressed="activeKind === 'long_remediation'"
            @click="selectKind('long_remediation')"
          >
            <span>长期整改</span>
            <span class="kind-cnt t-num">{{ kindCounts.long_remediation }}</span>
          </button>
        </div>

        <div class="kind-bar-right">
          <span v-if="activeScope === 'all'" class="tag tag-processing">
            全站事项
          </span>
          <div class="tabs-pill archive-scope-pill" role="group" aria-label="项目归档状态">
            <button
              type="button"
              class="tab team-pill-btn"
              :class="{ active: !archivedOnly }"
              :aria-pressed="!archivedOnly"
              @click="setArchivedMode(false)"
            >
              在办项目
            </button>
            <button
              type="button"
              class="tab team-pill-btn"
              :class="{ active: archivedOnly }"
              :aria-pressed="archivedOnly"
              @click="setArchivedMode(true)"
            >
              仅看归档项目
            </button>
          </div>
        </div>
      </div>

      <!-- 状态 / 紧迫度快捷筛选胶囊 + 收起式任务日期筛选 -->
      <div class="quick-filter-row">
        <div class="chip-group" role="group" aria-label="快捷状态筛选">
          <button
            type="button"
            class="chip"
            :class="{ active: quickFilter === 'all' }"
            :aria-pressed="quickFilter === 'all'"
            @click="selectQuickFilter('all')"
          >
            <span>全部</span>
            <span class="cnt">{{ capsuleCounts.all }}</span>
          </button>

          <button
            type="button"
            class="chip"
            :class="{ active: quickFilter === 'pending' }"
            :aria-pressed="quickFilter === 'pending'"
            @click="selectQuickFilter('pending')"
          >
            <span>待处理</span>
            <span class="cnt">{{ capsuleCounts.pending }}</span>
          </button>

          <button
            v-if="quickFilter === 'today' || capsuleCounts.today > 0"
            type="button"
            class="chip"
            :class="{ active: quickFilter === 'today' }"
            :aria-pressed="quickFilter === 'today'"
            @click="selectQuickFilter('today')"
          >
            <span>今天到期</span>
            <span class="cnt">{{ capsuleCounts.today }}</span>
          </button>

          <button
            type="button"
            class="chip"
            :class="{ active: quickFilter === 'due_soon' }"
            :aria-pressed="quickFilter === 'due_soon'"
            title="今天及未来 3 天内到期且未完成的事项"
            @click="selectQuickFilter('due_soon')"
          >
            <span>即将到期</span>
            <span class="cnt">{{ capsuleCounts.due_soon }}</span>
          </button>

          <button
            type="button"
            class="chip"
            :class="{ active: quickFilter === 'overdue' }"
            :aria-pressed="quickFilter === 'overdue'"
            @click="selectQuickFilter('overdue')"
          >
            <span>已逾期</span>
            <span class="cnt">{{ capsuleCounts.overdue }}</span>
          </button>

          <button
            type="button"
            class="chip"
            :class="{ active: quickFilter === 'blocked' }"
            :aria-pressed="quickFilter === 'blocked'"
            @click="selectQuickFilter('blocked')"
          >
            <span>阻塞</span>
            <span class="cnt">{{ capsuleCounts.blocked }}</span>
          </button>

          <button
            v-if="quickFilter === 'jira_error' || capsuleCounts.jira_error > 0"
            type="button"
            class="chip"
            :class="{ active: quickFilter === 'jira_error' }"
            :aria-pressed="quickFilter === 'jira_error'"
            @click="selectQuickFilter('jira_error')"
          >
            <span>Jira 异常</span>
            <span class="cnt">{{ capsuleCounts.jira_error }}</span>
          </button>

          <button
            type="button"
            class="chip"
            :class="{ active: quickFilter === 'done' }"
            :aria-pressed="quickFilter === 'done'"
            @click="selectQuickFilter('done')"
          >
            <span>已完成</span>
            <span class="cnt">{{ capsuleCounts.done }}</span>
          </button>

          <template v-if="savedViews.length > 0">
            <span class="t-xs t-3 saved-views-label">个人视图：</span>
            <span
              v-for="v in savedViews"
              :key="v.id"
              class="chip saved-view-chip"
              role="button"
              tabindex="0"
              @click="applySavedView(v)"
              @keydown.enter.prevent="applySavedView(v)"
              @keydown.space.prevent="applySavedView(v)"
            >
              <span>{{ v.name }}</span>
              <button
                type="button"
                class="saved-view-del"
                :aria-label="`删除视图 ${v.name}`"
                title="删除该视图"
                @click.stop="removeSavedView(v.id)"
              >
                ✕
              </button>
            </span>
          </template>
        </div>

        <div class="todo-date-filter-slot">
          <UnifiedDateFilterBar
            :model-value="dateFilter"
            label="任务日期"
            hover-popover
            popover-align="right"
            compact
            @update:model-value="onDateFilterChange"
          />
        </div>
      </div>

      <!-- 筛选栏 -->
      <form class="filter-bar compact-filter-bar" @submit.prevent="applySearch()">
        <input
          v-model="draftFilter.keyword"
          type="search"
          class="input filter-kw"
          placeholder="搜索任务 / 事件 / 系统 / 里程碑 / 项目 / 工单号"
          aria-label="搜索事项关键字"
          @input="applySearch(false)"
        />

        <div
          v-if="activeScope === 'team'"
          class="tabs-pill team-member-pill"
          role="group"
          aria-label="成员范围"
        >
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
          v-if="activeScope !== 'mine'"
          v-model="draftFilter.assignee"
          class="select filter-assignee"
          aria-label="按跟进人筛选"
          @change="applySearch()"
        >
          <option value="">全部跟进人</option>
          <option
            v-if="draftFilter.assignee && !store.selectableBusinessPeople.value.some((p) => p.id === draftFilter.assignee)"
            :value="draftFilter.assignee"
            disabled
          >
            {{ store.personName(draftFilter.assignee) }}
          </option>
          <option v-for="p in store.selectableBusinessPeople.value" :key="p.id" :value="p.id">
            {{ p.name }}
          </option>
        </select>

        <select
          v-model="draftFilter.project_id"
          class="select filter-project"
          aria-label="按所属项目筛选"
          @change="applySearch()"
        >
          <option value="">{{ activeScope === 'team' ? '全部相关项目' : '全部项目' }}</option>
          <option v-for="p in filterProjectOptions" :key="p.id" :value="p.id">
            {{ p.name }}
          </option>
        </select>

        <select
          v-model="draftFilter.status"
          class="select filter-status"
          aria-label="按具体状态筛选"
          @change="applySearch()"
        >
          <option value="">细分状态</option>
          <option value="open">未开始</option>
          <option value="doing">进行中</option>
          <option value="done">已完成</option>
        </select>

        <select
          v-model="draftFilter.priority"
          class="select filter-priority"
          aria-label="按优先级筛选"
          @change="applySearch()"
        >
          <option value="">全部优先级</option>
          <option value="urgent">紧急</option>
          <option value="high">高</option>
          <option value="medium">中</option>
          <option value="low">低</option>
        </select>

        <button type="submit" class="btn btn-primary">查询</button>
        <button type="button" class="btn" @click="resetFilters">重置</button>
        <span class="t-xs t-3 filter-total t-num">共 {{ filteredTotal }} 条</span>
      </form>
    </section>

    <!-- 同身份刷新失败提示条（保留上次成功结果） -->
    <div v-if="refreshError && !initialLoadError" class="refresh-warn-banner mb-3" role="alert">
      <span>
        ⚠ 刷新最新待办失败，当前展示上次加载结果（{{ refreshError }}）
      </span>
      <button
        type="button"
        class="btn btn-sm"
        :disabled="loading || refreshing"
        @click="retryLoad"
      >
        {{ refreshing ? '刷新中…' : '重试刷新' }}
      </button>
    </div>

    <!-- 统一事项总表 -->
    <div class="panel todo-panel">
      <div v-if="loading || projectLoading" class="todo-skeleton">
        <div class="skeleton" style="width: 40%" />
        <div class="skeleton" style="width: 90%" />
        <div class="skeleton" style="width: 80%" />
        <div class="skeleton" style="width: 65%" />
      </div>

      <div v-else-if="initialLoadError || projectError" class="empty load-error-card" role="alert">
        <div class="ico load-error-ico">!</div>
        <h3 class="t-h3 mb-2">待办事项加载失败</h3>
        <p class="t-2">{{ initialLoadError || projectError }}</p>
        <button type="button" class="btn btn-primary" @click="retryLoad">
          重试
        </button>
      </div>

      <div v-else-if="filteredTodos.length === 0" class="empty">
        <div class="ico">☑</div>
        <p v-if="archivedOnly && !appliedFilter.keyword && activeKind === 'all'">
          暂无归档项目事项
        </p>
        <p v-else-if="activeScope === 'mine' && !hasAnyFilter">
          暂无未完成事项
        </p>
        <p v-else-if="activeScope === 'team' && !hasAnyFilter">
          团队暂无未完成事项
        </p>
        <p v-else-if="quickFilter==='jira_error'" role="status">当前筛选范围内没有异常的 Jira 待办</p>
        <p v-else>没有符合筛选条件的事项</p>
        <button v-if="hasAnyFilter" type="button" class="btn btn-sm" @click="resetFilters">
          重置全部筛选
        </button>
      </div>

      <div v-else class="table-wrap">
        <table class="table todo-table">
          <thead>
            <tr>
              <th scope="col" class="col-check">
                <input
                  type="checkbox"
                  :checked="isPageAllSelected"
                  :disabled="pageSelectableTodos.length === 0"
                  aria-label="全选本页可批量操作的普通待办"
                  title="全选本页可批量操作的普通待办（整改事项不支持批量勾选）"
                  @change="toggleSelectAllPage(($event.target as HTMLInputElement).checked)"
                />
              </th>
              <th scope="col" class="col-todo">任务名称</th>
              <th scope="col" class="col-project col-compact-hide">所属项目</th>
              <th scope="col" class="col-kind col-compact-hide">类型</th>
              <th scope="col" class="col-assignee col-compact-hide">跟进人</th>
              <th scope="col" class="col-date col-compact-hide">截止日期</th>
              <th scope="col" class="col-status col-compact-hide">状态</th>
              <th scope="col" class="col-jira">Jira 状态</th>
              <th scope="col" class="col-op">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="t in pagedTodos"
              :key="itemKey(t)"
              :class="{
                selected: isOrdinaryTodo(t) && selectedIds.has(t.id),
                'done-row': t.status === 'done'
              }"
            >
              <td class="col-check">
                <input
                  type="checkbox"
                  :checked="isOrdinaryTodo(t) && selectedIds.has(t.id)"
                  :disabled="!canSelectRow(t)"
                  :aria-label="`选择 ${t.title}`"
                  :title="rowCheckboxTip(t)"
                  @change="toggleSelectRow(t, ($event.target as HTMLInputElement).checked)"
                />
              </td>

              <td class="col-todo">
                <div class="todo-title-row">
                  <RouterLink
                    :to="projectDetailLocationForItem(t)"
                    class="todo-title-link"
                    :class="{ 'is-done': t.status === 'done' }"
                  >
                    {{ t.title }}
                  </RouterLink>
                  <span
                    v-if="t.priority === 'urgent' || t.priority === 'high'"
                    class="tag prio-inline-tag"
                    :class="priorityTagClass(t.priority)"
                  >
                    {{ priorityLabel(t.priority) }}
                  </span>
                </div>
                <div class="todo-sub">
                  <span>{{ itemSubTitle(t) }}</span>
                  <span
                    v-if="!isOrdinaryTodo(t) && t.system?.trim()"
                    class="tag tag-default todo-sys-tag"
                    :title="`所属系统：${t.system.trim()}`"
                  >
                    {{ t.system.trim() }}
                  </span>
                  <span
                    v-if="t.priority !== 'urgent' && t.priority !== 'high'"
                    class="todo-prio-text"
                  >
                    · 优先级{{ priorityLabel(t.priority) }}
                  </span>
                  <span v-if="t.block_reason" class="todo-block-note">
                    · 阻塞：{{ t.block_reason }}
                  </span>
                </div>
                <div
                  v-if="isOrdinaryTodo(t) && getFilledExtendedFields(t).length > 0"
                  class="todo-ext-wrap"
                >
                  <button
                    type="button"
                    class="todo-ext-trigger"
                    :aria-expanded="isTodoExtExpanded(t.id)"
                    @click="toggleTodoExt(t.id)"
                  >
                    <span class="todo-ext-badges">
                      <span
                        v-for="ef in getFilledExtendedFields(t)"
                        :key="ef.key"
                        class="todo-ext-badge"
                      >
                        {{ ef.shortLabel }}
                      </span>
                    </span>
                    <span v-if="!isTodoExtExpanded(t.id)" class="todo-ext-preview ellipsis">
                      {{ getFilledExtendedFields(t)[0]?.value }}
                    </span>
                    <span class="todo-ext-chevron">
                      {{ isTodoExtExpanded(t.id) ? '收起 ▾' : '详情 ▸' }}
                    </span>
                  </button>
                  <div v-if="isTodoExtExpanded(t.id)" class="todo-ext-card">
                    <div
                      v-for="ef in getFilledExtendedFields(t)"
                      :key="ef.key"
                      class="todo-ext-item"
                    >
                      <span class="todo-ext-lbl">{{ ef.label }}</span>
                      <div class="todo-ext-val">{{ ef.value }}</div>
                    </div>
                  </div>
                </div>
                <div class="todo-compact-meta">
                  <RouterLink
                    :to="projectDetailLocationForItem(t)"
                    class="compact-project-link"
                  >
                    {{ projectDisplayName(t) }}
                  </RouterLink>
                  <span
                    v-if="sharedProjectsExtraCount(t) > 0"
                    class="tag tag-processing"
                    :title="sharedProjectsTooltip(t)"
                  >
                    +{{ sharedProjectsExtraCount(t) }} 关联
                  </span>
                  <span class="tag" :class="KIND_META[t.item_kind].cls">
                    {{ KIND_META[t.item_kind].label }}
                  </span>
                  <span>{{ assigneeDisplayName(t) }}</span>
                  <span
                    class="t-num"
                    :class="{
                      'overdue-date': isItemOverdue(t),
                      'due-soon-date': !isItemOverdue(t) && isItemDueSoon(t)
                    }"
                  >
                    {{ shortDate(effectiveDueDate(t)) }}
                  </span>
                  <span class="tag" :class="todoStatusMeta(t).cls">
                    {{ todoStatusMeta(t).label }}
                  </span>
                  <span
                    v-if="isItemOverdue(t) && isItemBlocked(t)"
                    class="tag tag-warning"
                  >
                    阻塞
                  </span>
                </div>
              </td>

              <td class="col-project col-compact-hide">
                <div class="project-cell-wrap">
                  <RouterLink
                    :to="projectDetailLocationForItem(t)"
                    class="link project-cell-link"
                    :title="projectDisplayName(t)"
                  >
                    {{ projectDisplayName(t) }}
                  </RouterLink>
                  <span
                    v-if="sharedProjectsExtraCount(t) > 0"
                    class="tag tag-processing shared-proj-badge t-num"
                    :title="sharedProjectsTooltip(t)"
                  >
                    +{{ sharedProjectsExtraCount(t) }}
                  </span>
                </div>
              </td>

              <td class="col-kind col-compact-hide">
                <span class="tag" :class="KIND_META[t.item_kind].cls">
                  {{ KIND_META[t.item_kind].label }}
                </span>
              </td>

              <td class="col-assignee col-compact-hide">
                <span class="ellipsis assignee-text" :title="assigneeDisplayName(t)">
                  {{ assigneeDisplayName(t) }}
                </span>
              </td>

              <td
                class="col-date col-compact-hide t-num t-sm"
                :class="{
                  'overdue-date': isItemOverdue(t),
                  'due-soon-date': !isItemOverdue(t) && isItemDueSoon(t)
                }"
              >
                {{ shortDate(effectiveDueDate(t)) }}
              </td>

              <td class="col-status col-compact-hide">
                <div class="status-cell-tags">
                  <span class="tag" :class="todoStatusMeta(t).cls">
                    {{ todoStatusMeta(t).label }}
                  </span>
                  <span
                    v-if="isItemOverdue(t) && isItemBlocked(t)"
                    class="tag tag-warning"
                    :title="`阻塞原因：${t.block_reason}`"
                  >
                    阻塞
                  </span>
                </div>
              </td>

              <td class="col-jira">
                <template v-if="canInlineCreateItemJira(t)">
                  <button
                    type="button"
                    class="btn btn-sm inline-jira-btn"
                    :disabled="isItemBusy(t) || jiraModalOpen"
                    @click="openSingleJira(t)"
                  >
                    转 Jira
                  </button>
                </template>
                <template v-else>
                  <JiraVerificationAction
                    v-if="isOrdinaryTodo(t) && !archivedOnly && needsVerification(t)" inline
                    :todo="t" :project="projectMap.get(t.project_id)"
                    :busy="isItemBusy(t) || jiraModalOpen" @resolved="onJiraVerified(t.project_id, $event.state === 'queued')" @refresh="loadData(true)"
                  />
                  <div v-else class="jira-cell-row">
                    <JiraStatus :item="t" />
                    <button
                      v-if="canRetryItemJira(t)"
                      type="button"
                      class="btn btn-sm inline-jira-retry"
                      :disabled="isItemBusy(t)"
                      @click="handleRetryJira(t)"
                    >
                      重试
                    </button>
                  </div>
                </template>
              </td>

              <td class="col-op">
                <div class="op-actions">
                  <!-- 普通待办操作 -->
                  <template v-if="isOrdinaryTodo(t)">
                    <template v-if="isLockedEventsGroupDoneTodo(t)">
                      <button
                        type="button"
                        class="op-link-btn"
                        @click="openHistoryDetail(t)"
                      >
                        历史详情
                      </button>
                    </template>
                    <template v-else-if="canCompleteOrdinaryTodo(t) || canOperateOrdinaryTodo(t)">
                      <template v-if="t.status !== 'done'">
                        <button
                          v-if="canCompleteOrdinaryTodo(t)"
                          type="button"
                          class="op-link-btn"
                          :disabled="isItemBusy(t)"
                          @click="handleCompleteOrdinary(t)"
                        >
                          完成
                        </button>
                        <template v-if="canOperateOrdinaryTodo(t)">
                          <button
                            v-if="t.block_reason"
                            type="button"
                            class="op-link-btn"
                            :disabled="isItemBusy(t)"
                            @click="handleUnblock(t)"
                          >
                            解除阻塞
                          </button>
                          <button
                            v-else
                            type="button"
                            class="op-link-btn"
                            :disabled="isItemBusy(t)"
                            @click="openSingleBlock(t)"
                          >
                            标阻塞
                          </button>
                          <button
                            type="button"
                            class="op-link-btn"
                            @click="openEditTodo(t)"
                          >
                            编辑
                          </button>
                        </template>
                      </template>
                      <template v-else>
                        <button
                          v-if="canReopenOrdinaryTodo(t)"
                          type="button"
                          class="op-link-btn"
                          :disabled="isItemBusy(t)"
                          @click="handleReopenOrdinary(t)"
                        >
                          取消完成
                        </button>
                        <button
                          v-if="canOperateOrdinaryTodo(t)"
                          type="button"
                          class="op-link-btn"
                          @click="openEditTodo(t)"
                        >
                          编辑
                        </button>
                      </template>
                    </template>
                    <span v-else class="readonly-hint">只读</span>
                  </template>

                  <!-- 短期整改 / 长期整改操作 -->
                  <template v-else>
                    <button
                      v-if="canToggleRemediation(t)"
                      type="button"
                      class="op-link-btn"
                      :disabled="isItemBusy(t)"
                      @click="handleToggleRemediation(t)"
                    >
                      {{ t.status === 'done' ? '重开' : '完成' }}
                    </button>
                    <RouterLink
                      :to="projectDetailLocationForItem(t)"
                      class="link"
                    >
                      进入事件整改
                    </RouterLink>
                  </template>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 分页 -->
    <CompactPagination
      v-if="!loading && !initialLoadError && filteredTodos.length > 0"
      v-model:page="page"
      v-model:page-size="pageSize"
      :total="filteredTotal"
      :page-sizes="[20, 50]"
      :hide-single-page="false"
      unit="条"
      class="todo-pagination"
    />

    <!-- 底部批量操作条（仅针对已选普通待办） -->
    <div v-if="selectedTodos.length > 0" class="batch-bar">
      <span class="t-sm t-2">
        已选 <b class="t-primary t-num">{{ selectedTodos.length }}</b> 条普通待办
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
      <span v-else class="t-xs t-3 batch-jira-hint">所选普通待办均已关联 Jira 或无建单权限</span>
    </div>

    <!-- 编辑普通待办抽屉 -->
    <TodoFormDrawer
      :open="editDrawer.open"
      :todo="editDrawer.todo"
      :project="editingProject"
      :milestones="editingMilestones"
      @close="editDrawer.open = false"
      @saved="loadData(true)"
      @saved-and-jira="handleSavedAndJira"
    />

    <!-- 已切入事件维护项目的历史已完成普通待办只读详情弹窗 -->
    <AppModal
      :open="historyModal.open && Boolean(historyModal.item)"
      title="历史待办详情"
      width="560px"
      @close="closeHistoryDetail"
    >
      <div v-if="historyModal.item" class="history-detail-body">
        <div class="history-readonly-notice">
          所属项目已转入事件维护，历史已完成普通待办仅供只读查阅
        </div>

        <div class="history-title">{{ historyModal.item.title }}</div>

        <dl class="history-meta-grid">
          <div class="history-meta-row">
            <dt>所属项目</dt>
            <dd>
              <RouterLink
                :to="projectDetailLocationForItem(historyModal.item)"
                class="link"
                @click="closeHistoryDetail"
              >
                {{ projectDisplayName(historyModal.item) }}
              </RouterLink>
              <span class="t-xs t-3">（{{ itemSubTitle(historyModal.item) }}）</span>
            </dd>
          </div>
          <div class="history-meta-row">
            <dt>原跟进人</dt>
            <dd>{{ assigneeDisplayName(historyModal.item) }}</dd>
          </div>
          <div class="history-meta-row">
            <dt>优先级 / 状态</dt>
            <dd class="flex items-center gap-2">
              <span class="tag" :class="priorityTagClass(historyModal.item.priority)">
                {{ priorityLabel(historyModal.item.priority) }}
              </span>
              <span class="tag tag-success">已完成</span>
            </dd>
          </div>
          <div class="history-meta-row">
            <dt>计划起止时间</dt>
            <dd class="t-num">
              {{ shortDate(historyModal.item.start_date) }} 至
              {{ shortDate(effectiveDueDate(historyModal.item)) }}
            </dd>
          </div>
          <div class="history-meta-row">
            <dt>完成时间</dt>
            <dd class="t-num">{{ formatDateTime(historyModal.item.completed_at) }}</dd>
          </div>
          <div class="history-meta-row">
            <dt>Jira 工单</dt>
            <dd>
              <JiraStatus :item="historyModal.item" />
            </dd>
          </div>
          <div class="history-meta-row is-full">
            <dt>任务描述</dt>
            <dd class="history-desc-box">{{ historyModal.item.description || '无描述' }}</dd>
          </div>
          <div
            v-for="ef in getFilledExtendedFields(historyModal.item)"
            :key="ef.key"
            class="history-meta-row is-full"
          >
            <dt>{{ ef.label }}</dt>
            <dd class="history-desc-box">{{ ef.value }}</dd>
          </div>
        </dl>
      </div>
      <template #footer>
        <RouterLink
          v-if="historyModal.item"
          :to="projectDetailLocationForItem(historyModal.item)"
          class="btn"
          @click="closeHistoryDetail"
        >
          前往项目概览
        </RouterLink>
        <button type="button" class="btn btn-primary" @click="closeHistoryDetail">关闭</button>
      </template>
    </AppModal>

    <!-- 标记阻塞弹窗（普通待办单条或批量） -->
    <AppModal
      :open="blockModal.open"
      :title="
        blockModal.todos.length > 1
          ? `批量标记阻塞 (${blockModal.todos.length} 条)`
          : '标记阻塞'
      "
      width="520px"
      :dismissible="!blockModal.submitting"
      @close="!blockModal.submitting && (blockModal.open = false)"
    >
      <div class="form-item modal-form-last">
        <div
          v-if="blockModal.review && blockModal.todos.length"
          class="t-sm mb-3"
          style="max-height: 140px; overflow: auto; overflow-wrap: anywhere"
        >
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
          placeholder="如：我名下整改"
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

    <!-- 导入普通待办 Excel 弹窗 -->
    <TodoExcelImportModal
      :open="importModalOpen"
      @close="importModalOpen = false"
      @imported="onExcelImported"
    />

    <!-- 转 Jira 弹窗（兼容普通待办单条/批量 + 事件整改任务单条） -->
    <JiraSyncModal
      :open="jiraModalOpen"
      :todos="singleJiraTodo ? [singleJiraTodo] : selectedJiraTodos"
      :open-only="!singleJiraTodo"
      :remediation="jiraModalRemediation"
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
  margin-bottom: var(--sp-3);
}
.page-hd-title {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.page-hd-actions {
  flex-wrap: wrap;
}

/* 顶部紧凑双视角卡片（参考 OPS桌面优化方案.html .pair > .card） */
.scope-cards {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-4);
  align-items: start;
}
.scope-card {
  display: block;
  width: 100%;
  min-width: 0;
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-1);
  text-align: left;
  cursor: pointer;
  transition:
    border-color 0.14s ease,
    box-shadow 0.14s ease,
    background-color 0.14s ease,
    transform 0.12s ease;
}
.scope-card:hover {
  border-color: var(--primary-border);
  box-shadow: var(--shadow-2);
}
.scope-card:active {
  transform: translateY(1px);
}
.scope-card[aria-pressed='true'],
.scope-card.active {
  border-color: var(--primary);
  box-shadow: 0 0 0 1px var(--primary), var(--shadow-1);
  background: linear-gradient(180deg, var(--primary-bg) 0%, var(--bg-card) 72%);
}
.scope-card:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}
.scope-card-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  width: 100%;
}
.scope-card-title-wrap {
  display: block;
  min-width: 0;
}
.scope-card-title {
  display: block;
  font-size: var(--fs-h3);
  font-weight: 600;
  line-height: 1.35;
  color: var(--text-1);
}
.scope-card-sub {
  display: block;
  font-size: var(--fs-xs);
  color: var(--text-3);
  font-weight: 400;
  margin-top: 2px;
}
.scope-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px var(--sp-2);
  border-radius: var(--radius);
  background: var(--primary-bg);
  color: var(--info-text);
  font-size: var(--fs-xs);
  font-weight: 500;
  white-space: nowrap;
  flex-shrink: 0;
}
.scope-chevron {
  font-size: var(--fs-h2);
  line-height: 1;
  color: var(--text-3);
  flex-shrink: 0;
}
.scope-metrics {
  display: grid;
  width: 100%;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  border-top: 1px solid var(--border-2);
  margin-top: var(--sp-3);
  padding-top: var(--sp-3);
}
.scope-metric {
  display: block;
  text-align: center;
  border-inline-start: 1px solid var(--border-2);
  padding-inline: var(--sp-1);
  min-width: 0;
}
.scope-metric:first-child {
  border-inline-start: 0;
}
.scope-metric-val {
  display: block;
  font-size: var(--fs-h2);
  font-weight: 600;
  line-height: 1.2;
}
.scope-metric-lbl {
  display: block;
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: 2px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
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

/* 统一筛选与快捷视图工具栏（与项目页风格一致） */
.todo-toolbar-surface {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: var(--sp-3) var(--sp-4);
  box-shadow: var(--shadow-1);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

/* 事项类型切换条 */
.kind-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-3);
}
.kind-tabs {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  padding: 3px;
  border: 1px solid var(--border-2);
  border-radius: var(--radius);
  background: var(--bg-page);
}
.kind-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: var(--ctl-sm);
  padding: 4px var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--radius);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-sm);
  font-weight: 500;
  cursor: pointer;
  transition:
    background-color 0.14s ease,
    color 0.14s ease,
    box-shadow 0.14s ease,
    border-color 0.14s ease;
}
.kind-tab:hover:not(.active) {
  color: var(--primary);
  background: var(--bg-hover);
}
.kind-tab.active,
.kind-tab[aria-pressed='true'] {
  background: var(--primary-bg);
  border-color: var(--primary-border);
  color: var(--primary);
  font-weight: 600;
}
.kind-cnt {
  font-size: var(--fs-xs);
  padding: 1px 6px;
  border-radius: var(--radius-full);
  background: var(--fill-muted);
  color: var(--text-2);
}
.kind-tab.active .kind-cnt,
.kind-tab[aria-pressed='true'] .kind-cnt {
  background: var(--bg-card);
  color: var(--primary);
}
.kind-bar-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}
.archive-scope-pill {
  min-height: var(--ctl-sm);
  align-items: center;
}

.saved-views-label {
  margin-left: var(--sp-2);
}
.saved-view-chip {
  padding-right: var(--sp-2);
}
.saved-view-del {
  border: 0;
  background: transparent;
  color: var(--text-3);
  font-size: var(--fs-xs);
  line-height: 1;
  padding: 2px;
  cursor: pointer;
  border-radius: var(--radius-sm);
}
.saved-view-del:hover {
  color: var(--error);
}

/* 状态快捷筛选 + 收起式日期筛选对齐行 */
.quick-filter-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-3);
}
.quick-filter-row .chip-group {
  flex: 1 1 auto;
  min-width: 0;
}
.todo-date-filter-slot {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  min-height: clamp(30px, 1.65rem + 0.3vw, 42px);
}

/* 紧凑筛选工具栏 */
.compact-filter-bar {
  gap: var(--sp-2);
  margin-bottom: 0;
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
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
.compact-filter-bar .filter-kw {
  width: clamp(190px, 16vw, 290px);
}
.compact-filter-bar .filter-assignee {
  width: clamp(116px, 9vw, 168px);
}
.compact-filter-bar .filter-project {
  width: clamp(140px, 11vw, 224px);
}
.compact-filter-bar .filter-status {
  width: clamp(106px, 8vw, 148px);
}
.compact-filter-bar .filter-priority {
  width: clamp(112px, 8.5vw, 154px);
}
.filter-total {
  margin-left: auto;
  white-space: nowrap;
}

.refresh-warn-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-2) var(--sp-4);
  border-radius: var(--radius);
  border: 1px solid var(--warning-border);
  background: var(--warning-bg);
  color: var(--warning-text);
  font-size: var(--fs-sm);
}

.load-error-card .load-error-ico {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  border-radius: var(--radius-full);
  background: var(--error-bg);
  color: var(--error-text);
  font-size: var(--fs-h2);
  font-weight: 700;
  opacity: 1;
}

/* 表格紧凑排布 */
.todo-panel {
  padding: 0;
  overflow: hidden;
  border: 1px solid var(--border);
  box-shadow: var(--shadow-1);
}
.todo-skeleton {
  padding: var(--sp-6);
}
.todo-table th,
.todo-table td {
  padding: 10px var(--sp-3);
  font-size: var(--fs-sm);
  vertical-align: middle;
}
.todo-table .col-check {
  width: 38px;
  padding-inline: var(--sp-3) var(--sp-1);
}
.todo-table .col-todo {
  min-width: 220px;
  word-break: break-word;
  overflow-wrap: anywhere;
}
.todo-table .col-project {
  width: clamp(148px, 13%, 220px);
}
.todo-table .col-kind {
  width: 92px;
  white-space: nowrap;
}
.todo-table .col-assignee {
  width: clamp(86px, 8%, 126px);
  white-space: nowrap;
}
.todo-table .col-date {
  width: 104px;
  white-space: nowrap;
}
.todo-table .col-status {
  width: clamp(84px, 8%, 128px);
  white-space: nowrap;
}
.todo-table .col-jira {
  width: clamp(136px, 12%, 210px);
}
.todo-table .col-op {
  width: clamp(136px, 12%, 204px);
}

.todo-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.todo-title-link {
  color: var(--text-1);
  font-weight: 500;
  font-size: var(--fs-body);
  line-height: 1.4;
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
.prio-inline-tag {
  flex-shrink: 0;
}
.todo-sub {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px 6px;
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: 3px;
  line-height: 1.4;
  overflow-wrap: anywhere;
}
.todo-sys-tag {
  display: inline-block;
  min-height: 0;
  padding: 1px 6px;
  line-height: 1.35;
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex-shrink: 0;
}
.todo-prio-text {
  color: var(--text-3);
}
.todo-block-note {
  color: var(--warning-text);
}
.todo-ext-wrap {
  margin-top: 4px;
}
.todo-ext-trigger {
  appearance: none;
  border: 1px solid var(--border);
  background: var(--bg-subtle, #f8fafc);
  border-radius: var(--radius-sm);
  padding: 2px 8px;
  max-width: 100%;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-xs);
  color: var(--text-2);
  cursor: pointer;
  transition: border-color 0.14s ease, background-color 0.14s ease;
}
.todo-ext-trigger:hover {
  border-color: var(--primary-border);
  background: var(--primary-bg);
}
.todo-ext-badges {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  flex-shrink: 0;
}
.todo-ext-badge {
  padding: 0 5px;
  border-radius: var(--radius-sm);
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--primary);
  font-weight: 500;
  line-height: 1.4;
}
.todo-ext-preview {
  max-width: 280px;
  color: var(--text-2);
}
.todo-ext-chevron {
  color: var(--primary);
  white-space: nowrap;
  flex-shrink: 0;
}
.todo-ext-card {
  margin-top: 6px;
  padding: 8px 10px;
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background: var(--bg-subtle, #f8fafc);
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 12px;
}
.todo-ext-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.todo-ext-lbl {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-2);
}
.todo-ext-val {
  font-size: var(--fs-xs);
  color: var(--text-1);
  line-height: 1.45;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
@media (max-width: 900px) {
  .todo-ext-card {
    grid-template-columns: 1fr;
  }
}
.project-cell-wrap {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
}
.project-cell-link {
  min-width: 0;
  white-space: normal;
  overflow-wrap: anywhere;
}
.table .project-cell-link { margin-right: 0; }
.shared-proj-badge {
  flex-shrink: 0;
  padding-inline: 5px;
}
.assignee-text {
  display: block;
  max-width: 100%;
}
.status-cell-tags {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}
.overdue-date {
  color: var(--error-text);
  font-weight: 600;
}
.due-soon-date {
  color: var(--warning-text);
  font-weight: 500;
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
  gap: 6px;
  flex-wrap: wrap;
}
.inline-jira-retry {
  min-height: var(--ctl-xs);
  height: auto;
  padding: 0.12em var(--sp-2);
}
.op-actions {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--sp-2);
}
.op-actions .link {
  margin-right: 0;
}
.op-link-btn {
  border: 0;
  background: transparent;
  padding: 0;
  color: var(--primary);
  font-size: inherit;
  cursor: pointer;
  white-space: nowrap;
}
.op-link-btn:hover:not(:disabled) {
  text-decoration: underline;
}
.op-link-btn:disabled {
  color: var(--text-4);
  cursor: not-allowed;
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
.history-detail-body {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}
.history-readonly-notice {
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--info-text);
  font-size: var(--fs-xs);
}
.history-title {
  font-size: var(--fs-h3);
  font-weight: 600;
  color: var(--text-1);
  overflow-wrap: anywhere;
}
.history-meta-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-2) var(--sp-4);
  font-size: var(--fs-sm);
}
.history-meta-row {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.history-meta-row.is-full {
  grid-column: 1 / -1;
}
.history-meta-row dt {
  font-size: var(--fs-xs);
  color: var(--text-3);
}
.history-meta-row dd {
  color: var(--text-1);
  overflow-wrap: anywhere;
}
.history-desc-box {
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  white-space: pre-wrap;
  max-height: 160px;
  overflow-y: auto;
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

@container (max-width: 1060px) {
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
    width: 32px;
    padding-inline: var(--sp-2) var(--sp-1);
  }
  .todo-table .col-todo { min-width: 0; }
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

@media (max-width: 768px) {
  .quick-filter-row {
    flex-wrap: wrap;
  }
  .todo-date-filter-slot {
    margin-left: auto;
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
