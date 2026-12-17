<script setup lang="ts">
import { computed } from 'vue'
import { useAppStore } from '@/stores/app'
import { copyText } from '@/utils/clipboard'

const props = defineProps<{ text: string; retained?: boolean }>()
const store = useAppStore()
// A diagnostic is signed as one plain-text field. Keep the original value intact for saves.
const diagnostic = computed(() => props.text.match(/^(.+。)排查编号 ([a-f0-9]{32})$/))
// A separate, visible tag already identifies retained sections.
const partial = computed(() => {
  const msg = diagnostic.value?.[1] || ''
  return msg.startsWith('部分段落')
})

async function copyReference() {
  const id = diagnostic.value?.[2]
  if (!id) return
  const ok = await copyText(id)
  store.toast(ok ? '已复制排查编号' : '请手动复制排查编号', ok ? 'success' : 'error')
}
</script>

<template>
  <div class="writing-notice" :class="{ retained }" :role="diagnostic || retained ? 'status' : undefined">
    <strong v-if="retained">已保留原内容</strong>
    <template v-if="!partial">{{ diagnostic?.[1] ?? text }}</template>
    <details v-if="diagnostic" class="tech-details">
      <summary>技术详情</summary>
      <span v-if="partial" class="tech-msg">{{ diagnostic[1] }}</span>
      <div class="trace">
        <span>排查编号 <code>{{ diagnostic[2] }}</code></span>
        <button type="button" class="btn btn-sm" @click="copyReference">复制排查编号</button>
      </div>
    </details>
  </div>
</template>

<style scoped>
.writing-notice {
  min-width: 0;
  color: var(--text-1);
  font-size: var(--fs-sm);
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.retained {
  padding: var(--sp-2) var(--sp-3);
  margin-bottom: var(--sp-2);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  border-radius: var(--radius);
}
.retained strong { margin-right: var(--sp-2); }
.writing-notice summary {
  cursor: pointer;
  color: var(--text-2);
  font-size: var(--fs-xs);
}
.trace {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-3);
  margin-top: var(--sp-1);
  color: var(--text-2);
  font-size: var(--fs-xs);
}
.trace code { user-select: all; }
.trace button { color: var(--primary-active); }
</style>
