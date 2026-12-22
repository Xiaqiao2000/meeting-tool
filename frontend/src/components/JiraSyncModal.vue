<script setup lang="ts">
import ResponsiveTable from '@/components/ResponsiveTable.vue'
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { computed, nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
import AppModal from './AppModal.vue'
import AiWritingPanel from './AiWritingPanel.vue'
import JiraSystemPicker from './JiraSystemPicker.vue'
import CompactPagination from './CompactPagination.vue'
import { api, ApiError } from '@/api/client'
import type { EventRemediationTask, JiraCreateOptions, JiraSubmitResultItem, JiraTodo, Meeting, WritingGenerateResponse } from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { useJiraGatewayOptions } from '@/composables/useJiraGatewayOptions'
import { useAppStore } from '@/stores/app'
import JiraStatus from '@/components/JiraStatus.vue'
import { jiraAssigneeText, jiraReadFailed, jiraStatusText, priorityLabel, priorityTagClass, shortDate, syncStateMeta } from '@/utils/format'
import {
  EVENT_DEFAULT_CATEGORY,
  EVENT_DEFAULT_PROJECT_KEY,
  JIRA_DATE_FIELDS,
  JIRA_DATE_LABELS,
  JIRA_DATE_RANGE_ERROR,
  isTodoJiraUnlinked,
  normalizeEventSystemText,
  validateJiraGatewayRow,
  type EventJiraSystemResolution,
  type JiraDateField,
  type JiraGatewayField,
  type JiraGatewayFieldErrors
} from '@/utils/jiraActions'

type RowField = JiraGatewayField
type RowFieldErrors = JiraGatewayFieldErrors
const dateLabels = JIRA_DATE_LABELS
type DateField = JiraDateField
const dateFields = JIRA_DATE_FIELDS
type RowDraft = JiraCreateOptions & Record<DateField, string>
const rangeError = JIRA_DATE_RANGE_ERROR

const props = defineProps<{
  open: boolean
  todos: JiraTodo[]
  openOnly?: boolean
  meeting?: Meeting | null
  remediation?: {
    projectId: number
    eventId: number
    taskId: number
    version: number
    canRetry: boolean
    eventSystem?: string
    jiraCreateConfigured?: boolean
  }
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'updated'): void
}>()

const store = useAppStore()
const submitting = ref(false)
const submittedOnce = ref(false)
const polling = ref(false)

// Freeze batch IDs & initial JiraTodo objects on modal open so parent selection updates never empty this table
const frozenBatch = ref<JiraTodo[]>([])
// Bind delegated rows to the meeting at open. A later route change cannot retarget the dialog.
const delegated = ref<{ meetingId: number; ids: number[] } | null>(null)
const authorizationExpired = computed(() => {
  const scope = delegated.value
  if (!scope || !props.open) return false
  return props.meeting?.id !== scope.meetingId ||
    frozenBatch.value.some(t => !store.isLiveHostOfMeeting(props.meeting, t.project_id))
})

watch(authorizationExpired, expired => {
  if (expired) {
    store.toast('会议代建权限已失效，请重新打开待办', 'info')
    emit('close')
  }
})
const results = ref<Record<number, JiraSubmitResultItem>>({})
const draft = ref<Record<number, RowDraft>>({})
const userEditedProjectKey = ref<Record<number, boolean>>({})
const jiraOpts = useJiraGatewayOptions()
const {
  systems,
  catalogState,
  categories,
  defaultProjectKey,
  createUrlConfigured,
  members,
  projectNames,
  loadingOptions,
  optionsError,
  catalogNoticeText
} = jiraOpts

function eventSystemOf(todo: JiraTodo): string {
  if (!isRemediationMode.value) return ''
  return normalizeEventSystemText(todo.system) || normalizeEventSystemText(props.remediation?.eventSystem)
}

function rowSystemResolution(todo: JiraTodo): EventJiraSystemResolution | null {
  if (!isRemediationMode.value) return null
  return jiraOpts.resolveEventSystem(eventSystemOf(todo))
}

function applyEventDefaultSystems() {
  if (!isRemediationMode.value) return
  const defKey = (defaultProjectKey.value || EVENT_DEFAULT_PROJECT_KEY).trim().toUpperCase()
  const defCat = categories.value.includes(EVENT_DEFAULT_CATEGORY) ? EVENT_DEFAULT_CATEGORY : ''
  for (const { todo } of displayRows.value) {
    if (!isRowGatewayEditable(todo)) continue
    const row = draft.value[todo.id]
    if (!row) continue
    if (!userEditedProjectKey.value[todo.id]) {
      row.project_key = defKey
      if (row.project_key) clearFieldError(todo.id, 'project_key')
    }
    if (!row.category && defCat) {
      row.category = defCat
      clearFieldError(todo.id, 'category')
    }
  }
}

function onProjectKeyChange(todoId: number) {
  userEditedProjectKey.value = { ...userEditedProjectKey.value, [todoId]: true }
  clearFieldError(todoId, 'project_key')
}

async function loadSystems(opened: number) {
  await jiraOpts.loadSystems(() => opened === session)
  if (opened === session) {
    applyEventDefaultSystems()
  }
}

const invalidOrigAssignee = ref<Record<number, string>>({})
const fieldErrors = ref<Record<number, RowFieldErrors>>({})
const validationSummary = ref('')
const batchCategory = ref('')
const batchCategoryId = useId()
const confirmHintId = useId()
const aiPickerId = useId()
const focusedTodoId = ref<number | null>(null)
const tableShellRef = ref<HTMLElement | null>(null)
let session = 0

function isRowGatewayEditable(todo: JiraTodo): boolean {
  return Boolean(todo.jira_gateway && unsubmittedIds.value.includes(todo.id))
}

function needsStartDate(todo: JiraTodo): boolean {
  return isRowGatewayEditable(todo) && !todo.start_date
}

function needsEndDate(todo: JiraTodo): boolean {
  return isRowGatewayEditable(todo) && !todo.end_date
}

function onDateFieldChange(todoId: number, field: DateField) {
  clearFieldError(todoId, field)
  const other = field === 'start_date' ? 'end_date' : 'start_date'
  if (fieldErrors.value[todoId]?.[other] === rangeError) clearFieldError(todoId, other)
}

function hasRowError(todoId: number): boolean {
  const errs = fieldErrors.value[todoId]
  return Boolean(errs && Object.keys(errs).length > 0)
}

function clearFieldError(todoId: number, field: RowField) {
  clearFieldErrorsBatch([todoId], field)
}

function clearFieldErrorsBatch(todoIds: number[], field: RowField) {
  if (!todoIds.length) return
  let changed = false
  const nextAll: Record<number, RowFieldErrors> = { ...fieldErrors.value }
  for (const todoId of todoIds) {
    const cur = nextAll[todoId]
    if (!cur || !cur[field]) continue
    changed = true
    const nextRow: RowFieldErrors = { ...cur }
    delete nextRow[field]
    if (Object.keys(nextRow).length === 0) {
      delete nextAll[todoId]
    } else {
      nextAll[todoId] = nextRow
    }
  }
  if (!changed) return
  fieldErrors.value = nextAll
  validationSummary.value =
    Object.keys(nextAll).length === 0 ? '' : buildValidationSummary(nextAll)
}

function buildValidationSummary(errMap: Record<number, RowFieldErrors>): string {
  const details: string[] = []
  displayRows.value.forEach(({ todo }, index) => {
    const errs = errMap[todo.id]
    if (!errs) return
    const reasons: string[] = []
    for (const field of dateFields) {
      const error = errs[field]
      if (error) reasons.push(error)
    }
    if (errs.category) reasons.push('未选择运维支持分类')
    if (errs.assignee) reasons.push('未选择有效经办人')
    if (errs.project_key) reasons.push(errs.project_key === '请选择系统ID' ? '未选择系统ID' : '系统ID格式有误')
    if (errs.estimate_hours) reasons.push('预估工时格式有误')
    if (reasons.length) {
      details.push(`第 ${index + 1} 行「${todo.title}」（${reasons.join('、')}）`)
    }
  })
  if (!details.length) return ''
  if (details.length === 1) {
    return `请先修正：${details[0]}`
  }
  return `以下 ${details.length} 条待办需完善必填项：${details.join('；')}`
}

async function loadOptions() {
  const opened = session
  if (!gatewayBatch.value) {
    // Direct creation has no system catalog or member options. Check readiness
    // for every entry point, including batches opened from the global todo list.
    loadingOptions.value = true
    optionsError.value = ''
    try {
      const result = await api.getJiraCreateOptions()
      if (opened === session) createUrlConfigured.value = result.create_url_configured
    } catch {
      if (opened === session) optionsError.value = '无法核对 Jira 直连配置'
    } finally {
      if (opened === session) loadingOptions.value = false
    }
    return
  }
  const ok = await jiraOpts.loadOptions(() => opened === session)
  if (!ok || opened !== session) return

  if (batchCategory.value && !categories.value.includes(batchCategory.value)) {
    batchCategory.value = ''
  }

  const defKey = (defaultProjectKey.value || EVENT_DEFAULT_PROJECT_KEY).trim().toUpperCase()
  const defEventCat =
    isRemediationMode.value && categories.value.includes(EVENT_DEFAULT_CATEGORY)
      ? EVENT_DEFAULT_CATEGORY
      : ''
  if (defEventCat && !batchCategory.value) {
    batchCategory.value = defEventCat
  }
  const nextInvalidOrig: Record<number, string> = {}
  for (const todo of frozenBatch.value) {
    const row = draft.value[todo.id]
    if (!row) continue
    if (!row.project_key && !userEditedProjectKey.value[todo.id]) {
      row.project_key = defKey
    }
    if (defEventCat && !row.category) {
      row.category = defEventCat
    }
    if (todo.jira_gateway && isTodoJiraUnlinked(todo)) {
      const allowed = jiraOpts.membersForProject(todo.project_id)
      if (!row.assignee || !allowed.includes(row.assignee)) {
        if (row.assignee) {
          nextInvalidOrig[todo.id] = row.assignee
        }
        row.assignee = ''
      }
    }
  }
  invalidOrigAssignee.value = nextInvalidOrig
}

const latestTodos = ref<Record<number, JiraTodo>>({})
const deletedIds = ref<Set<number>>(new Set())
const refreshingStates = ref(false)

let pollTimer: ReturnType<typeof setTimeout> | null = null
let pollInFlight = false
let pollCount = 0
const MAX_POLLS = 45

function stopPolling() {
  if (pollTimer) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
  polling.value = false
}

function isTodoInFlight(todo: JiraTodo, res?: JiraSubmitResultItem): boolean {
  if (deletedIds.value.has(todo.id)) return false
  const st = todo.sync_state || ''
  if (st === 'queued' || st === 'running' || st === 'pending') return true
  if (
    (res?.state === 'queued' || res?.state === 'pending') &&
    st !== 'synced' &&
    st !== 'failed' &&
    st !== 'uncertain' &&
    !todo.jira_key
  ) {
    return true
  }
  return false
}

const gatewayBatch = computed(() => frozenBatch.value.some((t) => t.jira_gateway))
const batchCount = computed(() => frozenBatch.value.length)
const isSingle = computed(() => frozenBatch.value.length === 1)

const displayRows = computed(() => {
  return frozenBatch.value.map((orig) => {
    const cur = latestTodos.value[orig.id] || orig
    const res = results.value[orig.id]
    return { todo: cur, res }
  })
})

const rowsPagination = useClientPagination(displayRows, 10)

const isRemediationMode = computed(() =>
  Boolean(props.remediation && props.remediation.eventId > 0)
)

const remediationEventSystem = computed(() => {
  if (!isRemediationMode.value) return ''
  const fromRows = displayRows.value
    .map(({ todo }) => normalizeEventSystemText(todo.system))
    .find(Boolean)
  return fromRows || normalizeEventSystemText(props.remediation?.eventSystem)
})

const availableDraftTodos = computed(() =>
  displayRows.value.map((r) => r.todo).filter((t) => !deletedIds.value.has(t.id))
)

const effectiveFocusedTodo = computed<JiraTodo | null>(() => {
  const pool = availableDraftTodos.value.length
    ? availableDraftTodos.value
    : displayRows.value.map((r) => r.todo)
  if (!pool.length) return null
  if (focusedTodoId.value !== null) {
    const found = pool.find((t) => t.id === focusedTodoId.value)
    if (found) return found
  }
  return pool[0] ?? null
})

watch(effectiveFocusedTodo, (cur) => {
  if (cur && focusedTodoId.value !== cur.id) {
    focusedTodoId.value = cur.id
  }
})

const aiProjectId = computed<number | null>(() => {
  if (isRemediationMode.value && props.remediation) {
    return props.remediation.projectId > 0 ? props.remediation.projectId : null
  }
  const pid = effectiveFocusedTodo.value?.project_id
  return pid && pid > 0 ? pid : null
})

const aiEventId = computed<number | null>(() => {
  if (isRemediationMode.value && props.remediation && props.remediation.eventId > 0) {
    return props.remediation.eventId
  }
  return null
})

const aiTaskId = computed<number | null>(() => {
  if (isRemediationMode.value && props.remediation) {
    const tid = effectiveFocusedTodo.value?.id || props.remediation.taskId
    return tid && tid > 0 ? tid : null
  }
  return null
})

const aiTodoId = computed<number | null>(() => {
  if (isRemediationMode.value) return null
  const tid = effectiveFocusedTodo.value?.id
  return tid && tid > 0 ? tid : null
})

const aiContextReady = computed<boolean>(() => {
  if (isRemediationMode.value) {
    return Boolean(
      aiProjectId.value &&
        aiEventId.value &&
        aiTaskId.value &&
        (!effectiveFocusedTodo.value || !deletedIds.value.has(effectiveFocusedTodo.value.id))
    )
  }
  return Boolean(
    aiProjectId.value &&
      aiTodoId.value &&
      effectiveFocusedTodo.value &&
      !deletedIds.value.has(effectiveFocusedTodo.value.id)
  )
})

const aiDisabledReason = computed<string>(() => {
  if (!displayRows.value.length) return '当前未选择待办条目'
  if (effectiveFocusedTodo.value && deletedIds.value.has(effectiveFocusedTodo.value.id)) {
    return '该条目已被删除，无法生成工单描述'
  }
  return ''
})

const descriptionDrafts = ref<Record<number, string>>({})
const descBoxOpen = ref(false)

const focusedDescription = computed<string>({
  get() {
    const cur = effectiveFocusedTodo.value
    if (!cur) return ''
    if (cur.id in descriptionDrafts.value) return descriptionDrafts.value[cur.id]
    return cur.description || ''
  },
  set(val: string) {
    const cur = effectiveFocusedTodo.value
    if (!cur) return
    descriptionDrafts.value = { ...descriptionDrafts.value, [cur.id]: val }
  }
})

function descriptionOverride(todo: JiraTodo) {
  const text = descriptionDrafts.value[todo.id]?.trim()
  return text && text !== (todo.description || '').trim() ? text : undefined
}

const focusedDescriptionModified = computed(() =>
  Boolean(effectiveFocusedTodo.value && descriptionOverride(effectiveFocusedTodo.value))
)

// 将回填绑定到打开批次及目标行，避免切换后旧生成结果写进同号任务。
const onApplyJiraDescription = computed(() => {
  const opened = session
  const id = effectiveFocusedTodo.value?.id
  return (doc: WritingGenerateResponse, done: () => void) => {
    if (!props.open || session !== opened || id !== effectiveFocusedTodo.value?.id) return
    applyJiraDescription(doc, done)
  }
})

function applyJiraDescription(doc: WritingGenerateResponse, done: () => void) {
  const cur = effectiveFocusedTodo.value
  if (!cur) return
  const parts = (doc.sections || [])
    .filter((s) => !['', '—', '暂无可核实记录。', '暂无可核实记录'].includes((s.text || '').trim()))
    .map((s) => `【${s.label}】\n${s.text.trim()}`)
  const text = parts.join('\n\n').trim()
  if (!text) {
    store.toast('当前生成结果为空，未覆盖工单描述', 'info')
    return
  }
  if (text.length > 10000) {
    store.toast('工单描述超过 10,000 字，请精简后再填入', 'error')
    return
  }
  descriptionDrafts.value = { ...descriptionDrafts.value, [cur.id]: text }
  descBoxOpen.value = true
  done()
  store.toast('已填入工单描述，提交前请核对', 'success')
}

const hasLinkedIssues = computed(() => displayRows.value.some(({ todo }) => Boolean(todo.jira_key)))
const hasEditableMissingStartDate = computed(() =>
  displayRows.value.some(({ todo }) => needsStartDate(todo))
)
const hasEditableMissingEndDate = computed(() =>
  displayRows.value.some(({ todo }) => needsEndDate(todo))
)
const datePickerColCount = computed(
  () => (hasEditableMissingStartDate.value ? 1 : 0) + (hasEditableMissingEndDate.value ? 1 : 0)
)

const hasInFlight = computed(() =>
  displayRows.value.some(({ todo, res }) => isTodoInFlight(todo, res))
)

const failedIds = computed(() =>
  displayRows.value
    .filter(({ todo }) => !deletedIds.value.has(todo.id) && !delegated.value?.ids.includes(todo.id))
    .filter(
      ({ todo, res }) =>
        !isTodoInFlight(todo) &&
        (todo.sync_state === 'failed' ||
          (todo.sync_state === 'uncertain' && !todo.jira_gateway) ||
          (res?.state === 'failed' &&
            !isTodoJiraUnlinked(todo) &&
            todo.sync_state !== 'synced' &&
            !(todo.sync_state === 'uncertain' && todo.jira_gateway)))
    )
    .map(({ todo }) => todo.id)
)

const unsubmittedIds = computed(() =>
  displayRows.value
    .filter(
      ({ todo, res }) =>
        !deletedIds.value.has(todo.id) &&
        isTodoJiraUnlinked(todo) &&
        (!submittedOnce.value || res?.state === 'failed')
    )
    .map(({ todo }) => todo.id)
)

const editableGatewayIds = computed(() =>
  displayRows.value.filter(({ todo }) => isRowGatewayEditable(todo)).map(({ todo }) => todo.id)
)

const editableEmptyCategoryIds = computed(() =>
  editableGatewayIds.value.filter((id) => !draft.value[id].category)
)

const showBatchCategoryBar = computed(
  () => batchCount.value > 1 && editableGatewayIds.value.length > 0
)

const canApplyBatchCategory = computed(
  () =>
    Boolean(batchCategory.value) &&
    categories.value.includes(batchCategory.value) &&
    editableEmptyCategoryIds.value.length > 0 &&
    !loadingOptions.value &&
    !optionsError.value &&
    !submitting.value
)

function applyBatchCategory() {
  if (!canApplyBatchCategory.value) return
  const targetIds = editableEmptyCategoryIds.value
  for (const id of targetIds) {
    draft.value[id].category = batchCategory.value
  }
  clearFieldErrorsBatch(targetIds, 'category')
}

const modalTitle = computed(() =>
  batchCount.value <= 1
    ? '转 Jira'
    : `批量转 Jira（${batchCount.value}）`
)

const confirmButtonText = computed(() => {
  if (submitting.value) return '提交中…'
  return unsubmittedIds.value.length <= 1
    ? '确认转 Jira'
    : `确认批量转 Jira（${unsubmittedIds.value.length}）`
})

const selectionChanged = computed(() => {
  if (!props.openOnly) return false
  const valid = new Set(props.todos.map(t => t.id))
  return unsubmittedIds.value.some(id => !valid.has(id))
})

const confirmDisabledReason = computed(() => {
  if (submitting.value) return '正在提交本次请求，请稍候。'
  if (!unsubmittedIds.value.length && !failedIds.value.length) return ''
  if (selectionChanged.value) return '部分待办已完成或不可选，请重新勾选。'
  if (isRemediationMode.value && gatewayBatch.value && (catalogState.value === 'loading' || refreshingStates.value)) {
    return '正在核对事件系统，请稍候。'
  }
  if (loadingOptions.value) return '正在读取建单选项，加载完成后即可继续。'
  if (optionsError.value) return `${optionsError.value}，请重新加载。`
  if (props.remediation?.jiraCreateConfigured === false ||
      (!gatewayBatch.value && !createUrlConfigured.value)) {
    return 'Jira 建单尚未配置，当前不可建单。请联系管理员配置后重试。'
  }
  if (gatewayBatch.value && !createUrlConfigured.value) {
    return '生产 Jira 建单地址尚未配置，当前不可建单。请联系管理员配置建单地址。'
  }
  return ''
})

const retryFailedButtonText = computed(() =>
  failedIds.value.length === 1
    ? '重试失败项'
    : `重试全部失败项（${failedIds.value.length}）`
)

function hasTodoStateChanged(prev: JiraTodo | undefined, next: JiraTodo): boolean {
  if (!prev) return true
  const prevVersion = (prev as Partial<EventRemediationTask>).version
  const nextVersion = (next as Partial<EventRemediationTask>).version
  return (
    prev.sync_state !== next.sync_state ||
    prev.jira_key !== next.jira_key ||
    prev.jira_status !== next.jira_status ||
    prev.sync_error !== next.sync_error ||
    prev.jira_assignee_account !== next.jira_assignee_account ||
    prev.jira_assignee_name !== next.jira_assignee_name ||
    prev.start_date !== next.start_date ||
    prev.end_date !== next.end_date ||
    prevVersion !== nextVersion
  )
}

async function refreshGatewayMembers(opened: number) {
  const ok = await jiraOpts.refreshMembers(() => opened === session)
  if (!ok || opened !== session) return

  const nextInvalidOrig: Record<number, string> = { ...invalidOrigAssignee.value }
  for (const { todo } of displayRows.value) {
    if (!isRowGatewayEditable(todo)) continue
    const row = draft.value[todo.id]
    if (!row) continue
    const allowed = jiraOpts.membersForProject(todo.project_id)
    if (row.assignee && !allowed.includes(row.assignee)) {
      nextInvalidOrig[todo.id] = row.assignee
      row.assignee = ''
    } else if (row.assignee && allowed.includes(row.assignee)) {
      delete nextInvalidOrig[todo.id]
    }
  }
  invalidOrigAssignee.value = nextInvalidOrig
}

async function refreshTodoStates(forceEmit = false) {
  if (!frozenBatch.value.length) return
  const opened = session
  try {
    const context = props.remediation
    let all: JiraTodo[]
    if (context) {
      const remDetail = await api.getEventRemediation(context.projectId, context.eventId)
      const fallbackSystem =
        normalizeEventSystemText(remDetail.event?.system) || normalizeEventSystemText(context.eventSystem)
      all = (remDetail.tasks || []).map((task) => ({
        ...task,
        project_id: context.projectId,
        system: normalizeEventSystemText(task.system) || fallbackSystem || undefined
      }))
    } else {
      all = await api.listTodos(undefined, 'fresh')
    }
    if (opened !== session) return
    const targetIds = new Set(frozenBatch.value.map((t) => t.id))
    const foundIds = new Set<number>()
    const map: Record<number, JiraTodo> = { ...latestTodos.value }
    const nextResults: Record<number, JiraSubmitResultItem> = { ...results.value }
    const nextDeleted = new Set<number>(deletedIds.value)
    let resultsChanged = false
    let stateChanged = false
    for (const t of all) {
      if (targetIds.has(t.id)) {
        foundIds.add(t.id)
        if (hasTodoStateChanged(latestTodos.value[t.id], t)) {
          stateChanged = true
        }
        if (nextDeleted.delete(t.id)) {
          stateChanged = true
        }
        map[t.id] = t
        if (
          nextResults[t.id]?.state === 'failed' &&
          (isTodoInFlight(t) || t.sync_state === 'synced' || t.sync_state === 'uncertain' || Boolean(t.jira_key))
        ) {
          delete nextResults[t.id]
          resultsChanged = true
          stateChanged = true
        }
      }
    }
    for (const orig of frozenBatch.value) {
      if (!foundIds.has(orig.id)) {
        if (!nextDeleted.has(orig.id)) {
          nextDeleted.add(orig.id)
          stateChanged = true
        }
        if (orig.id in nextResults) {
          delete nextResults[orig.id]
          resultsChanged = true
          stateChanged = true
        }
      }
    }
    if (resultsChanged) {
      results.value = nextResults
    }
    deletedIds.value = nextDeleted
    latestTodos.value = map
    applyEventDefaultSystems()

    for (const { todo } of displayRows.value) {
      if (!isRowGatewayEditable(todo)) {
        delete fieldErrors.value[todo.id]
        continue
      }
      for (const field of dateFields) {
        if (todo[field]) {
          draft.value[todo.id][field] = ''
          delete fieldErrors.value[todo.id]?.[field]
        }
      }
    }
    validationSummary.value = buildValidationSummary(fieldErrors.value)

    if (forceEmit || stateChanged) {
      emit('updated')
    }

    // Stop polling automatically once every frozen item has reached a terminal state or been deleted
    const stillRunning = frozenBatch.value.some((orig) => {
      if (nextDeleted.has(orig.id)) return false
      const cur = map[orig.id] || orig
      return isTodoInFlight(cur, results.value[orig.id])
    })
    if (!stillRunning) {
      stopPolling()
    }
  } catch (err) {
    if (opened !== session) return
    if (props.remediation && err instanceof ApiError && err.status === 404) {
      const nextDeleted = new Set<number>(frozenBatch.value.map((t) => t.id))
      let changed = nextDeleted.size !== deletedIds.value.size
      if (!changed) {
        for (const id of nextDeleted) {
          if (!deletedIds.value.has(id)) {
            changed = true
            break
          }
        }
      }
      deletedIds.value = nextDeleted
      stopPolling()
      if (forceEmit || changed) {
        emit('updated')
      }
    }
    // ignore transient poll errors
  }
}

async function handleManualRefresh() {
  if (submitting.value || refreshingStates.value) return
  const opened = session
  refreshingStates.value = true
  try {
    const tasks: Promise<unknown>[] = [refreshTodoStates(false)]
    if (gatewayBatch.value) {
      tasks.push(refreshGatewayMembers(opened))
    } else {
      tasks.push(store.refreshCatalog())
    }
    await Promise.allSettled(tasks)
  } finally {
    if (opened === session) refreshingStates.value = false
  }
}

function scheduleNextPoll(opened: number) {
  if (!polling.value || !props.open || opened !== session || pollCount >= MAX_POLLS) {
    stopPolling()
    return
  }
  pollTimer = setTimeout(async () => {
    pollTimer = null
    if (!polling.value || !props.open || opened !== session) {
      stopPolling()
      return
    }
    if (pollInFlight) {
      scheduleNextPoll(opened)
      return
    }
    pollInFlight = true
    pollCount += 1
    try {
      await refreshTodoStates()
    } finally {
      pollInFlight = false
    }
    if (polling.value && props.open && opened === session && pollCount < MAX_POLLS) {
      scheduleNextPoll(opened)
    } else {
      stopPolling()
    }
  }, 1000)
}

function startPolling() {
  stopPolling()
  pollCount = 0
  polling.value = true
  scheduleNextPoll(session)
}

watch(
  () => props.open,
  (val, prev) => {
    session++
    descriptionDrafts.value = {}
    descBoxOpen.value = false
    if (val && !prev) {
      stopPolling()
      submitting.value = false
      submittedOnce.value = false
      refreshingStates.value = false
      deletedIds.value = new Set()
      results.value = {}
      jiraOpts.reset()
      userEditedProjectKey.value = {}
      invalidOrigAssignee.value = {}
      fieldErrors.value = {}
      validationSummary.value = ''
      batchCategory.value = ''

      const snapshot = props.todos.map((t) => ({ ...t }))
      frozenBatch.value = snapshot
      focusedTodoId.value = snapshot[0]?.id ?? null
      const meeting = props.meeting
      const delegatedIds = meeting ? snapshot.filter(todo => {
        if (!store.isLiveHostOfMeeting(meeting, todo.project_id)) return false
        if (props.remediation) return !props.remediation.canRetry
        const project = meeting.projects?.find(p => p.id === todo.project_id)
        return !store.canManageTodoJira(todo, project)
      }).map(todo => todo.id) : []
      delegated.value = meeting && delegatedIds.length ? { meetingId: meeting.id, ids: delegatedIds } : null
      rowsPagination.resetPage()
      draft.value = Object.fromEntries(
        snapshot.map((t) => [
          t.id,
          {
            assignee: t.assignee,
            estimate_hours: '',
            category: isRemediationMode.value ? EVENT_DEFAULT_CATEGORY : '',
            project_key: isRemediationMode.value ? EVENT_DEFAULT_PROJECT_KEY : '',
            start_date: '',
            end_date: ''
          }
        ])
      )
      const map: Record<number, JiraTodo> = {}
      for (const t of snapshot) map[t.id] = t
      latestTodos.value = map

      if (gatewayBatch.value) void loadSystems(session)
      if (gatewayBatch.value || unsubmittedIds.value.length || failedIds.value.length) void loadOptions()

      if (snapshot.some((t) => isTodoInFlight(t))) {
        startPolling()
      }
    } else if (!val) {
      batchCategory.value = ''
      focusedTodoId.value = null
      delegated.value = null
      frozenBatch.value = []
      rowsPagination.resetPage()
      latestTodos.value = {}
      deletedIds.value = new Set()
      refreshingStates.value = false
      draft.value = {}
      userEditedProjectKey.value = {}
      fieldErrors.value = {}
      validationSummary.value = ''
      stopPolling()
    }
  },
  { immediate: true }
)

onBeforeUnmount(() => {
  session++
  stopPolling()
})

function validateGatewayRows(ids: number[]): {
  ok: boolean
  options: Record<number, JiraCreateOptions>
  firstToast: string
  firstTarget: { todoId: number; field: RowField } | null
} {
  const options: Record<number, JiraCreateOptions> = {}
  const nextErrors: Record<number, RowFieldErrors> = {}
  let firstToast = ''
  let firstTarget: { todoId: number; field: RowField } | null = null

  const idSet = new Set(ids)
  for (const { todo } of displayRows.value) {
    if (!idSet.has(todo.id) || !todo.jira_gateway) continue
    const row = draft.value[todo.id]
    if (!row) continue
    const check = validateJiraGatewayRow({
      title: todo.title,
      isEvent: isRemediationMode.value,
      defaultProjectKey: defaultProjectKey.value,
      categories: categories.value,
      allowedMembers: jiraOpts.membersForProject(todo.project_id),
      existingStartDate: todo.start_date,
      existingEndDate: todo.end_date,
      draft: row,
      description: descriptionOverride(todo),
      includeDatesInOptions: false
    })
    if (!check.ok) {
      nextErrors[todo.id] = check.errors
      if (!firstTarget && check.firstField) {
        firstTarget = { todoId: todo.id, field: check.firstField }
        firstToast = check.firstToast
      }
    } else if (check.option) {
      options[todo.id] = check.option
    }
  }

  fieldErrors.value = nextErrors
  validationSummary.value = buildValidationSummary(nextErrors)

  return {
    ok: Object.keys(nextErrors).length === 0,
    options,
    firstToast,
    firstTarget
  }
}

async function focusField(todoId: number, field: RowField) {
  const realIndex = displayRows.value.findIndex(({ todo }) => todo.id === todoId)
  if (realIndex >= 0) {
    rowsPagination.goToIndex(realIndex)
  }
  await nextTick()
  const el = tableShellRef.value?.querySelector<HTMLElement>(
    `[data-field="${todoId}:${field}"]`
  )
  if (el) {
    el.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
    el.focus()
  }
}

async function runSubmit(isRetry = false, specificIds?: number[]) {
  if (submitting.value || authorizationExpired.value ||
      ((!isRetry || !gatewayBatch.value) && Boolean(confirmDisabledReason.value))) return

  let ids =
    specificIds && specificIds.length
      ? specificIds
      : isRetry
        ? failedIds.value
        : unsubmittedIds.value

  if (isRetry) {
    ids = ids.filter((id) => {
      const row = displayRows.value.find(({ todo }) => todo.id === id)
      return row && failedIds.value.includes(id) && !isTodoInFlight(row.todo, row.res)
    })
    if (!ids.length) return
  }

  if (!ids.length) {
    store.toast('没有可提交的待办', 'info')
    return
  }

  let options: Record<number, JiraCreateOptions> | undefined
  if (!isRetry) {
    const check = validateGatewayRows(ids)
    if (!check.ok) {
      store.toast(check.firstToast || '请先完善必填项后再提交', 'error')
      if (check.firstTarget) {
        void focusField(check.firstTarget.todoId, check.firstTarget.field)
      }
      return
    }
    if (Object.keys(check.options).length > 0) {
      options = check.options
    } else if (!gatewayBatch.value) {
      const descOpts: Record<number, JiraCreateOptions> = {}
      for (const id of ids) {
        if (id in descriptionDrafts.value) {
          const row = displayRows.value.find((r) => r.todo.id === id)
          const description = row && descriptionOverride(row.todo)
          if (description) descOpts[id] = { description } as JiraCreateOptions
        }
      }
      if (Object.keys(descOpts).length > 0) options = descOpts
    }
  }

  const opened = session
  submitting.value = true
  try {
    const context = props.remediation
    const meetingId = !isRetry && ids.some(id => delegated.value?.ids.includes(id))
      ? delegated.value?.meetingId : undefined
    const latestTask = context
      ? (latestTodos.value[context.taskId] as (JiraTodo & Partial<Pick<EventRemediationTask, 'version'>>) | undefined)
      : undefined
    const remediationVersion = typeof latestTask?.version === 'number' ? latestTask.version : context?.version ?? 0
    const list = context
      ? [await api.submitRemediationJira(context.projectId, context.eventId, context.taskId,
          remediationVersion, isRetry, options?.[context.taskId], meetingId)]
      : isRetry ? await api.retryJira(ids) : await api.submitJira(ids, options, meetingId, props.openOnly)
    if (opened !== session) return
    submittedOnce.value = true
    const next = { ...results.value }
    for (const item of list || []) {
      next[item.todo_id] = item
    }
    results.value = next
    await refreshTodoStates(true)
    if (opened !== session) return
    if (hasInFlight.value) {
      startPolling()
    }
  } catch (err) {
    if (opened === session) {
      store.notifyError(err, '提交 Jira 失败')
    }
  } finally {
    if (opened === session) {
      submitting.value = false
    }
  }
}

function formatResultAssignee(todo: JiraTodo): string {
  if (todo.jira_key) return jiraAssigneeText(todo) || '—'
  return store.personName(draft.value[todo.id]?.assignee || todo.assignee)
}

function rowResultBadge(todo: JiraTodo, res?: JiraSubmitResultItem) {
  if (deletedIds.value.has(todo.id)) {
    return {
      cls: 'tag-default',
      text: '已删除',
      detail: '该待办已在外部删除，无法继续同步',
      isError: true
    }
  }
  if (jiraReadFailed(todo)) {
    const meta = syncStateMeta(todo)
    return { cls: meta.cls, text: meta.label, detail: meta.tip, isError: true }
  }
  if (todo.sync_state === 'uncertain') {
    return {
      cls: 'tag-warning',
      text: '状态待确认',
      detail:
        todo.sync_error ||
        (todo.jira_gateway
          ? '建单结果待确认，请按请求编号核对日志，勿重复提交'
          : delegated.value?.ids.includes(todo.id)
            ? '请由有日常权限的人员核对建单结果'
            : 'Jira 响应超时或结果不确定，请点击重试核对'),
      isError: true
    }
  }
  if (isTodoInFlight(todo)) {
    return {
      cls: 'tag-processing',
      text: '排队同步中…',
      detail: '正在后台创建/同步 Jira 工单，结果将自动刷新',
      isError: false
    }
  }
  if (todo.sync_state === 'failed' || (res?.state === 'failed' && todo.sync_state !== 'synced')) {
    return {
      cls: 'tag-error',
      text: todo.jira_key ? '同步失败' : '创建失败',
      detail: todo.sync_error || res?.error || 'Jira 服务同步失败（本地修改已保留）',
      isError: true
    }
  }
  if (
    todo.jira_key &&
    (todo.sync_state === 'synced' || res?.state === 'linked' || !isTodoInFlight(todo, res))
  ) {
    return {
      cls: 'tag-default',
      text: '已关联',
      detail: '',
      isError: false
    }
  }
  if (isTodoInFlight(todo, res)) {
    return {
      cls: 'tag-processing',
      text: '排队同步中…',
      detail: '正在后台创建/同步 Jira 工单，结果将自动刷新',
      isError: false
    }
  }
  const meta = syncStateMeta(todo)
  return {
    cls: meta.cls,
    text: meta.label,
    detail: meta.tip,
    isError: false
  }
}
</script>

<template>
  <AppModal
    :open="open"
    :title="modalTitle"
    :width="gatewayBatch ? '1460px' : '780px'"
    :dismissible="!submitting"
    @close="!submitting && emit('close')"
  >
    <div v-if="!confirmDisabledReason || polling" class="flex items-center justify-between mb-3" style="gap: 12px; flex-wrap: wrap">
      <p v-if="delegated" class="t-sm t-2" style="margin: 0">
        主持人仅能在会中代建。失败后由有日常建单权限的人员重试。
      </p>
      <p v-else-if="isSingle" class="t-sm t-2" style="margin: 0">
        结果自动刷新。查单失败请勿重复建单。
      </p>
      <p v-else class="t-sm t-2" style="margin: 0">
        共 <b class="t-num">{{ batchCount }}</b> 条。查单失败请勿重复建单。
      </p>
      <span v-if="polling" class="tag tag-processing">正在同步…</span>
    </div>

    <div v-if="gatewayBatch" class="jira-meta-bar mb-3">
      <div class="jira-meta-items">
        <span class="jira-meta-item">
          <span class="t-3">问题类型</span>
          <span class="tag tag-processing">运维支持</span>
        </span>
        <span class="jira-meta-sep" aria-hidden="true">·</span>
        <span class="jira-meta-item">
          <span class="t-3">报告人</span>
          <b class="t-1">{{ store.state.user?.name || '—' }}（{{ store.state.user?.id || '—' }}）</b>
        </span>
        <span class="jira-meta-sep" aria-hidden="true">·</span>
        <span v-if="isRemediationMode" class="jira-meta-item t-2">
          默认系统 <b class="t-num t-1">{{ defaultProjectKey || 'YWFW' }}</b> · 默认分类 <b class="t-1">脚本开发</b>
          <template v-if="remediationEventSystem"> · 事件系统 <b class="t-1">{{ remediationEventSystem }}</b></template>
        </span>
        <span v-else class="jira-meta-item t-2">
          默认系统 <b class="t-num t-1">{{ defaultProjectKey || 'YWFW' }}</b>
        </span>
        <span class="jira-meta-sep" aria-hidden="true">·</span>
        <span class="jira-meta-item t-2">默认工时 <b class="t-num t-1">2</b> 小时</span>
        <span class="jira-meta-sep" aria-hidden="true">·</span>
        <span class="jira-meta-item t-2">经办人限在用的汇报人或跟进人</span>
        <span class="jira-meta-sep" aria-hidden="true">·</span>
        <span class="jira-meta-item t-3"><span class="jira-req">*</span> 为必填</span>
      </div>
    </div>

    <div v-if="displayRows.length > 0" class="jira-ai-section mb-3">
      <div
        v-if="!isRemediationMode && availableDraftTodos.length > 1"
        class="jira-ai-picker-bar"
      >
        <label :for="aiPickerId" class="jira-ai-picker-label t-xs t-2">
          目标待办：
        </label>
        <select
          :id="aiPickerId"
          v-model.number="focusedTodoId"
          class="select select-sm jira-ai-picker-select"
        >
          <option v-for="(t, idx) in availableDraftTodos" :key="t.id" :value="t.id">
            {{ idx + 1 }}. {{ t.title }}{{ projectNames[t.project_id] ? `（${projectNames[t.project_id]}）` : '' }}
          </option>
        </select>
      </div>
      <AiWritingPanel
        :key="session"
        scene="jira"
        compact
        title="AI 生成工单描述"
        generate-label="AI 生成描述"
        regenerate-label="重新生成"
        :default-open="false"
        :project-id="aiProjectId"
        :todo-id="aiTodoId"
        :event-id="aiEventId"
        :task-id="aiTaskId"
        :context-ready="aiContextReady"
        :disabled-reason="aiDisabledReason"
        :apply-label="effectiveFocusedTodo && !submitting ? '填入工单描述' : ''"
        @apply="onApplyJiraDescription"
      />
      <details v-if="effectiveFocusedTodo" class="jira-desc-box" :open="descBoxOpen || focusedDescriptionModified">
        <summary class="jira-desc-summary">
          <span>
            工单描述（同步至 Jira）
            <span v-if="availableDraftTodos.length > 1" class="t-xs t-3">· {{ effectiveFocusedTodo.title }}</span>
          </span>
          <span v-if="focusedDescriptionModified" class="tag tag-processing">已更新</span>
        </summary>
        <textarea
          v-model="focusedDescription"
          class="textarea jira-desc-textarea"
          rows="4"
          maxlength="10000"
          :disabled="submitting"
          placeholder="可点击上方 AI 生成并填入，或手动补充工单描述（留空沿用待办原描述）"
        />
      </details>
    </div>

    <div v-if="showBatchCategoryBar" class="jira-batch-bar mb-3" role="region" aria-label="批量填运维支持分类">
      <label :for="batchCategoryId" class="jira-batch-label">批量填运维支持分类</label>
      <select
        :id="batchCategoryId"
        v-model="batchCategory"
        class="select jira-ctl jira-select-cat jira-batch-select"
        :disabled="loadingOptions || Boolean(optionsError) || submitting || categories.length === 0"
      >
        <option value="">请选择分类</option>
        <option v-for="name in categories" :key="name" :value="name">{{ name }}</option>
      </select>
      <button
        type="button"
        class="btn jira-batch-btn"
        :disabled="!canApplyBatchCategory"
        @click="applyBatchCategory"
      >
        <template v-if="editableEmptyCategoryIds.length">应用到未选的 {{ editableEmptyCategoryIds.length }} 条</template>
        <template v-else>分类已填齐</template>
      </button>
    </div>

    <div v-if="validationSummary" class="jira-val-banner mb-3" role="alert">
      {{ validationSummary }}
    </div>

    <p v-if="gatewayBatch && catalogNoticeText" class="t-xs t-2" role="status">
      {{ catalogNoticeText }}
      <button v-if="catalogState === 'error'" type="button" class="link-btn" @click="loadSystems(session)">重试</button>
    </p>
    <div v-if="displayRows.length > 0 && gatewayBatch" ref="tableShellRef" class="jira-table-shell">
      <table
        class="table jira-gw-table"
        :class="{
          'with-results': hasLinkedIssues,
          'has-one-date-picker': datePickerColCount === 1,
          'has-two-date-pickers': datePickerColCount === 2
        }"
      >
        <colgroup>
          <col />
          <col class="col-project" />
          <col class="col-priority" />
          <col class="col-date" :class="{ 'has-picker': hasEditableMissingStartDate }" />
          <col class="col-date" :class="{ 'has-picker': hasEditableMissingEndDate }" />
          <col class="col-system" />
          <col class="col-assignee" />
          <col class="col-category" />
          <col class="col-hours" />
          <template v-if="hasLinkedIssues">
            <col class="col-key" />
            <col class="col-jira-status" />
          </template>
          <col class="col-sync" />
        </colgroup>
        <thead>
          <tr>
            <th scope="col">待办名称</th>
            <th scope="col">所属项目</th>
            <th scope="col">优先级</th>
            <th scope="col">
              开始日期
              <span v-if="hasEditableMissingStartDate" class="jira-req">*</span>
            </th>
            <th scope="col">
              截止日期
              <span v-if="hasEditableMissingEndDate" class="jira-req">*</span>
            </th>
            <th scope="col">系统ID <span v-if="isRemediationMode" class="jira-req">*</span></th>
            <th scope="col">Jira 经办人 <span class="jira-req">*</span></th>
            <th scope="col">运维支持分类 <span class="jira-req">*</span></th>
            <th scope="col">预估工时</th>
            <template v-if="hasLinkedIssues">
              <th scope="col">工单号</th>
              <th scope="col">Jira 状态</th>
            </template>
            <th scope="col">同步状态</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="{ item: { todo, res }, index: idx } in rowsPagination.indexedItems.value"
            :key="todo.id"
            :class="{ 'jira-row-invalid': hasRowError(todo.id) }"
            :data-todo-id="todo.id"
          >
            <td>
              <div class="jira-todo-title">
                <span v-if="!isSingle" class="jira-row-idx t-num">{{ idx + 1 }}.</span>
                <span class="t-1">{{ todo.title }}</span>
              </div>
            </td>
            <td>{{ projectNames[todo.project_id] || '—' }}</td>
            <td><span class="tag" :class="priorityTagClass(todo.priority)">{{ priorityLabel(todo.priority) }}</span></td>
            <td v-for="field in dateFields" :key="field" class="jira-date">
              <template v-if="isRowGatewayEditable(todo) && !todo[field]">
                <ConfirmedDateTime
                  v-model="draft[todo.id][field]"
                  type="date"
                  class="input jira-ctl jira-date-input"
                  :class="{ 'input-error': Boolean(fieldErrors[todo.id]?.[field]) }"
                  :data-field="todo.id + ':' + field"
                  :aria-label="todo.title + '的' + dateLabels[field]"
                  :aria-invalid="Boolean(fieldErrors[todo.id]?.[field])"
                  :min="field === 'end_date' ? todo.start_date || draft[todo.id].start_date || undefined : undefined"
                  :max="field === 'start_date' ? todo.end_date || draft[todo.id].end_date || undefined : undefined"
                  :disabled="submitting"
                  @update:model-value="onDateFieldChange(todo.id, field)"
                />
                <div v-if="fieldErrors[todo.id]?.[field]" class="form-error show" role="alert">
                  {{ fieldErrors[todo.id]?.[field] }}
                </div>
              </template>
              <time v-else-if="todo[field]" :datetime="todo[field] || undefined">{{ shortDate(todo[field]) }}</time>
              <span v-else>—</span>
            </td>

            <td>
              <template v-if="isRowGatewayEditable(todo)">
                <JiraSystemPicker
                  v-model="draft[todo.id].project_key"
                  :systems="systems"
                  :searchable="catalogState === 'ready'"
                  class="input jira-ctl t-num"
                  :class="{ 'input-error': Boolean(fieldErrors[todo.id]?.project_key) }"
                  :data-field="`${todo.id}:project_key`"
                  :aria-label="todo.title + '的系统ID'"
                  :aria-invalid="Boolean(fieldErrors[todo.id]?.project_key)"
                  maxlength="98"
                  :title="catalogState === 'ready' ? '按名称或 ID 搜索投产系统' : '输入 Jira 系统 ID'"
                  :disabled="catalogState === 'loading' || loadingOptions || submitting"
                  @update:model-value="onProjectKeyChange(todo.id)"
                />
                <div
                  v-if="fieldErrors[todo.id]?.project_key"
                  class="form-error show"
                  role="alert"
                >
                  {{ fieldErrors[todo.id]?.project_key }}
                </div>
                <div
                  v-else-if="isRemediationMode && !draft[todo.id]?.project_key && rowSystemResolution(todo)?.hint"
                  class="t-xs"
                  :class="rowSystemResolution(todo)?.status === 'loading' ? 't-3' : 'jira-warn-hint'"
                >
                  {{ rowSystemResolution(todo)?.hint }}
                </div>
              </template>
              <span v-else class="t-num t-sm t-2">
                {{ todo.jira_gateway ? draft[todo.id]?.project_key || (isRemediationMode ? '—' : defaultProjectKey || '—') : '—' }}
              </span>
            </td>

            <td>
              <template v-if="isRowGatewayEditable(todo)">
                <select
                  v-model="draft[todo.id].assignee"
                  class="select jira-ctl"
                  :class="{ 'input-error': Boolean(fieldErrors[todo.id]?.assignee) }"
                  :data-field="`${todo.id}:assignee`"
                  :aria-label="todo.title + '的 Jira 经办人'"
                  :aria-invalid="Boolean(fieldErrors[todo.id]?.assignee)"
                  :disabled="loadingOptions || submitting"
                  @change="clearFieldError(todo.id, 'assignee')"
                >
                  <option
                    v-if="!draft[todo.id]?.assignee || !(members[todo.project_id] || []).includes(draft[todo.id].assignee)"
                    value=""
                  >
                    {{
                      (members[todo.project_id] || []).length
                        ? '请选择经办人'
                        : '该项目暂无在用成员'
                    }}
                  </option>
                  <option v-for="id in members[todo.project_id] || []" :key="id" :value="id">
                    {{ store.personName(id) }}（{{ id }}）
                  </option>
                </select>
                <div
                  v-if="fieldErrors[todo.id]?.assignee"
                  class="form-error show"
                  role="alert"
                >
                  {{ fieldErrors[todo.id]?.assignee }}
                </div>
                <div
                  v-else-if="!loadingOptions && !optionsError && !(members[todo.project_id] || []).length"
                  class="t-xs jira-warn-hint"
                >
                  该项目暂无在用的汇报人或跟进人，请先维护项目在用成员
                </div>
                <div
                  v-else-if="invalidOrigAssignee[todo.id] && !draft[todo.id]?.assignee"
                  class="t-xs jira-warn-hint"
                >
                  <template v-if="store.isPickerHiddenPerson(invalidOrigAssignee[todo.id])">
                    原跟进人 {{ store.personName(invalidOrigAssignee[todo.id]) }} 不在可选经办人中，请重选
                  </template>
                  <template v-else>
                    原跟进人 {{ store.personName(invalidOrigAssignee[todo.id]) }} 不在项目在用成员中，请重选
                  </template>
                </div>
              </template>
              <span v-else class="t-sm">
                {{ formatResultAssignee(todo) }}
              </span>
            </td>

            <td>
              <template v-if="todo.jira_gateway">
                <template v-if="isRowGatewayEditable(todo)">
                  <select
                    v-model="draft[todo.id].category"
                    class="select jira-ctl jira-select-cat"
                    :class="{ 'input-error': Boolean(fieldErrors[todo.id]?.category) }"
                    :data-field="`${todo.id}:category`"
                    :aria-label="todo.title + '的运维支持分类'"
                    :aria-invalid="Boolean(fieldErrors[todo.id]?.category)"
                    :disabled="loadingOptions || submitting"
                    @change="clearFieldError(todo.id, 'category')"
                  >
                    <option value="">请选择分类</option>
                    <option v-for="name in categories" :key="name" :value="name">{{ name }}</option>
                  </select>
                  <div
                    v-if="fieldErrors[todo.id]?.category"
                    class="form-error show"
                    role="alert"
                  >
                    {{ fieldErrors[todo.id]?.category }}
                  </div>
                </template>
                <div v-else class="t-sm t-1">
                  {{ draft[todo.id]?.category || '—' }}
                </div>
              </template>
              <span v-else class="t-3">—</span>
            </td>

            <td>
              <template v-if="isRowGatewayEditable(todo)">
                <input
                  v-model="draft[todo.id].estimate_hours"
                  class="input jira-ctl t-num"
                  :class="{ 'input-error': Boolean(fieldErrors[todo.id]?.estimate_hours) }"
                  :data-field="`${todo.id}:estimate_hours`"
                  inputmode="decimal"
                  placeholder="默认 2"
                  maxlength="16"
                  :aria-label="todo.title + '的预估小时数'"
                  :aria-invalid="Boolean(fieldErrors[todo.id]?.estimate_hours)"
                  :disabled="submitting"
                  @input="clearFieldError(todo.id, 'estimate_hours')"
                />
                <div
                  v-if="fieldErrors[todo.id]?.estimate_hours"
                  class="form-error show"
                  role="alert"
                >
                  {{ fieldErrors[todo.id]?.estimate_hours }}
                </div>
              </template>
              <span v-else class="t-num t-sm">
                {{ todo.jira_gateway ? `${draft[todo.id]?.estimate_hours || '2'} h` : '—' }}
              </span>
            </td>

            <template v-if="hasLinkedIssues">
              <td class="t-num">{{ todo.jira_key || '—' }}</td>
              <td class="jira-workflow">
                <div v-if="jiraReadFailed(todo) && todo.jira_status?.trim()" class="t-xs t-2">上次读取</div>
                <span>{{ jiraStatusText(todo) }}</span>
              </td>
            </template>
            <td>
              <div class="jira-status-cell">
                <span class="tag" :class="rowResultBadge(todo, res).cls">
                  {{ rowResultBadge(todo, res).text }}
                </span>
                <div
                  v-if="rowResultBadge(todo, res).detail"
                  class="t-xs jira-status-detail"
                  :class="rowResultBadge(todo, res).isError ? 't-error' : 't-3'"
                >
                  {{ rowResultBadge(todo, res).detail }}
                </div>
                <div v-if="failedIds.includes(todo.id)" class="mt-1">
                  <button
                    type="button"
                    class="btn btn-sm"
                    :disabled="submitting || isTodoInFlight(todo, res) || (!gatewayBatch && Boolean(confirmDisabledReason))"
                    @click="runSubmit(true, [todo.id])"
                  >
                    重试
                  </button>
                </div>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 非网关（传统）Jira 表格：保持原有 780px 与列结构不变 -->
    <div v-else-if="displayRows.length > 0" class="table-wrap">
      <ResponsiveTable :stack-below="690" class="jira-classic-table">
        <thead>
          <tr>
            <th data-full>待办标题</th>
            <th class="col-classic-assignee">跟进人</th>
            <th class="col-classic-prio">优先级</th>
            <th class="col-classic-due">截止日期</th>
            <th class="col-classic-key">Jira 工单</th>
            <th data-full class="col-classic-result">同步结果与说明</th>
            <th class="col-op col-classic-op">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="{ todo, res } in rowsPagination.items.value" :key="todo.id">
            <td>
              <div class="t-1">{{ todo.title }}</div>
            </td>
            <td>{{ formatResultAssignee(todo) }}</td>
            <td>
              <span class="tag" :class="priorityTagClass(todo.priority)">
                {{ priorityLabel(todo.priority) }}
              </span>
            </td>
            <td class="t-num t-sm">{{ shortDate(todo.end_date) }}</td>
            <td>
              <JiraStatus v-if="todo.jira_key" :item="todo" issue-only />
              <span v-else class="t-3">—</span>
            </td>
            <td>
              <span class="tag" :class="rowResultBadge(todo, res).cls">
                {{ rowResultBadge(todo, res).text }}
              </span>
              <div
                v-if="rowResultBadge(todo, res).detail"
                class="t-xs mt-1"
                :class="rowResultBadge(todo, res).isError ? 't-error' : 't-3'"
              >
                {{ rowResultBadge(todo, res).detail }}
              </div>
            </td>
            <td class="col-op">
              <button
                v-if="failedIds.includes(todo.id)"
                type="button"
                class="btn btn-sm"
                :disabled="submitting || isTodoInFlight(todo, res) || (!gatewayBatch && Boolean(confirmDisabledReason))"
                @click="runSubmit(true, [todo.id])"
              >
                重试
              </button>
            </td>
          </tr>
        </tbody>
      </ResponsiveTable>
    </div>

    <div v-else class="empty" style="padding: var(--sp-6)">
      <p>当前未选择待办条目</p>
    </div>

    <CompactPagination
      v-if="displayRows.length > 0"
      v-model:page="rowsPagination.page.value"
      v-model:page-size="rowsPagination.pageSize.value"
      :total="rowsPagination.total.value"
      :page-sizes="[10, 20, 50]"
      unit="条"
      compact
      class="jira-pagination"
    />

    <template #footer>
      <span
        v-if="confirmDisabledReason && (unsubmittedIds.length || (!gatewayBatch && failedIds.length) || loadingOptions || optionsError)"
        :id="confirmHintId"
        class="jira-confirm-hint t-sm t-2"
        role="status"
      >{{ confirmDisabledReason }}</span>
      <button v-if="optionsError" type="button" class="btn" @click="loadOptions">
        重新加载
      </button>
      <button type="button" class="btn" :disabled="submitting || refreshingStates" title="读取站内最新记录，不向 Jira 发起请求" @click="handleManualRefresh">
        {{ refreshingStates ? '刷新中…' : '刷新状态' }}
      </button>
      <button
        v-if="failedIds.length > 0"
        type="button"
        class="btn"
        :disabled="submitting || (!gatewayBatch && Boolean(confirmDisabledReason))"
        @click="runSubmit(true, failedIds)"
      >
        {{ retryFailedButtonText }}
      </button>
      <button type="button" class="btn" :disabled="submitting" @click="emit('close')">
        {{ submittedOnce ? '关闭' : '取消' }}
      </button>
      <button
        v-if="unsubmittedIds.length > 0"
        type="button"
        class="btn btn-primary"
        :disabled="Boolean(confirmDisabledReason)"
        :aria-describedby="confirmDisabledReason ? confirmHintId : undefined"
        @click="runSubmit(false)"
      >
        {{ confirmButtonText }}
      </button>
    </template>
  </AppModal>
</template>

<style scoped>
.jira-meta-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--border-2);
  border-radius: var(--radius);
  background: var(--bg-page);
  font-size: var(--fs-sm);
}

.jira-meta-items {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1) var(--sp-2);
}

.jira-meta-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.jira-meta-sep {
  color: var(--text-4);
}

.jira-confirm-hint {
  align-self: center;
  border-left: 3px solid var(--warning-border);
  padding-left: var(--sp-2);
}

.jira-req {
  color: var(--error);
  font-weight: 600;
}

.jira-ai-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.jira-ai-picker-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 8px;
}

.jira-ai-picker-label {
  font-weight: 500;
  white-space: nowrap;
}

.jira-ai-picker-select {
  width: auto;
  min-width: 220px;
  max-width: min(100%, 460px);
  height: 28px;
  font-size: var(--fs-xs);
}

.jira-batch-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  font-size: var(--fs-sm);
}

.jira-batch-label {
  color: var(--text-2);
  font-weight: 500;
  white-space: nowrap;
}

.jira-batch-select {
  width: clamp(220px, 16vw, 320px);
  max-width: 100%;
  flex-shrink: 0;
}

.jira-batch-btn {
  padding: 0.25em var(--sp-3);
  font-size: var(--fs-sm);
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}

.jira-val-banner {
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--error-border);
  border-radius: var(--radius);
  background: var(--error-bg);
  color: var(--error-text);
  font-size: var(--fs-sm);
  line-height: var(--lh-normal);
}

.jira-table-shell {
  width: 100%;
  overflow-x: auto;
}

.jira-gw-table {
  table-layout: fixed;
  min-width: clamp(960px, 74em, 1420px);
  width: 100%;
  font-size: var(--fs-sm);
}

.jira-gw-table th,
.jira-gw-table td {
  padding: 10px 6px;
  vertical-align: middle;
  overflow-wrap: anywhere;
}


.jira-gw-table th {
  font-size: var(--fs-xs);
  white-space: nowrap;
}

.jira-gw-table.with-results { min-width: clamp(1140px, 88em, 1680px); }
.jira-gw-table.with-results.has-one-date-picker { min-width: clamp(1200px, 92em, 1760px); }
.jira-gw-table.with-results.has-two-date-pickers { min-width: clamp(1260px, 96em, 1840px); }

.jira-gw-table .col-project { width: 8%; }
.jira-gw-table .col-priority { width: clamp(56px, 4.6em, 88px); }
.jira-gw-table .col-date { width: clamp(92px, 7.2em, 138px); }
.jira-gw-table .col-date.has-picker { width: clamp(142px, 10.6em, 200px); }
.jira-gw-table .col-system { width: 7%; }
.jira-gw-table .col-assignee { width: 15%; }
.jira-gw-table .col-category { width: 16%; }
.jira-gw-table .col-hours { width: clamp(76px, 5.8em, 112px); }
.jira-gw-table .col-key { width: clamp(98px, 7.6em, 148px); }
.jira-gw-table .col-jira-status { width: clamp(82px, 6.4em, 125px); }
.jira-gw-table .col-sync { width: clamp(90px, 7em, 136px); }

.jira-classic-table .col-classic-assignee { width: clamp(88px, 6.8em, 132px); }
.jira-classic-table .col-classic-prio { width: clamp(68px, 5.2em, 102px); }
.jira-classic-table .col-classic-due { width: clamp(102px, 7.8em, 148px); }
.jira-classic-table .col-classic-key { width: clamp(108px, 8.2em, 158px); }
.jira-classic-table .col-classic-result { width: clamp(190px, 15em, 300px); }
.jira-classic-table .col-classic-op { width: clamp(74px, 5.6em, 112px); }

@media (max-width: 1180px) {
  .jira-gw-table .col-date.has-picker { width: clamp(124px, 9.6em, 175px); }
  .jira-gw-table .col-assignee { width: 14%; }
  .jira-gw-table .col-category { width: 15%; }
  .jira-gw-table .col-hours { width: clamp(68px, 5.2em, 98px); }
  .jira-gw-table .col-sync { width: clamp(76px, 6em, 116px); }
}

.jira-date {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.jira-date > time,
.jira-date > span {
  display: inline-flex;
  align-items: center;
  min-height: var(--ctl-md);
}

.jira-date .form-error {
  white-space: normal;
  line-height: var(--lh-tight);
}

.jira-date :deep(.jira-date-input) {
  width: 100%;
  min-width: 0;
  padding: 0 var(--sp-1) 0 var(--sp-2);
  font-size: var(--fs-xs);
  font-variant-numeric: tabular-nums;
  line-height: normal;
}

.jira-date :deep(.jira-date-input:disabled) {
  background: var(--fill-muted);
  color: var(--text-4);
  cursor: not-allowed;
}

.jira-gw-table tbody tr.jira-row-invalid {
  background: var(--error-bg);
  box-shadow: inset 3px 0 0 var(--error);
}

.jira-gw-table tbody tr.jira-row-invalid:hover {
  background: var(--error-bg);
}

.jira-todo-title {
  display: flex;
  align-items: baseline;
  gap: 4px;
  line-height: var(--lh-tight);
  font-weight: 500;
  overflow-wrap: anywhere;
}

.jira-row-idx {
  color: var(--text-3);
  font-size: var(--fs-xs);
  flex-shrink: 0;
}

:deep(.jira-ctl) {
  min-height: var(--ctl-md);
  height: var(--ctl-md);
  padding: 0 8px;
  font-size: var(--fs-sm);
}

.jira-select-cat {
  padding: 0 6px 0 8px;
}

:deep(.jira-ctl.input-error),
:deep(.jira-ctl.input-error:hover) {
  border-color: var(--error);
}

:deep(.jira-ctl.input-error:focus) {
  border-color: var(--error);
  box-shadow: 0 0 0 2px var(--error-bg);
}

.jira-warn-hint {
  margin-top: 4px;
  color: var(--warning-text);
  line-height: 1.4;
}

.jira-workflow > span {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.jira-status-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}

.jira-status-detail {
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.mt-1 {
  margin-top: var(--sp-1);
}

.jira-desc-box {
  margin-top: var(--sp-2);
  padding: 8px 10px;
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background: var(--bg-page);
}
.jira-desc-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  cursor: pointer;
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-1);
}
.jira-desc-textarea {
  margin-top: 8px;
  width: 100%;
  font-size: var(--fs-xs);
  line-height: 1.55;
}
.jira-pagination {
  margin-top: var(--sp-3);
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}
</style>
