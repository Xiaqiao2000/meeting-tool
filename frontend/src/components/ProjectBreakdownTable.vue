<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import type { QuarterlyProjectRow } from '@/api/types'
import { buildProjectDetailLocation } from '@/router/navigation'

const props = defineProps<{
  rows: QuarterlyProjectRow[]
  returnPath: string
  quarterly?: boolean
  plain?: boolean
}>()

type Metric = Exclude<keyof QuarterlyProjectRow, 'id' | 'name'>
type Column = { key: Metric; label: string; hint?: string }

const columns = computed(() => {
  const list: Column[] = [
    { key: 'carry', label: props.quarterly ? '期初结转' : '结转' },
    { key: 'created', label: props.quarterly ? '本季新建' : '新增' },
    { key: 'involved', label: props.quarterly ? '周期涉及' : '涉及' },
    { key: 'completed', label: props.quarterly ? '已完成' : '完成' },
    { key: 'open', label: props.quarterly ? '期末未完' : '未完成' },
    { key: 'late', label: '逾期' },
    { key: 'blocked', label: '阻塞' },
    { key: 'fixes', label: '事件整改' },
    { key: 'future', label: '未来排期', hint: '未来开始任务，已排除在周期涉及与期末未完之外' }
  ]
  if (props.rows.some(row => (row.reopened ?? 0) > 0)) {
    list.push({ key: 'reopened', label: '重开', hint: '不计入期初结转的重开任务' })
  }
  if (props.rows.some(row => (row.unverified ?? 0) > 0)) {
    list.push({ key: 'unverified', label: '时间待核', hint: '不计入期初结转的缺失时间任务' })
  }
  return list
})
</script>

<template>
  <div class="breakdown-wrap">
    <table class="breakdown-table" :class="{ extended: columns.length > 10 }" aria-label="分项目待办统计">
      <thead>
        <tr>
          <th scope="col">项目</th>
          <th v-for="col in columns" :key="col.key" scope="col" :title="col.hint">{{ col.label }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="row.id">
          <td class="project-cell">
            <span v-if="plain" :title="row.name">{{ row.name }}</span>
            <RouterLink v-else :to="buildProjectDetailLocation(row.id, { from: returnPath })" :title="row.name">
              {{ row.name }}
            </RouterLink>
          </td>
          <td
            v-for="col in columns"
            :key="col.key"
            :class="[col.key, { positive: (row[col.key] ?? 0) > 0 }]"
          >
            <span class="small-label" :title="col.hint" aria-hidden="true">{{ col.label }}</span>
            <span class="value">{{ row[col.key] ?? 0 }}</span>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.breakdown-wrap {
  container-type: inline-size;
  overflow-x: auto;
}

.breakdown-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--fs-sm);
  font-variant-numeric: tabular-nums;
}

th, td {
  padding: var(--sp-2) clamp(var(--sp-1), 0.85cqi, var(--sp-3));
  text-align: center;
  white-space: nowrap;
  vertical-align: middle;
}

th, .small-label {
  color: var(--text-2);
  font-weight: 600;
}

thead { background: var(--table-head-bg, var(--bg-hover)); }
tbody tr:hover { background: var(--table-hover, var(--bg-hover)); }

tbody tr {
  border-top: 1px solid var(--border-2);
}
tbody tr:first-child { border-top-color: var(--table-head-line, var(--border-2)); }

th:first-child, .project-cell {
  width: 23%;
  padding-left: var(--sp-3);
  text-align: left;
  white-space: normal;
  overflow-wrap: anywhere;
}

.project-cell a {
  color: var(--primary);
}

.project-cell a:hover {
  text-decoration: underline;
}

th[title], .small-label[title] {
  text-decoration: underline dotted var(--text-3);
  text-underline-offset: 3px;
  cursor: help;
}

.completed.positive .value { color: var(--success-strong); font-weight: 600; }
.late.positive .value { color: var(--error-text); font-weight: 600; }
.blocked.positive .value, .unverified.positive .value { color: color-mix(in srgb, var(--warning-text) 76%, var(--text-1)); font-weight: 600; }
.small-label { display: none; }

/* The history and evidence panels change the available width independently of the viewport. */
@container (max-width: 740px) {
  th, td { padding-inline: var(--sp-1); font-size: var(--fs-xs); }
  th:first-child, .project-cell { width: 20%; }
}

@container (max-width: 640px) {
  table, tbody { display: block; }
  thead {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
  tbody tr {
    display: grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
    padding: 8px 6px;
    gap: 6px 0;
  }
  .extended tbody tr { grid-template-columns: repeat(6, minmax(0, 1fr)); }
  tbody tr:first-child { border-top: 0; }
  .project-cell {
    grid-column: 1 / -1;
    width: auto;
    padding: 0 6px 2px;
    font-size: var(--fs-sm);
  }
  td:not(.project-cell) { padding: 0 2px; }
  .small-label { display: block; font-weight: 400; }
  .value { font-weight: 600; font-size: var(--fs-sm); }
}

@container (max-width: 400px) {
  tbody tr, .extended tbody tr { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
</style>
