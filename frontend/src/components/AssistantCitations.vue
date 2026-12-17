<script setup lang="ts">
import { computed, ref } from 'vue'

export interface AssistantCitation {
  type: string
  title: string
  subtitle: string
  route: string
}

export interface AssistantListMeta {
  kind: 'notes' | 'meetings' | string
  page: number
  total: number
  has_prev: boolean
  has_next: boolean
  rows?: AssistantCitation[]
  more?: AssistantCitation
}

export interface InlineResultList {
  heading: string
  rows: AssistantCitation[]
  more: AssistantCitation
  showAnswer?: boolean
}

const CITATION_PREVIEW_LIMIT = 3

const props = defineProps<{
  citations?: AssistantCitation[]
  inlineList?: InlineResultList
  listMeta?: AssistantListMeta
  busy?: boolean
  canUseList?: boolean
  foldRows?: boolean
}>()

const emit = defineEmits<{
  (e: 'open-citation', citation: AssistantCitation): void
  (e: 'quick-ask', question: string): void
  (
    e: 'list-action',
    payload: { question: string; row: AssistantCitation; rowIndex: number; mode: 'detail' | 'analyze' }
  ): void
}>()

const expanded = ref(false)

const visibleCitations = computed<AssistantCitation[]>(() => {
  const list = props.citations || []
  if (list.length <= CITATION_PREVIEW_LIMIT || expanded.value) return list
  return list.slice(0, CITATION_PREVIEW_LIMIT)
})

function citationTypeLabel({ type, route }: AssistantCitation): string {
  switch (type) {
    case 'manual':
      return '使用手册'
    case 'note':
    case 'knowledge':
      return '项目经验'
    case 'project':
      return '项目'
    case 'todo':
      return '待办'
    case 'summary':
      return route === '/work-summaries' ? '个人总结' : '项目总结'
    case 'event':
      return '生产事件'
    case 'meeting':
      return '会议'
    default:
      return '相关来源'
  }
}

function sanitizeItemTitle(raw: string): string {
  return (raw || '').replace(/[\r\n]+/g, ' ').replace(/[「」]/g, '').trim().slice(0, 60)
}

function isMeetingItem(row: AssistantCitation): boolean {
  return props.listMeta?.kind === 'meetings' || row.type === 'meeting'
}

function itemDetailQuestion(row: AssistantCitation, idx: number): string {
  const rowIndex = idx + 1
  const title = sanitizeItemTitle(row.title)
  if (isMeetingItem(row)) {
    return title
      ? `查看第 ${rowIndex} 场会议「${title}」的议程和结论`
      : `第${rowIndex}场的议程和结论是什么？`
  }
  return title
    ? `查看第 ${rowIndex} 篇经验「${title}」的正文内容`
    : `第${rowIndex}篇讲了什么？`
}

function itemAnalyzeQuestion(row: AssistantCitation, idx: number): string {
  const rowIndex = idx + 1
  const title = sanitizeItemTitle(row.title)
  if (isMeetingItem(row)) {
    return title
      ? `帮我总结第 ${rowIndex} 场会议「${title}」的重点结论`
      : `帮我总结第${rowIndex}场的重点结论`
  }
  return title
    ? `帮我提炼第 ${rowIndex} 篇经验「${title}」的核心做法与关联处置记录`
    : `帮我提炼第${rowIndex}篇的核心做法`
}

function triggerRowAction(row: AssistantCitation, idx: number, mode: 'detail' | 'analyze') {
  const rowIndex = idx + 1
  const question = mode === 'detail' ? itemDetailQuestion(row, idx) : itemAnalyzeQuestion(row, idx)
  emit('list-action', { question, row, rowIndex, mode })
}
</script>

<template>
  <section v-if="inlineList" class="result-list">
    <component :is="foldRows ? 'details' : 'div'" class="result-body">
      <summary v-if="foldRows" class="result-summary">
        {{ listMeta?.kind === 'meetings' ? '会议详情' : '经验原文' }}{{ canUseList ? '与分析' : '' }}（{{ inlineList.rows.length }}）
      </summary>
      <p v-else class="result-heading">{{ inlineList.heading }}</p>

      <div v-for="(row, idx) in inlineList.rows" :key="`${row.route}-${idx}`" class="result-row">
        <button type="button" class="result-link" @click="emit('open-citation', row)">
          <span class="result-index">{{ idx + 1 }}</span>
          <span class="result-description">
            <strong>{{ row.title }}</strong>
            <span v-if="row.subtitle">{{ row.subtitle }}</span>
          </span>
        </button>
        <div v-if="canUseList" class="result-row-actions">
          <button
            type="button"
            :disabled="busy"
            @click="triggerRowAction(row, idx, 'detail')"
          >
            {{ isMeetingItem(row) ? '查看纪要' : '查看原文' }}
          </button>
          <button
            type="button"
            :disabled="busy"
            @click="triggerRowAction(row, idx, 'analyze')"
          >
            让 AI 分析
          </button>
        </div>
      </div>
    </component>

    <div class="result-footer">
      <div v-if="canUseList && listMeta && (listMeta.has_prev || listMeta.has_next)" class="result-pager">
        <button
          type="button"
          :disabled="busy || !listMeta.has_prev"
          @click="emit('quick-ask', '上一页')"
        >
          上一页
        </button>
        <span>第 {{ listMeta.page }} 页</span>
        <button
          type="button"
          :disabled="busy || !listMeta.has_next"
          @click="emit('quick-ask', '下一页')"
        >
          下一页
        </button>
      </div>
      <button type="button" class="result-more" @click="emit('open-citation', inlineList.more)">
        打开{{ inlineList.more.title }} →
      </button>
    </div>
  </section>

  <section v-else-if="citations?.length" class="msg-citations" aria-label="参考来源">
    <div class="citation-head">
      <span>参考来源（{{ citations.length }}）</span>
      <button
        v-if="citations.length > CITATION_PREVIEW_LIMIT"
        type="button"
        class="citation-toggle-btn"
        :aria-expanded="expanded"
        @click="expanded = !expanded"
      >
        {{ expanded ? '收起部分来源' : `展开其余 ${citations.length - CITATION_PREVIEW_LIMIT} 条来源` }}
      </button>
    </div>
    <div class="citation-list">
      <button
        v-for="(cit, cIdx) in visibleCitations"
        :key="`${cit.route}-${cIdx}`"
        type="button"
        class="citation-card"
        :title="[cit.title, cit.subtitle].filter(Boolean).join(' · ')"
        @click="emit('open-citation', cit)"
      >
        <span class="citation-type">{{ citationTypeLabel(cit) }}</span>
        <span class="citation-title">{{ cit.title }}</span>
        <span v-if="cit.subtitle" class="citation-subtitle">{{ cit.subtitle }}</span>
        <span class="citation-arrow" aria-hidden="true">↗</span>
      </button>
    </div>
  </section>
</template>

<style scoped>
button {
  padding: 0;
  background: none;
  border: 0;
  color: var(--text-2);
  font: inherit;
  cursor: pointer;
  text-align: left;
  min-height: var(--ctl-sm);
}

button:disabled {
  cursor: not-allowed;
  color: var(--text-3);
}

button:not(:disabled):is(:hover, :focus-visible),
summary:is(:hover, :focus-visible) {
  color: var(--primary-active);
}

.result-list {
  min-width: 0;
}

.result-heading {
  margin: 0 0 var(--sp-2);
  font-weight: 600;
  line-height: 1.65;
}

.result-summary {
  font-size: var(--fs-sm);
  color: var(--text-2);
  cursor: pointer;
  user-select: none;
  line-height: 1.8;
}

.result-summary::marker {
  font-size: 0.8em;
}

.result-body[open] .result-summary {
  margin-bottom: var(--sp-2);
}

.result-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: var(--sp-3);
  align-items: center;
  border-top: 1px solid var(--border-2);
  padding: var(--sp-3) 0;
}

.result-link {
  display: grid;
  grid-template-columns: 1.35em minmax(0, 1fr);
  align-items: start;
  gap: var(--sp-1);
  line-height: 1.6;
  min-width: 0;
  color: var(--text-1);
}

.result-index {
  color: var(--primary-active);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.result-description {
  display: grid;
  gap: var(--sp-1);
  overflow-wrap: anywhere;
}

.result-description strong {
  font-weight: 600;
}

.result-description > span {
  color: var(--text-2);
  line-height: 1.5;
  font-size: var(--fs-xs);
}

.result-row-actions,
.result-footer,
.result-pager,
.citation-head {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.result-row-actions button,
.result-pager button:not(:disabled),
.citation-toggle-btn {
  color: var(--primary-active);
}

.result-row-actions button:disabled {
  color: var(--text-3);
}

.result-row-actions button:not(:disabled):hover,
.result-footer button:not(:disabled):hover,
.citation-toggle-btn:hover {
  text-decoration: underline;
  text-underline-offset: 0.25em;
}

.result-footer {
  flex-wrap: wrap;
  color: var(--text-2);
  justify-content: space-between;
}

.result-body:is(div, [open]) + .result-footer {
  border-top: 1px solid var(--border-2);
  padding-top: var(--sp-2);
}

.result-more {
  margin-left: auto;
}

.msg-citations {
  border-top: 1px solid var(--border);
  padding-top: var(--sp-2);
  min-width: 0;
}

.citation-head {
  min-height: var(--ctl-sm);
  justify-content: space-between;
  color: var(--text-2);
  font-weight: 500;
}

.citation-card {
  display: flex;
  align-items: baseline;
  gap: var(--sp-2);
  width: 100%;
  min-width: 0;
  padding: var(--sp-1) 0;
  line-height: 1.5;
  font-size: var(--fs-sm);
  color: var(--text-1);
}

.citation-type,
.citation-subtitle {
  color: var(--text-2);
  font-size: var(--fs-xs);
}

.citation-type {
  min-width: 4em;
  flex: none;
}

.citation-title,
.citation-subtitle {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.citation-title {
  flex: 0 1 auto;
  font-weight: 500;
}

.citation-subtitle {
  flex: 1 2 auto;
  max-width: 48%;
}

.citation-arrow {
  margin-inline-start: auto;
  color: var(--text-3);
}

.citation-card:is(:hover, :focus-visible) .citation-arrow {
  color: var(--primary-active);
}
</style>
