<script setup lang="ts">
import { computed } from 'vue'
import { classifyJiraFourState } from '@/utils/jiraDisplay'

const props = defineProps<{
  jiraKey: string
  jiraStatus?: string | null
  title?: string | null
  assignee?: string | null
  jiraAssignee?: string | null
  startDate?: string | null
  endDate?: string | null
  dueDate?: string | null
  localDone?: boolean
  localStatus?: string | null
  syncState?: string | null
  syncError?: string | null
  compact?: boolean
  align?: 'left' | 'right'
}>()

const state = computed(() =>
  classifyJiraFourState(props.jiraStatus, {
    localDone: props.localDone,
    localStatus: props.localStatus
  })
)

const periodText = computed(() => {
  if (props.startDate && props.endDate) return `${props.startDate} ~ ${props.endDate}`
  if (props.endDate) return `截止 ${props.endDate}`
  if (props.dueDate) return `截止 ${props.dueDate}`
  if (props.startDate) return `开始 ${props.startDate}`
  return ''
})

const localStateLabel = computed(() => {
  if (props.localDone || props.localStatus === 'done') return '本地已完成'
  if (props.localStatus === 'doing') return '本地进行中'
  if (props.localDone === false || props.localStatus === 'open') return '本地未完成'
  return ''
})
</script>

<template>
  <span class="jkb-host" tabindex="0">
    <span class="jkb-pill t-num" :class="[state.pillClass, { 'is-compact': compact }]">
      <span class="jkb-dot" :class="state.dotClass" aria-hidden="true" />
      <span class="jkb-key">{{ jiraKey }}</span>
      <span class="jkb-state-mini">{{ state.label }}</span>
    </span>

    <div
      class="jkb-popover"
      :class="align === 'left' ? 'is-left' : 'is-right'"
      role="tooltip"
    >
      <div class="jkb-pop-hd">
        <strong class="t-num jkb-pop-key">{{ jiraKey }}</strong>
        <span class="jkb-pill is-compact" :class="state.pillClass">
          <span class="jkb-dot" :class="state.dotClass" aria-hidden="true" />
          <span>{{ state.label }}</span>
        </span>
      </div>
      <div v-if="title" class="jkb-pop-title">{{ title }}</div>
      <div class="jkb-pop-meta">
        <div v-if="state.rawStatus && state.rawStatus !== state.label" class="jkb-pop-row">
          <span class="jkb-k">Jira 原状态</span>
          <span class="jkb-v">{{ state.rawStatus }}</span>
        </div>
        <div v-else-if="!state.rawStatus" class="jkb-pop-row">
          <span class="jkb-k">Jira 状态</span>
          <span class="jkb-v">{{ syncState === 'queued' || syncState === 'running' ? '同步中…' : '待回查（暂按本地状态着色）' }}</span>
        </div>
        <div v-if="jiraAssignee" class="jkb-pop-row">
          <span class="jkb-k">Jira 经办人</span>
          <span class="jkb-v">{{ jiraAssignee }}</span>
        </div>
        <div v-if="assignee" class="jkb-pop-row">
          <span class="jkb-k">本地跟进人</span>
          <span class="jkb-v">{{ assignee }}</span>
        </div>
        <div v-if="periodText" class="jkb-pop-row">
          <span class="jkb-k">计划时间</span>
          <span class="jkb-v t-num">{{ periodText }}</span>
        </div>
        <div v-if="localStateLabel" class="jkb-pop-row">
          <span class="jkb-k">跟进状态</span>
          <span class="jkb-v">{{ localStateLabel }}</span>
        </div>
        <div v-if="syncError" class="jkb-pop-row is-err">
          <span class="jkb-k">同步提示</span>
          <span class="jkb-v">{{ syncError }}</span>
        </div>
      </div>
    </div>
  </span>
</template>

<style scoped>
.jkb-host {
  position: relative;
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  outline: none;
}
.jkb-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid transparent;
  font-size: 12px;
  font-weight: 500;
  line-height: 1.4;
  white-space: nowrap;
  cursor: default;
}
.jkb-pill.is-compact {
  padding: 1px 6px;
  font-size: 11px;
  gap: 4px;
}
.jkb-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  flex-shrink: 0;
}
.jkb-key {
  font-weight: 600;
}
.jkb-state-mini {
  font-size: 11px;
  opacity: 0.88;
}

/* 4-color Jira state palette */
.jira-st-not-started {
  background: #f1f5f9;
  color: #475569;
  border-color: #cbd5e1;
}
.jira-dot-not-started {
  background: #64748b;
}

.jira-st-in-progress {
  background: #eff6ff;
  color: #1d4ed8;
  border-color: #93c5fd;
}
.jira-dot-in-progress {
  background: #2563eb;
}

.jira-st-done {
  background: #f0fdf4;
  color: #15803d;
  border-color: #86efac;
}
.jira-dot-done {
  background: #16a34a;
}

.jira-st-cancelled {
  background: #fef2f2;
  color: #b91c1c;
  border-color: #fca5a5;
}
.jira-st-cancelled .jkb-key {
  text-decoration: line-through;
}
.jira-dot-cancelled {
  background: #dc2626;
}

/* Hover popover bubble */
.jkb-popover {
  position: absolute;
  bottom: calc(100% + 8px);
  width: 280px;
  max-width: 85vw;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: var(--bg-card);
  color: var(--text-1);
  box-shadow: 0 12px 30px rgba(15, 23, 42, 0.16);
  z-index: 80;
  opacity: 0;
  visibility: hidden;
  pointer-events: none;
  transform: translateY(4px);
  transition: opacity 0.15s ease, transform 0.15s ease, visibility 0.15s ease;
  text-align: left;
  white-space: normal;
}
.jkb-popover.is-right {
  right: 0;
}
.jkb-popover.is-left {
  left: 0;
}
.jkb-host:hover .jkb-popover,
.jkb-host:focus .jkb-popover,
.jkb-host:focus-within .jkb-popover {
  opacity: 1;
  visibility: visible;
  pointer-events: auto;
  transform: translateY(0);
}
.jkb-pop-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}
.jkb-pop-key {
  font-size: 13px;
  color: var(--text-1);
}
.jkb-pop-title {
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-1);
  font-weight: 500;
  margin-bottom: 6px;
  word-break: break-word;
}
.jkb-pop-meta {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-top: 6px;
  border-top: 1px dashed var(--border-2);
}
.jkb-pop-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  font-size: 11.5px;
  line-height: 1.45;
}
.jkb-k {
  color: var(--text-3);
  flex-shrink: 0;
}
.jkb-v {
  color: var(--text-1);
  text-align: right;
  word-break: break-word;
}
.jkb-pop-row.is-err .jkb-v {
  color: var(--error);
}
</style>
