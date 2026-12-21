<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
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
    hoverPopover?: boolean
    popoverAlign?: 'left' | 'right'
  }>(),
  {
    label: '日期筛选',
    compact: false,
    disabled: false,
    hoverPopover: false,
    popoverAlign: 'left'
  }
)

const emit = defineEmits<{
  'update:modelValue': [value: UnifiedDateFilterState]
  change: [value: UnifiedDateFilterState]
}>()

const hostRef = ref<HTMLElement | null>(null)
const panelRef = ref<HTMLElement | null>(null)
const panelStyle = ref<Record<string, string>>({})
const hoveredOpen = ref(false)
const pinnedOpen = ref(false)
const focusLocked = ref(false)
const pickerOpen = ref(false)
let closeTimer: ReturnType<typeof setTimeout> | null = null

const popoverVisible = computed(() => hoveredOpen.value || pinnedOpen.value || focusLocked.value || pickerOpen.value)

function repositionPopover() {
  if (!props.hoverPopover || typeof window === 'undefined') return
  const host = hostRef.value
  const panel = panelRef.value
  if (!host || !panel) return
  const vw = document.documentElement?.clientWidth || window.innerWidth
  const margin = 12
  const hostRect = host.getBoundingClientRect()
  const panelWidth = Math.min(panel.offsetWidth || 680, Math.max(260, vw - margin * 2))
  let desiredLeft = props.popoverAlign === 'right' ? hostRect.right - panelWidth : hostRect.left
  desiredLeft = Math.max(margin, Math.min(desiredLeft, vw - margin - panelWidth))
  panelStyle.value = {
    left: `${Math.round(desiredLeft - hostRect.left)}px`,
    right: 'auto'
  }
}

watch(popoverVisible, (open, _, cleanup) => {
  if (!open || !props.hoverPopover || typeof window === 'undefined') return
  const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(repositionPopover) : null
  if (panelRef.value) observer?.observe(panelRef.value)
  if (hostRef.value) observer?.observe(hostRef.value)
  function dismissOutside(event: PointerEvent) {
    if (!pickerOpen.value && !hostRef.value?.contains(event.target as Node | null)) closePopover()
  }
  function dismissOnEscape(event: KeyboardEvent) {
    if (event.key === 'Escape' && !pickerOpen.value) closePopover()
  }
  window.addEventListener('keydown', dismissOnEscape)
  window.addEventListener('pointerdown', dismissOutside, true)
  window.addEventListener('resize', repositionPopover)
  cleanup(() => {
    observer?.disconnect()
    window.removeEventListener('resize', repositionPopover)
    window.removeEventListener('keydown', dismissOnEscape)
    window.removeEventListener('pointerdown', dismissOutside, true)
  })
  void nextTick(repositionPopover)
}, { flush: 'post' })

function clearCloseTimer() {
  if (closeTimer) {
    clearTimeout(closeTimer)
    closeTimer = null
  }
}

function onHostEnter() {
  if (!props.hoverPopover) return
  clearCloseTimer()
  hoveredOpen.value = true
}

function onHostLeave() {
  if (!props.hoverPopover) return
  clearCloseTimer()
  closeTimer = setTimeout(() => {
    hoveredOpen.value = false
  }, 220)
}

function onHostFocusIn(e: FocusEvent) {
  // Pointer focus from a preset click or a restored dialog trigger must not pin
  // a hover popover. Tab and keyboard navigation still keep the controls open.
  if (!props.hoverPopover || pickerOpen.value) return
  // Chrome 80 throws on matches(':focus-visible'). A pointer has already
  // entered the host, while Tab can move focus here without hovering it.
  focusLocked.value = CSS.supports('selector(:focus-visible)')
    ? (e.target as HTMLElement | null)?.matches(':focus-visible') ?? false
    : !hoveredOpen.value
}

function onHostKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    hostRef.value?.querySelector<HTMLButtonElement>('.udb-trigger-btn')?.focus({ preventScroll: true })
    closePopover()
  } else {
    focusLocked.value = true
  }
}

function onPickerChange(open: boolean) {
  pickerOpen.value = open
  if (open) return
  const host = hostRef.value
  if (!host?.contains(document.activeElement)) focusLocked.value = false
  if (host && !host.matches(':hover')) onHostLeave()
}

function onHostFocusOut(e: FocusEvent) {
  // The date dialog is teleported outside the host and makes the rest of the page inert.
  if (!props.hoverPopover || pickerOpen.value) return
  const next = e.relatedTarget as Node | null
  if (next && hostRef.value?.contains(next)) return
  focusLocked.value = false
  pinnedOpen.value = false
}

function togglePin() {
  if (!props.hoverPopover) return
  clearCloseTimer()
  pinnedOpen.value = !pinnedOpen.value
  if (!pinnedOpen.value) {
    hoveredOpen.value = false
    focusLocked.value = false
  }
}

function closePopover() {
  clearCloseTimer()
  hoveredOpen.value = false
  pinnedOpen.value = false
  focusLocked.value = false
}

onBeforeUnmount(() => {
  clearCloseTimer()
})

const triggerStatusText = computed(() => {
  if (props.modelValue.dateBy === 'unscheduled') return '未排期'
  if (props.modelValue.preset === 'all') return '全部'
  const presetLabel = DATE_PRESET_OPTIONS.find((p) => p.value === props.modelValue.preset)?.label || ''
  if (props.modelValue.preset === 'custom') {
    const f = props.modelValue.customFrom || '…'
    const t = props.modelValue.customTo || '…'
    return `${f} ~ ${t}`
  }
  return presetLabel || '全部'
})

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
  closePopover()
  update(defaultDateFilterState())
}
</script>

<template>
  <div
    v-if="hoverPopover"
    ref="hostRef"
    class="udb-popover-host"
    @mouseenter="onHostEnter"
    @mouseleave="onHostLeave"
    @focusin="onHostFocusIn"
    @focusout="onHostFocusOut"
    @pointerdown="focusLocked = false"
    @keydown.capture="onHostKeydown"
  >
    <button
      type="button"
      class="btn btn-sm udb-trigger-btn"
      :class="{ 'is-active': active, 'is-open': popoverVisible }"
      :disabled="disabled"
      :aria-expanded="popoverVisible"
      :title="active ? summaryText : `悬浮或点击按${label || '日期'}筛选`"
      @click="togglePin"
    >
      <span class="udb-trigger-ico" aria-hidden="true">📅</span>
      <span>{{ label || '日期筛选' }}</span>
      <span class="udb-trigger-val t-num">{{ triggerStatusText }}</span>
      <span class="udb-trigger-caret" aria-hidden="true">▾</span>
    </button>
    <button
      v-if="active"
      type="button"
      class="udb-trigger-clear"
      title="清除日期筛选"
      aria-label="清除日期筛选"
      @click.stop="resetFilter"
    >
      ×
    </button>

    <div
      v-show="popoverVisible"
      ref="panelRef"
      class="udb-popover-panel"
      :class="[`align-${popoverAlign}`, { 'is-active': active }]"
      :style="panelStyle"
      role="region"
      :aria-label="`${label || '日期筛选'}面板`"
    >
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
            @open-change="onPickerChange"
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
            @open-change="onPickerChange"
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
  </div>

  <div v-else class="unified-date-bar" :class="{ 'is-compact': compact, 'is-active': active }">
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

/* Separate the wrapped preset and custom date rows on pre-gap flexbox. */
.no-flex-gap .udb-main {
  margin-top: -6px;
}
.no-flex-gap .udb-main > * {
  margin-top: 6px;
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

/* Hover / Click Popover Mode */
.udb-popover-host {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  vertical-align: middle;
}

.udb-trigger-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
  background: var(--bg-card);
  border-color: var(--border);
  color: var(--text-2);
  transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}

.udb-trigger-btn:hover,
.udb-trigger-btn.is-open {
  border-color: var(--primary-border);
  color: var(--primary-active, var(--primary));
  background: var(--primary-bg);
}

.udb-trigger-btn.is-active {
  border-color: var(--primary);
  background: var(--primary-bg);
  color: var(--primary-active, var(--primary));
  font-weight: 500;
}

.udb-trigger-ico {
  font-size: 12px;
  line-height: 1;
}

.udb-trigger-val {
  padding: 1px 6px;
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  color: var(--text-1);
  font-size: 11px;
  max-width: 150px;
  overflow: hidden;
  text-overflow: ellipsis;
}

.udb-trigger-btn.is-active .udb-trigger-val {
  background: var(--primary);
  color: #fff;
}

.udb-trigger-caret {
  font-size: 10px;
  opacity: 0.72;
}

.udb-trigger-clear {
  appearance: none;
  border: 1px solid var(--primary-border);
  background: var(--bg-card);
  color: var(--text-2);
  border-radius: var(--radius-sm);
  width: 22px;
  height: 22px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
}

.udb-trigger-clear:hover {
  border-color: var(--error);
  color: var(--error-text, var(--error));
}

.udb-popover-panel {
  position: absolute;
  top: calc(100% + 6px);
  z-index: 60;
  width: max-content;
  max-width: min(740px, calc(100vw - 32px));
  padding: 10px 12px;
  border-radius: var(--radius-lg, var(--radius));
  border: 1px solid var(--border);
  background: var(--bg-card);
  box-shadow: 0 10px 28px rgba(15, 23, 42, 0.14);
}

.udb-popover-panel.align-left {
  left: 0;
}

.udb-popover-panel.align-right {
  right: 0;
}

.udb-popover-panel.is-active {
  border-color: var(--primary-border);
}
</style>
