<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useId, useTemplateRef, watch } from 'vue'
import { manualPopover } from '@/utils/nativePopover'

defineOptions({ inheritAttrs: false })
const props = defineProps<{
  modelValue?: string
  systems: { systemId: string; systemName: string }[]
  disabled: boolean
  searchable: boolean
}>()
const emit = defineEmits<{ 'update:modelValue': [value: string] }>()
const field = useTemplateRef<HTMLInputElement>('field')
const menu = useTemplateRef<HTMLElement>('menu')
const list = useTemplateRef<HTMLElement>('list')
const listId = useId()
const open = ref(false)
const query = ref('')
const highlighted = ref(0)
const matches = computed(() => {
  const term = query.value.trim().toLowerCase()
  return props.systems.filter(s => s.systemId.toLowerCase().includes(term) || s.systemName.toLowerCase().includes(term))
})
const optionId = (i: number) => listId + '-opt-' + i

function place() {
  if (!open.value || !menu.value || !field.value) return
  const box = field.value.getBoundingClientRect()
  const el = menu.value
  el.style.left = Math.max(8, Math.min(box.left, innerWidth - el.offsetWidth - 8)) + 'px'
  const top = box.bottom + 4
  el.style.top = (top + el.offsetHeight <= innerHeight ? top : Math.max(8, box.top - el.offsetHeight - 4)) + 'px'
}
async function show(initialQuery = '') {
  if (open.value || props.disabled || !props.searchable) return
  query.value = initialQuery
  highlighted.value = 0
  open.value = true
  await nextTick()
  if (!open.value) return
  menu.value?.showPopover?.()
  place()
  window.addEventListener('resize', place)
  window.addEventListener('scroll', place, true)
}
function close(restoreFocus = false, syncField = true) {
  // Return focus while show() still sees an open menu.
  if (restoreFocus) field.value?.focus({ preventScroll: true })
  open.value = false
  const el = menu.value
  if (el?.hidePopover && el.isConnected && el.matches(':popover-open')) el.hidePopover()
  window.removeEventListener('resize', place)
  window.removeEventListener('scroll', place, true)
  if (syncField && props.searchable && field.value) {
    field.value.value = props.modelValue || ''
  }
  if (restoreFocus) field.value?.select()
}
function input(event: Event) {
  const value = (event.target as HTMLInputElement).value
  if (!props.searchable) { emit('update:modelValue', value); return }
  if (!open.value) {
    void show(value)
    return
  }
  query.value = value
  highlighted.value = 0
  if (list.value) list.value.scrollTop = 0
}
function choose(i: number) {
  const item = matches.value[i]
  if (!item) return
  emit('update:modelValue', item.systemId)
  if (field.value) field.value.value = item.systemId
  close(true, false)
}
function onBlur(e: FocusEvent) {
  if (e.relatedTarget === field.value || (e.relatedTarget instanceof Node && menu.value?.contains(e.relatedTarget))) return
  close(false, true)
}
function keydown(e: KeyboardEvent) {
  if (!props.searchable || e.isComposing) return
  if (e.key === 'Escape' && open.value) { e.preventDefault(); e.stopPropagation(); close(true, true); return }
  if (e.key === 'Enter' && open.value) { e.preventDefault(); choose(highlighted.value); return }
  if (!['ArrowDown', 'ArrowUp'].includes(e.key)) return
  e.preventDefault()
  if (!open.value) { void show(); return }
  const delta = e.key === 'ArrowDown' ? 1 : -1
  const idx = Math.min(matches.value.length - 1, Math.max(0, highlighted.value + delta))
  if (idx >= 0) {
    highlighted.value = idx
    const option = list.value?.children[idx]
    if (option instanceof HTMLElement && list.value) {
      const top = option.offsetTop
      const bottom = top + option.offsetHeight
      if (top < list.value.scrollTop) list.value.scrollTop = top
      else if (bottom > list.value.scrollTop + list.value.clientHeight) list.value.scrollTop = bottom - list.value.clientHeight
    }
  }
}
watch([() => props.disabled, () => props.searchable], ([disabled, searchable]) => {
  if ((disabled || !searchable) && open.value) close(false, false)
})
watch([matches, open], () => nextTick(place))
onBeforeUnmount(() => close(false, false))
</script>

<template>
  <span class="system-field">
  <input ref="field" v-bind="$attrs" :value="open ? query : modelValue" :disabled="disabled"
    :role="searchable ? 'combobox' : undefined" :aria-expanded="searchable ? open : undefined"
    :aria-controls="open ? listId : undefined" :aria-autocomplete="searchable ? 'list' : undefined"
    :aria-activedescendant="open && matches.length ? optionId(highlighted) : undefined"
    :placeholder="open ? '名称或 ID' : '系统 ID'" autocomplete="off"
    @focus="show()" @click="show()" @blur="onBlur" @input="input" @keydown="keydown" />
    <span v-if="searchable" class="system-arrow" aria-hidden="true"></span>
  </span>
  <div v-if="open" ref="menu" :popover="manualPopover" class="system-menu" @pointerdown.stop @pointerup.stop @focusout="onBlur" @keydown="keydown">
    <div :id="listId" ref="list" role="listbox" tabindex="-1" aria-label="投产系统">
      <button v-for="(item, i) in matches" :id="optionId(i)" :key="item.systemId" type="button"
        tabindex="-1" role="option" :aria-selected="item.systemId === modelValue" :class="{ current: i === highlighted }"
        @pointerdown.prevent @mousemove="highlighted = i" @click="choose(i)">
        <span>{{ item.systemName }}</span><b>{{ item.systemId }}</b>
      </button>
      <div v-if="!matches.length" class="empty">没有匹配的系统</div>
    </div>
  </div>
</template>

<style scoped>
.system-field { position: relative; display: block; }
.system-field input[role=combobox] { padding-right: 1.3em; }
.system-arrow { position: absolute; right: .5em; top: 50%; width: .4em; height: .4em; border: solid var(--text-2); border-width: 0 1px 1px 0; transform: translateY(-70%) rotate(45deg); pointer-events: none; }
.system-menu { position: fixed; inset: auto; margin: 0; width: min(320px, calc(100vw - 16px)); padding: 4px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--bg-card); color: var(--text-1); box-shadow: var(--shadow-2); z-index: 10; }
[role=listbox] { position: relative; max-height: min(14rem, 45vh); overflow-y: auto; overscroll-behavior: contain; }
[role=listbox]::-webkit-scrollbar { width: 10px; }
[role=listbox]::-webkit-scrollbar-thumb { background: var(--text-3); }
[role=option] { display: flex; align-items: center; justify-content: space-between; gap: 12px; width: 100%; padding: 7px 8px; text-align: left; color: inherit; border: 0; background: transparent; cursor: pointer; font: inherit; }
[role=option].current { background: var(--primary-bg); }
[role=option] b { font-size: var(--fs-xs); }
.empty { padding: 6px 8px; font-size: var(--fs-sm); }
</style>
