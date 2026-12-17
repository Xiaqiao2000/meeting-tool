<script setup lang="ts">
import { computed } from 'vue'
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import type { DateFilterBy, DateFilterPreset } from '@/api/types'
import {
  beijingTodayIso,
  DATE_BY_OPTIONS,
  DATE_PRESET_OPTIONS,
  dateFilterSummaryLabel,
  defaultDateFilterState,
  isDateFilterActive,
  resolvePresetDateRange,
  type UnifiedDateFilterState
} from '@/utils/dateRangeFilter'

const props = withDefaults(
  defineProps<{
    modelValue: UnifiedDateFilterState
    label?: string
    compact?: boolean
    disabled?: boolean
  }>(),
  {
    label: '日期筛选',
    compact: false,
    disabled: false
  }
)

const emit = defineEmits<{
  'update:modelValue': [value: UnifiedDateFilterState]
  change: [value: UnifiedDateFilterState]
}>()

const active = computed(() => isDateFilterActive(props.modelValue))
const resolvedRange = computed(() =>
  resolvePresetDateRange(
    props.modelValue.preset,
    props.modelValue.customFrom,
    props.modelValue.customTo,
    beijingTodayIso()
  )
)
const summaryText = computed(() => dateFilterSummaryLabel(props.modelValue, beijingTodayIso()))

const pendingPresetSelectionHint = computed(() => {
  if (props.modelValue.dateBy === 'unscheduled') return ''
  if (props.modelValue.preset === 'custom' && !props.modelValue.customFrom && !props.modelValue.customTo) {
    return '可只选开始日期或结束日期'
  }
  if (props.modelValue.preset === 'all' && props.modelValue.dateBy !== 'period') {
    const byLabel = DATE_BY_OPTIONS.find((o) => o.value === props.modelValue.dateBy)?.label || ''
    return `请选择右侧时间范围以按「${byLabel}」过滤`
  }
  return ''
})

function update(next: UnifiedDateFilterState) {
  emit('update:modelValue', next)
  emit('change', next)
}

function onSelectDateBy(event: Event) {
  const nextBy = (event.target as HTMLSelectElement).value as DateFilterBy
  if (nextBy === 'unscheduled') {
    update({
      dateBy: 'unscheduled',
      preset: 'all',
      customFrom: '',
      customTo: ''
    })
    return
  }
  update({
    ...props.modelValue,
    dateBy: nextBy
  })
}

function onSelectPreset(preset: DateFilterPreset) {
  if (props.disabled) return
  if (preset === 'all') {
    update({
      dateBy: props.modelValue.dateBy === 'unscheduled' ? 'period' : props.modelValue.dateBy,
      preset: 'all',
      customFrom: '',
      customTo: ''
    })
    return
  }
  const nextBy: DateFilterBy =
    props.modelValue.dateBy === 'unscheduled' ? 'period' : props.modelValue.dateBy
  update({
    ...props.modelValue,
    dateBy: nextBy,
    preset
  })
}

function onCustomFromChange(val: string) {
  update({
    ...props.modelValue,
    dateBy: props.modelValue.dateBy === 'unscheduled' ? 'period' : props.modelValue.dateBy,
    preset: 'custom',
    customFrom: val || ''
  })
}

function onCustomToChange(val: string) {
  update({
    ...props.modelValue,
    dateBy: props.modelValue.dateBy === 'unscheduled' ? 'period' : props.modelValue.dateBy,
    preset: 'custom',
    customTo: val || ''
  })
}

function resetFilter() {
  update(defaultDateFilterState())
}
</script>

<template>
  <div class="unified-date-bar" :class="{ 'is-compact': compact, 'is-active': active }">
    <div class="udb-main">
      <div class="udb-by-wrap">
        <span v-if="label" class="udb-label">{{ label }}</span>
        <select
          class="select select-sm udb-select"
          :value="modelValue.dateBy"
          :disabled="disabled"
          aria-label="任务日期筛选口径"
          @change="onSelectDateBy"
        >
          <option v-for="opt in DATE_BY_OPTIONS" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </option>
        </select>
      </div>

      <div
        v-if="modelValue.dateBy !== 'unscheduled'"
        class="udb-presets"
        role="group"
        aria-label="快捷时间周期"
      >
        <button
          v-for="p in DATE_PRESET_OPTIONS"
          :key="p.value"
          type="button"
          class="udb-pill"
          :class="{ active: modelValue.preset === p.value }"
          :disabled="disabled"
          :aria-pressed="modelValue.preset === p.value"
          @click="onSelectPreset(p.value)"
        >
          {{ p.label }}
        </button>
      </div>
      <div v-else class="udb-unscheduled-note t-xs t-2">
        筛选未设置开始与截止/到期日期的任务
      </div>

      <div v-if="modelValue.dateBy !== 'unscheduled' && modelValue.preset === 'custom'" class="udb-custom">
        <ConfirmedDateTime
          class="input input-sm udb-date-input"
          type="date"
          aria-label="开始日期"
          :model-value="modelValue.customFrom"
          :max="modelValue.customTo || undefined"
          :disabled="disabled"
          @update:model-value="onCustomFromChange"
        />
        <span class="t-xs t-3">至</span>
        <ConfirmedDateTime
          class="input input-sm udb-date-input"
          type="date"
          aria-label="结束日期"
          :model-value="modelValue.customTo"
          :min="modelValue.customFrom || undefined"
          :disabled="disabled"
          @update:model-value="onCustomToChange"
        />
      </div>

      <div class="udb-meta">
        <span
          v-if="active && modelValue.dateBy !== 'unscheduled' && modelValue.preset !== 'custom' && resolvedRange.date_from"
          class="udb-range-badge t-xs t-num"
          :title="summaryText"
        >
          {{
            resolvedRange.date_from === resolvedRange.date_to
              ? resolvedRange.date_from
              : `${resolvedRange.date_from} ~ ${resolvedRange.date_to}`
          }}
        </span>
        <span v-else-if="pendingPresetSelectionHint" class="t-xs udb-hint">
          {{ pendingPresetSelectionHint }}
        </span>
        <button
          v-if="active || modelValue.dateBy !== 'period' || modelValue.preset !== 'all'"
          type="button"
          class="btn btn-sm btn-ghost udb-clear-btn"
          :disabled="disabled"
          @click="resetFilter"
        >
          重置日期
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.unified-date-bar {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 6px 10px;
  border-radius: var(--radius);
  border: 1px solid var(--border-light, var(--border));
  background: var(--bg-subtle, #f8fafc);
}

.unified-date-bar.is-active {
  border-color: var(--primary-border);
  background: var(--primary-bg);
}

.unified-date-bar.is-compact {
  padding: 5px 8px;
}

.udb-main {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 8px;
}

.udb-by-wrap {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.udb-label {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-2);
  white-space: nowrap;
}

.udb-select {
  width: auto;
  min-width: 98px;
  height: 28px;
  padding-top: 2px;
  padding-bottom: 2px;
  font-size: var(--fs-xs);
}

.udb-presets {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}

.udb-pill {
  appearance: none;
  border: 1px solid var(--border);
  background: var(--bg-card);
  color: var(--text-2);
  border-radius: var(--radius-sm);
  padding: 2px 8px;
  height: 26px;
  font-size: var(--fs-xs);
  line-height: 1.2;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.udb-pill:hover:not(:disabled):not(.active) {
  border-color: var(--primary);
  color: var(--primary);
}

.udb-pill.active {
  background: var(--primary);
  border-color: var(--primary);
  color: #fff;
  font-weight: 500;
}

.udb-pill:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.udb-custom {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: nowrap;
}

.udb-date-input {
  width: 132px;
  height: 28px;
  font-size: var(--fs-xs);
}

.udb-unscheduled-note {
  padding: 2px 6px;
  white-space: nowrap;
}

.udb-meta {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-left: auto;
}

.udb-range-badge {
  padding: 2px 7px;
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  border: 1px solid var(--primary-border);
  color: var(--primary-active, var(--primary));
  white-space: nowrap;
}

.udb-hint {
  color: var(--warning-text, #b45309);
  white-space: nowrap;
}

.udb-clear-btn {
  height: 26px;
  padding: 0 8px;
  font-size: var(--fs-xs);
  white-space: nowrap;
}
</style>
