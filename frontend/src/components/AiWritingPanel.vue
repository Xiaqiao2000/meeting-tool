<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api, ApiError, sessionUnauthorizedEvent } from '@/api/client'
import type {
  MinutesEdition,
  WritingAction,
  WritingCitation,
  WritingGeneratePayload,
  WritingGenerateResponse,
  WritingPeriod,
  WritingScene,
  WritingScope,
  WritingSection,
  WritingStyle
} from '@/api/types'
import { useAppStore } from '@/stores/app'
import { copyText as copyToClipboard } from '@/utils/clipboard'
import { writingWarnings } from '@/utils/writingOrigin'
import { useModelPreferences } from '@/utils/modelPreferences'
import { buildSummaryMarkdown, buildWritingBodyText, formatDateRangeLabel } from '@/utils/structuredText'
import { focusPanel } from '@/utils/focusPanel'
import AiMark from './AiMark.vue'
import AiWritingStatus from './AiWritingStatus.vue'
import ModelPicker from './ModelPicker.vue'
import WritingNotice from './WritingNotice.vue'
import PagedWritingSources from '@/components/PagedWritingSources.vue'
import WritingOverview from './WritingOverview.vue'
import WritingViewSwitch from './WritingViewSwitch.vue'

const props = withDefaults(
  defineProps<{
    scene: WritingScene
    title?: string
    scope?: WritingScope
    projectId?: number | null
    meetingId?: number | null
    eventId?: number | null
    todoId?: number | null
    taskId?: number | null
    noteId?: number | null
    noteIds?: number[]
    draftTitle?: string
    draftContent?: string
    draftName?: string
    draftMessage?: string
    customInstruction?: string
    ruleId?: number | null
    edition?: MinutesEdition
    revision?: number | null
    startDate?: string | null
    endDate?: string | null
    period?: WritingPeriod
    filters?: Record<string, string>
    defaultOpen?: boolean
    compact?: boolean
    extractionDialog?: boolean
    applyLabel?: string
    sectionApplyLabel?: string
    generateLabel?: string
    regenerateLabel?: string
    emptyHint?: string
    privacyText?: string
    contextReady?: boolean
    disabledReason?: string
    draftBusy?: boolean
  }>(),
  {
    title: 'AI 写作辅助',
    defaultOpen: false,
    compact: false,
    applyLabel: '',
    sectionApplyLabel: '',
    generateLabel: 'AI 生成',
    regenerateLabel: '重新生成',
    emptyHint: '',
    privacyText: '',
    contextReady: true,
    disabledReason: ''
  }
)

const emit = defineEmits<{
  apply: [doc: WritingGenerateResponse, done: () => void]
  'apply-section': [section: WritingSection, doc: WritingGenerateResponse]
  generated: [doc: WritingGenerateResponse]
  cleared: []
}>()

const store = useAppStore()
const router = useRouter()
const { config, load, effectiveModelId, isUnavailable, modelLabel } = useModelPreferences()
const modelId = ref('')
const useLocal = computed(() => effectiveModelId(modelId.value) === 'local')
const requestModel = ref('')

const STYLE_OPTIONS: ReadonlyArray<{ value: WritingStyle; label: string }> = [
  { value: 'formal', label: '正式汇报' },
  { value: 'brief', label: '精简摘要' },
  { value: 'detail', label: '详实展开' },
  { value: 'review', label: '述职材料' }
]
const HIDE_STYLE_SCENES = new Set<WritingScene>(['knowledge', 'jira', 'push'])
const REVIEW_STYLE_SCENES = new Set<WritingScene>(['summary', 'quarterly', 'progress'])
const showStyleSelect = computed(() => !HIDE_STYLE_SCENES.has(props.scene))
const availableStyleOptions = computed(() =>
  REVIEW_STYLE_SCENES.has(props.scene)
    ? STYLE_OPTIONS
    : STYLE_OPTIONS.filter((opt) => opt.value !== 'review')
)

const SECTION_ACTIONS: ReadonlyArray<{ value: Exclude<WritingAction, 'generate'>; label: string }> = [
  { value: 'shorten', label: '精简' },
  { value: 'expand', label: '扩写' },
  { value: 'polish', label: '润色' },
  { value: 'formal', label: '正式化' },
  { value: 'supplement', label: '补充要点' }
]

const expanded = ref(props.defaultOpen || props.extractionDialog)
const editingBody = ref(false)
const resultArea = ref<HTMLElement | null>(null)
const style = ref<WritingStyle>(props.scene === 'knowledge' ? 'brief' : 'formal')
const loading = ref(false)
const applying = ref(false)
const busy = computed(() => loading.value || props.draftBusy || applying.value)
const activeActionLabel = ref('')
const activeSectionKey = ref('')
const elapsedSeconds = ref(0)
const errorMsg = ref('')
const retained = ref<{ key: string; reason: string } | null>(null)
const doc = ref<WritingGenerateResponse | null>(null)
const dateRange = computed(() => formatDateRangeLabel(doc.value?.start_date, doc.value?.end_date, doc.value?.as_of))
const previewWarnings = computed(() => writingWarnings(doc.value))
const editedSectionKeys = ref<Set<string>>(new Set())
const sectionHistory = ref<Record<string, string[]>>({})

let abortCtrl: AbortController | null = null
let requestSeq = 0
let elapsedTimer: ReturnType<typeof setInterval> | null = null

const identitySignature = computed(() => {
  const u = store.state.user
  return u ? `${u.id}:${u.role}:${u.active ? 1 : 0}` : ''
})

const entitySignature = computed(() =>
  JSON.stringify([
    props.scene,
    props.scope || '',
    props.projectId || '',
    props.meetingId || '',
    props.eventId || '',
    props.todoId || '',
    props.taskId || '',
    props.noteId || '',
    (props.noteIds || []).join(','),
    props.ruleId || '',
    props.edition || '',
    props.revision || '',
    props.startDate || '',
    props.endDate || '',
    props.period || '',
    Object.entries(props.filters || {}).sort(([a], [b]) => a.localeCompare(b))
  ])
)

const canGenerate = computed(() => {
  if (!store.state.user || store.isPending.value) return false
  if (!config.value || isUnavailable(modelId.value)) return false
  if (!props.contextReady) return false
  if (
    (props.scene === 'summary' || props.scene === 'quarterly' || props.scene === 'progress') &&
    (!props.startDate || !props.endDate)
  ) {
    return false
  }
  if (
    (props.scene === 'agenda' || props.scene === 'minutes' || props.scene === 'conclusion') &&
    (!props.meetingId || props.meetingId <= 0)
  ) {
    return false
  }
  return true
})

function stopElapsedTimer() {
  if (elapsedTimer) {
    clearInterval(elapsedTimer)
    elapsedTimer = null
  }
  elapsedSeconds.value = 0
}

function startElapsedTimer() {
  stopElapsedTimer()
  elapsedTimer = setInterval(() => {
    elapsedSeconds.value += 1
  }, 1000)
}

function cancelInFlight() {
  requestSeq += 1
  if (abortCtrl) {
    abortCtrl.abort()
    abortCtrl = null
  }
  loading.value = false
  activeActionLabel.value = ''
  activeSectionKey.value = ''
  stopElapsedTimer()
}

function clearPreviewState() {
  cancelInFlight()
  doc.value = null
  editingBody.value = false
  retained.value = null
  errorMsg.value = ''
  editedSectionKeys.value = new Set()
  sectionHistory.value = {}
}

function pushSectionHistory(key: string, previousText: string) {
  const stack = sectionHistory.value[key] ? [...sectionHistory.value[key]] : []
  if (stack[stack.length - 1] === previousText) return
  stack.push(previousText)
  if (stack.length > 10) stack.shift()
  sectionHistory.value = { ...sectionHistory.value, [key]: stack }
}

function undoSection(key: string) {
  if (!doc.value || busy.value) return
  const stack = sectionHistory.value[key]
  if (!stack || stack.length === 0) return
  const nextStack = [...stack]
  const prev = nextStack.pop()!
  doc.value.sections = doc.value.sections.map((s) => (s.key === key ? { ...s, text: prev } : s))
  sectionHistory.value = { ...sectionHistory.value, [key]: nextStack }
  store.toast('已撤回本段修改', 'info')
}

function collapsePreview() {
  clearPreviewState()
  expanded.value = false
  emit('cleared')
}

function confirmDiscardEdits() {
  return !editedSectionKeys.value.size || window.confirm('当前结果有手动修改。确定放弃这些修改吗？')
}

// The receiver calls this only after committing the copy to its form. An old
// asynchronous callback must never clear a new preview or intervening edits.
function completionFor(current: WritingGenerateResponse) {
  const seq = requestSeq
  const sections = current.sections
  return () => {
    if (seq === requestSeq && doc.value === current && current.sections === sections) collapsePreview()
  }
}

watch(identitySignature, (next, prev) => {
  if (next !== prev) {
    modelId.value = ''
    clearPreviewState()
  }
})

watch(entitySignature, (next, prev) => {
  if (next !== prev) {
    if (doc.value || loading.value) modelId.value = ''
    clearPreviewState()
  }
})

function onUnauthorized() {
  modelId.value = ''
  clearPreviewState()
}

onMounted(() => {
  window.addEventListener(sessionUnauthorizedEvent, onUnauthorized)
  // The standalone dialog is mounted only by an explicit click on a single note.
  if (props.extractionDialog) void runGenerate()
})

onBeforeUnmount(() => {
  window.removeEventListener(sessionUnauthorizedEvent, onUnauthorized)
  cancelInFlight()
})

function buildBasePayload(): WritingGeneratePayload {
  const payload: WritingGeneratePayload = {
    scene: props.scene,
    layout: props.scene === 'progress' ? 'projects' : undefined,
    model_id: effectiveModelId(modelId.value),
    style: style.value
  }
  if (props.scope) payload.scope = props.scope
  if (props.projectId && props.projectId > 0) payload.project_id = props.projectId
  if (props.meetingId && props.meetingId > 0) payload.meeting_id = props.meetingId
  if (props.eventId && props.eventId > 0) payload.event_id = props.eventId
  if (props.todoId && props.todoId > 0) payload.todo_id = props.todoId
  if (props.taskId && props.taskId > 0) payload.task_id = props.taskId
  if (props.noteId && props.noteId > 0) payload.note_id = props.noteId
  if (props.noteIds && props.noteIds.length > 0) payload.note_ids = props.noteIds
  if (props.draftTitle?.trim()) payload.draft_title = props.draftTitle
  if (props.draftContent?.trim()) payload.draft_content = props.draftContent
  if (props.draftName?.trim()) payload.draft_name = props.draftName
  if (props.draftMessage?.trim()) payload.draft_message = props.draftMessage
  if (props.customInstruction?.trim()) payload.custom_instruction = props.customInstruction
  if (props.ruleId && props.ruleId > 0) payload.rule_id = props.ruleId
  if (props.edition === 'execution' || props.edition === 'km') payload.edition = props.edition
  if (props.revision && props.revision > 0) payload.revision = props.revision
  if (props.startDate && props.endDate) {
    payload.start_date = props.startDate
    payload.end_date = props.endDate
  }
  if (props.period) payload.period = props.period
  if ((props.scene === 'todos' || props.scene === 'screen') && props.filters) {
    payload.filters = { ...props.filters }
  }
  return payload
}

async function runGenerate(
  action: WritingAction = 'generate',
  targetSection?: WritingSection
) {
  if (busy.value || (targetSection && useLocal.value)) return
  if (!store.state.user || store.isPending.value) return
  if (!props.contextReady) {
    if (props.disabledReason) {
      store.toast(props.disabledReason, 'info')
    }
    return
  }

  if (action === 'generate' && doc.value && editedSectionKeys.value.size > 0) {
    const overwrite = window.confirm(
      '当前生成结果中有您手动修改过的段落。点击「确定」将全部重新生成并覆盖手改内容；点击「取消」将中止本次重生成。'
    )
    if (!overwrite) return
  }

  expanded.value = true
  cancelInFlight()
  const seq = ++requestSeq
  const guardIdentity = identitySignature.value
  const guardEntity = entitySignature.value
  const ctrl = new AbortController()
  abortCtrl = ctrl

  loading.value = true
  retained.value = null
  errorMsg.value = ''
  activeSectionKey.value = targetSection ? targetSection.key : ''
  activeActionLabel.value = targetSection
    ? `正在${SECTION_ACTIONS.find((a) => a.value === action)?.label || '处理'}「${targetSection.label}」…`
    : '正在生成内容…'
  startElapsedTimer()

  try {
    if (!config.value) {
      await load()
    }
    if (
      ctrl.signal.aborted ||
      seq !== requestSeq ||
      identitySignature.value !== guardIdentity ||
      entitySignature.value !== guardEntity ||
      !props.contextReady
    ) {
      return
    }
    if (!canGenerate.value) {
      errorMsg.value = props.disabledReason || '请先选择可用模型或确认当前条件后再生成。'
      return
    }

    const payload = buildBasePayload()
    requestModel.value = modelLabel(payload.model_id)
    payload.action = action
    if (targetSection) {
      payload.section = targetSection.key
      if (targetSection.text && targetSection.text.trim()) {
        payload.text = targetSection.text
      }
    }

    const res = await api.generateWritingPreview(payload, ctrl.signal)
    if (
      seq !== requestSeq ||
      identitySignature.value !== guardIdentity ||
      entitySignature.value !== guardEntity
    ) {
      return
    }

    if (targetSection && doc.value) {
      if (
        (doc.value.start_date || '') !== (res.start_date || '') ||
        (doc.value.end_date || '') !== (res.end_date || '') ||
        doc.value.digest.split('.')[0] !== res.digest.split('.')[0]
      ) {
        errorMsg.value = '来源记录或统计范围已变化，请重新生成后再分段调整。'
        return
      }
      if (res.mode === 'local') {
        const warnings = writingWarnings(res)
        retained.value = { key: targetSection.key, reason: warnings[warnings.length - 1] || '未采用 AI 改写' }
        return
      }
      const incoming =
        (res.sections || []).find((s) => s.key === targetSection.key) ||
        (res.sections?.length === 1 ? res.sections[0] : null)
      pushSectionHistory(targetSection.key, targetSection.text || '')
      const nextSections = doc.value.sections.map((sec) => {
        if (sec.key !== targetSection.key) return sec
        return {
          ...sec,
          label: incoming?.label || sec.label,
          text: incoming ? incoming.text : sec.text,
          source: incoming?.source ?? 'llm'
        }
      })
      doc.value = {
        ...res,
        sections: nextSections
      }
      const nextEdited = new Set(editedSectionKeys.value)
      nextEdited.delete(targetSection.key)
      editedSectionKeys.value = nextEdited
    } else {
      if (res.mode === 'local' && res.generation?.failure_detail && doc.value && editedSectionKeys.value.size) {
        const prevMap = new Map(doc.value.sections.map((s) => [s.key, s.text]))
        res.sections = (res.sections || []).map((s) =>
          editedSectionKeys.value.has(s.key) && prevMap.has(s.key)
            ? { ...s, text: prevMap.get(s.key)! }
            : s
        )
      } else {
        editedSectionKeys.value = new Set()
        sectionHistory.value = {}
      }
      doc.value = res
      editingBody.value = false
      void nextTick(() => {
        if (seq === requestSeq && (resultArea.value?.getBoundingClientRect().top ?? 0) > window.innerHeight / 2) {
          focusPanel(resultArea.value)
        }
      })
    }
    emit('generated', doc.value)
  } catch (err) {
    if (ctrl.signal.aborted || seq !== requestSeq) return
    if (err instanceof ApiError && err.status === 409) void load(true)
    if (err instanceof ApiError && (err.status === 401 || err.status === 403 || err.status === 404)) {
      // Never destroy hand-edited preview text on auth/permission error; keep content visible for manual copy.
      if (!editedSectionKeys.value.size && !doc.value) {
        clearPreviewState()
      }
      errorMsg.value = err.message || '当前账号暂无法访问该上下文材料，现有内容已保留'
      return
    }
    errorMsg.value =
      err instanceof ApiError
        ? err.message
        : err instanceof Error && err.message
          ? err.message
          : '内容生成请求失败，请稍后重试'
  } finally {
    if (seq === requestSeq) {
      loading.value = false
      activeActionLabel.value = ''
      activeSectionKey.value = ''
      stopElapsedTimer()
      abortCtrl = null
    }
  }
}

function onSectionInput(key: string, event: Event) {
  if (!doc.value) return
  const currentSec = doc.value.sections.find((s) => s.key === key)
  if (currentSec && !editedSectionKeys.value.has(key)) {
    pushSectionHistory(key, currentSec.text || '')
  }
  const val = (event.target as HTMLTextAreaElement).value
  doc.value.sections = doc.value.sections.map((s) => (s.key === key ? { ...s, text: val } : s))
  const next = new Set(editedSectionKeys.value)
  next.add(key)
  editedSectionKeys.value = next
}

async function verifyPreview() {
  const current = doc.value
  const seq = requestSeq
  if (!current || loading.value) return false
  try {
    await api.verifyWritingViewer(store.state.user)
    return current === doc.value && seq === requestSeq
  } catch {
    if (seq !== requestSeq) return false
    // Never clear user's edited preview text on transient network/session check failure.
    errorMsg.value = '暂无法确认登录状态，当前编辑内容已保留在页面中，可先手动复制或刷新页面后重试。'
    return false
  }
}

async function copyText(text: string, label = '已复制到剪贴板') {
  if (!text || !await verifyPreview()) return
  const copied = await copyToClipboard(text)
  store.toast(copied ? label : '复制失败，请手动选中复制', copied ? 'success' : 'error')
}

function handleCopyAll(bodyOnly = false) {
  if (!doc.value) return
  const text = bodyOnly ? buildWritingBodyText(doc.value) : buildSummaryMarkdown(doc.value)
  if (!text) return store.toast('暂无可复制的正文', 'info')
  void copyText(text, bodyOnly ? '已复制正文' : '已复制全文')
}

function handleCopySection(sec: WritingSection) {
  void copyText(`【${sec.label}】\n${sec.text || ''}`.trim(), `已复制「${sec.label}」`)
}

async function handleApplyAll() {
  if (busy.value) return
  applying.value = true
  try {
    if (!await verifyPreview() || !doc.value) return
    emit('apply', JSON.parse(JSON.stringify(doc.value)) as WritingGenerateResponse, completionFor(doc.value))
  } finally {
    applying.value = false
  }
}

async function handleApplySection(sec: WritingSection) {
  if (!await verifyPreview() || !doc.value) return
  emit(
    'apply-section',
    { ...sec },
    JSON.parse(JSON.stringify(doc.value)) as WritingGenerateResponse
  )
}

function openCitation(item: WritingCitation) {
  if (!item.route || !item.route.startsWith('/') || item.route.startsWith('//')) return
  void router.push(item.route)
}

defineExpose({ confirmDiscardEdits })
</script>

<template>
  <section class="ai-writing-panel" :class="{ 'is-compact': compact, 'is-open': expanded, 'is-standalone': extractionDialog }">
    <header class="awp-header">
      <div class="awp-title-wrap">
        <button
          v-if="!extractionDialog"
          type="button"
          class="awp-toggle-btn"
          :aria-expanded="expanded"
          @click="expanded = !expanded"
        >
          <span class="awp-title">{{ title }}</span>
          <span class="awp-chevron" aria-hidden="true">{{ expanded ? '▾' : '▸' }}</span>
        </button>
        <span class="awp-privacy t-xs t-3">
          {{ useLocal ? '仅用站内记录，不调用模型。' : (privacyText || '采用前请核对') }}
        </span>
      </div>

      <div class="awp-controls">
        <AiWritingStatus v-if="loading || !expanded || !doc"
          :result="doc" :busy="loading" :elapsed="elapsedSeconds" :activity="activeActionLabel"
          :local="useLocal" :busy-model="requestModel" />
        <ModelPicker v-model="modelId" :disabled="busy" />
        <select
          v-if="showStyleSelect"
          v-model="style"
          class="select select-sm awp-style-select"
          aria-label="写作风格"
          :disabled="busy"
        >
          <option v-for="opt in availableStyleOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </option>
        </select>
        <button
          v-if="loading"
          type="button"
          class="btn btn-sm"
          @click="cancelInFlight"
        >
          取消请求
        </button>
        <button
          type="button"
          class="btn btn-sm btn-primary"
          :disabled="busy || !canGenerate"
          :title="!canGenerate && disabledReason ? disabledReason : ''"
          @click="runGenerate('generate')"
        >
          <AiMark v-if="!loading" :local="useLocal" />
          {{ loading && !activeSectionKey ? '生成中…' : doc ? regenerateLabel : generateLabel }}
        </button>
      </div>
    </header>

    <div v-if="expanded" ref="resultArea" class="awp-body" tabindex="-1">
      <div v-if="!canGenerate && disabledReason" class="awp-notice awp-notice-info">
        {{ disabledReason }}
      </div>

      <div v-if="errorMsg" class="awp-notice awp-notice-error" role="alert">
        <WritingNotice :text="errorMsg" />
        <button
          type="button"
          class="btn btn-sm"
          :disabled="busy || !canGenerate"
          @click="runGenerate('generate')"
        >
          重试
        </button>
      </div>

      <template v-if="doc">
        <div v-if="doc.stale_during_generation" class="awp-notice awp-notice-info" role="status">
          生成期间业务记录有更新，当前结果已保留，如需最新内容可点击「{{ regenerateLabel }}」。
        </div>
        <div v-if="previewWarnings.length" class="awp-warnings">
          <WritingNotice v-for="(w, idx) in previewWarnings" :key="idx" class="awp-warning-item" :text="w" />
        </div>

        <div class="awp-doc-bar">
          <div class="awp-doc-meta">
            <strong v-if="!extractionDialog" class="t-body">{{ doc.title }}</strong>
            <AiWritingStatus :result="doc" :detailed="editingBody && doc.mode === 'llm'" />
            <span v-if="editedSectionKeys.size" class="tag tag-warning">已手改</span>
            <span v-if="editingBody && (doc.template_name || doc.template_version)" class="tag tag-default t-xs">
              {{ doc.template_name || '标准模板' }}{{ doc.template_version ? ` · ${doc.template_version}` : '' }}
            </span>
            <span v-if="dateRange && scene !== 'knowledge'" class="t-xs t-3 t-num">{{ dateRange }}</span>
          </div>
          <div class="awp-doc-actions">
            <WritingViewSwitch v-model="editingBody" :disabled="busy" />
            <button type="button" class="btn btn-sm" :disabled="busy" @click="handleCopyAll(true)">复制正文</button>
            <slot name="draft-actions" :doc="doc" :busy="busy" :verify="verifyPreview" :done="completionFor(doc)" />
            <button
              v-if="applyLabel"
              type="button"
              class="btn btn-sm btn-primary"
              :disabled="busy"
              @click="handleApplyAll"
            >
              {{ applyLabel }}
            </button>
            <button type="button" class="btn btn-sm btn-ghost" :disabled="busy" @click="confirmDiscardEdits() && collapsePreview()">
              {{ extractionDialog ? '清空并关闭' : '收起并清空' }}
            </button>
          </div>
        </div>

        <WritingOverview v-if="!editingBody" :sections="doc.sections">
          <template v-if="sectionApplyLabel" #action="{ section }">
            <button type="button" class="awp-mini-btn awp-mini-primary" :disabled="busy" @click="handleApplySection(section)">
              {{ sectionApplyLabel }}
            </button>
          </template>
        </WritingOverview>
        <div v-else class="awp-sections">
          <div
            v-for="sec in doc.sections"
            :key="sec.key"
            class="awp-section-card"
            :class="{ 'is-edited': editedSectionKeys.has(sec.key) }"
          >
            <div class="awp-section-head">
              <div class="awp-section-title">
                <strong class="t-xs">{{ sec.label }}</strong>
                <span v-if="editedSectionKeys.has(sec.key)" class="tag tag-warning">已手改</span>
                <span
                  v-else-if="doc.mode === 'llm' && sec.source === 'records'"
                  class="tag tag-default"
                  title="本段已按原始记录保留"
                >
                  按原始记录整理
                </span>
                <AiWritingStatus
                  v-if="loading && activeSectionKey === sec.key"
                  busy :activity="activeActionLabel" :elapsed="elapsedSeconds" :busy-model="requestModel"
                />
                <AiWritingStatus v-else-if="retained?.key !== sec.key && doc.generation?.section === sec.key && !editedSectionKeys.has(sec.key)" :result="doc" />
              </div>
              <div class="awp-section-tools">
                <button
                  v-if="doc.mode === 'llm' && sec.source === 'records' && !useLocal"
                  type="button"
                  class="awp-mini-btn"
                  :disabled="busy || !canGenerate"
                  @click="runGenerate('polish', sec)"
                >
                  重试本段
                </button>
                <button
                  v-for="act in SECTION_ACTIONS"
                  :key="act.value"
                  type="button"
                  class="awp-mini-btn"
                  :disabled="busy || !canGenerate || useLocal"
                  :title="useLocal ? '选择模型后可改写本段' : undefined"
                  @click="runGenerate(act.value, sec)"
                >
                  {{ loading && activeSectionKey === sec.key ? '…' : act.label }}
                </button>
                <button
                  v-if="(sectionHistory[sec.key]?.length || 0) > 0"
                  type="button"
                  class="awp-mini-btn"
                  :disabled="busy"
                  @click="undoSection(sec.key)"
                >
                  撤回
                </button>
                <button type="button" class="awp-mini-btn" :disabled="busy" @click="handleCopySection(sec)">
                  复制
                </button>
                <button
                  v-if="sectionApplyLabel"
                  type="button"
                  class="awp-mini-btn awp-mini-primary"
                  :disabled="busy"
                  @click="handleApplySection(sec)"
                >
                  {{ sectionApplyLabel }}
                </button>
              </div>
            </div>
            <WritingNotice v-if="retained?.key === sec.key" :text="retained.reason" retained />
            <textarea
              class="textarea awp-textarea"
              :rows="compact ? 3 : 4"
              :value="sec.text"
              :aria-label="sec.label"
              :readonly="busy"
              @input="onSectionInput(sec.key, $event)"
            />
          </div>
        </div>

        <div class="awp-foot">
          <span class="t-xs t-2">{{ scene === 'knowledge' ? '仅提炼当前经验，请对照原文核对步骤和适用条件。' : '请核对数字、排期与责任人。' }}</span>
          <button type="button" class="btn btn-sm btn-text" :disabled="busy" @click="handleCopyAll()">复制全文</button>
        </div>
        <details v-if="doc.metrics?.length || doc.suggestions?.length || doc.citations?.length" :key="doc.digest" class="awp-more">
          <summary>查看{{ doc.metrics?.length ? '统计、' : '' }}建议与来源</summary>
          <div v-if="doc.metrics?.length" class="awp-metrics">
            <div v-for="m in doc.metrics" :key="m.key" class="awp-metric-chip">
              <span class="t-xs t-3">{{ m.label }}</span>
              <strong class="t-sm t-num">{{ m.value }}</strong>
            </div>
          </div>
          <div v-if="doc.suggestions?.length || doc.citations?.length" class="awp-extra-grid">
            <div v-if="doc.suggestions?.length" class="awp-subpanel">
              <div class="awp-subpanel-head">
                <strong class="t-xs">建议与下一步（{{ doc.suggestions.length }}）</strong>
                <button
                  type="button"
                  class="awp-mini-btn"
                  :disabled="busy"
                  @click="copyText(doc.suggestions.map((s) => `- ${s}`).join('\n'), '已复制建议列表')"
                >
                  复制建议
                </button>
              </div>
              <ul class="awp-suggestion-list t-xs t-2">
                <li v-for="(sug, i) in doc.suggestions" :key="i">{{ sug }}</li>
              </ul>
            </div>

            <div v-if="doc.citations?.length" class="awp-subpanel">
              <div class="awp-subpanel-head">
                <strong class="t-xs">来源核对（{{ doc.citations.length }}）</strong>
              </div>
              <PagedWritingSources v-slot="{ items }" :sources="doc.citations">
                <ul class="awp-citation-list">
                  <li v-for="(cit, i) in items" :key="i" class="awp-citation-item">
                    <div class="awp-citation-main">
                      <span class="t-xs awp-citation-title">{{ cit.title }}</span>
                      <span v-if="cit.subtitle" class="t-xs t-3">{{ cit.subtitle }}</span>
                    </div>
                    <button
                      v-if="cit.route && cit.route.startsWith('/')"
                      type="button"
                      class="awp-mini-btn awp-mini-link"
                      @click="openCitation(cit)"
                    >
                      查看来源
                    </button>
                  </li>
                </ul>
              </PagedWritingSources>
            </div>
          </div>
        </details>
      </template>

      <div v-else-if="!loading && !errorMsg && emptyHint" class="awp-empty t-xs t-3">
        {{ emptyHint }}
      </div>
    </div>
  </section>
</template>

<style scoped>
.ai-writing-panel {
  min-width: 0;
  overflow-wrap: anywhere;
  border: 1px solid var(--primary-border);
  border-radius: var(--radius);
  background: var(--bg-card);
}

.awp-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 8px 12px;
  background: var(--primary-bg);
  border-radius: var(--radius);
}

.ai-writing-panel.is-open .awp-header {
  border-bottom: 1px solid var(--primary-border);
  border-bottom-left-radius: 0;
  border-bottom-right-radius: 0;
}

.ai-writing-panel.is-compact .awp-header {
  padding: 6px 10px;
}

.awp-title-wrap {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.awp-toggle-btn {
  appearance: none;
  border: 0;
  background: transparent;
  padding: 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--primary-active, var(--primary));
  font-weight: 600;
  font-size: var(--fs-sm);
  cursor: pointer;
}

.awp-chevron {
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.awp-privacy {
  overflow-wrap: anywhere;
}

.awp-controls {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  min-width: 0;
}

.awp-style-select {
  width: auto;
  min-width: 96px;
  height: 28px;
  font-size: var(--fs-xs);
}

.awp-body {
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.awp-notice {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  font-size: var(--fs-xs);
}

.awp-notice-error {
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
}

.awp-notice-info {
  background: var(--bg-subtle, #f8fafc);
  border: 1px solid var(--border);
  color: var(--text-2);
}

.awp-warnings {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.awp-warning-item {
  padding: 6px 10px;
  border-radius: var(--radius-sm);
  background: var(--warning-bg, #fffbeb);
  border: 1px solid var(--warning-border, #fde68a);
  color: var(--text-1);
}

.awp-doc-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.awp-doc-meta {
  display: flex;
  align-items: baseline;
  min-width: 0;
  flex-wrap: wrap;
  gap: 8px;
}

.awp-doc-actions {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  min-width: 0;
  max-width: 100%;
  gap: 6px;
}

.ai-writing-panel.is-standalone { border: 0; }
.ai-writing-panel.is-standalone .awp-header {
  background: none;
  padding: 0 0 10px;
  border-bottom-color: var(--border-2);
}
.ai-writing-panel.is-standalone .awp-body { padding: 12px 0 0; }
.awp-body:focus { outline: none; }
.awp-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  border-top: 1px solid var(--border-2);
  padding-top: 6px;
}
.awp-more > summary { cursor: pointer; color: var(--text-2); font-size: var(--fs-sm); }
.awp-more > div { margin-top: 10px; }

.awp-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.awp-metric-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 8px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border);
  background: var(--bg-subtle, #f8fafc);
}

.awp-sections {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.ai-writing-panel.is-compact .awp-sections {
  grid-template-columns: 1fr;
}

@media (max-width: 1180px) {
  .awp-sections {
    grid-template-columns: 1fr;
  }
}

.awp-section-card {
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 8px;
  background: var(--bg-card);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.awp-section-card.is-edited {
  border-color: var(--warning-border, #f59e0b);
}

.awp-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 4px 6px;
}

.awp-section-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.awp-section-tools {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}

.awp-mini-btn {
  appearance: none;
  border: 1px solid var(--border);
  background: var(--bg-subtle, #f8fafc);
  color: var(--text-2);
  border-radius: var(--radius-sm);
  padding: 1px 6px;
  height: 22px;
  font-size: 11px;
  cursor: pointer;
  white-space: nowrap;
}

.awp-mini-btn:hover:not(:disabled) {
  border-color: var(--primary);
  color: var(--primary);
  background: var(--bg-card);
}

.awp-mini-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.awp-mini-primary {
  border-color: var(--primary-border);
  background: var(--primary-bg);
  color: var(--primary-active, var(--primary));
  font-weight: 500;
}

.awp-mini-link {
  border-color: var(--primary-border);
  color: var(--primary);
}

.awp-textarea {
  width: 100%;
  resize: vertical;
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.awp-extra-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: 8px;
}

.awp-subpanel {
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 8px 10px;
  background: var(--bg-subtle, #f8fafc);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.awp-subpanel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.awp-suggestion-list {
  margin: 0;
  padding-left: 16px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.awp-citation-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 160px;
  overflow: auto;
}

.awp-citation-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 4px 6px;
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  border: 1px solid var(--border-light, var(--border));
}

.awp-citation-main {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.awp-citation-title {
  font-weight: 500;
  color: var(--text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.awp-empty {
  padding: 4px 0;
}
</style>
