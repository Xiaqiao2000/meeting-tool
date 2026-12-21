<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'

defineOptions({ inheritAttrs: false })

const props = withDefaults(defineProps<{
  type?: 'date' | 'time' | 'datetime-local'
  modelValue?: string | null
  min?: string
  max?: string
  step?: string | number
  required?: boolean
  disabled?: boolean
  name?: string
  form?: string
}>(), { type: 'date' })

const emit = defineEmits<{
  'update:modelValue': [value: string]
  'open-change': [open: boolean]
}>()
const button = ref<HTMLButtonElement | null>(null)
const dialog = ref<HTMLDialogElement | null>(null)
const editor = ref<HTMLInputElement | null>(null)
const panelId = useId()
const open = ref(false)
const draft = ref('')
const month = ref(new Date())
const error = ref('')
const panelLabel = ref('')
let pressedOutside = false
let startingValue = ''

const kind = computed(() => ({ date: '日期', time: '时间', 'datetime-local': '日期时间' })[props.type])
const display = computed(() => props.modelValue?.replace('T', ' ') || ('选择' + kind.value))
const hasDate = computed(() => props.type !== 'time')
const monthText = computed(() => `${month.value.getFullYear()} 年 ${month.value.getMonth() + 1} 月`)
const weekdays = ['一', '二', '三', '四', '五', '六', '日']

function calendarDate(year: number, monthIndex: number, day: number): Date {
  const date = new Date(0)
  date.setFullYear(year, monthIndex, day)
  date.setHours(12, 0, 0, 0)
  return date
}

function isoDay(date: Date): string {
  return [String(date.getFullYear()).padStart(4, '0'), String(date.getMonth() + 1).padStart(2, '0'),
    String(date.getDate()).padStart(2, '0')].join('-')
}

function firstOfMonth(value: string) {
  const datePart = value.split('T')[0]
  const [year, monthNumber] = datePart.split('-').map(Number)
  if (year && monthNumber) month.value = calendarDate(year, monthNumber - 1, 1)
}

const days = computed(() => {
  const year = month.value.getFullYear()
  const index = month.value.getMonth()
  const offset = (calendarDate(year, index, 1).getDay() + 6) % 7
  const count = calendarDate(year, index + 1, 0).getDate()
  return { offset, values: Array.from({ length: count }, (_, i) => isoDay(calendarDate(year, index, i + 1))) }
})

function allowedDay(day: string) {
  return !(props.min && day < props.min.split('T')[0]) && !(props.max && day > props.max.split('T')[0])
}

const tabbableDay = computed(() => {
  const selected = draft.value.split('T')[0]
  return days.value.values.includes(selected) && allowedDay(selected) ? selected : days.value.values.find(allowedDay)
})

function navigateDays(event: KeyboardEvent, day: string) {
  const offsets: Record<string, number> = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }
  const offset = offsets[event.key]
  if (offset === undefined) return
  event.preventDefault()
  event.stopPropagation()
  const [year, monthNumber, dayNumber] = day.split('-').map(Number)
  const next = calendarDate(year, monthNumber - 1, dayNumber + offset)
  const nextDay = isoDay(next)
  if (next.getFullYear() < 1 || !allowedDay(nextDay)) return
  firstOfMonth(nextDay)
  void nextTick(() => dialog.value?.querySelector<HTMLButtonElement>(`button[aria-label="${nextDay}"]`)?.focus())
}

function moveMonth(offset: number) {
  const date = calendarDate(month.value.getFullYear(), month.value.getMonth() + offset, 1)
  if (date.getFullYear() >= 1) month.value = date
}

function pickDay(day: string) {
  let clock = draft.value.split('T')[1] || '00:00'
  if (props.min?.startsWith(day + 'T') && clock < props.min.split('T')[1]) clock = props.min.split('T')[1]
  if (props.max?.startsWith(day + 'T') && clock > props.max.split('T')[1]) clock = props.max.split('T')[1]
  draft.value = props.type === 'date' ? day : day + 'T' + clock
  if (editor.value) editor.value.value = draft.value
  error.value = ''
}

function readDraft(event: Event) {
  const input = event.currentTarget as HTMLInputElement
  draft.value = input.value
  if (hasDate.value) firstOfMonth(input.value)
  error.value = ''
}

function position() {
  if (!open.value || !dialog.value || !button.value) return
  const anchor = button.value.getBoundingClientRect()
  const panel = dialog.value.getBoundingClientRect()
  const pad = 8
  const below = anchor.bottom + 5
  const above = anchor.top - panel.height - 5
  const preferredTop = below + panel.height > window.innerHeight - pad && above >= pad ? above : below
  dialog.value.style.top = Math.max(pad, Math.min(preferredTop, window.innerHeight - panel.height - pad)) + 'px'
  dialog.value.style.left = Math.max(pad, Math.min(anchor.left, window.innerWidth - panel.width - pad)) + 'px'
}

function removeListeners() {
  window.removeEventListener('resize', position)
  window.removeEventListener('scroll', position, true)
}

function show() {
  if (open.value || props.disabled || !dialog.value) return
  startingValue = props.modelValue || ''
  draft.value = startingValue
  error.value = ''
  if (hasDate.value) {
    const today = isoDay(new Date())
    const nearest = props.min && today < props.min ? props.min : props.max && today > props.max ? props.max : today
    firstOfMonth(draft.value || nearest)
  }
  panelLabel.value = button.value?.getAttribute('aria-label') || ('选择' + kind.value)
  open.value = true
  pressedOutside = false
  emit('open-change', true)
  dialog.value.showModal()
  window.addEventListener('resize', position)
  window.addEventListener('scroll', position, true)
  void nextTick(() => {
    if (!open.value) return
    if (editor.value) editor.value.value = draft.value
    position()
    editor.value?.focus({ preventScroll: true })
  })
}

function close() {
  if (!open.value) return
  open.value = false
  if (dialog.value?.open) dialog.value.close()
  emit('open-change', false)
  removeListeners()
}

function confirm() {
  if (!editor.value || !open.value) return
  if (!editor.value.validity.valid) {
    error.value = editor.value.validationMessage
    editor.value.focus()
    void nextTick(position)
    return
  }
  const value = editor.value.value
  // Keep an unchanged model value intact if the browser normalizes its seconds.
  const changed = draft.value !== startingValue && value !== (props.modelValue || '')
  close()
  if (changed) emit('update:modelValue', value)
}

function clearDraft() {
  draft.value = ''
  if (editor.value) editor.value.value = ''
  error.value = ''
  editor.value?.focus()
}

function showRequired(event: Event) {
  const input = event.currentTarget as HTMLInputElement
  if (input.form && Array.from(input.form.elements).find(el => el.matches('input:invalid, select:invalid, textarea:invalid')) !== input) return
  button.value?.focus()
  show()
  error.value = input.validationMessage
}

function outside(e: MouseEvent) {
  const el = dialog.value
  if (!el || e.target !== el) return false
  const r = el.getBoundingClientRect()
  return e.clientX < r.left || e.clientX >= r.right || e.clientY < r.top || e.clientY >= r.bottom
}

watch(() => props.disabled, disabled => { if (disabled) close() })
onBeforeUnmount(close)
</script>

<template>
  <button
    ref="button" v-bind="$attrs" type="button" class="date-trigger" :class="{ 'date-empty': !modelValue }"
    :disabled="disabled" aria-haspopup="dialog" :aria-expanded="open" :aria-controls="panelId"
    @click.stop="show" @keydown.down.stop.prevent="show"
  >
    <span class="date-text">{{ display }}</span>
    <span aria-hidden="true" class="date-icon" :class="{ clock: type === 'time' }"></span>
  </button>
  <input hidden tabindex="-1" aria-hidden="true" :type="type" :value="modelValue || ''"
    :name="name" :form="form" :required="required" :disabled="disabled" :min="min" :max="max" :step="step"
    @invalid.prevent="showRequired" />
  <Teleport to="body">
    <dialog
      :id="panelId" ref="dialog" class="date-panel" :aria-label="panelLabel"
      @cancel.stop.prevent="close" @keydown.esc.stop.prevent="close" @close="close"
      @pointerdown.stop="pressedOutside = outside($event)" @pointerup.stop
      @click.stop="pressedOutside && outside($event) && close()"
    >
      <template v-if="open">
        <label class="date-field">
          <span>{{ panelLabel }}</span>
          <input ref="editor" class="input" :type="type" :value="draft" :step="step"
            :min="min" :max="max" :required="required" @input="readDraft" @keydown.enter.stop.prevent="confirm" />
        </label>
        <template v-if="hasDate">
          <div class="date-heading">
            <button type="button" aria-label="上个月" @click="moveMonth(-1)">‹</button>
            <strong aria-live="polite">{{ monthText }}</strong>
            <button type="button" aria-label="下个月" @click="moveMonth(1)">›</button>
          </div>
          <div class="date-grid">
            <span v-for="w in weekdays" :key="w" aria-hidden="true">{{ w }}</span>
            <span v-for="i in days.offset" :key="'empty' + i" aria-hidden="true"></span>
            <button
              v-for="(day, i) in days.values" :key="day" type="button" :aria-label="day"
              :aria-pressed="day === draft.split('T')[0]"
              :disabled="!allowedDay(day)" :tabindex="day === tabbableDay ? 0 : -1"
              @keydown="navigateDays($event, day)" @click="pickDay(day)"
            >{{ i + 1 }}</button>
          </div>
        </template>
        <p v-if="error" class="date-error" role="alert">{{ error }}</p>
        <div class="date-actions">
          <button v-if="!required" type="button" class="date-clear" @click="clearDraft">清空</button>
          <button type="button" class="btn btn-sm" @click="close">取消</button>
          <button type="button" class="btn btn-sm btn-primary" @click="confirm">确定</button>
        </div>
      </template>
    </dialog>
  </Teleport>
</template>

<style scoped>
.date-trigger { display: inline-flex; align-items: center; justify-content: space-between; gap: 8px; text-align: left; cursor: pointer; }
.date-trigger:disabled { cursor: not-allowed; }
.date-text { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-variant-numeric: tabular-nums; }
.date-empty .date-text, .date-icon { color: var(--text-3); }
.date-icon { position: relative; width: 13px; height: 13px; border: 1.5px solid currentColor; border-radius: 3px; flex-shrink: 0; }
.date-icon::before { content: ''; position: absolute; top: 3px; right: 0; left: 0; border-top: 1px solid; }
.date-icon.clock { border-radius: 50%; }
.date-icon.clock::before { top: 2px; right: auto; left: 5px; width: 3px; height: 4px; border: 0; border-left: 1px solid; border-bottom: 1px solid; }
.date-panel { position: fixed; inset: auto; top: 0; left: 0; box-sizing: border-box; margin: 0; padding: 14px; width: min(294px, calc(100vw - 16px)); max-height: calc(100vh - 16px); overflow: auto; border: 1px solid var(--border); border-radius: var(--radius-lg, 10px); color: var(--text-1); background: var(--bg-card); box-shadow: var(--shadow-3); font: inherit; }
.date-panel::backdrop { background: transparent; }
.date-field { display: block; color: var(--text-2); font-size: var(--fs-xs); }
.date-field .input { width: 100%; margin-top: 6px; }
.date-heading, .date-actions { display: flex; align-items: center; }
.date-heading { justify-content: space-between; margin: 10px 0 4px; font-size: var(--fs-sm); }
.date-heading button, .date-grid button, .date-clear { font: inherit; border: 0; background: transparent; color: var(--text-1); cursor: pointer; }
.date-heading button { width: 30px; height: 28px; border-radius: var(--radius-sm); font-size: 20px; }
.date-grid { display: grid; grid-template-columns: repeat(7, 1fr); text-align: center; font-size: var(--fs-sm); }
.date-grid span { line-height: 25px; color: var(--text-3); font-size: var(--fs-xs); }
.date-grid button { height: 28px; border-radius: var(--radius-sm); font-variant-numeric: tabular-nums; }
.date-grid button:disabled { color: var(--text-3); opacity: .45; cursor: not-allowed; }
.date-heading button:hover, .date-grid button:enabled:hover { background: var(--primary-bg); }
.date-grid button[aria-pressed="true"], .date-grid button[aria-pressed="true"]:hover { background: var(--primary); color: white; }
.date-panel button:focus-visible { outline: 2px solid var(--primary); outline-offset: -2px; }
.date-error { margin: 8px 0 0; color: var(--error); font-size: var(--fs-xs); }
.date-actions { justify-content: flex-end; gap: 8px; padding-top: 10px; margin-top: 10px; border-top: 1px solid var(--border); }
.no-flex-gap .date-actions .btn + .btn { margin-left: 8px; }
.date-clear { margin-right: auto; padding: 4px 0; color: var(--text-2); font-size: var(--fs-xs); }
</style>
