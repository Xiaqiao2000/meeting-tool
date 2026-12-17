<script setup lang="ts">
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    page: number
    pageSize: number
    total: number
    pageSizes?: number[]
    unit?: string
    compact?: boolean
    hideSinglePage?: boolean
    showTotal?: boolean
    sliderLabel?: string
  }>(),
  {
    unit: '条',
    compact: false,
    hideSinglePage: true,
    showTotal: true
  }
)

const emit = defineEmits<{
  (e: 'update:page', value: number): void
  (e: 'update:pageSize', value: number): void
}>()

const totalPages = computed(() =>
  Math.max(1, Math.ceil(Math.max(0, props.total) / Math.max(1, props.pageSize)))
)

const currentPage = computed(() => Math.min(Math.max(1, props.page), totalPages.value))

const shouldRender = computed(() => {
  if (props.total <= 0) return false
  if (!props.hideSinglePage) return true
  return totalPages.value > 1 || (props.pageSizes && props.pageSizes.length > 0 && props.total > Math.min(...props.pageSizes))
})

const pageTokens = computed<Array<number | 'ellipsis-left' | 'ellipsis-right'>>(() => {
  const total = totalPages.value
  const cur = currentPage.value
  if (total <= (props.compact ? 5 : 7)) {
    return Array.from({ length: total }, (_, idx) => idx + 1)
  }
  const tokens: Array<number | 'ellipsis-left' | 'ellipsis-right'> = [1]
  const start = Math.max(2, cur - 1)
  const end = Math.min(total - 1, cur + 1)
  if (start > 2) tokens.push('ellipsis-left')
  for (let p = start; p <= end; p++) tokens.push(p)
  if (end < total - 1) tokens.push('ellipsis-right')
  tokens.push(total)
  return tokens
})

function goTo(target: number) {
  const clamped = Math.min(Math.max(1, target), totalPages.value)
  if (clamped !== currentPage.value) {
    emit('update:page', clamped)
  }
}

function handlePageSizeChange(event: Event) {
  const next = Number((event.target as HTMLSelectElement).value)
  if (Number.isFinite(next) && next > 0 && next !== props.pageSize) {
    emit('update:pageSize', next)
    emit('update:page', 1)
  }
}
</script>

<template>
  <div v-if="shouldRender" class="cpg-bar" :class="{ 'cpg-compact': compact }" @click.stop>
    <div v-if="showTotal" class="cpg-summary">
      <span>
        共 <b class="t-num t-1">{{ total }}</b> {{ unit }}
      </span>
      <span v-if="totalPages > 1" class="cpg-page-stat">
        · 第 <b class="t-num t-1">{{ currentPage }}</b>/{{ totalPages }} 页
      </span>
    </div>

    <input
      v-if="sliderLabel && totalPages > 1"
      class="cpg-slider"
      type="range"
      min="1"
      :max="totalPages"
      step="1"
      :value="currentPage"
      :aria-label="sliderLabel"
      :aria-valuetext="`第 ${currentPage} 页，共 ${totalPages} 页`"
      @input="goTo(($event.target as HTMLInputElement).valueAsNumber)"
    />

    <div class="cpg-controls">
      <select
        v-if="pageSizes && pageSizes.length > 0"
        class="select cpg-size-select"
        :value="pageSize"
        aria-label="每页条数"
        @change="handlePageSizeChange"
      >
        <option v-for="size in pageSizes" :key="size" :value="size">{{ size }} {{ unit }}/页</option>
      </select>

      <div v-if="totalPages > 1" class="pagination cpg-pages">
        <button
          type="button"
          class="pg"
          :disabled="currentPage <= 1"
          :aria-label="compact ? '上一页' : undefined"
          @click="goTo(currentPage - 1)"
        >
          {{ compact ? '‹' : '上一页' }}
        </button>

        <template v-for="tok in pageTokens" :key="String(tok)">
          <span v-if="typeof tok === 'string'" class="cpg-ellipsis" aria-hidden="true">…</span>
          <button
            v-else
            type="button"
            class="pg t-num"
            :class="{ active: tok === currentPage }"
            @click="goTo(tok)"
          >
            {{ tok }}
          </button>
        </template>

        <button
          type="button"
          class="pg"
          :disabled="currentPage >= totalPages"
          :aria-label="compact ? '下一页' : undefined"
          @click="goTo(currentPage + 1)"
        >
          {{ compact ? '›' : '下一页' }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.cpg-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-2) 0;
  font-size: var(--fs-sm);
  color: var(--text-3);
}

.cpg-summary {
  white-space: nowrap;
}

.cpg-page-stat {
  margin-left: 2px;
}

.cpg-slider {
  width: clamp(9rem, 26%, 22rem);
  max-width: 100%;
  height: var(--ctl-sm);
  margin: 0;
  accent-color: var(--primary);
  cursor: pointer;
}

.cpg-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-left: auto;
}

.cpg-size-select {
  width: auto;
  min-width: 6.4em;
  min-height: var(--ctl-md);
  height: auto;
  font-size: var(--fs-xs);
  padding: 0.2em var(--sp-2);
}

.cpg-pages {
  margin-top: 0;
  gap: 0.3em;
}

.cpg-pages .pg[disabled] {
  opacity: 0.45;
  cursor: not-allowed;
}

.cpg-pages .pg[disabled]:hover {
  border-color: var(--border);
  color: inherit;
}

.cpg-ellipsis {
  padding: 0 0.3em;
  color: var(--text-3);
  user-select: none;
}

.cpg-compact {
  font-size: var(--fs-xs);
  padding: 0.4em 0 0.15em;
}

.cpg-compact .cpg-pages .pg {
  min-width: var(--ctl-sm);
  min-height: var(--ctl-sm);
  height: auto;
  padding: 0.15em 0.5em;
  font-size: var(--fs-xs);
}

.cpg-compact .cpg-size-select {
  min-height: var(--ctl-sm);
  height: auto;
  min-width: 5.8em;
}
</style>
