<script setup lang="ts">
import { computed } from 'vue'
import { parseStructuredText } from '@/utils/structuredText'

const props = defineProps<{
  text: string | null | undefined
  emptyText?: string
}>()

const blocks = computed(() => parseStructuredText(props.text))
</script>

<template>
  <div class="stv-root">
    <p v-if="!blocks.length" class="stv-empty t-sm t-3">{{ emptyText || '—' }}</p>
    <template v-else>
      <template v-for="(block, idx) in blocks" :key="idx">
        <div v-if="block.type === 'spacer'" class="stv-spacer" aria-hidden="true" />
        <div v-else-if="block.type === 'project'" class="stv-project">
          <span class="stv-project-bar" aria-hidden="true" />
          <span class="stv-project-title">{{ block.title }}</span>
        </div>
        <div v-else-if="block.type === 'stage'" class="stv-stage">
          {{ block.title }}
        </div>
        <ul v-else-if="block.type === 'items'" class="stv-list">
          <li v-for="(line, li) in block.lines" :key="li" class="stv-item">{{ line }}</li>
        </ul>
        <ol v-else-if="block.type === 'ordered'" class="stv-ol">
          <li v-for="(line, li) in block.lines" :key="li" class="stv-item">{{ line }}</li>
        </ol>
        <pre v-else-if="block.type === 'code'" class="stv-code"><code>{{ block.content }}</code></pre>
        <p v-else class="stv-para">
          <template v-for="(line, li) in block.lines" :key="li">
            <br v-if="li > 0" />
            <span v-if="/^(?:整体|会议范围|筛选)完成度 /.test(line)" class="stv-progress">{{ line }}</span>
            <template v-else-if="/^本人(?:贡献|安排)[：:　]/.test(line)">
              <strong class="stv-own">{{ line.slice(0, 4) }}：</strong>{{ line.slice(5).trimStart() }}
            </template>
            <template v-else>{{ line }}</template>
          </template>
        </p>
      </template>
    </template>
  </div>
</template>

<style scoped>
.stv-root {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  color: var(--text-1);
  font-size: var(--fs-sm);
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.stv-empty {
  margin: 0;
}

.stv-spacer {
  height: 6px;
  border-top: 1px dashed var(--border-2);
  margin: 4px 0 2px;
}

.stv-project {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 10px;
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  font-weight: 600;
  color: var(--text-1);
}

.stv-project-bar {
  width: 3px;
  height: 14px;
  border-radius: 2px;
  background: var(--primary);
  flex-shrink: 0;
}

.stv-project-title {
  min-width: 0;
}

.stv-stage {
  margin-top: 2px;
  padding-left: 10px;
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--primary-active, var(--primary));
}

.stv-list,
.stv-ol {
  margin: 0;
  padding-left: 22px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.stv-list {
  list-style: disc;
}

.stv-ol {
  list-style: decimal;
}

.stv-code {
  margin: 4px 0;
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: var(--fs-xs);
  line-height: 1.55;
  overflow-x: auto;
  white-space: pre;
}

.stv-item {
  color: var(--text-1);
  white-space: pre-wrap;
}

.stv-para {
  margin: 0;
  white-space: pre-wrap;
}

.stv-progress {
  color: var(--text-2);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-sm);
  font-weight: 600;
}
.stv-own {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-2);
}
</style>
