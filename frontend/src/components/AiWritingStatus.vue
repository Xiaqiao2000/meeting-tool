<script setup lang="ts">
import { computed } from 'vue'
import type { WritingGenerateResponse } from '@/api/types'
import { writingOrigin } from '@/utils/writingOrigin'
import AiMark from './AiMark.vue'

const props = defineProps<{
  result?: WritingGenerateResponse | null
  busy?: boolean
  elapsed?: number
  activity?: string
  detailed?: boolean
  busyModel?: string
  local?: boolean
}>()

// A saved document records the model that actually handled this operation.
// Changing today's model selection must not change the attribution on past reports.
const attribution = computed(() => {
  if (props.busy) return props.local ? '' : props.busyModel
  const usage = props.result?.generation
  if (!usage?.model_label || usage.model_id === 'local') return ''
  if (props.result?.mode === 'llm') return usage.model_label
  return usage.failure_detail ? `尝试调用 ${usage.model_label}` : ''
})

const status = computed(() => {
  if (props.busy) return {
    kind: 'busy', label: `${props.local ? '按记录整理' : 'AI 生成'} · ${props.activity || '正在整理'}`,
    detail: '正在整理当前材料'
  }
  if (props.result) return writingOrigin(props.result)
  if (props.local) return { kind: 'local', label: '按记录整理', detail: '直接按站内记录整理，不调用模型' }
  return { kind: 'ready', label: 'AI 辅助', detail: '使用所选模型生成，也可切换按记录整理' }
})
</script>

<template>
  <span class="ai-status" :class="`is-${status.kind}`" :title="status.detail">
    <span class="ai-status-badge" role="status" aria-atomic="true">
      <AiMark :busy="busy" :local="status.kind === 'local'" />
      {{ status.label }}
    </span>
    <span v-if="attribution" class="ai-status-model">{{ attribution }}</span>
    <span v-if="busy" class="ai-status-time t-num">已等待 {{ elapsed ?? 0 }} 秒</span>
    <span v-else-if="detailed && result" class="ai-status-note">{{ status.detail }}</span>
  </span>
</template>

<style scoped>
.ai-status {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 8px;
  min-width: 0;
  max-width: 100%;
  font-size: var(--fs-xs);
  line-height: 1.55;
  font-weight: 400;
  color: var(--text-2);
  vertical-align: middle;
  overflow-wrap: anywhere;
  white-space: normal;
}
.ai-status-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  max-width: 100%;
  padding: 2px 7px;
  border-radius: 6px;
  font-weight: 600;
  color: #4145ac;
  background: #f2f2ff;
  border: 1px solid #cfcefb;
}
.is-busy .ai-status-badge {
  color: var(--primary-active);
  background: var(--primary-bg);
  border-color: var(--primary-border);
}
.is-llm .ai-status-badge {
  color: #086351;
  background: #ebfaf5;
  border-color: #a1ddc8;
}
.is-partial .ai-status-badge {
  color: #8c4b08;
  background: #fff7e6;
  border-color: #ffd591;
}
.is-local .ai-status-badge {
  color: var(--text-2);
  background: var(--bg-hover);
  border-color: var(--border);
}
.ai-status-time { white-space: nowrap; }
.ai-status-model { max-width: 100%; overflow-wrap: anywhere; }
</style>
