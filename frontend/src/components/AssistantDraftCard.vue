<script setup lang="ts">
import { ref } from 'vue'
import { copyText } from '@/utils/clipboard'
import { useAppStore } from '@/stores/app'

export interface AssistantTodoDraftFields {
  title?: string
  description?: string
  priority?: 'high' | 'medium' | 'low'
  block_reason?: string
}

export interface AssistantDraft {
  kind: 'summary' | 'todo'
  title: string
  text: string
  project_id?: number
  project_name?: string
  progress?: string
  risk?: string
  plans?: string
  fields?: AssistantTodoDraftFields
}

const props = defineProps<{
  draft: AssistantDraft
  readOnly?: boolean
}>()

const emit = defineEmits<{
  (e: 'bring-summary', draft: AssistantDraft): void
  (e: 'create-todo', draft: AssistantDraft): void
}>()

const store = useAppStore()
const copied = ref(false)
let copyTimer: number | undefined

async function handleCopy() {
  const text = props.draft.text.trim()
  if (!text) return
  const ok = await copyText(text)
  if (ok) {
    copied.value = true
    if (copyTimer !== undefined) window.clearTimeout(copyTimer)
    copyTimer = window.setTimeout(() => { copied.value = false }, 1800)
    store.toast('已复制正文', 'success')
  } else {
    store.toast('复制失败，请手动选中复制', 'error')
  }
}
</script>

<template>
  <div class="msg-draft-card">
    <div class="msg-draft-hd">
      <span class="msg-draft-title">
        {{ draft.title || (draft.kind === 'summary' ? '项目总结草稿' : '待办建议草稿') }}
      </span>
      <span class="tag tag-warning msg-draft-status">{{ readOnly ? '历史草稿' : '未保存' }}</span>
    </div>

    <div class="msg-draft-text">{{ draft.text }}</div>

    <div class="msg-draft-actions">
      <button type="button" class="btn btn-sm" @click="handleCopy">
        {{ copied ? '已复制' : '复制正文' }}
      </button>

      <button
        v-if="!readOnly && draft.kind === 'summary' && draft.project_id && draft.project_id > 0"
        type="button"
        class="btn btn-primary btn-sm"
        @click="emit('bring-summary', draft)"
      >
        带入项目总结
      </button>

      <button
        v-if="!readOnly && draft.kind === 'todo'"
        type="button"
        class="btn btn-primary btn-sm"
        @click="emit('create-todo', draft)"
      >
        原地新建待办
      </button>
    </div>

    <p class="msg-draft-note">
      <template v-if="readOnly">
        旧草稿，请重新查询核对。
      </template>
      <template v-else-if="draft.kind === 'summary' && draft.project_id && draft.project_id > 0">
        带入后请核对并保存。
      </template>
      <template v-else-if="draft.kind === 'summary'">
        可复制到工作总结或项目总结。
      </template>
      <template v-else>
        确认后才会创建待办。
      </template>
    </p>
  </div>
</template>

<style scoped>
.msg-draft-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  border: 1px solid var(--primary-border);
  background: var(--bg-page);
}

.msg-draft-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
}

.msg-draft-title {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.msg-draft-status {
  flex-shrink: 0;
}

.msg-draft-text {
  font-size: var(--fs-sm);
  line-height: 1.6;
  color: var(--text-1);
  white-space: pre-wrap;
  word-break: break-word;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  border: 1px solid var(--border-2);
  max-height: 240px;
  overflow-y: auto;
}

.msg-draft-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.msg-draft-note {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-3);
  line-height: 1.45;
}
</style>
