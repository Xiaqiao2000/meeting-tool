<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import AiMark from '@/components/AiMark.vue'
import AiWritingStatus from '@/components/AiWritingStatus.vue'
import PagedWritingSources from '@/components/PagedWritingSources.vue'
import WritingOverview from '@/components/WritingOverview.vue'
import WritingViewSwitch from '@/components/WritingViewSwitch.vue'
import WritingNotice from '@/components/WritingNotice.vue'
import { buildWritingBodyText, formatDateRangeLabel, formatStructuredTextForMarkdown } from '@/utils/structuredText'
import { writingOrigin, writingWarnings } from '@/utils/writingOrigin'
import AppModal from '@/components/AppModal.vue'
import ProjectBreakdownTable from '@/components/ProjectBreakdownTable.vue'
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { api, ApiError, sessionUnauthorizedEvent } from '@/api/client'
import { clearListReads } from '@/api/listReads'
import { appendProjectBreakdown } from '@/utils/projectBreakdown'
import { focusPanel } from '@/utils/focusPanel'
import type {
  QuarterlyProjectOption,
  QuarterlyProjectRow,
  WritingAction,
  WritingCitation,
  WritingGeneratePayload,
  WritingGenerateResponse,
  WritingPeriod,
  WritingReportDetail,
  WritingReportListItem,
  SummaryHistoryItem,
  WritingScope,
  WritingSection,
  WritingStyle
} from '@/api/types'
import { formatServiceError, isServiceOrNetworkError, useAppStore } from '@/stores/app'
import { copyViaExecCommand } from '@/utils/clipboard'
import {
  beijingTodayIso,
  lastDayOfMonth,
  normalizeIsoDay,
  shiftIsoDay
} from '@/utils/dateRangeFilter'
import ModelPicker from '@/components/ModelPicker.vue'
import { useModelPreferences } from '@/utils/modelPreferences'
import SummaryWorkspace from './SummaryWorkspace.vue'
import { periodLabel, quarterLocation, quarterRange, sceneLabel, scopeLabel, useSummaryHistory } from './summary'

const store = useAppStore()
const route = useRoute()
const router = useRouter()

const STYLE_OPTIONS: ReadonlyArray<{ value: WritingStyle; label: string }> = [
  { value: 'formal', label: '正式汇报' },
  { value: 'brief', label: '精简摘要' },
  { value: 'detail', label: '详实展开' },
  { value: 'review', label: '述职材料' }
]

const SECTION_ACTIONS: ReadonlyArray<{
  value: Exclude<WritingAction, 'generate'>
  label: string
}> = [
  { value: 'shorten', label: '精简' },
  { value: 'expand', label: '扩写' },
  { value: 'polish', label: '润色' },
  { value: 'formal', label: '正式化' },
  { value: 'supplement', label: '补充' }
]

const QUARTER_LABELS: Record<number, string> = {
  1: 'Q1 · 第一季度',
  2: 'Q2 · 第二季度',
  3: 'Q3 · 第三季度',
  4: 'Q4 · 第四季度'
}

const CN_NUMS = ['一', '二', '三', '四', '五', '六']

function makeRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `ws-${Date.now()}-${Math.random().toString(36).slice(2, 11)}`
}

function firstStr(raw: unknown): string {
  if (typeof raw === 'string') return raw
  if (Array.isArray(raw) && typeof raw[0] === 'string') return raw[0]
  return ''
}

function parsePositiveInt(raw: unknown): number | null {
  const val = firstStr(raw).trim()
  if (!/^[1-9]\d*$/.test(val)) return null
  const num = Number(val)
  return Number.isSafeInteger(num) && num > 0 ? num : null
}

function mondayOfIsoDay(isoDay: string): string {
  const clean = normalizeIsoDay(isoDay) || beijingTodayIso()
  const [y, m, d] = clean.split('-').map(Number)
  const dt = new Date(Date.UTC(y, (m || 1) - 1, d || 1, 12, 0, 0))
  const mondayOffset = (dt.getUTCDay() + 6) % 7
  return shiftIsoDay(clean, -mondayOffset)
}

function parseScopeQuery(raw: unknown): WritingScope {
  const val = firstStr(raw)
  if (val === 'project') return 'project'
  if (val === 'team' && store.isManager.value) return 'team'
  return 'personal'
}

function parsePeriodQuery(raw: unknown): WritingPeriod {
  const val = firstStr(raw)
  if (
    val === 'day' ||
    val === 'week' ||
    val === 'month' ||
    val === 'quarter' ||
    val === 'year' ||
    val === 'custom'
  ) {
    return val
  }
  return 'week'
}

function parseStyleQuery(raw: unknown): WritingStyle {
  const val = firstStr(raw)
  if (val === 'formal' || val === 'brief' || val === 'detail' || val === 'review') {
    return val
  }
  return 'formal'
}

const todayIso = beijingTodayIso()
const [initY, initM] = todayIso.split('-').map(Number)
const initQ = (Math.floor(((initM || 1) - 1) / 3) + 1) as 1 | 2 | 3 | 4

// ==================== Scope × Period × Style State ====================
const scope = ref<WritingScope>(parseScopeQuery(route.query.scope))
const period = ref<WritingPeriod>(parsePeriodQuery(route.query.period))
const style = ref<WritingStyle>(parseStyleQuery(route.query.style))
const selectedProjectId = ref<number | null>(parsePositiveInt(route.query.project_id))

// Sub-controls for each period mode
const pickedDay = ref<string>(todayIso)
const weekMonday = ref<string>(mondayOfIsoDay(todayIso))
const monthYear = ref<number>(initY)
const monthNum = ref<number>(initM || 1)
const quarterYear = ref<number>(initY)
const quarterNum = ref<1 | 2 | 3 | 4>(initQ)
const annualYear = ref<number>(initY)
const customStart = ref<string>(shiftIsoDay(todayIso, -6))
const customEnd = ref<string>(todayIso)

function applyQueryDatesToControls(p: WritingPeriod, qStart: string, qEnd: string) {
  const s = normalizeIsoDay(qStart)
  const e = normalizeIsoDay(qEnd)
  if (!s && !e) return
  if (p === 'day') {
    pickedDay.value = s || e || beijingTodayIso()
  } else if (p === 'week') {
    weekMonday.value = mondayOfIsoDay(s || e || beijingTodayIso())
  } else if (p === 'month' && s) {
    const [y, m] = s.split('-').map(Number)
    if (y >= 2000 && m >= 1 && m <= 12) {
      monthYear.value = y
      monthNum.value = m
    }
  } else if (p === 'quarter' && s) {
    const [y, m] = s.split('-').map(Number)
    if (y >= 2000 && m >= 1 && m <= 12) {
      quarterYear.value = y
      quarterNum.value = (Math.floor((m - 1) / 3) + 1) as 1 | 2 | 3 | 4
    }
  } else if (p === 'year' && s) {
    const y = Number(s.slice(0, 4))
    if (y >= 2000) annualYear.value = y
  } else if (p === 'custom') {
    if (s) customStart.value = s
    if (e) customEnd.value = e
  }
}

applyQueryDatesToControls(
  period.value,
  firstStr(route.query.start_date),
  firstStr(route.query.end_date)
)

const yearChoices = computed<number[]>(() => {
  const curY = Number(beijingTodayIso().slice(0, 4)) || initY
  const minY = Math.min(2023, curY - 3, monthYear.value, quarterYear.value, annualYear.value)
  const maxY = Math.max(curY + 1, monthYear.value, quarterYear.value, annualYear.value)
  const list: number[] = []
  for (let y = maxY; y >= minY; y--) {
    list.push(y)
  }
  return list
})

const computedRange = computed<{ start: string; end: string; invalidReason: string }>(() => {
  switch (period.value) {
    case 'day': {
      const d = normalizeIsoDay(pickedDay.value)
      if (!d) return { start: '', end: '', invalidReason: '请选择日报日期' }
      return { start: d, end: d, invalidReason: '' }
    }
    case 'week': {
      const mon = mondayOfIsoDay(weekMonday.value)
      const sun = shiftIsoDay(mon, 6)
      return { start: mon, end: sun, invalidReason: '' }
    }
    case 'month': {
      const y = monthYear.value
      const m = monthNum.value
      const mm = String(m).padStart(2, '0')
      return {
        start: `${y}-${mm}-01`,
        end: lastDayOfMonth(y, m),
        invalidReason: ''
      }
    }
    case 'quarter': {
      return { ...quarterRange(quarterYear.value, quarterNum.value), invalidReason: '' }
    }
    case 'year': {
      const y = annualYear.value
      return {
        start: `${y}-01-01`,
        end: `${y}-12-31`,
        invalidReason: ''
      }
    }
    case 'custom': {
      const s = normalizeIsoDay(customStart.value)
      const e = normalizeIsoDay(customEnd.value)
      if (!s || !e) {
        return { start: s, end: e, invalidReason: '请完整选择自定义开始日期与结束日期' }
      }
      if (s > e) {
        return { start: s, end: e, invalidReason: '自定义开始日期不能晚于结束日期' }
      }
      return { start: s, end: e, invalidReason: '' }
    }
  }
})

// ==================== Project Options ====================
const projectOptions = ref<QuarterlyProjectOption[]>([])
const loadingProjects = ref(false)
const projectsLoaded = ref(false)

const { history, loadReportsList, clearHistory } = useSummaryHistory((reason) => {
  purgeAllWritingState(reason)
  syncRouteQuery()
})
const modelId = ref('')
const { config: modelConfig, load: loadModels, modelLabel, effectiveModelId, isUnavailable } = useModelPreferences()
const modelReady = computed(() => Boolean(modelConfig.value) && !isUnavailable(modelId.value))
const localModel = computed(() => effectiveModelId(modelId.value) === 'local')

function openHistory(item: SummaryHistoryItem) {
  if ('source' in item) {
    void router.push(quarterLocation(item.scope, item.project_id, item.year, item.quarter))
  } else if (item.id !== currentReport.value?.id) {
    void selectReport(item.id)
  }
}

// ==================== Active Report & Editable Document ====================
const currentReport = ref<WritingReportDetail | null>(null)
const loadingReportDetail = ref(false)
const previewArea = ref<HTMLElement | null>(null)
const retained = ref<{ key: string; reason: string } | null>(null)
const editableDoc = ref<WritingGenerateResponse | null>(null)
const previewWarnings = computed(() => writingWarnings(editableDoc.value))
const baselineSnapshot = ref<string>('')
const editedKeys = ref<Set<string>>(new Set())
const sectionUndoTexts = reactive<Record<string, string>>({})
const sectionCustomPrompts = reactive<Record<string, string>>({})
const pendingRequestId = ref<string>(makeRequestId())

// Generation / Action / Export state
const generating = ref(false)
const activeGenAction = ref<WritingAction | ''>('')
const activeGenSectionKey = ref<string>('')
const elapsedSeconds = ref(0)
const genError = ref('')
const actionBusy = ref<'' | 'save' | 'finalize' | 'revise' | 'delete' | 'convert' | 'export-docx' | 'export-md' | 'copy'>('')
const accessDeniedMessage = ref('')

// 409 Conflict Protection
const conflictState = reactive({
  active: false,
  message: '',
  resolving: false
})

// Modals
const finalizeModalOpen = ref(false)
const overwriteModalOpen = ref(false)
const overwriteEditedLabels = ref<string[]>([])
const dirtyExportModalKind = ref<'' | 'md' | 'docx'>('')
const discardModalOpen = ref(false)
const discardModalMessage = ref('')
let discardResolver: ((ok: boolean) => void) | null = null

const manualCopyOpen = ref(false)
const manualCopyContent = ref('')
const manualCopyRef = ref<HTMLTextAreaElement | null>(null)

// Lifecycle & AbortControllers
let viewAbort = new AbortController()
let projectsAbort: AbortController | null = null
let detailAbort: AbortController | null = null
let generateAbort: AbortController | null = null
let elapsedTimer: number | undefined
let projectsReqSeq = 0
let detailReqSeq = 0
let generateReqSeq = 0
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

function cloneDoc(doc: WritingGenerateResponse): WritingGenerateResponse {
  return {
    ...doc,
    sections: Array.isArray(doc.sections)
      ? doc.sections.map((s) => ({
          key: s.key,
          label: s.label,
          text: s.text ?? '',
          ...(s.source ? { source: s.source } : {})
        }))
      : [],
    project_rows: Array.isArray(doc.project_rows)
      ? doc.project_rows.map((r) => ({ ...r }))
      : undefined,
    metrics: Array.isArray(doc.metrics) ? doc.metrics.map((m) => ({ ...m })) : [],
    warnings: Array.isArray(doc.warnings) ? [...doc.warnings] : [],
    suggestions: Array.isArray(doc.suggestions) ? [...doc.suggestions] : [],
    citations: Array.isArray(doc.citations) ? doc.citations.map((c) => ({ ...c })) : []
  }
}

function serializeDocSnapshot(doc: WritingGenerateResponse | null): string {
  if (!doc) return ''
  return JSON.stringify({
    title: (doc.title || '').trim(),
    sections: (doc.sections || []).map((s) => ({
      key: s.key,
      text: (s.text || '').trim()
    }))
  })
}

const isAutoSceneReport = computed<boolean>(() => {
  return Boolean(currentReport.value && currentReport.value.scene !== 'summary')
})

const isFinalizedReport = computed<boolean>(() => {
  return Boolean(currentReport.value && currentReport.value.status === 'final')
})

const isEditable = computed<boolean>(() => {
  if (!editableDoc.value) return false
  if (currentReport.value === null) {
    return editableDoc.value.scene === 'summary' || !editableDoc.value.scene
  }
  return currentReport.value.scene === 'summary' && currentReport.value.status === 'draft'
})

const editingBody = ref(false)
const showEditor = computed(() => isEditable.value && editingBody.value)
const showStats = ref(false)

const isDirty = computed<boolean>(() => {
  if (!editableDoc.value || !isEditable.value) return false
  if (currentReport.value === null) {
    return editedKeys.value.size > 0 || serializeDocSnapshot(editableDoc.value) !== baselineSnapshot.value
  }
  return serializeDocSnapshot(editableDoc.value) !== baselineSnapshot.value
})

const hasUnsavedWorkToProtect = computed(() =>
  Boolean(store.state.user && isEditable.value && (conflictState.active || isDirty.value))
)

const generationActivity = computed(() => {
  const action = SECTION_ACTIONS.find((a) => a.value === activeGenAction.value)
  return action ? `正在${action.label}所选段落` : '正在生成内容'
})

function showPreview() {
  editingBody.value = false
  showStats.value = false
  void nextTick(() => focusPanel(previewArea.value))
}

async function openSectionEditor(secKey: string) {
  if (!isEditable.value) return
  editingBody.value = true
  await nextTick()
  const el = previewArea.value?.querySelector<HTMLTextAreaElement>(
    `textarea[data-section-key="${secKey}"]`
  )
  if (el) {
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    el.focus()
  }
}

const projectRows = computed<QuarterlyProjectRow[]>(() => {
  const rows = editableDoc.value?.project_rows
  return Array.isArray(rows) ? rows : []
})

const hasProjectRows = computed<boolean>(() => projectRows.value.length > 0)

// Critically disallow AI generate overwrite when viewing a finalized report or non-summary auto draft!
const canTriggerGenerate = computed<boolean>(() => {
  if (!modelReady.value || loadingReportDetail.value || !store.state.user || store.isPending.value) return false
  if (generating.value || Boolean(actionBusy.value)) return false
  if (isFinalizedReport.value || isAutoSceneReport.value) return false
  if (scope.value === 'team' && !store.isManager.value) return false
  if (scope.value === 'project' && (!selectedProjectId.value || !projectOptions.value.some(p => p.id === selectedProjectId.value))) return false
  if (computedRange.value.invalidReason || !computedRange.value.start || !computedRange.value.end) {
    return false
  }
  return true
})

const currentReturnPath = computed<string>(() => {
  const sp = new URLSearchParams()
  sp.set('scope', scope.value)
  sp.set('period', period.value)
  if (scope.value === 'project' && selectedProjectId.value) {
    sp.set('project_id', String(selectedProjectId.value))
  }
  if (computedRange.value.start) sp.set('start_date', computedRange.value.start)
  if (computedRange.value.end) sp.set('end_date', computedRange.value.end)
  if (currentReport.value?.id) sp.set('report_id', String(currentReport.value.id))
  return `/work-summaries?${sp.toString()}`
})

function stopElapsedTimer() {
  if (elapsedTimer !== undefined) {
    window.clearInterval(elapsedTimer)
    elapsedTimer = undefined
  }
  elapsedSeconds.value = 0
}

function startElapsedTimer() {
  stopElapsedTimer()
  elapsedTimer = window.setInterval(() => {
    elapsedSeconds.value += 1
  }, 1000)
}

function cancelGenerateRequest() {
  generateReqSeq += 1
  if (generateAbort) {
    generateAbort.abort()
    generateAbort = null
  }
  generating.value = false
  activeGenAction.value = ''
  activeGenSectionKey.value = ''
  stopElapsedTimer()
}

function abortAllRequests() {
  viewAbort.abort()
  projectsAbort?.abort()
  clearHistory()
  detailAbort?.abort()
  cancelGenerateRequest()
  resolveDiscardModal(false)
}

function clearWorkspaceDocState() {
  editingBody.value = false
  showStats.value = false
  retained.value = null
  currentReport.value = null
  editableDoc.value = null
  baselineSnapshot.value = ''
  editedKeys.value = new Set()
  for (const k of Object.keys(sectionUndoTexts)) delete sectionUndoTexts[k]
  for (const k of Object.keys(sectionCustomPrompts)) delete sectionCustomPrompts[k]
  conflictState.active = false
  conflictState.message = ''
  conflictState.resolving = false
  genError.value = ''
  finalizeModalOpen.value = false
  overwriteModalOpen.value = false
  overwriteEditedLabels.value = []
  dirtyExportModalKind.value = ''
  manualCopyOpen.value = false
  manualCopyContent.value = ''
}

function purgeAllWritingState(reasonMessage = '') {
  abortAllRequests()
  viewAbort = new AbortController()
  loadingProjects.value = false
  loadingReportDetail.value = false
  actionBusy.value = ''
  clearWorkspaceDocState()
  pendingRequestId.value = makeRequestId()
  accessDeniedMessage.value = reasonMessage
}

function confirmDiscardIfDirty(message: string): Promise<boolean> {
  if (!hasUnsavedWorkToProtect.value) {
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
  if (route.name !== 'work-summaries') return
  if (!store.isManager.value && scope.value === 'team') {
    scope.value = 'personal'
  }
  const nextQuery: Record<string, string> = {
    scope: scope.value,
    period: period.value
  }
  if (scope.value === 'project' && selectedProjectId.value) {
    nextQuery.project_id = String(selectedProjectId.value)
  }
  if (computedRange.value.start) nextQuery.start_date = computedRange.value.start
  if (computedRange.value.end) nextQuery.end_date = computedRange.value.end
  if (currentReport.value?.id) {
    nextQuery.report_id = String(currentReport.value.id)
  }

  const cur = route.query
  const same =
    firstStr(cur.scope) === nextQuery.scope &&
    firstStr(cur.period) === nextQuery.period &&
    firstStr(cur.project_id) === (nextQuery.project_id || '') &&
    firstStr(cur.start_date) === (nextQuery.start_date || '') &&
    firstStr(cur.end_date) === (nextQuery.end_date || '') &&
    firstStr(cur.report_id) === (nextQuery.report_id || '')
  if (same) return

  syncingQuery = true
  void router
    .replace({ query: nextQuery })
    .catch(() => {})
    .finally(() => {
      syncingQuery = false
    })
}

// ==================== Period & Scope Controls Handlers ====================
async function prepareNewSummary() {
  if (!await confirmDiscardIfDirty('当前有未保存的修改，切换后将放弃修改，确定继续？')) return false
  clearWorkspaceDocState()
  pendingRequestId.value = makeRequestId()
  accessDeniedMessage.value = ''
  return true
}

async function handleScopeChange(nextScope: WritingScope) {
  if (nextScope === 'team' && !store.isManager.value) return
  if (scope.value === nextScope) return
  if (period.value === 'quarter' && nextScope !== 'team') {
    await router.push(quarterLocation(nextScope, selectedProjectId.value, quarterYear.value, quarterNum.value))
    return
  }
  if (!await prepareNewSummary()) return
  scope.value = nextScope
  if (nextScope === 'project' && (!projectsLoaded.value || !selectedProjectId.value)) {
    await loadProjects(false)
  }
  syncRouteQuery()
}

async function handlePeriodChange(nextPeriod: WritingPeriod) {
  if (nextPeriod === 'quarter' && scope.value !== 'team') {
    await router.push(quarterLocation(scope.value, selectedProjectId.value, quarterYear.value, quarterNum.value))
    return
  }
  if (period.value === nextPeriod || !await prepareNewSummary()) return
  period.value = nextPeriod
  syncRouteQuery()
}

function stepDay(delta: number) {
  const base = normalizeIsoDay(pickedDay.value) || beijingTodayIso()
  pickedDay.value = shiftIsoDay(base, delta)
  syncRouteQuery()
}

function setToday() {
  pickedDay.value = beijingTodayIso()
  syncRouteQuery()
}

function onPickedDayUpdate(val: string) {
  pickedDay.value = normalizeIsoDay(val) || beijingTodayIso()
  syncRouteQuery()
}

function stepWeek(deltaWeeks: number) {
  weekMonday.value = shiftIsoDay(mondayOfIsoDay(weekMonday.value), deltaWeeks * 7)
  syncRouteQuery()
}

function setThisWeek() {
  weekMonday.value = mondayOfIsoDay(beijingTodayIso())
  syncRouteQuery()
}

function onWeekAnchorPicked(val: string) {
  if (!val) return
  weekMonday.value = mondayOfIsoDay(val)
  syncRouteQuery()
}

function stepMonth(delta: number) {
  let y = monthYear.value
  let m = monthNum.value + delta
  while (m < 1) {
    m += 12
    y -= 1
  }
  while (m > 12) {
    m -= 12
    y += 1
  }
  monthYear.value = y
  monthNum.value = m
  syncRouteQuery()
}

function setThisMonth() {
  const [y, m] = beijingTodayIso().split('-').map(Number)
  monthYear.value = y
  monthNum.value = m || 1
  syncRouteQuery()
}

function onCustomStartUpdate(val: string) {
  customStart.value = normalizeIsoDay(val)
  syncRouteQuery()
}

function onCustomEndUpdate(val: string) {
  customEnd.value = normalizeIsoDay(val)
  syncRouteQuery()
}

async function handleProjectChange(ev: Event) {
  const nextPid = Number((ev.target as HTMLSelectElement).value) || null
  if (nextPid === selectedProjectId.value) return
  if (!await prepareNewSummary()) {
    const select = ev.target as HTMLSelectElement
    select.value = String(selectedProjectId.value ?? '')
    return
  }
  selectedProjectId.value = nextPid
  syncRouteQuery()
}

async function startFreshSummaryWorkspace() {
  const ok = await confirmDiscardIfDirty('当前工作区有未保存的总结修改，开启「新建总结」将清空未保存内容，确定继续？')
  if (!ok) return
  cancelGenerateRequest()
  clearWorkspaceDocState()
  pendingRequestId.value = makeRequestId()
  accessDeniedMessage.value = ''
  syncRouteQuery()
}

// ==================== API Loaders: Projects & History List & Detail ====================
async function loadProjects(silent = false): Promise<QuarterlyProjectOption[]> {
  if (viewAbort.signal.aborted || !store.state.user || store.isPending.value) return []
  projectsAbort?.abort()
  const ctrl = new AbortController()
  projectsAbort = ctrl
  const seq = ++projectsReqSeq
  if (!silent) loadingProjects.value = true
  try {
    const list = await api.listQuarterlyProjects(ctrl.signal)
    if (seq !== projectsReqSeq || ctrl.signal.aborted) return projectOptions.value
    const valid = Array.isArray(list) ? list : []
    projectOptions.value = valid
    projectsLoaded.value = true
    if (scope.value === 'project') {
      const exists =
        selectedProjectId.value !== null && valid.some((p) => p.id === selectedProjectId.value)
      if (!exists) {
        if (
          selectedProjectId.value !== null &&
          editableDoc.value &&
          editableDoc.value.scope === 'project' &&
          editableDoc.value.project_id === selectedProjectId.value
        ) {
          clearWorkspaceDocState()
          store.toast('原选项目的访问权限已变更，已清理项目预览内容。', 'info')
        }
        const lost = selectedProjectId.value !== null
        selectedProjectId.value = lost ? null : valid[0]?.id ?? null
        if (lost) accessDeniedMessage.value = '原项目已不可访问，请重新选择项目。'
        if (!loadingReportDetail.value) syncRouteQuery()
      }
    }
    return valid
  } catch (err) {
    if (seq !== projectsReqSeq || ctrl.signal.aborted || isAbortError(err)) {
      return projectOptions.value
    }
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
      projectOptions.value = []
      projectsLoaded.value = true
      if (scope.value === 'project') {
        purgeAllWritingState(err.message || '当前账号无权读取项目列表')
      }
      return []
    }
    if (!silent) store.notifyError(err, '加载项目列表失败')
    return projectOptions.value
  } finally {
    if (seq === projectsReqSeq) loadingProjects.value = false
  }
}

function applyLoadedReportDetail(detail: WritingReportDetail, syncControls = true) {
  currentReport.value = detail
  retained.value = null
  const cloned = cloneDoc(detail.document)
  editableDoc.value = cloned
  if (syncControls || !isEditable.value) {
    editingBody.value = false
    showStats.value = false
  }
  baselineSnapshot.value = serializeDocSnapshot(cloned)
  editedKeys.value = new Set()
  for (const k of Object.keys(sectionUndoTexts)) delete sectionUndoTexts[k]
  conflictState.active = false
  conflictState.message = ''
  conflictState.resolving = false
  genError.value = ''
  accessDeniedMessage.value = ''

  if (syncControls && detail.scene === 'summary') {
    if (detail.scope === 'personal' || detail.scope === 'project' || (detail.scope === 'team' && store.isManager.value)) {
      scope.value = detail.scope
    }
    if (detail.scope === 'project' && detail.project_id) {
      selectedProjectId.value = detail.project_id
      if (!projectsLoaded.value) void loadProjects(true)
    }
    const p = parsePeriodQuery(detail.period)
    period.value = p
    applyQueryDatesToControls(p, detail.start_date, detail.end_date)
    if (
      detail.start_date &&
      detail.end_date &&
      (computedRange.value.start !== detail.start_date ||
        computedRange.value.end !== detail.end_date)
    ) {
      period.value = 'custom'
      customStart.value = detail.start_date
      customEnd.value = detail.end_date
    }
    if (
      detail.document.style === 'formal' ||
      detail.document.style === 'brief' ||
      detail.document.style === 'detail' ||
      detail.document.style === 'review'
    ) {
      style.value = detail.document.style
    }
  }
  syncRouteQuery()
}

async function selectReport(reportId: number, options?: { skipDirtyCheck?: boolean; silent?: boolean }) {
  if (viewAbort.signal.aborted || !store.state.user || store.isPending.value) return
  if (!options?.skipDirtyCheck && currentReport.value?.id !== reportId) {
    const ok = await confirmDiscardIfDirty('当前工作区有未保存的总结修改，切换报告将丢失未保存内容，确定切换？')
    if (!ok) return
  }
  cancelGenerateRequest()
  detailAbort?.abort()
  const ctrl = new AbortController()
  detailAbort = ctrl
  const seq = ++detailReqSeq
  if (!options?.silent) {
    loadingReportDetail.value = true
    genError.value = ''
  }
  try {
    const detail = await api.getWritingReport(reportId, ctrl.signal)
    if (seq !== detailReqSeq || ctrl.signal.aborted) return
    if (detail.scope === 'team' && !store.isManager.value) {
      purgeAllWritingState('当前账号无权查看团队汇总报告，内容已清空。')
      scope.value = 'personal'
      syncRouteQuery()
      return
    }
    applyLoadedReportDetail(detail, true)
  } catch (err) {
    if (seq !== detailReqSeq || ctrl.signal.aborted || isAbortError(err)) return
    if (isAccessLoss(err)) {
      purgeAllWritingState(err.message || '该总结报告无权访问或已不存在，工作区已清空')
      syncRouteQuery()
      void loadReportsList(true)
      return
    }
    store.notifyError(err, '读取总结报告详情失败')
  } finally {
    if (seq === detailReqSeq) loadingReportDetail.value = false
  }
}

// ==================== Generation & Per-Section Polish ====================
function contextGuardSignature(): string {
  const u = store.state.user
  const uid = u ? `${u.id}:${u.role}:${u.active ? 1 : 0}:${store.isManager.value ? 1 : 0}` : ''
  const repPart = currentReport.value ? `rep:${currentReport.value.id}:${currentReport.value.status}:${currentReport.value.scene}` : 'new'
  return `${uid}|${repPart}|${scope.value}|${selectedProjectId.value || 0}|${period.value}|${computedRange.value.start}|${computedRange.value.end}`
}

function buildGeneratePayload(
  action: WritingAction = 'generate',
  targetSection?: WritingSection,
  customInstruction?: string
): WritingGeneratePayload {
  const activeScope: WritingScope = scope.value
  const activeProjectId = activeScope === 'project' ? selectedProjectId.value : undefined
  const activeStart = computedRange.value.start
  const activeEnd = computedRange.value.end
  const activePeriod: WritingPeriod = period.value

  const payload: WritingGeneratePayload = {
    scene: 'summary',
    layout: targetSection ? editableDoc.value?.layout : 'projects',
    model_id: effectiveModelId(modelId.value),
    scope: activeScope,
    project_id: activeScope === 'project' ? activeProjectId : undefined,
    start_date: activeStart,
    end_date: activeEnd,
    period: activePeriod,
    style: style.value,
    action
  }
  if (targetSection) {
    payload.section = targetSection.key
    if (targetSection.text && targetSection.text.trim()) {
      payload.text = targetSection.text
    }
    const inst = (customInstruction || '').trim()
    if (inst) {
      payload.custom_instruction = inst.slice(0, 300)
    }
  }
  return payload
}

function requestFullGenerate() {
  // CRITICAL FINALIZED & AUTO-SCENE GUARD: never overwrite finalized or non-summary reports!
  if (isFinalizedReport.value || isAutoSceneReport.value || !canTriggerGenerate.value) {
    return
  }
  if (editableDoc.value && editedKeys.value.size > 0) {
    const labels = (editableDoc.value.sections || [])
      .filter((s) => editedKeys.value.has(s.key))
      .map((s) => s.label)
    overwriteEditedLabels.value = labels.length > 0 ? labels : ['已手改段落']
    overwriteModalOpen.value = true
    return
  }
  void executeFullGenerate(false)
}

function confirmGenerateSkipEdited() {
  overwriteModalOpen.value = false
  void executeFullGenerate(false)
}

function confirmGenerateOverwriteAll() {
  overwriteModalOpen.value = false
  void executeFullGenerate(true)
}

async function executeFullGenerate(forceOverwriteEdited: boolean) {
  if (isFinalizedReport.value || isAutoSceneReport.value || !canTriggerGenerate.value) return
  cancelGenerateRequest()
  const seq = ++generateReqSeq
  const guard = contextGuardSignature()
  const ctrl = new AbortController()
  generateAbort = ctrl

  generating.value = true
  retained.value = null
  activeGenAction.value = 'generate'
  activeGenSectionKey.value = ''
  genError.value = ''
  accessDeniedMessage.value = ''
  startElapsedTimer()

  const payload = buildGeneratePayload('generate')
  const atStart = new Map(editableDoc.value?.sections.map(sec => [sec.key, sec.text]))
  try {
    const res = await api.generateWritingPreview(payload, ctrl.signal)
    if (
      ctrl.signal.aborted ||
      seq !== generateReqSeq ||
      contextGuardSignature() !== guard ||
      isFinalizedReport.value ||
      isAutoSceneReport.value
    ) {
      return
    }

    const nextDoc = cloneDoc(res)
    const skippedLabels: string[] = []
    const allowOverwrite = forceOverwriteEdited && !(res.mode === 'local' && res.generation?.failure_detail)
    if (editableDoc.value && editedKeys.value.size > 0) {
      const prevMap = new Map(editableDoc.value.sections.map((s) => [s.key, s.text]))
      nextDoc.sections = nextDoc.sections.map((sec) => {
        const changedDuringRequest = atStart.get(sec.key) !== prevMap.get(sec.key)
        if ((!allowOverwrite || changedDuringRequest) && editedKeys.value.has(sec.key) && prevMap.has(sec.key)) {
          skippedLabels.push(sec.label)
          return { ...sec, text: prevMap.get(sec.key)! }
        }
        return sec
      })
      if (allowOverwrite) {
        editedKeys.value = new Set([...editedKeys.value].filter(key => atStart.get(key) !== prevMap.get(key)))
      }
    } else {
      editedKeys.value = new Set()
    }

    if (currentReport.value && (
      currentReport.value.start_date !== nextDoc.start_date || currentReport.value.end_date !== nextDoc.end_date ||
      currentReport.value.period !== nextDoc.period
    )) {
      // A new date range or period must never overwrite a report with another scope.
      currentReport.value = null
      pendingRequestId.value = makeRequestId()
      syncRouteQuery()
    }
    if (currentReport.value === null) {
      // Fresh unsaved preview gets a stable request_id until saved or reset
      if (!editableDoc.value) {
        pendingRequestId.value = makeRequestId()
      }
      baselineSnapshot.value = serializeDocSnapshot(nextDoc)
    } else if (currentReport.value.stale) {
      currentReport.value = {
        ...currentReport.value,
        stale: false
      }
    }

    editableDoc.value = nextDoc
    showPreview()
    const modeLabel = writingOrigin(nextDoc).label
    if (skippedLabels.length > 0) {
      store.toast(
        `已重新生成未手改段落（${modeLabel}），已自动保留手改段落：${skippedLabels.join('、')}。`,
        'success'
      )
    } else {
      store.toast(
        `${modeLabel} · 请核对内容后保存或定稿。`,
        'success'
      )
    }
  } catch (err) {
    if (ctrl.signal.aborted || seq !== generateReqSeq || isAbortError(err)) return
    if (err instanceof ApiError && err.status === 409) void loadModels(true)
    if (isAccessLoss(err)) {
      purgeAllWritingState(err.message || '当前账号无权生成该范围的工作总结，状态已清空')
      syncRouteQuery()
      return
    }
    genError.value = formatServiceError(err, '生成工作总结失败，请稍后重试')
  } finally {
    if (seq === generateReqSeq) {
      generating.value = false
      activeGenAction.value = ''
      activeGenSectionKey.value = ''
      stopElapsedTimer()
      generateAbort = null
    }
  }
}

async function handleSectionAction(
  sec: WritingSection,
  action: Exclude<WritingAction, 'generate'>,
  customInstruction?: string
) {
  if (!modelReady.value || localModel.value || !isEditable.value || !editableDoc.value || generating.value || Boolean(actionBusy.value)) {
    return
  }
  if (
    (editableDoc.value.start_date || '') !== computedRange.value.start ||
    (editableDoc.value.end_date || '') !== computedRange.value.end ||
    (editableDoc.value.scope || '') !== scope.value ||
    (scope.value === 'project' && (editableDoc.value.project_id ?? null) !== selectedProjectId.value)
  ) {
    store.toast('上方所选范围或统计日期已变化，请先重新生成整篇后再分段调整。', 'info')
    return
  }
  cancelGenerateRequest()
  const seq = ++generateReqSeq
  const guard = contextGuardSignature()
  const ctrl = new AbortController()
  generateAbort = ctrl

  generating.value = true
  retained.value = null
  activeGenAction.value = action
  activeGenSectionKey.value = sec.key
  genError.value = ''
  startElapsedTimer()

  const payload = buildGeneratePayload(action, sec, customInstruction)
  try {
    const res = await api.generateWritingPreview(payload, ctrl.signal)
    if (
      ctrl.signal.aborted ||
      seq !== generateReqSeq ||
      contextGuardSignature() !== guard ||
      !isEditable.value ||
      !editableDoc.value
    ) {
      return
    }
    if (
      (editableDoc.value.start_date || '') !== (res.start_date || '') ||
      (editableDoc.value.end_date || '') !== (res.end_date || '') ||
      editableDoc.value.digest.split('.')[0] !== res.digest.split('.')[0]
    ) {
      store.toast('统计周期或来源记录已变化，已保留原稿。请先重新生成整篇并核对。', 'info')
      return
    }
    if (res.mode !== 'local' && sec.text.trim() !== (payload.text || '').trim()) {
      retained.value = { key: sec.key, reason: '生成期间本段已手动修改，保留刚才编辑的内容。' }
      return
    }
    if (res.mode === 'local') {
      const warnings = writingWarnings(res)
      retained.value = { key: sec.key, reason: warnings[warnings.length - 1] || '未采用 AI 改写' }
      return
    }
    const incoming =
      (res.sections || []).find((s) => s.key === sec.key) ||
      (res.sections?.length === 1 ? res.sections[0] : null)
    const nextText = (incoming?.text ?? '').trim()
    if (!nextText) {
      store.toast(`「${sec.label}」未返回新文本，已保留原内容。`, 'info')
      return
    }
    sectionUndoTexts[sec.key] = sec.text ?? ''
    if (customInstruction) sectionCustomPrompts[sec.key] = ''
    const mergedSections = editableDoc.value.sections.map((s) =>
      s.key === sec.key
        ? {
            ...s,
            label: incoming?.label || s.label,
            text: nextText,
            ...(incoming?.source ? { source: incoming.source } : {})
          }
        : s
    )
    editableDoc.value = {
      ...cloneDoc(res),
      sections: mergedSections
    }

    const actLabel = SECTION_ACTIONS.find((a) => a.value === action)?.label || '处理'
    const modeLabel = writingOrigin(res).label
    store.toast(`已完成「${sec.label}」${actLabel}（${modeLabel}），核对后请保存草稿。`, 'success')
  } catch (err) {
    if (ctrl.signal.aborted || seq !== generateReqSeq || isAbortError(err)) return
    if (err instanceof ApiError && err.status === 409) void loadModels(true)
    if (isAccessLoss(err)) {
      purgeAllWritingState(err.message || '访问权限已变更，工作总结草稿已清空')
      syncRouteQuery()
      return
    }
    genError.value = formatServiceError(err, `「${sec.label}」处理失败，请稍后重试`)
  } finally {
    if (seq === generateReqSeq) {
      generating.value = false
      activeGenAction.value = ''
      activeGenSectionKey.value = ''
      stopElapsedTimer()
      generateAbort = null
    }
  }
}

function undoSectionAction(secKey: string) {
  if (!isEditable.value || !editableDoc.value) return
  if (!Object.prototype.hasOwnProperty.call(sectionUndoTexts, secKey)) return
  const prev = sectionUndoTexts[secKey]
  editableDoc.value.sections = editableDoc.value.sections.map((s) =>
    s.key === secKey ? { ...s, text: prev } : s
  )
  delete sectionUndoTexts[secKey]
  store.toast('已撤回该段落刚才生成的变更。', 'success')
}

function onSectionManualInput(secKey: string) {
  if (!isEditable.value) return
  const next = new Set(editedKeys.value)
  next.add(secKey)
  editedKeys.value = next
}

// ==================== Persistence: Save, Finalize, Revise & 409 Conflict ====================
function buildDocumentForSave(): WritingGenerateResponse | null {
  if (!editableDoc.value) return null
  for (const sec of editableDoc.value.sections) {
    if (!(sec.text || '').trim()) {
      store.toast(`「${sec.label}」内容不能为空，请补充后再保存。`, 'error')
      return null
    }
  }
  const doc = cloneDoc(editableDoc.value)
  doc.sections = doc.sections.map((s) => ({
    ...s,
    text: (s.text || '').trim()
  }))
  return doc
}

async function handleSaveDraft(): Promise<WritingReportDetail | null> {
  if (!isEditable.value || !editableDoc.value || Boolean(actionBusy.value) || generating.value) {
    return null
  }
  const docToSave = buildDocumentForSave()
  if (!docToSave) return null

  const { signal } = viewAbort
  actionBusy.value = 'save'
  try {
    let saved: WritingReportDetail
    if (currentReport.value === null) {
      saved = await api.createWritingReport({
        document: docToSave,
        request_id: pendingRequestId.value
      })
      // Regenerate request_id immediately after successful creation
      pendingRequestId.value = makeRequestId()
    } else {
      saved = await api.mutateWritingReport(currentReport.value.id, {
        version: currentReport.value.version,
        action: 'save',
        document: docToSave
      })
    }
    if (signal.aborted) return null
    applyLoadedReportDetail(saved, false)
    store.toast('工作总结草稿已保存。', 'success')
    void loadReportsList(true)
    store.emitLiveSync('writing')
    return saved
  } catch (err) {
    if (signal.aborted) return null
    handlePersistenceError(err, '保存工作总结草稿失败')
    return null
  } finally {
    if (!signal.aborted && actionBusy.value === 'save') {
      actionBusy.value = ''
    }
  }
}

function requestFinalize() {
  if (!isEditable.value || !editableDoc.value || Boolean(actionBusy.value) || generating.value) {
    return
  }
  if (currentReport.value?.stale) {
    store.toast('底层业务数据已有更新（滞后），可继续保存个人手改，请先点击「重新生成」核对后再确认定稿。', 'info')
    return
  }
  if (!buildDocumentForSave()) return
  finalizeModalOpen.value = true
}

async function confirmFinalize() {
  if (!isEditable.value || !editableDoc.value || Boolean(actionBusy.value) || generating.value) {
    return
  }
  const docToSave = buildDocumentForSave()
  if (!docToSave) {
    finalizeModalOpen.value = false
    return
  }

  const { signal } = viewAbort
  actionBusy.value = 'finalize'
  try {
    let baseReport = currentReport.value
    if (baseReport === null) {
      const created = await api.createWritingReport({
        document: docToSave,
        request_id: pendingRequestId.value
      })
      pendingRequestId.value = makeRequestId()
      if (signal.aborted) return
      currentReport.value = created
      baseReport = created
    }
    const finalized = await api.mutateWritingReport(baseReport.id, {
      version: baseReport.version,
      action: 'finalize',
      document: docToSave
    })
    if (signal.aborted) return
    finalizeModalOpen.value = false
    applyLoadedReportDetail(finalized, false)
    store.toast('工作总结已确认定稿。后续如需补充或调整，可点击「另建修订草稿」。', 'success')
    void loadReportsList(true)
    store.emitLiveSync('writing')
  } catch (err) {
    if (signal.aborted) return
    finalizeModalOpen.value = false
    handlePersistenceError(err, '确认定稿失败')
    void loadReportsList(true)
  } finally {
    if (!signal.aborted && actionBusy.value === 'finalize') {
      actionBusy.value = ''
    }
  }
}

async function handleReviseFromFinal() {
  if (
    !currentReport.value ||
    currentReport.value.scene !== 'summary' ||
    currentReport.value.status !== 'final' ||
    Boolean(actionBusy.value)
  ) {
    return
  }
  const { signal } = viewAbort
  actionBusy.value = 'revise'
  try {
    const newDraft = await api.mutateWritingReport(currentReport.value.id, {
      version: currentReport.value.version,
      action: 'revise'
    })
    if (signal.aborted) return
    applyLoadedReportDetail(newDraft, true)
    editingBody.value = true
    await loadReportsList(true)
    store.toast('已基于原定稿另建修订草稿（原定稿已保留在历史列表中），现在可自由编辑或润色。', 'success')
    store.emitLiveSync('writing')
  } catch (err) {
    if (signal.aborted) return
    handlePersistenceError(err, '另建修订草稿失败')
  } finally {
    if (!signal.aborted && actionBusy.value === 'revise') {
      actionBusy.value = ''
    }
  }
}

async function handleDeleteReport(item: WritingReportListItem) {
  if (item.status !== 'draft' || Boolean(actionBusy.value) || generating.value) return
  if (!window.confirm(`确定删除草稿「${item.title || '未命名工作总结'}」吗？删除后无法恢复。`)) {
    return
  }
  const { signal } = viewAbort
  actionBusy.value = 'delete'
  try {
    await api.mutateWritingReport(item.id, {
      version: item.version,
      action: 'delete'
    })
    if (signal.aborted) return
    if (currentReport.value?.id === item.id) {
      clearWorkspaceDocState()
      pendingRequestId.value = makeRequestId()
      syncRouteQuery()
    }
    await loadReportsList(true)
    store.toast('草稿已删除', 'success')
    store.emitLiveSync('writing')
  } catch (err) {
    if (signal.aborted) return
    handlePersistenceError(err, '删除草稿失败')
  } finally {
    if (!signal.aborted && actionBusy.value === 'delete') {
      actionBusy.value = ''
    }
  }
}

async function handleConvertAutoDraft() {
  if (!currentReport.value || currentReport.value.scene === 'summary' || Boolean(actionBusy.value) || generating.value) {
    return
  }
  const { signal } = viewAbort
  actionBusy.value = 'convert'
  try {
    const converted = await api.mutateWritingReport(currentReport.value.id, {
      version: currentReport.value.version,
      action: 'convert'
    })
    if (signal.aborted) return
    applyLoadedReportDetail(converted, true)
    editingBody.value = true
    await loadReportsList(true)
    store.toast('已转为可编辑的工作总结草稿，现在可直接修改或定稿。', 'success')
    store.emitLiveSync('writing')
  } catch (err) {
    if (signal.aborted) return
    handlePersistenceError(err, '转换草稿失败')
  } finally {
    if (!signal.aborted && actionBusy.value === 'convert') {
      actionBusy.value = ''
    }
  }
}

function handlePersistenceError(err: unknown, fallback: string) {
  if (isAccessLoss(err)) {
    purgeAllWritingState(err.message || '操作权限已变更或记录不存在，工作区已清空')
    syncRouteQuery()
    store.toast(err.message || '权限已变更，请重新核对访问范围', 'error')
    return
  }
  if (err instanceof ApiError && err.status === 409) {
    // Strictly preserve local editableDoc in memory on 409!
    conflictState.active = true
    conflictState.message =
      err.message ||
      '该工作总结已被其他窗口更新，您的本地修改已完整保留在编辑器中，请选择同步基准或先复制备份。'
    store.toast('检测到版本冲突（409），您的本地修改已完整保留。', 'info')
    return
  }
  if (isServiceOrNetworkError(err)) {
    const msg = formatServiceError(err, fallback)
    store.toast(msg, 'error')
    return
  }
  store.notifyError(err, fallback)
}

async function rebaseConflictKeepLocalEdits() {
  if (!currentReport.value || !editableDoc.value || conflictState.resolving) return
  const { signal } = viewAbort
  conflictState.resolving = true
  try {
    const latest = await api.getWritingReport(currentReport.value.id, signal)
    if (signal.aborted) return
    if (latest.status === 'final') {
      // Server version was finalized in another window: preserve user's local edits by creating a revision draft and placing local edits on top!
      const localCopy = cloneDoc(editableDoc.value)
      const revDraft = await api.mutateWritingReport(latest.id, {
        version: latest.version,
        action: 'revise'
      })
      if (signal.aborted) return
      const localSecMap = new Map(localCopy.sections.map((s) => [s.key, s.text]))
      currentReport.value = revDraft
      editableDoc.value = {
        ...cloneDoc(revDraft.document),
        sections: (revDraft.document.sections || []).map((s) =>
          localSecMap.has(s.key) ? { ...s, text: localSecMap.get(s.key)! } : { ...s }
        )
      }
      baselineSnapshot.value = serializeDocSnapshot(revDraft.document)
      conflictState.active = false
      conflictState.message = ''
      syncRouteQuery()
      void loadReportsList(true)
      store.toast('原稿已定稿。修改已保留在新修订稿中，请核对后保存。', 'success')
      return
    }
    currentReport.value = latest
    baselineSnapshot.value = serializeDocSnapshot(latest.document)
    conflictState.active = false
    conflictState.message = ''
    store.toast('已同步服务端最新版本号并保留您的本地编辑内容，核对后可点击「保存草稿」。', 'success')
  } catch (err) {
    if (signal.aborted) return
    if (isAccessLoss(err)) {
      purgeAllWritingState(err.message || '访问权限已变更或报告不存在，内容已清空')
      syncRouteQuery()
      return
    }
    store.notifyError(err, '同步服务端最新版本失败，本地修改仍已保留')
  } finally {
    if (!signal.aborted) conflictState.resolving = false
  }
}

async function reloadLatestDiscardLocalConflict() {
  if (!currentReport.value || conflictState.resolving) return
  const { signal } = viewAbort
  conflictState.resolving = true
  try {
    const latest = await api.getWritingReport(currentReport.value.id, signal)
    if (signal.aborted) return
    applyLoadedReportDetail(latest, true)
    void loadReportsList(true)
    store.toast('已加载服务端最新版本。', 'success')
  } catch (err) {
    if (signal.aborted) return
    if (isAccessLoss(err)) {
      purgeAllWritingState(err.message || '访问权限已变更或报告不存在，内容已清空')
      syncRouteQuery()
      return
    }
    store.notifyError(err, '读取服务端最新版本失败')
  } finally {
    if (!signal.aborted) conflictState.resolving = false
  }
}

// ==================== Exports (.docx & .md) & Copy with Live Auth Verification ====================
function sanitizeFileName(raw: string): string {
  return (raw || '工作总结').replace(/[\\/:*?"<>|]/g, '-').replace(/\s+/g, ' ').trim() || '工作总结'
}

function parseContentDispositionFilename(header: string | null): string {
  if (!header) return ''
  const utf8Match = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(header)
  if (utf8Match?.[1]) {
    try {
      return decodeURIComponent(utf8Match[1].trim())
    } catch {
      // fall through
    }
  }
  const plainMatch = /filename\s*=\s*"([^"]+)"/i.exec(header) || /filename\s*=\s*([^;]+)/i.exec(header)
  if (plainMatch?.[1]) {
    return plainMatch[1].trim().replace(/^["']|["']$/g, '')
  }
  return ''
}

function buildMarkdownFromDoc(
  doc: WritingGenerateResponse,
  meta?: { status?: 'draft' | 'final'; scene?: string }
): string {
  const title = (doc.title || '工作总结').trim()
  const statusText =
    meta?.scene && meta.scene !== 'summary'
      ? `自动草稿（${sceneLabel(meta.scene)}）`
      : meta?.status === 'final'
        ? '已定稿'
        : '草稿'
  const rangeStr =
    doc.start_date && doc.end_date
      ? doc.start_date === doc.end_date
        ? doc.start_date
        : `${doc.start_date} ~ ${doc.end_date}`
      : ''
  const lines: string[] = [`# ${title}`]
  const metaParts: string[] = [
    `范围：${scopeLabel(doc.scope)}`,
    ...(rangeStr ? [`统计区间：${rangeStr}`] : []),
    ...(doc.as_of ? [`截至：${doc.as_of}`] : []),
    `状态：${statusText}`
  ]
  lines.push(`> ${metaParts.join(' · ')}`)

  if (Array.isArray(doc.metrics) && doc.metrics.length > 0) {
    lines.push(
      `> 核心指标：${doc.metrics.map((m) => `${m.label} ${m.value}`).join(' ｜ ')}`
    )
  }

  if (!doc.layout) appendProjectBreakdown(lines, doc.project_rows)

  const sections = (doc.sections || []).filter(sec => !doc.layout || sec.text.trim() !== '暂无可核实记录。')
  sections.forEach((sec, idx) => {
    const prefix = CN_NUMS[idx] ? `${CN_NUMS[idx]}、` : `${idx + 1}、`
    lines.push(`## ${prefix}${sec.label}\n\n${formatStructuredTextForMarkdown(sec.text)}`)
  })
  if (doc.layout) appendProjectBreakdown(lines, doc.project_rows)

  if (Array.isArray(doc.suggestions) && doc.suggestions.length > 0) {
    lines.push(
      `## 建议（待确认）\n\n${doc.suggestions.map((s) => `- ${s}`).join('\n')}`
    )
  }

  if (Array.isArray(doc.warnings) && doc.warnings.length > 0) {
    for (const w of doc.warnings) {
      lines.push(`> 统计说明：${w}`)
    }
  }

  return lines.join('\n\n') + '\n'
}

async function verifyLiveAccessBeforeOutflow(
  signal: AbortSignal
): Promise<WritingReportDetail | true | null> {
  if (!store.state.user || store.isPending.value) {
    purgeAllWritingState('登录状态已失效，已清空总结内容。')
    return null
  }
  if (
    (currentReport.value?.scope === 'team' || editableDoc.value?.scope === 'team') &&
    !store.isManager.value
  ) {
    purgeAllWritingState('当前账号无团队汇总权限，内容已清空。')
    scope.value = 'personal'
    syncRouteQuery()
    return null
  }

  try {
    if (currentReport.value?.id) {
      // Contract: MUST live GET /api/writing/reports/<id> right before Markdown export / copy
      const fresh = await api.getWritingReport(currentReport.value.id, signal)
      if (signal.aborted) return null
      if (fresh.scope === 'team' && !store.isManager.value) {
        purgeAllWritingState('当前账号无团队汇总权限，内容已清空。')
        scope.value = 'personal'
        syncRouteQuery()
        return null
      }
      return fresh
    }

    // A session in another tab can change while the local store still has the old account.
    const targetPid =
      editableDoc.value?.scope === 'project'
        ? editableDoc.value.project_id || selectedProjectId.value
        : null
    if (targetPid) {
      const access = await api.checkQuarterlyAccess(targetPid, signal)
      if (access.viewer !== store.state.user?.id) {
        throw new ApiError('当前登录账号已变化，请刷新页面后重试。', 403)
      }
    } else {
      await api.verifyWritingViewer(store.state.user, signal)
    }
    if (signal.aborted) return null
    return true
  } catch (err) {
    if (signal.aborted || isAbortError(err)) return null
    if (isAccessLoss(err)) {
      purgeAllWritingState(err.message || '访问权限已收回或记录不存在，内容已清空并中止导出')
      syncRouteQuery()
      store.toast(err.message || '无权导出或复制该工作总结', 'error')
      return null
    }
    store.notifyError(err, '实时校验访问权限失败，已取消操作')
    return null
  }
}

async function writeTextToClipboardWithFallback(text: string, successMsg: string) {
  const { signal } = viewAbort
  if (typeof navigator !== 'undefined' && typeof navigator.clipboard?.writeText === 'function') {
    try {
      await navigator.clipboard.writeText(text)
      if (!signal.aborted) {
        store.toast(successMsg, 'success')
      }
      return
    } catch {
      if (signal.aborted) return
    }
  }
  if (copyViaExecCommand(text)) {
    store.toast(successMsg, 'success')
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

async function handleCopyFullText(content: 'body' | 'full' | 'conflict') {
  if (!editableDoc.value || Boolean(actionBusy.value)) return
  const { signal } = viewAbort
  if (content !== 'conflict') {
    actionBusy.value = 'copy'
    try {
      const verified = await verifyLiveAccessBeforeOutflow(signal)
      if (!verified || signal.aborted || !editableDoc.value) return
      const docForCopy =
        typeof verified === 'object' && !isDirty.value ? verified.document : editableDoc.value
      if (content === 'body') {
        const body = buildWritingBodyText(docForCopy)
        if (!body) return store.toast('暂无可复制的正文', 'info')
        await writeTextToClipboardWithFallback(body, '已复制正文')
        return
      }
      const text = buildMarkdownFromDoc(docForCopy, {
        status: currentReport.value?.status,
        scene: currentReport.value?.scene || editableDoc.value.scene
      })
      await writeTextToClipboardWithFallback(text, '已复制工作总结全文')
    } finally {
      if (!signal.aborted && actionBusy.value === 'copy') actionBusy.value = ''
    }
    return
  }
  // Verify ownership and access even when preserving a conflicting local edit.
  actionBusy.value = 'copy'
  try {
    const verified = await verifyLiveAccessBeforeOutflow(signal)
    if (!verified || signal.aborted || !editableDoc.value) return
    const text = buildMarkdownFromDoc(editableDoc.value, {
      status: currentReport.value?.status,
      scene: 'summary'
    })
    await writeTextToClipboardWithFallback(text, '已复制本地冲突草稿全文到剪贴板')
  } catch (err) {
    if (signal.aborted) return
    if (isAccessLoss(err)) {
      purgeAllWritingState(err.message || '登录或访问权限已失效，内容已清空')
      syncRouteQuery()
      return
    }
    store.notifyError(err, '校验登录状态失败，已取消复制')
  } finally {
    if (!signal.aborted && actionBusy.value === 'copy') actionBusy.value = ''
  }
}

async function handleCopySection(sec: WritingSection) {
  if (!editableDoc.value || Boolean(actionBusy.value)) return
  const { signal } = viewAbort
  actionBusy.value = 'copy'
  try {
    const verified = await verifyLiveAccessBeforeOutflow(signal)
    if (!verified || signal.aborted || !editableDoc.value) return
    let body = sec.text || ''
    if (typeof verified === 'object' && !isDirty.value) {
      const freshSec = (verified.document.sections || []).find((s) => s.key === sec.key)
      if (freshSec) body = freshSec.text || ''
    }
    await writeTextToClipboardWithFallback(
      `## ${sec.label}\n\n${formatStructuredTextForMarkdown(body)}`,
      `已复制「${sec.label}」`
    )
  } finally {
    if (!signal.aborted && actionBusy.value === 'copy') actionBusy.value = ''
  }
}

async function handleCopySuggestions() {
  if (!editableDoc.value?.suggestions?.length || Boolean(actionBusy.value)) return
  const { signal } = viewAbort
  actionBusy.value = 'copy'
  try {
    const verified = await verifyLiveAccessBeforeOutflow(signal)
    if (!verified || signal.aborted || !editableDoc.value) return
    const list =
      typeof verified === 'object' && !isDirty.value
        ? verified.document.suggestions || []
        : editableDoc.value.suggestions
    await writeTextToClipboardWithFallback(
      list.map((s) => `- ${s}`).join('\n'),
      '已复制建议列表'
    )
  } finally {
    if (!signal.aborted && actionBusy.value === 'copy') actionBusy.value = ''
  }
}

function downloadMarkdownBlob(md: string, title: string) {
  const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${sanitizeFileName(title)}.md`
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

async function handleExportMarkdownClick() {
  if (!editableDoc.value || Boolean(actionBusy.value) || generating.value) return
  if (currentReport.value?.id && isDirty.value && isEditable.value) {
    dirtyExportModalKind.value = 'md'
    return
  }
  await executeExportMarkdown(false)
}

async function handleExportDocxClick() {
  if (!editableDoc.value || Boolean(actionBusy.value) || generating.value) return
  if (!currentReport.value?.id) {
    const saved = await handleSaveDraft()
    if (!saved) return
    await executeExportDocx(saved.id, saved.title)
    return
  }
  if (isDirty.value && isEditable.value) {
    dirtyExportModalKind.value = 'docx'
    return
  }
  await executeExportDocx(currentReport.value.id, currentReport.value.title || editableDoc.value.title || '工作总结')
}

async function saveThenExportDirty() {
  const kind = dirtyExportModalKind.value
  dirtyExportModalKind.value = ''
  const saved = await handleSaveDraft()
  if (!saved) return
  if (kind === 'docx') {
    await executeExportDocx(saved.id, saved.title)
  } else {
    await executeExportMarkdown(false)
  }
}

async function exportSavedServerOnly() {
  const kind = dirtyExportModalKind.value
  dirtyExportModalKind.value = ''
  if (kind === 'docx') {
    if (currentReport.value?.id) {
      await executeExportDocx(
        currentReport.value.id,
        currentReport.value.title || editableDoc.value?.title || '工作总结'
      )
    }
  } else {
    await executeExportMarkdown(true)
  }
}

async function executeExportMarkdown(keepLocalDirtyBuffer: boolean) {
  if (!editableDoc.value || Boolean(actionBusy.value)) return
  const { signal } = viewAbort
  actionBusy.value = 'export-md'
  try {
    const verified = await verifyLiveAccessBeforeOutflow(signal)
    if (!verified || signal.aborted || !editableDoc.value) return
    if (typeof verified === 'object') {
      if (!keepLocalDirtyBuffer && !isDirty.value) {
        applyLoadedReportDetail(verified, false)
      }
      const md = buildMarkdownFromDoc(verified.document, {
        status: verified.status,
        scene: verified.scene
      })
      downloadMarkdownBlob(md, verified.document.title || verified.title)
      store.toast('已导出 Markdown (.md)', 'success')
    } else {
      const md = buildMarkdownFromDoc(editableDoc.value, {
        status: 'draft',
        scene: editableDoc.value.scene || 'summary'
      })
      downloadMarkdownBlob(md, editableDoc.value.title)
      store.toast('已导出 Markdown (.md)', 'success')
    }
  } finally {
    if (!signal.aborted && actionBusy.value === 'export-md') actionBusy.value = ''
  }
}

async function executeExportDocx(reportId: number, fallbackTitle: string) {
  if (!reportId || Boolean(actionBusy.value) || generating.value) return
  const { signal } = viewAbort
  actionBusy.value = 'export-docx'
  try {
    const res = await fetch(api.writingReportExportUrl(reportId), {
      credentials: 'same-origin',
      cache: 'no-store',
      signal
    })
    if (signal.aborted) return
    if (!res.ok) {
      if (res.status === 401 || res.status === 403) {
        clearListReads()
      }
      if (res.status === 401) {
        purgeAllWritingState('登录状态已失效，已清空总结内容并取消下载。')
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
        // non-JSON response
      }
      if (signal.aborted) return
      if (res.status === 403 || res.status === 404) {
        purgeAllWritingState(errMsg || '无权导出或该总结已不存在，工作区已清空')
        syncRouteQuery()
        store.toast(errMsg || '无权导出该工作总结', 'error')
        return
      }
      store.notifyError(new ApiError(errMsg, res.status, parsed))
      return
    }

    const blob = await res.blob()
    if (signal.aborted) return
    const cdName = parseContentDispositionFilename(res.headers.get('Content-Disposition'))
    const downloadName = cdName || `${sanitizeFileName(fallbackTitle)}.docx`
    const blobUrl = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = blobUrl
    a.download = downloadName
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(blobUrl)
    store.toast(
      isDirty.value
        ? '已导出已保存版本的 Word (.docx)'
        : '已导出 Word (.docx)',
      'success'
    )
  } catch (err) {
    if (!signal.aborted && !isAbortError(err)) {
      store.notifyError(err, '导出工作总结 Word 失败')
    }
  } finally {
    if (!signal.aborted && actionBusy.value === 'export-docx') actionBusy.value = ''
  }
}

function openCitation(cit: WritingCitation) {
  if (!cit.route || !cit.route.startsWith('/') || cit.route.startsWith('//')) return
  void router.push(cit.route)
}

// ==================== Route Query, Resume, Session & LiveSync Watchers ====================
watch(
  () => route.query,
  async (q) => {
    if (syncingQuery || route.name !== 'work-summaries') return
    const nextReportId = parsePositiveInt(q.report_id)
    if (nextReportId && nextReportId !== currentReport.value?.id) {
      if (hasUnsavedWorkToProtect.value) {
        syncRouteQuery()
        return
      }
      await selectReport(nextReportId, { skipDirtyCheck: true })
      return
    }
    if (!nextReportId && currentReport.value !== null) {
      if (hasUnsavedWorkToProtect.value) {
        syncRouteQuery()
        return
      }
      clearWorkspaceDocState()
      pendingRequestId.value = makeRequestId()
    }
    const nextScope = parseScopeQuery(q.scope)
    const nextPeriod = parsePeriodQuery(q.period)
    const nextPid = parsePositiveInt(q.project_id)
    scope.value = nextScope
    period.value = nextPeriod
    if (nextScope === 'project') {
      selectedProjectId.value = nextPid
      if (!projectsLoaded.value || !projectOptions.value.some(p => p.id === nextPid)) void loadProjects(true)
    }
    applyQueryDatesToControls(nextPeriod, firstStr(q.start_date), firstStr(q.end_date))
  }
)

watch(
  () =>
    [
      store.state.user?.id || '',
      store.state.user?.role || '',
      Boolean(store.state.user?.active),
      store.isManager.value
    ] as const,
  ([nextId, nextRole, nextActive, nextIsMgr], [prevId, prevRole, prevActive, prevIsMgr]) => {
    if (
      nextId !== prevId ||
      nextRole !== prevRole ||
      nextActive !== prevActive ||
      nextIsMgr !== prevIsMgr
    ) {
      modelId.value = ''
      projectOptions.value = []
      projectsLoaded.value = false
      if (!nextIsMgr) {
        if (scope.value === 'team') scope.value = 'personal'
      }
      if (nextId !== prevId || nextRole === 'pending' || !nextActive) {
        selectedProjectId.value = null
      }
      purgeAllWritingState(
        nextId && nextId !== prevId ? '账号身份已切换，原工作总结数据已清空。' : ''
      )
      if (nextId && nextRole !== 'pending' && nextActive) {
        accessDeniedMessage.value = ''
        syncRouteQuery()
        void loadReportsList(false)
        if (scope.value === 'project') void loadProjects(true)
      }
    }
  },
  { flush: 'sync' }
)

let lastResumeAt = 0
let resumeRunning = false

async function reverifyOnResume(force = false) {
  const { signal } = viewAbort
  if (signal.aborted || resumeRunning) return
  const now = Date.now()
  if (!force && now - lastResumeAt < 800) return
  lastResumeAt = now

  if (!store.state.user || store.isPending.value) {
    purgeAllWritingState('')
    return
  }
  if (!store.isManager.value && (scope.value === 'team' || currentReport.value?.scope === 'team' || editableDoc.value?.scope === 'team')) {
    scope.value = 'personal'
    purgeAllWritingState('当前账号角色已变更，团队汇总内容已清空。')
    syncRouteQuery()
    void loadReportsList(true)
    return
  }

  resumeRunning = true
  try {
    if (scope.value === 'project') {
      await loadProjects(true)
      if (signal.aborted) return
    }
    const list = await loadReportsList(true)
    if (signal.aborted || list === null) return

    if (currentReport.value?.id) {
      const fresh = await api.getWritingReport(currentReport.value.id, signal)
      if (signal.aborted) return
      if (!isDirty.value && !conflictState.active) {
        applyLoadedReportDetail(fresh, false)
      } else {
        // Keep user's unsaved edits intact, only update stale indicator
        currentReport.value = {
          ...currentReport.value,
          stale: fresh.stale
        }
      }
    }
  } catch (err) {
    if (signal.aborted || isAbortError(err)) return
    if (isAccessLoss(err)) {
      purgeAllWritingState(err.message || '访问权限已变更或报告不存在，工作区内容已清空')
      syncRouteQuery()
      void loadReportsList(true)
    }
  } finally {
    if (!signal.aborted) resumeRunning = false
  }
}

function onWindowFocus() {
  void reverifyOnResume(false)
}

function onVisibilityChange() {
  if (document.visibilityState === 'visible') {
    void reverifyOnResume(false)
  }
}

function onPageShow(ev: PageTransitionEvent) {
  void reverifyOnResume(Boolean(ev.persisted))
}

function onSessionUnauthorized() {
  purgeAllWritingState('登录状态已失效，工作总结数据已清空。')
}

function onBeforeUnload(e: BeforeUnloadEvent) {
  if (hasUnsavedWorkToProtect.value) {
    e.preventDefault()
    e.returnValue = ''
  }
}

onBeforeRouteLeave(async () => {
  if (!hasUnsavedWorkToProtect.value) return true
  return confirmDiscardIfDirty('当前有未保存的工作总结修改，离开页面将丢失未保存内容，确定离开？')
})

let offLiveSync: (() => void) | null = null

onMounted(async () => {
  window.addEventListener(sessionUnauthorizedEvent, onSessionUnauthorized)
  window.addEventListener('focus', onWindowFocus)
  document.addEventListener('visibilitychange', onVisibilityChange)
  window.addEventListener('pageshow', onPageShow)
  window.addEventListener('beforeunload', onBeforeUnload)

  const initialReportId = parsePositiveInt(route.query.report_id)
  if (!initialReportId) {
    syncRouteQuery()
  }

  if (!initialReportId && scope.value === 'project') void loadProjects(false)
  void loadReportsList(false)
  if (initialReportId) void selectReport(initialReportId, { skipDirtyCheck: true })

  offLiveSync = store.onLiveSync((ev) => {
    if (viewAbort.signal.aborted) return
    if (ev.kind === 'quarterly') {
      void loadReportsList(true)
    }
    if (ev.kind === 'catalog' || ev.kind === 'project') {
      void loadReportsList(true)
      if (scope.value === 'project') {
        void loadProjects(true)
      }
      return
    }
    if (ev.kind === 'writing') {
      void loadReportsList(true)
      if (currentReport.value?.id) {
        if (isDirty.value) {
          store.toast('另一窗口刚更新了工作总结，保存时将校验版本并保护您的本地草稿。', 'info')
        } else {
          void selectReport(currentReport.value.id, { skipDirtyCheck: true, silent: true })
        }
      }
    }
  })
})

onBeforeUnmount(() => {
  window.removeEventListener(sessionUnauthorizedEvent, onSessionUnauthorized)
  window.removeEventListener('focus', onWindowFocus)
  document.removeEventListener('visibilitychange', onVisibilityChange)
  window.removeEventListener('pageshow', onPageShow)
  window.removeEventListener('beforeunload', onBeforeUnload)
  abortAllRequests()
  if (offLiveSync) offLiveSync()
})
</script>

<template>
  <SummaryWorkspace
    :scope="scope" :period="period" :projects="projectOptions" :project-id="selectedProjectId"
    :busy="generating || Boolean(actionBusy) || loadingReportDetail" :loading-projects="loadingProjects"
    :history="history" :current="currentReport ? 'report:' + currentReport.id : ''"
    @scope="handleScopeChange" @period="handlePeriodChange" @project="handleProjectChange"
    @open="openHistory" @delete="handleDeleteReport" @refresh="loadReportsList(false)"
  >
    <template #extra>
      <button
        v-if="currentReport !== null || editableDoc !== null"
        type="button"
        class="btn btn-sm"
        :disabled="generating || Boolean(actionBusy)"
        @click="startFreshSummaryWorkspace"
      >
        + 新建总结
      </button>
    </template>
    <template #dates>
      <div v-if="period === 'day'" class="wsc-date-sub day-nav">
        <button type="button" class="btn btn-sm" :disabled="generating" @click="stepDay(-1)">前一天</button>
        <ConfirmedDateTime
          type="date" class="input wsc-date-input" aria-label="选择日报日期"
          :model-value="pickedDay" :required="true" :disabled="generating"
          @update:model-value="onPickedDayUpdate"
        />
        <button type="button" class="btn btn-sm" :disabled="generating" @click="stepDay(1)">后一天</button>
        <button type="button" class="btn btn-sm" :disabled="generating" @click="setToday">今天</button>
      </div>
      <div v-else-if="period === 'week'" class="wsc-date-sub day-nav">
        <button type="button" class="btn btn-sm" :disabled="generating" @click="stepWeek(-1)">上一周</button>
        <ConfirmedDateTime
          type="date" class="input wsc-date-input" aria-label="按日期定位所属自然周"
          :model-value="weekMonday" :required="true" :disabled="generating"
          @update:model-value="onWeekAnchorPicked"
        />
        <button type="button" class="btn btn-sm" :disabled="generating" @click="stepWeek(1)">下一周</button>
        <button type="button" class="btn btn-sm" :disabled="generating" @click="setThisWeek">本周</button>
      </div>
      <!-- 月报 -->
      <div v-else-if="period === 'month'" class="wsc-date-sub">
        <button
          type="button"
          class="btn btn-sm"
          :disabled="generating"
          @click="stepMonth(-1)"
        >
          上月
        </button>
        <select
          v-model.number="monthYear"
          class="select wsc-mini-select"
          aria-label="月报年份"
          :disabled="generating"
          @change="syncRouteQuery"
        >
          <option v-for="y in yearChoices" :key="y" :value="y">{{ y }} 年</option>
        </select>
        <select
          v-model.number="monthNum"
          class="select wsc-mini-select"
          aria-label="月报月份"
          :disabled="generating"
          @change="syncRouteQuery"
        >
          <option v-for="m in 12" :key="m" :value="m">{{ m }} 月</option>
        </select>
        <button type="button" class="btn btn-sm" :disabled="generating" @click="stepMonth(1)">下月</button>
        <button
          type="button"
          class="btn btn-sm"
          :disabled="generating"
          @click="setThisMonth"
        >
          本月
        </button>
      </div>

      <!-- 季报 -->
      <div v-else-if="period === 'quarter'" class="wsc-date-sub">
        <select
          v-model.number="quarterYear"
          class="select wsc-mini-select"
          aria-label="季报年份"
          :disabled="generating"
          @change="syncRouteQuery"
        >
          <option v-for="y in yearChoices" :key="y" :value="y">{{ y }} 年</option>
        </select>
        <select
          v-model.number="quarterNum"
          class="select wsc-quarter-select"
          aria-label="季报季度"
          :disabled="generating"
          @change="syncRouteQuery"
        >
          <option v-for="q in ([1, 2, 3, 4] as const)" :key="q" :value="q">
            {{ QUARTER_LABELS[q] }}
          </option>
        </select>
      </div>

      <!-- 年报 -->
      <div v-else-if="period === 'year'" class="wsc-date-sub">
        <select
          v-model.number="annualYear"
          class="select wsc-mini-select"
          aria-label="年报年份"
          :disabled="generating"
          @change="syncRouteQuery"
        >
          <option v-for="y in yearChoices" :key="y" :value="y">{{ y }} 年</option>
        </select>
      </div>

      <!-- 自定义 -->
      <div v-else-if="period === 'custom'" class="wsc-date-sub custom-range">
        <ConfirmedDateTime
          type="date"
          class="input wsc-date-input"
          aria-label="自定义开始日期"
          :model-value="customStart"
          :max="customEnd || undefined"
          :required="true"
          :disabled="generating"
          @update:model-value="onCustomStartUpdate"
        />
        <span class="t-xs t-3">至</span>
        <ConfirmedDateTime
          type="date"
          class="input wsc-date-input"
          aria-label="自定义结束日期"
          :model-value="customEnd"
          :min="customStart || undefined"
          :required="true"
          :disabled="generating"
          @update:model-value="onCustomEndUpdate"
        />
      </div>
    </template>
    <template #actions>
      <AiWritingStatus
        :result="editableDoc" :busy-model="modelLabel(modelId)" :local="localModel"
        :busy="generating"
        :activity="generationActivity"
        :elapsed="elapsedSeconds"
      />
      <ModelPicker v-model="modelId" :disabled="generating || Boolean(actionBusy)" />
      <select
        v-model="style"
        class="select wsc-style-select"
        aria-label="文风风格"
        :disabled="generating || Boolean(actionBusy)"
      >
        <option v-for="st in STYLE_OPTIONS" :key="st.value" :value="st.value">
          {{ st.label }}
        </option>
      </select>

      <button
        v-if="generating"
        type="button"
        class="btn"
        @click="cancelGenerateRequest"
      >
        取消请求
      </button>

      <button
        type="button"
        class="btn btn-primary"
        :disabled="!canTriggerGenerate"
        :title="
          isFinalizedReport
            ? '已定稿，请另建修订草稿或新建总结'
            : isAutoSceneReport
              ? '自动草稿只读，请先转为可编辑草稿'
              : computedRange.invalidReason || ''
        "
        @click="requestFullGenerate"
      >
        <AiMark v-if="!generating" :local="localModel" />
        {{
          generating && activeGenAction === 'generate'
            ? '生成中…'
            : editableDoc && !isFinalizedReport && !isAutoSceneReport
              ? '重新生成'
              : localModel
                ? '按记录生成'
                : 'AI 生成总结'
        }}
      </button>
    </template>
    <template #range>
      <span class="t-xs t-2 t-num">
        统计区间
        <template v-if="computedRange.start && computedRange.end">
          <b>{{
            computedRange.start === computedRange.end
              ? computedRange.start
              : `${computedRange.start} ~ ${computedRange.end}`
          }}</b>
        </template>
        <template v-else>待选择</template>
      </span>
      <span v-if="computedRange.invalidReason" class="t-xs t-error">
        {{ computedRange.invalidReason }}
      </span>
      <button v-else-if="genError" type="button" class="btn btn-sm" @click="showPreview">
        生成失败，查看原因 ↓
      </button>
      <span v-else-if="isFinalizedReport" class="t-xs wsc-warn-txt">
        已定稿。如需修改，请另建修订草稿。
      </span>
      <button v-else-if="editableDoc && !generating" type="button" class="btn btn-sm" @click="showPreview">
        查看正文 ↓
      </button>
      <span v-if="currentReport?.period === 'quarter' && scope !== 'team'" class="t-xs t-2">
        私人季报 · 仅本人可见
      </span>
      <span v-else-if="modelReady && !localModel && !isFinalizedReport && !isAutoSceneReport" class="t-xs t-2">
        生成时会将本次脱敏材料发送给所选模型
      </span>
    </template>
    <template #notice>
      <div v-if="accessDeniedMessage" class="wsc-banner is-error" role="alert">
        <span>{{ accessDeniedMessage }}</span>
        <button type="button" class="btn btn-sm" @click="accessDeniedMessage = ''; loadReportsList(false)">
          重新核验
        </button>
      </div>
    </template>
      <section ref="previewArea" tabindex="-1" class="card wsc-editor-card" aria-label="工作总结正文与操作">
        <!-- 等待生成进度条 -->
        <div v-if="generating" class="wsc-loading-bar">
          <AiMark busy />
          <span class="t-sm" role="status">
            {{ activeGenSectionKey ? generationActivity : '正在核对各项目完成度，归纳本期进展与风险' }}
            {{ editableDoc ? '· 下方仍为原稿' : '' }}
          </span>
          <button type="button" class="btn btn-sm" @click="cancelGenerateRequest">取消</button>
        </div>

        <!-- 生成错误提示 -->
        <div v-if="genError" class="wsc-banner is-error mb-3" role="alert">
          <span>{{ genError }}</span>
          <button
            v-if="canTriggerGenerate"
            type="button"
            class="btn btn-sm"
            @click="requestFullGenerate"
          >
            重试
          </button>
        </div>

        <!-- 加载报告详情骨架屏 -->
        <div v-if="loadingReportDetail || (generating && !editableDoc)" class="wsc-doc-skeleton" aria-hidden="true">
          <div class="skeleton wsc-sk-title" />
          <div class="wsc-metrics-grid mt-3">
            <div v-for="n in 4" :key="n" class="skeleton wsc-sk-metric" />
          </div>
          <div v-for="n in 4" :key="n" class="mt-4">
            <div class="skeleton wsc-sk-sec-hd" />
            <div class="skeleton wsc-sk-sec-bd" />
          </div>
        </div>

        <!-- 空态引导 -->
        <div v-else-if="!editableDoc" class="wsc-empty-workspace">
          <h2 class="t-h3">工作总结</h2>
          <p class="t-sm t-2">选择已有总结，或按当前范围生成一份新草稿。</p>
          <div class="mt-3">
            <button
              type="button"
              class="btn btn-primary"
              :disabled="!canTriggerGenerate"
              @click="requestFullGenerate"
            >
              <AiMark :local="localModel" /> {{ localModel ? '按记录生成总结' : 'AI 生成总结' }}
            </button>
          </div>
        </div>

        <!-- 已加载报告或未保存预览画布 -->
        <template v-else>
          <!-- 1. Stale 数据滞后提示横幅 -->
          <div v-if="currentReport?.stale || editableDoc.stale_during_generation" class="wsc-banner is-warn mb-3" role="status">
            <span>
              {{
                currentReport?.stale
                  ? '来源记录已更新。定稿前请重新生成并核对，已定稿的可另建修订稿。'
                  : '生成期间记录有更新，定稿前请核对。'
              }}
            </span>
            <button
              v-if="currentReport?.status === 'final' && currentReport.scene === 'summary'"
              type="button"
              class="btn btn-sm btn-primary"
              :disabled="Boolean(actionBusy)"
              @click="handleReviseFromFinal"
            >
              {{ actionBusy === 'revise' ? '创建中…' : '另建修订草稿' }}
            </button>
          </div>

          <!-- 2. 非 summary 自动生成场景提示横幅 -->
          <div v-if="isAutoSceneReport && currentReport" class="wsc-banner is-info mb-3" role="status">
            <span>
              {{ sceneLabel(currentReport.scene) }} · 自动草稿，只读
            </span>
            <div class="wsc-conflict-actions">
              <button
                type="button"
                class="btn btn-sm btn-primary"
                :disabled="Boolean(actionBusy) || generating"
                @click="handleConvertAutoDraft"
              >
                {{ actionBusy === 'convert' ? '转换中…' : '转为可编辑草稿' }}
              </button>
              <button type="button" class="btn btn-sm" @click="startFreshSummaryWorkspace">
                新建总结
              </button>
            </div>
          </div>

          <!-- 3. 409 版本冲突保护横幅 -->
          <div v-if="conflictState.active" class="wsc-banner is-error mb-3" role="alert">
            <div class="wsc-conflict-msg">
              <strong>版本有更新，本地修改已保留。</strong>
              <span>{{ conflictState.message }}</span>
            </div>
            <div class="wsc-conflict-actions">
              <button
                type="button"
                class="btn btn-sm"
                :disabled="Boolean(actionBusy)"
                @click="handleCopyFullText('conflict')"
              >
                复制本地全文
              </button>
              <button
                type="button"
                class="btn btn-sm btn-primary"
                :disabled="conflictState.resolving"
                @click="rebaseConflictKeepLocalEdits"
              >
                {{ conflictState.resolving ? '同步中…' : '同步最新版并保留本地修改' }}
              </button>
              <button
                type="button"
                class="btn btn-sm"
                :disabled="conflictState.resolving"
                @click="reloadLatestDiscardLocalConflict"
              >
                加载服务端最新版
              </button>
            </div>
          </div>

          <header class="wsc-doc-toolbar">
            <div class="wsc-doc-badges">
              <h2 class="t-h2">{{ editableDoc.title }}</h2>
              <span v-if="isDirty && isEditable" class="tag tag-warning">有未保存修改</span>
              <span v-else-if="!currentReport" class="tag tag-warning">未保存</span>
              <span v-else-if="currentReport.status === 'final'" class="tag tag-success">已定稿</span>
              <span v-else class="tag tag-default">已存草稿</span>
              <span v-if="isAutoSceneReport && currentReport" class="tag tag-warning">
                定时/事件草稿 · {{ sceneLabel(currentReport.scene) }}
              </span>
            </div>
            <div class="wsc-doc-actions">
              <WritingViewSwitch v-if="isEditable" v-model="editingBody" :disabled="generating || Boolean(actionBusy)" />
              <button type="button" class="btn btn-sm" :disabled="Boolean(actionBusy) || generating" @click="handleCopyFullText('body')">
                复制正文
              </button>
              <!-- 持久化动作（仅 scene === 'summary' 开放） -->
              <template v-if="currentReport === null">
                <button
                  type="button"
                  class="btn btn-sm"
                  :disabled="Boolean(actionBusy) || generating"
                  @click="handleSaveDraft"
                >
                  {{ actionBusy === 'save' ? '保存中…' : '保存草稿' }}
                </button>
                <button
                  type="button"
                  class="btn btn-sm btn-primary"
                  :disabled="Boolean(actionBusy) || generating"
                  @click="requestFinalize"
                >
                  {{ actionBusy === 'finalize' ? '定稿中…' : '保存并定稿' }}
                </button>
              </template>

              <template v-else-if="currentReport.scene === 'summary' && currentReport.status === 'draft'">
                <button
                  type="button"
                  class="btn btn-sm"
                  :disabled="Boolean(actionBusy) || generating"
                  @click="handleSaveDraft"
                >
                  {{ actionBusy === 'save' ? '保存中…' : '保存草稿' }}
                </button>
                <button
                  type="button"
                  class="btn btn-sm btn-primary"
                  :disabled="Boolean(actionBusy) || generating || Boolean(currentReport.stale)"
                  :title="
                    currentReport.stale
                      ? '来源已更新。可先保存草稿，定稿前请重新生成并核对。'
                      : '确认定稿'
                  "
                  @click="requestFinalize"
                >
                  {{ actionBusy === 'finalize' ? '定稿中…' : '确认定稿' }}
                </button>
              </template>

              <template v-else-if="currentReport.scene === 'summary' && currentReport.status === 'final'">
                <button
                  type="button"
                  class="btn btn-sm btn-primary"
                  :disabled="Boolean(actionBusy) || generating"
                  @click="handleReviseFromFinal"
                >
                  {{ actionBusy === 'revise' ? '创建中…' : '另建修订草稿' }}
                </button>
              </template>
            </div>
            <div class="wsc-doc-meta">
              <span class="t-xs t-2 t-num">{{ formatDateRangeLabel(editableDoc.start_date, editableDoc.end_date, editableDoc.as_of) }}</span>
              <AiWritingStatus :result="editableDoc" :detailed="showEditor && editableDoc.mode === 'llm'" />
              <button
                v-if="editableDoc.metrics?.length || hasProjectRows"
                type="button"
                class="btn btn-text btn-sm wsc-stats-toggle"
                :aria-expanded="showStats"
                @click="showStats = !showStats"
              >
                {{ showStats ? '收起统计与明细 ▴' : '查看统计与明细 ▾' }}
              </button>
            </div>
          </header>

          <!-- 警告说明 -->
          <div v-if="previewWarnings.length" class="wsc-warnings">
            <WritingNotice v-for="(w, wi) in previewWarnings" :key="wi" :text="w" />
          </div>

          <template v-if="showStats">
            <p v-if="editableDoc.layout === 'projects'" class="t-xs t-2">
              整体完成度按期末计算，普通待办和整改等权，含已排期任务。本期统计不含未来任务。
              <span v-if="editableDoc.scope === 'personal'">仅统计本人经办的任务。</span>
            </p>
            <!-- 指标卡片 -->
            <div v-if="editableDoc.metrics?.length" class="wsc-metrics-grid">
              <div v-for="m in editableDoc.metrics" :key="m.key" class="wsc-metric-card">
                <span class="t-xs t-2">{{ m.label }}</span>
                <strong class="wsc-metric-val t-num">{{ m.value }}</strong>
              </div>
            </div>

            <!-- 各项目任务构成明细表（当 project_rows 有数据时渲染） -->
            <section
              v-if="hasProjectRows"
              class="wsc-breakdown"
              aria-label="各项目任务构成明细"
            >
              <div class="wsc-breakdown-hd">
                <strong class="t-sm">各项目任务构成明细（{{ projectRows.length }}）</strong>
              </div>
              <ProjectBreakdownTable :rows="projectRows" :return-path="currentReturnPath" />
            </section>
          </template>

          <!-- 四大核心章节（overview / results / risks / plans） -->
          <WritingOverview
            v-if="!showEditor"
            :sections="editableDoc.sections"
            :mode="editableDoc.mode"
            :editable="isEditable"
            class="wsc-reading"
            @edit-section="openSectionEditor"
          >
            <template #action="{ section }">
              <button type="button" class="btn btn-text btn-sm wsc-copy-section" :disabled="Boolean(actionBusy)" @click="handleCopySection(section)">
                复制本段
              </button>
            </template>
          </WritingOverview>
          <div v-else class="wsc-sections-stack">
            <section
              v-for="(sec, idx) in editableDoc.sections"
              :key="sec.key"
              class="wsc-sec-card"
              :class="{ 'is-edited': editedKeys.has(sec.key) }"
            >
              <div class="wsc-sec-hd">
                <div class="wsc-sec-title">
                  <span class="wsc-sec-index">{{ CN_NUMS[idx] || idx + 1 }}</span>
                  <h3 class="t-body">{{ sec.label }}</h3>
                  <span
                    v-if="editableDoc.mode === 'llm' && sec.source === 'records' && !editedKeys.has(sec.key)"
                    class="tag tag-default"
                    title="本段未采用模型改写，已保留按站内记录整理的原文"
                  >按记录整理</span>
                  <AiWritingStatus
                    v-if="generating && activeGenSectionKey === sec.key"
                    busy :activity="generationActivity" :elapsed="elapsedSeconds"
                  />
                  <AiWritingStatus
                    v-else-if="retained?.key !== sec.key && editableDoc.generation?.section === sec.key && !editedKeys.has(sec.key) && sec.key in sectionUndoTexts"
                    :result="editableDoc"
                  />
                  <span v-if="editedKeys.has(sec.key)" class="tag tag-warning">
                    已手改
                  </span>
                </div>

                <div class="wsc-sec-actions">
                  <button
                    v-for="act in SECTION_ACTIONS"
                    :key="act.value"
                    type="button"
                    class="btn btn-sm wsc-sec-btn"
                    :disabled="generating || Boolean(actionBusy) || !modelReady || localModel"
                    :title="localModel ? '当前为按记录整理模式，可直接手动编辑；如需 AI 改写请先在上方选择模型。' : ''"
                    @click="handleSectionAction(sec, act.value)"
                  >
                    {{
                      generating &&
                      activeGenSectionKey === sec.key &&
                      activeGenAction === act.value
                        ? '…'
                        : act.label
                    }}
                  </button>
                  <button
                    v-if="Object.prototype.hasOwnProperty.call(sectionUndoTexts, sec.key)"
                    type="button"
                    class="btn btn-sm wsc-sec-btn is-undo"
                    :disabled="generating || Boolean(actionBusy)"
                    @click="undoSectionAction(sec.key)"
                  >
                    撤回
                  </button>
                  <button
                    type="button"
                    class="btn btn-sm wsc-sec-btn"
                    :disabled="Boolean(actionBusy)"
                    @click="handleCopySection(sec)"
                  >
                    复制本段
                  </button>
                </div>
              </div>

              <div v-if="modelReady && !localModel" class="wsc-custom-prompt">
                <input
                  v-model="sectionCustomPrompts[sec.key]"
                  type="text"
                  class="input wsc-custom-input"
                  maxlength="300"
                  :disabled="generating || Boolean(actionBusy)"
                  placeholder="改写要求，如“突出交付结果，限 150 字”"
                  @keydown.enter.prevent="sectionCustomPrompts[sec.key]?.trim() && handleSectionAction(sec, 'polish', sectionCustomPrompts[sec.key])"
                />
                <button
                  type="button"
                  class="btn btn-sm"
                  :disabled="generating || Boolean(actionBusy) || !sectionCustomPrompts[sec.key]?.trim()"
                  @click="handleSectionAction(sec, 'polish', sectionCustomPrompts[sec.key])"
                >
                  按要求改写
                </button>
              </div>

              <WritingNotice v-if="retained?.key === sec.key" :text="retained.reason" retained />
              <textarea
                v-model="sec.text"
                :data-section-key="sec.key"
                :readonly="actionBusy === 'save' || actionBusy === 'finalize'"
                class="textarea wsc-sec-textarea"
                :rows="idx === 1 ? 6 : 4"
                :aria-label="sec.label"
                @input="onSectionManualInput(sec.key)"
              />
              <div class="flex items-center justify-between mt-2">
                <span class="t-xs t-3">
                  {{
                    editedKeys.has(sec.key)
                      ? '已手动编辑，重新生成整篇时将默认受保护'
                      : '可自由调整文本或使用右上角快捷动作润色'
                  }}
                </span>
                <span class="t-xs t-3 t-num">{{ (sec.text || '').length }} 字</span>
              </div>
            </section>
          </div>

          <details v-if="editableDoc.suggestions?.length || editableDoc.citations?.length" :key="editableDoc.digest" class="wsc-more">
            <summary>建议与来源（{{ editableDoc.suggestions?.length || 0 }} 条建议，{{ editableDoc.citations?.length || 0 }} 条来源）</summary>
            <div class="wsc-extra-grid">
              <section v-if="editableDoc.suggestions?.length" class="wsc-subpanel">
                <div class="flex items-center justify-between mb-2">
                  <strong class="t-sm">建议与下一步（{{ editableDoc.suggestions.length }}）</strong>
                  <button
                    type="button"
                    class="btn btn-sm"
                    :disabled="Boolean(actionBusy)"
                    @click="handleCopySuggestions"
                  >
                    复制建议
                  </button>
                </div>
                <ul class="wsc-sug-list t-sm t-2">
                  <li v-for="(sug, si) in editableDoc.suggestions" :key="si">{{ sug }}</li>
                </ul>
              </section>

              <section v-if="editableDoc.citations?.length" class="wsc-subpanel">
                <div class="mb-2">
                  <strong class="t-sm">关联来源核对（{{ editableDoc.citations.length }}）</strong>
                </div>
                <PagedWritingSources v-slot="{ items }" :sources="editableDoc.citations">
                  <ul class="wsc-cit-list">
                    <li v-for="(cit, ci) in items" :key="ci" class="wsc-cit-row">
                      <div class="wsc-cit-info">
                        <span class="t-sm t-1">{{ cit.title }}</span>
                        <span v-if="cit.subtitle" class="t-xs t-3">{{ cit.subtitle }}</span>
                      </div>
                      <button
                        v-if="cit.route && cit.route.startsWith('/')"
                        type="button"
                        class="btn btn-sm btn-text"
                        @click="openCitation(cit)"
                      >
                        查看来源 ›
                      </button>
                    </li>
                  </ul>
                </PagedWritingSources>
              </section>
            </div>
          </details>

          <footer class="wsc-doc-footer">
            <span class="t-xs t-3">
              {{ editableDoc.template_name || scopeLabel(editableDoc.scope) }}{{ editableDoc.template_version ? ' · ' + editableDoc.template_version : '' }}
            </span>
            <div class="wsc-doc-actions">
              <button
                type="button"
                class="btn btn-sm"
                :disabled="Boolean(actionBusy) || generating"
                @click="handleCopyFullText('full')"
              >
                {{ actionBusy === 'copy' ? '复制中…' : '复制全文' }}
              </button>

              <button
                type="button"
                class="btn btn-sm btn-file-template"
                :disabled="Boolean(actionBusy) || generating"
                @click="handleExportMarkdownClick"
              >
                {{ actionBusy === 'export-md' ? '导出中…' : '导出 Markdown' }}
              </button>

              <button
                type="button"
                class="btn btn-sm btn-file-export"
                :disabled="!editableDoc || Boolean(actionBusy) || generating"
                :title="!currentReport?.id ? '将自动保存为草稿并导出 Word (.docx)' : '导出 Word (.docx)'"
                @click="handleExportDocxClick"
              >
                {{ actionBusy === 'export-docx' ? '导出中…' : '导出 Word' }}
              </button>
            </div>
          </footer>
        </template>
      </section>

    <!-- 确认定稿弹窗 -->
    <AppModal
      :open="finalizeModalOpen"
      title="确认定稿工作总结"
      :dismissible="actionBusy !== 'finalize'"
      @close="finalizeModalOpen = false"
    >
      <p class="t-body t-2" style="line-height: 1.75">
        确认将 <b>{{ editableDoc?.title }}</b> 保存并标记为<b>已定稿</b>吗？<br />
        定稿后不能覆盖原文。如需修改，可另建修订草稿。
      </p>
      <template #footer>
        <button
          type="button"
          class="btn"
          :disabled="actionBusy === 'finalize'"
          @click="finalizeModalOpen = false"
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

    <!-- 重新生成时的手改段落保护选择弹窗 -->
    <AppModal
      :open="overwriteModalOpen"
      title="检测到手动编辑的段落"
      @close="overwriteModalOpen = false"
    >
      <p class="t-body t-2" style="line-height: 1.75">
        已手动修改<b>{{ overwriteEditedLabels.join('、') }}</b>。重新生成时保留这些修改吗？
      </p>
      <template #footer>
        <button type="button" class="btn" @click="overwriteModalOpen = false">取消</button>
        <button type="button" class="btn" @click="confirmGenerateOverwriteAll">
          覆盖全部段落（含手改）
        </button>
        <button type="button" class="btn btn-primary" @click="confirmGenerateSkipEdited">
          仅更新未手改段落
        </button>
      </template>
    </AppModal>

    <!-- 导出时存在未保存修改提示弹窗 -->
    <AppModal
      :open="Boolean(dirtyExportModalKind)"
      title="当前草稿有未保存修改"
      @close="dirtyExportModalKind = ''"
    >
      <p class="t-body t-2" style="line-height: 1.75">
        导出 {{ dirtyExportModalKind === 'docx' ? 'Word' : 'Markdown' }} 时要包含本次修改吗？
      </p>
      <template #footer>
        <button type="button" class="btn" @click="dirtyExportModalKind = ''">取消</button>
        <button type="button" class="btn" @click="exportSavedServerOnly">
          仅导出已保存版本
        </button>
        <button type="button" class="btn btn-primary" @click="saveThenExportDirty">
          先保存并导出 {{ dirtyExportModalKind === 'docx' ? 'Word' : 'Markdown' }}
        </button>
      </template>
    </AppModal>

    <!-- 放弃修改确认弹窗 -->
    <AppModal
      :open="discardModalOpen"
      title="放弃未保存的修改"
      @close="resolveDiscardModal(false)"
    >
      <p class="t-body t-2" style="line-height: 1.75">{{ discardModalMessage }}</p>
      <template #footer>
        <button type="button" class="btn" @click="resolveDiscardModal(false)">继续编辑</button>
        <button type="button" class="btn btn-danger" @click="resolveDiscardModal(true)">
          放弃修改
        </button>
      </template>
    </AppModal>

    <!-- 剪贴板受限时的手动复制弹窗 -->
    <AppModal :open="manualCopyOpen" title="复制工作总结内容" @close="manualCopyOpen = false">
      <p class="t-sm t-2 mb-2">
        当前浏览器限制自动写入剪贴板，请按 Ctrl+C 或 ⌘C 复制下方已选中内容：
      </p>
      <textarea
        ref="manualCopyRef"
        class="textarea"
        rows="12"
        readonly
        :value="manualCopyContent"
      />
      <template #footer>
        <button type="button" class="btn btn-primary" @click="manualCopyOpen = false">完成</button>
      </template>
    </AppModal>
  </SummaryWorkspace>
</template>

<style scoped>
.wsc-warn-txt {
  color: var(--warning-text);
  font-weight: 500;
}

.wsc-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  font-size: var(--fs-sm);
  border: 1px solid var(--border);
  background: var(--bg-card);
}

.wsc-banner.is-warn {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--warning-text);
}

.wsc-banner.is-info {
  background: var(--info-bg);
  border-color: var(--primary-border);
  color: var(--info-text);
}

.wsc-banner.is-error {
  background: var(--error-bg);
  border-color: var(--error-border);
  color: var(--error-text);
}

.wsc-conflict-msg {
  flex: 1 1 320px;
  line-height: 1.55;
}

.wsc-conflict-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.wsc-editor-card {
  margin-bottom: 0;
  border: 1px solid var(--border);
  min-width: 0;
}

@media (max-width: 600px) {
  .wsc-editor-card {
    padding: var(--sp-2);
  }
}

.wsc-sk-title {
  width: 45%;
  height: var(--ctl-sm);
}

.wsc-sk-metric {
  height: var(--ctl-lg);
  margin: 0;
}

.wsc-sk-sec-hd {
  width: 28%;
  height: var(--ctl-xs);
}

.wsc-sk-sec-bd {
  width: 100%;
  height: calc(var(--ctl-lg) * 2);
}

.wsc-loading-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  margin-bottom: var(--sp-3);
  border-radius: var(--radius);
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--primary-active);
}

.wsc-empty-workspace {
  padding: var(--sp-8) var(--sp-5);
  border: 1px dashed var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-page);
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--sp-2);
}

.wsc-doc-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2) var(--sp-3);
  padding-bottom: var(--sp-3);
  border-bottom: 1px solid var(--border-2);
}

.wsc-doc-badges {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.wsc-doc-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.wsc-warnings {
  margin-top: var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
}

.wsc-doc-meta, .wsc-doc-footer {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2) var(--sp-3);
}
.wsc-doc-meta { flex-basis: 100%; }
.wsc-stats-toggle { margin-left: auto; }
.wsc-doc-badges h2 { margin: 0; overflow-wrap: anywhere; }
.wsc-doc-footer {
  margin-top: var(--sp-4);
  padding-top: var(--sp-3);
  border-top: 1px solid var(--border-2);
  justify-content: space-between;
}
.wsc-more { margin-top: var(--sp-4); }
.wsc-more > summary { color: var(--text-2); cursor: pointer; font-size: var(--fs-sm); }
.wsc-reading { margin-top: var(--sp-3); }
.wsc-copy-section { opacity: 0; }
.wsc-reading :deep(.writing-heading:hover) .wsc-copy-section,
.wsc-copy-section:focus-visible { opacity: 1; }

.wsc-metrics-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(132px, 1fr));
  gap: var(--sp-2);
  margin-top: var(--sp-3);
}

.wsc-metric-card {
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-page);
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.wsc-metric-val {
  font-size: var(--fs-h2);
  font-weight: 600;
  color: var(--primary-active);
  line-height: 1.25;
}

.wsc-breakdown {
  margin-top: var(--sp-4);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: hidden;
  background: var(--bg-card);
}

.wsc-breakdown-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  background: var(--primary-bg);
  border-bottom: 1px solid var(--primary-border);
}

.wsc-sections-stack {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  margin-top: var(--sp-4);
}

.wsc-sec-card {
  padding: var(--sp-3);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
}

.wsc-sec-card.is-edited {
  border-color: var(--primary-border);
}

.wsc-sec-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-bottom: var(--sp-2);
}

.wsc-sec-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}

.wsc-sec-index {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 22px;
  height: 22px;
  padding: 0 var(--sp-1);
  border-radius: var(--radius-sm);
  background: var(--primary-bg);
  color: var(--primary);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.wsc-sec-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-1);
}

.wsc-sec-btn {
  padding: 0.14em var(--sp-2);
}

.wsc-sec-btn.is-undo {
  background: var(--warning-bg);
  border-color: var(--warning-border);
  color: var(--warning-text);
}

.wsc-custom-prompt {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin-bottom: var(--sp-2);
}

.wsc-custom-input {
  flex: 1;
  min-width: 0;
  height: var(--ctl-sm);
  min-height: var(--ctl-sm);
  font-size: var(--fs-xs);
}

.wsc-sec-textarea {
  font-size: var(--fs-body);
  line-height: 1.72;
}

.wsc-extra-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(280px, 100%), 1fr));
  gap: var(--sp-3);
  margin-top: var(--sp-4);
}

.wsc-subpanel {
  padding: var(--sp-3);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-page);
}

.wsc-sug-list {
  list-style: disc;
  padding-left: var(--sp-4);
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  line-height: 1.65;
}

.wsc-cit-list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.wsc-cit-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-2);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  border: 1px solid var(--border-2);
}

.wsc-cit-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

</style>
