<script setup lang="ts">
import ResponsiveTable from '@/components/ResponsiveTable.vue'
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useInitialEventCollection } from '@/composables/useInitialEventCollection'
import CollectProjectEvents from './CollectProjectEvents.vue'
import ProjectEventRecordModals from './ProjectEventRecordModals.vue'
import IncidentReportWorkspace from './IncidentReportWorkspace.vue'
import IncidentAiTasksModal from './IncidentAiTasksModal.vue'
import AiMark from '@/components/AiMark.vue'
import ActionDropdown, { type DropdownMenuItem } from '@/components/ActionDropdown.vue'
import AiWritingPanel from '@/components/AiWritingPanel.vue'
import { bringToProjectBoard, canPublishNote, focusDraftField } from '@/utils/personalDrafts'
import AppModal from '@/components/AppModal.vue'
import JiraStatus from '@/components/JiraStatus.vue'
import JiraSyncModal from '@/components/JiraSyncModal.vue'
import UnifiedDateFilterBar from '@/components/UnifiedDateFilterBar.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import { api, ApiError } from '@/api/client'
import type {
  EventRemediationDetail,
  EventRemediationListItem,
  EventRemediationPlanType,
  EventRemediationProjectRef,
  EventRemediationTask,
  Meeting,
  Project,
  ProjectEvent,
  ProjectEventSource,
  TodoPriority,
  WritingGenerateResponse
} from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { useJiraStatusRefresh } from '@/composables/useJiraStatusRefresh'
import { useAppStore } from '@/stores/app'
import {
  beijingTodayIso,
  toBeijingNaturalDay,
  defaultDateFilterState,
  isCompletedDateFilterActive,
  isDateFilterActive,
  matchesLocalTaskDateFilter,
  parseDateFilterFromQuery,
  serializeDateFilterToQuery,
  toWorkItemDateQuery,
  type UnifiedDateFilterState
} from '@/utils/dateRangeFilter'
import {
  formatDateTime,
  isReservedAdminAccount,
  mergeJiraFields,
  priorityLabel,
  priorityTagClass
} from '@/utils/format'
import { normalizeEventSystemText } from '@/utils/jiraActions'

const props = defineProps<{
  project: Project
  liveMeeting?: Meeting | null
  selectedEventId: number | null
  refreshProject?: () => Promise<unknown> | void
  embedded?: boolean
  compactChrome?: boolean
  workspaceTab?: 'report' | 'tasks'
  reportMode?: 'edit' | 'preview'
  hideDetailActionMenu?: boolean
}>()

const emit = defineEmits<{
  (e: 'select-event', eventId: number | null): void
  (e: 'jump-project-event', target: EventRemediationProjectRef): void
  (e: 'open-summaries'): void
  (e: 'detail-loaded', detail: EventRemediationDetail): void
  (e: 'update:workspaceTab', tab: 'report' | 'tasks'): void
  (e: 'update:reportMode', mode: 'edit' | 'preview'): void
}>()

const store = useAppStore()
const route = useRoute()
const router = useRouter()
const recordModalsRef = ref<InstanceType<typeof ProjectEventRecordModals> | null>(null)
const reportWorkspaceRef = ref<InstanceType<typeof IncidentReportWorkspace> | null>(null)
const collectEventsRef = ref<InstanceType<typeof CollectProjectEvents> | null>(null)

const listMoreMenuItems = computed<DropdownMenuItem[]>(() => {
  const items: DropdownMenuItem[] = []
  if (canEditCollectedOccurredAt.value) {
    items.push({ key: 'collect', label: '手动采集事件' })
  }
  items.push({ key: 'export', label: '导出事件列表' })
  items.push({ key: 'refresh', label: listLoading.value ? '刷新中…' : '刷新列表', disabled: listLoading.value, dividerBefore: true })
  return items
})

function onListMoreSelect(key: string) {
  if (key === 'collect') collectEventsRef.value?.show()
  else if (key === 'export') recordModalsRef.value?.openExport()
  else if (key === 'refresh') refreshListAndProject(false)
}

function isEventArchived(
  item: { event_status?: string; archived_at?: string | null } | null | undefined
): boolean {
  return Boolean(item && (item.event_status === 'archived' || item.archived_at))
}

const detailArchived = computed(() => isEventArchived(detail.value))
const togglingArchive = ref(false)
const archivingListItemId = ref<number | null>(null)

const localReportMode = ref<'edit' | 'preview'>(props.reportMode || 'edit')
const activeReportMode = computed<'edit' | 'preview'>({
  get: () => props.reportMode ?? localReportMode.value,
  set: (next) => {
    localReportMode.value = next
    emit('update:reportMode', next)
  }
})

async function handleToggleDetailArchive() {
  const cur = detail.value
  if (!cur || !cur.can_manage || togglingArchive.value) return
  const nextArchived = !detailArchived.value
  const targetProjectId = props.project.id
  const targetEventId = cur.event.id
  togglingArchive.value = true
  try {
    const updated = await api.updateEventRemediation(targetProjectId, targetEventId, {
      version: cur.version,
      archived: nextArchived
    })
    if (unmounted || props.project.id !== targetProjectId || props.selectedEventId !== targetEventId) return
    detail.value = updated
    store.toast(
      nextArchived ? '事件已归档（后续会议不再自动拉取）' : '事件已恢复为进行中',
      'success'
    )
    await refreshAfterMutation()
  } catch (err) {
    if (unmounted) return
    store.notifyError(err, nextArchived ? '归档事件失败' : '取消归档失败')
    if (err instanceof ApiError && err.status === 409) {
      await loadDetail(true)
    }
  } finally {
    togglingArchive.value = false
  }
}

function canQuickToggleListArchive(item: EventRemediationListItem): boolean {
  if (typeof store.canManageProject === 'function' && store.canManageProject(props.project)) return true
  const uid = store.state.user?.id || ''
  return Boolean(uid && item.owner === uid)
}

function listRowActionItems(item: EventRemediationListItem): DropdownMenuItem[] {
  if (!canQuickToggleListArchive(item)) return []
  const archived = isEventArchived(item)
  return [
    {
      key: 'toggle_archive',
      label: archivingListItemId.value === item.id
        ? '处理中…'
        : archived
          ? '恢复进行中'
          : '归档事件',
      disabled: archivingListItemId.value === item.id
    }
  ]
}

async function handleQuickToggleListArchive(item: EventRemediationListItem) {
  if (archivingListItemId.value === item.id) return
  const targetProjectId = props.project.id
  archivingListItemId.value = item.id
  try {
    const latest = await api.getEventRemediation(targetProjectId, item.id)
    if (unmounted || props.project.id !== targetProjectId) return
    if (!latest.can_manage) {
      store.toast('当前账号暂无权修改该事件归档状态', 'error')
      return
    }
    const nextArchived = !isEventArchived(latest)
    await api.updateEventRemediation(targetProjectId, item.id, {
      version: latest.version,
      archived: nextArchived
    })
    if (unmounted || props.project.id !== targetProjectId) return
    store.toast(
      nextArchived ? '事件已归档（后续会议不再自动拉取）' : '事件已恢复为进行中',
      'success'
    )
    await Promise.all([loadList(true), props.refreshProject?.()])
    store.emitLiveSync('event', { projectId: targetProjectId })
  } catch (err) {
    if (!unmounted) {
      store.notifyError(err, '更新事件归档状态失败')
    }
  } finally {
    if (archivingListItemId.value === item.id) {
      archivingListItemId.value = null
    }
  }
}

const detailMoreMenuItems = computed<DropdownMenuItem[]>(() => {
  const cur = detail.value
  if (!cur) return []
  const items: DropdownMenuItem[] = [
    { key: 'toggle_header', label: detailHeaderExpanded.value ? '收起事件概览与进度' : '展开事件概览与进度' }
  ]
  if (canBackfillOccurredAt(cur.event)) {
    items.push({ key: 'backfill', label: '补录故障时间', primary: true })
  }
  if (canEditEventRecord(cur.event)) {
    items.push({ key: 'edit_event', label: '编辑事件信息' })
  }
  if (detailWorkspaceTab.value === 'report') {
    if (cur.can_manage) {
      items.push({
        key: 'ai_draft',
        label: 'AI 填充报告初稿',
        dividerBefore: true
      })
      if (cur.report_stage === 'published') {
        items.push({
          key: 'ai_tasks',
          label: 'AI 拆解改进计划 → 待办 & Jira',
          primary: true
        })
      }
    }
    if (typeof api.incidentReportExportUrl === 'function') {
      items.push({
        key: 'export_docx',
        label: '导出报告 Word',
        href: api.incidentReportExportUrl(props.project.id, cur.event.id, 'docx'),
        download: true,
        dividerBefore: true
      })
      items.push({
        key: 'export_md',
        label: '导出报告 MD',
        href: api.incidentReportExportUrl(props.project.id, cur.event.id, 'md'),
        download: true
      })
    }
  } else if (detailWorkspaceTab.value === 'tasks' && cur.can_manage) {
    items.push({ key: 'ai_tasks', label: 'AI 拆解改进计划 → 待办 & Jira', primary: true, dividerBefore: true })
  }
  if (cur.can_manage) {
    items.push({
      key: 'toggle_archive',
      label: togglingArchive.value
        ? '处理中…'
        : detailArchived.value
          ? '取消归档（恢复进行中）'
          : '归档该事件',
      disabled: togglingArchive.value,
      dividerBefore: true
    })
  }
  items.push({
    key: 'refresh',
    label: detailReloading.value ? '刷新中…' : '刷新当前事件',
    disabled: detailReloading.value,
    dividerBefore: true
  })
  if (canEditEventRecord(cur.event) && (cur.version === 0 || cur.can_manage)) {
    items.push({ key: 'delete_event', label: '删除事件', danger: true, dividerBefore: true })
  }
  return items
})

function onDetailMoreSelect(key: string) {
  const cur = detail.value
  if (!cur) return
  if (key === 'toggle_header') detailHeaderExpanded.value = !detailHeaderExpanded.value
  else if (key === 'backfill') recordModalsRef.value?.openOccurredAt(cur.event)
  else if (key === 'edit_event') recordModalsRef.value?.openEdit(cur.event)
  else if (key === 'ai_draft') void reportWorkspaceRef.value?.triggerAiDraft?.()
  else if (key === 'ai_tasks') quickAiTasksOpen.value = true
  else if (key === 'toggle_archive') void handleToggleDetailArchive()
  else if (key === 'refresh') refreshDetail()
  else if (key === 'delete_event') recordModalsRef.value?.openDelete(cur.event)
}

const canCreateEvent = computed(() => store.canCreateEvent(props.project))
const canEditCollectedOccurredAt = computed(() =>
  store.canEditCollectedEventOccurredAt(props.project)
)

function canEditEventRecord(ev: ProjectEvent | null | undefined): boolean {
  if (!ev || ev.source === 'collected') return false
  return store.canEditEvent(ev, props.project)
}

function canBackfillOccurredAt(ev: ProjectEvent | null | undefined): boolean {
  if (!ev || ev.source !== 'collected' || Boolean(ev.occurred_at)) return false
  return canEditCollectedOccurredAt.value
}

// ==================== 1. 生命周期与过期响应丢弃守卫 ====================
let unmounted = false
let listReqSeq = 0
let detailReqSeq = 0

// ==================== 2. 列表视图状态 ====================
type ArchiveScope = 'active' | 'archived' | 'all'
type FilterMode = 'all' | 'report_pending' | 'pending_review' | 'open_remediation' | 'closed' | 'shared'
type DetailWorkspaceTab = 'report' | 'tasks'

const archiveScope = ref<ArchiveScope>('active')

const detailWorkspaceTab = ref<DetailWorkspaceTab>(props.workspaceTab || 'report')
watch(
  () => props.workspaceTab,
  (next) => {
    if (next && next !== detailWorkspaceTab.value) detailWorkspaceTab.value = next
  }
)
watch(detailWorkspaceTab, (next) => {
  emit('update:workspaceTab', next)
})
const detailHeaderExpanded = ref(false)
const quickAiTasksOpen = ref(false)
const sharedHovered = ref(false)
const sharedPinned = ref(false)
const sharedPopoverOpen = computed(() => sharedHovered.value || sharedPinned.value)
let sharedPopoverTimer: ReturnType<typeof setTimeout> | null = null

function openSharedPopover() {
  if (sharedPopoverTimer) {
    clearTimeout(sharedPopoverTimer)
    sharedPopoverTimer = null
  }
  sharedHovered.value = true
}

function scheduleCloseSharedPopover() {
  if (sharedPopoverTimer) clearTimeout(sharedPopoverTimer)
  sharedPopoverTimer = setTimeout(() => {
    sharedHovered.value = false
    sharedPopoverTimer = null
  }, 200)
}

function toggleSharedPopoverPin() {
  if (sharedPopoverTimer) {
    clearTimeout(sharedPopoverTimer)
    sharedPopoverTimer = null
  }
  sharedPinned.value = !sharedPinned.value
  if (!sharedPinned.value) sharedHovered.value = false
}

const listLoading = ref(true)
const listError = ref('')
const listItems = ref<EventRemediationListItem[]>([])
const initialMessage = useInitialEventCollection(() => props.embedded ? 0 : props.project.id, () =>
  Promise.all([loadList(true), props.refreshProject?.()]))
const filterMode = ref<FilterMode>('all')
const searchKeyword = ref('')
const advancedFiltersOpen = ref(false)
const sourceFilter = ref<'' | ProjectEventSource>('')
const startDateFilter = ref('')
const endDateFilter = ref('')
const mineOnly = ref(false)

// 统一整改待办日期筛选（URL 前缀 rem_，与事件发生日期 startDateFilter/endDateFilter 完全独立）
const remDateFilter = ref<UnifiedDateFilterState>(
  parseDateFilterFromQuery(route.query as Record<string, unknown>, 'rem_')
)
const isRemDateActive = computed(() => isDateFilterActive(remDateFilter.value))
const remDateQuerySignature = computed(() =>
  JSON.stringify(toWorkItemDateQuery(remDateFilter.value))
)
const remHitsLoading = ref(false)
const remHitsError = ref('')
const remHitEventCountMap = ref<Map<number, number> | null>(null)
const remHitTaskIdSet = ref<Set<number> | null>(null)
let remHitsSeq = 0
let remHitsAbortCtrl: AbortController | null = null

function cancelRemHitsRequest() {
  remHitsSeq += 1
  if (remHitsAbortCtrl) {
    remHitsAbortCtrl.abort()
    remHitsAbortCtrl = null
  }
  remHitsLoading.value = false
}

async function loadRemDateHits(silent = false) {
  const targetPid = props.project?.id
  if (!isDateFilterActive(remDateFilter.value) || !targetPid) {
    cancelRemHitsRequest()
    remHitsError.value = ''
    remHitEventCountMap.value = null
    remHitTaskIdSet.value = null
    return
  }

  if (remHitsAbortCtrl) {
    remHitsAbortCtrl.abort()
  }
  const ctrl = new AbortController()
  remHitsAbortCtrl = ctrl
  const seq = ++remHitsSeq
  const currentDetail = detail.value

  if (!silent) {
    remHitsLoading.value = true
    remHitsError.value = ''
    remHitEventCountMap.value = null
    remHitTaskIdSet.value = null
  }

  try {
    const rows = await api.listWorkItems(
      {
        scope: 'all',
        project_id: targetPid,
        archived: store.isArchivedProject(props.project) ? 1 : undefined,
        ...toWorkItemDateQuery(remDateFilter.value)
      },
      ctrl.signal
    )
    if (unmounted || ctrl.signal.aborted || seq !== remHitsSeq || props.project.id !== targetPid) {
      return
    }
    const evMap = new Map<number, number>()
    const taskSet = new Set<number>()
    for (const item of Array.isArray(rows) ? rows : []) {
      if (item.item_kind !== 'short_remediation' && item.item_kind !== 'long_remediation') {
        continue
      }
      if (typeof item.id === 'number' && item.id > 0) {
        taskSet.add(item.id)
      }
      if (typeof item.event_id === 'number' && item.event_id > 0) {
        evMap.set(item.event_id, (evMap.get(item.event_id) ?? 0) + 1)
      }
    }
    if (currentDetail && detail.value === currentDetail && Array.isArray(rows)) {
      const hits = rows.filter(row => row.event_id === currentDetail.event.id && row.item_kind !== 'todo')
      currentDetail.tasks = mergeJiraFields(currentDetail.tasks, hits)
    }
    remHitEventCountMap.value = evMap
    remHitTaskIdSet.value = taskSet
    remHitsError.value = ''
  } catch (err) {
    if (unmounted || ctrl.signal.aborted || seq !== remHitsSeq || props.project.id !== targetPid) {
      return
    }
    if (!silent || (err instanceof ApiError && (err.status === 401 || err.status === 403))) {
      remHitEventCountMap.value = null
      remHitTaskIdSet.value = null
    }
    remHitsError.value =
      err instanceof ApiError && err.message
        ? err.message
        : err instanceof Error && err.message
          ? err.message
          : '加载整改待办日期筛选结果失败，请重试'
  } finally {
    if (!unmounted && seq === remHitsSeq) {
      remHitsLoading.value = false
      remHitsAbortCtrl = null
    }
  }
}

function syncRemDateToUrl() {
  if (props.embedded) return
  const nextQuery: Record<string, string> = {}
  for (const [k, v] of Object.entries(route.query)) {
    if (
      k === 'rem_date_by' ||
      k === 'rem_date_preset' ||
      k === 'rem_date_from' ||
      k === 'rem_date_to'
    ) {
      continue
    }
    if (typeof v === 'string' && v !== '') nextQuery[k] = v
    else if (Array.isArray(v) && typeof v[0] === 'string' && v[0] !== '') nextQuery[k] = v[0]
  }
  Object.assign(nextQuery, serializeDateFilterToQuery(remDateFilter.value, 'rem_'))
  void router.replace({
    path: route.path,
    query: nextQuery
  })
}

function onRemDateFilterChange(next: UnifiedDateFilterState) {
  remDateFilter.value = next
  // UX Guard: 完成日期查询避免被「整改中」未闭环过滤隐藏已完成整改事件
  if (isCompletedDateFilterActive(next) && filterMode.value === 'open_remediation') {
    filterMode.value = 'all'
  }
  listPager.resetPage()
  shortTasksPager.resetPage()
  longTasksPager.resetPage()
  syncRemDateToUrl()
}

function resetRemDateFilter() {
  onRemDateFilterChange(defaultDateFilterState())
}

const dateRangeInvalid = computed(() =>
  Boolean(startDateFilter.value && endDateFilter.value && startDateFilter.value > endDateFilter.value)
)

const activeAdvancedFilterCount = computed(() => {
  let n = 0
  if (sourceFilter.value) n += 1
  if (startDateFilter.value || endDateFilter.value) n += 1
  if (mineOnly.value) n += 1
  return n
})

const hasAnyFilter = computed(() =>
  Boolean(
    filterMode.value !== 'all' ||
      searchKeyword.value.trim() ||
      activeAdvancedFilterCount.value > 0 ||
      isRemDateActive.value
  )
)

function resetAllFilters() {
  filterMode.value = 'all'
  searchKeyword.value = ''
  sourceFilter.value = ''
  startDateFilter.value = ''
  endDateFilter.value = ''
  mineOnly.value = false
  if (
    isDateFilterActive(remDateFilter.value) ||
    remDateFilter.value.dateBy !== 'period' ||
    remDateFilter.value.preset !== 'all'
  ) {
    remDateFilter.value = defaultDateFilterState()
    syncRemDateToUrl()
  }
  listPager.resetPage()
}

const dateMatchedListItems = computed(() => {
  if (!isRemDateActive.value) return listItems.value
  if (!remHitEventCountMap.value) return []
  return listItems.value.filter((item) => remHitEventCountMap.value!.has(item.id))
})

const archiveCounts = computed(() => {
  const all = dateMatchedListItems.value
  const archived = all.filter((item) => isEventArchived(item)).length
  return {
    active: all.length - archived,
    archived,
    all: all.length
  }
})

const archiveScopedListItems = computed(() => {
  if (archiveScope.value === 'active') {
    return dateMatchedListItems.value.filter((item) => !isEventArchived(item))
  }
  if (archiveScope.value === 'archived') {
    return dateMatchedListItems.value.filter((item) => isEventArchived(item))
  }
  return dateMatchedListItems.value
})

const listKpi = computed(() => {
  const all = archiveScopedListItems.value
  const total = all.length
  const reportPending = all.filter((item) => (item.report_stage || 'draft') !== 'published').length
  const pendingReview = all.filter((item) => item.report_stage === 'ai_checked').length
  const closed = all.filter((item) => item.total > 0 && item.done === item.total).length
  const openRemediation = total - closed
  const shared = all.filter((item) => (item.project_count || 0) > 1).length
  return { total, reportPending, pendingReview, openRemediation, closed, shared }
})

const filteredListItems = computed(() => {
  const kw = searchKeyword.value.trim().toLowerCase()
  const curUid = store.state.user?.id || ''
  const hasDateFilter = Boolean((startDateFilter.value || endDateFilter.value) && !dateRangeInvalid.value)

  return archiveScopedListItems.value.filter((item) => {
    const isClosed = item.total > 0 && item.done === item.total
    const st = item.report_stage || 'draft'
    if (filterMode.value === 'report_pending' && st === 'published') return false
    if (filterMode.value === 'pending_review' && st !== 'ai_checked') return false
    if (filterMode.value === 'open_remediation' && isClosed) return false
    if (filterMode.value === 'closed' && !isClosed) return false
    if (filterMode.value === 'shared' && (item.project_count || 0) <= 1) return false

    if (sourceFilter.value) {
      const src: ProjectEventSource = item.source === 'collected' ? 'collected' : 'manual'
      if (src !== sourceFilter.value) return false
    }

    if (mineOnly.value && (!curUid || item.recorder !== curUid)) return false

    if (hasDateFilter) {
      const day = toBeijingNaturalDay(item.occurred_at)
      if (!day) return false
      if (startDateFilter.value && day < startDateFilter.value) return false
      if (endDateFilter.value && day > endDateFilter.value) return false
    }

    if (kw) {
      const hay = [
        item.jira_key || '',
        item.title || '',
        item.description || '',
        item.handle_process || '',
        item.affected_service || '',
        item.event_reason_type || '',
        item.recorder || '',
        item.recorder_name || '',
        item.owner || '',
        item.owner_name || '',
        normalizeEventSystemText(item.system),
        (item.system_ids || []).join(' ')
      ]
        .join(' ')
        .toLowerCase()
      if (!hay.includes(kw)) return false
    }
    return true
  })
})

const listPager = useClientPagination(filteredListItems, 10)

watch([archiveScope, filterMode, searchKeyword, sourceFilter, startDateFilter, endDateFilter, mineOnly], () => {
  listPager.resetPage()
})

async function loadList(silent = false) {
  if (props.embedded) return
  const seq = ++listReqSeq
  const targetProjectId = props.project.id
  if (!silent) {
    listLoading.value = true
    listError.value = ''
  }
  try {
    const data = await api.listProjectRemediations(targetProjectId)
    if (unmounted || seq !== listReqSeq || props.project.id !== targetProjectId) return
    listItems.value = Array.isArray(data) ? data : []
    listError.value = ''
  } catch (err) {
    if (unmounted || seq !== listReqSeq || props.project.id !== targetProjectId) return
    const msg = err instanceof ApiError && err.message ? err.message : '加载事件列表失败'
    if (!silent) {
      listItems.value = []
      listError.value = msg
    } else {
      store.notifyError(err, '刷新事件列表失败')
    }
  } finally {
    if (!unmounted && seq === listReqSeq && props.project.id === targetProjectId) {
      listLoading.value = false
    }
  }
}

// ==================== 3. 详情视图状态 ====================
const detailLoading = ref(false)
const detailError = ref('')
const detail = ref<EventRemediationDetail | null>(null)
watch(detail, (val) => {
  if (val) emit('detail-loaded', val)
})
const detailReloading = ref(false)

// 方案内联编辑（支持短期/长期独立或同时编辑，409 保留草稿）
const PLAN_MAX_LEN = 4000

interface PlanEditorState {
  open: boolean
  draft: string
  version: number
  saving: boolean
  conflictMsg: string
  conflictLatest: string | null
  refreshingConflict: boolean
  lostPermission: boolean
}

const planEditors = reactive<Record<EventRemediationPlanType, PlanEditorState>>({
  short: {
    open: false,
    draft: '',
    version: 0,
    saving: false,
    conflictMsg: '',
    conflictLatest: null,
    refreshingConflict: false,
    lostPermission: false
  },
  long: {
    open: false,
    draft: '',
    version: 0,
    saving: false,
    conflictMsg: '',
    conflictLatest: null,
    refreshingConflict: false,
    lostPermission: false
  }
})
const savingBothPlans = ref(false)
const hasAnyOpenPlanEditor = computed(() => planEditors.short.open || planEditors.long.open)

// 负责人转派（409 保留选择）
const editingOwner = ref(false)
const ownerDraft = ref('')
const ownerVersion = ref(0)
const savingOwner = ref(false)
const ownerConflictMsg = ref('')
const refreshingOwnerConflict = ref(false)
const ownerLostPermission = ref(false)

// 防止同一行重复提交状态变更
const busyTaskIds = ref<Set<number>>(new Set())

// 待办新建 / 编辑弹窗（409 保留输入）
const taskModal = reactive({
  open: false,
  editing: null as EventRemediationTask | null,
  plan: 'short' as EventRemediationPlanType,
  title: '',
  assignee: '',
  priority: 'medium' as TodoPriority,
  due_date: '',
  block_reason: '',
  error: '',
  conflictMsg: '',
  conflictLatest: null as EventRemediationTask | null,
  conflictDeleted: false,
  lostPermission: false,
  refreshingConflict: false,
  saving: false
})

// 删除待办确认弹窗
const deleteTaskModal = reactive({
  open: false,
  task: null as EventRemediationTask | null,
  submitting: false
})

const jiraTask = ref<EventRemediationTask | null>(null)
const jiraContext = computed(() =>
  jiraTask.value && props.selectedEventId
    ? {
        projectId: props.project.id,
        eventId: props.selectedEventId,
        taskId: jiraTask.value.id,
        version: jiraTask.value.version,
        canRetry: jiraTask.value.can_create_jira,
        eventSystem:
          normalizeEventSystemText(jiraTask.value.system) ||
          normalizeEventSystemText(detail.value?.event.system),
        jiraCreateConfigured: detail.value?.jira_create_configured
      }
    : undefined
)

function eventSystemText(ev: Pick<ProjectEvent, 'system'> | null | undefined): string {
  return normalizeEventSystemText(ev?.system)
}

function eventScopeSystemIds(ev: Pick<ProjectEvent, 'system_ids'> | null | undefined): string[] {
  return (ev?.system_ids || []).map((sid) => sid.trim()).filter(Boolean)
}

function resetPlanEditor(planType: EventRemediationPlanType) {
  const ed = planEditors[planType]
  ed.open = false
  ed.draft = ''
  ed.version = 0
  ed.saving = false
  ed.conflictMsg = ''
  ed.conflictLatest = null
  ed.refreshingConflict = false
  ed.lostPermission = false
}

function resetDetailEditors() {
  detailHeaderExpanded.value = false
  jiraTask.value = null
  quickAiTasksOpen.value = false
  resetPlanEditor('short')
  resetPlanEditor('long')
  savingBothPlans.value = false
  editingOwner.value = false
  ownerDraft.value = ''
  ownerConflictMsg.value = ''
  refreshingOwnerConflict.value = false
  ownerLostPermission.value = false
  taskModal.open = false
  taskModal.editing = null
  taskModal.conflictMsg = ''
  taskModal.conflictLatest = null
  taskModal.conflictDeleted = false
  taskModal.lostPermission = false
  deleteTaskModal.open = false
  deleteTaskModal.task = null
}

async function loadDetail(silent = false) {
  const eventId = props.selectedEventId
  const targetProjectId = props.project.id
  const seq = ++detailReqSeq
  if (!eventId) {
    detail.value = null
    detailLoading.value = false
    detailError.value = ''
    return null
  }
  if (!silent) {
    detailLoading.value = true
    detailError.value = ''
  } else {
    detailReloading.value = true
  }
  try {
    const data = await api.getEventRemediation(targetProjectId, eventId)
    if (
      unmounted ||
      seq !== detailReqSeq ||
      props.project.id !== targetProjectId ||
      props.selectedEventId !== eventId
    ) {
      return null
    }
    if (detail.value?.event.id === eventId && data.version < detail.value.version) return detail.value
    const isInitialEventLoad = !detail.value || detail.value.event.id !== eventId
    detail.value = data
    if (isInitialEventLoad && props.reportMode === undefined) {
      localReportMode.value = data.report_stage === 'published' ? 'preview' : 'edit'
    }
    detailError.value = ''
    return data
  } catch (err) {
    if (
      unmounted ||
      seq !== detailReqSeq ||
      props.project.id !== targetProjectId ||
      props.selectedEventId !== eventId
    ) {
      return null
    }
    const isNotFound = err instanceof ApiError && err.status === 404
    const msg = isNotFound
      ? '该事件已被删除或不存在'
      : err instanceof ApiError && err.message
        ? err.message
        : '加载事件整改详情失败'
    if (!silent || isNotFound) {
      if (isNotFound) resetDetailEditors()
      detail.value = null
      detailError.value = msg
      if (isNotFound) {
        void loadList(true)
        props.refreshProject?.()
      }
    } else {
      store.notifyError(err, '刷新事件整改详情失败')
    }
    return null
  } finally {
    if (
      !unmounted &&
      seq === detailReqSeq &&
      props.project.id === targetProjectId &&
      props.selectedEventId === eventId
    ) {
      detailLoading.value = false
      detailReloading.value = false
    }
  }
}

async function refreshAfterMutation() {
  const tasks: Promise<unknown>[] = [loadDetail(true), loadList(true)]
  if (isDateFilterActive(remDateFilter.value)) {
    tasks.push(loadRemDateHits(true))
  }
  await Promise.all(tasks)
  props.refreshProject?.()
  store.emitLiveSync('event', { projectId: props.project.id })
}

async function handleJiraUpdated() {
  const targetProjectId = props.project.id
  const activeTaskId = jiraTask.value?.id ?? null
  const [fresh] = await Promise.all([
    loadDetail(true),
    loadList(true),
    isDateFilterActive(remDateFilter.value) ? loadRemDateHits(true) : Promise.resolve()
  ])
  if (unmounted || props.project.id !== targetProjectId) return
  if (fresh && activeTaskId !== null && jiraTask.value?.id === activeTaskId) {
    const latestTask = fresh.tasks.find((t) => t.id === activeTaskId) || null
    if (latestTask) jiraTask.value = latestTask
  }
  props.refreshProject?.()
  store.emitLiveSync('event', { projectId: targetProjectId })
}

function canShowTaskJiraBtn(task: EventRemediationTask): boolean {
  return Boolean(
    !task.jira_key && (task.can_create_jira || (props.liveMeeting && task.sync_state === 'unlinked'))
  )
}

// ==================== 4. 计算属性与分页 ====================
const allShortTasks = computed<EventRemediationTask[]>(() =>
  (detail.value?.tasks || []).filter((t) => t.plan === 'short')
)

const allLongTasks = computed<EventRemediationTask[]>(() =>
  (detail.value?.tasks || []).filter((t) => t.plan === 'long')
)

function matchesDetailRemTaskDate(task: EventRemediationTask): boolean {
  if (!isRemDateActive.value) return true
  if (remHitsError.value) return false
  if (!matchesLocalTaskDateFilter(task, remDateFilter.value)) return false
  if (remHitTaskIdSet.value !== null) {
    return remHitTaskIdSet.value.has(task.id)
  }
  return !remHitsLoading.value
}

const shortTasks = computed<EventRemediationTask[]>(() =>
  allShortTasks.value.filter((t) => matchesDetailRemTaskDate(t))
)

const longTasks = computed<EventRemediationTask[]>(() =>
  allLongTasks.value.filter((t) => matchesDetailRemTaskDate(t))
)

const shortTasksPager = useClientPagination(shortTasks, 8)
const longTasksPager = useClientPagination(longTasks, 8)

useJiraStatusRefresh(() => {
  if (!store.state.user || !detail.value || detail.value.event.id !== props.selectedEventId) return {}
  const visible = [...shortTasksPager.items.value, ...longTasksPager.items.value]
  return { tasks: visible.filter(task => !busyTaskIds.value.has(task.id)) }
}, () => detailReqSeq + remHitsSeq)

const otherLinkedProjects = computed<EventRemediationProjectRef[]>(() =>
  (detail.value?.projects || []).filter((p) => p.id !== props.project.id)
)

const linkedProjectsPager = useClientPagination(otherLinkedProjects, 4)

const toggleableTaskCount = computed(() =>
  (detail.value?.tasks || []).filter((t) => t.can_toggle).length
)

const canAssignOwner = computed(() => Boolean(detail.value?.can_manage))

const activePeopleOptions = computed(() => {
  return store.selectableActivePeople.value.map((p) => ({
    id: p.id,
    name: p.name,
    role: p.role,
    disabled: false
  }))
})

function peopleOptionsWithCurrent(currentId: string | null | undefined, currentName?: string) {
  const list = activePeopleOptions.value.slice()
  const cid = (currentId || '').trim()
  if (cid && !list.some((item) => item.id === cid)) {
    const resolved = (currentName || store.personName(cid) || cid).trim()
    list.unshift({
      id: cid,
      name: `${resolved}（历史/停用）`,
      role: 'member',
      disabled: true
    })
  }
  return list
}

function isTaskOverdue(task: EventRemediationTask): boolean {
  return !task.done && Boolean(task.due_date) && task.due_date! < beijingTodayIso()
}

function summarizeTaskList(tasks: EventRemediationTask[]) {
  const total = tasks.length
  const done = tasks.filter((t) => t.done).length
  const overdue = tasks.filter((t) => isTaskOverdue(t)).length
  const rate = total > 0 ? Math.round((done / total) * 100) : 0
  return { total, done, overdue, rate }
}

const shortSummary = computed(() => summarizeTaskList(allShortTasks.value))
const longSummary = computed(() => summarizeTaskList(allLongTasks.value))

const detailOverallSummary = computed(() => {
  const total = shortSummary.value.total + longSummary.value.total
  const done = shortSummary.value.done + longSummary.value.done
  const overdue = shortSummary.value.overdue + longSummary.value.overdue
  const rate = total > 0 ? Math.round((done / total) * 100) : 0
  const allClosed = total > 0 && done === total
  return {
    total,
    done,
    overdue,
    rate,
    allClosed,
    ...remediationStatusBadge(total, done, overdue)
  }
})

function remediationStatusBadge(total: number, done: number, overdue: number) {
  if (total === 0) return { label: '待拆解方案', cls: 'tag-default' }
  if (done === total) return { label: '整改已闭环', cls: 'tag-success' }
  if (overdue > 0) return { label: `整改中 · 逾期 ${overdue}`, cls: 'tag-error' }
  return { label: `整改中 ${done}/${total}`, cls: 'tag-processing' }
}

function reportStageBadge(
  stage: EventRemediationListItem['report_stage'],
  qualityStatus?: EventRemediationListItem['quality_status']
) {
  if (stage === 'published') return { label: '报告已输出', cls: 'tag-success' }
  if (stage === 'ai_checked') return { label: '待群体评审', cls: 'tag-processing' }
  if (stage === 'sre_approved') return { label: '待 AI 质检', cls: 'tag-processing' }
  if (qualityStatus === 'failed') return { label: '质检待完善', cls: 'tag-warning' }
  return { label: '初稿编辑中', cls: 'tag-default' }
}

function onReportDetailUpdated(updated: EventRemediationDetail) {
  if (unmounted || updated.event.id !== props.selectedEventId || !detail.value ||
      updated.event.id !== detail.value.event.id || updated.version < detail.value.version) return
  detail.value = updated
  void loadList(true)
  if (isRemDateActive.value) void loadRemDateHits(true)
  props.refreshProject?.()
  store.emitLiveSync('event', { projectId: props.project.id })
}

function levelTagClass(level: string | null | undefined): string {
  const upper = (level || '').trim().toUpperCase()
  if (!upper) return 'tag-default'
  if (
    ['P0', 'P1', 'S0', 'S1', 'CRITICAL', 'HIGH', 'SEV0', 'SEV1'].includes(upper) ||
    upper.includes('严重') ||
    upper.includes('紧急')
  ) {
    return 'tag-error'
  }
  if (['P2', 'S2', 'MEDIUM', 'WARN', 'WARNING', 'SEV2'].includes(upper) || upper.includes('中')) {
    return 'tag-warning'
  }
  return 'tag-default'
}

function safeExternalUrl(url: string | null | undefined): string {
  const raw = (url || '').trim()
  if (!raw || raw.length > 2048 || /[\s\\\u0000-\u001f\u007f]/.test(raw)) return ''
  return /^https?:\/\//i.test(raw) ? raw : ''
}

function formatCompactTime(iso: string | null | undefined): string {
  if (!iso) return ''
  const text = formatDateTime(iso)
  return text === '—' ? '' : text.slice(0, 16)
}

function displayPerson(id: string | null | undefined, name?: string | null): string {
  const n = (name || '').trim()
  if (n) return n
  const uid = (id || '').trim()
  if (!uid) return '未指派'
  return store.personName(uid)
}

function displayRecorder(ev: EventRemediationDetail['event']): string {
  if (ev.source === 'collected') {
    const rawId = (ev.recorder || '').trim()
    if (!rawId || isReservedAdminAccount(rawId) || rawId.toLowerCase() === 'system') {
      return '系统自动采集'
    }
    const resolved = (ev.recorder_name || store.personName(rawId) || '').trim()
    if (!resolved || resolved === '—' || resolved === '系统管理员' || isReservedAdminAccount(resolved)) {
      return '系统自动采集'
    }
    return resolved
  }
  return ev.recorder_name || (ev.recorder ? store.personName(ev.recorder) : '—')
}

function startEditOwner() {
  if (!detail.value || !canAssignOwner.value) return
  ownerVersion.value = detail.value.version
  ownerDraft.value = detail.value.owner || ''
  ownerConflictMsg.value = ''
  ownerLostPermission.value = false
  editingOwner.value = true
}

function cancelEditOwner() {
  if (savingOwner.value) return
  editingOwner.value = false
  ownerConflictMsg.value = ''
  ownerLostPermission.value = false
}

async function saveOwner() {
  const cur = detail.value
  if (!cur || savingOwner.value || refreshingOwnerConflict.value) return
  if (!canAssignOwner.value || ownerLostPermission.value) {
    ownerLostPermission.value = true
    ownerConflictMsg.value = '当前账号已无权调整事件负责人，请取消关闭。'
    return
  }
  const nextOwner = ownerDraft.value.trim()
  if (!nextOwner) {
    ownerConflictMsg.value = '请选择事件负责人'
    return
  }
  const targetProjectId = props.project.id
  const targetEventId = cur.event.id
  savingOwner.value = true
  ownerConflictMsg.value = ''
  try {
    await api.updateEventRemediation(targetProjectId, targetEventId, {
      version: ownerVersion.value,
      owner: nextOwner
    })
    if (unmounted || props.project.id !== targetProjectId || props.selectedEventId !== targetEventId) return
    editingOwner.value = false
    ownerLostPermission.value = false
    store.toast('事件负责人已更新', 'success')
    await refreshAfterMutation()
  } catch (err) {
    if (unmounted || props.project.id !== targetProjectId || props.selectedEventId !== targetEventId) return
    if (err instanceof ApiError && err.status === 409) {
      ownerConflictMsg.value =
        err.message || '整改资料已被其他人修改，当前选择的负责人已保留，请刷新最新版核对后重提。'
    } else {
      store.notifyError(err, '更新事件负责人失败')
    }
  } finally {
    savingOwner.value = false
  }
}

async function refreshOwnerConflict() {
  if (refreshingOwnerConflict.value) return
  refreshingOwnerConflict.value = true
  try {
    const fresh = await loadDetail(true)
    if (!fresh) return
    ownerVersion.value = fresh.version
    if (!fresh.can_manage) {
      ownerLostPermission.value = true
      ownerConflictMsg.value = '您已不再具备该事件负责人的调整权限，请取消关闭编辑。'
      return
    }
    ownerLostPermission.value = false
    ownerConflictMsg.value = '已刷新服务器最新版（当前所选负责人已保留，确认后可重新保存）'
  } finally {
    refreshingOwnerConflict.value = false
  }
}

function startEditPlan(planType: EventRemediationPlanType) {
  if (!detail.value || !detail.value.can_manage) return
  const ed = planEditors[planType]
  ed.open = true
  ed.version = detail.value.version
  ed.draft = planType === 'short' ? detail.value.short_plan || '' : detail.value.long_plan || ''
  ed.conflictMsg = ''
  ed.conflictLatest = null
  ed.lostPermission = false
}

function cancelEditPlan(planType: EventRemediationPlanType) {
  const ed = planEditors[planType]
  if (ed.saving || savingBothPlans.value) return
  resetPlanEditor(planType)
}

async function refreshPlanConflict(planType: EventRemediationPlanType) {
  const ed = planEditors[planType]
  if (!ed.open || ed.refreshingConflict) return
  ed.refreshingConflict = true
  try {
    const fresh = await loadDetail(true)
    if (fresh && ed.open) {
      ed.version = fresh.version
      ed.conflictLatest = planType === 'short' ? fresh.short_plan || '' : fresh.long_plan || ''
      if (!fresh.can_manage) {
        ed.lostPermission = true
        ed.conflictMsg = '您已不再具备该事件方案的编辑权限，当前草稿已保留供复制，请取消关闭。'
        return
      }
      ed.lostPermission = false
      store.toast('已拉取服务器最新版方案，当前输入草稿已保留', 'info')
    }
  } finally {
    ed.refreshingConflict = false
  }
}

async function savePlan(planType: EventRemediationPlanType) {
  const cur = detail.value
  const ed = planEditors[planType]
  if (!cur || !ed.open || ed.saving || ed.refreshingConflict || savingBothPlans.value) return
  if (!cur.can_manage || ed.lostPermission) {
    ed.lostPermission = true
    ed.conflictMsg = '当前账号已无权保存该方案，请先复制所需草稿后取消。'
    return
  }
  const targetProjectId = props.project.id
  const targetEventId = cur.event.id
  const otherType: EventRemediationPlanType = planType === 'short' ? 'long' : 'short'
  const prevOtherServerVal = otherType === 'short' ? cur.short_plan || '' : cur.long_plan || ''
  ed.saving = true
  try {
    const patch =
      planType === 'short'
        ? { version: ed.version, short_plan: ed.draft.trim() }
        : { version: ed.version, long_plan: ed.draft.trim() }
    await api.updateEventRemediation(targetProjectId, targetEventId, patch)
    if (unmounted || props.project.id !== targetProjectId || props.selectedEventId !== targetEventId) return
    resetPlanEditor(planType)
    store.toast(`${planType === 'short' ? '短期' : '长期'}解决方案已保存`, 'success')
    await refreshAfterMutation()
    if (detail.value && planEditors[otherType].open && !planEditors[otherType].conflictMsg) {
      const nextOtherServerVal =
        otherType === 'short' ? detail.value.short_plan || '' : detail.value.long_plan || ''
      if (nextOtherServerVal === prevOtherServerVal) {
        planEditors[otherType].version = detail.value.version
      }
    }
  } catch (err) {
    if (unmounted || props.project.id !== targetProjectId || props.selectedEventId !== targetEventId) return
    if (err instanceof ApiError && err.status === 409) {
      ed.conflictMsg =
        err.message || '该方案已被其他人更新，当前草稿已保留。请核对最新版后重新提交。'
      await refreshPlanConflict(planType)
    } else {
      store.notifyError(err, '保存解决方案失败')
    }
  } finally {
    ed.saving = false
  }
}

async function saveBothPlans() {
  const cur = detail.value
  if (
    !cur ||
    !planEditors.short.open ||
    !planEditors.long.open ||
    savingBothPlans.value ||
    planEditors.short.saving ||
    planEditors.long.saving
  ) {
    return
  }
  if (!cur.can_manage || planEditors.short.lostPermission || planEditors.long.lostPermission) {
    store.toast('当前账号无权保存整改方案', 'error')
    return
  }
  const targetProjectId = props.project.id
  const targetEventId = cur.event.id
  const baseVersion = Math.max(planEditors.short.version, planEditors.long.version)
  savingBothPlans.value = true
  try {
    await api.updateEventRemediation(targetProjectId, targetEventId, {
      version: baseVersion,
      short_plan: planEditors.short.draft.trim(),
      long_plan: planEditors.long.draft.trim()
    })
    if (unmounted || props.project.id !== targetProjectId || props.selectedEventId !== targetEventId) return
    resetPlanEditor('short')
    resetPlanEditor('long')
    store.toast('短期与长期解决方案已同步保存', 'success')
    await refreshAfterMutation()
  } catch (err) {
    if (unmounted || props.project.id !== targetProjectId || props.selectedEventId !== targetEventId) return
    if (err instanceof ApiError && err.status === 409) {
      const msg =
        err.message || '整改方案已被其他人更新，当前草稿已保留。请核对最新版后重新提交。'
      planEditors.short.conflictMsg = msg
      planEditors.long.conflictMsg = msg
      await Promise.all([refreshPlanConflict('short'), refreshPlanConflict('long')])
    } else {
      store.notifyError(err, '保存解决方案失败')
    }
  } finally {
    savingBothPlans.value = false
  }
}

const eventAiMode = ref<'event' | 'remediation'>('event')
const canWriteProjectNote = computed(() => canPublishNote(props.project, store))

async function onSaveEventAsNote(doc: WritingGenerateResponse, done: () => void) {
  const cur = detail.value
  if (!cur || !props.selectedEventId) return
  const parts = (doc.sections || [])
    .filter((s) => !['', '—', '暂无可核实记录。', '暂无可核实记录'].includes((s.text || '').trim()))
    .map((s) => `## ${s.label}\n${s.text.trim()}`)
  const content = parts.join('\n\n').trim()
  if (!content) {
    store.toast('当前复盘结果暂无可核实内容', 'info')
    return
  }
  const title = `【事件复盘】${cur.event.title}`.slice(0, 80)
  const moved = await bringToProjectBoard(router, route.fullPath, {
    scene: 'knowledge',
    project_id: props.project.id,
    title,
    content: content.slice(0, 10000),
    category: 'troubleshooting',
    event_ids: [props.selectedEventId]
  })
  if (moved) {
    done()
  }
}

function onApplyRemediationDraft(doc: WritingGenerateResponse, done: () => void) {
  const cur = detail.value
  if (!cur?.can_manage || doc.scene !== 'remediation') return
  // Only the two sections dedicated to measures can be copied into a plan.
  const section = (key: 'results' | 'plans') => {
    const text = doc.sections.find((s) => s.key === key)?.text.trim() || ''
    return ['—', '暂无可核实记录。', '暂无可核实记录'].includes(text) ? '' : text
  }
  const shortText = section('results')
  const longText = section('plans')
  if (!shortText && !longText) {
    store.toast('当前生成结果暂无可核实记录，未覆盖当前整改方案', 'info')
    return
  }

  if (shortText.length > PLAN_MAX_LEN || longText.length > PLAN_MAX_LEN) {
    store.toast(`未填入，已保留生成结果。请将短期和长期方案各缩减至 ${PLAN_MAX_LEN} 字以内再试。`, 'error')
    return
  }
  const targets = [shortText && planEditors.short, longText && planEditors.long]
  if (savingBothPlans.value || targets.some(ed => ed && (ed.saving || ed.refreshingConflict || ed.lostPermission || ed.conflictMsg))) {
    store.toast('未填入，已保留生成结果。请先处理正在保存或有冲突的方案，并确认编辑权限。', 'info')
    return
  }

  const existingShort = (
    planEditors.short.open ? planEditors.short.draft : cur.short_plan || ''
  ).trim()
  const existingLong = (
    planEditors.long.open ? planEditors.long.draft : cur.long_plan || ''
  ).trim()

  if ((shortText && existingShort) || (longText && existingLong)) {
    const ok = window.confirm(
      '当前短期或长期解决方案已有内容，是否使用生成方案覆盖编辑框内容？（仅填入编辑框，不会自动保存）'
    )
    if (!ok) return
  }

  if (shortText) {
    planEditors.short.open = true
    planEditors.short.version = cur.version
    planEditors.short.draft = shortText
    planEditors.short.conflictMsg = ''
    planEditors.short.conflictLatest = null
    planEditors.short.lostPermission = false
  }
  if (longText) {
    planEditors.long.open = true
    planEditors.long.version = cur.version
    planEditors.long.draft = longText
    planEditors.long.conflictMsg = ''
    planEditors.long.conflictLatest = null
    planEditors.long.lostPermission = false
  }

  done()
  focusDraftField(`rem-plan-${props.selectedEventId}-${shortText ? 'short' : 'long'}`)
  store.toast('已填入整改方案编辑框，请核对后点击「保存方案」', 'success')
}

// ==================== 6. 待办增改删与完成状态 ====================
function markTaskBusy(taskId: number, busy: boolean) {
  const next = new Set(busyTaskIds.value)
  if (busy) next.add(taskId)
  else next.delete(taskId)
  busyTaskIds.value = next
}

async function handleToggleTaskDone(task: EventRemediationTask) {
  const cur = detail.value
  if (!cur || !task.can_toggle || busyTaskIds.value.has(task.id)) return
  const targetProjectId = props.project.id
  const targetEventId = cur.event.id
  markTaskBusy(task.id, true)
  try {
    // 严格遵守契约：切换完成状态仅传 { version, done }，确保跟进人局部可写兼容服务端校验
    await api.updateEventRemediationTask(targetProjectId, targetEventId, task.id, {
      version: task.version,
      done: !task.done
    })
    if (unmounted || props.project.id !== targetProjectId || props.selectedEventId !== targetEventId) return
    store.toast(task.done ? '待办已重新打开' : '待办已标记完成', 'success')
    await refreshAfterMutation()
  } catch (err) {
    if (unmounted || props.project.id !== targetProjectId || props.selectedEventId !== targetEventId) return
    if (err instanceof ApiError && err.status === 409) {
      store.toast(err.message || '该待办已被其他人更新，已刷新最新状态', 'error', 3600)
      await refreshAfterMutation()
    } else {
      store.notifyError(err, '更新待办状态失败')
    }
  } finally {
    markTaskBusy(task.id, false)
  }
}

function openCreateTaskModal(plan: EventRemediationPlanType) {
  const cur = detail.value
  if (!cur || !cur.can_manage) return
  taskModal.editing = null
  taskModal.plan = plan
  taskModal.title = ''
  const defaultAssignee =
    (cur.owner && activePeopleOptions.value.some((p) => p.id === cur.owner) && cur.owner) ||
    (store.state.user?.id && activePeopleOptions.value.some((p) => p.id === store.state.user?.id) && store.state.user?.id) ||
    activePeopleOptions.value[0]?.id ||
    ''
  taskModal.assignee = defaultAssignee
  taskModal.priority = 'medium'
  taskModal.due_date = ''
  taskModal.block_reason = ''
  taskModal.error = ''
  taskModal.conflictMsg = ''
  taskModal.conflictLatest = null
  taskModal.conflictDeleted = false
  taskModal.lostPermission = false
  taskModal.saving = false
  taskModal.open = true
}

function openEditTaskModal(task: EventRemediationTask) {
  const cur = detail.value
  if (!cur || !cur.can_manage) return
  taskModal.editing = { ...task }
  taskModal.plan = task.plan
  taskModal.title = task.title || ''
  taskModal.assignee = task.assignee || ''
  taskModal.priority = task.priority || 'medium'
  taskModal.due_date = task.due_date || ''
  taskModal.block_reason = task.block_reason || ''
  taskModal.error = ''
  taskModal.conflictMsg = ''
  taskModal.conflictLatest = null
  taskModal.conflictDeleted = false
  taskModal.lostPermission = false
  taskModal.saving = false
  taskModal.open = true
}

function closeTaskModal() {
  if (taskModal.saving) return
  taskModal.open = false
  taskModal.editing = null
  taskModal.conflictMsg = ''
  taskModal.conflictLatest = null
  taskModal.conflictDeleted = false
  taskModal.lostPermission = false
}

const taskAssigneeHistoricalWarning = computed(() => {
  const uid = taskModal.assignee.trim()
  if (!uid || !taskModal.editing || uid !== taskModal.editing.assignee) return ''
  const person = store.personOf(uid)
  if (person && !person.active) {
    return taskModal.editing.done
      ? '原跟进人已停用；该待办已完成，不更改跟进人将保留历史记录。'
      : '原跟进人已停用，请更换为启用中的人员后再保存。'
  }
  if (person && person.role === 'pending') {
    return '原跟进人尚未开通，请更换为启用中的人员后再保存。'
  }
  return ''
})

async function refreshTaskConflict() {
  const editing = taskModal.editing
  if (!editing || taskModal.refreshingConflict) return
  taskModal.refreshingConflict = true
  try {
    const fresh = await loadDetail(true)
    if (!fresh) return
    const latest = fresh.tasks.find((t) => t.id === editing.id) || null
    taskModal.conflictLatest = latest
    if (!fresh.can_manage) {
      taskModal.lostPermission = true
      taskModal.conflictDeleted = !latest
      taskModal.conflictMsg = '您已不再具备该事件整改待办的管理权限，当前输入已保留供复制，请关闭弹窗。'
    } else if (latest) {
      taskModal.lostPermission = false
      taskModal.conflictDeleted = false
      taskModal.editing = { ...latest }
      store.toast('已刷新该待办最新版，当前表单输入已保留', 'info')
    } else {
      taskModal.conflictDeleted = true
      taskModal.conflictMsg = '该待办已被其他人删除，无法重新提交，请关闭弹窗核对列表。'
    }
  } finally {
    taskModal.refreshingConflict = false
  }
}

async function submitTaskModal(withJira = false) {
  const cur = detail.value
  if (!cur || taskModal.saving || taskModal.refreshingConflict) return
  if (taskModal.conflictDeleted) {
    taskModal.error = '该待办已被其他人删除，请关闭弹窗核对列表'
    return
  }
  if (!cur.can_manage || taskModal.lostPermission) {
    taskModal.lostPermission = true
    taskModal.error = '当前账号已无权操作该整改待办，请关闭弹窗'
    return
  }
  taskModal.error = ''
  const title = taskModal.title.trim()
  const assignee = taskModal.assignee.trim()
  if (!title) {
    taskModal.error = '请填写待办内容'
    return
  }
  if (!assignee) {
    taskModal.error = '请选择跟进人'
    return
  }
  const selectedPerson = store.personOf(assignee)
  const isInvalidPerson = Boolean(
    selectedPerson && (!selectedPerson.active || selectedPerson.role === 'pending')
  )
  const isUnchangedOnEdit = Boolean(taskModal.editing && assignee === taskModal.editing.assignee)
  const isPreservedHistoricalAdmin = Boolean(
    isUnchangedOnEdit && store.isPickerHiddenPerson(assignee)
  )
  const allowUnchangedInactiveDone = Boolean(
    isUnchangedOnEdit && taskModal.editing?.done && selectedPerson && !selectedPerson.active && selectedPerson.role !== 'pending'
  )
  if (isInvalidPerson && !allowUnchangedInactiveDone) {
    taskModal.error =
      selectedPerson?.role === 'pending'
        ? '待开通账号不能作为跟进人，请选择启用中的人员'
        : '当前跟进人已停用，请更换为启用中的人员后再保存'
    return
  }
  if (!isPreservedHistoricalAdmin && !allowUnchangedInactiveDone && !activePeopleOptions.value.some((p) => p.id === assignee)) {
    taskModal.error = '请选择启用中的有效跟进人'
    return
  }
  const targetProjectId = props.project.id
  const targetEventId = cur.event.id
  taskModal.saving = true
  try {
    if (taskModal.editing) {
      const patch: {
        version: number
        plan: EventRemediationPlanType
        title: string
        assignee?: string
        priority: TodoPriority
        due_date: string | null
        block_reason: string
      } = {
        version: taskModal.editing.version,
        plan: taskModal.plan,
        title,
        priority: taskModal.priority,
        due_date: taskModal.due_date || null,
        block_reason: taskModal.block_reason.trim()
      }
      if (!isUnchangedOnEdit || (!allowUnchangedInactiveDone && !isPreservedHistoricalAdmin)) {
        patch.assignee = assignee
      }
      await api.updateEventRemediationTask(targetProjectId, targetEventId, taskModal.editing.id, patch)
      if (unmounted || props.project.id !== targetProjectId || props.selectedEventId !== targetEventId) return
      taskModal.open = false
      taskModal.editing = null
      store.toast('整改待办已更新', 'success')
    } else {
      const saved = await api.createEventRemediationTask(targetProjectId, targetEventId, {
        plan: taskModal.plan,
        title,
        assignee,
        priority: taskModal.priority,
        due_date: taskModal.due_date || null,
        block_reason: taskModal.block_reason.trim()
      })
      if (unmounted || props.project.id !== targetProjectId || props.selectedEventId !== targetEventId) return
      taskModal.open = false
      store.toast('已新增整改待办', 'success')
      if (withJira && saved.can_create_jira) jiraTask.value = saved
    }
    await refreshAfterMutation()
  } catch (err) {
    if (unmounted || props.project.id !== targetProjectId || props.selectedEventId !== targetEventId) return
    if (err instanceof ApiError && err.status === 409 && taskModal.editing) {
      taskModal.conflictMsg =
        err.message || '该待办已被其他人修改，当前输入已保留。请核对最新版后重提。'
      await refreshTaskConflict()
    } else {
      store.notifyError(err, taskModal.editing ? '更新待办失败' : '新增待办失败')
    }
  } finally {
    taskModal.saving = false
  }
}

function askDeleteTask(task: EventRemediationTask) {
  if (!detail.value?.can_manage) return
  deleteTaskModal.task = task
  deleteTaskModal.submitting = false
  deleteTaskModal.open = true
}

async function confirmDeleteTask() {
  const cur = detail.value
  const target = deleteTaskModal.task
  if (!cur || !target || !cur.can_manage || deleteTaskModal.submitting) return
  const targetProjectId = props.project.id
  const targetEventId = cur.event.id
  deleteTaskModal.submitting = true
  try {
    await api.deleteEventRemediationTask(targetProjectId, targetEventId, target.id, target.version)
    if (unmounted || props.project.id !== targetProjectId || props.selectedEventId !== targetEventId) return
    deleteTaskModal.open = false
    deleteTaskModal.task = null
    store.toast('整改待办已删除', 'success')
    await refreshAfterMutation()
  } catch (err) {
    if (unmounted || props.project.id !== targetProjectId || props.selectedEventId !== targetEventId) return
    if (err instanceof ApiError && err.status === 409) {
      deleteTaskModal.open = false
      deleteTaskModal.task = null
      store.toast(err.message || '该待办版本已变化，已刷新最新数据', 'error', 3600)
      await refreshAfterMutation()
    } else {
      store.notifyError(err, '删除待办失败')
    }
  } finally {
    deleteTaskModal.submitting = false
  }
}

// ==================== 7. 导航与监听 ====================
function openEventDetail(eventId: number) {
  emit('select-event', eventId)
}

function backToList() {
  emit('select-event', null)
}

function jumpToLinkedProject(refItem: EventRemediationProjectRef) {
  emit('jump-project-event', refItem)
}

async function handleRecordSaved() {
  const tasks: Promise<unknown>[] = [loadList(true)]
  if (isRemDateActive.value) tasks.push(loadRemDateHits(true))
  if (props.selectedEventId) tasks.push(loadDetail(true))
  const projRefresh = props.refreshProject?.()
  if (projRefresh) tasks.push(Promise.resolve(projRefresh))
  await Promise.all(tasks)
}

async function handleRecordDeleted(deletedId: number) {
  if (props.selectedEventId === deletedId) {
    backToList()
  }
  const tasks: Promise<unknown>[] = [loadList(true)]
  if (isRemDateActive.value) tasks.push(loadRemDateHits(true))
  const projRefresh = props.refreshProject?.()
  if (projRefresh) tasks.push(Promise.resolve(projRefresh))
  await Promise.all(tasks)
}

function refreshDetail() {
  void loadDetail(true)
  if (isRemDateActive.value) void loadRemDateHits(true)
}

function refreshListAndProject(silent = false) {
  if (isRemDateActive.value) void loadRemDateHits(silent)
  void loadList(silent)
  props.refreshProject?.()
}

watch(
  remDateQuerySignature,
  () => {
    if (isCompletedDateFilterActive(remDateFilter.value) && filterMode.value === 'open_remediation') {
      filterMode.value = 'all'
    }
    void loadRemDateHits(false)
  },
  { immediate: true }
)

watch(
  () => route.query,
  (q) => {
    const parsedRem = parseDateFilterFromQuery(q as Record<string, unknown>, 'rem_')
    if (isDateFilterActive(parsedRem) || isDateFilterActive(remDateFilter.value)) {
      const curSer = JSON.stringify(serializeDateFilterToQuery(remDateFilter.value, 'rem_'))
      const nextSer = JSON.stringify(serializeDateFilterToQuery(parsedRem, 'rem_'))
      if (curSer !== nextSer) {
        remDateFilter.value = parsedRem
      }
    }
  }
)

watch(
  () => props.project.id,
  () => {
    ++listReqSeq
    ++detailReqSeq
    cancelRemHitsRequest()
    remHitEventCountMap.value = null
    remHitTaskIdSet.value = null
    remHitsError.value = ''
    remDateFilter.value = parseDateFilterFromQuery(route.query as Record<string, unknown>, 'rem_')
    resetDetailEditors()
    recordModalsRef.value?.closeAll()
    listItems.value = []
    detail.value = null
    filterMode.value = 'all'
    searchKeyword.value = ''
    sourceFilter.value = ''
    startDateFilter.value = ''
    endDateFilter.value = ''
    mineOnly.value = false
    advancedFiltersOpen.value = false
    listPager.resetPage()
    shortTasksPager.resetPage()
    longTasksPager.resetPage()
    linkedProjectsPager.resetPage()
    void loadList(false)
    if (isDateFilterActive(remDateFilter.value)) {
      void loadRemDateHits(false)
    }
    if (props.selectedEventId) {
      void loadDetail(false)
    }
  }
)

watch(
  () => props.selectedEventId,
  (nextId, prevId) => {
    if (nextId === prevId) return
    ++detailReqSeq
    resetDetailEditors()
    detailWorkspaceTab.value = 'report'
    detail.value = null
    shortTasksPager.resetPage()
    longTasksPager.resetPage()
    linkedProjectsPager.resetPage()
    if (nextId) {
      void loadDetail(false)
    } else {
      void loadList(true)
    }
  }
)

let offSync: (() => void) | null = null

onMounted(() => {
  void loadList(false)
  if (props.selectedEventId) {
    void loadDetail(false)
  }
  offSync = store.onLiveSync((ev) => {
    if (ev.kind !== 'event') return
    void loadList(true)
    if (isDateFilterActive(remDateFilter.value)) {
      void loadRemDateHits(true)
    }
    if (
      props.selectedEventId &&
      !hasAnyOpenPlanEditor.value &&
      !editingOwner.value &&
      !taskModal.open
    ) {
      void loadDetail(true)
    }
  })
})

onBeforeUnmount(() => {
  unmounted = true
  if (sharedPopoverTimer) {
    clearTimeout(sharedPopoverTimer)
    sharedPopoverTimer = null
  }
  cancelRemHitsRequest()
  ++listReqSeq
  ++detailReqSeq
  if (offSync) offSync()
})

defineExpose({
  hasUnsavedDraft: () => Boolean(reportWorkspaceRef.value?.hasUnsavedDraft?.() || hasAnyOpenPlanEditor.value),
  toggleArchive: handleToggleDetailArchive,
  togglingArchive,
  toggleHeader: () => { detailHeaderExpanded.value = !detailHeaderExpanded.value },
  headerExpanded: detailHeaderExpanded,
  refreshDetail,
  openAiDraft: () => reportWorkspaceRef.value?.triggerAiDraft?.(),
  openAiTasks: () => { quickAiTasksOpen.value = true },
  openQualityModal: () => reportWorkspaceRef.value?.openQualityModal?.(),
  openEditEvent: () => { if (detail.value) recordModalsRef.value?.openEdit(detail.value.event) },
  openBackfillOccurredAt: () => { if (detail.value) recordModalsRef.value?.openOccurredAt(detail.value.event) }
})
</script>

<template>
  <div class="remediation-root">
    <!-- ==================== 视图二：单事件整改详情 ==================== -->
    <template v-if="selectedEventId !== null">
      <div v-if="detailLoading && !detail" class="panel">
        <div class="skeleton" style="width: 38%; height: 1.4em" />
        <div class="skeleton" style="width: 82%" />
        <div class="skeleton" style="width: 68%" />
      </div>

      <div v-else-if="detailError && !detail" class="panel empty">
        <div class="ico">!</div>
        <p>{{ detailError }}</p>
        <div class="flex gap-2 justify-center">
          <button type="button" class="btn btn-sm" @click="backToList">‹ 返回事件列表</button>
          <button type="button" class="btn btn-primary btn-sm" @click="loadDetail(false)">重试加载</button>
        </div>
      </div>

      <div v-else-if="detail" class="rem-detail-flow">
        <!-- 权限边界提示条 -->
        <div v-if="!detail.can_manage" class="rem-banner rem-banner-readonly">
          <div class="rem-banner-main">
            <template v-if="toggleableTaskCount > 0">
              <b>仅可更新本人待办：</b>
              <span>
                负责人为 {{ displayPerson(detail.owner, detail.owner_name) }}，方案只读，可切换名下
                <b>{{ toggleableTaskCount }}</b> 条待办完成状态。
              </span>
            </template>
            <template v-else>
              <b>整改只读：</b>
              <span>
                本项目的 SRE 汇报人、SRE 跟进人、事件负责人和管理员可编辑整改。
              </span>
            </template>
          </div>
          <button type="button" class="btn btn-sm" @click="emit('open-summaries')">
            项目总结 ›
          </button>
        </div>

        <!-- 已归档事件提示条 -->
        <div v-if="detailArchived" class="rem-banner rem-banner-archived">
          <div class="rem-banner-main">
            <b>已归档事件：</b>
            <span>当前事件状态为「已归档」，后续新建会议将不再自动拉取该事件。</span>
          </div>
          <button
            v-if="detail.can_manage"
            type="button"
            class="btn btn-sm btn-primary"
            :disabled="togglingArchive"
            @click="handleToggleDetailArchive"
          >
            {{ togglingArchive ? '处理中…' : '恢复进行中' }}
          </button>
        </div>

        <!-- 事件头部、双状态轴与上游事实（默认收起成单行顶条，点击展开概览与进度，主工作区直接上顶；会中精简模式默认隐藏） -->
        <section
          v-show="!compactChrome"
          class="panel rem-card"
          :class="{ 'rem-card-collapsed': !detailHeaderExpanded }"
        >
          <div class="rem-detail-head">
            <div class="rem-detail-head-main">
              <div class="rem-title-row">
                <button v-if="!embedded" type="button" class="btn btn-sm" @click="backToList">‹ 返回事件列表</button>
                <span
                  v-if="detail.event.level"
                  class="tag"
                  :class="levelTagClass(detail.event.level)"
                >
                  {{ detail.event.level }}
                </span>
                <span v-if="detail.event.jira_key" class="tag tag-processing t-num">
                  {{ detail.event.jira_key }}
                </span>
                <span v-else class="tag tag-default">人工登记 · 无 Jira Key</span>

                <span
                  class="tag"
                  :class="detailArchived ? 'tag-default rem-archived-tag' : 'tag-success'"
                >
                  {{ detailArchived ? '已归档' : '进行中' }}
                </span>

                <span
                  v-if="!detailHeaderExpanded"
                  class="tag"
                  :class="detailOverallSummary.cls"
                >
                  {{ detailOverallSummary.label }} ({{ detailOverallSummary.rate }}%)
                </span>
                <span v-if="!detailHeaderExpanded && eventSystemText(detail.event)" class="tag tag-default">
                  {{ eventSystemText(detail.event) }}
                </span>

                <!-- 跨项目共享事件（隐藏式悬浮/点击气泡，不占顶栏高度） -->
                <div
                  v-if="detail.projects.length > 1"
                  class="rem-shared-popover-host"
                  @mouseenter="openSharedPopover"
                  @mouseleave="scheduleCloseSharedPopover"
                >
                  <button
                    type="button"
                    class="btn btn-sm rem-shared-trigger"
                    :aria-expanded="sharedPopoverOpen"
                    @click="toggleSharedPopoverPin"
                  >
                    <span>共享事件 ({{ detail.projects.length }} 项目)</span>
                    <span aria-hidden="true">▾</span>
                  </button>
                  <div
                    v-show="sharedPopoverOpen"
                    class="rem-shared-popover"
                    role="region"
                    aria-label="跨项目共享关联"
                  >
                    <div class="t-xs t-2 mb-2">
                      关联 <b>{{ detail.projects.length }}</b> 个项目，方案与待办状态实时同步。
                    </div>
                    <div v-if="otherLinkedProjects.length > 0" class="rem-linked-actions">
                      <button
                        v-for="op in linkedProjectsPager.items.value"
                        :key="`${op.id}-${op.event_id}`"
                        type="button"
                        class="btn btn-sm btn-primary"
                        @click="jumpToLinkedProject(op)"
                      >
                        切至「{{ op.name }}」 ›
                      </button>
                      <CompactPagination
                        v-if="linkedProjectsPager.totalPages.value > 1"
                        v-model:page="linkedProjectsPager.page.value"
                        :page-size="linkedProjectsPager.pageSize.value"
                        :total="linkedProjectsPager.total.value"
                        compact
                        hide-single-page
                        unit="个项目"
                      />
                    </div>
                  </div>
                </div>
              </div>

              <div v-show="detailHeaderExpanded" class="rem-meta-strip">
                <span class="rem-meta-item">
                  <span class="meta-k">故障发生时间</span>
                  <span v-if="detail.event.occurred_at" class="t-num">
                    {{ formatCompactTime(detail.event.occurred_at) }}
                  </span>
                  <span v-else class="tag tag-warning">待补录</span>
                </span>

                <span class="rem-meta-item">
                  <span class="meta-k">事件负责人</span>
                  <template v-if="!editingOwner">
                    <b :class="{ 't-3': !detail.owner }">
                      {{ displayPerson(detail.owner, detail.owner_name) }}
                    </b>
                    <button
                      v-if="canAssignOwner"
                      type="button"
                      class="link-action"
                      @click="startEditOwner"
                    >
                      {{ detail.owner ? '转派负责人' : '指派负责人' }}
                    </button>
                  </template>
                  <span v-else class="rem-owner-editor">
                    <select
                      v-model="ownerDraft"
                      class="select select-compact"
                      aria-label="选择事件负责人"
                      :disabled="savingOwner"
                    >
                      <option value="" disabled>请选择负责人</option>
                      <option
                        v-for="opt in peopleOptionsWithCurrent(detail.owner, detail.owner_name)"
                        :key="opt.id"
                        :value="opt.id"
                        :disabled="opt.disabled"
                      >
                        {{ opt.name }}
                      </option>
                    </select>
                    <button
                      type="button"
                      class="btn btn-sm btn-primary"
                      :disabled="
                        savingOwner ||
                        refreshingOwnerConflict ||
                        ownerLostPermission ||
                        !canAssignOwner ||
                        !ownerDraft ||
                        ownerDraft === detail.owner
                      "
                      @click="saveOwner"
                    >
                      {{ savingOwner ? '保存中…' : detail.owner ? '确认转派' : '确认指派' }}
                    </button>
                    <button
                      type="button"
                      class="btn btn-sm"
                      :disabled="savingOwner"
                      @click="cancelEditOwner"
                    >
                      取消
                    </button>
                    <span v-if="detail.projects.length > 1" class="t-xs t-2">
                      负责人变更将同步到 {{ detail.projects.length }} 个关联项目
                    </span>
                  </span>
                </span>

                <span v-if="detail.event.affected_service" class="rem-meta-item">
                  <span class="meta-k">影响服务</span>
                  <span>{{ detail.event.affected_service }}</span>
                </span>

                <span v-if="eventSystemText(detail.event)" class="rem-meta-item">
                  <span class="meta-k">所属系统</span>
                  <span class="tag tag-default">{{ eventSystemText(detail.event) }}</span>
                </span>
              </div>

              <div v-if="ownerConflictMsg" class="rem-conflict-box mt-2">
                <span>⚠ {{ ownerConflictMsg }}</span>
                <button
                  v-if="!ownerLostPermission"
                  type="button"
                  class="btn btn-sm"
                  :disabled="refreshingOwnerConflict || savingOwner"
                  @click="refreshOwnerConflict"
                >
                  {{ refreshingOwnerConflict ? '刷新中…' : '刷新最新版核对' }}
                </button>
              </div>
            </div>

            <div v-if="!hideDetailActionMenu" class="rem-detail-head-ops">
              <div
                v-if="!embedded"
                class="rem-inline-seg"
                role="tablist"
                aria-label="事件维护工作区切换"
              >
                <button
                  type="button"
                  role="tab"
                  class="rem-inline-seg-btn"
                  :class="{ active: detailWorkspaceTab === 'report' }"
                  :aria-selected="detailWorkspaceTab === 'report'"
                  @click="detailWorkspaceTab = 'report'"
                >
                  事件报告
                </button>
                <button
                  type="button"
                  role="tab"
                  class="rem-inline-seg-btn"
                  :class="{ active: detailWorkspaceTab === 'tasks' }"
                  :aria-selected="detailWorkspaceTab === 'tasks'"
                  @click="detailWorkspaceTab = 'tasks'"
                >
                  整改待办 <span class="t-num">{{ detailOverallSummary.done }}/{{ detailOverallSummary.total }}</span>
                </button>
              </div>
              <div
                v-if="!embedded && detailWorkspaceTab === 'report'"
                class="rem-report-mode-switch"
                role="tablist"
                aria-label="事件报告编辑与正式预览切换"
              >
                <button
                  type="button"
                  role="tab"
                  class="rem-report-mode-btn"
                  :class="{ active: activeReportMode === 'edit' }"
                  :aria-selected="activeReportMode === 'edit'"
                  :disabled="!detail.can_manage"
                  :title="!detail.can_manage ? '当前账号对该事件报告只读' : '切换到编辑报告模式'"
                  @click="activeReportMode = 'edit'"
                >
                  <span aria-hidden="true">✎</span> 编辑报告
                </button>
                <button
                  type="button"
                  role="tab"
                  class="rem-report-mode-btn"
                  :class="{ active: activeReportMode === 'preview' }"
                  :aria-selected="activeReportMode === 'preview'"
                  @click="activeReportMode = 'preview'"
                >
                  <span aria-hidden="true">📄</span> 正式预览
                </button>
              </div>
              <button
                v-if="!embedded && detail.can_manage"
                type="button"
                class="btn btn-sm"
                :disabled="togglingArchive"
                :title="detailArchived ? '取消归档并恢复为进行中' : '归档该事件（后续会议不再自动拉取）'"
                @click="handleToggleDetailArchive"
              >
                {{ togglingArchive ? '处理中…' : detailArchived ? '恢复进行中' : '事件归档' }}
              </button>
              <button
                v-if="canBackfillOccurredAt(detail.event)"
                type="button"
                class="btn btn-sm btn-primary"
                @click="recordModalsRef?.openOccurredAt(detail.event)"
              >
                补录时间
              </button>
              <ActionDropdown
                label="事件操作"
                :items="detailMoreMenuItems"
                align="right"
                stealth
                title="查看事件概览、AI 初稿、导出、归档或删除"
                @select="onDetailMoreSelect"
              />
            </div>
          </div>

          <div v-show="detailHeaderExpanded" class="rem-status-axis">
            <div class="rem-axis-info" style="flex: 1; min-width: 180px">
              <span class="t-xs t-3">整改进度（短期 + 长期）</span>
              <div class="flex items-center gap-2 flex-wrap">
                <span class="tag" :class="detailOverallSummary.cls">
                  {{ detailOverallSummary.label }}
                </span>
                <span class="t-xs t-2 t-num">
                  短期 {{ shortSummary.done }}/{{ shortSummary.total }} · 长期
                  {{ longSummary.done }}/{{ longSummary.total }}
                </span>
              </div>
            </div>
            <div class="rem-axis-bar">
              <div class="rem-progress-track">
                <div
                  class="rem-progress-fill"
                  :class="{
                    done: detailOverallSummary.allClosed,
                    overdue: !detailOverallSummary.allClosed && detailOverallSummary.overdue > 0
                  }"
                  :style="{ width: `${detailOverallSummary.rate}%` }"
                />
              </div>
              <div class="t-xs t-3 t-num text-right mt-1">{{ detailOverallSummary.rate }}%</div>
            </div>
          </div>

          <!-- 原始采集事件事实详情（随事件概览一起折叠，随时可展开核对原文） -->
          <details v-show="detailHeaderExpanded" class="rem-facts-details">
            <summary>查看原始拉取 / 登记事实（故障现象与现场应急处置原文）</summary>
            <div class="rem-facts-grid">
              <div class="rem-fact-row">
                <span class="meta-k">来源方式</span>
                <span>{{ detail.event.source === 'collected' ? '自动采集' : '人工登记' }}</span>
              </div>
              <div class="rem-fact-row">
                <span class="meta-k">记录人 / 采集源</span>
                <span>{{ displayRecorder(detail.event) }}</span>
              </div>
              <div class="rem-fact-row">
                <span class="meta-k">原因分类</span>
                <span>{{ detail.event.event_reason_type || '—' }}</span>
              </div>
              <div class="rem-fact-row">
                <span class="meta-k">最近更新时间</span>
                <span class="t-num">{{ formatCompactTime(detail.event.updated_at) || '—' }}</span>
              </div>
              <div v-if="eventScopeSystemIds(detail.event).length > 0" class="rem-fact-row">
                <span class="meta-k">采集范围</span>
                <span class="rem-chips">
                  <span
                    v-for="sid in eventScopeSystemIds(detail.event)"
                    :key="sid"
                    class="tag tag-default t-num"
                  >
                    {{ sid }}
                  </span>
                </span>
              </div>
              <div class="rem-fact-row full">
                <span class="meta-k">故障现象描述（→ 一、场景描述）</span>
                <span class="rem-pre">{{ detail.event.description || '—' }}</span>
              </div>
              <div class="rem-fact-row full">
                <span class="meta-k">现场应急处置过程（→ 三、处置方式）</span>
                <span class="rem-pre">{{ detail.event.handle_process || '—' }}</span>
              </div>
              <div v-if="safeExternalUrl(detail.event.detail_url)" class="rem-fact-row full">
                <span class="meta-k">外部详情链接</span>
                <a
                  :href="safeExternalUrl(detail.event.detail_url)"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  {{ safeExternalUrl(detail.event.detail_url) }}
                </a>
              </div>
            </div>
          </details>
        </section>

        <!-- 嵌入式会议整改待办快捷入口（非嵌入式已合并至顶行分段切换） -->
        <div
          v-show="!compactChrome && embedded && detailWorkspaceTab === 'tasks' && detail.can_manage"
          class="rem-workspace-tabs"
          role="group"
          aria-label="整改待办工具"
        >
          <div class="rem-ws-right">
            <button
              type="button"
              class="btn btn-sm btn-primary"
              @click="quickAiTasksOpen = true"
            >
              <AiMark style="width: 14px; height: 14px" />
              AI 拆解改进计划 → 待办 & Jira
            </button>
          </div>
        </div>

        <!-- 工作区一：7 步事件报告 + 5 项质量评价 + SRE 群体评审 -->
        <IncidentReportWorkspace
          v-show="detailWorkspaceTab === 'report'"
          ref="reportWorkspaceRef"
          :key="detail.event.id"
          :project-id="project.id"
          :detail="detail"
          :total-tasks="detailOverallSummary.total"
          :done-tasks="detailOverallSummary.done"
          :compact-chrome="compactChrome"
          :view-mode="activeReportMode"
          :hide-toolbar-mode-switch="true"
          :hide-toolbar-more="true"
          @update:view-mode="(m) => { activeReportMode = m }"
          @updated="onReportDetailUpdated"
          @go-tasks="detailWorkspaceTab = 'tasks'"
          @refresh="refreshDetail"
        />

        <!-- 工作区二：短期 / 长期整改待办与 Jira 跟进 -->
        <template v-if="detailWorkspaceTab === 'tasks'">
        <!-- 统一 AI 辅助入口 + 悬浮显示整改周期按钮 -->
        <div v-if="selectedEventId && selectedEventId > 0" class="rem-ai-unified">
          <div class="rem-ai-mode-row">
            <div class="rem-ai-mode-bar" role="tablist" aria-label="事件 AI 辅助模式">
              <button
                type="button"
                role="tab"
                class="pill-btn"
                :class="{ active: eventAiMode === 'event' }"
                :aria-selected="eventAiMode === 'event'"
                @click="eventAiMode = 'event'"
              >
                转沉淀项目经验
              </button>
              <button
                type="button"
                role="tab"
                class="pill-btn"
                :class="{ active: eventAiMode === 'remediation' }"
                :aria-selected="eventAiMode === 'remediation'"
                @click="eventAiMode = 'remediation'"
              >
                AI 拟定整改方案
              </button>
            </div>
            <UnifiedDateFilterBar
              v-model="remDateFilter"
              label="整改周期"
              hover-popover
              popover-align="right"
              compact
              @change="onRemDateFilterChange"
            />
          </div>
          <AiWritingPanel
            v-if="eventAiMode === 'event'"
            key="ai-event"
            scene="event"
            :project-id="project.id"
            :event-id="selectedEventId"
            compact
            :default-open="false"
            title="AI 梳理事件复盘"
            generate-label="AI 生成复盘"
            regenerate-label="重新生成"
            :apply-label="canWriteProjectNote ? '转为项目经验' : ''"
            @apply="onSaveEventAsNote"
          />
          <AiWritingPanel
            v-else
            key="ai-remediation"
            scene="remediation"
            :project-id="project.id"
            :event-id="selectedEventId"
            compact
            :default-open="false"
            title="AI 拟定整改方案"
            generate-label="AI 生成方案"
            regenerate-label="重新生成"
            :apply-label="detail.can_manage ? '填入整改方案编辑框' : ''"
            @apply="onApplyRemediationDraft"
          />
        </div>
        <div v-else class="flex justify-end">
          <UnifiedDateFilterBar
            v-model="remDateFilter"
            label="整改周期"
            hover-popover
            popover-align="right"
            compact
            @change="onRemDateFilterChange"
          />
        </div>

        <div
          v-if="isRemDateActive && remHitsError"
          class="rem-conflict-box rem-error-box"
          role="alert"
        >
          <div class="rem-conflict-top">
            <span>{{ remHitsError }}</span>
            <button
              type="button"
              class="btn btn-sm"
              :disabled="remHitsLoading"
              @click="loadRemDateHits(false)"
            >
              {{ remHitsLoading ? '重试中…' : '重试' }}
            </button>
          </div>
        </div>

        <!-- 短期解决方案 & 长期解决方案 -->
        <section
          v-for="planSec in [
            {
              type: 'short' as EventRemediationPlanType,
              title: '短期解决方案',
              summaryText: detail.short_plan,
              stat: shortSummary,
              tasks: shortTasks,
              pager: shortTasksPager
            },
            {
              type: 'long' as EventRemediationPlanType,
              title: '长期解决方案',
              summaryText: detail.long_plan,
              stat: longSummary,
              tasks: longTasks,
              pager: longTasksPager
            }
          ]"
          :key="planSec.type"
          class="panel rem-plan-card"
          :data-plan-section="planSec.type"
        >
          <div class="rem-plan-hd">
            <div class="rem-plan-title-group">
              <span class="rem-plan-accent" :class="planSec.type" />
              <h3 class="rem-plan-title">{{ planSec.title }}</h3>
              <span
                class="tag t-num"
                :class="
                  planSec.stat.total > 0 && planSec.stat.done === planSec.stat.total
                    ? 'tag-success'
                    : planSec.stat.overdue > 0
                      ? 'tag-error'
                      : 'tag-processing'
                "
              >
                已完成 {{ planSec.stat.done }}/{{ planSec.stat.total }}
                <template v-if="planSec.stat.overdue > 0">
                  · 逾期 {{ planSec.stat.overdue }}
                </template>
              </span>
              <span v-if="isRemDateActive" class="tag tag-processing t-num">
                筛选命中 {{ planSec.tasks.length }} 条
              </span>
            </div>

            <div v-if="detail.can_manage" class="flex items-center gap-2 flex-wrap">
              <button
                v-if="!planEditors[planSec.type].open"
                type="button"
                class="btn btn-sm"
                @click="startEditPlan(planSec.type)"
              >
                编辑方案说明
              </button>
              <button
                type="button"
                class="btn btn-sm btn-primary"
                @click="openCreateTaskModal(planSec.type)"
              >
                + 新增待办
              </button>
            </div>
          </div>

          <div class="rem-plan-bd">
            <!-- 方案说明内联编辑 / 只读展示 -->
            <div v-if="planEditors[planSec.type].open" class="rem-plan-editor">
              <div v-if="planEditors[planSec.type].conflictMsg" class="rem-conflict-box">
                <div class="rem-conflict-top">
                  <span>⚠ {{ planEditors[planSec.type].conflictMsg }}</span>
                  <button
                    type="button"
                    class="btn btn-sm"
                    :disabled="planEditors[planSec.type].refreshingConflict"
                    @click="refreshPlanConflict(planSec.type)"
                  >
                    {{ planEditors[planSec.type].refreshingConflict ? '刷新中…' : '刷新最新版核对' }}
                  </button>
                </div>
                <div v-if="planEditors[planSec.type].conflictLatest !== null" class="rem-conflict-latest">
                  <div class="t-xs t-3">服务器最新版（当前草稿已保留）：</div>
                  <div class="t-xs rem-pre">{{ planEditors[planSec.type].conflictLatest || '（空）' }}</div>
                </div>
              </div>

              <textarea
                :id="`rem-plan-${selectedEventId}-${planSec.type}`"
                v-model="planEditors[planSec.type].draft"
                :maxlength="PLAN_MAX_LEN"
                class="textarea"
                rows="3"
                :placeholder="
                  planSec.type === 'short'
                    ? '格式示例：1、事项：补充一键恢复脚本｜跟进人：张三｜开始时间：2026-12-18｜结束时间：2026-12-25'
                    : '格式示例：1、事项：建设链路自动校验能力｜跟进人：李四｜开始时间：2026-12-18｜结束时间：2027-01-15'
                "
              />
              <div class="rem-plan-editor-ops">
                <span class="t-xs t-3" style="margin-right: auto">
                  保存后同步至所有收录该事件的关联项目
                </span>
                <button
                  v-if="planEditors.short.open && planEditors.long.open"
                  type="button"
                  class="btn btn-sm"
                  :disabled="
                    savingBothPlans ||
                    planEditors.short.saving ||
                    planEditors.long.saving ||
                    !detail.can_manage
                  "
                  @click="saveBothPlans"
                >
                  {{ savingBothPlans ? '同步保存中…' : '同时保存短/长期方案' }}
                </button>
                <button
                  type="button"
                  class="btn btn-sm"
                  :disabled="planEditors[planSec.type].saving || savingBothPlans"
                  @click="cancelEditPlan(planSec.type)"
                >
                  取消
                </button>
                <button
                  type="button"
                  class="btn btn-sm btn-primary"
                  :disabled="
                    planEditors[planSec.type].saving ||
                    savingBothPlans ||
                    planEditors[planSec.type].refreshingConflict ||
                    planEditors[planSec.type].lostPermission ||
                    !detail.can_manage
                  "
                  @click="savePlan(planSec.type)"
                >
                  {{
                    planEditors[planSec.type].saving
                      ? '保存中…'
                      : planEditors[planSec.type].conflictMsg
                        ? '基于最新版重新保存'
                        : '保存方案'
                  }}
                </button>
              </div>
            </div>

            <!-- 方案待办表格 -->
            <div class="table-wrap">
              <ResponsiveTable :stack-below="710" class="rem-task-table">
                <thead>
                  <tr>
                    <th data-full class="col-title">整改待办</th>
                    <th class="col-assignee">跟进人</th>
                    <th class="col-prio">优先级</th>
                    <th class="col-due">计划截止</th>
                    <th class="col-status">状态</th>
                    <th data-full class="col-ops">操作</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="task in planSec.pager.items.value"
                    :key="task.id"
                  >
                    <td>
                      <div class="rem-task-title" :class="{ done: task.done }">
                        {{ task.title }}
                      </div>
                      <div v-if="task.jira_key || task.sync_state !== 'unlinked'" class="mt-1">
                        <JiraStatus :item="task" />
                      </div>
                      <div v-if="task.block_reason" class="rem-task-block">
                        阻塞：{{ task.block_reason }}
                      </div>
                    </td>
                    <td class="cell-nowrap">
                      <span>{{ displayPerson(task.assignee, task.assignee_name) }}</span>
                      <span
                        v-if="task.assignee && task.assignee === store.state.user?.id"
                        class="tag tag-processing ml-1"
                      >
                        我
                      </span>
                    </td>
                    <td class="cell-nowrap">
                      <span class="tag" :class="priorityTagClass(task.priority)">
                        {{ priorityLabel(task.priority) }}
                      </span>
                    </td>
                    <td
                      class="cell-nowrap t-num"
                      :class="{ 't-error': isTaskOverdue(task), 't-2': !isTaskOverdue(task) }"
                    >
                      {{ task.due_date || '未设置' }}
                      <template v-if="isTaskOverdue(task)"> (逾期)</template>
                    </td>
                    <td class="cell-nowrap">
                      <span v-if="task.done" class="tag tag-success">已完成</span>
                      <span v-else-if="isTaskOverdue(task)" class="tag tag-error">已逾期</span>
                      <span v-else class="tag tag-processing">进行中</span>
                    </td>
                    <td class="cell-nowrap">
                      <div class="rem-op-group">
                        <button
                          v-if="canShowTaskJiraBtn(task)"
                          type="button"
                          class="link-action"
                          @click="jiraTask = task"
                        >
                          {{ task.sync_state === 'unlinked' ? '转 Jira' : '建单详情' }}
                        </button>
                        <button
                          v-if="task.can_toggle"
                          type="button"
                          class="link-action"
                          :disabled="busyTaskIds.has(task.id)"
                          @click="handleToggleTaskDone(task)"
                        >
                          {{ task.done ? '重新打开' : '标记完成' }}
                        </button>
                        <button
                          v-if="detail.can_manage"
                          type="button"
                          class="link-action"
                          @click="openEditTaskModal(task)"
                        >
                          编辑
                        </button>
                        <button
                          v-if="detail.can_manage && !task.jira_key && ['unlinked', 'failed'].includes(task.sync_state)"
                          type="button"
                          class="link-action danger"
                          @click="askDeleteTask(task)"
                        >
                          删除
                        </button>
                        <span
                          v-if="!canShowTaskJiraBtn(task) && !task.can_toggle && !detail.can_manage"
                          class="t-xs t-3"
                        >
                          —
                        </span>
                      </div>
                    </td>
                  </tr>

                  <tr v-if="planSec.tasks.length === 0">
                    <td colspan="6" class="t-3 text-center">
                      <template v-if="isRemDateActive && remHitsLoading">
                        正在按整改待办日期筛选…
                      </template>
                      <template v-else-if="isRemDateActive">
                        当前整改待办日期筛选下暂无匹配待办
                        <button type="button" class="link-action ml-1" @click="resetRemDateFilter">
                          重置日期筛选
                        </button>
                      </template>
                      <template v-else>该方案下暂无整改待办</template>
                    </td>
                  </tr>
                </tbody>
              </ResponsiveTable>
            </div>

            <div v-if="planSec.pager.totalPages.value > 1" class="rem-pager-wrap">
              <CompactPagination
                v-model:page="planSec.pager.page.value"
                :page-size="planSec.pager.pageSize.value"
                :total="planSec.pager.total.value"
                compact
                hide-single-page
                unit="条待办"
              />
            </div>
          </div>
        </section>
        </template>
      </div>
    </template>

    <!-- ==================== 视图一：事件列表 ==================== -->
    <template v-else>
      <p v-if="initialMessage" role="status" class="t-sm t-2">{{ initialMessage }}</p>

      <!-- 事件状态分段切换（进行中 / 已归档 / 全部） -->
      <div class="rem-archive-bar" role="tablist" aria-label="事件生命周期状态筛选">
        <div class="rem-archive-seg">
          <button
            type="button"
            role="tab"
            class="rem-archive-btn"
            :class="{ active: archiveScope === 'active' }"
            :aria-selected="archiveScope === 'active'"
            @click="archiveScope = 'active'"
          >
            进行中 <span class="t-num">({{ archiveCounts.active }})</span>
          </button>
          <button
            type="button"
            role="tab"
            class="rem-archive-btn"
            :class="{ active: archiveScope === 'archived' }"
            :aria-selected="archiveScope === 'archived'"
            @click="archiveScope = 'archived'"
          >
            已归档 <span class="t-num">({{ archiveCounts.archived }})</span>
          </button>
          <button
            type="button"
            role="tab"
            class="rem-archive-btn"
            :class="{ active: archiveScope === 'all' }"
            :aria-selected="archiveScope === 'all'"
            @click="archiveScope = 'all'"
          >
            全部 <span class="t-num">({{ archiveCounts.all }})</span>
          </button>
        </div>
        <span class="t-xs t-3">
          {{ archiveScope === 'archived' ? '已归档事件不参与会议自动拉取，可随时恢复为进行中' : '归档后事件将移入「已归档」且不再自动拉入后续会议' }}
        </span>
      </div>

      <!-- 简洁 KPI 总览卡片条（点击快速筛选） -->
      <div class="rem-kpi-grid" role="group" aria-label="事件状态概览">
        <button
          type="button"
          class="rem-kpi-card"
          :class="{ active: filterMode === 'all' }"
          @click="filterMode = 'all'"
        >
          <span class="rem-kpi-lbl">全部事件</span>
          <strong class="rem-kpi-val t-num">{{ listKpi.total }}</strong>
        </button>
        <button
          type="button"
          class="rem-kpi-card is-warn"
          :class="{ active: filterMode === 'report_pending' }"
          @click="filterMode = 'report_pending'"
        >
          <span class="rem-kpi-lbl">报告待输出</span>
          <strong class="rem-kpi-val t-num">{{ listKpi.reportPending }}</strong>
        </button>
        <button
          type="button"
          class="rem-kpi-card is-info"
          :class="{ active: filterMode === 'pending_review' }"
          @click="filterMode = 'pending_review'"
        >
          <span class="rem-kpi-lbl">待 SRE 群体评审</span>
          <strong class="rem-kpi-val t-num">{{ listKpi.pendingReview }}</strong>
        </button>
        <button
          type="button"
          class="rem-kpi-card is-info"
          :class="{ active: filterMode === 'open_remediation' }"
          @click="filterMode = 'open_remediation'"
        >
          <span class="rem-kpi-lbl">整改跟进中</span>
          <strong class="rem-kpi-val t-num">{{ listKpi.openRemediation }}</strong>
        </button>
        <button
          type="button"
          class="rem-kpi-card is-ok"
          :class="{ active: filterMode === 'closed' }"
          @click="filterMode = 'closed'"
        >
          <span class="rem-kpi-lbl">整改已闭环</span>
          <strong class="rem-kpi-val t-num">{{ listKpi.closed }}</strong>
        </button>
      </div>

      <section class="panel rem-list-panel">
        <!-- 紧凑筛选与操作栏 -->
        <div class="rem-filter-bar">
          <div class="rem-filter-left">
            <div class="rem-seg-group" role="group" aria-label="事件状态筛选">
              <button
                type="button"
                class="rem-seg-btn"
                :class="{ active: filterMode === 'all' }"
                @click="filterMode = 'all'"
              >
                全部 ({{ listKpi.total }})
              </button>
              <button
                type="button"
                class="rem-seg-btn"
                :class="{ active: filterMode === 'report_pending' }"
                @click="filterMode = 'report_pending'"
              >
                待出报告 ({{ listKpi.reportPending }})
              </button>
              <button
                type="button"
                class="rem-seg-btn"
                :class="{ active: filterMode === 'pending_review' }"
                @click="filterMode = 'pending_review'"
              >
                待评审 ({{ listKpi.pendingReview }})
              </button>
              <button
                type="button"
                class="rem-seg-btn"
                :class="{ active: filterMode === 'open_remediation' }"
                @click="filterMode = 'open_remediation'"
              >
                整改中 ({{ listKpi.openRemediation }})
              </button>
              <button
                type="button"
                class="rem-seg-btn"
                :class="{ active: filterMode === 'closed' }"
                @click="filterMode = 'closed'"
              >
                已闭环 ({{ listKpi.closed }})
              </button>
              <button
                type="button"
                class="rem-seg-btn"
                :class="{ active: filterMode === 'shared' }"
                @click="filterMode = 'shared'"
              >
                共享 ({{ listKpi.shared }})
              </button>
            </div>

            <input
              v-model="searchKeyword"
              type="search"
              class="input input-sm rem-search-input"
              placeholder="搜索事件、系统、Jira 或人员"
              aria-label="搜索事件"
            />

            <button
              type="button"
              class="btn btn-sm"
              :class="{ 'rem-filter-active': advancedFiltersOpen || activeAdvancedFilterCount > 0 }"
              :aria-expanded="advancedFiltersOpen"
              @click="advancedFiltersOpen = !advancedFiltersOpen"
            >
              高级筛选<template v-if="activeAdvancedFilterCount > 0"> ({{ activeAdvancedFilterCount }})</template>
            </button>

            <UnifiedDateFilterBar
              v-model="remDateFilter"
              label="整改周期"
              hover-popover
              compact
              @change="onRemDateFilterChange"
            />
          </div>

          <div class="rem-filter-right">
            <CollectProjectEvents
              v-if="canEditCollectedOccurredAt"
              ref="collectEventsRef"
              :key="project.id"
              :project="project"
              :filter-start="startDateFilter"
              :filter-end="endDateFilter"
              hide-trigger
              @collected="handleRecordSaved"
            />
            <button
              v-if="canCreateEvent"
              type="button"
              class="btn btn-sm btn-primary"
              @click="recordModalsRef?.openCreate()"
            >
              + 新增事件
            </button>
            <ActionDropdown
              label="更多"
              :items="listMoreMenuItems"
              align="right"
              stealth
              title="手动采集、导出或刷新"
              @select="onListMoreSelect"
            />
          </div>
        </div>

        <!-- 默认收起的高级筛选行 -->
        <div v-if="advancedFiltersOpen" class="rem-advanced-bar">
          <select
            v-model="sourceFilter"
            class="select select-compact"
            aria-label="事件来源筛选"
          >
            <option value="">全部来源</option>
            <option value="collected">自动采集</option>
            <option value="manual">人工登记</option>
          </select>

          <div class="rem-date-range" title="按故障发生日期范围筛选">
            <span class="t-xs t-3">发生日期</span>
            <ConfirmedDateTime
              v-model="startDateFilter"
              type="date"
              class="input input-sm rem-date-input"
              aria-label="故障发生开始日期"
            />
            <span class="t-xs t-3">~</span>
            <ConfirmedDateTime
              v-model="endDateFilter"
              type="date"
              class="input input-sm rem-date-input"
              aria-label="故障发生结束日期"
            />
          </div>

          <button
            type="button"
            class="chip"
            :class="{ active: mineOnly }"
            :aria-pressed="mineOnly"
            @click="mineOnly = !mineOnly"
          >
            我记录的
          </button>

          <button
            type="button"
            class="btn btn-sm"
            :disabled="!hasAnyFilter"
            @click="resetAllFilters"
          >
            重置
          </button>

          <span v-if="dateRangeInvalid" class="t-xs t-error">开始日期不能晚于结束日期</span>
        </div>

        <div
          v-if="isRemDateActive && remHitsError"
          class="rem-list-error-bar"
          role="alert"
        >
          <span>{{ remHitsError }}</span>
          <button
            type="button"
            class="btn btn-sm"
            :disabled="remHitsLoading"
            @click="loadRemDateHits(false)"
          >
            {{ remHitsLoading ? '重试中…' : '重试' }}
          </button>
        </div>

        <div
          v-if="(listLoading && listItems.length === 0) || (isRemDateActive && remHitsLoading && !remHitEventCountMap)"
          class="rem-empty-pad"
        >
          <div class="skeleton" style="width: 45%; margin-bottom: 10px" />
          <div class="skeleton" style="width: 85%; margin-bottom: 10px" />
          <div class="skeleton" style="width: 72%" />
        </div>

        <div v-else-if="listError" class="empty" style="padding: 32px">
          <p class="t-error">{{ listError }}</p>
          <button type="button" class="btn btn-sm btn-primary" @click="loadList(false)">
            重试加载
          </button>
        </div>

        <div
          v-else-if="isRemDateActive && remHitsError && !remHitEventCountMap"
          class="empty"
          style="padding: 32px"
        >
          <p class="t-error">{{ remHitsError }}</p>
          <button
            type="button"
            class="btn btn-sm btn-primary"
            :disabled="remHitsLoading"
            @click="loadRemDateHits(false)"
          >
            {{ remHitsLoading ? '重试中…' : '重试加载' }}
          </button>
        </div>

        <template v-else>
          <div class="table-wrap">
            <ResponsiveTable :stack-below="910" class="rem-list-table">
              <thead>
                <tr>
                  <th class="col-time">发生时间</th>
                  <th class="col-lv">级别 / 来源</th>
                  <th class="col-key">事件编号</th>
                  <th data-full class="col-ev">事件信息</th>
                  <th class="col-report">报告阶段</th>
                  <th class="col-prog">整改进度</th>
                  <th class="col-owner">负责人</th>
                  <th data-full class="col-act">操作</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="item in listPager.items.value"
                  :key="item.id"
                  class="rem-click-row"
                  @click="openEventDetail(item.id)"
                >
                  <td class="cell-nowrap t-num t-xs t-2">
                    <span v-if="item.occurred_at" :title="formatDateTime(item.occurred_at)">
                      {{ formatCompactTime(item.occurred_at) }}
                    </span>
                    <span v-else class="tag tag-warning">待补录</span>
                  </td>

                  <td class="cell-nowrap">
                    <div class="flex gap-1 flex-wrap">
                      <span v-if="item.level" class="tag" :class="levelTagClass(item.level)">
                        {{ item.level }}
                      </span>
                      <span
                        class="tag"
                        :class="item.source === 'collected' ? 'tag-processing' : 'tag-default'"
                      >
                        {{ item.source === 'collected' ? '采集' : '手工' }}
                      </span>
                    </div>
                  </td>

                  <td class="cell-nowrap">
                    <div class="rem-key-col">
                      <span v-if="item.jira_key" class="t-num rem-jira-key" :title="item.jira_key">
                        {{ item.jira_key }}
                      </span>
                      <span v-else class="t-xs t-3">—</span>
                      <span
                        class="tag"
                        :class="isEventArchived(item) ? 'tag-default rem-archived-tag' : 'tag-success'"
                      >
                        {{ isEventArchived(item) ? '已归档' : '进行中' }}
                      </span>
                      <span v-if="(item.project_count || 0) > 1" class="tag tag-processing">
                        共享 · {{ item.project_count }} 项目
                      </span>
                    </div>
                  </td>

                  <td>
                    <div class="rem-ev-cell">
                      <span class="rem-ev-title">{{ item.title }}</span>
                      <div
                        v-if="eventSystemText(item) || item.affected_service"
                        class="rem-ev-sub t-xs t-3"
                      >
                        <span v-if="eventSystemText(item)" class="tag tag-default rem-sys-tag">
                          {{ eventSystemText(item) }}
                        </span>
                        <span v-if="item.affected_service" class="rem-ev-service">
                          {{ item.affected_service }}
                        </span>
                      </div>
                      <span v-if="item.description" class="t-xs t-2 rem-ev-desc-preview">
                        {{ item.description }}
                      </span>
                    </div>
                  </td>

                  <td class="cell-nowrap">
                    <div class="rem-report-col">
                      <span
                        class="tag"
                        :class="reportStageBadge(item.report_stage, item.quality_status).cls"
                      >
                        {{ reportStageBadge(item.report_stage, item.quality_status).label }}
                      </span>
                      <span v-if="item.quality_passed" class="t-xs t-success">AI 质检通过</span>
                    </div>
                  </td>

                  <td>
                    <div class="rem-prog-mini">
                      <div class="rem-prog-row">
                        <span
                          class="tag"
                          :class="remediationStatusBadge(item.total, item.done, item.overdue).cls"
                        >
                          {{ remediationStatusBadge(item.total, item.done, item.overdue).label }}
                        </span>
                        <span
                          v-if="isRemDateActive && (remHitEventCountMap?.get(item.id) ?? 0) > 0"
                          class="tag tag-processing t-num"
                          :title="`当前整改待办日期筛选命中 ${remHitEventCountMap?.get(item.id) ?? 0} 条待办`"
                        >
                          命中整改 {{ remHitEventCountMap?.get(item.id) ?? 0 }}
                        </span>
                        <span class="t-xs t-3 t-num">
                          {{ item.total > 0 ? `${Math.round((item.done / item.total) * 100)}%` : '0%' }}
                        </span>
                      </div>
                      <div class="rem-progress-track">
                        <div
                          class="rem-progress-fill"
                          :class="{
                            done: item.total > 0 && item.done === item.total,
                            overdue: item.overdue > 0 && item.done < item.total
                          }"
                          :style="{
                            width: `${item.total > 0 ? Math.round((item.done / item.total) * 100) : 0}%`
                          }"
                        />
                      </div>
                      <div
                        v-if="item.short_total !== undefined && item.long_total !== undefined"
                        class="t-xs t-3 t-num"
                      >
                        短期 {{ item.short_done ?? 0 }}/{{ item.short_total }} · 长期
                        {{ item.long_done ?? 0 }}/{{ item.long_total }}
                      </div>
                    </div>
                  </td>

                  <td class="cell-nowrap">
                    <div class="rem-people-col">
                      <span :class="{ 't-3': !item.owner }">
                        {{ displayPerson(item.owner, item.owner_name) }}
                      </span>
                      <span class="t-xs t-3">
                        记录：{{ displayRecorder(item) }}
                      </span>
                    </div>
                  </td>

                  <td class="cell-nowrap" @click.stop>
                    <div class="flex items-center gap-1">
                      <button
                        type="button"
                        class="btn btn-sm rem-enter-btn"
                        @click="openEventDetail(item.id)"
                      >
                        详情 ›
                      </button>
                      <ActionDropdown
                        v-if="canQuickToggleListArchive(item)"
                        label="事件快捷操作"
                        :items="listRowActionItems(item)"
                        align="right"
                        stealth
                        title="归档事件或恢复进行中"
                        @select="() => handleQuickToggleListArchive(item)"
                      />
                    </div>
                  </td>
                </tr>

                <tr v-if="filteredListItems.length === 0">
                  <td colspan="8" class="t-3 text-center" style="padding: 28px">
                    <template v-if="listItems.length === 0">
                      暂无事件
                    </template>
                    <template v-else-if="archiveScope === 'active' && archiveCounts.active === 0 && archiveCounts.archived > 0">
                      当前暂无进行中事件
                      <button type="button" class="link-action ml-1" @click="archiveScope = 'archived'">
                        查看 {{ archiveCounts.archived }} 条已归档事件
                      </button>
                    </template>
                    <template v-else-if="archiveScope === 'archived' && archiveCounts.archived === 0">
                      暂无已归档事件
                    </template>
                    <template v-else>
                      没有符合条件的事件
                      <button type="button" class="link-action ml-1" @click="resetAllFilters">
                        清除筛选
                      </button>
                    </template>
                  </td>
                </tr>
              </tbody>
            </ResponsiveTable>
          </div>

          <div v-if="listPager.totalPages.value > 1" class="rem-pager-wrap rem-list-pager">
            <CompactPagination
              v-model:page="listPager.page.value"
              :page-size="listPager.pageSize.value"
              :total="listPager.total.value"
              compact
              hide-single-page
              unit="条事件"
            />
          </div>
        </template>
      </section>
    </template>

    <!-- 新增 / 编辑整改待办弹窗 -->
    <AppModal
      :open="taskModal.open"
      :title="
        taskModal.editing
          ? '编辑整改待办'
          : taskModal.plan === 'short'
            ? '新增短期方案待办'
            : '新增长期方案待办'
      "
      width="540px"
      :dismissible="!taskModal.saving"
      @close="closeTaskModal"
    >
      <div v-if="taskModal.conflictMsg" class="rem-conflict-box mb-3">
        <div class="rem-conflict-top">
          <span>⚠ {{ taskModal.conflictMsg }}</span>
          <button
            type="button"
            class="btn btn-sm"
            :disabled="taskModal.refreshingConflict"
            @click="refreshTaskConflict"
          >
            {{ taskModal.refreshingConflict ? '刷新中…' : '刷新最新版核对' }}
          </button>
        </div>
        <div v-if="taskModal.conflictLatest" class="rem-conflict-latest">
          <div class="t-xs t-3">服务器最新版（当前表单输入已保留）：</div>
          <div class="t-xs">
            <b>标题：</b>{{ taskModal.conflictLatest.title }} ·
            <b>跟进人：</b>{{ displayPerson(taskModal.conflictLatest.assignee, taskModal.conflictLatest.assignee_name) }} ·
            <b>截止：</b>{{ taskModal.conflictLatest.due_date || '未设置' }}
          </div>
        </div>
      </div>

      <div class="form-item">
        <label class="form-label" for="rem-task-plan">归属解决方案</label>
        <select id="rem-task-plan" v-model="taskModal.plan" class="select">
          <option value="short">短期解决方案</option>
          <option value="long">长期解决方案</option>
        </select>
      </div>

      <div class="form-item">
        <label class="form-label" for="rem-task-title">
          待办内容<span class="req">*</span>
        </label>
        <input
          id="rem-task-title"
          v-model="taskModal.title"
          type="text"
          maxlength="200"
          class="input"
          placeholder="例如：完成连接池回收全链路压测验证"
        />
      </div>

      <div class="rem-modal-2col">
        <div class="form-item">
          <label class="form-label" for="rem-task-assignee">
            跟进人<span class="req">*</span>
          </label>
          <select
            id="rem-task-assignee"
            v-model="taskModal.assignee"
            class="select"
            @change="taskModal.error = ''"
          >
            <option value="" disabled>请选择跟进人</option>
            <option
              v-for="opt in peopleOptionsWithCurrent(taskModal.assignee, taskModal.editing?.assignee_name)"
              :key="opt.id"
              :value="opt.id"
              :disabled="opt.disabled"
            >
              {{ opt.name }}
            </option>
          </select>
          <div v-if="taskAssigneeHistoricalWarning" class="form-tip">
            {{ taskAssigneeHistoricalWarning }}
          </div>
        </div>

        <div class="form-item">
          <label class="form-label" for="rem-task-prio">优先级</label>
          <select id="rem-task-prio" v-model="taskModal.priority" class="select">
            <option value="urgent">紧急</option>
            <option value="high">高</option>
            <option value="medium">中</option>
            <option value="low">低</option>
          </select>
        </div>
      </div>

      <div class="rem-modal-2col">
        <div class="form-item" style="margin-bottom: 0">
          <label class="form-label" for="rem-task-due">计划截止日期</label>
          <ConfirmedDateTime id="rem-task-due" v-model="taskModal.due_date" type="date" class="input t-num" />
        </div>

        <div class="form-item" style="margin-bottom: 0">
          <label class="form-label" for="rem-task-block">阻塞说明（选填）</label>
          <input
            id="rem-task-block"
            v-model="taskModal.block_reason"
            type="text"
            maxlength="200"
            class="input"
            placeholder="无阻塞请留空"
          />
        </div>
      </div>

      <div class="form-error mt-2" :class="{ show: Boolean(taskModal.error) }">
        {{ taskModal.error }}
      </div>

      <template #footer>
        <button type="button" class="btn" :disabled="taskModal.saving" @click="closeTaskModal">
          取消
        </button>
        <button v-if="!taskModal.editing" type="button" class="btn" :disabled="taskModal.saving"
                @click="submitTaskModal(true)">保存并创建 Jira</button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="
            taskModal.saving ||
            taskModal.refreshingConflict ||
            taskModal.conflictDeleted ||
            taskModal.lostPermission ||
            !detail?.can_manage
          "
          @click="submitTaskModal()"
        >
          {{
            taskModal.saving
              ? '保存中…'
              : taskModal.conflictMsg
                ? '基于最新版重新提交'
                : '保存待办'
          }}
        </button>
      </template>
    </AppModal>

    <!-- 删除待办二次确认弹窗 -->
    <AppModal
      :open="deleteTaskModal.open"
      title="确认删除整改待办"
      width="440px"
      :dismissible="!deleteTaskModal.submitting"
      @close="!deleteTaskModal.submitting && (deleteTaskModal.open = false)"
    >
      <p v-if="deleteTaskModal.task" class="t-body t-1">
        确认删除整改待办「<b>{{ deleteTaskModal.task.title }}</b>」吗？删除后关联该事件的其他项目也将同步移除。
      </p>
      <template #footer>
        <button
          type="button"
          class="btn"
          :disabled="deleteTaskModal.submitting"
          @click="deleteTaskModal.open = false"
        >
          取消
        </button>
        <button
          type="button"
          class="btn btn-danger"
          :disabled="deleteTaskModal.submitting"
          @click="confirmDeleteTask"
        >
          {{ deleteTaskModal.submitting ? '删除中…' : '确认删除' }}
        </button>
      </template>
    </AppModal>

    <!-- 复用的事件增改删 / 补录时间 / 导出弹窗 -->
    <JiraSyncModal
      :open="Boolean(jiraTask)"
      :todos="
        jiraTask
          ? [
              {
                ...jiraTask,
                project_id: project.id,
                system:
                  normalizeEventSystemText(jiraTask.system) ||
                  normalizeEventSystemText(detail?.event.system) ||
                  undefined
              }
            ]
          : []
      "
      :remediation="jiraContext"
      :meeting="liveMeeting"
      @close="jiraTask = null"
      @updated="handleJiraUpdated"
    />
    <ProjectEventRecordModals
      ref="recordModalsRef"
      :project="project"
      :filter-start="startDateFilter"
      :filter-end="endDateFilter"
      @saved="handleRecordSaved"
      @deleted="handleRecordDeleted"
    />
    <IncidentAiTasksModal
      v-if="detail"
      :open="quickAiTasksOpen"
      :project-id="project.id"
      :event-id="detail.event.id"
      :event-system="detail.event.system"
      :detail-version="detail.version"
      :jira-gateway="detail.jira_gateway"
      :jira-create-configured="detail.jira_create_configured"
      :short-plan="detail.short_plan || detail.report_data?.short_plan || ''"
      :long-plan="detail.long_plan || detail.report_data?.long_plan || ''"
      :short-plan-items="detail.report_data?.short_plan_items"
      :long-plan-items="detail.report_data?.long_plan_items"
      :default-assignee="detail.owner"
      @close="quickAiTasksOpen = false"
      @created="onReportDetailUpdated"
      @refresh="refreshDetail"
    />
  </div>
</template>

<style scoped>
.remediation-root {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
  min-width: 0;
}

.rem-kpi-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
}

.rem-kpi-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  padding: 12px 16px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--border);
  background: var(--bg-card);
  cursor: pointer;
  text-align: left;
  transition: border-color 0.15s ease, box-shadow 0.15s ease, transform 0.15s ease;
}

.rem-kpi-card:hover {
  border-color: var(--primary-border);
  box-shadow: var(--shadow-1);
  transform: translateY(-1px);
}

.rem-kpi-card.active {
  border-color: var(--primary);
  background: var(--primary-bg);
  box-shadow: 0 2px 10px rgba(22, 119, 255, 0.09);
}

.rem-kpi-lbl {
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.rem-kpi-val {
  font-size: var(--fs-h2);
  font-weight: 700;
  color: var(--text-1);
  line-height: 1.2;
}

.rem-kpi-card.is-warn .rem-kpi-val { color: var(--warning-text); }
.rem-kpi-card.is-info .rem-kpi-val { color: var(--primary-active); }
.rem-kpi-card.is-ok .rem-kpi-val { color: var(--success-text); }

.rem-report-col {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 3px;
}

.t-success {
  color: var(--success-text);
}

.rem-workspace-tabs {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 6px;
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  border: 1px solid var(--border);
}

.rem-ws-tab {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 8px 14px;
  border-radius: var(--radius);
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-body);
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.rem-ws-tab:hover {
  background: var(--bg-page);
  color: var(--text-1);
}

.rem-ws-tab.active {
  background: var(--primary-bg);
  border-color: var(--primary-border);
  color: var(--primary-active);
  font-weight: 600;
}

.rem-ws-num {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--border-2);
  color: var(--text-2);
  font-size: 11px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.rem-ws-tab.active .rem-ws-num {
  background: var(--primary);
  color: #fff;
}

.rem-ws-right {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
}

@media (max-width: 960px) {
  .rem-kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.rem-list-panel {
  padding: 0;
  overflow: visible;
}

.rem-filter-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border-bottom: 1px solid var(--border-2);
}

.rem-filter-left,
.rem-filter-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.rem-seg-group {
  display: inline-flex;
  flex-wrap: wrap;
  background: var(--bg-page);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 2px;
  gap: 2px;
}

.rem-seg-btn {
  border: none;
  background: transparent;
  color: var(--text-2);
  padding: 0.25em 0.7em;
  border-radius: var(--radius-sm);
  font-size: var(--fs-xs);
  cursor: pointer;
  white-space: nowrap;
}

.rem-seg-btn.active {
  background: var(--bg-card);
  color: var(--primary);
  font-weight: 600;
  box-shadow: var(--shadow-1);
}

.rem-archive-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.rem-archive-seg {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border-radius: 9px;
  background: var(--bg-card);
  border: 1px solid var(--border);
}

.rem-archive-btn {
  border: 0;
  background: transparent;
  color: var(--text-2);
  padding: 5px 12px;
  border-radius: 6px;
  font-size: var(--fs-sm);
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.rem-archive-btn:hover:not(.active) {
  color: var(--text-1);
  background: var(--bg-page);
}

.rem-archive-btn.active {
  background: var(--primary);
  color: #fff;
  font-weight: 600;
}

.rem-archived-tag {
  background: #f1f5f9;
  border-color: #cbd5e1;
  color: #475569;
}

.rem-banner-archived {
  background: #f8fafc;
  border: 1px solid #cbd5e1;
  color: #334155;
}

.rem-report-mode-switch {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border-radius: 8px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
}

.rem-report-mode-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 0;
  background: transparent;
  color: #1d4ed8;
  padding: 4px 11px;
  border-radius: 6px;
  font-size: var(--fs-xs);
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.15s ease, color 0.15s ease, box-shadow 0.15s ease;
}

.rem-report-mode-btn:hover:not(.active) {
  background: rgba(255, 255, 255, 0.75);
}

.rem-report-mode-btn.active {
  background: var(--primary);
  color: #fff;
  font-weight: 600;
  box-shadow: 0 2px 6px rgba(22, 119, 255, 0.25);
}

.rem-search-input {
  width: clamp(180px, 18vw, 260px);
}

.rem-empty-pad {
  padding: var(--sp-5);
}

.rem-list-table th,
.rem-list-table td {
  padding-inline: clamp(6px, .72vw, 14px);
}

.rem-list-table .col-ev {
  width: 36%;
}

.rem-list-table .col-prog {
  width: 17%;
}

.rem-click-row {
  cursor: pointer;
}

.cell-nowrap {
  white-space: nowrap;
}

.rem-key-col {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}

.rem-jira-key {
  max-width: 16ch;
  overflow: hidden;
  text-overflow: ellipsis;
  font-weight: 700;
  color: var(--primary-active);
}

.rem-ev-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 10em;
  overflow-wrap: anywhere;
}

.rem-ev-title {
  font-weight: 600;
  color: var(--text-1);
  overflow-wrap: anywhere;
}

.rem-ev-sub {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
}

.rem-sys-tag {
  max-width: 100%;
  overflow-wrap: anywhere;
}

.rem-prog-mini {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 8em;
}

.rem-prog-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
}

.rem-progress-track {
  height: 6px;
  width: 100%;
  border-radius: var(--radius-full);
  background: var(--fill-muted);
  overflow: hidden;
}

.rem-progress-fill {
  height: 100%;
  border-radius: var(--radius-full);
  background: var(--primary);
  transition: width 0.2s ease;
}

.rem-progress-fill.done {
  background: var(--success);
}

.rem-progress-fill.overdue {
  background: var(--error);
}

.rem-enter-btn {
  background: var(--primary-bg);
  border-color: var(--primary-border);
  color: var(--primary-active);
}

.rem-enter-btn:hover {
  background: var(--bg-card);
  border-color: var(--primary);
  color: var(--primary);
}

.rem-pager-wrap {
  padding-top: var(--sp-3);
  margin-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}

.rem-list-pager {
  padding: var(--sp-3) var(--sp-4);
  margin-top: 0;
}

/* ==================== 详情视图 ==================== */
.rem-detail-flow {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
  min-width: 0;
}

.rem-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border-radius: var(--radius);
  font-size: var(--fs-sm);
}

.rem-banner-shared {
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--primary-active);
}

.rem-banner-readonly {
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
}

.rem-banner-main {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
}

.rem-linked-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.rem-card {
  padding: var(--sp-4) var(--sp-5);
}

.rem-card.rem-card-collapsed {
  padding: 10px 14px;
}

.rem-head-toggle-btn.active {
  border-color: var(--primary);
  color: var(--primary);
  background: var(--primary-bg);
}

.rem-detail-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-3);
}

.rem-detail-head-main {
  flex: 1 1 420px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.rem-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.rem-detail-title {
  margin: 0;
  font-size: var(--fs-h2);
  font-weight: 700;
  line-height: 1.3;
  overflow-wrap: anywhere;
}

.rem-meta-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-4);
  font-size: var(--fs-sm);
  color: var(--text-2);
}

.rem-meta-item {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.meta-k {
  color: var(--text-3);
  font-size: var(--fs-xs);
  white-space: nowrap;
}

.rem-chips {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
}

.rem-owner-editor {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.select-compact {
  min-height: var(--ctl-sm);
  padding: 2px 8px;
  font-size: var(--fs-xs);
  width: auto;
  min-width: 8em;
}

.rem-status-axis {
  margin-top: var(--sp-3);
  padding: var(--sp-3);
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
}

.rem-axis-info {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.rem-axis-bar {
  flex: 0 1 clamp(12em, 30%, 28em);
  min-width: 10em;
}

.rem-facts-details {
  margin-top: var(--sp-3);
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}

.rem-facts-details > summary {
  cursor: pointer;
  list-style: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-2);
  user-select: none;
}

.rem-facts-details > summary::before {
  content: var(--disclosure-closed, none);
  display: inline-block;
  color: var(--text-3);
  transition: transform 0.15s;
}

.rem-facts-details[open] > summary::before {
  transform: rotate(90deg);
}

.rem-facts-grid {
  margin-top: var(--sp-2);
  padding: var(--sp-3);
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-2) var(--sp-4);
  font-size: var(--fs-sm);
}

.rem-fact-row {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.rem-fact-row.full {
  grid-column: 1 / -1;
}

.rem-pre {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}

/* ==================== 短期 / 长期方案卡片 ==================== */
.rem-plan-card {
  padding: 0;
  overflow: hidden;
}

.rem-plan-hd {
  padding: var(--sp-3) var(--sp-5);
  border-bottom: 1px solid var(--border-2);
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
}

.rem-plan-title-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.rem-plan-accent {
  width: 4px;
  height: 1.1em;
  border-radius: 2px;
  background: var(--warning);
  flex-shrink: 0;
}

.rem-plan-accent.long {
  background: var(--primary);
}

.rem-plan-title {
  margin: 0;
  font-size: var(--fs-h3);
  font-weight: 700;
}

.rem-plan-bd {
  padding: var(--sp-4) var(--sp-5);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.rem-plan-summary {
  padding: var(--sp-3);
  border-left: 3px solid var(--border);
  background: var(--bg-page);
  border-radius: 0 var(--radius) var(--radius) 0;
  font-size: var(--fs-body);
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.rem-plan-summary.short {
  border-left-color: var(--warning);
}

.rem-plan-summary.long {
  border-left-color: var(--primary);
}

.rem-plan-summary.is-empty {
  color: var(--text-3);
}

.rem-plan-editor {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3);
  border-radius: var(--radius);
  border: 1px solid var(--primary-border);
  background: var(--bg-page);
}

.rem-plan-editor-ops {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: var(--sp-2);
}

.rem-conflict-box {
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  font-size: var(--fs-xs);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.rem-conflict-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
}

.rem-conflict-latest {
  padding-top: var(--sp-2);
  border-top: 1px dashed var(--warning-border);
  color: var(--text-1);
}

.rem-task-table .col-assignee {
  width: 12%;
  min-width: 6.5em;
}

.rem-task-table .col-prio {
  width: 8%;
  min-width: 4.8em;
}

.rem-task-table .col-due {
  width: 14%;
  min-width: 8em;
}

.rem-task-table .col-status {
  width: 10%;
  min-width: 5.5em;
}

.rem-task-table .col-ops {
  width: 16%;
  min-width: 9.5em;
}

.rem-task-title {
  font-weight: 500;
  overflow-wrap: anywhere;
}

.rem-task-title.done {
  text-decoration: line-through;
  color: var(--text-3);
}

.rem-task-block {
  margin-top: 3px;
  font-size: var(--fs-xs);
  color: var(--warning-text);
}

.rem-op-group {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
}

.link-action {
  border: none;
  background: transparent;
  color: var(--primary);
  padding: 2px 3px;
  font-size: var(--fs-xs);
  cursor: pointer;
  white-space: nowrap;
}

.link-action:hover:not(:disabled) {
  text-decoration: underline;
}

.link-action.danger {
  color: var(--error-text);
}

.link-action:disabled {
  color: var(--text-4);
  cursor: not-allowed;
}

.rem-modal-2col {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-3);
}

.rem-filter-active {
  border-color: var(--primary);
  color: var(--primary);
  background: var(--primary-bg);
}

.rem-collect-wrap {
  display: inline-flex;
  align-items: center;
}

.rem-collect-wrap :deep(> .btn) {
  min-height: var(--ctl-sm);
  padding: 0 10px;
  font-size: var(--fs-xs);
}

.rem-advanced-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-2) var(--sp-4);
  background: var(--bg-page);
  border-bottom: 1px solid var(--border-2);
}

.rem-task-date-bar-wrap {
  padding: var(--sp-2) var(--sp-4);
  border-bottom: 1px solid var(--border-2);
  background: var(--bg-card);
}

.rem-list-error-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-4);
  background: var(--error-bg);
  border-bottom: 1px solid var(--error-border);
  color: var(--error-text);
  font-size: var(--fs-xs);
}

.rem-error-box {
  background: var(--error-bg);
  border-color: var(--error-border);
  color: var(--error-text);
}

.rem-date-range {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

:deep(.rem-date-input) {
  width: 9.2em;
  font-family: var(--font-num);
}

.rem-ev-desc-preview {
  display: -webkit-box;
  -webkit-line-clamp: 1;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.rem-people-col {
  min-width: 6em;
  white-space: normal;
  overflow-wrap: anywhere;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.rem-detail-head-ops {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.rem-ai-unified {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.rem-ai-mode-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.rem-ai-mode-bar {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.rem-inline-seg {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border-radius: 7px;
  background: var(--fill-muted, #f1f5f9);
  border: 1px solid var(--border-2);
  gap: 2px;
}
.rem-inline-seg-btn {
  border: 0;
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  padding: 4px 10px;
  border-radius: 5px;
  cursor: pointer;
  white-space: nowrap;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.rem-inline-seg-btn:hover {
  color: var(--text-1);
}
.rem-inline-seg-btn.active {
  background: var(--bg-card);
  color: var(--primary-active, var(--primary));
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}
.rem-shared-popover-host {
  position: relative;
  display: inline-flex;
  align-items: center;
}
.rem-shared-trigger {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  border-color: var(--primary-border);
  background: var(--primary-bg);
  color: var(--primary-active, var(--primary));
  white-space: nowrap;
}
.rem-shared-popover {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  z-index: 50;
  min-width: 280px;
  max-width: min(440px, calc(100vw - 32px));
  padding: 10px 12px;
  border-radius: var(--radius-lg, var(--radius));
  border: 1px solid var(--primary-border);
  background: var(--bg-card);
  box-shadow: 0 10px 28px rgba(15, 23, 42, 0.14);
}
.rem-bubble-host {
  position: relative;
  display: inline-flex;
  align-items: center;
}
.rem-hover-bubble {
  position: absolute;
  left: 50%;
  bottom: calc(100% + 8px);
  transform: translateX(-50%) translateY(4px);
  opacity: 0;
  visibility: hidden;
  pointer-events: none;
  z-index: 60;
  white-space: nowrap;
  padding: 6px 10px;
  border-radius: var(--radius-lg, var(--radius));
  border: 1px solid var(--border);
  background: var(--bg-card);
  box-shadow: 0 10px 24px rgba(15, 23, 42, 0.14);
  transition: opacity 0.14s ease, transform 0.14s ease, visibility 0.14s ease;
}
.rem-bubble-host:hover .rem-hover-bubble,
.rem-bubble-host:focus-within .rem-hover-bubble {
  opacity: 1;
  visibility: visible;
  pointer-events: auto;
  transform: translateX(-50%) translateY(0);
}
.mb-2 {
  margin-bottom: 8px;
}
.ml-1 {
  margin-left: 4px;
}

@media (max-width: 760px) {
  .rem-facts-grid,
  .rem-modal-2col {
    grid-template-columns: 1fr;
  }
}
</style>
