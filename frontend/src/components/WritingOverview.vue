<script setup lang="ts">
import { computed } from 'vue'
import type { WritingSection } from '@/api/types'
import { writingBodySections } from '@/utils/structuredText'
import StructuredTextView from './StructuredTextView.vue'

const props = defineProps<{
  sections: WritingSection[]
  mode?: 'llm' | 'local'
  editable?: boolean
}>()
const emit = defineEmits<{ 'edit-section': [key: string] }>()
const visibleSections = computed(() => writingBodySections(props.sections))
</script>

<template>
  <article class="writing-overview" aria-label="正文概览">
    <section v-for="sec in visibleSections" :key="sec.key">
      <div class="writing-heading">
        <h3>{{ sec.label }}</h3>
        <span
          v-if="mode === 'llm' && sec.source === 'records'"
          class="writing-source-note"
          title="本段未采用模型改写，已保留按站内记录整理的原文"
        >按记录整理</span>
        <button
          v-if="editable"
          type="button"
          class="btn btn-sm btn-text writing-sec-edit"
          @click="emit('edit-section', sec.key)"
        >编辑本段</button>
        <slot name="action" :section="sec" />
      </div>
      <div :class="{ 'writing-sec-clickable': editable }" @dblclick="editable && emit('edit-section', sec.key)">
        <StructuredTextView :text="sec.text" />
      </div>
    </section>
    <p v-if="!visibleSections.length" class="t-sm t-2">暂无可展示的正文。</p>
  </article>
</template>

<style scoped>
.writing-overview {
  min-width: 0;
  padding: 6px 2px;
  overflow-wrap: anywhere;
}
.writing-overview section + section { margin-top: 24px; }
.writing-heading {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
  margin-bottom: 7px;
}
.writing-heading h3 {
  margin: 0;
  color: var(--text-1);
  font-size: var(--fs-h3);
  font-weight: 650;
  line-height: 1.55;
}
.writing-source-note {
  font-size: var(--fs-xs);
  color: var(--text-3);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  border-radius: var(--radius-sm);
  padding: 1px 6px;
}
.writing-sec-edit {
  margin-left: auto;
  opacity: 0.72;
  font-size: var(--fs-xs);
}
.writing-overview section:hover .writing-sec-edit,
.writing-sec-edit:focus-visible {
  opacity: 1;
}
.writing-sec-clickable {
  cursor: text;
}
.writing-heading h3::before {
  content: '';
  display: inline-block;
  height: .9em;
  width: 3px;
  margin-right: 9px;
  vertical-align: -.04em;
  border-radius: 2px;
  background: var(--primary);
}
.writing-overview :deep(.stv-root) {
  max-width: 64em;
  font-size: var(--fs-body);
  line-height: 1.85;
  gap: 4px;
}
.writing-overview :deep(.stv-project) {
  padding: 0;
  border: 0;
  background: none;
  color: var(--primary-active);
}
.writing-overview :deep(.stv-project-bar) { display: none; }
.writing-overview :deep(.stv-stage) {
  padding: 0;
  margin: 0;
  color: var(--text-2);
  font-size: var(--fs-sm);
}
.writing-overview :deep(.stv-list),
.writing-overview :deep(.stv-ol) { gap: 2px; }
.writing-overview :deep(.stv-item::marker) { color: var(--text-3); }
.writing-overview :deep(.stv-spacer) { margin: 0; border: 0; }
</style>
