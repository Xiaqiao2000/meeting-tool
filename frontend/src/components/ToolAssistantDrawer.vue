<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { apiRequest } from '@/api/client'
import { formatServiceError, useAppStore } from '@/stores/app'
import { copyText } from '@/utils/clipboard'

interface AssistantConfigResponse {
  llm_enabled: boolean
  model_label: string
}

interface AssistantCitation {
  type: string
  title: string
  subtitle: string
  route: string
}

interface AssistantAskResponse {
  answer: string
  mode: 'offline' | 'llm'
  fallback_notice?: string
  citations?: AssistantCitation[]
  suggestions?: string[]
}

interface ChatMessage {
  id: number
  role: 'user' | 'assistant'
  content: string
  mode?: 'offline' | 'llm'
  fallbackNotice?: string
  citations?: AssistantCitation[]
  suggestions?: string[]
  error?: string
  retryQuestion?: string
}

interface InlineSegment {
  type: 'text' | 'strong' | 'code'
  text: string
}

type AnswerBlock =
  | { type: 'heading'; segments: InlineSegment[] }
  | { type: 'ul'; items: InlineSegment[][] }
  | { type: 'ol'; items: InlineSegment[][] }
  | { type: 'paragraph'; lines: InlineSegment[][] }

const MAX_QUESTION_LEN = 500
const MAX_HISTORY_MESSAGES = 10

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'open-manual'): void
}>()

const route = useRoute()
const router = useRouter()
const store = useAppStore()
const titleId = useId()

const configLoaded = ref(false)
const llmEnabled = ref(false)
const modelLabel = ref('本地离线知识引擎')

const messages = ref<ChatMessage[]>([])
const draft = ref('')
const sending = ref(false)
const copiedMessageId = ref<number | null>(null)

const messagesRef = ref<HTMLElement | null>(null)
const inputRef = ref<HTMLTextAreaElement | null>(null)

let msgSeq = 1
let copyResetTimer: number | undefined
let activeController: AbortController | null = null

const currentProjectId = computed<number | null>(() => {
  const match = route.path.match(/^\/projects\/([1-9]\d*)(?:\/|$)/)
  return match ? Number(match[1]) : null
})

const currentMeetingId = computed<number | null>(() => {
  const match = route.path.match(/^\/meetings\/([1-9]\d*)(?:\/|$)/)
  if (match) return Number(match[1])
  if (route.path === '/screen') {
    const mid = route.query.mid
    if (typeof mid === 'string' && /^[1-9]\d*$/.test(mid)) {
      return Number(mid)
    }
  }
  return null
})

const contextBadgeLabel = computed(() => {
  if (currentProjectId.value !== null) return `本项目 #${currentProjectId.value}`
  if (currentMeetingId.value !== null) return `本场会议 #${currentMeetingId.value}`
  const pageTitle = typeof route.meta.title === 'string' && route.meta.title ? route.meta.title : ''
  return pageTitle ? `全站 · ${pageTitle}` : '全站'
})

const contextHint = computed(() => {
  if (currentProjectId.value !== null) {
    return '提问「这个项目 / 风险 / 经验」时将自动锁定当前项目上下文'
  }
  if (currentMeetingId.value !== null) {
    return '提问「本场会议 / 议程 / 纪要」时将自动锁定当前会议上下文'
  }
  return '可检索项目、留言板经验、我的待办、会议纪要与使用手册'
})

const quickPrompts = computed<string[]>(() => {
  if (currentProjectId.value !== null) {
    return [
      '快速了解这个项目',
      '这个项目有哪些逾期和风险？',
      '查看项目留言板经验',
      '怎么导出项目 Excel？'
    ]
  }
  if (currentMeetingId.value !== null) {
    return [
      '快速了解本场会议安排',
      '本场会议有哪些议程和重点？',
      '怎么生成和导出会议纪要？',
      '我有哪些逾期或阻塞待办？'
    ]
  }
  return [
    '我有哪些逾期或阻塞待办？',
    '怎么把待办转 Jira？',
    '待办逾期提醒怎么配置？',
    '最近的会议有哪些？'
  ]
})

const canClear = computed(() => messages.value.length > 0)
const canSubmit = computed(() => !sending.value && draft.value.trim().length > 0)

function parseInlineSegments(line: string): InlineSegment[] {
  const segments: InlineSegment[] = []
  const tokenRegex = /(\*\*[^*\n]+?\*\*|`[^`\n]+?`)/g
  let lastIndex = 0
  let match: RegExpExecArray | null

  while ((match = tokenRegex.exec(line)) !== null) {
    if (match.index > lastIndex) {
      segments.push({ type: 'text', text: line.slice(lastIndex, match.index) })
    }
    const token = match[0]
    if (token.startsWith('**') && token.endsWith('**') && token.length > 4) {
      segments.push({ type: 'strong', text: token.slice(2, -2) })
    } else if (token.startsWith('`') && token.endsWith('`') && token.length > 2) {
      segments.push({ type: 'code', text: token.slice(1, -1) })
    } else {
      segments.push({ type: 'text', text: token })
    }
    lastIndex = tokenRegex.lastIndex
  }

  if (lastIndex < line.length) {
    segments.push({ type: 'text', text: line.slice(lastIndex) })
  }
  if (segments.length === 0) {
    segments.push({ type: 'text', text: line })
  }
  return segments
}

function parseAnswerBlocks(raw: string): AnswerBlock[] {
  const normalized = (raw || '').replace(/\r\n/g, '\n').trim()
  if (!normalized) return []

  const lines = normalized.split('\n')
  const blocks: AnswerBlock[] = []
  let paragraphLines: InlineSegment[][] = []
  let ulItems: InlineSegment[][] = []
  let olItems: InlineSegment[][] = []

  const flushParagraph = () => {
    if (paragraphLines.length > 0) {
      blocks.push({ type: 'paragraph', lines: paragraphLines })
      paragraphLines = []
    }
  }
  const flushUl = () => {
    if (ulItems.length > 0) {
      blocks.push({ type: 'ul', items: ulItems })
      ulItems = []
    }
  }
  const flushOl = () => {
    if (olItems.length > 0) {
      blocks.push({ type: 'ol', items: olItems })
      olItems = []
    }
  }
  const flushAll = () => {
    flushParagraph()
    flushUl()
    flushOl()
  }

  for (const line of lines) {
    const trimmed = line.trim()
    if (!trimmed) {
      flushAll()
      continue
    }

    const headingMatch = trimmed.match(/^#{1,4}\s+(.+)$/)
    if (headingMatch && headingMatch[1]) {
      flushAll()
      blocks.push({ type: 'heading', segments: parseInlineSegments(headingMatch[1].trim()) })
      continue
    }

    const ulMatch = trimmed.match(/^(?:[-*•·])\s+(.+)$/)
    if (ulMatch && ulMatch[1]) {
      flushParagraph()
      flushOl()
      ulItems.push(parseInlineSegments(ulMatch[1].trim()))
      continue
    }

    const olMatch = trimmed.match(/^\d+[.)、]\s+(.+)$/)
    if (olMatch && olMatch[1]) {
      flushParagraph()
      flushUl()
      olItems.push(parseInlineSegments(olMatch[1].trim()))
      continue
    }

    flushUl()
    flushOl()
    paragraphLines.push(parseInlineSegments(trimmed))
  }

  flushAll()
  return blocks
}

function citationTypeLabel(type: string): string {
  switch (type) {
    case 'manual':
      return '使用手册'
    case 'note':
      return '项目经验'
    case 'project':
      return '项目'
    case 'todo':
      return '待办'
    case 'summary':
      return '项目总结'
    case 'event':
      return '生产事件'
    case 'meeting':
      return '会议'
    default:
      return '相关来源'
  }
}

function citationTagClass(type: string): string {
  switch (type) {
    case 'manual':
      return 'tag-processing'
    case 'note':
      return 'tag-success'
    case 'event':
      return 'tag-warning'
    case 'todo':
      return 'tag-processing'
    default:
      return 'tag-default'
  }
}

function scrollToBottom() {
  void nextTick(() => {
    const el = messagesRef.value
    if (el) {
      el.scrollTop = el.scrollHeight
    }
  })
}

async function loadConfig() {
  if (configLoaded.value) return
  try {
    const res = await apiRequest<AssistantConfigResponse>('/api/assistant/config')
    llmEnabled.value = Boolean(res?.llm_enabled)
    modelLabel.value =
      typeof res?.model_label === 'string' && res.model_label.trim()
        ? res.model_label.trim()
        : llmEnabled.value
          ? '内网大模型增强'
          : '本地离线知识引擎'
    configLoaded.value = true
  } catch {
    llmEnabled.value = false
    modelLabel.value = '本地离线知识引擎'
  }
}

function buildHistoryPayload(): Array<{ role: 'user' | 'assistant'; content: string }> {
  const valid = messages.value.filter(
    (m) => !m.error && m.content.trim().length > 0 && (m.role === 'user' || m.role === 'assistant')
  )
  return valid.slice(-MAX_HISTORY_MESSAGES).map((m) => ({
    role: m.role,
    content: m.content
  }))
}

async function sendQuestion(rawQuestion: string, options?: { skipAppendUser?: boolean }) {
  const question = rawQuestion.trim().slice(0, MAX_QUESTION_LEN)
  if (!question || sending.value) return

  const history = buildHistoryPayload()
  if (!options?.skipAppendUser) {
    messages.value.push({
      id: msgSeq++,
      role: 'user',
      content: question
    })
  }
  draft.value = ''
  sending.value = true
  scrollToBottom()

  activeController?.abort()
  const controller = new AbortController()
  activeController = controller

  try {
    const res = await apiRequest<AssistantAskResponse>('/api/assistant/ask', {
      method: 'POST',
      signal: controller.signal,
      body: {
        question,
        context: {
          route: route.path,
          project_id: currentProjectId.value,
          meeting_id: currentMeetingId.value
        },
        history
      }
    })

    if (controller.signal.aborted) return

    const citations = Array.isArray(res?.citations)
      ? res.citations.filter(
          (c): c is AssistantCitation =>
            Boolean(c) && typeof c.title === 'string' && typeof c.route === 'string'
        )
      : []
    const suggestions = Array.isArray(res?.suggestions)
      ? res.suggestions.filter((s): s is string => typeof s === 'string' && s.trim().length > 0)
      : []

    messages.value.push({
      id: msgSeq++,
      role: 'assistant',
      content:
        typeof res?.answer === 'string' && res.answer.trim()
          ? res.answer
          : '暂未检索到相关内容，请换个关键词试试。',
      mode: res?.mode === 'llm' ? 'llm' : 'offline',
      fallbackNotice:
        typeof res?.fallback_notice === 'string' && res.fallback_notice.trim()
          ? res.fallback_notice.trim()
          : undefined,
      citations,
      suggestions
    })
  } catch (err) {
    if (controller.signal.aborted) return
    const errText = formatServiceError(err, '问答请求失败，请检查网络连接后重试')
    messages.value.push({
      id: msgSeq++,
      role: 'assistant',
      content: '',
      error: errText,
      retryQuestion: question
    })
  } finally {
    if (activeController === controller) {
      activeController = null
    }
    sending.value = false
    scrollToBottom()
  }
}

function handleSubmit() {
  if (!canSubmit.value) return
  void sendQuestion(draft.value)
}

function handleRetry(msg: ChatMessage) {
  if (!msg.retryQuestion || sending.value) return
  const idx = messages.value.findIndex((m) => m.id === msg.id)
  if (idx >= 0) {
    messages.value.splice(idx, 1)
  }
  void sendQuestion(msg.retryQuestion, { skipAppendUser: true })
}

function handleInputKeydown(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    handleSubmit()
  }
}

function clearConversation() {
  activeController?.abort()
  activeController = null
  sending.value = false
  messages.value = []
  copiedMessageId.value = null
  void nextTick(() => {
    inputRef.value?.focus({ preventScroll: true })
  })
}

async function handleCopyAnswer(msg: ChatMessage) {
  if (!msg.content) return
  const ok = await copyText(msg.content)
  if (ok) {
    copiedMessageId.value = msg.id
    if (copyResetTimer !== undefined) window.clearTimeout(copyResetTimer)
    copyResetTimer = window.setTimeout(() => {
      if (copiedMessageId.value === msg.id) copiedMessageId.value = null
    }, 1800)
    store.toast('已复制回答内容', 'success')
  } else {
    store.toast('复制失败，请手动选中复制', 'error')
  }
}

function handleCitationClick(citation: AssistantCitation) {
  const target = (citation.route || '').trim()
  if (!target) return
  if (target === '#manual' || target.startsWith('#manual')) {
    emit('open-manual')
    return
  }
  if (target.startsWith('/') && !target.startsWith('//')) {
    emit('close')
    if (route.fullPath !== target) {
      void router.push(target)
    }
  }
}

function onGlobalKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && props.open) {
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
      void loadConfig()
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
  () => store.state.user?.id,
  () => {
    clearConversation()
    configLoaded.value = false
  }
)

onMounted(() => {
  if (props.open) {
    window.addEventListener('keydown', onGlobalKeydown)
    void loadConfig()
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onGlobalKeydown)
  activeController?.abort()
  activeController = null
  if (copyResetTimer !== undefined) window.clearTimeout(copyResetTimer)
})
</script>

<template>
  <Teleport to="body">
    <div
      class="mask assistant-mask"
      :class="{ show: open }"
      @click="emit('close')"
    />
    <aside
      class="drawer assistant-drawer"
      :class="{ show: open }"
      :style="{ width: 'min(100vw, calc(500px * var(--ui-scale, 1)))' }"
      role="dialog"
      aria-modal="true"
      :aria-labelledby="titleId"
      :aria-hidden="!open"
    >
      <header class="assistant-hd">
        <div class="assistant-hd-left">
          <span class="assistant-brand-icon" aria-hidden="true">
            <svg viewBox="0 0 20 20" fill="none" focusable="false">
              <path
                d="M4.2 3.5h11.6A2.2 2.2 0 0 1 18 5.7v6.6a2.2 2.2 0 0 1-2.2 2.2H9.6l-3.9 2.7v-2.7H4.2A2.2 2.2 0 0 1 2 12.3V5.7a2.2 2.2 0 0 1 2.2-2.2Z"
                fill="var(--primary-bg)"
                stroke="var(--primary)"
                stroke-width="1.5"
                stroke-linejoin="round"
              />
              <path
                d="M10 6.5l.7 1.6 1.6.7-1.6.7-.7 1.6-.7-1.6-1.6-.7 1.6-.7.7-1.6Z"
                fill="var(--primary)"
              />
            </svg>
          </span>
          <div class="assistant-title-wrap">
            <span :id="titleId" class="assistant-title">工具助手</span>
            <span
              class="tag assistant-engine-tag"
              :class="llmEnabled ? 'tag-success' : 'tag-processing'"
            >
              {{ modelLabel }}
            </span>
          </div>
        </div>
        <div class="assistant-hd-actions">
          <button
            type="button"
            class="btn btn-sm assistant-clear-btn"
            :disabled="!canClear"
            @click="clearConversation"
          >
            清空对话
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
          <span class="assistant-context-label">当前上下文：</span>
          <strong class="assistant-context-value">{{ contextBadgeLabel }}</strong>
        </div>
        <p class="assistant-context-hint">{{ contextHint }}</p>
      </div>

      <div ref="messagesRef" class="assistant-messages">
        <section v-if="messages.length === 0" class="assistant-welcome">
          <div class="assistant-welcome-card">
            <h2 class="assistant-welcome-title">有什么可以帮你？</h2>
            <p class="assistant-welcome-desc">
              我会结合当前页面上下文，检索项目概况、项目留言板经验、待办风险、会议安排以及工具使用手册并给出可直达的参考来源。
            </p>
          </div>
          <div class="assistant-quick-block">
            <div class="assistant-section-label">推荐快捷提问</div>
            <div class="assistant-quick-list">
              <button
                v-for="prompt in quickPrompts"
                :key="prompt"
                type="button"
                class="assistant-quick-pill"
                :disabled="sending"
                @click="sendQuestion(prompt)"
              >
                <span class="assistant-quick-text">{{ prompt }}</span>
                <span class="assistant-quick-arrow" aria-hidden="true">→</span>
              </button>
            </div>
          </div>
        </section>

        <div v-else class="assistant-thread">
          <div
            v-for="msg in messages"
            :key="msg.id"
            class="msg-row"
            :class="msg.role === 'user' ? 'is-user' : 'is-assistant'"
          >
            <div v-if="msg.role === 'user'" class="msg-bubble msg-bubble-user">
              {{ msg.content }}
            </div>

            <div v-else-if="msg.error" class="msg-bubble msg-bubble-error" role="alert">
              <div class="msg-error-title">未能获取回答</div>
              <p class="msg-error-text">{{ msg.error }}</p>
              <div v-if="msg.retryQuestion" class="msg-error-actions">
                <button
                  type="button"
                  class="btn btn-sm"
                  :disabled="sending"
                  @click="handleRetry(msg)"
                >
                  重试提问
                </button>
              </div>
            </div>

            <div v-else class="msg-bubble msg-bubble-assistant">
              <div v-if="msg.fallbackNotice" class="msg-fallback-notice" role="status">
                {{ msg.fallbackNotice }}
              </div>

              <div class="ans-content">
                <template v-for="(block, bIdx) in parseAnswerBlocks(msg.content)" :key="`${msg.id}-b-${bIdx}`">
                  <div v-if="block.type === 'heading'" class="ans-heading">
                    <template v-for="(seg, sIdx) in block.segments" :key="sIdx">
                      <strong v-if="seg.type === 'strong'" class="ans-strong">{{ seg.text }}</strong>
                      <code v-else-if="seg.type === 'code'" class="ans-code">{{ seg.text }}</code>
                      <span v-else>{{ seg.text }}</span>
                    </template>
                  </div>

                  <ul v-else-if="block.type === 'ul'" class="ans-ul">
                    <li v-for="(item, iIdx) in block.items" :key="iIdx" class="ans-li">
                      <template v-for="(seg, sIdx) in item" :key="sIdx">
                        <strong v-if="seg.type === 'strong'" class="ans-strong">{{ seg.text }}</strong>
                        <code v-else-if="seg.type === 'code'" class="ans-code">{{ seg.text }}</code>
                        <span v-else>{{ seg.text }}</span>
                      </template>
                    </li>
                  </ul>

                  <ol v-else-if="block.type === 'ol'" class="ans-ol">
                    <li v-for="(item, iIdx) in block.items" :key="iIdx" class="ans-li">
                      <template v-for="(seg, sIdx) in item" :key="sIdx">
                        <strong v-if="seg.type === 'strong'" class="ans-strong">{{ seg.text }}</strong>
                        <code v-else-if="seg.type === 'code'" class="ans-code">{{ seg.text }}</code>
                        <span v-else>{{ seg.text }}</span>
                      </template>
                    </li>
                  </ol>

                  <p v-else class="ans-p">
                    <template v-for="(line, lIdx) in block.lines" :key="lIdx">
                      <br v-if="lIdx > 0" />
                      <template v-for="(seg, sIdx) in line" :key="sIdx">
                        <strong v-if="seg.type === 'strong'" class="ans-strong">{{ seg.text }}</strong>
                        <code v-else-if="seg.type === 'code'" class="ans-code">{{ seg.text }}</code>
                        <span v-else>{{ seg.text }}</span>
                      </template>
                    </template>
                  </p>
                </template>
              </div>

              <div v-if="msg.citations && msg.citations.length > 0" class="msg-citations">
                <div class="assistant-section-label">相关来源</div>
                <div class="citation-list">
                  <button
                    v-for="(cit, cIdx) in msg.citations"
                    :key="`${msg.id}-c-${cIdx}`"
                    type="button"
                    class="citation-card"
                    @click="handleCitationClick(cit)"
                  >
                    <div class="citation-top">
                      <span class="tag citation-type-tag" :class="citationTagClass(cit.type)">
                        {{ citationTypeLabel(cit.type) }}
                      </span>
                      <span class="citation-title">{{ cit.title }}</span>
                      <span class="citation-arrow" aria-hidden="true">→</span>
                    </div>
                    <div v-if="cit.subtitle" class="citation-subtitle">{{ cit.subtitle }}</div>
                  </button>
                </div>
              </div>

              <div class="msg-toolbar">
                <button
                  type="button"
                  class="btn btn-sm msg-copy-btn"
                  @click="handleCopyAnswer(msg)"
                >
                  {{ copiedMessageId === msg.id ? '已复制' : '复制回答' }}
                </button>
                <span class="msg-mode-meta">
                  {{ msg.mode === 'llm' ? '内网大模型增强' : '本地离线知识引擎' }}
                </span>
              </div>

              <div v-if="msg.suggestions && msg.suggestions.length > 0" class="msg-suggestions">
                <button
                  v-for="sug in msg.suggestions"
                  :key="sug"
                  type="button"
                  class="suggestion-pill"
                  :disabled="sending"
                  @click="sendQuestion(sug)"
                >
                  {{ sug }}
                </button>
              </div>
            </div>
          </div>

          <div v-if="sending" class="msg-row is-assistant" aria-live="polite">
            <div class="msg-bubble msg-bubble-loading">
              <span class="loading-dots" aria-hidden="true">
                <i /><i /><i />
              </span>
              <span>正在检索并整理回答…</span>
            </div>
          </div>
        </div>
      </div>

      <footer class="assistant-ft">
        <textarea
          ref="inputRef"
          v-model="draft"
          class="textarea assistant-input"
          rows="2"
          :maxlength="MAX_QUESTION_LEN"
          :disabled="sending"
          placeholder="输入问题，Enter 发送，Shift+Enter 换行…"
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
            type="button"
            class="btn btn-primary btn-sm assistant-send-btn"
            :disabled="!canSubmit"
            @click="handleSubmit"
          >
            {{ sending ? '检索中…' : '发送' }}
          </button>
        </div>
      </footer>
    </aside>
  </Teleport>
</template>

<style scoped>
.assistant-mask {
  z-index: 95;
}

.assistant-drawer {
  z-index: 105;
  background: var(--bg-page);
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
  width: 28px;
  height: 28px;
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.assistant-brand-icon svg {
  width: 22px;
  height: 22px;
  display: block;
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
}

.assistant-hd-actions {
  display: flex;
  align-items: center;
  gap: var(--sp-1);
  flex-shrink: 0;
}

.assistant-clear-btn {
  font-size: var(--fs-xs);
}

.assistant-clear-btn:focus-visible,
.assistant-close-btn:focus-visible,
.assistant-quick-pill:focus-visible,
.citation-card:focus-visible,
.msg-copy-btn:focus-visible,
.suggestion-pill:focus-visible,
.assistant-send-btn:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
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

.assistant-context-label {
  color: var(--text-3);
}

.assistant-context-value {
  color: var(--primary-active);
  font-weight: 600;
}

.assistant-context-hint {
  margin: 2px 0 0 13px;
  font-size: var(--fs-xs);
  color: var(--text-3);
  line-height: 1.4;
}

.assistant-messages {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: var(--sp-4);
  display: flex;
  flex-direction: column;
}

.assistant-welcome {
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.assistant-welcome-card {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: var(--sp-4);
  box-shadow: var(--shadow-1);
}

.assistant-welcome-title {
  margin: 0 0 var(--sp-1);
  font-size: var(--fs-h3);
  font-weight: 600;
  color: var(--text-1);
}

.assistant-welcome-desc {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--text-2);
  line-height: 1.65;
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
  gap: var(--sp-3);
}

.msg-row {
  display: flex;
  flex-direction: column;
}

.msg-row.is-user {
  align-items: flex-end;
}

.msg-row.is-assistant {
  align-items: flex-start;
}

.msg-bubble {
  max-width: 92%;
  border-radius: var(--radius-lg);
  padding: var(--sp-3) var(--sp-3);
  font-size: var(--fs-sm);
  line-height: 1.65;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.msg-bubble-user {
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--text-1);
  white-space: pre-wrap;
  border-bottom-right-radius: var(--radius-sm);
}

.msg-bubble-assistant {
  width: 100%;
  max-width: 100%;
  background: var(--bg-card);
  border: 1px solid var(--border);
  color: var(--text-1);
  box-shadow: var(--shadow-1);
  border-bottom-left-radius: var(--radius-sm);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.msg-bubble-error {
  width: 100%;
  max-width: 100%;
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.msg-error-title {
  font-weight: 600;
  font-size: var(--fs-sm);
}

.msg-error-text {
  margin: 0;
  font-size: var(--fs-sm);
  line-height: 1.5;
}

.msg-error-actions {
  display: flex;
  justify-content: flex-start;
}

.msg-fallback-notice {
  padding: 6px var(--sp-3);
  border-radius: var(--radius);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.ans-content {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  color: var(--text-1);
}

.ans-heading {
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-1);
  line-height: 1.45;
  margin-top: 2px;
}

.ans-p {
  margin: 0;
  color: var(--text-1);
}

.ans-ul,
.ans-ol {
  margin: 0;
  padding-left: 1.35em;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.ans-ul {
  list-style: disc;
}

.ans-ol {
  list-style: decimal;
}

.ans-li {
  color: var(--text-1);
}

.ans-strong {
  font-weight: 600;
  color: var(--text-1);
}

.ans-code {
  font-family: var(--font-num);
  font-size: 0.92em;
  background: var(--bg-page);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 1px 5px;
  color: var(--primary-active);
}

.msg-citations {
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}

.citation-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.citation-card {
  width: 100%;
  text-align: left;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background: var(--bg-page);
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 4px;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.citation-card:hover {
  border-color: var(--primary-border);
  background: var(--primary-bg);
}

.citation-top {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
}

.citation-type-tag {
  flex-shrink: 0;
}

.citation-title {
  flex: 1;
  min-width: 0;
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.citation-arrow {
  color: var(--primary);
  font-size: var(--fs-sm);
  flex-shrink: 0;
}

.citation-subtitle {
  font-size: var(--fs-xs);
  color: var(--text-3);
  line-height: 1.45;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.msg-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}

.msg-copy-btn {
  font-size: var(--fs-xs);
}

.msg-mode-meta {
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.msg-suggestions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.suggestion-pill {
  border: 1px solid var(--primary-border);
  background: var(--primary-bg);
  color: var(--primary-active);
  border-radius: var(--radius-full);
  padding: 4px 10px;
  font-size: var(--fs-xs);
  line-height: 1.4;
  cursor: pointer;
  text-align: left;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.suggestion-pill:hover:not(:disabled) {
  background: var(--bg-card);
  border-color: var(--primary);
  color: var(--primary);
}

.suggestion-pill:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.msg-bubble-loading {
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
  0%,
  80%,
  100% {
    opacity: 0.3;
    transform: scale(0.85);
  }
  40% {
    opacity: 1;
    transform: scale(1);
  }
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

.assistant-send-btn {
  min-width: 72px;
}

@media (prefers-reduced-motion: reduce) {
  .loading-dots i {
    animation: none;
    opacity: 0.8;
  }
}
</style>
