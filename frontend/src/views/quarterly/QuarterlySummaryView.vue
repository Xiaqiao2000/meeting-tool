<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, RouterLink, useRoute, useRouter } from 'vue-router'
import SummaryWorkspace from '@/views/summaries/SummaryWorkspace.vue'
import { quarterKey, quarterRange, useSummaryHistory } from '@/views/summaries/summary'
import ModelPicker from '@/components/ModelPicker.vue'
import { useModelPreferences } from '@/utils/modelPreferences'
import AiMark from '@/components/AiMark.vue'
import AiWritingStatus from '@/components/AiWritingStatus.vue'
import StructuredTextView from '@/components/StructuredTextView.vue'
import WritingNotice from '@/components/WritingNotice.vue'
import PagedWritingSources from '@/components/PagedWritingSources.vue'
import WritingOverview from '@/components/WritingOverview.vue'
import WritingViewSwitch from '@/components/WritingViewSwitch.vue'
import { formatStructuredTextForMarkdown } from '@/utils/structuredText'
import { writingOrigin, writingWarnings } from '@/utils/writingOrigin'
import AppModal from '@/components/AppModal.vue'
import ProjectBreakdownTable from '@/components/ProjectBreakdownTable.vue'
import { api, ApiError, sessionUnauthorizedEvent } from '@/api/client'
import { clearListReads } from '@/api/listReads'
import { appendProjectBreakdown } from '@/utils/projectBreakdown'
import { focusPanel } from '@/utils/focusPanel'
import type {
  QuarterlyEvidenceItem,
  QuarterlyEvidenceResponse,
  QuarterlyHistoryEntry,
  QuarterlyProjectOption,
  QuarterlyProjectRow,
  QuarterlyScope,
  QuarterlySection,
  QuarterlyStyle,
  QuarterlySummaryResponse,
  QuarterlyTopic,
  QuarterlyWritePayload,
  SummaryHistoryItem,
  WritingPeriod,
  WritingReportListItem,
  WritingScope,
  WritingAction,
  WritingCitation,
  WritingGenerateResponse,
  WritingSection,
  WritingStyle
} from '@/api/types'
import { buildProjectDetailLocation } from '@/router/navigation'
import { formatServiceError, isServiceOrNetworkError, useAppStore } from '@/stores/app'
import { copyViaExecCommand } from '@/utils/clipboard'
import { formatDateTime } from '@/utils/format'

const store = useAppStore()
const route = useRoute()
const router = useRouter()

const QUARTER_NAMES = ['', '第一季度', '第二季度', '第三季度', '第四季度']
const CN_NUMS = ['一', '二', '三', '四', '五', '六']
const EVIDENCE_PAGE_SIZE = 5
const SECTION_MAX_LEN = 10000

function getShanghaiNowYearQuarter(): { year: number; quarter: 1 | 2 | 3 | 4 } {
  try {
    const parts = new Intl.DateTimeFormat('en-CA', {
      timeZone: 'Asia/Shanghai',
      year: 'numeric',
      month: '2-digit'
    }).formatToParts(new Date())
    const y = Number(parts.find((p) => p.type === 'year')?.value)
    const m = Number(parts.find((p) => p.type === 'month')?.value)
    if (y >= 2000 && m >= 1 && m <= 12) {
      return {
        year: y,
        quarter: (Math.floor((m - 1) / 3) + 1) as 1 | 2 | 3 | 4
      }
    }
  } catch {
    // fallback to browser local clock
  }
  const d = new Date()
  return {
    year: d.getFullYear(),
    quarter: (Math.floor(d.getMonth() / 3) + 1) as 1 | 2 | 3 | 4
  }
}

const nowYq = getShanghaiNowYearQuarter()

function parseQueryScope(raw: unknown): QuarterlyScope {
  const val = Array.isArray(raw) ? raw[0] : raw
  if (val === 'project') return 'project'
  return 'personal'
}

function parseQueryYear(raw: unknown): number {
  const val = Array.isArray(raw) ? raw[0] : raw
  if (typeof val === 'string' && /^\d{4}$/.test(val)) {
    const num = Number(val)
    if (num >= 2020 && num <= nowYq.year + 1) return num
  }
  return nowYq.year
}

function parseQueryQuarter(raw: unknown, yr: number): 1 | 2 | 3 | 4 {
  const val = Array.isArray(raw) ? raw[0] : raw
  if (typeof val === 'string' && /^[1-4]$/.test(val)) {
    const q = Number(val) as 1 | 2 | 3 | 4
    if (yr === nowYq.year && q > nowYq.quarter) return nowYq.quarter
    return q
  }
  if (yr < nowYq.year) return 4
  return nowYq.quarter
}

function parsePositiveInt(raw: unknown): number | null {
  const val = Array.isArray(raw) ? raw[0] : raw
  if (typeof val !== 'string' || !/^[1-9]\d*$/.test(val.trim())) return null
  const num = Number(val.trim())
  return Number.isSafeInteger(num) && num > 0 ? num : null
}

const initialYear = parseQueryYear(route.query.year)
const scope = ref<QuarterlyScope>(parseQueryScope(route.query.scope ?? route.query.mode))
const year = ref<number>(initialYear)
const quarter = ref<1 | 2 | 3 | 4>(parseQueryQuarter(route.query.quarter, initialYear))
const selectedProjectId = ref<number | null>(parsePositiveInt(route.query.project_id))
const selectedEdition = ref<number | null>(parsePositiveInt(route.query.edition))

// Project options for scope === 'project'
const projectOptions = ref<QuarterlyProjectOption[]>([])
const loadingProjects = ref(false)
const projectsLoaded = ref(false)

// Main summary & working head metadata (tracks current non-historical status/edition)
const loadingSummary = ref(false)
const loadError = ref('')
const accessDeniedMessage = ref('')
const summary = ref<QuarterlySummaryResponse | null>(null)
const workingHead = reactive({
  key: '',
  status: 'draft' as 'draft' | 'final',
  edition: 0,
  can_write: false
})

// Evidence state
const evidenceFilter = ref<string>('all')
const evidencePage = ref<number>(1)
const expandedEvidenceId = ref<string>('')
const loadingEvidence = ref(false)
const evidenceError = ref('')
const evidence = ref<QuarterlyEvidenceResponse>({
  items: [],
  total: 0,
  page: 1,
  page_size: EVIDENCE_PAGE_SIZE
})

// UI interaction modes
// Viewing a draft as prose must not end its edit session or change its baseline.
const editing = ref(false)
const editingBody = ref(false)
const showStats = ref(false)
const editBaseVersion = ref(0)
const adoptedLayout = ref<string>('')
const draftTexts = reactive<Record<string, string>>({})
const baselineTexts = reactive<Record<string, string>>({})
const editError = ref('')
const invalidSectionKey = ref<string>('')

const composeOpen = ref(false)
const composeStyle = ref<QuarterlyStyle>('compact')
const resetKeysSelection = ref<string[]>([])

// AI Writing Preview & Per-Section Actions (scene: 'quarterly')
const AI_STYLE_OPTIONS: ReadonlyArray<{ value: WritingStyle; label: string }> = [
  { value: 'formal', label: '正式汇报' },
  { value: 'brief', label: '精简摘要' },
  { value: 'detail', label: '详实展开' },
  { value: 'review', label: '述职材料' }
]

const AI_SECTION_ACTIONS: ReadonlyArray<{
  value: Exclude<WritingAction, 'generate'>
  label: string
}> = [
  { value: 'shorten', label: '精简' },
  { value: 'expand', label: '扩写' },
  { value: 'polish', label: '润色' },
  { value: 'formal', label: '正式化' },
  { value: 'supplement', label: '补充' }
]

const modelId = ref('')
const { config: modelConfig, load: loadModels, effectiveModelId, modelLabel, isUnavailable } = useModelPreferences()
const modelReady = computed(() => Boolean(modelConfig.value) && !isUnavailable(modelId.value))
const localModel = computed(() => effectiveModelId(modelId.value) === 'local')
const { history, loadReportsList, clearHistory } = useSummaryHistory((reason) => {
  purgeSensitiveQuarterlyState(reason)
  syncRouteQuery()
})
const range = computed(() => quarterRange(year.value, quarter.value))
const activeKey = computed(() => quarterKey({
  year: year.value, quarter: quarter.value, project_id: scope.value === 'project' ? selectedProjectId.value : null
}))

const aiStyle = ref<WritingStyle>('formal')
const aiLoading = ref(false)
const aiActiveAction = ref<WritingAction | ''>('')
const aiActiveSectionKey = ref<string>('')
const aiElapsedSeconds = ref(0)
const aiError = ref('')
const aiPreviewDoc = ref<WritingGenerateResponse | null>(null)
const aiPreviewExpanded = ref(true)
const viewingAiPreview = computed(() => canUseAiWriting.value && aiPreviewExpanded.value && !!aiPreviewDoc.value)
const aiPanel = ref<HTMLElement | null>(null)
const aiLastResult = ref<WritingGenerateResponse | null>(null)
const aiSuggestions = computed(() => aiLastResult.value?.suggestions || [])
const aiCitations = computed(() => aiLastResult.value?.citations || [])
const aiWarnings = computed(() => writingWarnings(aiLastResult.value))
const sectionUndoTexts = reactive<Record<string, string>>({})
const manualTypedKeys = reactive<Record<string, boolean>>({})
const aiOverwriteModalOpen = ref(false)
const aiOverwriteTargetSectionKey = ref<string | null>(null)
const aiOverwriteProtectedLabels = ref<string[]>([])

const previewMode = ref(false)
const actionBusy = ref<'' | 'save' | 'generate' | 'finalize' | 'revise' | 'export' | 'verify'>('')

// Finalize confirmation modal
const finalizeConfirmOpen = ref(false)

// 409 conflict preservation & comparison modal
const conflictState = reactive({
  active: false,
  message: '',
  loadingLatest: false,
  compareModalOpen: false,
  latestServer: null as QuarterlySummaryResponse | null
})

// Discard draft confirmation modal
const discardModalOpen = ref(false)
const discardModalMessage = ref('')
let discardResolver: ((ok: boolean) => void) | null = null

// Manual copy fallback modal
const manualCopyOpen = ref(false)
const manualCopyContent = ref('')
const manualCopyRef = ref<HTMLTextAreaElement | null>(null)

const docPreviewRef = ref<HTMLElement | null>(null)
const sectionTextareaRefs = new Map<string, HTMLTextAreaElement>()

function setSectionTextareaRef(key: string, el: unknown) {
  if (el instanceof HTMLTextAreaElement) {
    sectionTextareaRefs.set(key, el)
  } else {
    sectionTextareaRefs.delete(key)
  }
}

let projectsAbort: AbortController | null = null
let summaryAbort: AbortController | null = null
let evidenceAbort: AbortController | null = null
let conflictAbort: AbortController | null = null
let aiAbort: AbortController | null = null
let aiElapsedTimer: number | undefined
// One lifetime per account, target and edition, even if the user switches away and back.
let viewAbort = new AbortController()
let projectsReqSeq = 0
let summaryReqSeq = 0
let evidenceReqSeq = 0
let aiReqSeq = 0
let syncingQuery = false

function isAbortError(err: unknown): boolean {
  return (
    (err instanceof DOMException && err.name === 'AbortError') ||
    (err instanceof Error && err.name === 'AbortError')
  )
}

function isAccessLoss(err: unknown): err is ApiError {
  return err instanceof ApiError && [401, 403, 404].includes(err.status)
}

function targetIdentityKey(): string {
  return `${scope.value}:${year.value}:Q${quarter.value}:${scope.value === 'project' ? selectedProjectId.value || 0 : 'me'}`
}

const yearOptions = computed<number[]>(() => {
  const minYear = Math.min(2024, nowYq.year - 3, year.value)
  const maxYear = Math.max(nowYq.year, year.value)
  const list: number[] = []
  for (let y = maxYear; y >= minYear; y--) {
    list.push(y)
  }
  return list
})

const quarterOptions = computed<Array<{ value: 1 | 2 | 3 | 4; label: string }>>(() => {
  const maxQ = year.value === nowYq.year ? Math.max(nowYq.quarter, quarter.value) : 4
  const opts: Array<{ value: 1 | 2 | 3 | 4; label: string }> = []
  for (let q = maxQ; q >= 1; q--) {
    const isOngoing = year.value === nowYq.year && q === nowYq.quarter
    opts.push({
      value: q as 1 | 2 | 3 | 4,
      label: `${QUARTER_NAMES[q]}${isOngoing ? ' · 至今' : ''}`
    })
  }
  return opts
})

const currentProjectOption = computed<QuarterlyProjectOption | null>(() => {
  if (scope.value !== 'project' || !selectedProjectId.value) return null
  return projectOptions.value.find((p) => p.id === selectedProjectId.value) ?? null
})

const sortedHistory = computed<QuarterlyHistoryEntry[]>(() => {
  const list = summary.value?.history ?? []
  return list.slice().sort((a, b) => b.edition - a.edition)
})

const latestHistoryEdition = computed<number>(() => {
  if (sortedHistory.value.length > 0) return sortedHistory.value[0].edition
  return summary.value?.edition ?? 0
})

const isViewingHistory = computed<boolean>(() => {
  return selectedEdition.value !== null && selectedEdition.value > 0
})

const canWriteCurrent = computed<boolean>(() => {
  if (!summary.value || isViewingHistory.value) return false
  return Boolean(summary.value.can_write)
})

const canUseAiWriting = computed<boolean>(() => {
  if (!summary.value || isViewingHistory.value) return false
  return Boolean(summary.value.can_write && summary.value.status === 'draft')
})

const projectRows = computed<QuarterlyProjectRow[]>(() => {
  const rows = summary.value?.project_rows
  return Array.isArray(rows) ? rows : []
})

const hasProjectRows = computed<boolean>(() => projectRows.value.length > 0)

const aiActivity = computed(() => {
  const action = AI_SECTION_ACTIONS.find((a) => a.value === aiActiveAction.value)
  return action ? `正在${action.label}所选段落` : '正在生成季度总结'
})

function showAiPanel() {
  focusPanel(aiPanel.value)
}

function handleTopAiClick() {
  if (!canUseAiWriting.value) return
  if (aiPreviewDoc.value) {
    aiPreviewExpanded.value = true
    void nextTick(showAiPanel)
    return
  }
  void nextTick(showAiPanel)
  if (!aiLoading.value && modelReady.value && !actionBusy.value) {
    void handleGenerateAiPreview()
  }
}

const isEventsProjectSummary = computed<boolean>(() => {
  if (scope.value !== 'project') return false
  if (summary.value?.group_kind === 'events') return true
  if (currentProjectOption.value?.group_kind === 'events') return true
  const storeProj = selectedProjectId.value
    ? store.state.groups.length > 0
      ? null
      : null
    : null
  void storeProj
  // Fallback heuristic from metric label if group_kind omitted
  return Boolean(summary.value?.metrics?.some((m) => m.label.includes('事件') || m.label.includes('短期')))
})

const editedSections = computed<QuarterlySection[]>(() => {
  return (summary.value?.sections ?? []).filter((s) => s.edited)
})

const editedSectionCount = computed<number>(() => editedSections.value.length)

const hasUnsavedChanges = computed<boolean>(() => {
  if (!editing.value || !summary.value) return false
  for (const sec of summary.value.sections) {
    const cur = (draftTexts[sec.key] ?? '').trim()
    const base = (baselineTexts[sec.key] ?? '').trim()
    if (cur !== base) return true
  }
  return false
})

const statusBadge = computed<{ text: string; cls: string }>(() => {
  if (!summary.value) return { text: '加载中', cls: '' }
  if (isViewingHistory.value) {
    return { text: `历史定稿 V${selectedEdition.value}`, cls: 'attention' }
  }
  if (editing.value) {
    return { text: '编辑中', cls: '' }
  }
  if (summary.value.status === 'final') {
    return { text: `已定稿 V${summary.value.edition || 1}`, cls: 'good' }
  }
  if ((summary.value.edition ?? 0) > 0 || sortedHistory.value.length > 0) {
    return { text: '修订草稿', cls: '' }
  }
  return { text: '草稿', cls: '' }
})

const quarterHeadLabel = computed<string>(() => {
  const y = summary.value?.year ?? year.value
  const q = summary.value?.quarter ?? quarter.value
  return `${y} 年${QUARTER_NAMES[q] || `第 ${q} 季度`}`
})

const periodDisplay = computed<string>(() => {
  if (!summary.value) return ''
  const endPart = summary.value.ended
    ? summary.value.end_date
    : summary.value.as_of || summary.value.end_date
  return `${summary.value.start_date} — ${endPart}`
})

const caliberRules = computed<string[]>(() => {
  if (summary.value?.rules && summary.value.rules.length > 0) {
    return summary.value.rules
  }
  const me = scope.value === 'personal'
  const ev = isEventsProjectSummary.value
  const cutoff = summary.value
    ? summary.value.ended
      ? summary.value.end_date
      : summary.value.as_of || summary.value.end_date
    : '期末'
  const rule1 = me
    ? '按完成时的跟进人归属，协作项目不重复计数；个人总结仅本人可见。'
    : '按本项目成员的实际交付汇总，区分已完成与季末未完成，不读取成员个人总结。'
  const rule2 = ev
    ? '按事件去重统计；同一事件的不同短期与长期整改待办分别计数，关联 Jira 单不重复加算。'
    : '普通待办与事件整改分开计数，关联的 Jira 工单不再重复加算。'
  const rule3 = summary.value?.ended
    ? `未完成与逾期按季末（${cutoff}）当日状态计算，不由今日状态倒推。`
    : `未完成与逾期按截至 ${cutoff} 当日状态计算；季度结束后方可确认定稿。`
  return [rule1, rule2, rule3]
})

const evidenceTotalPages = computed<number>(() => {
  const size = evidence.value.page_size || EVIDENCE_PAGE_SIZE
  return Math.max(1, Math.ceil((evidence.value.total || 0) / size))
})

const activeFilterLabel = computed<string>(() => {
  const f = evidenceFilter.value
  if (!f || f === 'all') return '全部记录'
  if (f === 'open') return summary.value?.ended ? '季末未完成事项' : '当前未完成事项'
  if (f === 'notes') return '项目经验'
  const matchedMetric = summary.value?.metrics?.find((m) => m.key === f)
  if (matchedMetric) return matchedMetric.label
  for (const sec of summary.value?.sections ?? []) {
    const matchedTopic = sec.topics?.find((t) => t.key === f)
    if (matchedTopic) return matchedTopic.name
  }
  return '筛选记录'
})

const currentQuarterlyReturnPath = computed<string>(() => {
  const sp = new URLSearchParams()
  sp.set('scope', scope.value)
  sp.set('year', String(year.value))
  sp.set('quarter', String(quarter.value))
  if (scope.value === 'project' && selectedProjectId.value) {
    sp.set('project_id', String(selectedProjectId.value))
  }
  if (selectedEdition.value) {
    sp.set('edition', String(selectedEdition.value))
  }
  return `/work-summaries/quarter?${sp.toString()}`
})

function stopAiElapsedTimer() {
  if (aiElapsedTimer !== undefined) {
    window.clearInterval(aiElapsedTimer)
    aiElapsedTimer = undefined
  }
  aiElapsedSeconds.value = 0
}

function startAiElapsedTimer() {
  stopAiElapsedTimer()
  aiElapsedTimer = window.setInterval(() => {
    aiElapsedSeconds.value += 1
  }, 1000)
}

function cancelAiRequest() {
  aiReqSeq += 1
  if (aiAbort) {
    aiAbort.abort()
    aiAbort = null
  }
  aiLoading.value = false
  aiActiveAction.value = ''
  aiActiveSectionKey.value = ''
  stopAiElapsedTimer()
}

function clearAiWritingState() {
  cancelAiRequest()
  aiError.value = ''
  aiPreviewDoc.value = null
  aiPreviewExpanded.value = true
  aiLastResult.value = null
  aiOverwriteModalOpen.value = false
  aiOverwriteTargetSectionKey.value = null
  aiOverwriteProtectedLabels.value = []
  for (const k of Object.keys(sectionUndoTexts)) delete sectionUndoTexts[k]
}

function aiContextGuardKey(): string {
  const u = store.state.user
  const uid = u ? `${u.id}:${u.role}:${u.active ? 1 : 0}` : ''
  return `${uid}|${targetIdentityKey()}|${selectedEdition.value ?? 'cur'}`
}

function cancelViewRequests() {
  viewAbort.abort()
  projectsAbort?.abort()
  summaryAbort?.abort()
  evidenceAbort?.abort()
  conflictAbort?.abort()
  cancelAiRequest()
  resolveDiscardModal(false)
}

function resetViewFlags(keepPreview = false) {
  cancelViewRequests()
  clearAiWritingState()
  viewAbort = new AbortController()
  loadingProjects.value = false
  loadingSummary.value = false
  loadingEvidence.value = false
  actionBusy.value = ''
  resumeChecking = false
  lastResumeCheckAt = 0
  summary.value = null
  evidence.value = { items: [], total: 0, page: 1, page_size: EVIDENCE_PAGE_SIZE }
  evidenceError.value = ''
  evidenceFilter.value = 'all'
  evidencePage.value = 1
  expandedEvidenceId.value = ''
  exitEditingCleanly()
  composeOpen.value = false
  resetKeysSelection.value = []
  if (!keepPreview) previewMode.value = false
  finalizeConfirmOpen.value = false
  manualCopyOpen.value = false
  manualCopyContent.value = ''
  if (typeof window !== 'undefined') {
    try {
      window.getSelection()?.removeAllRanges()
    } catch {
      // ignore selection clear errors
    }
  }
  accessDeniedMessage.value = ''
  loadError.value = ''
}

function purgeSensitiveQuarterlyState(reasonMessage: string) {
  clearHistory()
  resetViewFlags()
  workingHead.key = ''
  workingHead.status = 'draft'
  workingHead.edition = 0
  workingHead.can_write = false
  selectedEdition.value = null
  accessDeniedMessage.value = reasonMessage
}

function refreshProjectAccess() {
  if (scope.value !== 'project') return
  projectOptions.value = []
  projectsLoaded.value = false
  void loadQuarterlyProjects(true)
}

function exitEditingCleanly() {
  conflictAbort?.abort()
  conflictState.loadingLatest = false
  for (const k of Object.keys(draftTexts)) delete draftTexts[k]
  for (const k of Object.keys(baselineTexts)) delete baselineTexts[k]
  for (const k of Object.keys(sectionUndoTexts)) delete sectionUndoTexts[k]
  for (const k of Object.keys(manualTypedKeys)) delete manualTypedKeys[k]
  editing.value = false
  editingBody.value = false
  showStats.value = false
  editBaseVersion.value = 0
  adoptedLayout.value = ''
  editError.value = ''
  invalidSectionKey.value = ''
  conflictState.active = false
  conflictState.message = ''
  conflictState.compareModalOpen = false
  conflictState.latestServer = null
}

function confirmDiscardIfDirty(message: string): Promise<boolean> {
  if (!editing.value || !hasUnsavedChanges.value || !store.state.user) {
    return Promise.resolve(true)
  }
  if (discardResolver) {
    discardResolver(false)
    discardResolver = null
  }
  discardModalMessage.value = message
  discardModalOpen.value = true
  return new Promise((resolve) => {
    discardResolver = resolve
  })
}

function resolveDiscardModal(ok: boolean) {
  discardModalOpen.value = false
  const fn = discardResolver
  discardResolver = null
  if (fn) fn(ok)
}

function syncRouteQuery() {
  if (route.name !== 'quarterly') return
  const nextQuery: Record<string, string> = {
    scope: scope.value,
    year: String(year.value),
    quarter: String(quarter.value)
  }
  if (scope.value === 'project' && selectedProjectId.value) {
    nextQuery.project_id = String(selectedProjectId.value)
  }
  if (selectedEdition.value && selectedEdition.value > 0) {
    nextQuery.edition = String(selectedEdition.value)
  }
  const cur = route.query
  const same =
    firstStr(cur.scope) === nextQuery.scope &&
    firstStr(cur.year) === nextQuery.year &&
    firstStr(cur.quarter) === nextQuery.quarter &&
    firstStr(cur.project_id) === (nextQuery.project_id || '') &&
    firstStr(cur.edition) === (nextQuery.edition || '')
  if (same) return
  syncingQuery = true
  void router
    .replace({ query: nextQuery })
    .catch(() => {})
    .finally(() => {
      syncingQuery = false
    })
}

function firstStr(raw: unknown): string {
  if (typeof raw === 'string') return raw
  if (Array.isArray(raw) && typeof raw[0] === 'string') return raw[0]
  return ''
}

async function loadQuarterlyProjects(silent = false): Promise<QuarterlyProjectOption[]> {
  if (viewAbort.signal.aborted || !store.state.user || store.isPending.value) return []
  projectsAbort?.abort()
  const controller = new AbortController()
  projectsAbort = controller
  const seq = ++projectsReqSeq
  if (!silent) loadingProjects.value = true
  try {
    const list = await api.listQuarterlyProjects(controller.signal)
    if (seq !== projectsReqSeq || controller.signal.aborted) return projectOptions.value
    const valid = Array.isArray(list) ? list : []
    projectOptions.value = valid
    projectsLoaded.value = true
    if (scope.value === 'project') {
      const stillExists =
        selectedProjectId.value !== null && valid.some((p) => p.id === selectedProjectId.value)
      if (!stillExists) {
        if (selectedProjectId.value !== null) {
          purgeSensitiveQuarterlyState('原项目已不可访问，请重新选择项目。')
          selectedProjectId.value = null
        } else if (!accessDeniedMessage.value) {
          selectedProjectId.value = valid[0]?.id ?? null
        }
        selectedEdition.value = null
        syncRouteQuery()
      }
    }
    return valid
  } catch (err) {
    if (seq !== projectsReqSeq || controller.signal.aborted || isAbortError(err)) {
      return projectOptions.value
    }
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
      projectOptions.value = []
      projectsLoaded.value = true
      if (scope.value === 'project') {
        purgeSensitiveQuarterlyState(err.message || '当前账号无权读取项目季度总结')
      }
      return []
    }
    if (!silent) {
      store.notifyError(err, '加载可选项目失败')
    }
    return projectOptions.value
  } finally {
    if (seq === projectsReqSeq) loadingProjects.value = false
  }
}

async function loadEvidence(silent = false) {
  if (viewAbort.signal.aborted || !store.state.user || store.isPending.value) return
  if (scope.value === 'project' && !selectedProjectId.value) {
    evidence.value = { items: [], total: 0, page: 1, page_size: EVIDENCE_PAGE_SIZE }
    return
  }
  evidenceAbort?.abort()
  const controller = new AbortController()
  evidenceAbort = controller
  const seq = ++evidenceReqSeq
  if (!silent) {
    loadingEvidence.value = true
    evidenceError.value = ''
  }
  try {
    const res = await api.getQuarterlyEvidence(
      {
        scope: scope.value,
        year: year.value,
        quarter: quarter.value,
        project_id: scope.value === 'project' ? selectedProjectId.value : undefined,
        edition: selectedEdition.value,
        filter: evidenceFilter.value,
        page: evidencePage.value,
        page_size: EVIDENCE_PAGE_SIZE
      },
      controller.signal
    )
    if (seq !== evidenceReqSeq || controller.signal.aborted) return
    evidence.value = {
      items: Array.isArray(res?.items) ? res.items : [],
      total: Number(res?.total) || 0,
      page: Number(res?.page) || evidencePage.value,
      page_size: Number(res?.page_size) || EVIDENCE_PAGE_SIZE
    }
    evidencePage.value = evidence.value.page
  } catch (err) {
    if (seq !== evidenceReqSeq || controller.signal.aborted || isAbortError(err)) return
    if (isAccessLoss(err)) {
      purgeSensitiveQuarterlyState(
        err.message || '访问权限已收回或目标总结不可见，正文、历史与汇总依据已清空'
      )
      syncRouteQuery()
      refreshProjectAccess()
      return
    }
    evidenceError.value = formatServiceError(err, '加载汇总依据失败')
  } finally {
    if (seq === evidenceReqSeq) loadingEvidence.value = false
  }
}

async function loadSummaryAndEvidence(options?: { silent?: boolean; keepFilter?: boolean }) {
  const { signal } = viewAbort
  if (signal.aborted || !store.state.user || store.isPending.value) return
  const silent = Boolean(options?.silent)
  if (!options?.keepFilter) {
    evidenceFilter.value = 'all'
    evidencePage.value = 1
    expandedEvidenceId.value = ''
  }

  if (scope.value === 'project') {
    if (!projectsLoaded.value) {
      await loadQuarterlyProjects(silent)
      if (signal.aborted) return
    }
    if (!selectedProjectId.value) {
      summary.value = null
      evidence.value = { items: [], total: 0, page: 1, page_size: EVIDENCE_PAGE_SIZE }
      loadingSummary.value = false
      return
    }
  }

  summaryAbort?.abort()
  const controller = new AbortController()
  summaryAbort = controller
  const seq = ++summaryReqSeq
  if (!silent) {
    loadingSummary.value = true
    loadError.value = ''
    accessDeniedMessage.value = ''
  }

  try {
    const res = await api.getQuarterlySummary(
      {
        scope: scope.value,
        year: year.value,
        quarter: quarter.value,
        project_id: scope.value === 'project' ? selectedProjectId.value : undefined,
        edition: selectedEdition.value
      },
      controller.signal
    )
    if (seq !== summaryReqSeq || controller.signal.aborted) return
    accessDeniedMessage.value = ''
    loadError.value = ''
    if (!applySummaryResponse(res)) return
    void loadEvidence(silent)
  } catch (err) {
    if (seq !== summaryReqSeq || controller.signal.aborted || isAbortError(err)) return
    if (isAccessLoss(err)) {
      purgeSensitiveQuarterlyState(
        err.message || '当前无权查看或目标季度总结版本不存在，正文、历史、预览与草稿已清空'
      )
      syncRouteQuery()
      refreshProjectAccess()
      return
    }
    if (!silent) {
      summary.value = null
      loadError.value = formatServiceError(err, '加载季度总结失败，请稍后重试')
    }
  } finally {
    if (seq === summaryReqSeq) loadingSummary.value = false
  }
}

function applySummaryResponse(res: QuarterlySummaryResponse) {
  // A focus refresh started before a successful write can arrive after its new version.
  if (summary.value && res.version < summary.value.version) return false
  summary.value = res
  composeStyle.value = res.style === 'detail' ? 'detail' : 'compact'
  if (selectedEdition.value === null) {
    workingHead.key = targetIdentityKey()
    workingHead.status = res.status
    workingHead.edition = res.edition
    workingHead.can_write = res.can_write
  }
  if (selectedEdition.value !== null || !res.can_write || res.status === 'final') {
    // Historical / finalized / read-only reports strictly disallow AI overwrite state
    clearAiWritingState()
  }
  return true
}

// Structured entries for "重点贡献" / "项目成果" in compact non-edited mode (matches ops-quarterly.html)
interface DisplayTopic {
  name: string
  body: string
  filterKey?: string
  count?: number
}

function extractResultsTopics(sec: QuarterlySection): DisplayTopic[] | null {
  if (!summary.value) return null
  if (sec.key !== 'results' || sec.edited || summary.value.style === 'detail') return null
  if (Array.isArray(sec.topics) && sec.topics.length > 0) {
    return sec.topics.map((t: QuarterlyTopic) => ({
      name: t.name,
      body: t.body,
      filterKey: t.key,
      count: t.count
    }))
  }
  const raw = (sec.text || '').trim()
  if (!raw) return null
  const lines = raw
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean)
  if (lines.length === 0) return null
  // Match full-width space "名称　正文" from ops-quarterly.html or "名称：正文" when multi-line
  const parsed: DisplayTopic[] = []
  for (const line of lines) {
    const fwIdx = line.indexOf('\u3000')
    if (fwIdx > 0 && fwIdx <= 40) {
      const name = line.slice(0, fwIdx).replace(/^\d+[.．、)\s]+/, '').trim()
      const body = line.slice(fwIdx + 1).trim()
      if (name && body) {
        parsed.push({ name, body })
        continue
      }
    }
    return null
  }
  return parsed.length > 0 ? parsed : null
}

function sectionCheckFilter(secKey: string): string {
  if (secKey === 'risks' || secKey === 'plans') return 'open'
  return 'all'
}

function formatSectionTopicsText(sec: QuarterlySection): string {
  if (!Array.isArray(sec.topics) || sec.topics.length === 0) return ''
  return sec.topics
    .map((topic) => {
      const name = (topic.name || '').trim()
      const body = (topic.body || '').trim()
      if (!name) return body
      if (!body) return `【${name}】`
      return /^【[^【】]+】/.test(body) ? body : `【${name}】\n${body}`
    })
    .filter(Boolean)
    .join('\n\n')
}

function sectionStructuredSource(sec: QuarterlySection): string {
  if ((sec.text || '').trim()) return sec.text
  return formatSectionTopicsText(sec)
}

const bodySections = computed(() => (summary.value?.sections || []).map(sec => ({
  key: sec.key,
  label: sec.label,
  text: editing.value ? (draftTexts[sec.key] ?? '') : sectionStructuredSource(sec)
})))

function setBodyEditor(next: boolean) {
  showStats.value = false
  if (next && !editing.value) {
    void handleEditOrReviseClick()
    return
  }
  editingBody.value = next
}

async function openSectionEditor(secKey: string) {
  if (!canWriteCurrent.value || summary.value?.status !== 'draft') return
  showStats.value = false
  if (!editing.value) {
    await handleEditOrReviseClick()
  } else {
    editingBody.value = true
  }
  await nextTick()
  const el = sectionTextareaRefs.get(secKey)
  if (el) {
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    el.focus()
  }
}

async function handleDeleteHistoryReport(item: WritingReportListItem) {
  if (item.status !== 'draft' || Boolean(actionBusy.value) || aiLoading.value) return
  if (!window.confirm(`确定删除草稿「${item.title || '未命名工作总结'}」吗？删除后无法恢复。`)) {
    return
  }
  try {
    await api.mutateWritingReport(item.id, { version: item.version, action: 'delete' })
    await loadReportsList(true)
    store.toast('草稿已删除', 'success')
    store.emitLiveSync('writing')
  } catch (err) {
    store.notifyError(err, '删除草稿失败')
  }
}

function displaySectionText(sec: QuarterlySection): string {
  if (editing.value && Object.prototype.hasOwnProperty.call(draftTexts, sec.key)) {
    return draftTexts[sec.key]
  }
  return sec.text || ''
}

// Scope / Year / Quarter / Project / History switchers
function openRegularSummary(nextScope: WritingScope, period: WritingPeriod) {
  const keepDates = period === 'quarter' || period === 'custom'
  void router.push({
    name: 'work-summaries',
    query: {
      scope: nextScope, period,
      ...(nextScope === 'project' && selectedProjectId.value ? { project_id: String(selectedProjectId.value) } : {}),
      ...(keepDates ? { start_date: range.value.start, end_date: range.value.end } : {})
    }
  })
}

function handleSummaryScope(next: WritingScope) {
  if (next === 'team') {
    if (store.isManager.value) openRegularSummary('team', 'quarter')
  } else {
    void switchScope(next)
  }
}

function handlePeriodChange(period: WritingPeriod) {
  if (period !== 'quarter') openRegularSummary(scope.value, period)
}

async function openHistory(item: SummaryHistoryItem) {
  if (!('source' in item)) {
    await router.push({ name: 'work-summaries', query: { report_id: String(item.id) } })
    return
  }
  if (quarterKey(item) === activeKey.value && summary.value) {
    if (selectedEdition.value) await selectHistoryEdition(null)
    return
  }
  if (!await confirmDiscardIfDirty('当前有未保存的修改，切换总结将放弃修改，确定继续？')) return
  scope.value = item.scope
  year.value = item.year
  quarter.value = item.quarter as 1 | 2 | 3 | 4
  selectedProjectId.value = item.project_id
  selectedEdition.value = null
  projectsLoaded.value = false
  resetViewFlags()
  syncRouteQuery()
  await loadSummaryAndEvidence()
}

async function switchScope(nextScope: QuarterlyScope) {
  if (scope.value === nextScope) return
  const ok = await confirmDiscardIfDirty('当前有未保存的总结草稿，切换总结类型将放弃未保存内容，确定切换？')
  if (!ok) return
  scope.value = nextScope
  selectedEdition.value = null
  resetViewFlags()
  if (nextScope === 'project') {
    projectOptions.value = []
    projectsLoaded.value = false
  }
  syncRouteQuery()
  await loadSummaryAndEvidence()
}

async function handleYearChange(ev: Event) {
  const nextYear = Number((ev.target as HTMLSelectElement).value)
  if (!nextYear || nextYear === year.value) return
  const ok = await confirmDiscardIfDirty('当前有未保存的总结草稿，切换年度将放弃未保存内容，确定切换？')
  if (!ok) {
    ;(ev.target as HTMLSelectElement).value = String(year.value)
    return
  }
  year.value = nextYear
  if (nextYear === nowYq.year && quarter.value > nowYq.quarter) {
    quarter.value = nowYq.quarter
  }
  selectedEdition.value = null
  resetViewFlags()
  syncRouteQuery()
  await loadSummaryAndEvidence()
}

async function handleQuarterChange(ev: Event) {
  const nextQ = Number((ev.target as HTMLSelectElement).value) as 1 | 2 | 3 | 4
  if (![1, 2, 3, 4].includes(nextQ) || nextQ === quarter.value) return
  const ok = await confirmDiscardIfDirty('当前有未保存的总结草稿，切换季度将放弃未保存内容，确定切换？')
  if (!ok) {
    ;(ev.target as HTMLSelectElement).value = String(quarter.value)
    return
  }
  quarter.value = nextQ
  selectedEdition.value = null
  resetViewFlags()
  syncRouteQuery()
  await loadSummaryAndEvidence()
}

async function handleProjectChange(ev: Event) {
  const nextPid = Number((ev.target as HTMLSelectElement).value) || null
  if (nextPid === selectedProjectId.value) return
  const ok = await confirmDiscardIfDirty('当前有未保存的总结草稿，切换项目将放弃未保存内容，确定切换？')
  if (!ok) {
    ;(ev.target as HTMLSelectElement).value = String(selectedProjectId.value ?? '')
    return
  }
  selectedProjectId.value = nextPid
  selectedEdition.value = null
  resetViewFlags()
  syncRouteQuery()
  await loadSummaryAndEvidence()
}

async function selectHistoryEdition(editionNum: number | null) {
  // Normalize: if working head for this target is already 'final' at this exact edition, return to working view
  let normalized = editionNum
  if (
    normalized !== null &&
    workingHead.key === targetIdentityKey() &&
    workingHead.status === 'final' &&
    workingHead.edition === normalized
  ) {
    normalized = null
  }
  if (normalized === selectedEdition.value) return
  const ok = await confirmDiscardIfDirty('当前有未保存的总结草稿，切换历史定稿版本将放弃未保存内容，确定切换？')
  if (!ok) return
  selectedEdition.value = normalized
  resetViewFlags(true)
  syncRouteQuery()
  await loadSummaryAndEvidence({ keepFilter: false })
}

function handleHistorySelectChange(ev: Event) {
  const raw = (ev.target as HTMLSelectElement).value
  const ed = raw ? Number(raw) : null
  const select = ev.target as HTMLSelectElement
  void selectHistoryEdition(ed && ed > 0 ? ed : null).finally(() => {
    select.value = String(selectedEdition.value ?? '')
  })
}

// Evidence filtering, expanding & paging
function toggleEvidenceFilter(nextFilter: string) {
  const target = nextFilter === evidenceFilter.value && nextFilter !== 'all' ? 'all' : nextFilter
  evidenceFilter.value = target
  evidencePage.value = 1
  expandedEvidenceId.value = ''
  void loadEvidence(false)
}

function setEvidenceFilterDirect(nextFilter: string) {
  if (evidenceFilter.value === nextFilter && evidencePage.value === 1) return
  evidenceFilter.value = nextFilter
  evidencePage.value = 1
  expandedEvidenceId.value = ''
  void loadEvidence(false)
}

function toggleEvidenceRow(id: string | number) {
  const key = String(id)
  expandedEvidenceId.value = expandedEvidenceId.value === key ? '' : key
}

function changeEvidencePage(delta: -1 | 1) {
  const next = evidencePage.value + delta
  if (next < 1 || next > evidenceTotalPages.value) return
  evidencePage.value = next
  expandedEvidenceId.value = ''
  void loadEvidence(false)
}

function isDoneEvidence(item: QuarterlyEvidenceItem): boolean {
  if (item.kind === 'task' || item.kind === 'fix') return true
  return item.status === '已完成' || item.status === 'done'
}

function evidenceKindClass(item: QuarterlyEvidenceItem): string {
  if (item.kind === 'fix') return 'fix'
  if (item.kind === 'note') return 'note'
  if (item.kind === 'open') return 'open'
  return 'task'
}

function evidenceStatusLabel(item: QuarterlyEvidenceItem): string {
  if (item.status && !['task', 'fix', 'open', 'note', 'done', 'doing'].includes(item.status)) {
    return item.status
  }
  if (item.kind === 'note') return '已发布'
  if (isDoneEvidence(item)) return '已完成'
  if (item.late) return '已逾期'
  return '未完成'
}

function evidenceAssigneeLabel(item: QuarterlyEvidenceItem): string {
  if (item.assignee_name) return item.assignee_name
  if (item.assignee) return store.personName(item.assignee)
  return '—'
}

// Compose (auto-generate draft with optional reset_keys)
function toggleComposePanel() {
  if (!summary.value || !canWriteCurrent.value || summary.value.status === 'final' || editing.value) {
    return
  }
  composeStyle.value = summary.value.style === 'detail' ? 'detail' : 'compact'
  resetKeysSelection.value = []
  composeOpen.value = !composeOpen.value
}

function toggleResetSectionKey(secKey: string) {
  const idx = resetKeysSelection.value.indexOf(secKey)
  if (idx >= 0) {
    resetKeysSelection.value.splice(idx, 1)
  } else {
    resetKeysSelection.value.push(secKey)
  }
}

async function confirmGenerateDraft() {
  if (!summary.value || !canWriteCurrent.value || actionBusy.value) return
  const { signal } = viewAbort
  actionBusy.value = 'generate'
  try {
    const resetKeys = resetKeysSelection.value.slice()
    const hadUnresetEdited = editedSections.value.some((s) => !resetKeys.includes(s.key))
    const res = await api.mutateQuarterlySummary(
      {
        scope: scope.value,
        year: year.value,
        quarter: quarter.value,
        project_id: scope.value === 'project' ? selectedProjectId.value : undefined
      },
      {
        action: 'generate',
        version: summary.value.version,
        style: composeStyle.value,
        ...(resetKeys.length > 0 ? { reset_keys: resetKeys } : {})
      }
    )
    if (signal.aborted) return
    applySummaryResponse(res)
    resetKeysSelection.value = []
    composeOpen.value = false
    const stillEdited = (res.sections || []).some((s) => s.edited)
    store.toast(
      `已按本地记录生成季度总结，${composeStyle.value === 'detail' ? '逐项列出交付日期' : '按成果归纳'}。${
        resetKeys.length > 0
          ? `已将勾选的 ${resetKeys.length} 个段落恢复自动生成。`
          : hadUnresetEdited || stillEdited
            ? '已保留手动编辑的段落。'
            : ''
      }`,
      'success'
    )
    void loadReportsList(true)
    store.emitLiveSync('quarterly', {
      projectId: scope.value === 'project' ? selectedProjectId.value ?? undefined : undefined
    })
    void loadEvidence(true)
  } catch (err) {
    if (!signal.aborted) handleWriteError(err, '生成季度总结失败')
  } finally {
    if (!signal.aborted) actionBusy.value = ''
  }
}

// Edit & Revise flow
function enterEditingFromSummary(source: QuarterlySummaryResponse) {
  editBaseVersion.value = source.version
  for (const k of Object.keys(draftTexts)) delete draftTexts[k]
  for (const k of Object.keys(baselineTexts)) delete baselineTexts[k]
  for (const k of Object.keys(manualTypedKeys)) delete manualTypedKeys[k]
  for (const sec of source.sections) {
    draftTexts[sec.key] = sec.text || ''
    baselineTexts[sec.key] = sec.text || ''
  }
  editError.value = ''
  invalidSectionKey.value = ''
  conflictState.active = false
  conflictState.message = ''
  conflictState.latestServer = null
  composeOpen.value = false
  previewMode.value = false
  editing.value = true
  editingBody.value = true
  showStats.value = false
}

async function handleEditOrReviseClick() {
  if (!summary.value || !canWriteCurrent.value || actionBusy.value) return
  const { signal } = viewAbort
  if (summary.value.status === 'final') {
    // Call action='revise' to create a revision draft from the finalized summary, then open inline editor
    actionBusy.value = 'revise'
    try {
      const res = await api.mutateQuarterlySummary(
        {
          scope: scope.value,
          year: year.value,
          quarter: quarter.value,
          project_id: scope.value === 'project' ? selectedProjectId.value : undefined
        },
        {
          action: 'revise',
          version: summary.value.version
        }
      )
      if (signal.aborted) return
      if (!applySummaryResponse(res)) return
      enterEditingFromSummary(res)
      store.toast('已开启修订草稿，编辑保存后可再次确认定稿。', 'success')
      void loadReportsList(true)
      store.emitLiveSync('quarterly', {
        projectId: scope.value === 'project' ? selectedProjectId.value ?? undefined : undefined
      })
    } catch (err) {
      if (!signal.aborted) handleWriteError(err, '开启修订模式失败')
    } finally {
      if (!signal.aborted) actionBusy.value = ''
    }
    return
  }
  const fresh = await verifyFreshSummaryFromServer(signal)
  if (!fresh || signal.aborted) return
  if (fresh.can_write && fresh.status === 'draft') {
    enterEditingFromSummary(fresh)
  } else {
    store.toast('总结状态或写权限已变更，请核对最新内容。', 'info')
  }
}

async function handleCancelEdit() {
  const ok = await confirmDiscardIfDirty('确定放弃当前未保存的段落修改并退出编辑模式吗？')
  if (!ok) return
  const shouldReload = conflictState.active
  exitEditingCleanly()
  if (shouldReload) {
    await loadSummaryAndEvidence({ keepFilter: true })
  }
}

function clearSectionError(secKey: string) {
  if (invalidSectionKey.value === secKey) {
    invalidSectionKey.value = ''
    editError.value = ''
  }
}

function onSectionManualInput(secKey: string) {
  manualTypedKeys[secKey] = true
  clearSectionError(secKey)
}

async function handleSaveDraft() {
  if (!summary.value || !canWriteCurrent.value || !editing.value || actionBusy.value) return
  const { signal } = viewAbort
  editError.value = ''
  invalidSectionKey.value = ''

  const changes: Record<string, string> = {}
  for (const sec of summary.value.sections) {
    const nextVal = (draftTexts[sec.key] ?? '').trim()
    const baseVal = (baselineTexts[sec.key] ?? '').trim()
    const isModified = nextVal !== baseVal
    // Only validate blankness and length on sections actually edited by the user,
    // so long auto-generated sections never block saving edits in other sections!
    if (isModified) {
      if (!nextVal) {
        editingBody.value = true
        invalidSectionKey.value = sec.key
        editError.value = `请补充「${sec.label}」内容后再保存草稿。`
        store.toast(editError.value, 'error')
        await nextTick()
        sectionTextareaRefs.get(sec.key)?.focus()
        return
      }
      if (nextVal.length > SECTION_MAX_LEN) {
        editingBody.value = true
        invalidSectionKey.value = sec.key
        editError.value = `「${sec.label}」修改后超出字数上限（最多 ${SECTION_MAX_LEN} 字，当前 ${nextVal.length} 字）。`
        store.toast(editError.value, 'error')
        await nextTick()
        sectionTextareaRefs.get(sec.key)?.focus()
        return
      }
      changes[sec.key] = nextVal
    }
  }

  if (Object.keys(changes).length === 0) {
    exitEditingCleanly()
    store.toast('段落内容未变更，已退出编辑。', 'success')
    return
  }

  actionBusy.value = 'save'
  try {
    const savePayload = {
      action: 'save' as const,
      version: editBaseVersion.value,
      changes,
      ...(adoptedLayout.value ? { layout: adoptedLayout.value } : {})
    } as QuarterlyWritePayload
    const res = await api.mutateQuarterlySummary(
      {
        scope: scope.value,
        year: year.value,
        quarter: quarter.value,
        project_id: scope.value === 'project' ? selectedProjectId.value : undefined
      },
      savePayload
    )
    if (signal.aborted) return
    applySummaryResponse(res)
    exitEditingCleanly()
    store.toast('草稿已保存，手动修改的段落在重新生成时将自动保留。', 'success')
    void loadReportsList(true)
    store.emitLiveSync('quarterly', {
      projectId: scope.value === 'project' ? selectedProjectId.value ?? undefined : undefined
    })
  } catch (err) {
    if (signal.aborted) return
    if (err instanceof ApiError && err.status === 409) {
      // Strictly preserve local edits on 409!
      conflictState.active = true
      conflictState.message =
        err.message || '该总结已被其他窗口或成员更新，您的本地编辑已完整保留，请先核对服务端最新版。'
      store.toast('检测到并发版本冲突（409），您的手改草稿已保留，请核对最新版后处理。', 'info')
      void fetchLatestForConflict()
      return
    }
    handleWriteError(err, '保存季度总结草稿失败')
  } finally {
    if (!signal.aborted) actionBusy.value = ''
  }
}

// 409 Conflict inspection, rebase-save, and rollback (also enforces permission loss clearing!)
async function fetchLatestForConflict() {
  if (!editing.value || !conflictState.active) return
  conflictAbort?.abort()
  conflictAbort = new AbortController()
  const { signal } = conflictAbort
  conflictState.latestServer = null
  conflictState.loadingLatest = true
  try {
    const latest = await api.getQuarterlySummary({
      scope: scope.value,
      year: year.value,
      quarter: quarter.value,
      project_id: scope.value === 'project' ? selectedProjectId.value : undefined
    }, signal)
    if (signal.aborted) return
    if (!latest.can_write) {
      resetViewFlags()
      applySummaryResponse(latest)
      void loadEvidence(true)
      store.toast('当前项目的写权限已收回，冲突编辑草稿已清理并切换为只读最新内容。', 'info')
      return
    }
    conflictState.latestServer = latest
    return latest
  } catch (err) {
    if (signal.aborted) return
    if (isAccessLoss(err)) {
      purgeSensitiveQuarterlyState(
        err.message || '访问权限已收回或目标不存在，正文、历史、预览与冲突文本已清空'
      )
      syncRouteQuery()
      refreshProjectAccess()
    } else {
      store.notifyError(err, '读取最新版失败，已保留本地草稿，请重试。')
    }
  } finally {
    if (!signal.aborted) conflictState.loadingLatest = false
  }
}

async function openConflictCompareModal() {
  conflictState.compareModalOpen = true
  await fetchLatestForConflict()
}

async function adoptLatestBaselineKeepDraft() {
  const { signal } = viewAbort
  const latest = await fetchLatestForConflict()
  if (!latest || signal.aborted || !conflictState.active) return
  // If server was finalized in the meantime, we need user to roll back or revise from final
  if (latest.status === 'final') {
    conflictState.compareModalOpen = false
    conflictState.message = `服务端已定稿为 V${latest.edition}。请先复制保留需要的段落，或点击「回滚至服务端最新版」后再点「修订」。`
    return
  }
  // Only local edits survive a rebase. Unchanged paragraphs follow the other editor.
  applySummaryResponse(latest)
  editBaseVersion.value = latest.version
  for (const sec of latest.sections) {
    if ((draftTexts[sec.key] ?? '').trim() === (baselineTexts[sec.key] ?? '').trim()) {
      draftTexts[sec.key] = sec.text || ''
    }
    baselineTexts[sec.key] = sec.text || ''
  }
  conflictState.active = false
  conflictState.message = ''
  conflictState.compareModalOpen = false
  conflictState.latestServer = null
  store.toast('已同步服务端最新基准版本，您的本地手改草稿已保留，核对后可点击「保存草稿」。', 'success')
}

async function rollbackToLatestServer() {
  const { signal } = viewAbort
  const latest = await fetchLatestForConflict()
  if (!latest || signal.aborted || !conflictState.active) return
  exitEditingCleanly()
  applySummaryResponse(latest)
  void loadEvidence(true)
  store.toast('已放弃本地冲突草稿并回滚至服务端最新版本。', 'success')
}

// Finalize flow
function requestFinalize() {
  if (!summary.value || !canWriteCurrent.value || !summary.value.ended || summary.value.status === 'final') {
    return
  }
  finalizeConfirmOpen.value = true
}

async function confirmFinalize() {
  if (!summary.value || !canWriteCurrent.value || !summary.value.ended || actionBusy.value) return
  const { signal } = viewAbort
  actionBusy.value = 'finalize'
  try {
    const res = await api.mutateQuarterlySummary(
      {
        scope: scope.value,
        year: year.value,
        quarter: quarter.value,
        project_id: scope.value === 'project' ? selectedProjectId.value : undefined
      },
      {
        action: 'finalize',
        version: summary.value.version
      }
    )
    if (signal.aborted) return
    finalizeConfirmOpen.value = false
    applySummaryResponse(res)
    composeOpen.value = false
    store.toast(`已确认定稿 V${res.edition}。后续如需调整，可点击「修订」。`, 'success')
    void loadReportsList(true)
    store.emitLiveSync('quarterly', {
      projectId: scope.value === 'project' ? selectedProjectId.value ?? undefined : undefined
    })
  } catch (err) {
    if (signal.aborted) return
    finalizeConfirmOpen.value = false
    handleWriteError(err, '确认定稿失败')
  } finally {
    if (!signal.aborted) actionBusy.value = ''
  }
}

function handleWriteError(err: unknown, fallback: string) {
  if (isAccessLoss(err)) {
    purgeSensitiveQuarterlyState(
      err.message || '操作权限已收回或记录不存在，正文、历史、预览与草稿已清空'
    )
    syncRouteQuery()
    store.toast(err.message || '权限已变更，请重新核对访问范围', 'error')
    refreshProjectAccess()
    return
  }
  if (err instanceof ApiError && err.status === 409) {
    store.toast(err.message || '总结版本已更新，已为您刷新最新状态，请核对后重试。', 'info')
    void loadSummaryAndEvidence({ silent: true, keepFilter: true })
    return
  }
  if (isServiceOrNetworkError(err)) {
    const msg = formatServiceError(err, fallback)
    store.toast(msg, 'error')
    return
  }
  store.notifyError(err, fallback)
}

// Live server re-authentication & fresh payload verification for preview, copy, select & Markdown export
async function verifyFreshSummaryFromServer(signal: AbortSignal): Promise<QuarterlySummaryResponse | null> {
  if (signal.aborted) return null
  if (scope.value === 'project' && !selectedProjectId.value) return null
  actionBusy.value = 'verify'
  try {
    const projectId = scope.value === 'project' ? selectedProjectId.value : null
    const [access, fresh] = await Promise.all([
      api.checkQuarterlyAccess(projectId, signal),
      api.getQuarterlySummary(
        {
          scope: scope.value,
          year: year.value,
          quarter: quarter.value,
          project_id: scope.value === 'project' ? selectedProjectId.value : undefined,
          edition: selectedEdition.value
        },
        signal
      )
    ])
    if (signal.aborted) return null
    if (access.viewer !== store.state.user?.id) {
      purgeSensitiveQuarterlyState('登录账号已变更，原内容已清空。')
      projectOptions.value = []
      window.location.reload()
      return null
    }
    if (!applySummaryResponse(fresh)) {
      store.toast('总结已更新，请核对当前版本后重试。', 'info')
      return null
    }
    return fresh
  } catch (err) {
    if (signal.aborted) return null
    if (isAccessLoss(err)) {
      purgeSensitiveQuarterlyState(
        err.message || '访问权限已收回或版本不可见，正文、历史、预览与导出数据已清空'
      )
      syncRouteQuery()
      store.toast(err.message || '无权访问或导出该季度总结', 'error')
      refreshProjectAccess()
      return null
    }
    store.notifyError(err, '实时校验访问权限失败，已取消操作。')
    return null
  } finally {
    if (!signal.aborted && actionBusy.value === 'verify') {
      actionBusy.value = ''
    }
  }
}

// ==================== Direct AI Writing Preview & Per-Section Actions ====================
function isSectionProtectedForAi(sec: QuarterlySection): boolean {
  if (sec.edited) return true
  if (editing.value && manualTypedKeys[sec.key]) {
    const cur = (draftTexts[sec.key] ?? '').trim()
    const base = (baselineTexts[sec.key] ?? '').trim()
    if (cur !== base) return true
  }
  return false
}

const protectedSectionsForAi = computed<QuarterlySection[]>(() => {
  if (!summary.value) return []
  return summary.value.sections.filter((s) => isSectionProtectedForAi(s))
})

async function handleGenerateAiPreview() {
  if (!modelReady.value || !canUseAiWriting.value || !summary.value || actionBusy.value) return
  cancelAiRequest()
  const seq = ++aiReqSeq
  const guardKey = aiContextGuardKey()
  const ctrl = new AbortController()
  aiAbort = ctrl
  aiLoading.value = true
  aiActiveAction.value = 'generate'
  aiActiveSectionKey.value = ''
  aiError.value = ''
  startAiElapsedTimer()

  try {
    const res = await api.generateWritingPreview(
      {
        scene: 'quarterly',
        layout: 'projects',
        model_id: effectiveModelId(modelId.value),
        scope: scope.value,
        project_id: scope.value === 'project' ? selectedProjectId.value : undefined,
        start_date: summary.value.start_date,
        end_date: summary.value.end_date,
        period: 'quarter',
        style: aiStyle.value,
        action: 'generate'
      },
      ctrl.signal
    )
    if (
      ctrl.signal.aborted ||
      seq !== aiReqSeq ||
      aiContextGuardKey() !== guardKey ||
      !canUseAiWriting.value
    ) {
      return
    }
    aiPreviewDoc.value = res
    aiPreviewExpanded.value = true
    showStats.value = false
    aiLastResult.value = res
    void nextTick(showAiPanel)
  } catch (err) {
    if (ctrl.signal.aborted || seq !== aiReqSeq || isAbortError(err)) return
    if (err instanceof ApiError && err.status === 409) void loadModels(true)
    if (isAccessLoss(err)) {
      clearAiWritingState()
      purgeSensitiveQuarterlyState(
        err.message || '访问权限已变更或上下文不可见，已清空总结与 AI 写作内容'
      )
      syncRouteQuery()
      refreshProjectAccess()
      return
    }
    aiError.value = formatServiceError(err, 'AI 生成季度总结失败，请稍后重试')
  } finally {
    if (seq === aiReqSeq) {
      aiLoading.value = false
      aiActiveAction.value = ''
      aiActiveSectionKey.value = ''
      stopAiElapsedTimer()
      aiAbort = null
    }
  }
}

async function handleSectionAiAction(
  sec: QuarterlySection,
  action: Exclude<WritingAction, 'generate'>
) {
  if (!modelReady.value || !canUseAiWriting.value || !summary.value || actionBusy.value) return
  cancelAiRequest()
  const seq = ++aiReqSeq
  const guardKey = aiContextGuardKey()
  const ctrl = new AbortController()
  aiAbort = ctrl
  aiLoading.value = true
  aiActiveAction.value = action
  aiActiveSectionKey.value = sec.key
  aiError.value = ''
  startAiElapsedTimer()

  const currentText = editing.value ? (draftTexts[sec.key] ?? '') : (sec.text ?? '')
  const trimmedText = currentText.trim()

  try {
    const res = await api.generateWritingPreview(
      {
        scene: 'quarterly',
        layout: 'projects',
        model_id: effectiveModelId(modelId.value),
        scope: scope.value,
        project_id: scope.value === 'project' ? selectedProjectId.value : undefined,
        start_date: summary.value.start_date,
        end_date: summary.value.end_date,
        period: 'quarter',
        style: aiStyle.value,
        section: sec.key,
        action,
        ...(trimmedText ? { text: currentText } : {})
      },
      ctrl.signal
    )
    if (
      ctrl.signal.aborted ||
      seq !== aiReqSeq ||
      aiContextGuardKey() !== guardKey ||
      !canUseAiWriting.value ||
      !summary.value
    ) {
      return
    }
    const latestText = editing.value ? (draftTexts[sec.key] ?? '') : (sec.text ?? '')
    if (res.mode !== 'local' && currentText !== latestText) {
      store.toast('生成期间本段已手动修改，保留刚才编辑的内容。', 'info')
      return
    }
    aiLastResult.value = res
    if (res.mode === 'local') {
      store.toast(`「${sec.label}」未采用 AI 改写，已保留原文。`, 'info')
      return
    }

    const incoming =
      (res.sections || []).find((s) => s.key === sec.key) ||
      (res.sections?.length === 1 ? res.sections[0] : null)
    const nextText = (incoming?.text ?? '').trim()
    if (!nextText || nextText === '暂无可核实记录。' || nextText === '暂无可核实记录') {
      store.toast(`「${sec.label}」暂无可核实记录或新文本，已保留原内容。`, 'info')
      return
    }
    if (nextText.length > SECTION_MAX_LEN) {
      aiError.value = '改写结果超过一万字，已保留原文。'
      return
    }
    if (!editing.value) {
      enterEditingFromSummary(summary.value)
    }
    if (res.layout === 'projects') adoptedLayout.value = 'projects'
    sectionUndoTexts[sec.key] = draftTexts[sec.key] ?? ''
    draftTexts[sec.key] = nextText
    aiPreviewExpanded.value = false
    void nextTick(() => focusPanel(sectionTextareaRefs.get(sec.key) ?? null))
    clearSectionError(sec.key)
    const actLabel = AI_SECTION_ACTIONS.find((a) => a.value === action)?.label || '处理'
    const modeLabel = writingOrigin(res).label
    store.toast(
      `已对「${sec.label}」完成${actLabel}（${modeLabel}），请核对后点击「保存草稿」。`,
      'success'
    )
  } catch (err) {
    if (ctrl.signal.aborted || seq !== aiReqSeq || isAbortError(err)) return
    if (err instanceof ApiError && err.status === 409) void loadModels(true)
    if (isAccessLoss(err)) {
      clearAiWritingState()
      purgeSensitiveQuarterlyState(
        err.message || '访问权限已变更或上下文不可见，已清空总结与 AI 写作内容'
      )
      syncRouteQuery()
      refreshProjectAccess()
      return
    }
    aiError.value = formatServiceError(err, `「${sec.label}」段落处理失败，请稍后重试`)
  } finally {
    if (seq === aiReqSeq) {
      aiLoading.value = false
      aiActiveAction.value = ''
      aiActiveSectionKey.value = ''
      stopAiElapsedTimer()
      aiAbort = null
    }
  }
}

function undoSectionAiChange(secKey: string) {
  if (!editing.value || !Object.prototype.hasOwnProperty.call(sectionUndoTexts, secKey)) return
  draftTexts[secKey] = sectionUndoTexts[secKey]
  delete sectionUndoTexts[secKey]
  clearSectionError(secKey)
  store.toast('已撤回该段落刚才应用的生成文本。', 'success')
}

function finishAdoption(applied: string[]) {
  const preview = aiPreviewDoc.value
  if (!preview || !applied.length) return
  // Keep skipped sections available without leaving an expanded preview above the editor.
  const remaining = preview.sections.filter(s => !applied.includes(s.key) &&
    !['', '暂无可核实记录。', '暂无可核实记录'].includes(s.text.trim()))
  aiPreviewDoc.value = remaining.length ? { ...preview, sections: remaining } : null
  aiPreviewExpanded.value = false
  editingBody.value = true
  if (aiLastResult.value === preview) aiLastResult.value = aiPreviewDoc.value
  void nextTick(() => focusPanel(sectionTextareaRefs.get(applied[0]) ?? null))
}

function adoptAiPreview(forceOverwriteEdited = false) {
  if (!canUseAiWriting.value || !summary.value || !aiPreviewDoc.value) return
  const protectedMap = new Map<string, string>()
  for (const s of summary.value.sections) {
    if (isSectionProtectedForAi(s)) {
      protectedMap.set(s.key, s.label)
    }
  }

  if (aiPreviewDoc.value.sections.some(section => section.text.trim().length > SECTION_MAX_LEN &&
    (forceOverwriteEdited || !protectedMap.has(section.key)))) {
    store.toast('预览中有段落超过一万字，请先精简。原内容已保留。', 'info')
    return
  }
  if (!editing.value) {
    enterEditingFromSummary(summary.value)
  }
  if (aiPreviewDoc.value.layout === 'projects') adoptedLayout.value = 'projects'

  const applied: string[] = []
  const skippedLabels: string[] = []
  for (const sec of summary.value.sections) {
    const incoming = (aiPreviewDoc.value.sections || []).find((s) => s.key === sec.key)
    const incomingText = (incoming?.text ?? '').trim()
    if (!incomingText) continue
    if (
      (incomingText === '暂无可核实记录。' || incomingText === '暂无可核实记录') &&
      (draftTexts[sec.key] ?? '').trim()
    ) {
      continue
    }
    if (protectedMap.has(sec.key) && !forceOverwriteEdited) {
      skippedLabels.push(sec.label)
      continue
    }
    sectionUndoTexts[sec.key] = draftTexts[sec.key] ?? ''
    draftTexts[sec.key] = incomingText
    clearSectionError(sec.key)
    applied.push(sec.key)
  }

  const appliedCount = applied.length
  if (appliedCount === 0 && skippedLabels.length > 0 && !forceOverwriteEdited) {
    aiOverwriteTargetSectionKey.value = null
    aiOverwriteProtectedLabels.value = skippedLabels
    aiOverwriteModalOpen.value = true
    return
  }

  const modeLabel = writingOrigin(aiPreviewDoc.value).label
  finishAdoption(applied)
  if (skippedLabels.length > 0) {
    store.toast(
      `已采用 ${appliedCount} 个未手改段落至编辑区（${modeLabel}），已自动跳过手改段落：${skippedLabels.join('、')}。核对后请点击「保存草稿」。`,
      'success'
    )
  } else if (appliedCount > 0) {
    store.toast(
      `已采用全部 ${appliedCount} 个段落至编辑区（${modeLabel}），请核对后点击「保存草稿」。`,
      'success'
    )
  }
}

function requestOverwriteAllAiPreview() {
  if (!canUseAiWriting.value || !summary.value || !aiPreviewDoc.value) return
  const labels = protectedSectionsForAi.value.map((s) => s.label)
  if (labels.length === 0) {
    adoptAiPreview(true)
    return
  }
  aiOverwriteTargetSectionKey.value = null
  aiOverwriteProtectedLabels.value = labels
  aiOverwriteModalOpen.value = true
}

function adoptSingleAiPreviewSection(previewSec: WritingSection, forceOverwrite = false) {
  if (!canUseAiWriting.value || !summary.value) return
  const targetSec = summary.value.sections.find((s) => s.key === previewSec.key)
  if (!targetSec) return
  const incomingText = (previewSec.text ?? '').trim()
  if (!incomingText) return
  if (incomingText.length > SECTION_MAX_LEN) {
    store.toast('本段超过一万字，请先精简。原内容已保留。', 'info')
    return
  }
  const existingText = editing.value ? (draftTexts[targetSec.key] ?? '').trim() : (targetSec.text ?? '').trim()
  if (
    (incomingText === '暂无可核实记录。' || incomingText === '暂无可核实记录') &&
    existingText
  ) {
    store.toast(`「${targetSec.label}」预览为暂无可核实记录，未覆盖已有内容。`, 'info')
    return
  }
  if (isSectionProtectedForAi(targetSec) && !forceOverwrite) {
    aiOverwriteTargetSectionKey.value = targetSec.key
    aiOverwriteProtectedLabels.value = [targetSec.label]
    aiOverwriteModalOpen.value = true
    return
  }
  if (!editing.value) {
    enterEditingFromSummary(summary.value)
  }
  if (aiPreviewDoc.value?.layout === 'projects') adoptedLayout.value = 'projects'
  sectionUndoTexts[targetSec.key] = draftTexts[targetSec.key] ?? ''
  draftTexts[targetSec.key] = incomingText
  clearSectionError(targetSec.key)
  finishAdoption([targetSec.key])
  store.toast(`已将「${targetSec.label}」预览填入编辑区，请核对后点击「保存草稿」。`, 'success')
}

function confirmAiOverwriteModal() {
  const singleKey = aiOverwriteTargetSectionKey.value
  aiOverwriteModalOpen.value = false
  aiOverwriteTargetSectionKey.value = null
  aiOverwriteProtectedLabels.value = []
  if (!canUseAiWriting.value || !aiPreviewDoc.value) return
  if (singleKey) {
    const found = (aiPreviewDoc.value.sections || []).find((s) => s.key === singleKey)
    if (found) adoptSingleAiPreviewSection(found, true)
  } else {
    adoptAiPreview(true)
  }
}

function openAiCitation(cit: WritingCitation) {
  if (!cit.route || !cit.route.startsWith('/') || cit.route.startsWith('//')) return
  void router.push(cit.route)
}

// Export preview, select body, copy, Markdown & Word (.docx) actual export (all live-verified!)
async function openExportPreview() {
  if (!summary.value || editing.value || actionBusy.value) return
  composeOpen.value = false
  const { signal } = viewAbort
  const fresh = await verifyFreshSummaryFromServer(signal)
  if (!fresh || signal.aborted) return
  previewMode.value = true
}

function closeExportPreview() {
  previewMode.value = false
}

async function selectPreviewBody() {
  if (!summary.value || editing.value || actionBusy.value) return
  const { signal } = viewAbort
  const fresh = await verifyFreshSummaryFromServer(signal)
  if (!fresh || signal.aborted) return
  await nextTick()
  if (signal.aborted) return
  const el = docPreviewRef.value
  if (!el || typeof window === 'undefined') return
  const range = document.createRange()
  range.selectNodeContents(el)
  const sel = window.getSelection()
  if (sel) {
    sel.removeAllRanges()
    sel.addRange(range)
    store.toast('已选中最新正文，可按 Ctrl+C 或 ⌘C 复制。', 'success')
  }
}

function buildPlainMarkdownText(source?: QuarterlySummaryResponse | null): string {
  const s = source ?? summary.value
  if (!s) return ''
  const verTag = isViewingHistory.value
    ? `历史定稿 V${selectedEdition.value}`
    : s.status === 'final'
      ? `定稿 V${s.edition}`
      : s.edition > 0
        ? '修订草稿'
        : '草稿'
  const endPart = s.ended ? s.end_date : s.as_of || s.end_date
  const head = `${s.year} 年${QUARTER_NAMES[s.quarter] || `第 ${s.quarter} 季度`}`
  const lines: string[] = [
    `# ${head} ${s.title}`,
    `> 统计区间：${s.start_date} — ${endPart}${s.ended ? '' : '（截至当前）'} · 状态：${verTag}`
  ]
  const isProjectsLayout = (s as QuarterlySummaryResponse & { layout?: string }).layout === 'projects'
  if (!isProjectsLayout) appendProjectBreakdown(lines, s.project_rows)
  s.sections.forEach((sec, idx) => {
    const prefix = CN_NUMS[idx] ? `${CN_NUMS[idx]}、` : `${idx + 1}、`
    lines.push(`## ${prefix}${sec.label}\n\n${formatStructuredTextForMarkdown(sectionStructuredSource(sec))}`)
  })
  if (isProjectsLayout) appendProjectBreakdown(lines, s.project_rows)
  for (const warning of s.warnings ?? []) lines.push(`> 统计说明：${warning}`)
  return lines.join('\n\n') + '\n'
}

async function handleCopySummaryText() {
  if (!summary.value || editing.value || actionBusy.value) return
  const { signal } = viewAbort
  const fresh = await verifyFreshSummaryFromServer(signal)
  if (!fresh || signal.aborted) return
  let text = buildPlainMarkdownText(fresh)
  // A browser permission prompt can outlive this view. Authorize the fallback separately.
  if (typeof navigator.clipboard?.writeText === 'function') {
    actionBusy.value = 'verify'
    try {
      await navigator.clipboard.writeText(text)
      if (!signal.aborted) store.toast('已复制最新总结正文', 'success')
      return
    } catch {
      if (signal.aborted) return
      const latest = await verifyFreshSummaryFromServer(signal)
      if (!latest || signal.aborted) return
      text = buildPlainMarkdownText(latest)
    } finally {
      if (!signal.aborted) actionBusy.value = ''
    }
  }
  if (copyViaExecCommand(text)) {
    store.toast('已复制最新总结正文', 'success')
    return
  }
  if (signal.aborted) return
  manualCopyContent.value = text
  manualCopyOpen.value = true
  await nextTick()
  if (signal.aborted) return
  manualCopyRef.value?.focus()
  manualCopyRef.value?.select()
}

function sanitizeFileName(raw: string): string {
  return raw.replace(/[\\/:*?"<>|]/g, '-').replace(/\s+/g, ' ').trim()
}

function exportBaseFilename(source?: QuarterlySummaryResponse | null): string {
  const s = source ?? summary.value
  const y = s?.year ?? year.value
  const q = s?.quarter ?? quarter.value
  const baseTitle = sanitizeFileName(
    s?.title || (scope.value === 'personal' ? '个人季度总结' : '项目季度总结')
  )
  const ed = isViewingHistory.value
    ? `-V${selectedEdition.value}`
    : s?.status === 'final' && s.edition > 0
      ? `-V${s.edition}`
      : '-草稿'
  return `${y}Q${q}-${baseTitle}${ed}`
}

async function handleExportMarkdown() {
  if (!summary.value || editing.value || actionBusy.value) return
  const { signal } = viewAbort
  const fresh = await verifyFreshSummaryFromServer(signal)
  if (!fresh || signal.aborted) return
  const md = buildPlainMarkdownText(fresh)
  const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' })
  const blobUrl = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = blobUrl
  a.download = `${exportBaseFilename(fresh)}.md`
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(blobUrl)
  store.toast('已导出 Markdown (.md)', 'success')
}

async function handleExportDocx() {
  if (!summary.value || editing.value || actionBusy.value) return
  if (scope.value === 'project' && !selectedProjectId.value) return
  const { signal } = viewAbort
  actionBusy.value = 'export'
  try {
    const editionParam = isViewingHistory.value
      ? selectedEdition.value
      : undefined
    const url = api.quarterlyExportUrl({
      scope: scope.value,
      year: year.value,
      quarter: quarter.value,
      project_id: scope.value === 'project' ? selectedProjectId.value : undefined,
      edition: editionParam
    })
    const res = await fetch(url, { credentials: 'same-origin', cache: 'no-store', signal })
    if (signal.aborted) return
    if (!res.ok) {
      if (res.status === 401 || res.status === 403) {
        clearListReads()
      }
      if (res.status === 401) {
        purgeSensitiveQuarterlyState('登录状态已失效，已取消下载。')
        window.dispatchEvent(new Event(sessionUnauthorizedEvent))
        return
      }
      let errMsg = `导出 Word 失败 (${res.status})`
      let parsed: unknown = null
      try {
        parsed = await res.json()
        if (
          parsed &&
          typeof parsed === 'object' &&
          'error' in parsed &&
          typeof (parsed as { error?: unknown }).error === 'string' &&
          (parsed as { error: string }).error
        ) {
          errMsg = (parsed as { error: string }).error
        }
      } catch {
        // non-JSON response body
      }
      if (signal.aborted) return
      if (res.status === 403 || res.status === 404) {
        purgeSensitiveQuarterlyState(
          errMsg || '下载权限已收回或版本不可见，总结正文、历史与导出预览已清空'
        )
        syncRouteQuery()
        store.toast(errMsg || '无权导出该季度总结', 'error')
        refreshProjectAccess()
        return
      }
      store.notifyError(new ApiError(errMsg, res.status, parsed))
      return
    }
    const blob = await res.blob()
    if (signal.aborted) return
    const blobUrl = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = blobUrl
    a.download = `${exportBaseFilename()}.docx`
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(blobUrl)
    store.toast('已导出 Word (.docx)', 'success')
  } catch (err) {
    if (!signal.aborted) store.notifyError(err, '导出季度总结 Word 失败')
  } finally {
    if (!signal.aborted) actionBusy.value = ''
  }
}

// Route query external changes (e.g. browser back/forward or assistant citation jump)
watch(
  () => route.query,
  async (q) => {
    if (syncingQuery || route.name !== 'quarterly') return
    const nextScope = parseQueryScope(q.scope ?? q.mode)
    const nextYear = parseQueryYear(q.year)
    const nextQuarter = parseQueryQuarter(q.quarter, nextYear)
    const nextPid = parsePositiveInt(q.project_id)
    const nextEd = parsePositiveInt(q.edition)

    const changed =
      nextScope !== scope.value ||
      nextYear !== year.value ||
      nextQuarter !== quarter.value ||
      (nextScope === 'project' && nextPid !== null && nextPid !== selectedProjectId.value) ||
      nextEd !== selectedEdition.value
    if (!changed) return
    if (editing.value && hasUnsavedChanges.value) {
      // Restore URL to active editing target to protect draft
      syncRouteQuery()
      return
    }
    scope.value = nextScope
    year.value = nextYear
    quarter.value = nextQuarter
    if (nextScope === 'project' && nextPid !== null) {
      selectedProjectId.value = nextPid
    }
    selectedEdition.value = nextEd
    resetViewFlags()
    await loadSummaryAndEvidence()
  }
)

function handleBeforeUnload(e: BeforeUnloadEvent) {
  if (editing.value && hasUnsavedChanges.value && store.state.user) {
    e.preventDefault()
    e.returnValue = ''
  }
}

onBeforeRouteLeave(async () => {
  if (!editing.value || !hasUnsavedChanges.value || !store.state.user) return true
  return confirmDiscardIfDirty('当前有未保存的季度总结草稿，离开页面将丢失未保存修改，确定离开？')
})

// Account switch & session loss watcher: immediately purge all cached state!
watch(
  () => [store.state.user?.id || '', store.state.user?.role || '', Boolean(store.state.user?.active)] as const,
  ([nextId, nextRole, nextActive], [prevId, prevRole, prevActive]) => {
    if (nextId !== prevId || nextRole !== prevRole || nextActive !== prevActive) {
      modelId.value = ''
      projectOptions.value = []
      projectsLoaded.value = false
      if (nextId !== prevId || nextRole === 'pending' || !nextActive) selectedProjectId.value = null
      purgeSensitiveQuarterlyState(nextId && nextId !== prevId ? '账号身份已切换，原内容已清空并重新加载。' : '')
      if (nextId && nextRole !== 'pending' && nextActive) {
        accessDeniedMessage.value = ''
        syncRouteQuery()
        void loadReportsList()
        void loadSummaryAndEvidence()
      }
    }
  },
  { flush: 'sync' }
)

let lastResumeCheckAt = 0
let resumeChecking = false

async function reverifyOnResume(forceImmediate = false) {
  const { signal } = viewAbort
  if (signal.aborted || resumeChecking) return
  const now = Date.now()
  if (!forceImmediate && now - lastResumeCheckAt < 800) return
  lastResumeCheckAt = now
  void loadReportsList(true)

  if (!store.state.user || store.isPending.value) {
    purgeSensitiveQuarterlyState('')
    return
  }
  if (scope.value === 'project' && !selectedProjectId.value && projectsLoaded.value) {
    return
  }

  resumeChecking = true
  try {
    if (scope.value === 'project') {
      const list = await loadQuarterlyProjects(true)
      if (signal.aborted || !selectedProjectId.value || !list.some((p) => p.id === selectedProjectId.value)) {
        return
      }
    }
    const latest = await api.getQuarterlySummary({
      scope: scope.value,
      year: year.value,
      quarter: quarter.value,
      project_id: scope.value === 'project' ? selectedProjectId.value : undefined,
      edition: selectedEdition.value
    }, signal)
    if (signal.aborted) return
    if (editing.value) {
      if (!latest.can_write) {
        resetViewFlags()
        applySummaryResponse(latest)
        void loadEvidence(true)
        store.toast('当前总结写权限已收回，已清理编辑态并切换为只读最新内容。', 'info')
      } else if (conflictState.active && !conflictState.loadingLatest) {
        conflictState.latestServer = latest
      }
      return
    }
    if (!applySummaryResponse(latest)) return
    void loadEvidence(true)
  } catch (err) {
    if (signal.aborted) return
    if (isAccessLoss(err)) {
      purgeSensitiveQuarterlyState(
        err.message || '访问权限已变更或版本不可见，正文、历史、预览与冲突文本已清空'
      )
      syncRouteQuery()
      refreshProjectAccess()
    }
  } finally {
    if (!signal.aborted) resumeChecking = false
  }
}

function handleWindowFocus() {
  void reverifyOnResume(false)
}

function handleVisibilityChange() {
  if (document.visibilityState === 'visible') {
    void reverifyOnResume(false)
  }
}

function handlePageShow(event: PageTransitionEvent) {
  void reverifyOnResume(Boolean(event.persisted))
}

function handleSessionUnauthorized() {
  clearAiWritingState()
  purgeSensitiveQuarterlyState('登录状态已失效，原内容已清空。')
}

// A grant may be withdrawn from another computer while this tab stays in view.
let accessTimer: number | undefined
let checkingAccess = false
async function checkVisibleAccess() {
  if (document.visibilityState !== 'visible' || !summary.value || checkingAccess) return
  const { signal } = viewAbort
  const projectId = scope.value === 'project' ? selectedProjectId.value : null
  if (signal.aborted || (scope.value === 'project' && !projectId)) return
  checkingAccess = true
  try {
    const access = await api.checkQuarterlyAccess(projectId, signal)
    if (signal.aborted || !summary.value) return
    if (access.viewer !== store.state.user?.id) {
      purgeSensitiveQuarterlyState('登录账号已变更，原内容已清空。')
      projectOptions.value = []
      window.location.reload()
      return
    }
    if (!selectedEdition.value && access.can_write !== summary.value.can_write) {
      void reverifyOnResume(true)
    }
  } catch (err) {
    if (!signal.aborted && isAccessLoss(err)) {
      purgeSensitiveQuarterlyState('当前访问权限已失效，已清空正文、历史版本及导出预览。')
      syncRouteQuery()
      refreshProjectAccess()
    }
  } finally {
    checkingAccess = false
  }
}

let offLiveSync: (() => void) | null = null

onMounted(() => {
  accessTimer = window.setInterval(checkVisibleAccess, 15_000)
  window.addEventListener('beforeunload', handleBeforeUnload)
  window.addEventListener('focus', handleWindowFocus)
  document.addEventListener('visibilitychange', handleVisibilityChange)
  window.addEventListener('pageshow', handlePageShow)
  window.addEventListener(sessionUnauthorizedEvent, handleSessionUnauthorized)
  syncRouteQuery()
  void loadReportsList()
  void loadSummaryAndEvidence()

  offLiveSync = store.onLiveSync(async (ev) => {
    const { signal } = viewAbort
    if (ev.kind === 'present' || ev.kind === 'meeting') return
    if (['writing', 'quarterly', 'catalog', 'project'].includes(ev.kind)) void loadReportsList(true)
    if (ev.kind === 'catalog' || ev.kind === 'project') {
      if (scope.value === 'project') {
        const prevPid = selectedProjectId.value
        const list = await loadQuarterlyProjects(true)
        if (signal.aborted) return
        const currentOpt = list.find((p) => p.id === prevPid)
        if (!currentOpt) {
          // loadQuarterlyProjects clears any revoked target before refreshing.
          if (selectedProjectId.value) {
            void loadSummaryAndEvidence({ silent: true })
          }
          return
        }
        if (editing.value && !currentOpt.can_write) {
          resetViewFlags()
          store.toast('当前项目的写权限已收回，已退出编辑并重新读取最新内容。', 'info')
          void loadSummaryAndEvidence()
          return
        }
      }
    }
    if (editing.value) {
      if (
        ev.kind === 'quarterly' &&
        (scope.value === 'personal' || !ev.projectId || ev.projectId === selectedProjectId.value)
      ) {
        store.toast('另一窗口刚更新了本季度总结，保存时将为您校验版本并保留草稿。', 'info')
      }
      return
    }
    if (
      ev.kind === 'quarterly' ||
      ev.kind === 'todo' ||
      ev.kind === 'event' ||
      ev.kind === 'summary' ||
      ev.kind === 'project'
    ) {
      void loadSummaryAndEvidence({ silent: true, keepFilter: true })
    }
  })
})

onBeforeUnmount(() => {
  window.clearInterval(accessTimer)
  window.removeEventListener('beforeunload', handleBeforeUnload)
  window.removeEventListener('focus', handleWindowFocus)
  document.removeEventListener('visibilitychange', handleVisibilityChange)
  window.removeEventListener('pageshow', handlePageShow)
  window.removeEventListener(sessionUnauthorizedEvent, handleSessionUnauthorized)
  cancelViewRequests()
  if (offLiveSync) offLiveSync()
})
</script>

<template>
  <SummaryWorkspace
    :scope="scope" period="quarter" quarterly :editing="editing"
    :projects="projectOptions" :project-id="selectedProjectId" :loading-projects="loadingProjects"
    :busy="Boolean(actionBusy) || aiLoading" :history="history" :current="activeKey"
    @scope="handleSummaryScope" @period="handlePeriodChange" @project="handleProjectChange"
    @open="openHistory" @delete="handleDeleteHistoryReport" @refresh="loadReportsList(false)"
  >
    <template #dates>
      <div class="wsc-date-sub">
        <select
          id="oq-year"
          class="select"
          aria-label="选择年度"
          :value="year"
          :disabled="aiLoading || Boolean(actionBusy)"
          @change="handleYearChange"
        >
          <option v-for="y in yearOptions" :key="y" :value="y">{{ y }} 年</option>
        </select>

        <select
          id="oq-quarter"
          class="select"
          aria-label="选择季度"
          :value="quarter"
          :disabled="aiLoading || Boolean(actionBusy)"
          @change="handleQuarterChange"
        >
          <option v-for="opt in quarterOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </option>
        </select>
        <select
          v-if="sortedHistory.length > 0 && summary"
          id="oq-history-select"
          class="select"
          aria-label="查看历史定稿版本"
          :value="selectedEdition ?? ''"
          :disabled="aiLoading || Boolean(actionBusy)"
          @change="handleHistorySelectChange"
        >
          <option value="">
            {{
              workingHead.key === targetIdentityKey() && workingHead.status === 'draft'
                ? '当前修订草稿'
                : `最新定稿 V${latestHistoryEdition}`
            }}
          </option>
          <option
            v-for="h in sortedHistory"
            :key="h.edition"
            :value="h.edition"
          >
            定稿 V{{ h.edition }} · {{ formatDateTime(h.at).slice(0, 16) }}
          </option>
        </select>
      </div>
    </template>
    <template #actions>
      <template v-if="summary">
        <button
          v-if="!previewMode"
          type="button"
          class="btn"
          :disabled="Boolean(actionBusy)"
          @click="openExportPreview"
        >
          <svg width="16" height="16" stroke-width="1.8" viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z" />
            <path d="M14 2v6h6M8 13h8M8 17h6" />
          </svg>
          导出预览
        </button>
        <button
          type="button"
          class="btn"
          :disabled="Boolean(actionBusy)"
          @click="handleExportDocx"
        >
          <svg width="16" height="16" stroke-width="1.8" viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
            <path d="M12 3v12m0 0 4-4m-4 4-4-4M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
          </svg>
          {{ actionBusy === 'export' ? '导出中…' : '导出 Word' }}
        </button>
        <button
          v-if="!previewMode && canUseAiWriting && !editing"
          type="button"
          class="btn"
          :disabled="Boolean(actionBusy) || aiLoading"
          :aria-expanded="composeOpen"
          @click="toggleComposePanel"
        >
          <AiMark local /> 按记录生成
        </button>
        <button
          v-if="!previewMode && canUseAiWriting"
          type="button"
          class="btn btn-primary"
          :disabled="aiLoading || Boolean(actionBusy)"
          @click="handleTopAiClick"
        >
          <AiMark :busy="aiLoading" /> {{ aiLoading ? '生成中…' : 'AI 写作' }}
        </button>
      </template>
    </template>
    <template #range>
      <span class="t-xs t-2 t-num">
        统计区间 <b>{{ range.start }} ~ {{ range.end }}</b>
        <template v-if="summary && !summary.ended && summary.as_of">（数据截至 {{ summary.as_of }}）</template>
      </span>
      <span v-if="isViewingHistory" class="t-xs t-2">正在查阅历史定稿 V{{ selectedEdition }}</span>
      <span v-else-if="editing" class="t-xs t-2">编辑中的内容尚未保存</span>
      <span v-else-if="summary && !summary.can_write" class="t-xs t-2">当前季报为只读</span>
    </template>

    <div class="oq-root" lang="zh-CN">
    <!-- 按记录生成，保留已编辑段落或重置勾选段落 -->
    <div v-if="composeOpen && summary && !editing && !previewMode" class="oq-gen">
      <div class="oq-lineup oq-apart">
        <div class="oq-lineup">
          <b>按记录生成</b>
          <span class="oq-fine">仅汇总业务记录，不调用 AI</span>
          <select v-model="composeStyle" class="oq-select" aria-label="生成方式">
            <option value="compact">按成果归纳（简洁）</option>
            <option value="detail">逐项列出交付日期（详细）</option>
          </select>
        </div>
        <div class="oq-lineup">
          <span class="oq-fine">
            {{
              editedSectionCount > 0
                ? `默认保留已手改的 ${editedSectionCount} 个段落`
                : '保留已编辑段落，仅更新未手改内容'
            }}
          </span>
          <button
            type="button"
            class="oq-btn"
            :disabled="actionBusy === 'generate'"
            @click="composeOpen = false"
          >
            取消
          </button>
          <button
            type="button"
            class="oq-btn oq-prime"
            :disabled="actionBusy === 'generate'"
            @click="confirmGenerateDraft"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
              <path d="m12 3 1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9Z" />
            </svg>
            {{ actionBusy === 'generate' ? '生成中…' : '生成季度总结' }}
          </button>
        </div>
      </div>
      <div v-if="editedSections.length > 0" class="oq-reset-row oq-lineup">
        <span class="oq-fine">可选恢复自动生成（勾选将覆盖该手改段落）：</span>
        <label
          v-for="es in editedSections"
          :key="es.key"
          class="oq-reset-chk"
        >
          <input
            type="checkbox"
            :checked="resetKeysSelection.includes(es.key)"
            :disabled="actionBusy === 'generate'"
            @change="toggleResetSectionKey(es.key)"
          />
          <span>{{ es.label }}</span>
        </label>
      </div>
    </div>

    <!-- 历史版本只读查看提示条 -->
    <div v-if="isViewingHistory && summary" class="oq-history-banner oq-lineup oq-apart" role="status">
      <div class="oq-lineup">
        <span class="oq-tag attention">历史快照 V{{ selectedEdition }}</span>
        <span class="oq-fine">
          历史定稿只可查看和导出，不能覆盖。
        </span>
      </div>
      <button type="button" class="oq-btn" @click="selectHistoryEdition(null)">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
          <path d="M3 12a9 9 0 1 0 3-6.7L3 8" />
          <path d="M3 3v5h5" />
        </svg>
        {{
          workingHead.key === targetIdentityKey() && workingHead.status === 'draft'
            ? '返回当前修订草稿'
            : '返回当前版本'
        }}
      </button>
    </div>

    <!-- 409 并发冲突草稿保护条 -->
    <div v-if="conflictState.active && editing" class="oq-conflict-banner" role="alert">
      <div class="oq-conflict-text">
        <strong>并发版本冲突（草稿已保留）：</strong>{{ conflictState.message }}
      </div>
      <div class="oq-lineup">
        <button type="button" class="oq-btn" @click="openConflictCompareModal">
          查看最新版对比
        </button>
        <button
          type="button"
          class="oq-btn oq-prime"
          :disabled="conflictState.loadingLatest"
          @click="adoptLatestBaselineKeepDraft"
        >
          {{ conflictState.loadingLatest ? '同步中…' : '按最新版基准继续编辑' }}
        </button>
        <button type="button" class="oq-btn" @click="rollbackToLatestServer">
          回滚至服务端最新版
        </button>
      </div>
    </div>

    <!-- 历史时间无法还原或统计核查警告提示（不虚构数据） -->
    <div
      v-if="summary && summary.warnings && summary.warnings.length > 0"
      class="oq-warnings"
      role="status"
    >
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
        <path d="m10.3 3.9-8.5 14.7A2 2 0 0 0 3.5 21.5h17a2 2 0 0 0 1.7-2.9L13.7 3.9a2 2 0 0 0-3.4 0Z" />
        <path d="M12 9v4m0 4h.01" />
      </svg>
      <ul>
        <li v-for="(warn, wIdx) in summary.warnings" :key="wIdx">{{ warn }}</li>
      </ul>
    </div>

    <!-- 权限收回 / 403 清空态 -->
    <div v-if="accessDeniedMessage" class="oq-state-card is-denied" role="alert">
      <h2>访问或操作权限已变更</h2>
      <p>{{ accessDeniedMessage }}</p>
      <div class="oq-lineup">
        <button
          type="button"
          class="oq-btn oq-prime"
          @click="loadSummaryAndEvidence()"
        >
          重新核验并加载
        </button>
        <button
          v-if="scope === 'project'"
          type="button"
          class="oq-btn"
          @click="switchScope('personal')"
        >
          切换到个人总结
        </button>
      </div>
    </div>

    <!-- 项目模式下无可选项目空态 -->
    <div
      v-else-if="scope === 'project' && projectsLoaded && projectOptions.length === 0 && !loadingProjects"
      class="oq-state-card"
    >
      <h2>暂无可访问的项目季度总结</h2>
      <p>项目季报仅限项目汇报人、跟进人和专用管理员查看。</p>
      <div class="oq-lineup">
        <button type="button" class="oq-btn oq-prime" @click="switchScope('personal')">
          查看个人季度总结
        </button>
        <RouterLink class="oq-btn" to="/projects">前往项目管理</RouterLink>
      </div>
    </div>

    <!-- 加载失败重试态 -->
    <div v-else-if="loadError && !summary && !loadingSummary" class="oq-state-card is-error" role="alert">
      <h2>加载季度总结失败</h2>
      <p>{{ loadError }}</p>
      <button type="button" class="oq-btn oq-prime" @click="loadSummaryAndEvidence()">
        重试加载
      </button>
    </div>

    <!-- 加载骨架屏 -->
    <div v-else-if="loadingSummary && !summary" class="oq-workspace">
      <div class="oq-sheet">
        <div class="skeleton" style="width: 160px; height: 18px"></div>
        <div class="skeleton" style="width: 280px; height: 28px; margin-top: 10px"></div>
        <div class="oq-scores" style="margin-top: 18px">
          <div v-for="n in 4" :key="n" class="skeleton" style="height: 68px; margin: 0"></div>
        </div>
        <div v-for="n in 3" :key="n" style="margin-top: 22px">
          <div class="skeleton" style="width: 120px; height: 18px"></div>
          <div class="skeleton" style="width: 100%; height: 64px"></div>
        </div>
      </div>
      <div class="oq-stack">
        <div class="oq-box" style="padding: 16px">
          <div class="skeleton" style="width: 120px; height: 18px"></div>
          <div v-for="n in 4" :key="n" class="skeleton" style="width: 100%; height: 42px"></div>
        </div>
      </div>
    </div>

    <!-- Word 导出排版预览模式（按 ops-quarterly.html 原稿） -->
    <section v-else-if="summary && previewMode" class="oq-sheet oq-preview">
      <div class="oq-lineup oq-apart oq-preview-bar">
        <button type="button" class="oq-btn" @click="closeExportPreview">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
            <path d="m15 18-6-6 6-6" />
          </svg>
          返回总结
        </button>
        <span class="oq-fine">
          Word 排版预览 · {{ statusBadge.text }}
        </span>
        <div class="oq-lineup">
          <button
            type="button"
            class="oq-btn"
            :disabled="Boolean(actionBusy)"
            @click="selectPreviewBody"
          >
            选中全文
          </button>
          <button
            type="button"
            class="oq-btn"
            :disabled="Boolean(actionBusy)"
            @click="handleCopySummaryText"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
              <rect x="9" y="9" width="13" height="13" rx="2" />
              <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
            </svg>
            复制正文
          </button>
          <button
            type="button"
            class="oq-btn"
            :disabled="Boolean(actionBusy)"
            @click="handleExportMarkdown"
          >
            导出 Markdown
          </button>
          <button
            type="button"
            class="oq-btn oq-prime"
            :disabled="Boolean(actionBusy)"
            @click="handleExportDocx"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
              <path d="M12 3v12m0 0 4-4m-4 4-4-4M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
            </svg>
            {{ actionBusy === 'export' ? '导出中…' : '导出 Word (.docx)' }}
          </button>
        </div>
      </div>

      <article id="oq-doc" ref="docPreviewRef" class="oq-doc">
        <h1>{{ quarterHeadLabel }} {{ summary.title }}</h1>
        <p class="oq-fine">
          {{ periodDisplay }}{{ summary.ended ? '' : '（截至当前）' }} · {{ statusBadge.text }}
        </p>
        <div
          v-if="hasProjectRows && (summary as QuarterlySummaryResponse & { layout?: string }).layout !== 'projects'"
          class="oq-doc-breakdown"
        >
          <h2>分项目待办明细</h2>
          <ProjectBreakdownTable :rows="projectRows" :return-path="currentQuarterlyReturnPath" quarterly plain />
        </div>
        <template v-for="(sec, idx) in summary.sections" :key="sec.key">
          <h2>{{ CN_NUMS[idx] || idx + 1 }}、{{ sec.label }}</h2>
          <StructuredTextView :text="sectionStructuredSource(sec)" empty-text="暂无内容" class="oq-doc-section" />
        </template>
        <div
          v-if="hasProjectRows && (summary as QuarterlySummaryResponse & { layout?: string }).layout === 'projects'"
          class="oq-doc-breakdown"
        >
          <h2>分项目待办明细</h2>
          <ProjectBreakdownTable :rows="projectRows" :return-path="currentQuarterlyReturnPath" quarterly plain />
        </div>
        <p v-for="warning in summary.warnings" :key="warning" class="oq-doc-warning">
          统计说明：{{ warning }}
        </p>
      </article>
    </section>

    <!-- 主工作区：左侧总结主稿 + 右侧汇总依据/历史版本/统计口径 -->
    <div v-else-if="summary" class="oq-workspace">
      <article class="oq-sheet">
        <div class="oq-lineup oq-apart">
          <div class="oq-eyebrow">
            <span>{{ quarterHeadLabel }}</span>
            <span class="oq-tag" :class="statusBadge.cls">{{ statusBadge.text }}</span>
            <span v-if="!summary.can_write && !isViewingHistory" class="oq-tag">只读</span>
          </div>

          <div v-if="!viewingAiPreview" class="oq-lineup">
            <WritingViewSwitch
              v-if="editing || (canWriteCurrent && summary.status === 'draft')"
              :model-value="editingBody"
              :disabled="aiLoading || Boolean(actionBusy)"
              @update:model-value="setBodyEditor"
            />
            <template v-if="editing">
              <button
                type="button"
                class="oq-btn"
                :disabled="actionBusy === 'save'"
                @click="handleCancelEdit"
              >
                取消
              </button>
              <button
                type="button"
                class="oq-btn oq-prime"
                :disabled="actionBusy === 'save'"
                @click="handleSaveDraft"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
                  <path d="M20 6 9 17l-5-5" />
                </svg>
                {{ actionBusy === 'save' ? '保存中…' : '保存草稿' }}
              </button>
            </template>
            <button
              v-else-if="canWriteCurrent && summary.status === 'final'"
              type="button"
              class="oq-btn"
              :disabled="Boolean(actionBusy)"
              @click="handleEditOrReviseClick"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
                <path d="M12 20h9" />
                <path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" />
              </svg>
              {{ actionBusy === 'revise' ? '开启中…' : '修订' }}
            </button>
          </div>
        </div>

        <h2 class="oq-title">{{ summary.title }}</h2>

        <div class="oq-lineup oq-meta">
          <span>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
              <rect x="3" y="4" width="18" height="18" rx="2" />
              <path d="M16 2v4M8 2v4M3 10h18" />
            </svg>
            {{ periodDisplay }}{{ summary.ended ? '' : ' · 季度进行中' }}
          </span>
          <span>
            <svg
              v-if="scope === 'personal'"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              aria-hidden="true"
            >
              <rect x="3" y="11" width="18" height="11" rx="2" />
              <path d="M7 11V7a5 5 0 0 1 10 0v4" />
            </svg>
            <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
              <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
              <circle cx="9" cy="7" r="4" />
              <path d="M22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75" />
            </svg>
            {{ scope === 'personal' ? '仅本人可见' : '项目汇报范围' }}
          </span>
          <RouterLink
            v-if="scope === 'project' && selectedProjectId"
            class="oq-inline-link"
            :to="buildProjectDetailLocation(selectedProjectId, { from: currentQuarterlyReturnPath })"
          >
            进入项目详情 ›
          </RouterLink>
          <button
            v-if="!viewingAiPreview && (summary.metrics?.length || hasProjectRows)"
            type="button"
            class="oq-btn oq-edit-link oq-stats-toggle"
            :aria-expanded="showStats"
            @click="showStats = !showStats"
          >
            {{ showStats ? '收起统计与明细 ▴' : '查看统计与明细 ▾' }}
          </button>
        </div>

        <template v-if="showStats && !viewingAiPreview">
          <!-- 四个可点击统计指标卡片 -->
          <div v-if="summary.metrics && summary.metrics.length > 0" class="oq-scores">
            <button
              v-for="m in summary.metrics"
              :key="m.key"
              type="button"
              class="oq-btn oq-score"
              :aria-label="`${m.label} ${m.value}，查阅依据`"
              :aria-pressed="evidenceFilter === m.key"
              @click="toggleEvidenceFilter(m.key)"
            >
              <em>{{ m.label }}</em>
              <span>
                <b>{{ m.value }}</b>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
                  <path d="m9 18 6-6-6-6" />
                </svg>
              </span>
            </button>
          </div>

          <!-- 各项目任务构成明细（仅在 summary.project_rows 有数据时渲染，兼容历史快照） -->
          <section
            v-if="hasProjectRows"
            class="oq-breakdown"
            aria-label="各项目任务构成明细"
          >
            <div class="oq-lineup oq-apart oq-breakdown-hd">
              <h2 class="oq-breakdown-title">
                各项目任务构成明细
                <span class="oq-count">{{ projectRows.length }}</span>
              </h2>
              <span class="oq-fine">按本季统计口径汇总</span>
            </div>
            <ProjectBreakdownTable :rows="projectRows" :return-path="currentQuarterlyReturnPath" quarterly />
          </section>
        </template>

        <!-- 智能写作预览与定稿保护栏 -->
        <div
          v-if="!isViewingHistory && summary.status === 'final'"
          class="oq-ai-guard oq-lineup oq-apart"
          role="status"
        >
          <span class="oq-fine">
            {{
              summary.can_write
                ? '已定稿，请先进入修订。'
                : '当前报告已定稿且为只读视图，历史已定稿不允许 AI 重新生成覆盖。'
            }}
          </span>
          <button
            v-if="summary.can_write"
            type="button"
            class="oq-btn"
            :disabled="Boolean(actionBusy)"
            @click="handleEditOrReviseClick"
          >
            {{ actionBusy === 'revise' ? '开启中…' : '进入修订' }}
          </button>
        </div>

        <section
          v-else-if="canUseAiWriting"
          ref="aiPanel"
          tabindex="-1"
          class="oq-ai-panel"
          aria-label="AI 辅助撰写季度总结与段落润色"
        >
          <div class="oq-lineup oq-apart oq-ai-bar">
            <div class="oq-lineup">
              <strong class="oq-ai-heading">AI 辅助撰写季度总结</strong>
              <AiWritingStatus
                :result="aiLastResult" :busy-model="modelLabel(modelId)" :local="localModel"
                :busy="aiLoading"
                :activity="aiActivity"
                :elapsed="aiElapsedSeconds"
              />
              <span class="oq-ai-privacy">
                {{ localModel ? '按站内记录生成。' : '生成时会发送本次脱敏材料。' }}采用后仍需手动保存。
              </span>
            </div>

            <div class="oq-lineup">
              <ModelPicker v-model="modelId" :disabled="aiLoading || Boolean(actionBusy)" />
              <select
                v-model="aiStyle"
                class="oq-select oq-ai-select"
                aria-label="写作风格"
                :disabled="aiLoading || Boolean(actionBusy)"
              >
                <option v-for="opt in AI_STYLE_OPTIONS" :key="opt.value" :value="opt.value">
                  {{ opt.label }}
                </option>
              </select>

              <button
                v-if="aiLoading"
                type="button"
                class="oq-btn"
                @click="cancelAiRequest"
              >
                取消请求
              </button>
              <button
                type="button"
                class="oq-btn oq-prime"
                :disabled="!modelReady || aiLoading || Boolean(actionBusy)"
                @click="handleGenerateAiPreview"
              >
                <AiMark v-if="!aiLoading" :local="localModel" />
                {{
                  aiLoading && aiActiveAction === 'generate'
                    ? '生成中…'
                    : aiPreviewDoc
                      ? '重新生成'
                      : localModel
                        ? '按记录生成'
                        : 'AI 生成季度总结'
                }}
              </button>
            </div>
          </div>

          <div v-if="aiError" class="oq-ai-error oq-lineup oq-apart" role="alert">
            <span>{{ aiError }}</span>
            <button
              type="button"
              class="oq-btn oq-mini-action"
              :disabled="aiLoading"
              @click="aiError = ''"
            >
              关闭
            </button>
          </div>

          <!-- 整篇预览结果面板 -->
          <div v-if="aiPreviewDoc" class="oq-ai-preview-box">
            <div class="oq-lineup oq-apart oq-ai-preview-hd">
              <div class="oq-lineup">
                <button
                  type="button"
                  class="oq-btn oq-edit-link"
                  :aria-expanded="aiPreviewExpanded"
                  @click="aiPreviewExpanded = !aiPreviewExpanded"
                >
                  {{ aiPreviewExpanded ? '▾ 收起生成内容' : '▸ 展开生成内容' }}
                </button>
                <span class="oq-fine">生成预览 · 尚未采用</span>
                <span v-if="protectedSectionsForAi.length > 0" class="oq-fine">
                  默认跳过 {{ protectedSectionsForAi.length }} 个已手改段落
                </span>
              </div>

              <div class="oq-lineup">
                <button
                  type="button"
                  class="oq-btn oq-prime oq-mini-action"
                  :disabled="aiLoading || Boolean(actionBusy)"
                  @click="adoptAiPreview(false)"
                >
                  {{
                    protectedSectionsForAi.length > 0
                      ? '采用未手改段落'
                      : '采用至编辑区'
                  }}
                </button>
                <button
                  v-if="protectedSectionsForAi.length > 0"
                  type="button"
                  class="oq-btn oq-mini-action"
                  :disabled="aiLoading || Boolean(actionBusy)"
                  @click="requestOverwriteAllAiPreview"
                >
                  覆盖全部（含手改）
                </button>
                <button
                  type="button"
                  class="oq-btn oq-mini-action"
                  @click="aiPreviewDoc = null; aiLastResult = null"
                >
                  清空结果
                </button>
              </div>
            </div>

            <WritingOverview v-if="aiPreviewExpanded" :sections="aiPreviewDoc.sections" :mode="aiPreviewDoc.mode">
              <template #action="{ section }">
                <button
                  type="button"
                  class="oq-btn oq-edit-link"
                  :disabled="aiLoading || Boolean(actionBusy)"
                  @click="adoptSingleAiPreviewSection(section, false)"
                >
                  采用本段
                </button>
              </template>
            </WritingOverview>
          </div>

          <!-- 写作建议与引用来源 -->
          <div
            v-if="(aiPreviewExpanded || aiLastResult?.generation?.section) && (aiWarnings.length > 0 || aiSuggestions.length > 0 || aiCitations.length > 0)"
            class="oq-ai-extra"
          >
            <div v-if="aiWarnings.length > 0" class="oq-ai-warn-list">
              <WritingNotice v-for="(w, wi) in aiWarnings" :key="wi" :text="w" />
            </div>
            <details v-if="aiSuggestions.length || aiCitations.length" :key="aiLastResult?.digest">
              <summary class="oq-ai-more">建议与来源（{{ aiSuggestions.length }} 条建议，{{ aiCitations.length }} 条来源）</summary>
              <div class="oq-ai-extra-grid">
                <div v-if="aiSuggestions.length > 0" class="oq-ai-subcard">
                  <strong>补充建议（{{ aiSuggestions.length }}）</strong>
                  <ul>
                    <li v-for="(sug, si) in aiSuggestions" :key="si">{{ sug }}</li>
                  </ul>
                </div>
                <div v-if="aiCitations.length > 0" class="oq-ai-subcard">
                  <strong>关联来源（{{ aiCitations.length }}）</strong>
                  <PagedWritingSources v-slot="{ items }" :sources="aiCitations">
                    <ul class="oq-ai-citations">
                      <li v-for="(cit, ci) in items" :key="ci" class="oq-lineup oq-apart">
                        <span class="oq-ai-cit-meta">
                          <b>{{ cit.title }}</b>
                          <em v-if="cit.subtitle">{{ cit.subtitle }}</em>
                        </span>
                        <button
                          v-if="cit.route && cit.route.startsWith('/')"
                          type="button"
                          class="oq-btn oq-edit-link"
                          @click="openAiCitation(cit)"
                        >
                          查看 ›
                        </button>
                      </li>
                    </ul>
                  </PagedWritingSources>
                </div>
              </div>
            </details>
          </div>
        </section>

        <WritingOverview
          v-if="!viewingAiPreview && !editingBody && (!showStats || editing)"
          :sections="bodySections"
          :editable="canWriteCurrent && summary.status === 'draft'"
          class="oq-reading"
          @edit-section="openSectionEditor"
        />
        <template v-else-if="!viewingAiPreview">
          <!-- 四大正文段落 -->
          <section v-for="(sec, idx) in summary.sections" :key="sec.key" class="oq-sec">
            <div class="oq-lineup oq-apart">
              <h2>
                {{ sec.label }}
                <AiWritingStatus
                  v-if="aiLoading && aiActiveSectionKey === sec.key"
                  busy :activity="aiActivity" :elapsed="aiElapsedSeconds"
                />
                <AiWritingStatus
                  v-else-if="aiLastResult?.generation?.section === sec.key && (aiLastResult.mode === 'local' || sec.key in sectionUndoTexts)"
                  :result="aiLastResult"
                />
                <span v-if="sec.edited" class="oq-edited-badge" title="手动编辑段落，重新生成时自动保留">
                  已编辑
                </span>
              </h2>
              <div class="oq-lineup oq-sec-tools">
                <template v-if="canUseAiWriting && editingBody">
                  <button
                    v-for="act in AI_SECTION_ACTIONS"
                    :key="act.value"
                    type="button"
                    class="oq-btn oq-sec-ai-btn"
                    :disabled="!modelReady || localModel || aiLoading || Boolean(actionBusy)"
                    :title="localModel ? '当前为按记录整理模式，可直接手动编辑；如需 AI 改写请先选择模型。' : ''"
                    @click="handleSectionAiAction(sec, act.value)"
                  >
                    {{
                      aiLoading && aiActiveSectionKey === sec.key && aiActiveAction === act.value
                        ? '…'
                        : act.label
                    }}
                  </button>
                  <button
                    v-if="editing && Object.prototype.hasOwnProperty.call(sectionUndoTexts, sec.key)"
                    type="button"
                    class="oq-btn oq-sec-ai-btn is-undo"
                    :disabled="aiLoading || Boolean(actionBusy)"
                    @click="undoSectionAiChange(sec.key)"
                  >
                    撤回
                  </button>
                </template>
                <button
                  v-if="!editingBody"
                  type="button"
                  class="oq-btn oq-edit-link"
                  @click="toggleEvidenceFilter(sectionCheckFilter(sec.key))"
                >
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
                    <path d="m3 17 2 2 4-4M3 7l2 2 4-4M13 6h8M13 12h8M13 18h8" />
                  </svg>
                  核对
                </button>
              </div>
            </div>

            <template v-if="editingBody">
              <textarea
                :ref="(el) => setSectionTextareaRef(sec.key, el)"
                v-model="draftTexts[sec.key]"
                :readonly="actionBusy === 'save' || actionBusy === 'finalize'"
                class="oq-textarea"
                :class="{ 'is-invalid': invalidSectionKey === sec.key }"
                :aria-label="sec.label"
                :rows="idx === 1 ? 7 : 4"
                @input="onSectionManualInput(sec.key)"
              ></textarea>
              <div class="oq-lineup oq-apart oq-field-meta">
                <span class="oq-fine">
                  {{
                    (draftTexts[sec.key] ?? '').trim() !== (baselineTexts[sec.key] ?? '').trim()
                      ? '本段有未保存修改'
                      : sec.edited
                        ? '已标记为手动编辑'
                        : '当前为系统生成内容（未改段落不校验字数上限）'
                  }}
                </span>
                <span class="oq-fine">{{ (draftTexts[sec.key] ?? '').length }} 字</span>
              </div>
            </template>

            <template v-else-if="extractResultsTopics(sec)">
              <div
                v-for="(topic, tIdx) in extractResultsTopics(sec)"
                :key="tIdx"
                class="oq-entry"
              >
                <span class="oq-entry-num">{{ tIdx + 1 }}</span>
                <div>
                  <div class="oq-lineup oq-apart">
                    <span class="oq-entry-title">{{ topic.name }}</span>
                    <button
                      v-if="topic.filterKey"
                      type="button"
                      class="oq-btn oq-edit-link"
                      @click="toggleEvidenceFilter(topic.filterKey)"
                    >
                      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
                        <path d="M9 17H7A5 5 0 0 1 7 7h2m6 0h2a5 5 0 1 1 0 10h-2m-7-5h8" />
                      </svg>
                      {{ topic.count !== undefined ? `${topic.count} 条依据` : '查看依据' }}
                    </button>
                  </div>
                  <StructuredTextView :text="topic.body" empty-text="暂无记录" class="oq-paragraph" />
                </div>
              </div>
            </template>

            <StructuredTextView v-else :text="displaySectionText(sec)" empty-text="暂无记录" class="oq-paragraph" />
          </section>
        </template>

        <div v-if="editError && editing" class="oq-edit-error" role="alert">
          {{ editError }}
        </div>

        <!-- 页脚定稿与提示栏 -->
        <div v-if="!editing && !viewingAiPreview" class="oq-lineup oq-apart oq-foot">
          <span class="oq-fine">
            <template v-if="isViewingHistory">
              正在查看历史定稿 V{{ selectedEdition }} 快照
            </template>
            <template v-else-if="summary.status === 'final'">
              已保存定稿 V{{ summary.edition || 1 }}
            </template>
            <template v-else>
              {{
                scope === 'personal'
                  ? '个人草稿不会自动纳入项目汇报'
                  : '按项目汇总，不读取成员个人总结'
              }}
            </template>
          </span>

          <div class="oq-lineup">
            <template v-if="isViewingHistory || summary.status === 'final'">
              <button type="button" class="oq-btn" @click="openExportPreview">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
                  <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z" />
                  <path d="M14 2v6h6M8 13h8M8 17h6" />
                </svg>
                预览正文
              </button>
            </template>
            <template v-else-if="!summary.ended">
              <span class="oq-tag attention" title="当前自然季度尚未结束，季度结束后方可确认定稿">
                季末可定稿
              </span>
            </template>
            <button
              v-else-if="canWriteCurrent"
              type="button"
              class="oq-btn oq-prime"
              :disabled="Boolean(actionBusy)"
              @click="requestFinalize"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
                <path d="M18 6 7 17l-5-5m20-2-7.5 7.5L13 16" />
              </svg>
              {{ actionBusy === 'finalize' ? '定稿中…' : '确认定稿' }}
            </button>
          </div>
        </div>
      </article>

      <!-- 右侧栏：汇总依据 + 历史定稿版本 + 统计口径 -->
      <aside class="oq-stack">
        <!-- 汇总依据 -->
        <section id="oq-refs" class="oq-box" aria-label="汇总依据">
          <div class="oq-box-heading">
            <div class="oq-lineup oq-apart">
              <h2 class="oq-side-title">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
                  <path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z" />
                  <path d="M14 2v4a2 2 0 0 0 2 2h4" />
                </svg>
                汇总依据
                <span class="oq-count">{{ evidence.total }}</span>
              </h2>
              <button
                v-if="evidenceFilter !== 'all'"
                type="button"
                class="oq-btn oq-edit-link"
                @click="setEvidenceFilterDirect('all')"
              >
                查看全部
              </button>
            </div>
            <p class="oq-subtitle">
              {{
                evidenceFilter === 'all'
                  ? '按记录时间倒序排列'
                  : `${activeFilterLabel} · 相关记录`
              }}
            </p>
            <div class="oq-filter-pills" role="group" aria-label="依据快捷筛选">
              <button
                type="button"
                class="oq-pill"
                :aria-pressed="evidenceFilter === 'all'"
                @click="setEvidenceFilterDirect('all')"
              >
                全部
              </button>
              <button
                type="button"
                class="oq-pill"
                :aria-pressed="evidenceFilter === 'open'"
                @click="setEvidenceFilterDirect('open')"
              >
                {{ summary.ended ? '季末未完' : '当前未完' }}
              </button>
              <button
                type="button"
                class="oq-pill"
                :aria-pressed="evidenceFilter === 'notes'"
                @click="setEvidenceFilterDirect('notes')"
              >
                项目经验
              </button>
            </div>
          </div>

          <div v-if="evidenceError" class="oq-empty is-err">
            {{ evidenceError }}
            <div style="margin-top: 8px">
              <button type="button" class="oq-btn" @click="loadEvidence(false)">重试</button>
            </div>
          </div>

          <div v-else-if="loadingEvidence && evidence.items.length === 0" style="padding: 12px 15px">
            <div v-for="n in 3" :key="n" class="skeleton" style="height: 38px"></div>
          </div>

          <div v-else-if="evidence.items.length === 0" class="oq-empty">
            暂无对应记录
          </div>

          <div v-else class="oq-ref-list">
            <div
              v-for="row in evidence.items"
              :key="row.id"
              class="oq-ref"
            >
              <button
                type="button"
                class="oq-btn oq-source"
                :aria-expanded="expandedEvidenceId === String(row.id)"
                @click="toggleEvidenceRow(row.id)"
              >
                <span class="oq-kind" :class="evidenceKindClass(row)">
                  <svg
                    v-if="evidenceKindClass(row) === 'fix'"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    aria-hidden="true"
                  >
                    <path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76Z" />
                  </svg>
                  <svg
                    v-else-if="evidenceKindClass(row) === 'open'"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    aria-hidden="true"
                  >
                    <circle cx="12" cy="12" r="10" />
                    <path d="M12 6v6h4.5" />
                  </svg>
                  <svg
                    v-else-if="evidenceKindClass(row) === 'note'"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    aria-hidden="true"
                  >
                    <path d="M2 6h4M2 10h4M2 14h4M2 18h4" />
                    <rect x="4" y="2" width="16" height="20" rx="2" />
                    <path d="M9.5 8h5M9.5 12H16M9.5 16H14" />
                  </svg>
                  <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
                    <circle cx="12" cy="12" r="10" />
                    <path d="m9 12 2 2 4-4" />
                  </svg>
                </span>
                <span>
                  <span class="oq-source-name">{{ row.title }}</span>
                  <span class="oq-source-meta">
                    {{ row.day || '时间待核实' }} · {{ row.source }} ·
                    <strong v-if="row.kind === 'open' || row.late">{{ evidenceStatusLabel(row) }}</strong>
                    <template v-else>{{ evidenceStatusLabel(row) }}</template>
                  </span>
                </span>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
                  <path v-if="expandedEvidenceId === String(row.id)" d="m18 15-6-6-6 6" />
                  <path v-else d="m6 9 6 6 6-6" />
                </svg>
              </button>

              <div v-if="expandedEvidenceId === String(row.id)" class="oq-detail">
                <div>
                  <template v-if="scope === 'personal'">
                    来源项目：
                    <template v-if="row.projects && row.projects.length > 0">
                      <template v-for="(p, pIdx) in row.projects" :key="p.id">
                        <span v-if="pIdx > 0">、</span>
                        <RouterLink
                          class="oq-inline-link"
                          :to="buildProjectDetailLocation(p.id, { from: currentQuarterlyReturnPath })"
                        >
                          {{ p.name }}
                        </RouterLink>
                      </template>
                    </template>
                    <span v-else>—</span>
                  </template>
                  <template v-else>
                    记录归属：{{ evidenceAssigneeLabel(row) }}
                    <template v-if="row.projects && row.projects.length > 1">
                      （关联 {{ row.projects.map((p) => p.name).join('、') }}）
                    </template>
                  </template>
                </div>

                <div>
                  {{ row.source }}{{ row.incident ? ` · ${row.incident}` : '' }} ·
                  <template v-if="row.day && !row.time_unverified">
                    {{ row.day }} {{ isDoneEvidence(row) ? '完成' : row.kind === 'note' ? '发布' : '记录' }}
                  </template>
                  <span v-else class="oq-warn-inline">
                    {{ isDoneEvidence(row) ? '历史完成时间缺失（未虚构）' : '原始记录时间缺失' }}
                  </span>
                </div>

                <div v-if="row.due_date">
                  截止 {{ row.due_date }} ·
                  <template v-if="isDoneEvidence(row)">
                    {{ row.late ? '延期完成' : '按期完成' }}
                  </template>
                  <template v-else>
                    <span :class="{ 'oq-warn-inline': row.late }">
                      {{ row.late ? '已逾期' : '未到期' }}
                    </span>
                  </template>
                </div>

                <div v-if="row.jira_key">关联 Jira：{{ row.jira_key }}</div>
                <div v-if="row.detail">{{ row.detail }}</div>
              </div>
            </div>
          </div>

          <div v-if="evidenceTotalPages > 1" class="oq-lineup oq-apart oq-pager">
            <span class="oq-fine">第 {{ evidence.page }} / {{ evidenceTotalPages }} 页</span>
            <div class="oq-lineup">
              <button
                type="button"
                class="oq-btn oq-mini"
                aria-label="上一页"
                :disabled="evidence.page <= 1 || loadingEvidence"
                @click="changeEvidencePage(-1)"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
                  <path d="m15 18-6-6 6-6" />
                </svg>
              </button>
              <button
                type="button"
                class="oq-btn oq-mini"
                aria-label="下一页"
                :disabled="evidence.page >= evidenceTotalPages || loadingEvidence"
                @click="changeEvidencePage(1)"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
                  <path d="m9 18 6-6-6-6" />
                </svg>
              </button>
            </div>
          </div>
        </section>

        <!-- 历史定稿版本列表 -->
        <section v-if="sortedHistory.length > 0" class="oq-box oq-info" aria-label="历史定稿版本">
          <div class="oq-lineup oq-apart">
            <h2 class="oq-side-title">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
                <path d="M3 12a9 9 0 1 0 3-6.7L3 8" />
                <path d="M3 3v5h5m4-1v5l3 2" />
              </svg>
              历史版本
              <span class="oq-count">{{ sortedHistory.length }}</span>
            </h2>
            <button
              v-if="isViewingHistory"
              type="button"
              class="oq-btn oq-edit-link"
              :disabled="editing"
              @click="selectHistoryEdition(null)"
            >
              返回当前
            </button>
          </div>
          <div class="oq-history-list">
            <button
              v-for="h in sortedHistory"
              :key="h.edition"
              type="button"
              class="oq-btn oq-history-item"
              :aria-pressed="
                selectedEdition === h.edition ||
                (selectedEdition === null && summary.status === 'final' && summary.edition === h.edition)
              "
              :disabled="editing"
              @click="selectHistoryEdition(h.edition)"
            >
              <span class="oq-history-ver">定稿 V{{ h.edition }}</span>
              <span class="oq-fine">
                {{ formatDateTime(h.at).slice(0, 16) }}
                <template v-if="h.editor_name || h.editor">
                  · {{ h.editor_name || store.personName(h.editor) }}
                </template>
              </span>
            </button>
          </div>
        </section>

        <!-- 统计口径说明 -->
        <section class="oq-box oq-info" aria-label="统计口径">
          <h2 class="oq-side-title">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" aria-hidden="true">
              <circle cx="12" cy="12" r="10" />
              <path d="M12 16v-4m0-4h.01" />
            </svg>
            统计口径
          </h2>
          <ul>
            <li v-for="(rule, rIdx) in caliberRules" :key="rIdx">{{ rule }}</li>
          </ul>
        </section>
      </aside>
    </div>

    <!-- 确认定稿弹窗 -->
    <AppModal
      :open="finalizeConfirmOpen"
      title="确认定稿本季度总结"
      :dismissible="actionBusy !== 'finalize'"
      @close="finalizeConfirmOpen = false"
    >
      <p class="t-body t-2" style="line-height: 1.75">
        确认将 <b>{{ quarterHeadLabel }} {{ summary?.title }}</b> 保存为正式定稿版本
        <b>V{{ (latestHistoryEdition || 0) + 1 }}</b> 吗？<br />
        定稿后保留此版本，修订会生成新版本。
      </p>
      <template #footer>
        <button
          type="button"
          class="btn"
          :disabled="actionBusy === 'finalize'"
          @click="finalizeConfirmOpen = false"
        >
          取消
        </button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="actionBusy === 'finalize'"
          @click="confirmFinalize"
        >
          {{ actionBusy === 'finalize' ? '正在定稿…' : '确认定稿' }}
        </button>
      </template>
    </AppModal>

    <!-- 409 最新版对比弹窗 -->
    <AppModal
      :open="conflictState.compareModalOpen"
      title="核对服务端最新版本与本地草稿"
      width="clamp(640px, 56vw, 960px)"
      @close="conflictState.compareModalOpen = false"
    >
      <div v-if="conflictState.loadingLatest" style="padding: 16px 0">
        <div v-for="n in 3" :key="n" class="skeleton" style="height: 44px"></div>
      </div>
      <div v-else-if="conflictState.latestServer && summary" class="oq-compare-grid">
        <div
          v-for="sec in conflictState.latestServer.sections"
          :key="sec.key"
          class="oq-compare-row"
        >
          <div class="oq-compare-col">
            <div class="oq-compare-hd">
              服务端最新 · {{ sec.label }}
              <span class="oq-fine">
                （{{ conflictState.latestServer.status === 'final' ? `已定稿 V${conflictState.latestServer.edition}` : `版本 #${conflictState.latestServer.version}` }}）
              </span>
            </div>
            <pre class="oq-compare-body">{{ sec.text || '—' }}</pre>
          </div>
          <div class="oq-compare-col is-local">
            <div class="oq-compare-hd">我的本地草稿 · {{ sec.label }}</div>
            <pre class="oq-compare-body">{{ draftTexts[sec.key] || '—' }}</pre>
          </div>
        </div>
      </div>
      <p v-else class="t-sm t-3">暂未能读取服务端最新内容，请稍后重试。</p>
      <template #footer>
        <button type="button" class="btn" @click="conflictState.compareModalOpen = false">
          关闭对比
        </button>
        <button type="button" class="btn" @click="rollbackToLatestServer">
          放弃草稿并采用最新版
        </button>
        <button
          v-if="conflictState.latestServer?.status !== 'final' && conflictState.latestServer?.can_write"
          type="button"
          class="btn btn-primary"
          @click="adoptLatestBaselineKeepDraft"
        >
          按最新版基准保留我的草稿
        </button>
      </template>
    </AppModal>

    <!-- 放弃未保存草稿确认弹窗 -->
    <AppModal
      :open="discardModalOpen"
      title="放弃未保存的编辑内容"
      @close="resolveDiscardModal(false)"
    >
      <p class="t-body t-2" style="line-height: 1.7">{{ discardModalMessage }}</p>
      <template #footer>
        <button type="button" class="btn" @click="resolveDiscardModal(false)">继续编辑</button>
        <button type="button" class="btn btn-danger" @click="resolveDiscardModal(true)">
          放弃修改
        </button>
      </template>
    </AppModal>

    <!-- 剪贴板受限时的手动复制弹窗 -->
    <AppModal :open="manualCopyOpen" title="复制季度总结正文" @close="manualCopyOpen = false">
      <p class="t-sm t-2" style="margin-bottom: 8px">
        自动复制失败，请按 Ctrl+C 或 ⌘C 复制选中文本。
      </p>
      <textarea
        ref="manualCopyRef"
        class="textarea"
        rows="12"
        readonly
        :value="manualCopyContent"
      ></textarea>
      <template #footer>
        <button type="button" class="btn btn-primary" @click="manualCopyOpen = false">完成</button>
      </template>
    </AppModal>

    <!-- 覆盖手动编辑段落确认弹窗 -->
    <AppModal
      :open="aiOverwriteModalOpen"
      title="确认覆盖手动编辑的段落"
      @close="aiOverwriteModalOpen = false"
    >
      <p class="t-body t-2" style="line-height: 1.75">
        以下段落存在您手动编辑的内容：<b>{{ aiOverwriteProtectedLabels.join('、') }}</b>。<br />
        覆盖这些修改吗？保存草稿前可撤回。
      </p>
      <template #footer>
        <button type="button" class="btn" @click="aiOverwriteModalOpen = false">保留手改内容</button>
        <button type="button" class="btn btn-primary" @click="confirmAiOverwriteModal">
          确认覆盖
        </button>
      </template>
    </AppModal>
    </div>
  </SummaryWorkspace>
</template>

<style scoped>
.oq-root {
  --oq-ink: #182e49;
  --oq-sub: #556881;
  --oq-soft: #63758d;
  --oq-paper: #ffffff;
  --oq-line: var(--table-head-line, #dee6f0);
  --oq-base: #f1f5fa;
  --oq-brand: #175ed3;
  --oq-wash: #eef5ff;
  --oq-on: #ffffff;
  --oq-good: #057666;
  --oq-mint: #e7f7f1;
  --oq-warn: #99500d;
  --oq-cream: #fff4e3;
  --oq-pad: 18px;
  --oq-gy: 15px;
  --oq-shadow: 0 2px 4px rgba(32, 63, 105, 0.07);

  color: var(--oq-ink);
  background: var(--oq-base);
  border: 1px solid var(--oq-line);
  border-radius: 12px;
  container-type: inline-size;
  isolation: isolate;
  text-align: left;
}

.oq-root svg {
  flex: none;
  width: 16px;
  height: 16px;
  stroke-width: 1.8;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.oq-lineup {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.oq-apart {
  justify-content: space-between;
}

.oq-btn,
.oq-select {
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border: 1px solid var(--oq-line);
  background: var(--oq-paper);
  color: var(--oq-ink);
  box-shadow: var(--oq-shadow);
  border-radius: 7px;
  padding: 7px 11px;
  font-size: 13px;
  line-height: 1.45;
  white-space: nowrap;
  transition: background-color 0.12s, border-color 0.12s, box-shadow 0.12s, color 0.12s, transform 0.08s;
}

.oq-select {
  appearance: auto;
  padding-right: 8px;
  max-width: 240px;
}


.oq-btn:not(:disabled):hover,
.oq-select:not(:disabled):hover {
  border-color: var(--oq-brand);
  color: var(--oq-brand);
  background: var(--oq-wash);
}

.oq-btn:not(:disabled):active {
  box-shadow: none;
  transform: translateY(1px);
}

.oq-btn:disabled,
.oq-select:disabled {
  opacity: 0.42;
  cursor: not-allowed;
  box-shadow: none;
}

.oq-btn:focus-visible,
.oq-select:focus-visible,
.oq-textarea:focus-visible,
.oq-pill:focus-visible {
  outline: 2px solid var(--oq-brand);
  outline-offset: 2px;
}

.oq-prime,
.oq-prime:not(:disabled):hover {
  background: var(--oq-brand);
  color: var(--oq-on);
  border-color: var(--oq-brand);
  font-weight: 600;
}

.oq-prime:not(:disabled):hover {
  filter: brightness(1.08);
}

.oq-gen {
  background: var(--oq-paper);
  border-bottom: 1px solid var(--oq-line);
  padding: 12px var(--oq-pad);
  font-size: 13px;
}

.oq-reset-row {
  margin-top: 9px;
  padding-top: 8px;
  border-top: 1px dashed var(--oq-line);
  gap: 10px;
}

.oq-reset-chk {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--oq-ink);
  cursor: pointer;
  padding: 2px 8px;
  border-radius: 5px;
  background: #f8fafd;
  border: 1px solid var(--oq-line);
}

.oq-reset-chk input {
  accent-color: var(--oq-brand);
}

.oq-history-banner {
  background: var(--oq-cream);
  border-bottom: 1px solid #f2d8b3;
  padding: 10px var(--oq-pad);
  font-size: 13px;
}

.oq-conflict-banner {
  margin: 12px 16px 0;
  padding: 12px 14px;
  background: #fff2f0;
  border: 1px solid #ffccc7;
  border-radius: 8px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.oq-conflict-text {
  font-size: 13px;
  color: #a8071a;
  line-height: 1.6;
}

.oq-warnings {
  margin: 12px 16px 0;
  padding: 10px 14px;
  background: var(--oq-cream);
  border: 1px solid #f3d6aa;
  border-radius: 8px;
  color: var(--oq-warn);
  display: flex;
  align-items: flex-start;
  gap: 9px;
  font-size: 12.5px;
  line-height: 1.65;
}

.oq-warnings svg {
  margin-top: 2px;
}

.oq-warnings ul {
  display: grid;
  gap: 4px;
  list-style: disc;
  padding-left: 16px;
}

.oq-workspace {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(280px, 32.5%);
  gap: 14px;
  align-items: start;
  padding: 16px;
}

.oq-sheet,
.oq-box {
  min-width: 0;
  background: var(--oq-paper);
  border: 1px solid var(--oq-line);
  border-radius: 10px;
  box-shadow: 0 2px 6px rgba(34, 73, 120, 0.04);
}

.oq-sheet {
  padding: var(--oq-pad) calc(var(--oq-pad) + 4px);
}

.oq-eyebrow {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  color: var(--oq-brand);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.3px;
}

.oq-tag {
  font-size: 12px;
  font-weight: 500;
  background: var(--oq-wash);
  color: var(--oq-brand);
  border-radius: 5px;
  padding: 1px 7px;
  white-space: nowrap;
  letter-spacing: 0;
}

.oq-tag.good {
  color: var(--oq-good);
  background: var(--oq-mint);
}

.oq-tag.attention {
  color: var(--oq-warn);
  background: var(--oq-cream);
}

.oq-title {
  font-size: 22px;
  line-height: 1.4;
  font-weight: 650;
  letter-spacing: -0.4px;
  margin: 6px 0;
  color: var(--oq-ink);
  overflow-wrap: anywhere;
}

.oq-meta {
  font-size: 12px;
  color: var(--oq-sub);
  gap: 6px 14px;
}

.oq-meta span {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.oq-meta svg {
  width: 14px;
  height: 14px;
}

.oq-inline-link {
  color: var(--oq-brand);
  font-weight: 500;
}

.oq-inline-link:hover {
  text-decoration: underline;
  text-underline-offset: 2px;
}

.oq-scores {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(114px, 1fr));
  gap: 8px;
  margin-top: var(--oq-gy);
}

.oq-score {
  min-width: 0;
  white-space: normal;
  justify-content: space-between;
  align-items: stretch;
  flex-direction: column;
  gap: 4px;
  border: 1px solid var(--oq-line);
  box-shadow: 0 1px 2px rgba(28, 67, 118, 0.04);
  padding: 10px 11px;
  background: #f9fbfe;
  text-align: left;
}

.oq-score[aria-pressed='true'] {
  background: var(--oq-wash);
  border-color: var(--oq-brand);
  box-shadow: 0 0 0 1px var(--oq-brand);
}

.oq-score em {
  font-size: 12px;
  color: var(--oq-sub);
  font-style: normal;
}

.oq-score b {
  font-size: 24px;
  font-weight: 620;
  line-height: 1.2;
  letter-spacing: -0.6px;
  color: var(--oq-ink);
  font-variant-numeric: tabular-nums;
}

.oq-score span {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 2px;
  color: var(--oq-soft);
}

.oq-score svg {
  width: 14px;
  height: 14px;
}

.oq-sec {
  margin-top: calc(var(--oq-gy) + 4px);
}

.oq-sec h2,
.oq-side-title {
  font-size: 15px;
  display: flex;
  gap: 8px;
  align-items: center;
  font-weight: 630;
  color: var(--oq-ink);
}

.oq-sec h2::before {
  content: '';
  background: var(--oq-brand);
  width: 3px;
  height: 15px;
  border-radius: 3px;
}

.oq-edited-badge {
  font-size: 11.5px;
  font-weight: 500;
  color: var(--oq-brand);
  background: var(--oq-wash);
  border-radius: 4px;
  padding: 1px 6px;
}

.oq-paragraph {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  color: #304764;
  line-height: 1.78;
  margin-top: 6px;
  font-size: 14px;
}

.oq-edit-link {
  padding: 3px 7px;
  box-shadow: none;
  border-color: transparent;
  background: transparent;
  color: var(--oq-brand);
  font-size: 12px;
  gap: 4px;
}

.oq-edit-link svg {
  width: 13px;
  height: 13px;
}

.oq-entry {
  display: grid;
  grid-template-columns: 22px 1fr;
  gap: 9px;
  margin-top: 10px;
}

.oq-sec .oq-entry + .oq-entry {
  border-top: 1px solid var(--oq-line);
  padding-top: 10px;
}

.oq-entry-num {
  color: var(--oq-brand);
  background: var(--oq-wash);
  font: 600 12px/21px var(--font-sans);
  border-radius: 5px;
  text-align: center;
  height: 21px;
}

.oq-entry-title {
  font-weight: 600;
  color: var(--oq-ink);
  font-size: 14px;
}

.oq-entry .oq-paragraph {
  margin-top: 2px;
}

.oq-textarea {
  display: block;
  width: 100%;
  border: 1px solid var(--oq-line);
  border-radius: 6px;
  resize: vertical;
  padding: 9px 11px;
  background: var(--oq-paper);
  margin: 7px 0 4px;
  line-height: 1.72;
  font-size: 14px;
  color: var(--oq-ink);
}

.oq-textarea.is-invalid {
  border-color: #ff4d4f;
  background: #fffafa;
}

.oq-field-meta {
  margin-bottom: 2px;
}

.oq-edit-error {
  margin-top: 10px;
  padding: 8px 11px;
  border-radius: 6px;
  background: #fff2f0;
  border: 1px solid #ffccc7;
  color: #cf1322;
  font-size: 12.5px;
}

.oq-foot {
  border-top: 1px solid var(--oq-line);
  padding-top: 14px;
  margin-top: 18px;
}

.oq-fine {
  font-size: 12px;
  color: var(--oq-sub);
}

.oq-stack {
  display: grid;
  gap: 13px;
  min-width: 0;
}

.oq-box-heading {
  padding: 14px 15px 10px;
}

.oq-side-title svg {
  color: var(--oq-brand);
}

.oq-count {
  font-size: 12px;
  margin-left: 2px;
  background: var(--oq-base);
  color: var(--oq-sub);
  font-weight: 500;
  line-height: 20px;
  border-radius: 6px;
  padding: 0 7px;
  font-variant-numeric: tabular-nums;
}

.oq-subtitle {
  margin-top: 5px;
  color: var(--oq-soft);
  font-size: 12px;
}

.oq-filter-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 9px;
}

.oq-pill {
  cursor: pointer;
  border: 1px solid var(--oq-line);
  background: #f8fafd;
  color: var(--oq-sub);
  border-radius: 999px;
  padding: 2px 10px;
  font-size: 12px;
  line-height: 1.5;
  transition: all 0.12s;
}

.oq-pill:hover {
  border-color: var(--oq-brand);
  color: var(--oq-brand);
}

.oq-pill[aria-pressed='true'] {
  background: var(--oq-wash);
  border-color: var(--oq-brand);
  color: var(--oq-brand);
  font-weight: 600;
}

.oq-ref-list {
  padding: 0 8px 4px;
}

.oq-ref + .oq-ref {
  border-top: 1px solid var(--oq-line);
}

.oq-source {
  border-radius: 7px;
  padding: 10px 7px;
  border: none;
  box-shadow: none;
  display: grid;
  grid-template-columns: 30px minmax(0, 1fr) 14px;
  align-items: start;
  text-align: left;
  white-space: normal;
  gap: 8px;
  width: 100%;
}

.oq-source[aria-expanded='true'] {
  color: var(--oq-brand);
  background: var(--oq-wash);
}

.oq-source-name {
  display: block;
  font-weight: 500;
  font-size: 13px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.oq-source-meta {
  display: block;
  color: var(--oq-sub);
  font-size: 12px;
  margin-top: 3px;
  font-variant-numeric: tabular-nums;
}

.oq-source-meta strong {
  font-weight: 600;
  color: var(--oq-warn);
}

.oq-kind {
  height: 30px;
  width: 30px;
  display: grid;
  place-items: center;
  border-radius: 8px;
  background: var(--oq-wash);
  color: var(--oq-brand);
}

.oq-kind.fix {
  background: var(--oq-mint);
  color: var(--oq-good);
}

.oq-kind.note {
  color: #6552b3;
  background: #f1efff;
}

.oq-kind.open {
  color: var(--oq-warn);
  background: var(--oq-cream);
}

.oq-detail {
  font-size: 12px;
  color: var(--oq-sub);
  padding: 6px 10px 12px 45px;
  line-height: 1.8;
  overflow-wrap: anywhere;
}

.oq-warn-inline {
  color: var(--oq-warn);
  font-weight: 500;
}

.oq-pager {
  padding: 9px 14px;
  border-top: 1px solid var(--oq-line);
  font-variant-numeric: tabular-nums;
}

.oq-mini {
  padding: 4px 6px;
  border-radius: 6px;
}

.oq-mini svg {
  width: 14px;
  height: 14px;
}

.oq-info {
  padding: 14px 15px;
}

.oq-info ul {
  display: grid;
  gap: 7px;
  margin: 9px 0 0;
  padding-left: 16px;
}

.oq-info li {
  list-style: disc;
  font-size: 12px;
  color: var(--oq-sub);
  line-height: 1.7;
}

.oq-info li::marker {
  color: var(--oq-brand);
}

.oq-history-list {
  display: grid;
  gap: 6px;
  margin-top: 10px;
  max-height: 190px;
  overflow-y: auto;
}

.oq-history-item {
  width: 100%;
  justify-content: space-between;
  padding: 7px 10px;
  box-shadow: none;
  background: #f9fbfe;
}

.oq-history-item[aria-pressed='true'] {
  background: var(--oq-wash);
  border-color: var(--oq-brand);
  color: var(--oq-brand);
}

.oq-history-ver {
  font-weight: 600;
  font-size: 12.5px;
}

.oq-preview {
  margin: 16px auto;
  width: calc(100% - 32px);
  max-width: 820px;
}

.oq-preview-bar {
  padding-bottom: 12px;
  border-bottom: 1px solid var(--oq-line);
}

.oq-doc {
  padding: 18px 18px 8px;
}

.oq-doc h1 {
  text-align: center;
  font-size: 22px;
  margin-bottom: 6px;
}

.oq-doc .oq-fine {
  text-align: center;
}

.oq-doc h2 {
  margin-top: 18px;
  font-size: 16px;
  font-weight: 630;
}

.oq-doc p {
  margin-top: 7px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.8;
  color: #243852;
}

.oq-doc .oq-doc-warning {
  font-size: 13px;
  color: var(--oq-soft);
}

.oq-empty {
  padding: 22px 16px;
  text-align: center;
  color: var(--oq-soft);
  font-size: 13px;
}

.oq-empty.is-err {
  color: #cf1322;
}

.oq-state-card {
  margin: 16px;
  padding: 28px 24px;
  border-radius: 10px;
  background: var(--oq-paper);
  border: 1px solid var(--oq-line);
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 10px;
}

.oq-state-card h2 {
  font-size: 17px;
  color: var(--oq-ink);
}

.oq-state-card p {
  font-size: 13.5px;
  color: var(--oq-sub);
  line-height: 1.7;
}

.oq-state-card.is-denied {
  border-color: #f3d6aa;
  background: #fffcf5;
}

.oq-state-card.is-error {
  border-color: #ffccc7;
  background: #fffafa;
}

.oq-compare-grid {
  display: grid;
  gap: 12px;
  max-height: 58vh;
  overflow-y: auto;
}

.oq-compare-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}

.oq-compare-col {
  border: 1px solid var(--oq-line);
  border-radius: 8px;
  padding: 10px 12px;
  background: #f9fbfe;
  min-width: 0;
}

.oq-compare-col.is-local {
  background: var(--oq-wash);
  border-color: #b7d4ff;
}

.oq-compare-hd {
  font-size: 12.5px;
  font-weight: 600;
  margin-bottom: 6px;
  color: var(--oq-ink);
}

.oq-compare-body {
  font-family: inherit;
  font-size: 13px;
  line-height: 1.68;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  color: #2d435e;
  margin: 0;
}

/* 各项目任务构成明细紧凑蓝白表 */
.oq-breakdown {
  margin-top: var(--oq-gy);
  border: 1px solid var(--oq-line);
  border-radius: 8px;
  background: var(--oq-paper);
  overflow: hidden;
}

.oq-breakdown-hd {
  padding: 9px 12px;
  background: var(--oq-wash);
  border-bottom: 1px solid var(--oq-line);
}

.oq-breakdown-title {
  font-size: 13.5px;
  font-weight: 620;
  color: var(--oq-ink);
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

/* 智能写作预览与段落润色工具栏 */
.oq-ai-guard {
  margin-top: var(--oq-gy);
  padding: 9px 12px;
  border-radius: 8px;
  border: 1px solid var(--oq-line);
  background: var(--oq-base);
}

.oq-ai-panel {
  scroll-margin-block-start: var(--sp-4);
  margin-top: var(--oq-gy);
  border: 1px solid var(--primary-border, var(--oq-line));
  border-radius: 8px;
  background: var(--oq-paper);
  overflow: hidden;
}

.oq-ai-bar {
  padding: 9px 12px;
  background: var(--oq-wash);
  gap: 8px 12px;
}

.oq-ai-heading {
  font-size: 13px;
  font-weight: 630;
  color: var(--oq-brand);
}

.oq-ai-privacy {
  font-size: 11.5px;
  color: var(--oq-sub);
}

.oq-ai-select {
  padding: 5px 8px;
  font-size: 12px;
}

.oq-ai-error {
  padding: 8px 12px;
  font-size: 12px;
  color: var(--error-text, var(--oq-warn));
  background: var(--error-bg, var(--oq-cream));
  border-top: 1px solid var(--error-border, var(--oq-line));
}

.oq-mini-action {
  padding: 4px 9px;
  font-size: 12px;
}

.oq-ai-preview-box {
  border-top: 1px solid var(--oq-line);
  padding: 10px 12px;
}

.oq-ai-preview-hd {
  margin-bottom: 6px;
}

.oq-stats-toggle { margin-left: auto; }
.oq-reading { margin-top: var(--oq-gy); }
.oq-ai-more { font-size: var(--fs-sm); color: var(--oq-sub); cursor: pointer; }
.oq-ai-more + .oq-ai-extra-grid { margin-top: 8px; }

.oq-ai-extra {
  border-top: 1px solid var(--oq-line);
  padding: 10px 12px;
  display: grid;
  gap: 8px;
}

.oq-ai-warn-list {
  padding: 6px 10px;
  border-radius: 6px;
  background: var(--oq-cream);
  color: var(--oq-warn);
  font-size: 12px;
  display: grid;
  gap: 3px;
}

.oq-ai-extra-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
}

.oq-ai-subcard {
  padding: 8px 10px;
  border: 1px solid var(--oq-line);
  border-radius: 6px;
  background: var(--oq-base);
  font-size: 12px;
}

.oq-ai-subcard strong {
  display: block;
  color: var(--oq-ink);
  margin-bottom: 5px;
}

.oq-ai-subcard ul {
  display: grid;
  gap: 4px;
  padding-left: 15px;
  list-style: disc;
  color: var(--oq-sub);
  line-height: 1.55;
}

.oq-ai-subcard ul.oq-ai-citations {
  padding-left: 0;
  list-style: none;
}

.oq-ai-cit-meta {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.oq-ai-cit-meta b {
  font-weight: 500;
  color: var(--oq-ink);
  overflow-wrap: anywhere;
}

.oq-ai-cit-meta em {
  font-style: normal;
  font-size: 11px;
  color: var(--oq-soft);
}

.oq-sec-tools {
  gap: 4px;
}

.oq-sec-ai-btn {
  padding: 2px 7px;
  font-size: 11.5px;
  border-radius: 5px;
  box-shadow: none;
  color: var(--oq-sub);
  background: var(--oq-base);
}

.oq-sec-ai-btn.is-undo {
  color: var(--oq-warn);
  background: var(--oq-cream);
}

@container (max-width: 880px) {
  .oq-workspace {
    padding: 12px;
    gap: 10px;
    grid-template-columns: minmax(0, 1fr) 256px;
  }
  .oq-sheet {
    padding: 14px;
  }
  .oq-score {
    padding: 9px 8px;
  }
  .oq-score b {
    font-size: 21px;
  }
  .oq-scores {
    gap: 6px;
  }
}

@container (max-width: 720px) {
  .oq-workspace {
    grid-template-columns: minmax(0, 1fr);
  }
  .oq-compare-row {
    grid-template-columns: 1fr;
  }
  .oq-doc {
    padding: 12px 4px;
  }
  .oq-title {
    font-size: 20px;
  }
}

@container (max-width: 460px) {
  .oq-scores {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 7px;
  }
  .oq-workspace {
    padding: 9px;
  }
  .oq-preview {
    width: calc(100% - 16px);
  }
}
</style>
