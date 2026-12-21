<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, useId, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiError, buildApiUrl, getCookie } from '@/api/client'
import { normalizeMeetingView } from '@/router/navigation'
import { formatServiceError, useAppStore } from '@/stores/app'
import { appBasePath, csrfCookieName, stripAppBase } from '@/utils/basePath'
import {
  bringAssistantSummaryDraft,
  clearAssistantSummaryDraftTransfer
} from '@/utils/assistantDraftTransfer'
import { dateFilterSummaryLabel, parseDateFilterFromQuery, toWorkItemDateQuery } from '@/utils/dateRangeFilter'
import { useModelPreferences } from '@/utils/modelPreferences'
import AiMark from './AiMark.vue'
import ModelPicker from './ModelPicker.vue'
import AssistantMessageBubble, {
  type AssistantAgentInfo,
  type AssistantHistoryTurn,
  type AssistantOriginContext,
  type AssistantToolTrace,
  type ChatMessage,
  type ModelChoiceOption
} from './AssistantMessageBubble.vue'
import type { AssistantCitation, AssistantListMeta, InlineResultList } from './AssistantCitations.vue'
import type { AssistantDraft } from './AssistantDraftCard.vue'
import QuickTodoModal from './QuickTodoModal.vue'

interface AssistantAskResponse {
  answer: string
  mode: 'offline' | 'llm'
  kind?: 'site' | 'chat'
  chat_signature?: string
  context_token?: string
  agent?: AssistantAgentInfo
  list_meta?: AssistantListMeta
  draft?: AssistantDraft
  model_id?: string
  model_label?: string
  fallback_notice?: string
  failure_detail?: string
  reference?: string
  citations?: AssistantCitation[]
  suggestions?: string[]
}

const MAX_QUESTION_LEN = 500
const MAX_HISTORY_MESSAGES = 10
const MAX_STORED_MESSAGES = 40
const SUMMARY_DRAFT_MAX_LEN = 5000

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'open-manual', topic: string): void
}>()

const route = useRoute()
const router = useRouter()
const store = useAppStore()
const titleId = useId()

const modelId = ref('')
const { config, loading, error: modelError, load, effectiveModelId, isUnavailable, modelLabel } = useModelPreferences()

const isQuarterlyRoute = computed(() => route.name === 'quarterly' || route.path.startsWith('/quarterly'))
const isWritingRoute = computed(() => !isQuarterlyRoute.value && route.path.startsWith('/work-summaries'))
const isPrivateRoute = computed(() => isQuarterlyRoute.value || isWritingRoute.value)

const selectedModel = computed(() => effectiveModelId(modelId.value))
const modelBlockedReason = computed(() => {
  if (loading.value) return '正在读取模型，请稍后发送。'
  if (modelId.value === 'local') return ''
  if (!config.value || modelError.value) return '模型读取失败，请重试或改用站内速查。'
  if (isUnavailable(modelId.value) ||
      (!modelId.value && config.value.preference_unavailable && !config.value.model_id)) {
    return '所选模型不可用，请选择其他模型或站内速查。'
  }
  return ''
})
const modelReady = computed(() => !modelBlockedReason.value)
const canChat = computed(() => modelReady.value && selectedModel.value !== 'local')

const statusLabel = computed(() => {
  if (!modelReady.value) return loading.value ? '读取中…' : '模型未就绪'
  if (canChat.value) {
    const label = modelLabel(modelId.value)
    return label ? `AI 助手（${label}）` : 'AI 助手'
  }
  return '站内速查'
})

const availableModels = computed<ModelChoiceOption[]>(() => {
  const list: ModelChoiceOption[] = (config.value?.models || []).map((m) => ({
    id: m.id,
    label: m.label
  }))
  list.push({ id: 'local', label: '站内速查' })
  return list
})

// Single unified conversation thread persisted per login session in sessionStorage.
const messages = ref<ChatMessage[]>([])
const draft = ref('')
const sending = ref(false)
const stageText = ref('')
const isWide = ref(false)
const isPinned = ref(false)
const quickTodoDraft = ref<AssistantDraft | null>(null)
const quickTodoOpen = ref(false)
const pendingConfirmAction = ref<null | {
  kind: 'retry' | 'reask'
  msg: ChatMessage
  question: string
  modelId?: string
}>(null)

const messagesRef = ref<HTMLElement | null>(null)
const inputRef = ref<HTMLTextAreaElement | null>(null)

let msgSeq = 1
let activeController: AbortController | null = null
let activeStreamingMsgId: number | null = null

function storagePrefix(): string {
  return `omt:assistant-thread:${appBasePath()}:`
}

function storageKey(uid?: string | null): string | null {
  const id = uid ?? store.state.user?.id
  if (!id) return null
  return `${storagePrefix()}${id}`
}

function saveThreadToSession() {
  const key = storageKey()
  if (!key || typeof window === 'undefined') return
  try {
    // Never persist server-issued signatures (contextToken / chatSignature / originHistory) or incomplete drafts into sessionStorage.
    const serializable = messages.value
      .filter((m) => !m.streaming)
      .slice(-MAX_STORED_MESSAGES)
      .map(
        ({
          contextToken: _ct,
          chatSignature: _cs,
          originHistory: _oh,
          streaming: _st,
          restoredFromSession: _rs,
          ...safe
        }) => {
          if (safe.stopped || safe.interrupted || safe.error) {
            const { draft: _dr, ...noDraft } = safe
            return noDraft
          }
          return safe
        }
      )
    window.sessionStorage.setItem(key, JSON.stringify({ messages: serializable, wide: isWide.value, pinned: isPinned.value }))
  } catch {
    // Ignore storage quota or privacy-mode errors.
  }
}

function loadThreadFromSession() {
  const key = storageKey()
  if (!key || typeof window === 'undefined') return
  try {
    const raw = window.sessionStorage.getItem(key)
    if (!raw) return
    const parsed = JSON.parse(raw) as { messages?: ChatMessage[]; wide?: boolean; pinned?: boolean }
    if (Array.isArray(parsed.messages)) {
      // Mark every restored message as browse-only and strip any server signature fields.
      messages.value = parsed.messages.slice(-MAX_STORED_MESSAGES).map((m) => {
        const {
          contextToken: _ct,
          chatSignature: _cs,
          originHistory: _oh,
          streaming: _st,
          ...safe
        } = m
        if (safe.stopped || safe.interrupted || safe.error) {
          const { draft: _dr, ...noDraft } = safe
          return { ...noDraft, restoredFromSession: true }
        }
        return { ...safe, restoredFromSession: true }
      })
      const maxId = messages.value.reduce((acc, m) => Math.max(acc, m.id || 0), 0)
      msgSeq = maxId + 1
    }
    if (typeof parsed.wide === 'boolean') isWide.value = parsed.wide
    if (typeof parsed.pinned === 'boolean') isPinned.value = parsed.pinned
  } catch {
    // Ignore malformed stored session data.
  }
}

function clearStoredThread(uid?: string | null, sweepAll = false) {
  if (typeof window === 'undefined') return
  try {
    if (sweepAll) {
      const prefix = storagePrefix()
      const keysToDelete: string[] = []
      for (let i = 0; i < window.sessionStorage.length; i += 1) {
        const k = window.sessionStorage.key(i)
        if (k && k.startsWith(prefix)) keysToDelete.push(k)
      }
      for (const k of keysToDelete) window.sessionStorage.removeItem(k)
      return
    }
    const key = storageKey(uid)
    if (key) window.sessionStorage.removeItem(key)
  } catch {
    // ignore
  }
}

const drawerWidthStyle = computed(() => {
  const px = isWide.value ? 760 : 500
  return { width: `min(100vw, calc(${px}px * var(--ui-scale, 1)))` }
})

function firstQueryString(raw: unknown): string {
  if (typeof raw === 'string') return raw
  if (Array.isArray(raw) && typeof raw[0] === 'string') return raw[0]
  return ''
}

function parsePositiveInt(raw: unknown): number | null {
  const val = firstQueryString(raw).trim()
  if (!/^[1-9]\d*$/.test(val)) return null
  const num = Number(val)
  return Number.isSafeInteger(num) && num > 0 ? num : null
}

const isMinutesRoute = computed(() => /^\/meetings\/[1-9]\d*\/minutes\/?$/.test(route.path))

const quarterlyProjectId = computed<number | null>(() => {
  if (!isQuarterlyRoute.value) return null
  const qScope = firstQueryString(route.query.scope ?? route.query.mode)
  if (qScope !== 'project') return null
  return parsePositiveInt(route.query.project_id)
})

const currentProjectId = computed<number | null>(() => {
  if (isQuarterlyRoute.value) return quarterlyProjectId.value
  const match = route.path.match(/^\/projects\/([1-9]\d*)(?:\/|$)/)
  return match ? Number(match[1]) : null
})

const currentMeetingId = computed<number | null>(() => {
  if (isQuarterlyRoute.value) return null
  const match = route.path.match(/^\/meetings\/([1-9]\d*)(?:\/|$)/)
  if (match) return Number(match[1])
  if (route.path === '/screen') {
    const mid = parsePositiveInt(route.query.mid)
    if (mid !== null) return mid
  }
  return null
})

const currentMinutesEdition = computed<'km' | 'execution' | null>(() => {
  if (!isMinutesRoute.value) return null
  return firstQueryString(route.query.edition) === 'km' ? 'km' : 'execution'
})

const currentMinutesRevision = computed<number | null>(() => {
  if (!isMinutesRoute.value) return null
  return parsePositiveInt(route.query.revision)
})

const todoPage = computed(() => route.path === '/todos')
const todoDates = computed(() => parseDateFilterFromQuery(route.query))
const todoProject = computed(() => parsePositiveInt(route.query.project_id))

const pageBrief = computed<{
  scene: NonNullable<AssistantOriginContext['brief_scene']>
  label: string
  question: string
} | null>(() => {
  if (route.name === 'workbench') {
    return { scene: 'workbench', label: '今日简报', question: '生成今日简报，梳理今天的重点待办和项目风险' }
  }
  if (route.name === 'project-detail' && Number.isSafeInteger(currentProjectId.value)) {
    return {
      scene: 'project',
      label: '一键项目总结',
      question: '一键总结该项目：统计里程碑总数与进展、待办总数与完成率、临期与逾期及阻塞数，并给出下一步行动建议'
    }
  }
  if (route.name === 'projects' && route.query.tab === 'analytics') {
    return { scene: 'analytics', label: '风险分析', question: '分析在办项目的主要风险和需要关注的事项' }
  }
  if (route.name === 'meeting-detail' && Number.isSafeInteger(currentMeetingId.value) &&
      normalizeMeetingView(route.query.view) === 'preview') {
    return { scene: 'agenda', label: '会前看点', question: '整理本场会议的议程重点和风险' }
  }
  return null
})

function askPageBrief() {
  const brief = pageBrief.value
  if (!brief) return
  void sendQuestion(brief.question, {
    overrideContext: { ...captureCurrentOriginContext(), brief_scene: brief.scene }
  })
}

function cloneOriginContext(origin: AssistantOriginContext): AssistantOriginContext {
  return {
    route: origin.route,
    ...(origin.project_id !== undefined ? { project_id: origin.project_id } : {}),
    ...(origin.meeting_id !== undefined ? { meeting_id: origin.meeting_id } : {}),
    ...(origin.note_id !== undefined ? { note_id: origin.note_id } : {}),
    ...(origin.brief_scene ? { brief_scene: origin.brief_scene } : {}),
    ...(origin.summary_action ? { summary_action: origin.summary_action } : {}),
    ...(origin.list_ref_index !== undefined ? { list_ref_index: origin.list_ref_index } : {}),
    ...(origin.edition ? { edition: origin.edition } : {}),
    ...(origin.revision !== undefined ? { revision: origin.revision } : {}),
    ...(origin.todo_filters ? { todo_filters: { ...origin.todo_filters } } : {}),
    ...(origin.project_name ? { project_name: origin.project_name } : {}),
    ...(origin.meeting_title ? { meeting_title: origin.meeting_title } : {})
  }
}

function captureCurrentOriginContext(): AssistantOriginContext {
  // Never capture private personal summary draft content or private parameters.
  if (isWritingRoute.value) return { route: '/work-summaries' }
  if (isQuarterlyRoute.value) {
    return quarterlyProjectId.value !== null
      ? {
          route: '/quarterly',
          project_id: quarterlyProjectId.value,
          project_name: currentProjectName.value
        }
      : { route: '/quarterly' }
  }

  const origin: AssistantOriginContext = {
    route: route.path,
    project_id: currentProjectId.value,
    meeting_id: currentMeetingId.value
  }
  if (currentProjectId.value !== null && currentProjectName.value) {
    origin.project_name = currentProjectName.value
  }
  if (currentMeetingId.value !== null && currentMeetingTitle.value) {
    origin.meeting_title = currentMeetingTitle.value
  }
  if (todoPage.value) {
    origin.todo_filters = {
      ...toWorkItemDateQuery(todoDates.value),
      project_id: todoProject.value ?? undefined,
      archived: route.query.archived === '1' || route.query.archived === 'true' ? '1' : undefined
    }
  }
  if (isMinutesRoute.value) {
    origin.edition = currentMinutesEdition.value || 'execution'
    if (currentMinutesRevision.value !== null) {
      origin.revision = currentMinutesRevision.value
    }
  }
  return origin
}

function toRequestContext(origin: AssistantOriginContext): Record<string, unknown> {
  if (origin.route === '/work-summaries') return { route: '/work-summaries' }
  if (origin.route === '/quarterly') {
    return origin.project_id != null
      ? { route: '/quarterly', project_id: origin.project_id }
      : { route: '/quarterly' }
  }
  const ctx: Record<string, unknown> = {
    route: origin.route,
    project_id: origin.project_id ?? null,
    meeting_id: origin.meeting_id ?? null
  }
  if (origin.todo_filters) ctx.todo_filters = { ...origin.todo_filters }
  if (origin.note_id != null) ctx.note_id = origin.note_id
  if (origin.list_ref_index != null) ctx.list_ref_index = origin.list_ref_index
  if (origin.edition) ctx.edition = origin.edition
  if (origin.revision != null) ctx.revision = origin.revision
  return ctx
}

function deriveRowOriginContext(
  row: AssistantCitation,
  rowIndex: number
): AssistantOriginContext | null {
  const rawRoute = (row.route || '').trim()
  if (rawRoute.startsWith('/') && !rawRoute.startsWith('//') && !rawRoute.includes('\\')) {
    try {
      const parsed = new URL(rawRoute, 'http://localhost')
      const cleanPath = stripAppBase(parsed.pathname)
      const parsedNoteId = parsePositiveInt(
        parsed.searchParams.get('noteId') ?? parsed.searchParams.get('note')
      )
      const projMatch = cleanPath.match(/^\/projects\/([1-9]\d*)(?:\/|$)/)
      if (projMatch) {
        return {
          route: cleanPath,
          project_id: Number(projMatch[1]),
          meeting_id: null,
          ...(parsedNoteId !== null ? { note_id: parsedNoteId } : {}),
          list_ref_index: rowIndex
        }
      }
      const meetMatch = cleanPath.match(/^\/meetings\/([1-9]\d*)(?:\/|$)/)
      if (meetMatch) {
        const isMin = /^\/meetings\/[1-9]\d*\/minutes\/?$/.test(cleanPath)
        const ed = parsed.searchParams.get('edition') === 'km' ? 'km' : 'execution'
        const rev = parsePositiveInt(parsed.searchParams.get('revision'))
        return {
          route: cleanPath,
          project_id: null,
          meeting_id: Number(meetMatch[1]),
          list_ref_index: rowIndex,
          ...(isMin ? { edition: ed, ...(rev !== null ? { revision: rev } : {}) } : {})
        }
      }
    } catch {
      return null
    }
  }
  return null
}

function describeOriginContext(origin?: AssistantOriginContext): string {
  if (!origin) return '未知页面'
  if (origin.project_id != null) {
    return origin.project_name || `项目 #${origin.project_id}`
  }
  if (origin.meeting_id != null) {
    const base = origin.meeting_title || `会议 #${origin.meeting_id}`
    if (origin.edition) {
      const edLabel = origin.edition === 'km' ? 'KM 版' : '执行版'
      const revLabel = origin.revision != null ? ` v${origin.revision}` : ''
      return `${base} · ${edLabel}纪要${revLabel}`
    }
    return base
  }
  if (origin.route === '/work-summaries') return '工作总结页'
  if (origin.route === '/quarterly') return '季度总结页'
  if (origin.route === '/todos') return '待办列表页'
  if (origin.brief_scene === 'workbench') return '工作台'
  if (origin.brief_scene === 'analytics') return '管理分析'
  return origin.route || '全站'
}

const currentProjectName = computed(() => {
  const pid = currentProjectId.value
  if (pid === null) return ''
  const active = store.activeEntityContext.project
  return active && active.id === pid ? active.name : `项目 #${pid}`
})

const currentMeetingTitle = computed(() => {
  const mid = currentMeetingId.value
  if (mid === null) return ''
  const active = store.activeEntityContext.meeting
  return active && active.id === mid ? active.title : `会议 #${mid}`
})

const contextBadgeLabel = computed(() => {
  if (isWritingRoute.value) return '当前页：工作总结'
  if (isQuarterlyRoute.value) {
    return quarterlyProjectId.value !== null
      ? `当前页：季度总结 · ${currentProjectName.value}`
      : '当前页：季度总结'
  }
  if (todoPage.value) return '当前页：待办列表'
  if (currentProjectId.value !== null) return `当前页：${currentProjectName.value}`
  if (currentMeetingId.value !== null) {
    if (isMinutesRoute.value) {
      const edLabel = currentMinutesEdition.value === 'km' ? 'KM 版' : '执行版'
      const revLabel = currentMinutesRevision.value !== null ? ` v${currentMinutesRevision.value}` : ''
      return `当前页：${currentMeetingTitle.value} · ${edLabel}纪要${revLabel}`
    }
    return `当前页：${currentMeetingTitle.value}`
  }
  const pageTitle = typeof route.meta.title === 'string' && route.meta.title ? route.meta.title : ''
  return pageTitle ? `当前页：${pageTitle}` : '全站可查'
})

const contextHint = computed(() => {
  if (isPrivateRoute.value) {
    return '助手不会读取私密草稿。要改写，请点段落旁的「AI 改写」。'
  }
  if (todoPage.value) {
    const scope = [
      todoProject.value ? '已按项目筛选' : '',
      dateFilterSummaryLabel(todoDates.value)
    ].filter(Boolean).join(' · ')
    return scope ? `当前列表筛选：${scope}` : ''
  }
  return ''
})

const quickPrompts = computed<string[]>(() => {
  const conversation = canChat.value ? ['用一个例子解释什么是灰度发布'] : []
  if (todoPage.value) {
    return [
      '本周我有哪些待办？',
      '个人工作强度',
      '这周有哪些项目需要关注？',
      '最近有新增的经验贴吗？',
      ...conversation
    ]
  }
  if (currentProjectId.value !== null) {
    return [
      '这个项目有哪些逾期和风险？',
      '帮我整理这个项目的周会发言',
      '快速了解这个项目',
      '最近有新增的经验贴吗？',
      ...conversation
    ]
  }
  if (currentMeetingId.value !== null) {
    return [
      '快速了解本场会议安排',
      '上周会议安排的工作还有哪些没完成？',
      '帮我整理本周 OPS 会议汇报材料',
      '这周有哪些项目需要关注？',
      ...conversation
    ]
  }
  return [
    '最近有新增的经验贴吗？',
    '这周有哪些项目需要关注？',
    '个人工作强度',
    '全部项目进展',
    ...conversation
  ]
})

const canClear = computed(() => messages.value.length > 0)
const canSubmit = computed(() => modelReady.value && !sending.value && draft.value.trim().length > 0)

const lastRestoredMessageId = computed<number | null>(() => {
  for (let i = messages.value.length - 1; i >= 0; i -= 1) {
    if (messages.value[i]?.restoredFromSession) return messages.value[i]!.id
  }
  return null
})

const hasCrossModelChatNotice = computed(() => {
  if (!modelReady.value) return false
  const curModel = selectedModel.value
  return messages.value.some(
    (m) =>
      m.role === 'assistant' &&
      !m.restoredFromSession &&
      !m.error &&
      !m.streaming &&
      !m.stopped &&
      !m.interrupted &&
      m.kind === 'chat' &&
      Boolean(m.modelId) &&
      m.modelId !== curModel
  )
})

function scrollToBottom(showAnswerStart = false) {
  void nextTick(() => {
    const el = messagesRef.value
    if (!el) return
    el.scrollTop = el.scrollHeight
    const last = el.querySelector<HTMLElement>('.msg-row:last-child')
    if (showAnswerStart && last && last.offsetHeight > el.clientHeight) {
      el.scrollTop += last.getBoundingClientRect().top - el.getBoundingClientRect().top - 8
    }
  })
}

function isCompletedAnswer(msg: ChatMessage): boolean {
  return msg.role === 'assistant' && !msg.restoredFromSession && !msg.error &&
    !msg.streaming && !msg.stopped && !msg.interrupted && Boolean(msg.content.trim())
}

// A follow-up continues the branch the answer was generated from. Display order can include
// unrelated later lists, retried questions, stopped messages and replies from other branches.
function historyThrough(msg: ChatMessage): AssistantHistoryTurn[] {
  if (!isCompletedAnswer(msg) || !msg.sourceQuestion) return []
  const turns: AssistantHistoryTurn[] = [
    ...(msg.originHistory || []),
    { role: 'user', content: msg.sourceQuestion },
    {
      role: 'assistant',
      content: Array.from(msg.content).slice(0, 2000).join(''),
      kind: msg.kind,
      model_id: msg.modelId,
      ...(msg.chatSignature ? { chat_signature: msg.chatSignature } : {}),
      ...(msg.contextToken ? { context_token: msg.contextToken } : {})
    }
  ]
  return turns.slice(-MAX_HISTORY_MESSAGES)
}

function latestHistory(): AssistantHistoryTurn[] {
  for (let i = messages.value.length - 1; i >= 0; i--) {
    const msg = messages.value[i]!
    if (isCompletedAnswer(msg)) return historyThrough(msg)
  }
  return []
}

function siteReference(model: string | undefined, token: string): AssistantHistoryTurn[] {
  return [
    { role: 'user', content: '站内引用' },
    { role: 'assistant', content: '站内引用', kind: 'site', model_id: model, context_token: token }
  ]
}

// All deliveries, including retries and explicit context overrides, pass this same model boundary.
function historyForModel(turns: AssistantHistoryTurn[], model: string): AssistantHistoryTurn[] {
  const out: AssistantHistoryTurn[] = []
  for (let i = 0; i + 1 < turns.length; i += 2) {
    const question = turns[i]!
    const answer = turns[i + 1]!
    if (question.role !== 'user' || answer.role !== 'assistant') continue
    if (answer.model_id === model) {
      if (answer.kind !== 'chat' || answer.chat_signature) out.push({ ...question }, { ...answer })
    } else if (answer.kind === 'site' && answer.context_token) {
      out.push(...siteReference(answer.model_id, answer.context_token))
    }
  }
  return out.slice(-MAX_HISTORY_MESSAGES)
}

function listHistory(msg: ChatMessage): AssistantHistoryTurn[] | null {
  if (!isCompletedAnswer(msg) || !msg.contextToken || !msg.originContext) {
    store.toast('原列表的会话已失效，请重新查询后再选择。', 'info')
    return null
  }
  return siteReference(msg.modelId, msg.contextToken)
}

function parseToolTraces(raw: unknown): AssistantToolTrace[] {
  if (!Array.isArray(raw)) return []
  const out: AssistantToolTrace[] = []
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue
    const obj = item as Record<string, unknown>
    const tool = typeof obj.tool === 'string' ? obj.tool.trim() : ''
    const label = typeof obj.label === 'string' ? obj.label.trim() : tool
    if (!tool && !label) continue
    const scope = typeof obj.scope === 'string' ? obj.scope.trim() : undefined
    const count = typeof obj.count === 'number' && Number.isFinite(obj.count) ? obj.count : undefined
    const status = typeof obj.status === 'string' ? obj.status.trim() : undefined
    out.push({
      tool: tool || label,
      label: label || tool,
      ...(scope ? { scope } : {}),
      ...(count !== undefined ? { count } : {}),
      ...(status ? { status } : {})
    })
  }
  return out
}

function parseAgentInfo(raw: unknown): AssistantAgentInfo | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const obj = raw as Record<string, unknown>
  const tool = typeof obj.tool === 'string' ? obj.tool.trim() : ''
  const label = typeof obj.label === 'string' ? obj.label.trim() : ''
  const scope = typeof obj.scope === 'string' ? obj.scope.trim() : ''
  const planned = Boolean(obj.planned)
  const analyzed = typeof obj.analyzed === 'boolean' ? obj.analyzed : undefined
  const tools_used = parseToolTraces(obj.tools_used)
  if (!label && !scope && !tools_used.length && !planned && analyzed === undefined) return undefined
  return {
    tool,
    label,
    scope,
    planned,
    ...(analyzed !== undefined ? { analyzed } : {}),
    ...(Array.isArray(obj.summary_actions) && obj.summary_actions.every(v => typeof v === 'string')
      ? { summary_actions: obj.summary_actions } : {}),
    ...(tools_used.length > 0 ? { tools_used } : {})
  }
}

function parseDraftInfo(raw: unknown): AssistantDraft | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const obj = raw as Record<string, unknown>
  if (obj.kind !== 'summary' && obj.kind !== 'todo') return undefined
  const text = typeof obj.text === 'string' ? obj.text.trim() : ''
  if (!text) return undefined
  const title = typeof obj.title === 'string' ? obj.title.trim() : ''
  const rawProjectId = Number(obj.project_id)
  const project_id = Number.isSafeInteger(rawProjectId) && rawProjectId > 0 ? rawProjectId : undefined
  const project_name = typeof obj.project_name === 'string' ? obj.project_name.trim() : undefined
  const progress = typeof obj.progress === 'string' ? obj.progress.trim() : undefined
  const risk = typeof obj.risk === 'string' ? obj.risk.trim() : undefined
  const plans = typeof obj.plans === 'string' ? obj.plans.trim() : undefined
  const fields = obj.fields && typeof obj.fields === 'object' ? (obj.fields as AssistantDraft['fields']) : undefined
  return {
    kind: obj.kind,
    title,
    text,
    ...(project_id !== undefined ? { project_id } : {}),
    ...(project_name ? { project_name } : {}),
    ...(progress ? { progress } : {}),
    ...(risk ? { risk } : {}),
    ...(plans ? { plans } : {}),
    ...(fields ? { fields } : {})
  }
}

function inlineResults(
  tool: string | undefined,
  answer: string,
  citations: AssistantCitation[],
  listMeta?: AssistantListMeta,
  generated = false
): InlineResultList | undefined {
  const kind = listMeta?.kind ?? tool
  const path =
    kind === 'notes' || kind === 'search_notes'
      ? '/knowledge'
      : kind === 'meetings' || kind === 'query_meetings'
        ? '/meetings'
        : ''
  const more = listMeta?.more ?? citations[citations.length - 1]
  const rows = listMeta?.rows ?? citations.slice(0, -1)
  if (!path || !more || stripAppBase(more.route.split('?')[0] || '') !== path || !rows.length) return
  const [heading, ...lines] = answer.split('\n')
  const numbered = heading && lines.length === rows.length &&
    lines.every((line, i) => line.startsWith(String(i + 1) + '. '))
  if (numbered && !generated) return { heading, rows, more }
  if (!listMeta?.rows) return
  // A generated explanation may not repeat the ordered list of records the server signed.
  return { heading: path === '/meetings' ? '会议列表' : '经验列表', rows, more, showAnswer: true }
}

function markInterrupted(target: ChatMessage, question: string) {
  target.streaming = false
  target.interrupted = true
  target.draft = undefined
  target.contextToken = undefined
  target.chatSignature = undefined
  target.retryQuestion = question
  if (!target.content.trim()) target.error = '回答在传输过程中意外中断，请点击重试'
}

function applyResponseToMessage(target: ChatMessage, res: AssistantAskResponse, question: string) {
  if (typeof res?.answer !== 'string' || !res.answer.trim()) {
    markInterrupted(target, question)
    return
  }
  if (res.kind === 'chat' && res.mode !== 'llm') {
    target.streaming = false
    target.interrupted = false
    target.stopped = false
    target.content = ''
    target.error = res.answer || '模型未返回回复，请重试或切换其他模型'
    target.retryQuestion = question
    target.reference = res.reference
    return
  }
  const citations = Array.isArray(res?.citations)
    ? res.citations.filter(
        (c): c is AssistantCitation =>
          Boolean(c) && typeof c.title === 'string' && typeof c.route === 'string'
      )
    : []
  const suggestions = Array.isArray(res?.suggestions)
    ? res.suggestions.filter((s): s is string => typeof s === 'string' && s.trim().length > 0)
    : []
  const contextToken =
    typeof res?.context_token === 'string' && res.context_token.trim()
      ? res.context_token
      : undefined
  const agent = parseAgentInfo(res?.agent)
  const draftInfo = parseDraftInfo(res?.draft)
  const answerText = res.answer

  target.streaming = false
  target.interrupted = false
  target.stopped = false
  target.content = answerText
  target.mode = res?.mode === 'llm' ? 'llm' : 'offline'
  target.kind = res.kind ?? 'site'
  target.chatSignature = res.chat_signature
  target.contextToken = contextToken
  target.agent = agent
  target.listMeta = res.list_meta
  target.inlineList = inlineResults(agent?.tool, answerText, citations, res.list_meta, res.mode === 'llm')
  target.draft = draftInfo
  target.modelId = res.model_id || target.modelId || selectedModel.value || 'local'
  target.modelLabel = res.model_label
  target.fallbackNotice = res.fallback_notice || (res.failure_detail ? '已保留站内结果' : '')
  target.failureDetail = res.failure_detail
  target.reference = res.reference
  const list = target.inlineList
  const listRoutes = list && new Set([...list.rows, list.more].map((row) => row.route))
  target.citations = listRoutes ? citations.filter((item) => !listRoutes.has(item.route)) : citations
  target.suggestions = list && res.list_meta
    ? suggestions.filter((item) => item !== '上一页' && item !== '下一页')
    : suggestions
}

async function consumeSseResponse(
  response: Response,
  target: ChatMessage,
  question: string,
  signal: AbortSignal
) {
  const reader = response.body?.getReader()
  if (!reader) {
    throw new Error('无法读取流式响应')
  }
  const decoder = new TextDecoder('utf-8')
  let buffer = ''
  let terminal = false

  const processBlock = (rawBlock: string) => {
    const lines = rawBlock.replace(/\r\n/g, '\n').split('\n')
    let eventName = 'message'
    const dataLines: string[] = []
    for (const line of lines) {
      if (line.startsWith('event:')) eventName = line.slice(6).trim()
      else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart())
    }
    if (!dataLines.length) return
    let payload: Record<string, unknown>
    try {
      payload = JSON.parse(dataLines.join('\n')) as Record<string, unknown>
    } catch {
      return
    }
    if (!payload || typeof payload !== 'object') return
    if (eventName === 'stage') {
      const nextStage =
        typeof payload.text === 'string'
          ? payload.text
          : typeof payload.message === 'string'
            ? payload.message
            : typeof payload.label === 'string'
              ? payload.label
              : ''
      if (nextStage) stageText.value = nextStage
    } else if (eventName === 'meta') {
      if (payload.mode === 'llm' || payload.mode === 'offline') target.mode = payload.mode
      if (payload.kind === 'site' || payload.kind === 'chat') target.kind = payload.kind
      if (typeof payload.model_id === 'string' && payload.model_id) target.modelId = payload.model_id
      if (typeof payload.model_label === 'string') target.modelLabel = payload.model_label
      if (typeof payload.reference === 'string') target.reference = payload.reference
      if (typeof payload.fallback_notice === 'string') target.fallbackNotice = payload.fallback_notice
      const parsedAgent = parseAgentInfo(payload.agent)
      if (parsedAgent) {
        target.agent = parsedAgent
      } else if (Array.isArray(payload.tools_used)) {
        const tools = parseToolTraces(payload.tools_used)
        if (tools.length > 0) {
          target.agent = {
            tool: target.agent?.tool || tools[0]!.tool,
            label: target.agent?.label || tools[0]!.label,
            scope: target.agent?.scope || tools[0]!.scope || '',
            planned: target.agent?.planned ?? false,
            ...(target.agent?.analyzed !== undefined ? { analyzed: target.agent.analyzed } : {}),
            tools_used: tools
          }
        }
      }
    } else if (eventName === 'delta' && typeof payload.text === 'string') {
      stageText.value = ''
      target.content += payload.text
      scrollToBottom()
    } else if (eventName === 'error') {
      terminal = true
      target.streaming = false
      target.content = ''
      target.error = typeof payload.error === 'string' && payload.error.trim()
        ? payload.error : '问答请求失败，请重试'
      if (typeof payload.reference === 'string') target.reference = payload.reference
      target.retryQuestion = question
    } else if (eventName === 'done') {
      terminal = true
      // Only the server's final result can grant access to a draft, references and list actions.
      applyResponseToMessage(target, payload.result as AssistantAskResponse, question)
    }
  }

  try {
    while (!signal.aborted && !terminal) {
      const { done, value } = await reader.read()
      if (signal.aborted) return
      buffer = (buffer + decoder.decode(value, { stream: !done })).replace(/\r\n/g, '\n')
      const blocks = buffer.split('\n\n')
      buffer = blocks.pop() || ''
      if (done && buffer.trim()) blocks.push(buffer)
      for (const block of blocks) {
        if (block.trim()) processBlock(block.trim())
        if (terminal) break
      }
      if (done) break
    }
  } catch (err) {
    if (!signal.aborted && !terminal) markInterrupted(target, question)
    else if (!signal.aborted) throw err
    return
  } finally {
    if (terminal) void reader.cancel().catch(() => {})
  }
  if (!signal.aborted && !terminal) markInterrupted(target, question)
}

async function sendQuestion(
  rawQuestion: string,
  options?: {
    skipAppendUser?: boolean
    overrideContext?: AssistantOriginContext
    overrideHistory?: AssistantHistoryTurn[]
  }
) {
  const question = Array.from(rawQuestion.trim()).slice(0, MAX_QUESTION_LEN).join('')
  if (!question || sending.value || !modelReady.value) return
  pendingConfirmAction.value = null

  const targetModel = selectedModel.value

  const originContext = options?.overrideContext
    ? cloneOriginContext(options.overrideContext)
    : captureCurrentOriginContext()

  const history = historyForModel(options?.overrideHistory ?? latestHistory(), targetModel)

  if (!options?.skipAppendUser) {
    messages.value.push({
      id: msgSeq++,
      role: 'user',
      content: question,
      originContext
    })
  }
  if (!originContext.brief_scene && draft.value.trim() === question) draft.value = ''

  const assistantMsg = reactive<ChatMessage>({
    id: msgSeq++,
    role: 'assistant',
    content: '',
    sourceQuestion: question,
    originContext,
    originHistory: history,
    streaming: true,
    modelId: targetModel
  })
  messages.value.push(assistantMsg)
  activeStreamingMsgId = assistantMsg.id

  sending.value = true
  stageText.value = targetModel === 'local' ? '正在查阅站内记录…' : '正在理解问题…'
  scrollToBottom()

  activeController?.abort()
  const controller = new AbortController()
  activeController = controller

  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream, application/json'
  }
  const csrf = getCookie(csrfCookieName())
  if (csrf) headers['X-CSRFToken'] = csrf

  try {
    const response = await fetch(buildApiUrl('/api/assistant/ask'), {
      method: 'POST',
      credentials: 'same-origin',
      signal: controller.signal,
      headers,
      body: JSON.stringify({
        question,
        model_id: targetModel,
        context: toRequestContext(originContext),
        ...(originContext.brief_scene ? { brief_scene: originContext.brief_scene } : {}),
        ...(originContext.summary_action && targetModel !== 'local' ? { summary_action: originContext.summary_action } : {}),
        history
      })
    })

    if (controller.signal.aborted) return

    const contentType = (response.headers.get('Content-Type') || '').toLowerCase()
    if (!response.ok) {
      let errMsg = '问答请求失败，请检查网络连接后重试'
      let refCode: string | undefined
      try {
        const errBody = (await response.json()) as { error?: string; reference?: string }
        if (errBody?.error) errMsg = errBody.error
        if (errBody?.reference) refCode = errBody.reference
      } catch {
        // ignore
      }
      throw new ApiError(errMsg, response.status, refCode ? { reference: refCode } : undefined)
    }

    if (contentType.includes('text/event-stream')) {
      await consumeSseResponse(response, assistantMsg, question, controller.signal)
    } else {
      const res = (await response.json()) as AssistantAskResponse
      if (!controller.signal.aborted) {
        applyResponseToMessage(assistantMsg, res, question)
      }
    }
  } catch (err) {
    if (controller.signal.aborted) return
    if (err instanceof ApiError && err.status === 409) void load(true)
    assistantMsg.streaming = false
    assistantMsg.interrupted = false
    assistantMsg.draft = undefined
    assistantMsg.content = ''
    assistantMsg.contextToken = undefined
    assistantMsg.chatSignature = undefined
    assistantMsg.error = formatServiceError(err, '问答请求失败，请检查网络连接后重试')
    assistantMsg.reference = err instanceof ApiError ? err.reference : undefined
    assistantMsg.retryQuestion = question
  } finally {
    if (activeController === controller) {
      if (assistantMsg.streaming) markInterrupted(assistantMsg, question)
      activeController = null
      activeStreamingMsgId = null
      sending.value = false
      stageText.value = ''
      saveThreadToSession()
      scrollToBottom(true)
      if (props.open) {
        void nextTick(() => inputRef.value?.focus({ preventScroll: true }))
      }
    }
  }
}

function stopGeneration() {
  if (!sending.value || !activeController) return
  activeController.abort()
  activeController = null
  sending.value = false
  stageText.value = ''

  if (activeStreamingMsgId !== null) {
    const idx = messages.value.findIndex((m) => m.id === activeStreamingMsgId)
    if (idx >= 0) {
      const msg = messages.value[idx]!
      msg.streaming = false
      msg.draft = undefined
      msg.contextToken = undefined
      msg.chatSignature = undefined
      msg.stopped = true
      msg.retryQuestion = msg.sourceQuestion
      // Page shortcuts leave the composer untouched, including when generation is stopped.
      if (msg.sourceQuestion && !msg.originContext?.brief_scene && !draft.value.trim()) {
        draft.value = msg.sourceQuestion
      }
    }
  }
  activeStreamingMsgId = null

  saveThreadToSession()
  void nextTick(() => inputRef.value?.focus({ preventScroll: true }))
}

function handleSubmit() {
  if (!sending.value && draft.value.trim() && !modelReady.value) {
    store.toast(modelBlockedReason.value, 'info')
    return
  }
  if (!canSubmit.value) return
  const last = messages.value[messages.value.length - 1]
  if (last?.stopped && !last.originContext?.brief_scene && last.retryQuestion === draft.value.trim()) {
    handleRetry(last)
    return
  }
  void sendQuestion(draft.value)
}

function handleRetry(msg: ChatMessage) {
  const q = msg.retryQuestion || msg.sourceQuestion
  if (!q || sending.value || !modelReady.value) return
  if (!hasOriginalRequest(msg)) {
    pendingConfirmAction.value = { kind: 'retry', msg, question: q }
    return
  }
  const idx = messages.value.findIndex((m) => m.id === msg.id)
  if (idx < 0) return
  const last = idx === messages.value.length - 1
  if (last) messages.value.splice(idx, 1)
  void sendQuestion(q, {
    skipAppendUser: last,
    overrideContext: msg.originContext,
    overrideHistory: msg.originHistory
  })
}

function hasOriginalRequest(msg: ChatMessage): boolean {
  return !msg.restoredFromSession && Boolean(msg.originContext && msg.originHistory)
}

function handleReaskWithModel(payload: { msg: ChatMessage; question: string; modelId: string }) {
  if (sending.value || !modelReady.value) return
  if (!hasOriginalRequest(payload.msg)) {
    pendingConfirmAction.value = { kind: 'reask', ...payload }
    return
  }
  modelId.value = payload.modelId
  void sendQuestion(payload.question, {
    overrideContext: payload.msg.originContext,
    overrideHistory: payload.msg.originHistory
  })
}

function confirmPendingAction(useOrigin: boolean) {
  const action = pendingConfirmAction.value
  if (!action || sending.value || !modelReady.value) return
  pendingConfirmAction.value = null
  if (action.msg.originContext?.list_ref_index) {
    store.toast('原列表的会话已失效，请重新查询后再选择。', 'info')
    return
  }
  const overrideContext =
    useOrigin && action.msg.originContext
      ? action.msg.originContext
      : captureCurrentOriginContext()
  if (action.kind === 'reask' && action.modelId !== undefined) {
    modelId.value = action.modelId
    void sendQuestion(action.question, {
      overrideContext,
      overrideHistory: []
    })
    return
  }
  void sendQuestion(action.question, {
    overrideContext,
    overrideHistory: []
  })
}

function prefillPendingActionToInput() {
  const action = pendingConfirmAction.value
  if (!action) return
  draft.value = action.question
  pendingConfirmAction.value = null
  void nextTick(() => inputRef.value?.focus({ preventScroll: true }))
}

function handleFollowUp(msg: ChatMessage, question: string) {
  if (sending.value || !isCompletedAnswer(msg) || !msg.originContext) return
  const history = msg.inlineList || msg.listMeta ? listHistory(msg) : historyThrough(msg)
  if (!history) return
  // Selections and page shortcuts belong only to the original request and its retries.
  const { list_ref_index: _index, note_id: _note, brief_scene: _brief, summary_action: _summary, ...context } = msg.originContext
  const idx = msg.suggestions?.indexOf(question) ?? -1
  const action = msg.agent?.summary_actions?.[idx]
  const followUpContext = action && msg.contextToken && selectedModel.value === msg.modelId
    ? { ...context, summary_action: action } : context
  void sendQuestion(question, { overrideContext: followUpContext, overrideHistory: history })
}

function handleListAction(payload: {
  msg: ChatMessage
  question: string
  row: AssistantCitation
  rowIndex: number
  mode: 'detail' | 'analyze'
}) {
  if (sending.value) return
  const { msg, row, rowIndex } = payload
  const history = listHistory(msg)
  if (!history) return
  const origin = deriveRowOriginContext(row, rowIndex)
  const isMeeting = msg.listMeta?.kind === 'meetings' || row.type === 'meeting'
  if (!origin || msg.inlineList?.rows[rowIndex - 1]?.route !== row.route ||
      !(isMeeting ? origin.meeting_id : origin.note_id)) {
    store.toast('无法确认所选记录，请重新查询后再选择。', 'info')
    return
  }
  void sendQuestion(payload.question, { overrideContext: origin, overrideHistory: history })
}

function handleInputKeydown(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    handleSubmit()
  }
}

function clearConversation(options?: { uid?: string | null; sweepAll?: boolean }) {
  activeController?.abort()
  activeController = null
  activeStreamingMsgId = null
  sending.value = false
  draft.value = ''
  quickTodoOpen.value = false
  quickTodoDraft.value = null
  stageText.value = ''
  pendingConfirmAction.value = null
  messages.value = []
  clearStoredThread(options?.uid, Boolean(options?.sweepAll))
  void nextTick(() => inputRef.value?.focus({ preventScroll: true }))
}

function toggleWide() {
  isWide.value = !isWide.value
  saveThreadToSession()
}

function togglePinned() {
  isPinned.value = !isPinned.value
  saveThreadToSession()
}

async function handleBringSummaryDraft(draftInfo: AssistantDraft) {
  if (draftInfo.kind !== 'summary' || !draftInfo.project_id || draftInfo.project_id <= 0) {
    store.toast('未识别目标项目，请复制正文后前往对应项目手动新建总结', 'info')
    return
  }
  const text = draftInfo.text.trim()
  const sectionFields = [draftInfo.progress, draftInfo.risk, draftInfo.plans]
    .map((v) => (v || '').trim())
    .filter(Boolean)
  const exceedsLimit = sectionFields.length > 0
    ? sectionFields.some((v) => v.length > SUMMARY_DRAFT_MAX_LEN)
    : text.length > SUMMARY_DRAFT_MAX_LEN
  if (exceedsLimit) {
    store.toast(`单栏正文超过 ${SUMMARY_DRAFT_MAX_LEN} 字上限，未自动带入，请先复制精简后再填写`, 'info', 3800)
    return
  }
  const ok = await bringAssistantSummaryDraft(router, {
    projectId: draftInfo.project_id,
    title: draftInfo.title,
    text,
    progress: draftInfo.progress,
    risk: draftInfo.risk,
    plans: draftInfo.plans
  })
  if (ok) {
    if (!isPinned.value) emit('close')
  } else {
    store.toast('未能跳转到项目总结页，请复制正文后手动填写', 'info')
  }
}

function handleOpenQuickTodo(draftInfo: AssistantDraft) {
  quickTodoDraft.value = draftInfo
  quickTodoOpen.value = true
}

function handleCitationClick(citation: AssistantCitation) {
  const target = (citation.route || '').trim()
  if (!target) return
  if (target === '#manual' || target.startsWith('#manual')) {
    emit('open-manual', citation.title.replace(/^使用手册\s*·\s*/, ''))
    return
  }
  if (target.startsWith('/') && !target.startsWith('//') && !target.includes('\\')) {
    try {
      const base =
        typeof window !== 'undefined' && window.location?.origin && window.location.origin !== 'null'
          ? window.location.origin
          : 'http://localhost'
      const parsed = new URL(target, base)
      if (parsed.origin !== base) return
      const cleanPath = stripAppBase(parsed.pathname)
      if (!cleanPath.startsWith('/') || cleanPath.startsWith('//')) return
      const query: Record<string, string | string[]> = {}
      parsed.searchParams.forEach((value, key) => {
        const existing = query[key]
        if (existing === undefined) query[key] = value
        else if (Array.isArray(existing)) existing.push(value)
        else query[key] = [existing, value]
      })
      const targetLocation = { path: cleanPath, query, hash: parsed.hash || undefined }
      const resolved = router.resolve(targetLocation)
      // When pinned on wide screen, keep the drawer open while navigating left page!
      if (!isPinned.value) emit('close')
      if (resolved.fullPath !== route.fullPath) {
        void router.push(targetLocation)
      }
    } catch {
      // ignore invalid citation route
    }
  }
}

function onGlobalKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && props.open && !isPinned.value && !quickTodoOpen.value) {
    if (event.defaultPrevented || document.querySelector('dialog[open]')) return
    event.preventDefault()
    emit('close')
  }
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      window.addEventListener('keydown', onGlobalKeydown)
      void load(!loading.value)
      void nextTick(() => {
        scrollToBottom()
        inputRef.value?.focus({ preventScroll: true })
      })
    } else {
      window.removeEventListener('keydown', onGlobalKeydown)
    }
  }
)

watch(
  [() => store.state.user?.id, () => store.state.user?.role, () => store.state.user?.active],
  ([newId], [oldId]) => {
    if (oldId && oldId !== newId) {
      modelId.value = ''
      clearAssistantSummaryDraftTransfer()
      // Explicitly purge previous account's sessionStorage key (and sweep all keys on logout).
      clearConversation({ uid: oldId, sweepAll: !newId })
    } else if (!newId) {
      clearConversation({ sweepAll: true })
    }
    if (newId) {
      loadThreadFromSession()
    }
  }
)

watch(
  () => store.assistantRequest.seq,
  async (seq) => {
    if (seq <= 0) return
    const pid = store.assistantRequest.projectId
    const pname = store.assistantRequest.projectName
    const q = store.assistantRequest.question
    if (!pid || !q) return
    await nextTick()
    if (!config.value || loading.value) {
      await load(false)
    }
    if (sending.value) {
      stopGeneration()
    }
    void sendQuestion(q, {
      overrideContext: {
        route: `/projects/${pid}`,
        project_id: pid,
        project_name: pname,
        brief_scene: 'project'
      },
      overrideHistory: []
    })
  }
)

onMounted(() => {
  loadThreadFromSession()
  if (props.open) {
    window.addEventListener('keydown', onGlobalKeydown)
    void load(true)
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onGlobalKeydown)
  activeController?.abort()
  activeController = null
})
</script>

<template>
  <Teleport to="body">
    <div
      v-if="!isPinned"
      class="mask assistant-mask"
      :class="{ show: open }"
      @click="emit('close')"
    />
    <aside
      class="drawer assistant-drawer"
      :class="{ show: open, 'is-pinned': isPinned }"
      :style="drawerWidthStyle"
      role="dialog"
      :aria-modal="!isPinned"
      :aria-labelledby="titleId"
      :aria-hidden="!open"
    >
      <header class="assistant-hd">
        <div class="assistant-hd-left">
          <span class="assistant-brand-icon" aria-hidden="true">
            <AiMark :local="!canChat" />
          </span>
          <div class="assistant-title-wrap">
            <span :id="titleId" class="assistant-title">工具助手</span>
            <span class="tag assistant-engine-tag" :class="canChat ? 'tag-success' : 'tag-processing'">
              {{ statusLabel }}
            </span>
          </div>
        </div>
        <div class="assistant-hd-actions">
          <button
            type="button"
            class="btn btn-sm assistant-tool-btn hide-narrow"
            :class="{ 'is-active': isPinned }"
            :title="isPinned ? '取消固定（点来源自动收起）' : '固定并排（点来源不关闭抽屉）'"
            @click="togglePinned"
          >
            {{ isPinned ? '已固定' : '固定' }}
          </button>
          <button
            type="button"
            class="btn btn-sm assistant-tool-btn hide-narrow"
            :title="isWide ? '恢复窄栏（500px）' : '展开宽栏（760px）'"
            @click="toggleWide"
          >
            {{ isWide ? '收窄' : '加宽' }}
          </button>
          <button
            type="button"
            class="btn btn-sm assistant-clear-btn"
            :disabled="!canClear"
            @click="clearConversation()"
          >
            清空
          </button>
          <button
            type="button"
            class="btn btn-text modal-close assistant-close-btn"
            aria-label="关闭工具助手"
            @click="emit('close')"
          >
            ✕
          </button>
        </div>
      </header>

      <div class="assistant-context-bar" aria-live="polite">
        <div class="assistant-context-main">
          <span class="assistant-context-dot" aria-hidden="true" />
          <strong class="assistant-context-value">{{ contextBadgeLabel }}</strong>
          <button
            v-if="pageBrief"
            type="button"
            class="btn btn-sm assistant-brief-btn"
            :data-brief-scene="pageBrief.scene"
            :title="pageBrief.question"
            :disabled="sending || !modelReady"
            @click="askPageBrief"
          >
            {{ pageBrief.label }} <span aria-hidden="true">→</span>
          </button>
        </div>
        <p v-if="contextHint" class="assistant-context-hint">{{ contextHint }}</p>
      </div>

      <div ref="messagesRef" class="assistant-messages">
        <section v-if="messages.length === 0" class="assistant-welcome">
          <div class="assistant-quick-block">
            <div class="assistant-section-label">常用问题</div>
            <div class="assistant-quick-list">
              <button
                v-for="prompt in quickPrompts"
                :key="prompt"
                type="button"
                class="assistant-quick-pill"
                :disabled="sending || !modelReady"
                @click="sendQuestion(prompt)"
              >
                <span class="assistant-quick-text">{{ prompt }}</span>
                <span class="assistant-quick-arrow" aria-hidden="true">→</span>
              </button>
            </div>
          </div>
        </section>

        <div v-else class="assistant-thread">
          <template v-for="msg in messages" :key="msg.id">
            <AssistantMessageBubble
              :msg="msg"
              :sending="sending || !modelReady"
              :available-models="availableModels"
              @retry="handleRetry"
              @reask-with-model="handleReaskWithModel"
              @open-citation="handleCitationClick"
              @quick-ask="handleFollowUp(msg, $event)"
              @list-action="handleListAction"
              @bring-summary="handleBringSummaryDraft"
              @create-todo="handleOpenQuickTodo"
            />
            <div
              v-if="msg.id === lastRestoredMessageId"
              class="assistant-restored-divider"
              role="status"
            >
              <span>以上为本地浏览记录，追问时会重新查询。</span>
            </div>
          </template>

          <div v-if="sending && stageText" class="msg-row is-assistant" aria-live="polite">
            <div class="msg-bubble msg-bubble-loading">
              <span class="loading-dots" aria-hidden="true"><i /><i /><i /></span>
              <span>{{ stageText }}</span>
            </div>
          </div>
        </div>
      </div>

      <!-- Explicit confirmation bar when retrying/re-asking a restored or contextless history message -->
      <div v-if="pendingConfirmAction" class="assistant-confirm-bar" role="alert">
        <p class="assistant-confirm-text">
          <template v-if="pendingConfirmAction.msg.originContext?.list_ref_index">
            原列表已失效。请重新查询，或在问题中写明具体对象。
          </template>
          <template v-else-if="pendingConfirmAction.msg.originContext">
            刷新后原对话已失效。按原范围（{{
              describeOriginContext(pendingConfirmAction.msg.originContext)
            }}）重新提问？
          </template>
          <template v-else>
            原查询范围已丢失，请确认范围后再提问。
          </template>
        </p>
        <div class="assistant-confirm-actions">
          <button
            v-if="pendingConfirmAction.msg.originContext && !pendingConfirmAction.msg.originContext.list_ref_index"
            type="button"
            class="btn btn-primary btn-sm"
            :disabled="sending || !modelReady"
            @click="confirmPendingAction(true)"
          >
            按原范围重新提问
          </button>
          <button
            v-else-if="!pendingConfirmAction.msg.originContext"
            type="button"
            class="btn btn-primary btn-sm"
            :disabled="sending || !modelReady"
            @click="confirmPendingAction(false)"
          >
            按当前页重新提问
          </button>
          <button
            type="button"
            class="btn btn-sm"
            @click="prefillPendingActionToInput"
          >
            填入输入框
          </button>
          <button
            type="button"
            class="btn btn-text btn-sm"
            @click="pendingConfirmAction = null"
          >
            取消
          </button>
        </div>
      </div>

      <footer class="assistant-ft">
        <div v-if="open" class="assistant-model-bar">
          <ModelPicker v-model="modelId" local-label="站内速查" :disabled="sending" />
          <button
            v-if="config && modelError && !loading"
            type="button" class="btn btn-sm" :disabled="sending" @click="load(true)"
          >
            重新读取模型
          </button>
          <button
            v-if="!modelReady && !loading"
            type="button" class="btn btn-sm" :disabled="sending" @click="modelId = 'local'"
          >
            改用站内速查
          </button>
          <span v-if="!modelReady" class="assistant-model-hint" role="status">{{ modelBlockedReason }}</span>
          <span v-else-if="hasCrossModelChatNotice" class="assistant-model-hint">
            切换模型不转发之前的普通对话
          </span>
        </div>
        <textarea
          ref="inputRef"
          v-model="draft"
          class="textarea assistant-input"
          rows="2"
          :maxlength="MAX_QUESTION_LEN"
          :placeholder="canChat ? '问项目、待办、经验、成员任务，或直接对话…' : '输入全站问题或关键词…'"
          aria-label="向工具助手提问"
          @keydown="handleInputKeydown"
        />
        <div class="assistant-ft-bar">
          <div class="assistant-ft-meta">
            <span>Enter 发送 · Shift+Enter 换行</span>
            <span v-if="draft.length > 0" class="t-num assistant-char-count">
              {{ draft.length }}/{{ MAX_QUESTION_LEN }}
            </span>
          </div>
          <button
            v-if="sending"
            type="button"
            class="btn btn-sm assistant-stop-btn"
            @click="stopGeneration"
          >
            停止生成
          </button>
          <button
            v-else
            type="button"
            class="btn btn-primary btn-sm assistant-send-btn"
            :disabled="!canSubmit"
            @click="handleSubmit"
          >
            发送
          </button>
        </div>
      </footer>
    </aside>

    <QuickTodoModal
      :open="quickTodoOpen"
      :draft="quickTodoDraft"
      @close="quickTodoOpen = false"
    />
  </Teleport>
</template>

<style scoped>
.assistant-mask {
  z-index: 95;
}

.assistant-drawer {
  z-index: 105;
  background: var(--bg-page);
  transition: width 0.2s ease, transform 0.22s ease;
}

.assistant-drawer.is-pinned {
  box-shadow: -6px 0 24px rgba(15, 23, 42, 0.14);
  border-left: 1px solid var(--border);
}

.assistant-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg-card);
  border-bottom: 1px solid var(--border);
  flex-shrink: 0;
}

.assistant-hd-left {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
}

.assistant-brand-icon {
  width: 26px;
  height: 26px;
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius);
  background: var(--primary-bg);
}

.assistant-title-wrap {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  min-width: 0;
}

.assistant-title {
  font-size: var(--fs-h3);
  font-weight: 600;
  color: var(--text-1);
  line-height: 1.25;
}

.assistant-engine-tag {
  font-weight: 500;
  max-width: 16em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.assistant-hd-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}

.assistant-tool-btn,
.assistant-clear-btn {
  font-size: var(--fs-xs);
  padding: 3px 8px;
}

.assistant-tool-btn.is-active {
  border-color: var(--primary);
  background: var(--primary-bg);
  color: var(--primary-active);
}

@media (max-width: 960px) {
  .hide-narrow {
    display: none;
  }
}

.assistant-context-bar {
  padding: var(--sp-2) var(--sp-4);
  background: var(--bg-card);
  border-bottom: 1px solid var(--border-2);
  flex-shrink: 0;
}

.assistant-context-main {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.assistant-context-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--primary);
  flex-shrink: 0;
}

.assistant-context-value {
  color: var(--primary-active);
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.assistant-brief-btn {
  flex-shrink: 0;
  margin-left: auto;
  padding: 3px 9px;
  border-color: transparent;
  background: var(--primary-bg);
  color: var(--primary-active);
  font-size: var(--fs-xs);
}

.assistant-context-hint {
  margin: 3px 0 0 13px;
  font-size: var(--fs-xs);
  color: var(--text-3);
  line-height: 1.45;
}

.assistant-messages {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: var(--sp-5) 4.4%;
  background: var(--bg-card);
  display: flex;
  flex-direction: column;
}

.assistant-welcome {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.assistant-section-label {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-3);
  margin-bottom: var(--sp-2);
}

.assistant-quick-list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.assistant-quick-pill {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  width: 100%;
  text-align: left;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  color: var(--text-1);
  font-size: var(--fs-sm);
  line-height: 1.45;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}

.assistant-quick-pill:hover:not(:disabled) {
  border-color: var(--primary-border);
  background: var(--primary-bg);
  color: var(--primary-active);
}

.assistant-quick-pill:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.assistant-quick-arrow {
  color: var(--primary);
  flex-shrink: 0;
}

.assistant-thread {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: var(--sp-5);
}

.msg-row {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
}

.msg-bubble-loading {
  border-radius: var(--radius-lg);
  padding: var(--sp-2) var(--sp-3);
  font-size: var(--fs-sm);
  background: var(--bg-card);
  border: 1px solid var(--border);
  color: var(--text-2);
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
}

.loading-dots {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.loading-dots i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--primary);
  display: inline-block;
  animation: assistant-dot-pulse 1.2s infinite ease-in-out;
}

.loading-dots i:nth-child(2) {
  animation-delay: 0.2s;
}

.loading-dots i:nth-child(3) {
  animation-delay: 0.4s;
}

@keyframes assistant-dot-pulse {
  0%, 80%, 100% { opacity: 0.3; transform: scale(0.85); }
  40% { opacity: 1; transform: scale(1); }
}

.assistant-ft {
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg-card);
  border-top: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  flex-shrink: 0;
}

.assistant-model-bar {
  display: flex;
  align-items: center;
  gap: 4px 10px;
  flex-wrap: wrap;
  min-width: 0;
}

.assistant-model-hint {
  font-size: var(--fs-xs);
  color: var(--text-3);
  line-height: 1.4;
}

.assistant-restored-divider {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin: var(--sp-1) 0;
  font-size: var(--fs-xs);
  color: var(--text-3);
  text-align: center;
}

.assistant-restored-divider::before,
.assistant-restored-divider::after {
  content: '';
  flex: 1;
  height: 1px;
  background: var(--border-2);
}

.assistant-confirm-bar {
  padding: var(--sp-2) var(--sp-4);
  background: var(--warning-bg);
  border-top: 1px solid var(--warning-border);
  color: var(--warning-text);
  display: flex;
  flex-direction: column;
  gap: 6px;
  flex-shrink: 0;
}

.assistant-confirm-text {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.assistant-confirm-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.assistant-input {
  min-height: 64px;
  max-height: 140px;
  resize: none;
  font-size: var(--fs-sm);
  line-height: 1.55;
}

.assistant-ft-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
}

.assistant-ft-meta {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.assistant-char-count {
  color: var(--text-3);
}

.assistant-send-btn,
.assistant-stop-btn {
  min-width: 78px;
}

.assistant-stop-btn {
  background: var(--error-bg);
  border-color: var(--error-border, var(--error-text));
  color: var(--error-text);
  font-weight: 500;
}

.assistant-stop-btn:hover {
  filter: brightness(0.96);
}

@media (prefers-reduced-motion: reduce) {
  .loading-dots i {
    animation: none;
    opacity: 0.8;
  }
}
</style>
