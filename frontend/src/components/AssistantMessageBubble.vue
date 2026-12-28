<script setup lang="ts">
import { computed, h, ref } from 'vue'
import AiMark from './AiMark.vue'
import AssistantCitations, {
  type AssistantCitation,
  type AssistantListMeta,
  type InlineResultList
} from './AssistantCitations.vue'
import AssistantDraftCard, { type AssistantDraft } from './AssistantDraftCard.vue'
import { parseAnswerBlocks, type InlineSegment } from '@/utils/assistantMarkdown'
import { copyText } from '@/utils/clipboard'
import { useAppStore } from '@/stores/app'

export interface AssistantToolTrace {
  tool: string
  label: string
  scope?: string
  count?: number
  status?: 'ok' | 'empty' | 'error' | string
}

export interface AssistantAgentInfo {
  tool: string
  label: string
  scope: string
  planned: boolean
  analyzed?: boolean
  tools_used?: AssistantToolTrace[]
  summary_actions?: string[]
}

export interface AssistantOriginContext {
  route: string
  project_id?: number | null
  meeting_id?: number | null
  note_id?: number | null
  list_ref_index?: number
  brief_scene?: 'workbench' | 'project' | 'analytics' | 'agenda'
  summary_action?: string
  edition?: 'km' | 'execution'
  revision?: number | null
  todo_filters?: Record<string, unknown>
  project_name?: string
  meeting_title?: string
}

export interface AssistantHistoryTurn {
  role: 'user' | 'assistant'
  content: string
  kind?: 'site' | 'chat'
  model_id?: string
  chat_signature?: string
  context_token?: string
}

export interface ChatMessage {
  id: number
  role: 'user' | 'assistant'
  content: string
  sourceQuestion?: string
  originContext?: AssistantOriginContext
  originHistory?: AssistantHistoryTurn[]
  restoredFromSession?: boolean
  streaming?: boolean
  stopped?: boolean
  interrupted?: boolean
  mode?: 'offline' | 'llm'
  kind?: 'site' | 'chat'
  chatSignature?: string
  contextToken?: string
  agent?: AssistantAgentInfo
  inlineList?: InlineResultList
  listMeta?: AssistantListMeta
  draft?: AssistantDraft
  modelId?: string
  modelLabel?: string
  fallbackNotice?: string
  failureDetail?: string
  reference?: string
  citations?: AssistantCitation[]
  suggestions?: string[]
  error?: string
  retryQuestion?: string
}

export interface ModelChoiceOption {
  id: string
  label: string
}

const props = defineProps<{
  msg: ChatMessage
  sending: boolean
  availableModels: ModelChoiceOption[]
}>()

const emit = defineEmits<{
  (e: 'retry', msg: ChatMessage): void
  (e: 'reask-with-model', payload: { msg: ChatMessage; question: string; modelId: string }): void
  (e: 'open-citation', citation: AssistantCitation): void
  (e: 'quick-ask', question: string): void
  (
    e: 'list-action',
    payload: { msg: ChatMessage; question: string; row: AssistantCitation; rowIndex: number; mode: 'detail' | 'analyze' }
  ): void
  (e: 'bring-summary', draft: AssistantDraft): void
  (e: 'create-todo', draft: AssistantDraft): void
}>()

const store = useAppStore()
const copiedAnswer = ref(false)
const traceOpen = ref(false)
const copiedCodeKey = ref('')
const reaskPickerOpen = ref(false)
let copyTimer: number | undefined

const blocks = computed(() => parseAnswerBlocks(props.msg.content))

// Keep the model's explanation intact. When every title already appears in that explanation,
// fold just the duplicate record links, keeping the source order and pagination available.
const foldListRows = computed(() => {
  const list = props.msg.inlineList
  return Boolean(list?.showAnswer && list.rows.every((row) => row.title && props.msg.content.includes(row.title)))
})

function InlineText({ segments }: { segments: InlineSegment[] }) {
  return segments.map((seg) => {
    if (seg.type === 'link') {
      const list = props.msg.inlineList
      const source = props.msg.citations?.find(c => c.route === seg.route)
        ?? list?.rows.find(c => c.route === seg.route)
        ?? (list?.more.route === seg.route ? list.more : undefined)
      if (!source) return seg.text
      return h('button', {
        type: 'button',
        class: 'ans-link',
        onClick: () => emit('open-citation', source)
      }, seg.text)
    }
    if (seg.type === 'strong' || seg.type === 'em' || seg.type === 'code') {
      return h(seg.type, { class: 'ans-' + seg.type }, seg.text)
    }
    return seg.text
  })
}

// Honest origin classification: never label a tool-only / non-LLM record reply as a model-generated answer.
const isIncomplete = computed(() => Boolean(props.msg.stopped || props.msg.interrupted))
const canFollowUp = computed(() =>
  !props.msg.streaming && !props.msg.restoredFromSession && !isIncomplete.value &&
  !props.msg.error && Boolean(props.msg.originContext) &&
  (!(props.msg.inlineList || props.msg.listMeta) || Boolean(props.msg.contextToken))
)
const canShowDraft = computed(() =>
  Boolean(props.msg.draft && !props.msg.streaming && !isIncomplete.value && !props.msg.error)
)
const isLlmAnswer = computed(() =>
  !isIncomplete.value &&
  props.msg.mode === 'llm' &&
  props.msg.agent?.analyzed !== false
)
const isAiPlannedOnly = computed(() =>
  !isIncomplete.value &&
  !isLlmAnswer.value &&
  Boolean(props.msg.agent?.planned)
)

const originBadgeText = computed(() => {
  if (props.msg.interrupted) return '传输中断'
  if (props.msg.stopped) return '已停止（仅供参考）'
  if (props.msg.agent?.tool === 'clarify') return 'AI 确认范围'
  if (isLlmAnswer.value) {
    if (props.msg.agent?.tool === 'search_notes') return 'AI 整理 · 经验列表'
    if (props.msg.kind === 'chat') {
      if (props.msg.agent?.tool === 'text') return '纯文本对话 · 未查站内'
      return props.msg.modelLabel ? `AI 助手（${props.msg.modelLabel}） · 未查站内` : 'AI 助手 · 未查站内'
    }
    return props.msg.modelLabel ? `AI 分析（${props.msg.modelLabel}）` : 'AI 分析'
  }
  if (isAiPlannedOnly.value) {
    return 'AI 选工具 · 站内记录'
  }
  return '站内速查'
})

const toolTraceLabels = computed<string[]>(() => {
  const tools = props.msg.agent?.tools_used
  if (Array.isArray(tools) && tools.length > 0) {
    return tools
      .map((t) => {
        const base = (t.label || t.tool || '').trim()
        const scope = (t.scope || '').trim()
        const head = scope && !base.includes(scope) ? `${base}（${scope}）` : base
        if (!head) return ''
        if (t.status === 'error') return `${head} · 查询失败`
        if (t.status === 'ambiguous') return `${head} · 需要确认`
        if (t.status === 'not_found' || t.status === 'empty') return `${head} · 无匹配记录`
        if (typeof t.count === 'number' && !/\d+\s*(条|篇|项|场|个)/.test(head)) {
          return `${head} · ${t.count} 条`
        }
        return head
      })
      .filter(Boolean)
  }
  if (props.msg.kind !== 'chat' && props.msg.agent) {
    const label = (props.msg.agent.label || '').trim()
    const scope = (props.msg.agent.scope || '').trim()
    if (label || scope) {
      return [[label, scope].filter(Boolean).join(' · ')]
    }
  }
  return []
})

const otherModels = computed(() =>
  props.availableModels.filter((m) => m.id !== props.msg.modelId)
)

const hasTechDetails = computed(() => Boolean(props.msg.reference || props.msg.failureDetail))

async function copyAnswer() {
  if (!props.msg.content) return
  const ok = await copyText(props.msg.content)
  if (ok) {
    copiedAnswer.value = true
    if (copyTimer !== undefined) window.clearTimeout(copyTimer)
    copyTimer = window.setTimeout(() => { copiedAnswer.value = false }, 1800)
    store.toast('已复制', 'success')
  } else {
    store.toast('复制失败，请手动选中复制', 'error')
  }
}

async function copyCode(text: string, key: string) {
  const ok = await copyText(text)
  if (ok) {
    copiedCodeKey.value = key
    window.setTimeout(() => {
      if (copiedCodeKey.value === key) copiedCodeKey.value = ''
    }, 1600)
    store.toast('已复制代码', 'success')
  }
}

async function copyReference(refId: string) {
  const ok = await copyText(refId)
  store.toast(ok ? '已复制排查编号' : '请手动复制排查编号', ok ? 'success' : 'error')
}

function handleReask(targetModelId: string) {
  reaskPickerOpen.value = false
  const q = props.msg.sourceQuestion || props.msg.retryQuestion
  if (!q) return
  emit('reask-with-model', { msg: props.msg, question: q, modelId: targetModelId })
}

function handleListAction(payload: {
  question: string
  row: AssistantCitation
  rowIndex: number
  mode: 'detail' | 'analyze'
}) {
  emit('list-action', { ...payload, msg: props.msg })
}

</script>

<template>
  <div class="msg-row" :class="msg.role === 'user' ? 'is-user' : 'is-assistant'">
    <!-- User bubble -->
    <div v-if="msg.role === 'user'" class="msg-bubble msg-bubble-user">
      {{ msg.content }}
    </div>

    <!-- Error bubble -->
    <div v-else-if="msg.error" class="msg-bubble msg-bubble-error" role="alert">
      <div class="msg-error-title">暂时未能获取回答</div>
      <p class="msg-error-text">{{ msg.error }}</p>
      <div v-if="msg.retryQuestion" class="msg-error-actions">
        <button type="button" class="btn btn-sm" :disabled="sending" @click="emit('retry', msg)">
          重试
        </button>
      </div>
      <details v-if="msg.reference" class="tech-details">
        <summary>技术详情</summary>
        <div class="tech-details-body">
          <span class="t-mono">排查编号：{{ msg.reference }}</span>
          <button type="button" class="btn btn-text btn-xs" @click="copyReference(msg.reference)">复制编号</button>
        </div>
      </details>
    </div>

    <!-- Assistant bubble -->
    <div v-else class="msg-bubble msg-bubble-assistant">
      <!-- Mild fallback notice (friendly copy, technical code folded) -->
      <div v-if="msg.fallbackNotice && !isIncomplete" class="msg-fallback-notice" role="status">
        <span>{{ msg.fallbackNotice }}</span>
      </div>

      <!-- Rich Markdown answer body (never hidden when draft exists!) -->
      <div v-if="msg.content && (!msg.inlineList || msg.inlineList.showAnswer)" class="ans-content">
        <template v-for="(block, bIdx) in blocks" :key="`${msg.id}-b-${bIdx}`">
          <div v-if="block.type === 'code'" class="ans-code-wrap">
            <div class="ans-code-hd">
              <span class="ans-code-lang">{{ block.lang || '代码' }}</span>
              <button
                type="button"
                class="btn btn-text btn-xs"
                @click="copyCode(block.text, `${msg.id}-${bIdx}`)"
              >
                {{ copiedCodeKey === `${msg.id}-${bIdx}` ? '已复制' : '复制代码' }}
              </button>
            </div>
            <pre class="ans-code-block"><code>{{ block.text }}</code></pre>
          </div>

          <hr v-else-if="block.type === 'hr'" class="ans-hr" />

          <div
            v-else-if="block.type === 'heading'"
            class="ans-heading"
            :class="`lvl-${block.level}`"
            role="heading"
            :aria-level="block.level"
          >
            <InlineText :segments="block.segments" />
          </div>

          <blockquote v-else-if="block.type === 'blockquote'" class="ans-quote">
            <p v-for="(line, lIdx) in block.lines" :key="lIdx">
              <InlineText :segments="line" />
            </p>
          </blockquote>

          <div v-else-if="block.type === 'table'" class="ans-table-wrap" role="region" aria-label="明细表" tabindex="0">
            <table class="ans-table">
              <thead>
                <tr>
                  <th v-for="(cell, cIdx) in block.headers" :key="cIdx" scope="col">
                    <InlineText :segments="cell" />
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(row, rIdx) in block.rows" :key="rIdx">
                  <td v-for="(cell, cIdx) in row" :key="cIdx">
                    <InlineText :segments="cell" />
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <component
            :is="block.type"
            v-else-if="block.type === 'ul' || block.type === 'ol'"
            :class="`ans-${block.type}`"
          >
            <li v-for="(item, iIdx) in block.items" :key="iIdx" :value="item.ordinal" class="ans-li">
              <span v-for="(line, lIdx) in item.lines" :key="lIdx" class="ans-line">
                <InlineText :segments="line" />
              </span>
              <ul v-if="item.children?.length" class="ans-sub-ul">
                <li v-for="(child, chIdx) in item.children" :key="chIdx">
                  <InlineText :segments="child" />
                </li>
              </ul>
            </li>
          </component>

          <p v-else class="ans-p" :class="{ 'ans-statistics': block.statistics }">
            <span v-for="(line, lIdx) in block.lines" :key="lIdx" class="ans-line">
              <InlineText :segments="line" />
            </span>
          </p>
        </template>
        <span v-if="msg.streaming" class="stream-cursor" aria-hidden="true" />
      </div>

      <!-- Structured interactive list (notes / meetings) -->
      <AssistantCitations
        v-if="msg.inlineList"
        :inline-list="msg.inlineList"
        :list-meta="msg.listMeta"
        :can-use-list="canFollowUp"
        :fold-rows="foldListRows"
        :busy="sending"
        @open-citation="emit('open-citation', $event)"
        @quick-ask="emit('quick-ask', $event)"
        @list-action="handleListAction"
      />

      <!-- Stopped or interrupted stream notice (never included in subsequent history) -->
      <div v-if="!msg.streaming && msg.interrupted" class="msg-state-note is-interrupted" role="alert">
        <span>回答在传输过程中中断，以上内容不完整且不会带入后续对话历史。</span>
        <button
          v-if="msg.retryQuestion || msg.sourceQuestion"
          type="button"
          class="btn btn-sm"
          :disabled="sending"
          @click="emit('retry', msg)"
        >
          重试提问
        </button>
      </div>
      <div v-else-if="!msg.streaming && msg.stopped" class="msg-state-note is-stopped" role="status">
        <span>已停止生成，仅供参考，不会带入后续对话历史。</span>
        <button
          v-if="msg.retryQuestion || msg.sourceQuestion"
          type="button"
          class="btn btn-sm"
          :disabled="sending"
          @click="emit('retry', msg)"
        >
          重新提问
        </button>
      </div>

      <!-- Draft card ONLY rendered for valid terminal verified answers (never streaming/stopped/interrupted/error) -->
      <AssistantDraftCard
        v-if="canShowDraft && msg.draft"
        :draft="msg.draft"
        :read-only="msg.restoredFromSession"
        @bring-summary="emit('bring-summary', $event)"
        @create-todo="emit('create-todo', $event)"
      />

      <!-- Reference citations -->
      <AssistantCitations
        v-if="msg.citations?.length"
        :citations="msg.citations"
        :busy="sending"
        @open-citation="emit('open-citation', $event)"
        @quick-ask="emit('quick-ask', $event)"
      />

      <div v-if="!msg.streaming" class="msg-toolbar">
        <span class="msg-mode-meta" :title="originBadgeText">
          <AiMark :local="!isLlmAnswer" />
          <span class="assistant-model-name">{{ originBadgeText }}</span>
        </span>

        <button
          v-if="toolTraceLabels.length && !isIncomplete"
          type="button"
          class="msg-action trace-toggle"
          :aria-expanded="traceOpen"
          @click="traceOpen = !traceOpen"
        >
          查询过程
          <span class="disclosure-arrow" aria-hidden="true" />
        </button>

        <div class="msg-actions">
          <button v-if="msg.content" type="button" class="msg-action msg-copy-btn" @click="copyAnswer">
            <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.3" aria-hidden="true">
              <rect x="5.5" y="5.5" width="8.5" height="9" rx="1.5" />
              <path d="M3.5 10H3A1.5 1.5 0 0 1 1.5 8.5V3A1.5 1.5 0 0 1 3 1.5h5.5A1.5 1.5 0 0 1 10 3v.5" />
            </svg>
            {{ copiedAnswer ? '已复制' : '复制' }}
          </button>
          <div v-if="msg.sourceQuestion && otherModels.length > 0" class="reask-wrap" @keydown.esc.stop="reaskPickerOpen = false">
            <button
              type="button"
              class="msg-action"
              :disabled="sending"
              :aria-expanded="reaskPickerOpen"
              aria-haspopup="menu"
              @click="reaskPickerOpen = !reaskPickerOpen"
            >
              换模型重答
              <span class="disclosure-arrow" aria-hidden="true" />
            </button>
            <div v-if="reaskPickerOpen" class="reask-menu" role="menu">
              <button
                v-for="m in otherModels"
                :key="m.id"
                type="button"
                class="reask-option"
                role="menuitem"
                :disabled="sending"
                @click="handleReask(m.id)"
              >
                {{ m.label }}
              </button>
            </div>
          </div>
        </div>
      </div>

      <ol v-if="traceOpen && !msg.streaming && !isIncomplete" class="ans-trace" aria-label="本次查询过程">
        <li v-for="(item, tIdx) in toolTraceLabels" :key="tIdx">{{ item }}</li>
      </ol>

      <!-- Folded technical details (32-char reference / error details) -->
      <details v-if="hasTechDetails && !msg.streaming" class="tech-details">
        <summary>技术详情</summary>
        <div class="tech-details-body">
          <p v-if="msg.failureDetail" class="t-xs t-2">{{ msg.failureDetail }}</p>
          <div v-if="msg.reference" class="tech-ref-row">
            <span class="t-mono">排查编号：{{ msg.reference }}</span>
            <button type="button" class="btn btn-text btn-xs" @click="copyReference(msg.reference)">复制编号</button>
          </div>
        </div>
      </details>

      <!-- Follow-up suggestions -->
      <div v-if="canFollowUp && msg.suggestions?.length" class="msg-suggestions">
        <button
          v-for="sug in msg.suggestions"
          :key="sug"
          type="button"
          class="suggestion-pill"
          :disabled="sending"
          @click="emit('quick-ask', sug)"
        >
          {{ sug }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.msg-row {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.msg-row.is-user {
  align-items: flex-end;
  padding-top: var(--sp-2);
}

.msg-bubble {
  min-width: 0;
  font-size: var(--fs-body);
  line-height: 1.7;
  overflow-wrap: anywhere;
  color: var(--text-1);
}

.msg-bubble-user {
  max-width: 86%;
  padding: 0.55em 1em;
  border-radius: 1.1em 1.1em var(--radius-sm) 1.1em;
  background: var(--primary-bg);
  background: color-mix(in srgb, var(--primary-bg) 74%, var(--bg-card));
  white-space: pre-wrap;
}

.msg-bubble-assistant {
  display: flex;
  flex-direction: column;
  width: 100%;
  gap: var(--sp-3);
  container-type: inline-size;
}

.msg-bubble-assistant:empty {
  display: none;
}

.msg-bubble-error {
  padding: var(--sp-3);
  border-radius: var(--radius-lg);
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
}

.msg-error-text {
  margin: 0;
  line-height: 1.5;
}

.msg-error-actions {
  display: flex;
  gap: var(--sp-2);
}

.msg-fallback-notice {
  padding: var(--sp-2) var(--sp-3);
  background: var(--warning-bg);
  border-left: 2px solid var(--warning);
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.55;
}

.ans-trace {
  margin: 0;
  padding: var(--sp-2) var(--sp-3) var(--sp-2) 2.5em;
  background: var(--bg-page);
  color: var(--text-2);
  border-radius: var(--radius);
  list-style: decimal;
  font-size: var(--fs-xs);
  line-height: 1.7;
}

.ans-trace li + li {
  margin-top: var(--sp-1);
}

.ans-trace li::marker {
  color: var(--text-3);
}

.msg-state-note {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 6px var(--sp-3);
  border-radius: var(--radius);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.msg-state-note.is-interrupted {
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
}

.msg-state-note.is-stopped {
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  color: var(--text-3);
}

.ans-content {
  min-width: 0;
  font-size: calc((var(--fs-body) + var(--fs-h3)) / 2);
  line-height: 1.83;
  font-variant-numeric: tabular-nums;
  text-wrap: pretty;
  overflow-wrap: anywhere;
}

.ans-content > * {
  margin: 0;
}

.ans-content > * + * {
  margin-top: 0.78em;
}

.ans-content > .ans-heading + * {
  margin-top: 0.42em;
}

.ans-line {
  display: block;
}

.ans-line + .ans-line {
  margin-top: 0.32em;
}

.ans-statistics {
  padding-inline-start: 0.85em;
  border-inline-start: 2px solid var(--primary-border);
  color: var(--text-2);
  font-size: var(--fs-body);
  line-height: 1.65;
}

.ans-statistics .ans-line:first-child {
  color: var(--text-1);
}

.ans-heading {
  font-size: 1.02em;
  line-height: 1.55;
  font-weight: 650;
  text-wrap: balance;
}

.ans-content > * + .ans-heading {
  margin-top: 1.18em;
}

.ans-heading.lvl-2,
.ans-heading.lvl-3 {
  font-size: var(--fs-h3);
  position: relative;
  padding-inline-start: 0.78em;
}

.ans-heading.lvl-2::before,
.ans-heading.lvl-3::before {
  content: '';
  position: absolute;
  left: 0;
  top: 0.29em;
  width: 3px;
  height: 0.95em;
  background: var(--primary);
  border-radius: 2px;
}

.ans-heading:first-child,
.ans-heading.lvl-1 {
  font-size: 1.21em;
  font-weight: 680;
  line-height: 1.5;
}

.ans-content :deep(.ans-strong) {
  font-weight: 650;
}

.ans-content :deep(.ans-code) {
  padding: 0.1em 0.34em;
  font-family: var(--font-num);
  font-size: 0.9em;
  background: var(--bg-page);
  border-radius: var(--radius-sm);
  color: var(--primary-active);
}

.ans-content :deep(.ans-link) {
  display: inline;
  border: 0;
  background: none;
  color: var(--primary-active);
  cursor: pointer;
  font: inherit;
  text-align: inherit;
  text-decoration: underline;
  text-decoration-color: var(--primary-border);
  text-underline-offset: 0.22em;
  overflow-wrap: anywhere;
}

.ans-content :deep(.ans-link:hover) {
  text-decoration-color: currentColor;
}

.ans-code-wrap {
  border: 1px solid var(--border-2);
  border-radius: var(--radius);
  overflow: hidden;
  background: var(--bg-page);
}

.ans-code-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px var(--sp-3);
  border-bottom: 1px solid var(--border-2);
  background: var(--bg-card);
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.ans-code-lang {
  font-family: var(--font-num);
}

.ans-code-block {
  margin: 0;
  padding: var(--sp-3);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: var(--fs-xs);
  font-family: var(--font-num);
}

.ans-hr {
  border: 0;
  border-top: 1px solid var(--border);
}

.ans-quote {
  padding: 0.4em 0.9em;
  border-left: 3px solid var(--primary-border);
  color: var(--text-2);
  font-size: 0.96em;
}

.ans-quote p {
  margin: 0;
}

.ans-table-wrap {
  max-width: 100%;
  overflow-x: auto;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  scrollbar-width: thin;
}

.ans-table {
  width: 100%;
  border-collapse: collapse;
  text-align: left;
  font-size: var(--fs-sm);
  line-height: 1.65;
  font-variant-numeric: tabular-nums;
}

.ans-table th,
.ans-table td {
  min-width: 5.65em;
  padding: 0.66em 0.8em;
  vertical-align: top;
  white-space: pre-line;
  text-align: left;
  word-break: normal;
  overflow-wrap: anywhere;
}

.ans-table th {
  background: var(--bg-page);
  font-weight: 600;
  color: var(--text-2);
}

.ans-table td {
  border-top: 1px solid var(--border);
}

.ans-table :is(th, td):first-child {
  min-width: 7em;
  font-weight: 600;
}

.ans-table tbody tr:hover {
  background: var(--bg-hover);
}

@container (max-width: 34rem) {
  .ans-table th,
  .ans-table td {
    padding: 0.58em 0.62em;
  }
}

.ans-ul,
.ans-ol {
  padding-inline-start: 1.48em;
}

.ans-ul {
  list-style: disc;
}

.ans-ol {
  list-style: decimal;
}

.ans-li {
  padding-inline-start: 0.15em;
}

.ans-li + .ans-li {
  margin-top: 0.57em;
}

.ans-li::marker {
  color: var(--primary-active);
  font-weight: 600;
  font-size: 0.92em;
}

.ans-ul .ans-li::marker {
  color: var(--primary);
}

.ans-sub-ul {
  margin: 0.25em 0 0;
  padding-inline-start: 1.19em;
  list-style: circle;
  color: var(--text-2);
}

.ans-sub-ul li + li {
  margin-top: 0.24em;
}

.stream-cursor {
  display: inline-block;
  width: 0.4em;
  height: 1em;
  background: var(--primary);
  vertical-align: text-bottom;
  animation: cursor-blink 0.9s infinite;
}

@keyframes cursor-blink {
  0%, 49% { opacity: 1; }
  50%, 100% { opacity: 0.15; }
}

.msg-toolbar,
.msg-actions,
.msg-action,
.msg-mode-meta {
  display: flex;
  align-items: center;
}

.msg-toolbar {
  gap: var(--sp-1) var(--sp-3);
  font-size: var(--fs-xs);
  line-height: 1.5;
  flex-wrap: wrap;
  color: var(--text-2);
}

.msg-actions {
  margin-inline-start: auto;
  gap: var(--sp-3);
}

.msg-mode-meta {
  flex: 0 1 auto;
  min-width: 0;
  max-width: 45%;
  gap: var(--sp-1);
}

.msg-mode-meta :deep(.ai-mark) {
  color: var(--primary-active);
}

.assistant-model-name {
  white-space: nowrap;
  text-overflow: ellipsis;
  overflow: hidden;
}

.msg-action {
  min-height: var(--ctl-sm);
  padding: 0;
  gap: var(--sp-1);
  cursor: pointer;
  border: 0;
  background: none;
  color: inherit;
  font: inherit;
  white-space: nowrap;
}

.msg-action:is(:hover, :focus-visible, [aria-expanded="true"]):not(:disabled) {
  color: var(--primary-active);
}

.msg-action:disabled {
  cursor: not-allowed;
  color: var(--text-3);
}

.disclosure-arrow {
  width: 0.48em;
  height: 0.48em;
  margin: 0 0.17em 0.18em;
  border: solid currentColor;
  border-width: 0 1px 1px 0;
  transform: rotate(45deg);
}

[aria-expanded="true"] .disclosure-arrow {
  transform: translateY(0.23em) rotate(225deg);
}

.reask-wrap {
  position: relative;
}

.reask-menu {
  position: absolute;
  right: 0;
  bottom: calc(100% + var(--sp-1));
  min-width: 150px;
  max-width: 240px;
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  box-shadow: var(--shadow-2);
  max-height: 15em;
  overflow-y: auto;
  padding: 4px;
  z-index: 20;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.reask-option {
  border: 0;
  background: transparent;
  text-align: left;
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  font-size: var(--fs-xs);
  color: var(--text-1);
  cursor: pointer;
}

.reask-option:hover {
  background: var(--primary-bg);
  color: var(--primary-active);
}

.tech-details {
  border-top: 1px dashed var(--border-2);
  padding-top: 6px;
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.tech-details summary {
  cursor: pointer;
  user-select: none;
}

.tech-details-body {
  margin-top: 6px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 6px 8px;
  background: var(--bg-page);
  border-radius: var(--radius-sm);
}

.tech-details-body p {
  margin: 0;
}

.tech-ref-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.t-mono {
  font-family: var(--font-num);
  word-break: break-all;
}

.btn-xs {
  padding: 2px 6px;
  font-size: var(--fs-xs);
  min-height: 22px;
}

.msg-suggestions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-4);
}

.suggestion-pill {
  border: 0;
  background: none;
  color: var(--primary-active);
  padding: 0;
  font-size: var(--fs-sm);
  line-height: 1.7;
  cursor: pointer;
  text-align: left;
  overflow-wrap: anywhere;
}

.suggestion-pill::before {
  content: '↳';
  margin-right: 0.4em;
}

.suggestion-pill:hover:not(:disabled) {
  text-decoration: underline;
  text-underline-offset: 0.24em;
}

.suggestion-pill:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
</style>
