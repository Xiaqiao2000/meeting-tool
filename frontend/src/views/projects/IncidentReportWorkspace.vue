<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import AiMark from '@/components/AiMark.vue'
import ActionDropdown, { type DropdownMenuItem } from '@/components/ActionDropdown.vue'
import AppModal from '@/components/AppModal.vue'
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import JiraKeyBadge from '@/components/JiraKeyBadge.vue'
import JiraSystemPicker from '@/components/JiraSystemPicker.vue'
import IncidentAiTasksModal from './IncidentAiTasksModal.vue'
import { api, ApiError } from '@/api/client'
import type {
  EventRemediationDetail,
  EventRemediationTask,
  IncidentPlanItem,
  IncidentQualityItem,
  IncidentReportStage,
  IncidentTimelineEntry,
  JiraCreateOptions,
  TodoPriority
} from '@/api/types'
import { useJiraGatewayOptions } from '@/composables/useJiraGatewayOptions'
import { useAppStore } from '@/stores/app'
import { formatDateTime, jiraAssigneeText, priorityLabel } from '@/utils/format'
import {
  normalizeEventSystemText,
  validateJiraGatewayRow,
  type JiraGatewayField,
  type JiraGatewayFieldErrors
} from '@/utils/jiraActions'

const props = defineProps<{
  projectId: number
  detail: EventRemediationDetail
  totalTasks: number
  doneTasks: number
  compactChrome?: boolean
  viewMode?: 'edit' | 'preview'
  hideToolbarModeSwitch?: boolean
  hideToolbarMore?: boolean
}>()

const emit = defineEmits<{
  (e: 'updated', detail: EventRemediationDetail): void
  (e: 'go-tasks'): void
  (e: 'refresh'): void
  (e: 'update:viewMode', mode: 'edit' | 'preview'): void
}>()

const store = useAppStore()

const QUALITY_LABELS: Array<{ key: string; index: number; label: string }> = [
  { key: 'scenario_clear', index: 1, label: '故障/应急场景表述是否清晰' },
  { key: 'business_impact', index: 2, label: '故障/应急场景是否影响业务' },
  { key: 'steps_clear', index: 3, label: '故障/应急步骤是否清晰' },
  { key: 'one_click_recovery', index: 4, label: '是否提供一键恢复方案' },
  { key: 'service_capability', index: 5, label: '是否提供服务化能力' }
]

const stage = computed<IncidentReportStage>(() => props.detail.report_stage || 'draft')
const qualityReview = computed(() => props.detail.quality_review || {})
const groupReview = computed(() => props.detail.sre_group_review || {})
const canEdit = computed(() => Boolean(props.detail.can_manage))
const reviewDenied = ref(false)
const canGroupReview = computed(() =>
  store.isManager.value && props.detail.can_group_review === true && !reviewDenied.value
)

const localViewMode = ref<'edit' | 'preview'>(props.viewMode || 'edit')
const currentViewMode = computed<'edit' | 'preview'>({
  get: () => props.viewMode ?? localViewMode.value,
  set: (next) => {
    localViewMode.value = next
    emit('update:viewMode', next)
  }
})
const showEditor = computed(() => currentViewMode.value === 'edit' && canEdit.value)
const aiTasksOpen = ref(false)
const qualityModalOpen = ref(false)
const flowHostRef = ref<HTMLElement | null>(null)
const flowPanelRef = ref<HTMLElement | null>(null)
const flowPanelStyle = ref<Record<string, string>>({})
const flowHovered = ref(false)
const flowPinned = ref(false)
let flowCloseTimer: ReturnType<typeof setTimeout> | null = null
const busyAction = ref<'' | 'draft' | 'save' | 'sre_approve' | 'ai_review' | 'quality_save' | 'group_review'>('')
const busyPlanItemKey = ref('')
const dirty = ref(false)
const conflictMsg = ref('')
const formVersion = ref(props.detail.version)
let syncedForm: ReturnType<typeof buildSavePayload> | null = null
const writing = computed(() => Boolean(busyAction.value || busyPlanItemKey.value))

// Single plan-item gateway Jira confirmation modal state (reuses shared composable)
const planJiraOpts = useJiraGatewayOptions()
let planJiraSession = 0
const planJiraModal = reactive({
  open: false,
  kind: 'short' as 'short' | 'long',
  index: -1,
  project_key: '',
  category: '',
  assignee: '',
  estimate_hours: '',
  userEditedProjectKey: false,
  errors: {} as JiraGatewayFieldErrors
})

const planJiraTargetItem = computed<IncidentPlanItem | null>(() => {
  if (!planJiraModal.open || planJiraModal.index < 0) return null
  const list = planJiraModal.kind === 'short' ? form.short_plan_items : form.long_plan_items
  return list[planJiraModal.index] ?? null
})

const planJiraEventSystem = computed(() => normalizeEventSystemText(props.detail.event.system))
const planJiraSystemResolution = computed(() => planJiraOpts.resolveEventSystem(props.detail.event.system))
const planJiraConfigured = computed(() =>
  planJiraOpts.isCreateConfigured(props.detail.jira_create_configured)
)
const planJiraProjectMembers = computed(() => planJiraOpts.membersForProject(props.projectId))

const planJiraNeedsAssigneePicker = computed(() => {
  const item = planJiraTargetItem.value
  if (!item || !planJiraOpts.optionsLoaded.value) return false
  const orig = item.assignee.trim()
  return !orig || !planJiraProjectMembers.value.includes(orig)
})

const planJiraEffectiveAssignee = computed(() => {
  const item = planJiraTargetItem.value
  const orig = item?.assignee.trim() || ''
  if (orig && planJiraProjectMembers.value.includes(orig)) return orig
  return planJiraModal.assignee.trim()
})

const planJiraSubmitDisabled = computed(() => {
  if (!planJiraModal.open || Boolean(busyPlanItemKey.value)) return true
  if (!planJiraConfigured.value || planJiraOpts.catalogState.value === 'loading') return true
  if (planJiraOpts.loadingOptions.value || Boolean(planJiraOpts.optionsError.value)) return true
  if (!planJiraOpts.optionsLoaded.value) return true
  return false
})

function clearPlanJiraError(field: JiraGatewayField) {
  if (!planJiraModal.errors[field]) return
  const next = { ...planJiraModal.errors }
  delete next[field]
  planJiraModal.errors = next
}

function onPlanJiraProjectKeyChange(val: string) {
  planJiraModal.project_key = val
  planJiraModal.userEditedProjectKey = true
  clearPlanJiraError('project_key')
}

function applyPlanJiraDefaultSystem() {
  if (!planJiraModal.open || planJiraModal.userEditedProjectKey) return
  const resolution = planJiraSystemResolution.value
  if (resolution.status === 'loading') return
  planJiraModal.project_key = resolution.matchedId
  if (resolution.matchedId) clearPlanJiraError('project_key')
}

function applyPlanJiraDefaultCategory() {
  if (!planJiraModal.open) return
  planJiraModal.category = planJiraOpts.eventCategory(planJiraModal.category)
  if (planJiraModal.category) clearPlanJiraError('category')
}

watch(planJiraEventSystem, applyPlanJiraDefaultSystem)

async function loadPlanJiraGatewayOptions(opened = planJiraSession) {
  const isCurrent = () => opened === planJiraSession
  await planJiraOpts.loadAll(isCurrent)
  if (!isCurrent()) return
  applyPlanJiraDefaultSystem()
  applyPlanJiraDefaultCategory()
}

async function retryPlanJiraSystems() {
  const opened = planJiraSession
  await planJiraOpts.loadSystems(() => opened === planJiraSession)
  if (opened === planJiraSession) {
    applyPlanJiraDefaultSystem()
  }
}

async function retryPlanJiraOptions() {
  const opened = planJiraSession
  await planJiraOpts.loadOptions(() => opened === planJiraSession)
  if (opened === planJiraSession) {
    applyPlanJiraDefaultSystem()
    applyPlanJiraDefaultCategory()
  }
}

function openPlanJiraModal(kind: 'short' | 'long', idx: number) {
  planJiraSession++
  const opened = planJiraSession
  planJiraModal.kind = kind
  planJiraModal.index = idx
  planJiraModal.project_key = ''
  planJiraModal.category = ''
  planJiraModal.assignee = ''
  planJiraModal.estimate_hours = ''
  planJiraModal.userEditedProjectKey = false
  planJiraModal.errors = {}
  planJiraModal.open = true
  planJiraOpts.reset()
  void loadPlanJiraGatewayOptions(opened)
}

function closePlanJiraModal() {
  if (busyPlanItemKey.value) return
  planJiraSession++
  planJiraModal.open = false
}

const flowPopoverVisible = computed(() => flowHovered.value || flowPinned.value)

function repositionFlowPopover() {
  if (typeof window === 'undefined') return
  const host = flowHostRef.value
  const panel = flowPanelRef.value
  if (!host || !panel) return
  const vw = document.documentElement?.clientWidth || window.innerWidth
  const margin = 12
  const hostRect = host.getBoundingClientRect()
  const maxW = Math.max(280, Math.min(840, vw - margin * 2))
  const panelWidth = Math.min(panel.offsetWidth || maxW, maxW)
  const desiredLeft = Math.max(margin, Math.min(hostRect.left, vw - margin - panelWidth))
  flowPanelStyle.value = {
    left: `${Math.round(desiredLeft - hostRect.left)}px`,
    maxWidth: `${maxW}px`
  }
}

watch(flowPopoverVisible, (open) => {
  if (open) {
    void nextTick(() => repositionFlowPopover())
  }
})

function onFlowEnter() {
  if (flowCloseTimer) {
    clearTimeout(flowCloseTimer)
    flowCloseTimer = null
  }
  flowHovered.value = true
}

function onFlowLeave() {
  if (flowCloseTimer) clearTimeout(flowCloseTimer)
  flowCloseTimer = setTimeout(() => {
    flowHovered.value = false
    flowCloseTimer = null
  }, 200)
}

function toggleFlowPin() {
  if (flowCloseTimer) {
    clearTimeout(flowCloseTimer)
    flowCloseTimer = null
  }
  flowPinned.value = !flowPinned.value
  if (!flowPinned.value) flowHovered.value = false
}

function closeFlowPopover() {
  if (flowCloseTimer) {
    clearTimeout(flowCloseTimer)
    flowCloseTimer = null
  }
  flowHovered.value = false
  flowPinned.value = false
}

onBeforeUnmount(() => {
  planJiraSession++
  if (flowCloseTimer) {
    clearTimeout(flowCloseTimer)
    flowCloseTimer = null
  }
})

// Local editable form state synced with props.detail.report_data
const form = reactive({
  scenario: '',
  conclusion: '',
  handling: '',
  short_plan: '',
  long_plan: '',
  short_plan_items: [] as IncidentPlanItem[],
  long_plan_items: [] as IncidentPlanItem[],
  impact_scope: '',
  timeline: [] as IncidentTimelineEntry[],
  analysis_path: ''
})

const activePeople = computed(() =>
  store.selectableActivePeople.value.map((p) => ({ id: p.id, name: p.name }))
)

function clonePlanItems(raw: IncidentPlanItem[] | undefined, defaultPrio: TodoPriority): IncidentPlanItem[] {
  if (!Array.isArray(raw)) return []
  return raw.map((it) => ({
    title: it.title || '',
    assignee: it.assignee || '',
    assignee_name: it.assignee_name || (it.assignee ? store.personName(it.assignee) : ''),
    start_date: it.start_date || '',
    end_date: it.end_date || '',
    priority: (it.priority || defaultPrio) as TodoPriority,
    jira_key: it.jira_key || '',
    task_id: it.task_id ?? null,
    sync_state: it.sync_state || '',
    jira_status: it.jira_status || ''
  }))
}

function addPlanItem(kind: 'short' | 'long') {
  const next: IncidentPlanItem = {
    title: '',
    assignee: '',
    assignee_name: '',
    start_date: '',
    end_date: '',
    priority: kind === 'short' ? 'high' : 'medium',
    jira_key: '',
    task_id: null,
    sync_state: '',
    jira_status: ''
  }
  if (kind === 'short') form.short_plan_items.push(next)
  else form.long_plan_items.push(next)
  markDirty()
}

function removePlanItem(kind: 'short' | 'long', idx: number) {
  if (form[kind === 'short' ? 'short_plan_items' : 'long_plan_items'][idx]?.task_id) return
  if (kind === 'short') form.short_plan_items.splice(idx, 1)
  else form.long_plan_items.splice(idx, 1)
  markDirty()
}

function planAssigneeLabel(item: IncidentPlanItem): string {
  if (item.assignee) {
    const resolved = store.personName(item.assignee)
    if (resolved && resolved !== '—') return resolved
  }
  return item.assignee_name || item.assignee || '待指派'
}

function planItemConfirmHint(item: IncidentPlanItem): string {
  if (item.task_id) return '该整改事项已生成待办，点击查看跟进待办'
  const missing: string[] = []
  if (!item.title.trim()) missing.push('整改事项')
  if (!item.assignee.trim()) missing.push('跟进人')
  if (!item.start_date) missing.push('开始时间')
  if (!item.end_date) missing.push('结束时间')
  if (missing.length > 0) {
    return `请先填写${missing.join('、')}后点击确定，单条生成待办与 Jira`
  }
  if (item.start_date > item.end_date) {
    return '结束时间不能早于开始时间'
  }
  if (item.jira_key?.trim()) {
    return `点击确定生成该条待办并绑定 Jira「${item.jira_key.trim()}」`
  }
  if (!props.detail.jira_gateway && props.detail.jira_create_configured === false) {
    return 'Jira 建单尚未配置，当前不可自动建单；点击确定仅生成整改待办'
  }
  if (props.detail.jira_gateway) {
    return props.detail.jira_create_configured === false
      ? 'Jira 建单尚未配置，当前不可发起建单；点击确定可仅生成整改待办'
      : '点击确定配置网关建单选项并生成整改待办与 Jira'
  }
  return '点击确定单条生成整改待办与 Jira 任务'
}

function canConfirmPlanItem(item: IncidentPlanItem): boolean {
  if (item.task_id) return false
  return Boolean(
    item.title.trim() &&
      item.assignee.trim() &&
      item.start_date &&
      item.end_date &&
      item.start_date <= item.end_date
  )
}

async function submitPlanItemTask(
  kind: 'short' | 'long',
  idx: number,
  opts: { createJira: boolean; jiraOptions?: JiraCreateOptions; unconfiguredHint?: boolean }
): Promise<boolean> {
  if (!canEdit.value || reportWriteBlocked.value) return false
  const list = kind === 'short' ? form.short_plan_items : form.long_plan_items
  const item = list[idx]
  if (!item || item.task_id) return false

  const key = `${kind}-${idx}`
  busyPlanItemKey.value = key
  conflictMsg.value = ''
  try {
    const reqPayload: Parameters<typeof api.createIncidentPlanItemTask>[2] = {
      version: formVersion.value,
      plan: kind,
      index: idx,
      item: {
        title: item.title.trim(),
        assignee: item.assignee.trim(),
        start_date: item.start_date,
        end_date: item.end_date,
        priority: item.priority,
        jira_key: (item.jira_key || '').trim()
      },
      create_jira: opts.createJira,
      ...(opts.jiraOptions ? { jira_options: opts.jiraOptions } : {})
    }
    const res = await api.createIncidentPlanItemTask(props.projectId, props.detail.event.id, reqPayload)

    if (res.detail.event.id !== props.detail.event.id || props.detail.version > res.detail.version) {
      conflictMsg.value = '其他窗口已更新，请刷新后核对建单结果。'
      emit('refresh')
      return false
    }
    // The single-item endpoint atomically saved this row's tracking fields.
    if (dirty.value && onlySchedulingChanged(kind, idx)) dirty.value = false
    formVersion.value = res.detail.version
    item.task_id = res.task.id
    item.assignee_name = res.task.assignee_name || planAssigneeLabel(item)
    if (res.task.jira_key) item.jira_key = res.task.jira_key
    item.sync_state = res.task.sync_state || (res.jira_queued ? 'queued' : 'unlinked')
    item.jira_status = res.task.jira_status || ''

    // The updated detail prop refreshes clean forms. Keep any unsaved draft intact.
    emit('updated', res.detail)

    if (res.jira_bound && res.task.jira_key) {
      store.toast(`已生成待办并绑定 Jira「${res.task.jira_key}」`, 'success', 3800)
    } else if (res.jira_queued) {
      store.toast('已生成整改待办并自动提交 Jira 建单', 'success', 3800)
    } else if (opts.unconfiguredHint || res.jira_create_configured === false) {
      store.toast('已生成整改待办；Jira 建单未配置，不可发起建单', 'info', 4600)
    } else if (res.jira_skipped_reason) {
      store.toast(res.jira_skipped_reason, 'info', 4600)
    } else if (opts.createJira) {
      store.toast('已生成整改待办，但未发起 Jira 建单，请在待办中核对', 'info', 4600)
    } else {
      store.toast('已生成整改待办', 'success')
    }
    return true
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      conflictMsg.value = err.message || '事件报告已被他人更新，请刷新核对后再试。'
      planJiraModal.open = false
    } else {
      store.notifyError(err, '生成待办与 Jira 失败')
    }
    return false
  } finally {
    busyPlanItemKey.value = ''
  }
}

async function handleConfirmPlanItem(kind: 'short' | 'long', idx: number) {
  if (!canEdit.value || reportWriteBlocked.value) return
  const list = kind === 'short' ? form.short_plan_items : form.long_plan_items
  const item = list[idx]
  if (!item || item.task_id) return
  if (!canConfirmPlanItem(item)) {
    store.toast(planItemConfirmHint(item), 'info')
    return
  }

  if (dirty.value && !onlySchedulingChanged(kind, idx)) {
    // Saving normalizes away blank rows. Use the persisted index for this exact row.
    const savedIndex = list.slice(0, idx).filter(row => row.title.trim()).length
    const saved = await handleSaveReport(true)
    if (!saved || saved.event.id !== props.detail.event.id) return
    await nextTick()
    if (saved.version !== props.detail.version) {
      conflictMsg.value = '报告版本已变化，请刷新核对后再建单。'
      return
    }
    const row = saved.report_data?.[kind === 'short' ? 'short_plan_items' : 'long_plan_items']?.[savedIndex]
    if (!row || row.task_id || row.title !== item.title.trim()) {
      conflictMsg.value = '计划事项已更新，请刷新核对后再建单。'
      return
    }
    idx = savedIndex
  }

  // 已填 Jira 单号：保持原绑定逻辑不变，不传 jira_options
  if (item.jira_key?.trim()) {
    await submitPlanItemTask(kind, idx, { createJira: true })
    return
  }

  // 网关模式：弹出网关建单确认弹窗
  if (props.detail.jira_gateway) {
    openPlanJiraModal(kind, idx)
    return
  }

  // 直连模式：若未配置建单则仅创建待办并明确提示，不误报 Jira 成功
  const directCreateJira = props.detail.jira_create_configured !== false
  await submitPlanItemTask(kind, idx, {
    createJira: directCreateJira,
    unconfiguredHint: !directCreateJira
  })
}

async function confirmPlanJiraLocalOnly() {
  if (!planJiraModal.open || !planJiraTargetItem.value) return
  const ok = await submitPlanItemTask(planJiraModal.kind, planJiraModal.index, {
    createJira: false,
    unconfiguredHint: !planJiraConfigured.value
  })
  if (ok) {
    planJiraSession++
    planJiraModal.open = false
  }
}

async function confirmPlanJiraWithGateway() {
  const item = planJiraTargetItem.value
  if (!planJiraModal.open || !item) return
  if (!planJiraConfigured.value) {
    store.toast('Jira 建单尚未配置，当前不可发起建单', 'info', 4200)
    return
  }
  if (planJiraSubmitDisabled.value) {
    store.toast(planJiraOpts.optionsError.value || '建单选项尚未加载完成，请稍候重试', 'error')
    return
  }

  const check = validateJiraGatewayRow({
    title: item.title,
    isEvent: true,
    defaultProjectKey: planJiraOpts.defaultProjectKey.value,
    categories: planJiraOpts.categories.value,
    allowedMembers: planJiraProjectMembers.value,
    existingStartDate: '',
    existingEndDate: '',
    draft: {
      project_key: planJiraModal.project_key,
      category: planJiraModal.category,
      assignee: planJiraEffectiveAssignee.value,
      estimate_hours: planJiraModal.estimate_hours,
      start_date: item.start_date,
      end_date: item.end_date
    },
    includeDatesInOptions: true
  })
  if (!check.ok || !check.option) {
    planJiraModal.errors = check.errors
    store.toast(check.firstToast || '请先完善网关建单必填项', 'error')
    return
  }

  planJiraModal.errors = {}
  const ok = await submitPlanItemTask(planJiraModal.kind, planJiraModal.index, {
    createJira: true,
    jiraOptions: check.option
  })
  if (ok) {
    planJiraSession++
    planJiraModal.open = false
  }
}

// Quality checkboxes (3-state: true=是, false=否, 'na'=不涉及; manually adjustable after AI review)
const qualityAnswers = reactive<Record<string, boolean | 'na' | null>>({
  scenario_clear: null,
  business_impact: null,
  steps_clear: null,
  one_click_recovery: null,
  service_capability: null
})
const savedQualityAnswers = reactive({ ...qualityAnswers })
const qualityModalDirty = computed(() =>
  QUALITY_LABELS.some(({ key }) => qualityAnswers[key] !== savedQualityAnswers[key])
)
function discardQualityAdjustments() {
  if (writing.value) return
  Object.assign(qualityAnswers, savedQualityAnswers)
}
const canAdjustQuality = computed(() => {
  if (stage.value === 'published' || stage.value === 'draft' || !props.detail.report_data?.sre_reviewed_at) {
    return false
  }
  if (stage.value === 'sre_approved') return canEdit.value
  return canEdit.value || canGroupReview.value
})
const allQualityAnswered = computed(() =>
  QUALITY_LABELS.every((m) => qualityAnswers[m.key] !== null)
)

// SRE Group Review panel state
const reviewComment = ref('')
const reviewParticipantsText = ref('')
const savedReviewParticipants = ref('')
const reviewDirty = computed(() =>
  Boolean(reviewComment.value.trim()) || reviewParticipantsText.value !== savedReviewParticipants.value
)
const reviewFormRef = ref<HTMLElement | null>(null)

watch(canGroupReview, allowed => {
  if (allowed) return
  // Only discard inaccessible review inputs. The owner's report and quality edits stay intact.
  reviewComment.value = ''
  reviewParticipantsText.value = savedReviewParticipants.value
})

function hasUnsavedDraft(): boolean {
  return dirty.value || qualityModalDirty.value || reviewDirty.value
}

const staleForm = computed(() => formVersion.value < props.detail.version)
const reportWriteBlocked = computed(() => writing.value || staleForm.value || qualityModalDirty.value)
const reviewBlocked = computed(() => reportWriteBlocked.value || dirty.value)
const qualityEditBlocked = computed(() => !canAdjustQuality.value || writing.value || dirty.value || staleForm.value)

function reloadReport() {
  if (writing.value || (hasUnsavedDraft() && !window.confirm('刷新会放弃未保存的报告、质检和评审修改，确认继续？'))) return
  syncFromDetail(props.detail, true, true)
  emit('refresh')
}

function syncFromDetail(d: EventRemediationDetail, force = false, resetViewMode = false) {
  if (hasUnsavedDraft() && !force) return
  formVersion.value = d.version
  const r = d.report_data
  form.scenario = r?.scenario || d.event.description || ''
  form.conclusion = r?.conclusion || ''
  form.handling = r?.handling || d.event.handle_process || ''
  form.short_plan = d.short_plan || r?.short_plan || ''
  form.long_plan = d.long_plan || r?.long_plan || ''
  form.short_plan_items = clonePlanItems(r?.short_plan_items, 'high')
  form.long_plan_items = clonePlanItems(r?.long_plan_items, 'medium')
  form.impact_scope = r?.impact_scope || d.event.affected_service || ''
  form.timeline = Array.isArray(r?.timeline)
    ? r!.timeline.map((row) => ({ time: row.time || '', actor: row.actor || '', action: row.action || '' }))
    : []
  form.analysis_path = r?.analysis_path || ''

  const qrItems = new Map<string, IncidentQualityItem>()
  for (const item of d.quality_review?.items || []) {
    qrItems.set(item.key, item)
  }
  for (const meta of QUALITY_LABELS) {
    const found = qrItems.get(meta.key)
    const answer = found?.answer
    qualityAnswers[meta.key] = typeof answer === 'boolean' || answer === 'na' ? answer : null
  }
  Object.assign(savedQualityAnswers, qualityAnswers)
  if (resetViewMode) {
    const sres = store.selectableActivePeople.value
      .filter((p) => p.role === 'sre' || p.role === 'admin')
      .slice(0, 4)
      .map((p) => p.name)
    savedReviewParticipants.value = sres.join('、') || store.state.user?.name || ''
    reviewParticipantsText.value = savedReviewParticipants.value
    reviewComment.value = ''
    qualityModalOpen.value = false
    if (props.viewMode === undefined) {
      localViewMode.value = d.report_stage === 'published' ? 'preview' : 'edit'
    }
    planJiraSession++
    planJiraModal.open = false
  }
  syncedForm = buildSavePayload(d.version)
  dirty.value = false
  conflictMsg.value = ''
}

watch(
  () => props.detail,
  (next, prev) => {
    reviewDenied.value = false
    const switchedEvent = !prev || prev.event.id !== next.event.id
    syncFromDetail(next, switchedEvent, switchedEvent)
    if (staleForm.value) {
      conflictMsg.value = '事件报告已在其他窗口更新。本地修改已保留，请复制需要的内容后刷新核对。'
    }
    if (planJiraModal.open && !busyPlanItemKey.value && prev && next.version !== prev.version) {
      closePlanJiraModal()
      conflictMsg.value = '事件报告已更新，请核对最新改进计划后再确认建单。'
    }
  },
  { immediate: true }
)

// A refresh held back while editing can be applied after the user reverts the last change.
watch(hasUnsavedDraft, (pending) => {
  if (!pending && staleForm.value && !writing.value) syncFromDetail(props.detail)
})

function markDirty() {
  dirty.value = true
}

function addTimelineRow() {
  form.timeline.push({ time: '', actor: '', action: '' })
  markDirty()
}

function removeTimelineRow(idx: number) {
  form.timeline.splice(idx, 1)
  markDirty()
}

function setQualityAnswer(key: string, val: boolean | 'na') {
  if (qualityEditBlocked.value) return
  qualityAnswers[key] = val
}

async function handleSaveQualityAdjust() {
  if (!canAdjustQuality.value || writing.value || (!qualityModalDirty.value && stage.value === 'ai_checked')) return
  if (dirty.value) {
    store.toast('请先保存当前报告修改，再保存质检调整', 'info')
    return
  }
  if (staleForm.value) {
    conflictMsg.value = '事件报告已在其他窗口更新，请刷新核对后再调整质检表。'
    return
  }
  const missing = QUALITY_LABELS.filter((m) => qualityAnswers[m.key] === null)
  if (missing.length) {
    store.toast('请先完成全部 5 项质量测评后再保存人工调整', 'info')
    return
  }
  const items = QUALITY_LABELS.map((m) => ({
    key: m.key,
    answer: qualityAnswers[m.key] as boolean | 'na'
  }))
  busyAction.value = 'quality_save'
  conflictMsg.value = ''
  try {
    const updated = await api.saveIncidentQualityReview(props.projectId, props.detail.event.id, {
      version: formVersion.value,
      items
    })
    syncFromDetail(updated, true)
    emit('updated', updated)
    store.toast('质检调整已保存，等待系统 SRE 或专用管理员终审', 'success', 3800)
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      conflictMsg.value = err.message || '事件报告已更新，请刷新后再保存质检调整。'
      emit('refresh')
    } else {
      store.notifyError(err, '保存质检调整失败')
    }
  } finally {
    busyAction.value = ''
  }
}

const qualityRows = computed(() => {
  const byKey = new Map<string, IncidentQualityItem>()
  for (const item of qualityReview.value.items || []) {
    byKey.set(item.key, item)
  }
  return QUALITY_LABELS.map((meta) => {
    const pending = qualityAnswers[meta.key] !== savedQualityAnswers[meta.key]
    const item = pending ? undefined : byKey.get(meta.key)
    const answer = qualityAnswers[meta.key]
    return {
      ...meta,
      pending,
      answer,
      passed: item ? item.passed : null,
      reason: item?.reason || '',
      suggestion: item?.suggestion || ''
    }
  })
})

const pipelineSteps = computed(() => {
  const st = stage.value
  const qrFailed = qualityReview.value.status === 'failed'
  const tasksCreated = props.totalTasks > 0
  const tasksClosed = props.totalTasks > 0 && props.doneTasks === props.totalTasks
  const idxMap: Record<IncidentReportStage, number> = {
    draft: 1,
    sre_approved: 2,
    ai_checked: 3,
    published: 4
  }
  const rank = idxMap[st]
  return [
    {
      num: 1,
      title: '拉取与 AI 初稿',
      sub: props.detail.report_data?.generated_by === 'ai' ? 'AI 已填充' : '模板已预填',
      state: 'done'
    },
    {
      num: 2,
      title: '报告编辑与人工复核',
      sub: props.detail.report_data?.sre_reviewed_by_name
        ? `${props.detail.report_data.sre_reviewed_by_name} 已复核`
        : '待人工复核',
      state: rank >= 2 ? 'done' : 'active'
    },
    {
      num: 3,
      title: 'AI 质量评价复核',
      sub: qualityReview.value.status === 'passed'
        ? `通过 (${qualityReview.value.score ?? 5}/5)`
        : qrFailed
          ? `待完善 (${qualityReview.value.score ?? 0}/5)`
          : '对照 5 项评价表',
      state: qrFailed ? 'warn' : rank >= 3 ? 'done' : rank === 2 ? 'active' : 'pending'
    },
    {
      num: 4,
      title: 'SRE 或管理员终审',
      sub: st === 'published'
        ? '已输出正式报告'
        : groupReview.value.status === 'rejected'
          ? '已退回修改'
          : '评审通过后输出',
      state: st === 'published' ? 'done' : st === 'ai_checked' ? 'active' : 'pending'
    },
    {
      num: 5,
      title: '改进待办 & Jira 跟进',
      sub: tasksClosed
        ? `已闭环 (${props.doneTasks}/${props.totalTasks})`
        : tasksCreated
          ? `跟进中 (${props.doneTasks}/${props.totalTasks})`
          : 'AI 自动拆解创建',
      state: tasksClosed ? 'done' : st === 'published' ? 'active' : 'pending'
    }
  ]
})

const completedStepCount = computed(
  () => pipelineSteps.value.filter((s) => s.state === 'done').length
)

const qualityTriggerMeta = computed(() => {
  if (qualityModalDirty.value) return { cls: 'is-warn', badge: '修改未保存' }
  if (qualityReview.value.status === 'passed') {
    return {
      cls: 'is-pass',
      badge: `通过 ${qualityReview.value.score ?? 5}/${qualityReview.value.max_score ?? 5}`
    }
  }
  if (qualityReview.value.status === 'failed') {
    return {
      cls: 'is-warn',
      badge: `待完善 ${qualityReview.value.score ?? 0}/${qualityReview.value.max_score ?? 5}`
    }
  }
  return { cls: 'is-idle', badge: '待复核' }
})

const stageTag = computed(() => {
  if (stage.value === 'published') return { label: '已输出正式事件报告', cls: 'tag-success' }
  if (stage.value === 'ai_checked') {
    if (qualityModalDirty.value) return { label: '质检修改未保存', cls: 'tag-warning' }
    if (qualityReview.value.status === 'failed') {
      return { label: '质检有待核对项 · 待 SRE 群体评审', cls: 'tag-warning' }
    }
    return { label: '待 SRE 群体评审', cls: 'tag-processing' }
  }
  if (stage.value === 'sre_approved') return { label: '人工复核通过 · 待 AI 质检', cls: 'tag-processing' }
  if (qualityReview.value.status === 'failed') return { label: 'AI 质检待完善', cls: 'tag-warning' }
  return { label: '初稿编辑中', cls: 'tag-default' }
})

function buildSavePayload(versionNum: number) {
  const cleanPlan = (items: IncidentPlanItem[]) =>
    items
      .filter((it) => it.title.trim())
      .map((it) => {
        const assigneeId = (it.assignee || '').trim()
        return {
          title: it.title.trim(),
          assignee: assigneeId,
          assignee_name: assigneeId ? planAssigneeLabel(it) : '',
          start_date: it.start_date || '',
          end_date: it.end_date || '',
          priority: it.priority,
          jira_key: (it.jira_key || '').trim(),
          ...(it.task_id ? { task_id: it.task_id } : {})
        }
      })
  return {
    version: versionNum,
    scenario: form.scenario,
    conclusion: form.conclusion,
    handling: form.handling,
    short_plan_items: cleanPlan(form.short_plan_items),
    long_plan_items: cleanPlan(form.long_plan_items),
    impact_scope: form.impact_scope,
    timeline: form.timeline
      .filter((r) => r.time.trim() || r.actor.trim() || r.action.trim())
      .map((row) => ({ ...row })),
    analysis_path: form.analysis_path
  }
}

function onlySchedulingChanged(kind: 'short' | 'long', idx: number): boolean {
  // Completing one saved idea's tracking fields needs no independent save.
  // Canceling the confirmation must leave the reviewed version untouched.
  if (!syncedForm || syncedForm.version !== formVersion.value) return false
  const key = kind === 'short' ? 'short_plan_items' : 'long_plan_items'
  const next = buildSavePayload(formVersion.value)
  const original = syncedForm[key][idx]
  if (!original || original.task_id || original.title !== next[key][idx]?.title ||
      (original.jira_key && original.jira_key !== next[key][idx]?.jira_key) ||
      form.short_plan_items.length !== next.short_plan_items.length ||
      form.long_plan_items.length !== next.long_plan_items.length) return false
  next[key][idx] = original
  return JSON.stringify(next) === JSON.stringify(syncedForm)
}

async function handleSaveReport(silent = false): Promise<EventRemediationDetail | null> {
  if (!canEdit.value || reportWriteBlocked.value) return null
  busyAction.value = 'save'
  conflictMsg.value = ''
  try {
    const updated = await api.saveIncidentReport(
      props.projectId,
      props.detail.event.id,
      buildSavePayload(formVersion.value)
    )
    if (updated.event.id !== props.detail.event.id || updated.version < props.detail.version) {
      conflictMsg.value = '报告版本已变化，请刷新核对后再操作。'
      return null
    }
    // A refresh may have arrived while the draft was dirty and the watcher kept
    // our old rows. Subsequent actions must use the saved version and row order.
    syncFromDetail(updated, true)
    emit('updated', updated)
    if (!silent) store.toast('事件报告已保存', 'success')
    return updated
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      conflictMsg.value = err.message || '报告已被他人更新，请刷新核对后再保存。'
    } else {
      store.notifyError(err, '保存事件报告失败')
    }
    return null
  } finally {
    busyAction.value = ''
  }
}

async function handleAiDraft() {
  if (!canEdit.value || reviewBlocked.value) return
  busyAction.value = 'draft'
  conflictMsg.value = ''
  try {
    const updated = await api.aiDraftIncidentReport(props.projectId, props.detail.event.id, {
      version: props.detail.version
    })
    dirty.value = false
    syncFromDetail(updated, true)
    emit('updated', updated)
    store.toast(
      updated.report_data?.generated_by === 'ai'
        ? 'AI 已按 7 步模板生成第一版事件报告'
        : '已按 7 步标准模板自动填充初稿，请系统 SRE 核对修改',
      'success',
      3800
    )
  } catch (err) {
    store.notifyError(err, 'AI 填充初稿失败')
  } finally {
    busyAction.value = ''
  }
}

function applyQualityResult(updated: EventRemediationDetail) {
  syncFromDetail(updated, true)
  emit('updated', updated)
  const passed = updated.quality_review?.passed
  const result = passed ? 'AI 质检通过' : 'AI 质检有待核对项，请查看质量测评表'
  store.toast(result + '。等待系统 SRE 或专用管理员终审', passed ? 'success' : 'info', 4800)
  if (!passed) qualityModalOpen.value = true
}

async function handleSreApproveAndAiCheck() {
  if (!canEdit.value || reportWriteBlocked.value) return
  let targetVersion = formVersion.value
  if (dirty.value) {
    const saved = await handleSaveReport(true)
    if (!saved) return
    targetVersion = saved.version
  }
  busyAction.value = 'sre_approve'
  conflictMsg.value = ''
  try {
    const updated = await api.sreApproveIncidentReport(props.projectId, props.detail.event.id, {
      version: targetVersion,
      auto_ai_review: true
    })
    applyQualityResult(updated)
  } catch (err) {
    store.notifyError(err, '提交人工复核失败')
  } finally {
    busyAction.value = ''
  }
}

async function handleAiQualityReview() {
  if (!canEdit.value || reviewBlocked.value || stage.value === 'published' ||
      !props.detail.report_data?.sre_reviewed_at) return
  const targetVersion = formVersion.value
  busyAction.value = 'ai_review'
  conflictMsg.value = ''
  try {
    const updated = await api.aiReviewIncidentReport(props.projectId, props.detail.event.id, {
      version: targetVersion
    })
    applyQualityResult(updated)
  } catch (err) {
    store.notifyError(err, 'AI 质量复核失败')
  } finally {
    busyAction.value = ''
  }
}

async function handleGroupReview(decision: 'approve' | 'reject') {
  if (!canGroupReview.value || reviewBlocked.value || stage.value !== 'ai_checked') return
  if (decision === 'reject' && !reviewComment.value.trim()) {
    store.toast('退回修改时请填写评审修改意见', 'error')
    return
  }
  busyAction.value = 'group_review'
  try {
    const participants = reviewParticipantsText.value
      .split(/[、,，;；\s]+/)
      .map((s) => s.trim())
      .filter(Boolean)
    const updated = await api.groupReviewIncidentReport(props.projectId, props.detail.event.id, {
      version: formVersion.value,
      decision,
      comment: reviewComment.value.trim(),
      participants
    })
    syncFromDetail(updated, true, true)
    emit('updated', updated)
    store.toast(
      decision === 'approve'
        ? '终审通过，事件报告已发布'
        : '已退回修改，请事件负责人核对评审意见',
      decision === 'approve' ? 'success' : 'info',
      4500
    )
  } catch (err) {
    if (err instanceof ApiError && err.status === 403) {
      reviewDenied.value = true
      emit('refresh')
    }
    store.notifyError(err, '提交 SRE 群体评审失败')
  } finally {
    busyAction.value = ''
  }
}

async function openAiTasks() {
  if (!canEdit.value || reportWriteBlocked.value) return
  if (dirty.value && canEdit.value) {
    const saved = await handleSaveReport(true)
    if (!saved) return
  }
  aiTasksOpen.value = true
}

function handleTasksCreated(updated: EventRemediationDetail) {
  emit('updated', updated)
  emit('go-tasks')
}

function formatShortTime(iso: string | null | undefined): string {
  if (!iso) return ''
  const when = new Date(iso)
  if (Number.isNaN(when.getTime())) return formatDateTime(iso).slice(0, 16)
  return new Intl.DateTimeFormat('sv-SE', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
  }).format(when)
}

function linkedTaskForPlanItem(item: IncidentPlanItem): EventRemediationTask | null {
  const tasks = props.detail.tasks || []
  if (item.task_id) {
    const byId = tasks.find((t) => t.id === item.task_id)
    if (byId) return byId
  }
  const key = (item.jira_key || '').trim().toUpperCase()
  if (key) {
    const byKey = tasks.find((t) => (t.jira_key || '').trim().toUpperCase() === key)
    if (byKey) return byKey
  }
  return null
}

const reportMoreMenuItems = computed<DropdownMenuItem[]>(() => {
  const items: DropdownMenuItem[] = []
  if (canEdit.value) {
    items.push({
      key: 'ai_draft',
      label: busyAction.value === 'draft' ? 'AI 填充中…' : 'AI 填充初稿',
      disabled: reviewBlocked.value,
      title: dirty.value ? '请先保存当前修改' : '重新生成后需重新复核'
    })
    if (currentViewMode.value === 'edit') {
      items.push({
        key: 'save',
        label: busyAction.value === 'save' ? '保存中…' : '保存草稿',
        disabled: reportWriteBlocked.value || !dirty.value
      })
    }
    if (stage.value === 'published') {
      items.push({
        key: 'ai_tasks',
        label: 'AI 拆解改进计划 → 创建待办 & Jira',
        primary: true,
        disabled: Boolean(busyAction.value),
        dividerBefore: true
      })
    }
  }
  const canExport = !dirty.value && (stage.value === 'published' || currentViewMode.value === 'preview')
  if (canExport) {
    items.push({
      key: 'export_docx',
      label: '导出 Word',
      href: api.incidentReportExportUrl(props.projectId, props.detail.event.id, 'docx'),
      download: true,
      dividerBefore: items.length > 0
    })
    items.push({
      key: 'export_md',
      label: '导出 MD',
      href: api.incidentReportExportUrl(props.projectId, props.detail.event.id, 'md'),
      download: true
    })
  }
  return items
})

function onReportMoreSelect(key: string) {
  if (key === 'ai_draft') void handleAiDraft()
  else if (key === 'save') void handleSaveReport(false)
  else if (key === 'ai_tasks') void openAiTasks()
}

defineExpose({
  hasUnsavedDraft,
  triggerAiDraft: () => handleAiDraft(),
  triggerSaveDraft: () => handleSaveReport(false),
  triggerAiTasks: () => openAiTasks(),
  openQualityModal: () => { qualityModalOpen.value = true },
  isDirty: dirty,
  isBusy: writing
})
</script>

<template>
  <div class="ir-workspace">
    <!-- 顶部操作栏（左侧内置隐藏式流程图按钮与质量测评弹窗按钮；会中精简模式默认隐藏） -->
    <section v-if="!compactChrome" class="panel ir-toolbar-card">
      <div class="ir-toolbar-left">
        <!-- 隐藏式 5 步流程图触发按钮（左侧，悬浮或点击弹出完整流程图） -->
        <div
          ref="flowHostRef"
          class="ir-flow-popover-host"
          @mouseenter="onFlowEnter"
          @mouseleave="onFlowLeave"
          @keydown.escape="closeFlowPopover"
        >
          <button
            type="button"
            class="btn btn-sm ir-flow-trigger"
            :class="{ active: flowPopoverVisible }"
            :aria-expanded="flowPopoverVisible"
            title="悬浮或点击查看 5 步事件处理流程图"
            @click="toggleFlowPin"
          >
            <span class="ir-flow-dot" :class="stage === 'published' ? 'is-done' : 'is-active'" />
            <span>流程图</span>
            <span class="t-num ir-flow-count">{{ completedStepCount }}/5</span>
            <span aria-hidden="true">▾</span>
          </button>

          <div
            v-show="flowPopoverVisible"
            ref="flowPanelRef"
            class="ir-stepper-popover"
            :style="flowPanelStyle"
            role="region"
            aria-label="事件报告处理流程图"
          >
            <div class="ir-stepper-pop-hd">
              <span class="font-medium t-sm">事件报告闭环流程</span>
              <span class="tag" :class="stageTag.cls">{{ stageTag.label }}</span>
            </div>
            <ol class="ir-stepper">
              <li
                v-for="step in pipelineSteps"
                :key="step.num"
                class="ir-step"
                :class="`is-${step.state}`"
                @click="step.num === 5 ? (closeFlowPopover(), emit('go-tasks')) : undefined"
              >
                <div class="ir-step-node">
                  <span v-if="step.state === 'done'" aria-hidden="true">✓</span>
                  <span v-else-if="step.state === 'warn'" aria-hidden="true">!</span>
                  <span v-else>{{ step.num }}</span>
                </div>
                <div class="ir-step-text">
                  <div class="ir-step-title">{{ step.title }}</div>
                  <div class="ir-step-sub">{{ step.sub }}</div>
                </div>
              </li>
            </ol>
          </div>
        </div>

        <!-- 质量测评表单弹窗按钮 -->
        <button
          type="button"
          class="btn btn-sm ir-quality-trigger"
          :class="qualityTriggerMeta.cls"
          @click="qualityModalOpen = true"
        >
          <span>质量测评表单</span>
          <span class="ir-qt-badge t-num">{{ qualityTriggerMeta.badge }}</span>
        </button>

        <!-- 报告阶段 / 初稿来源 / 输出时间：常态隐藏，鼠标悬浮或聚焦时弹出气泡 -->
        <div class="ir-bubble-host">
          <button
            type="button"
            class="btn btn-sm ir-info-bubble-btn"
            aria-label="查看报告状态、初稿来源与输出时间"
          >
            <span aria-hidden="true">ⓘ</span>
          </button>
          <div class="ir-hover-bubble ir-status-bubble" role="tooltip">
            <div class="ir-bubble-row">
              <span class="tag" :class="stageTag.cls">{{ stageTag.label }}</span>
            </div>
            <div v-if="detail.report_data?.model_label" class="ir-bubble-row t-xs t-2">
              初稿来源：{{ detail.report_data.model_label }}
            </div>
            <div v-if="detail.report_published_at" class="ir-bubble-row t-xs t-2 t-num">
              输出时间：{{ formatShortTime(detail.report_published_at) }}
            </div>
          </div>
        </div>

        <!-- 评审已通过状态气泡（常态仅显示紧凑徽章，悬浮或聚焦弹出完整评审意见与记录） -->
        <div v-if="stage === 'published'" class="ir-bubble-host" tabindex="0">
          <span class="tag tag-success ir-review-pill-trigger">
            ✓ 评审通过
          </span>
          <div class="ir-hover-bubble ir-review-bubble" role="tooltip">
            <div class="ir-bubble-row">
              <span class="tag tag-success">已通过 · 报告已输出</span>
              <span v-if="groupReview.reviewed_at" class="t-xs t-3 t-num">{{ formatShortTime(groupReview.reviewed_at) }}</span>
            </div>
            <div class="ir-bubble-desc">
              <b>评审通过：</b>{{ groupReview.comment || '同意输出正式事件报告' }}
            </div>
            <div class="ir-bubble-row t-xs t-2">
              评审人：{{ groupReview.reviewer_name || '—' }} · 参与评审：{{ (groupReview.participants || []).join('、') || '—' }}
            </div>
            <div v-if="groupReview.history && groupReview.history.length" class="ir-bubble-history">
              <div class="t-xs t-3 mb-1">评审记录（{{ groupReview.history.length }} 次）</div>
              <div v-for="(h, i) in groupReview.history" :key="i" class="t-xs ir-bubble-hist-row">
                <span class="tag" :class="h.decision === 'approve' ? 'tag-success' : 'tag-warning'">
                  {{ h.decision === 'approve' ? '通过' : '退回' }}
                </span>
                <span class="t-num t-3">{{ formatShortTime(h.reviewed_at) }}</span>
                <b>{{ h.reviewer_name }}</b>：{{ h.comment }}
              </div>
            </div>
          </div>
        </div>

        <span v-if="dirty" class="tag tag-warning">有未保存修改</span>
      </div>

      <div class="ir-toolbar-right">
        <div
          v-if="!hideToolbarModeSwitch"
          class="ir-mode-switch"
          role="tablist"
          aria-label="报告视图模式"
        >
          <button
            type="button"
            role="tab"
            class="ir-mode-btn"
            :class="{ active: currentViewMode === 'edit' }"
            :aria-selected="currentViewMode === 'edit'"
            @click="currentViewMode = 'edit'"
          >
            <span aria-hidden="true">✎</span> 编辑报告
          </button>
          <button
            type="button"
            role="tab"
            class="ir-mode-btn"
            :class="{ active: currentViewMode === 'preview' }"
            :aria-selected="currentViewMode === 'preview'"
            @click="currentViewMode = 'preview'"
          >
            <span aria-hidden="true">📄</span> 正式预览
          </button>
        </div>

        <button
          v-if="canEdit && currentViewMode === 'edit' && dirty"
          type="button"
          class="btn btn-sm"
          :disabled="reportWriteBlocked"
          @click="handleSaveReport(false)"
        >
          {{ busyAction === 'save' ? '保存中…' : '保存草稿' }}
        </button>

        <!-- 阶段主操作按钮 -->
        <button
          v-if="canEdit && (stage === 'draft' || dirty)"
          type="button"
          class="btn btn-sm btn-primary"
          :disabled="reportWriteBlocked"
          @click="handleSreApproveAndAiCheck"
        >
          {{ busyAction === 'sre_approve' ? '复核与 AI 质检中…' : '人工复核通过 → AI 质检' }}
        </button>

        <button
          v-else-if="canEdit && stage === 'sre_approved'"
          type="button"
          class="btn btn-sm btn-primary"
          :disabled="reviewBlocked"
          @click="handleAiQualityReview"
        >
          {{ busyAction === 'ai_review' ? 'AI 质检中…' : 'AI 对照质量表复核' }}
        </button>

        <button
          v-else-if="canGroupReview && stage === 'ai_checked'"
          type="button"
          class="btn btn-sm btn-primary"
          @click="reviewFormRef?.scrollIntoView({ block: 'nearest' })"
        >
          进入 SRE 群体评审
        </button>

        <ActionDropdown
          v-if="!hideToolbarMore && reportMoreMenuItems.length > 0"
          label="更多报告操作"
          :items="reportMoreMenuItems"
          align="right"
          stealth
          title="AI 填充、保存草稿或导出报告"
          @select="onReportMoreSelect"
        />
      </div>
    </section>

    <!-- 会中精简模式切换为编辑态时，展示轻量保存/复核快捷条，无需再展开额外工具栏 -->
    <div v-if="compactChrome && showEditor" class="ir-compact-edit-bar">
      <span class="t-xs t-2">
        <span class="tag tag-processing" style="margin-right: 6px">编辑模式</span>
        <span v-if="dirty" class="tag tag-warning">有未保存修改</span>
        <span v-else>可直接修改 7 步报告正文与改进计划</span>
      </span>
      <div class="flex items-center gap-2 flex-wrap">
        <button
          type="button"
          class="btn btn-sm"
          :disabled="reportWriteBlocked || !dirty"
          @click="handleSaveReport(false)"
        >
          {{ busyAction === 'save' ? '保存中…' : '保存草稿' }}
        </button>
        <button
          v-if="stage === 'draft' || dirty"
          type="button"
          class="btn btn-sm btn-primary"
          :disabled="reportWriteBlocked"
          @click="handleSreApproveAndAiCheck"
        >
          {{ busyAction === 'sre_approve' ? '复核与 AI 质检中…' : '复核通过 → AI 质检' }}
        </button>
        <button
          v-else-if="stage === 'sre_approved'"
          type="button"
          class="btn btn-sm btn-primary"
          :disabled="reviewBlocked"
          @click="handleAiQualityReview"
        >
          {{ busyAction === 'ai_review' ? 'AI 质检中…' : 'AI 质检复核' }}
        </button>
      </div>
    </div>

    <div v-if="qualityModalDirty && !qualityModalOpen" class="ir-alert ir-alert-warn ir-alert-conflict" role="alert">
      <span>质检选项尚未保存。请先保存或放弃质检修改，再编辑报告或提交评审。</span>
      <button type="button" class="btn btn-sm" @click="qualityModalOpen = true">继续修改</button>
      <button type="button" class="btn btn-sm" :disabled="writing" @click="discardQualityAdjustments">放弃质检修改</button>
    </div>
    <div v-if="conflictMsg" class="ir-alert ir-alert-warn ir-alert-conflict" role="alert">
      <span>⚠ {{ conflictMsg }}</span>
      <button type="button" class="btn btn-sm" :disabled="writing" @click="reloadReport">
        刷新最新报告
      </button>
    </div>
    <div v-if="detail.report_data?.notice" class="ir-alert ir-alert-info">
      {{ detail.report_data.notice }}
    </div>

    <!-- SRE 群体评审卡片（仅待评审或退回修改时展开表单；已通过状态已折叠为顶部悬浮气泡） -->
    <section
      v-if="!compactChrome && (reviewDirty || stage === 'ai_checked' || (stage !== 'published' && groupReview.status === 'rejected'))"
      class="panel ir-card ir-review-card"
      :class="{ 'is-ready': stage === 'ai_checked' }"
    >
      <div class="ir-card-hd">
        <div class="ir-card-title-group ir-bubble-host" tabindex="0">
          <span class="ir-badge-num">评审</span>
          <h3>SRE 群体评审与报告输出</h3>
          <div
            v-if="stage === 'ai_checked' || groupReview.status === 'rejected'"
            class="ir-hover-bubble"
            role="tooltip"
          >
            <span v-if="stage === 'ai_checked'" class="tag tag-processing">待 SRE 群体评审</span>
            <span v-else-if="groupReview.status === 'rejected'" class="tag tag-warning">上次评审退回修改</span>
          </div>
        </div>
      </div>

      <p v-if="stage === 'ai_checked' && !canGroupReview" class="t-sm t-2">
        等待系统 SRE 或专用管理员终审。只有他们可以退回或发布报告。
      </p>
      <div v-if="canGroupReview && (stage === 'ai_checked' || reviewDirty)" ref="reviewFormRef" class="ir-review-form">
        <div class="ir-review-grid">
          <div class="form-item" style="margin-bottom: 0">
            <label class="form-label">参与评审 SRE 成员</label>
            <input
              v-model="reviewParticipantsText"
              :disabled="writing"
              type="text"
              class="input input-sm"
              placeholder="多人用顿号或逗号分隔，如：张三、李四、王五"
            />
          </div>
          <div class="form-item" style="margin-bottom: 0">
            <label class="form-label">群体评审结论 / 修改意见</label>
            <input
              v-model="reviewComment"
              :disabled="writing"
              type="text"
              class="input input-sm"
              placeholder="通过可留空默认「评审通过，同意输出报告」；退回时请说明具体修改点"
            />
          </div>
        </div>
        <div v-if="stage === 'ai_checked'" class="ir-review-actions">
          <span v-if="dirty" class="t-xs t-3" style="margin-right: auto">
            请先保存修改并重新复核，避免发布旧稿。
          </span>
          <span v-else-if="!qualityModalDirty && qualityReview.status === 'failed'" class="t-xs ir-soft-warn" style="margin-right: auto">
            质检有待核对项，请查看「质量测评表单」后再决定是否发布。
          </span>
          <button
            type="button"
            class="btn btn-sm"
            :disabled="reviewBlocked"
            @click="handleGroupReview('reject')"
          >
            退回修改
          </button>
          <button
            type="button"
            class="btn btn-sm btn-primary"
            :disabled="reviewBlocked"
            @click="handleGroupReview('approve')"
          >
            {{ busyAction === 'group_review' ? '提交中…' : '评审通过 · 输出正式事件报告' }}
          </button>
        </div>
      </div>

      <details v-if="groupReview.history && groupReview.history.length" class="ir-review-history">
        <summary class="t-xs t-2">评审记录（{{ groupReview.history.length }} 次）</summary>
        <ul class="ir-history-list">
          <li v-for="(h, i) in groupReview.history" :key="i" class="t-xs">
            <span class="tag" :class="h.decision === 'approve' ? 'tag-success' : 'tag-warning'">
              {{ h.decision === 'approve' ? '通过' : '退回' }}
            </span>
            <span class="t-num t-3">{{ formatShortTime(h.reviewed_at) }}</span>
            <b>{{ h.reviewer_name }}</b>
            <span v-if="h.participants?.length" class="t-3">（参与：{{ h.participants.join('、') }}）</span>
            <span>：{{ h.comment }}</span>
          </li>
        </ul>
      </details>
    </section>

    <!-- 7 步标准事件报告正文 -->
    <!-- Fieldset also locks the inputs while saving on browsers without inert. -->
    <fieldset
      :disabled="writing || qualityModalDirty"
      :inert="writing"
      aria-label="事件报告正文"
      class="panel ir-card ir-doc-card"
      :class="{ 'is-preview': currentViewMode === 'preview' }"
    >
      <div class="ir-doc-header" v-if="currentViewMode === 'preview'">
        <h2 class="ir-doc-title t-num" :title="detail.event.title">
          {{ detail.event.jira_key || `INC-${detail.event.id}` }}
        </h2>
        <div class="t-xs t-2">
          发生时间：{{ formatShortTime(detail.event.occurred_at) || '待补录' }} ｜
          事件负责人：{{ detail.owner_name || detail.owner || '未指派' }} ｜
          报告发布：{{ formatShortTime(detail.report_published_at) || '未正式发布' }}
        </div>
      </div>

      <!-- 一、场景描述 -->
      <div class="ir-section">
        <div class="ir-sec-hd">
          <span class="ir-sec-idx">一</span>
          <h4>场景描述</h4>
          <span class="ir-bubble-host ir-hint-host" tabindex="0" aria-label="填写说明">
            <span class="ir-hint-icon" aria-hidden="true">ⓘ</span>
            <span class="ir-hover-bubble ir-hint-bubble" role="tooltip">对应拉取的故障现象描述与通报信息</span>
          </span>
        </div>
        <textarea
          v-if="showEditor"
          v-model="form.scenario"
          class="textarea ir-textarea"
          rows="3"
          maxlength="4000"
          placeholder="描述故障/应急发现时间、告警现象、涉及系统及业务表现…"
          @input="markDirty"
        />
        <div v-else class="ir-prose">{{ form.scenario || '（暂未填写）' }}</div>
      </div>

      <!-- 二、结论 -->
      <div class="ir-section">
        <div class="ir-sec-hd">
          <span class="ir-sec-idx">二</span>
          <h4>结论</h4>
          <span class="ir-bubble-host ir-hint-host" tabindex="0" aria-label="填写说明">
            <span class="ir-hint-icon" aria-hidden="true">ⓘ</span>
            <span class="ir-hover-bubble ir-hint-bubble" role="tooltip">描述告警 / 事件的根本原因</span>
          </span>
        </div>
        <textarea
          v-if="showEditor"
          v-model="form.conclusion"
          class="textarea ir-textarea"
          rows="3"
          maxlength="4000"
          placeholder="明确事件根因（如变更漏连线、配置错误、容量瓶颈等）及触发机制…"
          @input="markDirty"
        />
        <div v-else class="ir-prose">{{ form.conclusion || '（暂未填写）' }}</div>
      </div>

      <!-- 三、处置方式 -->
      <div class="ir-section">
        <div class="ir-sec-hd">
          <span class="ir-sec-idx">三</span>
          <h4>处置方式</h4>
          <span class="ir-bubble-host ir-hint-host" tabindex="0" aria-label="填写说明">
            <span class="ir-hint-icon" aria-hidden="true">ⓘ</span>
            <span class="ir-hover-bubble ir-hint-bubble" role="tooltip">对应拉取的现场应急处置步骤（建议按序编号）</span>
          </span>
        </div>
        <textarea
          v-if="showEditor"
          v-model="form.handling"
          class="textarea ir-textarea"
          rows="4"
          maxlength="6000"
          placeholder="1、应急止血措施…&#10;2、业务恢复操作及验证结果…"
          @input="markDirty"
        />
        <div v-else class="ir-prose">{{ form.handling || '（暂未填写）' }}</div>
      </div>

      <!-- 四、改进计划（短期解决方案 + 长期解决方案，正式预览模式不显示批量转待办与查看跟进待办按钮） -->
      <div class="ir-section ir-section-plans">
        <div class="ir-sec-hd">
          <span class="ir-sec-idx">四</span>
          <h4>改进计划</h4>
          <span class="ir-bubble-host ir-hint-host" tabindex="0" aria-label="填写说明">
            <span class="ir-hint-icon" aria-hidden="true">ⓘ</span>
            <span class="ir-hover-bubble ir-hint-bubble" role="tooltip">可先仅填写整改事项保存想法；确定跟进人与起止时间后可逐条点击「确定」生成待办与 Jira</span>
          </span>
          <div v-if="showEditor" class="ir-sec-ops">
            <button
              v-if="canEdit"
              type="button"
              class="btn btn-sm"
              :disabled="Boolean(busyAction)"
              @click="openAiTasks"
            >
              <AiMark class="ir-ai-ico" />
              批量转待办 & Jira
            </button>
            <button
              v-if="totalTasks > 0"
              type="button"
              class="btn btn-sm"
              @click="emit('go-tasks')"
            >
              查看跟进待办 ({{ doneTasks }}/{{ totalTasks }}) ›
            </button>
          </div>
        </div>

        <div class="ir-plans-stack">
          <div
            v-for="planGroup in [
              { kind: 'short' as const, label: '短期解决方案', items: form.short_plan_items, fallbackText: form.short_plan },
              { kind: 'long' as const, label: '长期解决方案', items: form.long_plan_items, fallbackText: form.long_plan }
            ]"
            :key="planGroup.kind"
            class="ir-plan-box"
            :class="`is-${planGroup.kind}`"
          >
            <div class="ir-plan-box-hd">
              <span class="ir-plan-dot" :class="planGroup.kind" />
              <b>{{ planGroup.label }}</b>
              <span class="tag tag-default t-num">{{ planGroup.items.length }} 项</span>
              <button
                v-if="showEditor"
                type="button"
                class="btn btn-sm ir-plan-add-btn"
                @click="addPlanItem(planGroup.kind)"
              >
                + 新增事项
              </button>
            </div>

            <!-- 编辑态：结构化行（事 / 跟进人 / 开始时间 / 结束时间 / 优先级 / Jira 任务（选填） / 逐条确定生成） -->
            <div v-if="showEditor" class="ir-plan-items-edit">
              <div v-if="planGroup.items.length === 0" class="t-xs t-3 ir-tl-empty">
                暂无事项，点击右上角「+ 新增事项」可先记录整改事项想法，评审后再补填跟进人与起止时间并逐条生成。
              </div>
              <template v-else>
                <div class="ir-pi-head">
                  <span>整改事项（事）</span>
                  <span>跟进人</span>
                  <span>开始时间</span>
                  <span>结束时间</span>
                  <span>优先级</span>
                  <span>Jira 任务（选填）</span>
                  <span>操作</span>
                </div>
                <div
                  v-for="(item, idx) in planGroup.items"
                  :key="idx"
                  class="ir-pi-row"
                  :class="{ 'is-generated': Boolean(item.task_id) }"
                >
                  <input
                    v-model="item.title"
                    type="text"
                    maxlength="200"
                    class="input input-sm"
                    placeholder="填写整改事项（可先仅填此项保存）"
                    @input="markDirty"
                  />
                  <select
                    v-model="item.assignee"
                    class="select select-compact"
                    aria-label="跟进人"
                    @change="markDirty"
                  >
                    <option value="">待指派</option>
                    <option
                      v-if="item.assignee && !activePeople.some((p) => p.id === item.assignee)"
                      :value="item.assignee"
                    >
                      {{ planAssigneeLabel(item) }}
                    </option>
                    <option v-for="p in activePeople" :key="p.id" :value="p.id">
                      {{ p.name }}
                    </option>
                  </select>
                  <ConfirmedDateTime
                    v-model="item.start_date"
                    type="date"
                    class="input input-sm t-num"
                    aria-label="开始时间"
                    @update:model-value="markDirty"
                  />
                  <ConfirmedDateTime
                    v-model="item.end_date"
                    type="date"
                    class="input input-sm t-num"
                    aria-label="结束时间"
                    @update:model-value="markDirty"
                  />
                  <select
                    v-model="item.priority"
                    class="select select-compact"
                    aria-label="优先级"
                    @change="markDirty"
                  >
                    <option value="urgent">紧急</option>
                    <option value="high">高</option>
                    <option value="medium">中</option>
                    <option value="low">低</option>
                  </select>
                  <div class="ir-pi-jira-cell">
                    <JiraKeyBadge
                      v-if="item.task_id && item.jira_key"
                      :jira-key="item.jira_key"
                      :jira-status="linkedTaskForPlanItem(item)?.jira_status || item.jira_status"
                      :title="linkedTaskForPlanItem(item)?.title || item.title"
                      :assignee="linkedTaskForPlanItem(item)?.assignee_name || planAssigneeLabel(item)"
                      :jira-assignee="linkedTaskForPlanItem(item) ? jiraAssigneeText(linkedTaskForPlanItem(item)!) : ''"
                      :start-date="item.start_date"
                      :end-date="item.end_date"
                      :due-date="linkedTaskForPlanItem(item)?.due_date"
                      :local-done="linkedTaskForPlanItem(item)?.done"
                      :sync-state="linkedTaskForPlanItem(item)?.sync_state || item.sync_state"
                      :sync-error="linkedTaskForPlanItem(item)?.sync_error"
                      align="right"
                    />
                    <input
                      v-else
                      v-model="item.jira_key"
                      type="text"
                      maxlength="100"
                      class="input input-sm t-num"
                      placeholder="选填，如 OPS-123"
                      aria-label="Jira 任务（选填）"
                      :disabled="Boolean(item.task_id)"
                      @input="markDirty"
                    />
                  </div>
                  <div class="ir-pi-ops">
                    <button
                      v-if="item.task_id"
                      type="button"
                      class="btn btn-sm ir-pi-done-btn"
                      :title="
                        item.jira_key
                          ? `已生成待办并绑定 ${item.jira_key}，点击查看整改待办`
                          : item.sync_state === 'queued'
                            ? '已生成待办，Jira 同步中，点击查看'
                            : '已生成整改待办，点击查看'
                      "
                      @click="emit('go-tasks')"
                    >
                      ✓ 已生成
                    </button>
                    <button
                      v-else
                      type="button"
                      class="btn btn-sm btn-primary ir-pi-confirm-btn"
                      :disabled="!canConfirmPlanItem(item) || Boolean(busyAction) || Boolean(busyPlanItemKey)"
                      :title="planItemConfirmHint(item)"
                      @click="handleConfirmPlanItem(planGroup.kind, idx)"
                    >
                      {{ busyPlanItemKey === `${planGroup.kind}-${idx}` ? '生成中…' : '确定' }}
                    </button>
                    <button
                      type="button"
                      class="btn btn-sm btn-ghost ir-tl-del"
                      :disabled="Boolean(item.task_id)"
                      :title="item.task_id ? '请先在整改待办中核对关联任务' : '删除该事项'"
                      @click="removePlanItem(planGroup.kind, idx)"
                    >
                      ×
                    </button>
                  </div>
                </div>
              </template>
            </div>

            <!-- 正式报告预览态：结构化表格 -->
            <div v-else-if="planGroup.items.length > 0" class="table-wrap">
              <table class="table ir-tl-table">
                <thead>
                  <tr>
                    <th style="width: 52px; text-align: center">序号</th>
                    <th>事项</th>
                    <th style="width: 112px">跟进人</th>
                    <th style="width: 116px">开始时间</th>
                    <th style="width: 116px">结束时间</th>
                    <th style="width: 76px">优先级</th>
                    <th style="width: 128px">Jira 任务</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(item, idx) in planGroup.items" :key="idx">
                    <td class="t-num text-center t-2">{{ idx + 1 }}</td>
                    <td>{{ item.title || '—' }}</td>
                    <td>{{ planAssigneeLabel(item) }}</td>
                    <td class="t-num">{{ item.start_date || '—' }}</td>
                    <td class="t-num">{{ item.end_date || '—' }}</td>
                    <td>{{ priorityLabel(item.priority) }}</td>
                    <td class="t-num">
                      <JiraKeyBadge
                        v-if="item.jira_key"
                        :jira-key="item.jira_key"
                        :jira-status="linkedTaskForPlanItem(item)?.jira_status || item.jira_status"
                        :title="linkedTaskForPlanItem(item)?.title || item.title"
                        :assignee="linkedTaskForPlanItem(item)?.assignee_name || planAssigneeLabel(item)"
                        :jira-assignee="linkedTaskForPlanItem(item) ? jiraAssigneeText(linkedTaskForPlanItem(item)!) : ''"
                        :start-date="item.start_date"
                        :end-date="item.end_date"
                        :due-date="linkedTaskForPlanItem(item)?.due_date"
                        :local-done="linkedTaskForPlanItem(item)?.done"
                        :sync-state="linkedTaskForPlanItem(item)?.sync_state || item.sync_state"
                        :sync-error="linkedTaskForPlanItem(item)?.sync_error"
                        align="right"
                      />
                      <span v-else-if="item.task_id && item.sync_state === 'queued'" class="tag tag-default">同步中…</span>
                      <span v-else class="t-3">—</span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-else class="ir-prose">{{ planGroup.fallbackText || '（暂未填写）' }}</div>
          </div>
        </div>
      </div>

      <!-- 五、影响范围 -->
      <div class="ir-section">
        <div class="ir-sec-hd">
          <span class="ir-sec-idx">五</span>
          <h4>影响范围</h4>
          <span class="ir-bubble-host ir-hint-host" tabindex="0" aria-label="填写说明">
            <span class="ir-hint-icon" aria-hidden="true">ⓘ</span>
            <span class="ir-hover-bubble ir-hint-bubble" role="tooltip">明确是否影响业务、批次/交易延迟与持续时长</span>
          </span>
        </div>
        <textarea
          v-if="showEditor"
          v-model="form.impact_scope"
          class="textarea ir-textarea"
          rows="2"
          maxlength="3000"
          placeholder="例如：EOD_1 日终批前批次延迟至 1:44 结束，对客户交易无直接影响…"
          @input="markDirty"
        />
        <div v-else class="ir-prose">{{ form.impact_scope || '（暂未填写）' }}</div>
      </div>

      <!-- 六、事件发生过程（只记录时间、人物、动作） -->
      <div class="ir-section">
        <div class="ir-sec-hd">
          <span class="ir-sec-idx">六</span>
          <h4>事件发生过程（只记录时间、人物、动作）</h4>
          <div v-if="showEditor" class="ir-sec-ops">
            <button type="button" class="btn btn-sm" @click="addTimelineRow">+ 添加时间线</button>
          </div>
        </div>

        <div v-if="showEditor" class="ir-timeline-edit">
          <div v-if="form.timeline.length === 0" class="t-xs t-3 ir-tl-empty">
            暂无记录，可点击「+ 添加时间线」按时间顺序记录关键时间、人物与动作。
          </div>
          <div v-for="(row, idx) in form.timeline" :key="idx" class="ir-tl-row">
            <input
              v-model="row.time"
              type="text"
              maxlength="60"
              class="input input-sm t-num ir-tl-time"
              placeholder="时间，如 0:40"
              @input="markDirty"
            />
            <input
              v-model="row.actor"
              type="text"
              maxlength="80"
              class="input input-sm ir-tl-actor"
              placeholder="人物 / 角色"
              @input="markDirty"
            />
            <input
              v-model="row.action"
              type="text"
              maxlength="600"
              class="input input-sm ir-tl-action"
              placeholder="动作描述（只写涉及的，简洁准确）"
              @input="markDirty"
            />
            <button
              type="button"
              class="btn btn-sm btn-ghost ir-tl-del"
              title="删除该行"
              @click="removeTimelineRow(idx)"
            >
              ×
            </button>
          </div>
        </div>

        <div v-else-if="form.timeline.length" class="table-wrap">
          <table class="table ir-tl-table">
            <thead>
              <tr>
                <th style="width: 130px">时间</th>
                <th style="width: 150px">人物</th>
                <th>动作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, idx) in form.timeline" :key="idx">
                <td class="t-num font-medium">{{ row.time || '—' }}</td>
                <td>{{ row.actor || '—' }}</td>
                <td>{{ row.action || '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-else class="ir-prose">（暂未记录）</div>
      </div>

      <!-- 七、事件分析过程（排查路径） -->
      <div class="ir-section ir-section-last">
        <div class="ir-sec-hd">
          <span class="ir-sec-idx">七</span>
          <h4>事件分析过程（排查路径）</h4>
          <span class="ir-bubble-host ir-hint-host" tabindex="0" aria-label="填写说明">
            <span class="ir-hint-icon" aria-hidden="true">ⓘ</span>
            <span class="ir-hover-bubble ir-hint-bubble" role="tooltip">从开始到发现有用线索花了多少时间，及排查定位链路</span>
          </span>
        </div>
        <textarea
          v-if="showEditor"
          v-model="form.analysis_path"
          class="textarea ir-textarea"
          rows="3"
          maxlength="4000"
          placeholder="记录从开始排查到发现关键有效线索的耗时、排查路径及工具/日志依据…"
          @input="markDirty"
        />
        <div v-else class="ir-prose">{{ form.analysis_path || '（暂未填写）' }}</div>
      </div>

      <!-- 底部便捷保存与提交栏 -->
      <div v-if="showEditor" class="ir-doc-footer">
        <span class="t-xs t-3">
          四、改进计划中的短期/长期方案保存后会自动同步至「整改待办跟进」板块。
        </span>
        <div class="flex gap-2 flex-wrap">
          <button
            type="button"
            class="btn btn-sm"
            :disabled="reportWriteBlocked || !dirty"
            @click="handleSaveReport(false)"
          >
            {{ busyAction === 'save' ? '保存中…' : '保存修改' }}
          </button>
          <button
            v-if="stage === 'draft' || dirty"
            type="button"
            class="btn btn-sm btn-primary"
            :disabled="reportWriteBlocked"
            @click="handleSreApproveAndAiCheck"
          >
            {{ busyAction === 'sre_approve' ? '复核与 AI 质检中…' : '人工复核通过并执行 AI 质检' }}
          </button>
        </div>
      </div>
    </fieldset>

    <!-- 质量测评表单弹窗 -->
    <AppModal
      :open="qualityModalOpen"
      title="质量测评表单"
      width="900px"
      @close="qualityModalOpen = false"
    >
      <div class="ir-qm-top">
        <div class="ir-card-title-group">
          <span v-if="qualityModalDirty" class="tag tag-warning">修改未保存</span>
          <span
            v-else-if="qualityReview.status === 'passed'"
            class="tag tag-success t-num"
          >
            {{ qualityReview.manually_adjusted ? '人工确认通过' : 'AI 复核通过' }} · {{ qualityReview.score ?? 5 }}/{{ qualityReview.max_score ?? 5 }}
          </span>
          <span
            v-else-if="qualityReview.status === 'failed'"
            class="tag tag-warning t-num"
          >
            {{ qualityReview.manually_adjusted ? '已人工调整' : 'AI 质检提示' }} · {{ qualityReview.score ?? 0 }}/{{ qualityReview.max_score ?? 5 }}
          </span>
          <span v-else class="tag tag-default">待 AI 复核</span>
          <span v-if="qualityReview.na_count" class="tag tag-outline t-num">
            不涉及 {{ qualityReview.na_count }} 项
          </span>
          <span v-if="qualityReview.model_label" class="t-xs t-3">
            {{ qualityReview.model_label }}
          </span>
          <span v-if="qualityReview.adjusted_by_name" class="t-xs t-3">
            · {{ qualityReview.adjusted_by_name }} 人工调整
          </span>
        </div>

        <button
          v-if="canEdit && stage !== 'published' && detail.report_data?.sre_reviewed_at"
          type="button"
          class="btn btn-sm ir-ai-btn"
          :disabled="reviewBlocked"
          @click="handleAiQualityReview"
        >
          <AiMark class="ir-ai-ico" />
          {{ busyAction === 'ai_review' ? '复核中…' : qualityReview.checked_at ? '重新 AI 质检' : 'AI 质量复核' }}
        </button>
      </div>

      <div class="ir-qm-tip">
        <template v-if="stage === 'published'">已发布报告的质检结果只供查阅。修改报告正文后需重新复核。</template>
        <template v-else-if="stage === 'draft'">保存报告并完成人工复核后，可进行质量测评。</template>
        <template v-else>质检结果供 SRE 群体评审参考。五项测评之外的章节提示也需要核对。</template>
      </div>

      <div
        v-if="qualityReview.summary"
        class="ir-quality-summary"
        :class="qualityReview.passed ? 'is-pass' : 'is-warn'"
      >
        <div><b>{{ qualityModalDirty ? '上次保存的结论' : '复核结论' }}</b>　{{ qualityReview.summary }}</div>
        <ul v-if="qualityReview.extra_issues && qualityReview.extra_issues.length" class="ir-extra-issues">
          <li v-for="(issue, idx) in qualityReview.extra_issues" :key="idx">{{ issue }}</li>
        </ul>
      </div>

      <div class="table-wrap">
        <table class="table ir-quality-table">
          <thead>
            <tr>
              <th style="width: 56px; text-align: center">序号</th>
              <th style="width: 210px">质量测评项</th>
              <th style="width: 224px; text-align: center">是 / 否 / 不涉及</th>
              <th>复核依据与整改建议</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in qualityRows" :key="item.key">
              <td class="t-num text-center t-2">{{ item.index }}</td>
              <td class="font-medium">{{ item.label }}</td>
              <td class="text-center">
                <div class="ir-yn-group" role="group" :aria-label="item.label">
                  <button
                    type="button"
                    class="ir-yn-btn is-yes"
                    :class="{ active: item.answer === true }"
                    :disabled="qualityEditBlocked"
                    @click="setQualityAnswer(item.key, true)"
                  >
                    {{ item.answer === true ? '☑' : '☐' }} 是
                  </button>
                  <button
                    type="button"
                    class="ir-yn-btn is-no"
                    :class="{ active: item.answer === false }"
                    :disabled="qualityEditBlocked"
                    @click="setQualityAnswer(item.key, false)"
                  >
                    {{ item.answer === false ? '☑' : '☐' }} 否
                  </button>
                  <button
                    type="button"
                    class="ir-yn-btn is-na"
                    :class="{ active: item.answer === 'na' }"
                    :disabled="qualityEditBlocked"
                    @click="setQualityAnswer(item.key, 'na')"
                  >
                    {{ item.answer === 'na' ? '☑' : '☐' }} 不涉及
                  </button>
                </div>
              </td>
              <td>
                <div v-if="item.reason" class="ir-q-reason">
                  <span
                    class="ir-q-dot"
                    :class="item.answer === 'na' ? 'na' : item.passed === true ? 'pass' : item.passed === false ? 'fail' : 'idle'"
                  />
                  <span>{{ item.reason }}</span>
                </div>
                <div v-if="item.suggestion && item.answer !== 'na'" class="ir-q-sug">
                  建议：{{ item.suggestion }}
                </div>
                <span v-if="!item.reason && !item.suggestion" class="t-xs t-3">
                  {{ item.pending ? '选项已修改，保存后更新结果' : '暂无复核说明' }}
                </span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <template #footer>
        <span v-if="staleForm" class="t-xs t-warning" style="margin-right: auto">
          报告已有新版本，修改已保留。请关闭弹窗并核对最新报告。
        </span>
        <span v-else-if="dirty" class="t-xs t-warning" style="margin-right: auto">
          请先保存当前报告修改，再提交质检人工调整
        </span>
        <span v-else-if="qualityModalDirty" class="t-xs t-primary" style="margin-right: auto">
          质检选项已修改，点击右侧「保存人工调整」立即生效
        </span>
        <button v-if="qualityModalDirty" type="button" class="btn btn-sm" :disabled="writing" @click="discardQualityAdjustments">放弃质检修改</button>
        <button type="button" class="btn btn-sm" @click="qualityModalOpen = false">关闭</button>
        <button
          v-if="canAdjustQuality"
          type="button"
          class="btn btn-sm btn-primary"
          :disabled="qualityEditBlocked || !allQualityAnswered || (!qualityModalDirty && stage === 'ai_checked')"
          @click="handleSaveQualityAdjust"
        >
          {{ busyAction === 'quality_save' ? '保存中…' : '保存人工调整（进入下一步）' }}
        </button>
      </template>
    </AppModal>

    <!-- 单项改进计划网关建单确认弹窗 -->
    <AppModal
      :open="planJiraModal.open"
      title="生成整改待办并转 Jira"
      width="560px"
      :dismissible="!busyPlanItemKey"
      @close="closePlanJiraModal"
    >
      <div v-if="planJiraTargetItem" class="ir-pj-wrap">
        <div class="ir-pj-summary">
          <div class="font-medium t-1">{{ planJiraTargetItem.title }}</div>
          <div class="t-xs t-2 ir-pj-meta">
            <span>跟进人：{{ planAssigneeLabel(planJiraTargetItem) }}</span>
            <span>·</span>
            <span class="t-num">{{ planJiraTargetItem.start_date }} ~ {{ planJiraTargetItem.end_date }}</span>
            <span>·</span>
            <span>事件系统 <b class="t-1">{{ planJiraEventSystem || '未标明，请选择系统' }}</b></span>
          </div>
        </div>

        <div v-if="!planJiraConfigured" class="ir-alert ir-alert-warn" role="status">
          Jira 建单尚未配置，当前不可发起 Jira 建单。您仍可点击「仅生成整改待办」创建本地跟进待办。
        </div>

        <template v-else>
          <div v-if="planJiraOpts.optionsError.value" class="ir-alert ir-alert-warn" role="alert">
            {{ planJiraOpts.optionsError.value }}
            <button type="button" class="link-btn" @click="retryPlanJiraOptions">重试</button>
          </div>
          <div v-if="planJiraOpts.catalogNoticeText.value" class="t-xs t-3" role="status">
            {{ planJiraOpts.catalogNoticeText.value }}
            <button
              v-if="planJiraOpts.catalogState.value === 'error'"
              type="button"
              class="link-btn"
              @click="retryPlanJiraSystems"
            >
              重试
            </button>
          </div>

          <div class="ir-pj-form">
            <div class="form-item" style="margin-bottom: 0">
              <label class="form-label">系统 ID <span class="ir-req">*</span></label>
              <JiraSystemPicker
                :model-value="planJiraModal.project_key"
                :systems="planJiraOpts.systems.value"
                :searchable="planJiraOpts.catalogState.value === 'ready'"
                class="input input-sm t-num"
                :class="{ 'input-error': Boolean(planJiraModal.errors.project_key) }"
                maxlength="98"
                :disabled="planJiraOpts.catalogState.value === 'loading' || planJiraOpts.loadingOptions.value || Boolean(busyPlanItemKey)"
                @update:model-value="onPlanJiraProjectKeyChange"
              />
              <div v-if="planJiraModal.errors.project_key" class="form-error show" role="alert">
                {{ planJiraModal.errors.project_key }}
              </div>
              <div
                v-else-if="!planJiraModal.project_key.trim() && planJiraSystemResolution.hint"
                class="t-xs ir-pj-hint"
              >
                {{ planJiraSystemResolution.hint }}
              </div>
            </div>

            <div class="form-item" style="margin-bottom: 0">
              <label class="form-label">运维支持分类 <span class="ir-req">*</span></label>
              <select
                v-model="planJiraModal.category"
                class="select select-compact"
                :class="{ 'input-error': Boolean(planJiraModal.errors.category) }"
                :disabled="planJiraOpts.loadingOptions.value || Boolean(busyPlanItemKey)"
                @change="clearPlanJiraError('category')"
              >
                <option value="">请选择运维支持分类</option>
                <option v-for="cat in planJiraOpts.categories.value" :key="cat" :value="cat">
                  {{ cat }}
                </option>
              </select>
              <div v-if="planJiraModal.errors.category" class="form-error show" role="alert">
                {{ planJiraModal.errors.category }}
              </div>
            </div>

            <div v-if="planJiraNeedsAssigneePicker" class="form-item" style="margin-bottom: 0">
              <label class="form-label">Jira 经办人 <span class="ir-req">*</span></label>
              <select
                v-model="planJiraModal.assignee"
                class="select select-compact"
                :class="{ 'input-error': Boolean(planJiraModal.errors.assignee) }"
                :disabled="planJiraOpts.loadingOptions.value || Boolean(busyPlanItemKey)"
                @change="clearPlanJiraError('assignee')"
              >
                <option value="">
                  {{ planJiraProjectMembers.length ? '请补选项目在用成员' : '该项目暂无在用成员' }}
                </option>
                <option v-for="id in planJiraProjectMembers" :key="id" :value="id">
                  {{ store.personName(id) }}（{{ id }}）
                </option>
              </select>
              <div v-if="planJiraModal.errors.assignee" class="form-error show" role="alert">
                {{ planJiraModal.errors.assignee }}
              </div>
              <div v-else class="t-xs ir-pj-hint">
                当前跟进人 {{ planAssigneeLabel(planJiraTargetItem) }} 不在项目在用成员中，请补选 Jira 经办人
              </div>
            </div>

            <div class="form-item" style="margin-bottom: 0">
              <label class="form-label">预估工时（小时，选填）</label>
              <input
                v-model="planJiraModal.estimate_hours"
                type="text"
                inputmode="decimal"
                maxlength="16"
                placeholder="留空默认 2 小时"
                class="input input-sm t-num"
                :class="{ 'input-error': Boolean(planJiraModal.errors.estimate_hours) }"
                :disabled="Boolean(busyPlanItemKey)"
                @input="clearPlanJiraError('estimate_hours')"
              />
              <div v-if="planJiraModal.errors.estimate_hours" class="form-error show" role="alert">
                {{ planJiraModal.errors.estimate_hours }}
              </div>
            </div>
          </div>
        </template>
      </div>

      <template #footer>
        <div class="flex items-center justify-end w-full gap-2">
          <button type="button" class="btn btn-sm" :disabled="Boolean(busyPlanItemKey)" @click="closePlanJiraModal">
            取消
          </button>
          <button
            type="button"
            class="btn btn-sm"
            :disabled="Boolean(busyPlanItemKey)"
            @click="confirmPlanJiraLocalOnly"
          >
            {{ planJiraConfigured ? '仅生成待办' : '仅生成整改待办' }}
          </button>
          <button
            type="button"
            class="btn btn-sm btn-primary"
            :disabled="planJiraSubmitDisabled"
            @click="confirmPlanJiraWithGateway"
          >
            {{ busyPlanItemKey ? '提交中…' : '确认生成待办并转 Jira' }}
          </button>
        </div>
      </template>
    </AppModal>

    <IncidentAiTasksModal
      :open="aiTasksOpen"
      :project-id="projectId"
      :event-id="detail.event.id"
      :short-plan="form.short_plan"
      :long-plan="form.long_plan"
      :short-plan-items="form.short_plan_items"
      :long-plan-items="form.long_plan_items"
      :default-assignee="detail.owner"
      :event-system="detail.event.system"
      :detail-version="detail.version"
      :jira-gateway="detail.jira_gateway"
      :jira-create-configured="detail.jira_create_configured"
      @close="aiTasksOpen = false"
      @created="handleTasksCreated"
      @refresh="emit('refresh')"
    />
  </div>
</template>

<style scoped>
.ir-workspace {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

/* Left Hidden Flowchart Popover & Quality Modal Trigger */
.ir-flow-popover-host {
  position: relative;
  display: inline-flex;
  align-items: center;
}
.ir-flow-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
  border-color: var(--primary-border);
  background: var(--bg-card);
  color: var(--text-1);
}
.ir-flow-trigger:hover,
.ir-flow-trigger.active {
  border-color: var(--primary);
  background: var(--primary-bg);
  color: var(--primary-active);
}
.ir-flow-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
}
.ir-flow-dot.is-active { background: var(--primary); }
.ir-flow-dot.is-done { background: var(--success); }
.ir-flow-count {
  padding: 1px 5px;
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  font-size: 11px;
  color: var(--text-2);
}
.ir-stepper-popover {
  position: absolute;
  top: calc(100% + 8px);
  left: 0;
  z-index: 65;
  width: min(860px, calc(100vw - 36px));
  padding: 12px 14px;
  border-radius: var(--radius-lg, var(--radius));
  border: 1px solid var(--border);
  background: var(--bg-card);
  box-shadow: 0 12px 32px rgba(15, 23, 42, 0.16);
}
.ir-stepper-pop-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
}
.ir-quality-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
}
.ir-quality-trigger.is-pass {
  border-color: var(--success-border);
  background: var(--success-bg);
  color: var(--success-strong);
}
.ir-quality-trigger.is-warn {
  border-color: var(--warning-border);
  background: var(--warning-bg);
  color: var(--warning-text);
}
.ir-qt-badge {
  font-size: 11px;
  font-weight: 600;
}
.ir-qm-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.ir-stepper {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
}
.ir-step {
  position: relative;
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 8px 10px;
  border-radius: var(--radius);
  border: 1px solid var(--border-2);
  background: var(--bg-card);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}
.ir-step:last-child {
  cursor: pointer;
}
.ir-step:last-child:hover {
  border-color: var(--primary-border);
}
.ir-step.is-active {
  border-color: var(--primary-border);
  background: var(--primary-bg);
  box-shadow: 0 2px 8px rgba(22, 119, 255, 0.08);
}
.ir-step.is-done {
  border-color: var(--success-border);
  background: var(--success-bg);
}
.ir-step.is-warn {
  border-color: var(--warning-border);
  background: var(--warning-bg);
}
.ir-step-node {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 12px;
  font-weight: 700;
  background: var(--border-2);
  color: var(--text-2);
  margin-top: 1px;
}
.ir-step.is-active .ir-step-node {
  background: var(--primary);
  color: #fff;
}
.ir-step.is-done .ir-step-node {
  background: var(--success);
  color: #fff;
}
.ir-step.is-warn .ir-step-node {
  background: var(--warning);
  color: #fff;
}
.ir-step-text {
  min-width: 0;
}
.ir-step-title {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
  line-height: 1.3;
}
.ir-step-sub {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: 2px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* Action Toolbar */
.ir-toolbar-card {
  padding: 12px 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.ir-toolbar-left,
.ir-toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ir-mode-switch {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border-radius: 8px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
}
.ir-mode-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 0;
  background: transparent;
  padding: 4px 11px;
  font-size: var(--fs-xs);
  font-weight: 500;
  color: #1d4ed8;
  border-radius: 6px;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.15s ease, color 0.15s ease, box-shadow 0.15s ease;
}
.ir-mode-btn:hover:not(.active) {
  background: rgba(255, 255, 255, 0.72);
}
.ir-mode-btn.active {
  background: var(--primary);
  color: #fff;
  font-weight: 600;
  box-shadow: 0 2px 6px rgba(22, 119, 255, 0.25);
}
.ir-compact-edit-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 8px 12px;
  border-radius: var(--radius);
  border: 1px solid #bfdbfe;
  background: #f8fbff;
}
.ir-ai-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  border-color: var(--primary-border);
  background: var(--primary-bg);
  color: var(--primary-active);
}
.ir-ai-btn:hover:not(:disabled) {
  border-color: var(--primary);
  background: var(--bg-card);
}
.ir-ai-ico {
  width: 14px;
  height: 14px;
  flex-shrink: 0;
}

/* Alerts */
.ir-alert {
  padding: 10px 14px;
  border-radius: var(--radius);
  font-size: var(--fs-sm);
}
.ir-alert-info {
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--primary-active);
}
.ir-alert-warn {
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
}
.ir-alert-conflict {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

/* Cards */
.ir-card {
  padding: 16px 20px;
}
.ir-card-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.ir-card-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ir-card-title-group h3 {
  margin: 0;
  font-size: var(--fs-h3);
  font-weight: 600;
}
.ir-badge-num {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 2px 8px;
  border-radius: var(--radius-full);
  background: var(--primary-bg);
  color: var(--primary-active);
  font-size: var(--fs-xs);
  font-weight: 600;
}

/* Quality Assessment */
.ir-quality-summary {
  padding: 10px 14px;
  border-radius: var(--radius);
  font-size: var(--fs-sm);
  margin-bottom: 12px;
}
.ir-quality-summary.is-pass {
  background: var(--success-bg);
  border: 1px solid var(--success-border);
  color: var(--success-strong);
}
.ir-quality-summary.is-warn {
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
}
.ir-extra-issues {
  margin: 6px 0 0 18px;
  padding: 0;
  font-size: var(--fs-xs);
}
.ir-quality-table th,
.ir-quality-table td {
  padding: 9px 10px;
  vertical-align: middle;
}
.ir-qm-tip {
  padding: 8px 12px;
  margin-bottom: 12px;
  border-radius: var(--radius);
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--primary-active);
  font-size: var(--fs-xs);
  line-height: 1.5;
}
.ir-soft-warn {
  color: var(--warning-text);
  font-weight: 500;
}
.ir-yn-group {
  display: inline-flex;
  gap: 5px;
  flex-wrap: nowrap;
}
.ir-yn-btn {
  border: 1px solid var(--border);
  background: var(--bg-card);
  color: var(--text-2);
  border-radius: var(--radius-sm);
  padding: 3px 8px;
  font-size: var(--fs-xs);
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition: border-color 0.14s ease, background-color 0.14s ease, color 0.14s ease, box-shadow 0.14s ease;
}
.ir-yn-btn:not(:disabled):hover {
  border-color: var(--primary);
  color: var(--primary);
  box-shadow: var(--shadow-1);
}
.ir-yn-btn.active {
  border-color: var(--primary);
  background: var(--primary-bg);
  color: var(--primary-active);
  font-weight: 600;
}
.ir-yn-btn.is-no.active {
  border-color: var(--warning);
  background: var(--warning-bg);
  color: var(--warning-text);
}
.ir-yn-btn.is-na.active {
  border-color: #64748b;
  background: #f1f5f9;
  color: #334155;
}
.ir-yn-btn:disabled {
  cursor: default;
  opacity: 0.65;
}
.ir-q-dot.na { background: #64748b; }
.ir-q-reason {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  font-size: var(--fs-sm);
  color: var(--text-1);
}
.ir-q-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
  margin-top: 6px;
}
.ir-q-dot.pass { background: var(--success); }
.ir-q-dot.fail { background: var(--warning); }
.ir-q-dot.idle { background: var(--text-4); }
.ir-q-sug {
  font-size: var(--fs-xs);
  color: var(--warning-text);
  margin-top: 3px;
  padding-left: 15px;
}

/* SRE Group Review */
.ir-review-card.is-ready {
  border-color: var(--primary-border);
}
.ir-review-card.is-published {
  border-color: var(--success-border);
}
.ir-published-banner {
  padding: 10px 14px;
  border-radius: var(--radius);
  background: var(--success-bg);
  color: var(--success-strong);
  font-size: var(--fs-sm);
}
.ir-review-form {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.ir-review-grid {
  display: grid;
  grid-template-columns: 1fr 1.6fr;
  gap: 12px;
}
.ir-review-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  flex-wrap: wrap;
}
.ir-review-history {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--border-2);
}
.ir-history-list {
  list-style: none;
  padding: 6px 0 0;
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.ir-history-list li {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

/* 7-Section Report Document */
.ir-doc-card {
  min-width: 0;
  margin: 0;
  border: 0;
  display: flex;
  flex-direction: column;
  gap: 0;
}
.ir-doc-header {
  padding-bottom: 14px;
  margin-bottom: 14px;
  border-bottom: 2px solid var(--border-2);
}
.ir-doc-title {
  margin: 0 0 6px;
  font-size: var(--fs-h2);
}
.ir-section {
  padding: 14px 0;
  border-bottom: 1px solid var(--border-2);
}
.ir-section:first-child {
  padding-top: 0;
}
.ir-section-last {
  border-bottom: 0;
  padding-bottom: 4px;
}
.ir-sec-hd {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}
.ir-sec-idx {
  width: 24px;
  height: 24px;
  border-radius: var(--radius-sm);
  background: var(--primary-bg);
  color: var(--primary-active);
  font-weight: 700;
  font-size: var(--fs-xs);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}
.ir-sec-hd h4 {
  margin: 0;
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-1);
}
.ir-sec-ops {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ir-textarea {
  width: 100%;
  resize: vertical;
  line-height: 1.65;
}
.ir-prose {
  white-space: pre-wrap;
  line-height: 1.7;
  color: var(--text-1);
  background: var(--bg-page);
  padding: 10px 14px;
  border-radius: var(--radius);
  font-size: var(--fs-body);
}

/* Section 4 Structured Short & Long Plan Stack */
.ir-plans-stack {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.ir-plan-box {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 12px 14px;
  background: var(--bg-card);
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.ir-plan-box.is-short {
  border-left: 3px solid var(--warning);
}
.ir-plan-box.is-long {
  border-left: 3px solid var(--primary);
}
.ir-plan-box-hd {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: var(--fs-sm);
}
.ir-plan-add-btn {
  margin-left: auto;
}
.ir-plan-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.ir-plan-dot.short { background: var(--warning); }
.ir-plan-dot.long { background: var(--primary); }
.ir-plan-items-edit {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.ir-pi-head {
  display: grid;
  grid-template-columns: minmax(200px, 1.8fr) 114px 128px 128px 78px 124px 92px;
  gap: 8px;
  font-size: var(--fs-xs);
  color: var(--text-3);
  padding: 0 2px;
}
.ir-pi-row {
  display: grid;
  grid-template-columns: minmax(200px, 1.8fr) 114px 128px 128px 78px 124px 92px;
  gap: 8px;
  align-items: center;
}
.ir-pi-row.is-generated {
  background: color-mix(in srgb, var(--success-bg) 35%, transparent);
  border-radius: var(--radius-sm);
}
.ir-pi-ops {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 4px;
}
.ir-pi-confirm-btn {
  padding: 0 9px;
  white-space: nowrap;
}
.ir-pi-done-btn {
  padding: 0 7px;
  white-space: nowrap;
  border-color: var(--success-border);
  background: var(--success-bg);
  color: var(--success-strong);
}
@media (max-width: 1120px) {
  .ir-pi-head {
    display: none;
  }
  .ir-pi-row {
    grid-template-columns: repeat(3, minmax(0, 1fr));
    padding: 8px;
    border: 1px solid var(--border-2);
    border-radius: var(--radius-sm);
  }
  .ir-pi-row > :first-child {
    grid-column: 1 / -1;
  }
  .ir-pi-ops {
    justify-content: flex-start;
  }
}

/* Section 6 Structured Timeline */
.ir-timeline-edit {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.ir-tl-empty {
  padding: 12px;
  border-radius: var(--radius);
  background: var(--bg-page);
  text-align: center;
}
.ir-tl-row {
  display: grid;
  grid-template-columns: 120px 150px 1fr auto;
  gap: 8px;
  align-items: center;
}
.ir-tl-del {
  padding: 0 8px;
  color: var(--text-3);
}
.ir-tl-del:hover {
  color: var(--error-text);
}
.ir-tl-table th,
.ir-tl-table td {
  padding: 8px 10px;
}

.ir-doc-footer {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--border-2);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

/* Single plan-item gateway Jira confirm modal */
.ir-pj-wrap {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.ir-pj-summary {
  padding: 10px 12px;
  border-radius: var(--radius);
  border: 1px solid var(--border-2);
  background: var(--bg-page);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.ir-pj-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.ir-pj-form {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.ir-req {
  color: var(--error);
  font-weight: 600;
}
.ir-pj-hint {
  margin-top: 4px;
  color: var(--warning-text);
  line-height: 1.4;
}

/* 悬浮气泡：常态隐藏文字，鼠标悬浮或聚焦时弹出 */
.ir-bubble-host {
  position: relative;
  display: inline-flex;
  align-items: center;
}
.ir-info-bubble-btn {
  min-width: 28px;
  padding: 0 7px;
  color: var(--text-2);
  border-color: var(--border);
  background: var(--bg-page);
}
.ir-info-bubble-btn:hover,
.ir-info-bubble-btn:focus-visible {
  color: var(--primary);
  border-color: var(--primary-border);
  background: var(--primary-bg);
}
.ir-hover-bubble {
  position: absolute;
  left: 0;
  top: calc(100% + 6px);
  z-index: 60;
  min-width: 140px;
  padding: 8px 10px;
  border-radius: var(--radius-lg, var(--radius));
  border: 1px solid var(--border);
  background: var(--bg-card);
  box-shadow: 0 10px 24px rgba(15, 23, 42, 0.14);
  opacity: 0;
  visibility: hidden;
  pointer-events: none;
  transform: translateY(-4px);
  transition: opacity 0.14s ease, transform 0.14s ease, visibility 0.14s ease;
  white-space: nowrap;
}
.ir-status-bubble {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.ir-bubble-row {
  display: flex;
  align-items: center;
  gap: 6px;
}
.ir-bubble-host:hover .ir-hover-bubble,
.ir-bubble-host:focus .ir-hover-bubble,
.ir-bubble-host:focus-within .ir-hover-bubble {
  opacity: 1;
  visibility: visible;
  pointer-events: auto;
  transform: translateY(0);
}
.ir-review-pill-trigger {
  cursor: default;
  font-weight: 600;
}
.ir-review-bubble {
  min-width: 300px;
  max-width: 440px;
  white-space: normal;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.ir-bubble-desc {
  font-size: var(--fs-sm);
  line-height: 1.5;
  color: var(--text-1);
  word-break: break-word;
}
.ir-bubble-history {
  border-top: 1px dashed var(--border-2);
  padding-top: 6px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.ir-bubble-hist-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  line-height: 1.45;
}
.ir-hint-host {
  outline: none;
}
.ir-hint-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  font-size: 12px;
  color: var(--text-3);
  cursor: help;
}
.ir-hint-host:hover .ir-hint-icon,
.ir-hint-host:focus .ir-hint-icon {
  color: var(--primary);
  background: var(--primary-bg);
}
.ir-hint-bubble {
  max-width: 340px;
  white-space: normal;
  font-size: var(--fs-xs);
  line-height: 1.5;
  color: var(--text-2);
}
.ir-pi-jira-cell {
  display: flex;
  align-items: center;
  min-width: 0;
}
.ir-pi-jira-cell > input {
  width: 100%;
}

@media (max-width: 1080px) {
  .ir-stepper {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .ir-review-grid {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 720px) {
  .ir-stepper {
    grid-template-columns: 1fr;
  }
  .ir-tl-row {
    grid-template-columns: 1fr;
  }
}
</style>
