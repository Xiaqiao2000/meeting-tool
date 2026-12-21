<script setup lang="ts">
import { onBeforeUnmount, onMounted, onUpdated, ref } from 'vue'

// Flat tables only. The available width may come from a drawer or a side panel.
const props = defineProps<{ stackBelow: number }>()
const table = ref<HTMLTableElement | null>(null)
const stacked = ref(false)
let observer: ResizeObserver | undefined

function labelCells() {
  const el = table.value
  const header = el?.tHead?.rows[0]
  if (!stacked.value || !el || !header) return
  const columns = Array.from(header.cells, (th) => ({
    label: th.textContent?.trim() ?? '',
    full: th.hasAttribute('data-full') || th.classList.contains('col-op')
  }))
  for (const body of el.tBodies) {
    for (const row of body.rows) {
      // Empty-state and detail rows already have their own full-width content.
      if (row.cells.length !== columns.length) continue
      columns.forEach(({ label, full }, index) => {
        const cell = row.cells[index]!
        cell.dataset.field = label
        cell.toggleAttribute('data-full', full)
      })
    }
  }
}

onMounted(() => {
  const container = table.value?.parentElement
  if (!container) return
  observer = new ResizeObserver(([entry]) => {
    if (entry) stacked.value = entry.contentRect.width < props.stackBelow
  })
  observer.observe(container)
})
onUpdated(labelCells)
onBeforeUnmount(() => observer?.disconnect())
</script>

<template>
  <table ref="table" class="table" :class="{ 'record-rows': stacked }">
    <slot />
  </table>
</template>

<style>
table.table.record-rows,
table.table.record-rows > tbody {
  display: block;
  min-width: 0;
  width: 100%;
}
.table.record-rows > colgroup { display: none; }
.table.record-rows > thead:not(.with-select-all),
.table.record-rows > thead.with-select-all th:not(.col-check) {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
}
.table.record-rows > tbody > tr {
  position: relative;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 12em), 1fr));
  align-items: start;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border-bottom: 1px solid var(--border);
}
.table.record-rows > tbody > tr > td[data-field],
.table.record-rows > tbody > tr > td[colspan] {
  width: auto;
  min-width: 0;
  max-width: none;
  height: auto;
  padding: 0;
  border: none;
  /* Some desktop numeric columns use inline end alignment. */
  text-align: left !important;
  white-space: normal;
  overflow-wrap: anywhere;
}
.table.record-rows > tbody > tr > td[data-full],
.table.record-rows > tbody > tr > td[colspan] {
  grid-column: 1 / -1;
}
.table.record-rows > tbody > tr > td[data-field]::before {
  content: attr(data-field);
  display: block;
  margin-bottom: 3px;
  font-size: var(--fs-xs);
  font-weight: 500;
  color: var(--text-2);
}
.table.record-rows > tbody > tr > td[data-field] .op-actions,
.table.record-rows > tbody > tr > td[data-field] .op-links {
  flex-wrap: wrap;
  justify-content: flex-start;
  row-gap: var(--sp-2);
}
</style>
