<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import type { Project } from '@/api/types'
import CompactPagination from '@/components/CompactPagination.vue'
import { useClientPagination } from '@/composables/useClientPagination'
import { useAppStore } from '@/stores/app'

interface GroupOption {
  id: number
  name: string
  kind: string
  count: number
}

type Mode = 'groups' | 'projects'
interface Result {
  id: number | null
  name: string
  detail: string
  eventGroup: boolean
}

const props = withDefaults(
  defineProps<{
    groupId: number | null
    groups: GroupOption[]
    projects: Project[]
    totalActive: number
    activeProjectId?: number | null
    countLabel?: string
  }>(),
  {
    activeProjectId: null,
    countLabel: '进行中'
  }
)
const emit = defineEmits<{
  selectGroup: [id: number | null]
  openProject: [id: number]
}>()

const store = useAppStore()
const id = useId()
const root = ref<HTMLElement | null>(null)
const popover = ref<HTMLElement | null>(null)
const trigger = ref<HTMLButtonElement | null>(null)
const search = ref<HTMLInputElement | null>(null)
const list = ref<HTMLElement | null>(null)
const open = ref(false)
const mode = ref<Mode>('groups')
const term = ref('')
const inputLabel = computed(() => mode.value === 'groups' ? '搜索分组' : '搜索项目')
const currentName = computed(() => props.groupId === null ? '全部分组' : store.groupName(props.groupId))
const currentEventGroup = computed(() => props.groups.some(g => g.id === props.groupId && g.kind === 'events'))
const keyword = computed(() => term.value.trim().toLowerCase())

const groupResults = computed<Result[]>(() => {
  const groups = [{ id: null, name: '全部分组', kind: '', count: props.totalActive }, ...props.groups]
  return groups.filter(g => g.name.toLowerCase().includes(keyword.value)).map(g => ({
    id: g.id,
    name: g.name,
    detail: `${props.countLabel} ${g.count}`,
    eventGroup: g.kind === 'events'
  }))
})
const projectResults = computed<Result[]>(() => store.sortProjectsByGroup(props.projects)
  .filter(p => p.name.toLowerCase().includes(keyword.value))
  .map(p => ({
    id: p.id,
    name: p.name,
    detail: store.groupName(p.group_id),
    eventGroup: p.group_kind === 'events'
  })))
const results = computed(() => mode.value === 'groups' ? groupResults.value : projectResults.value)
const navPagination = useClientPagination(results, 12)
const visibleResults = navPagination.items
const canSearchProjects = computed(() =>
  mode.value === 'groups' && !groupResults.value.length && projectResults.value.length > 0
)

function syncSelectionPage(targetMode: Mode) {
  if (targetMode === 'groups') {
    const idx = groupResults.value.findIndex((g) => g.id === props.groupId)
    if (idx >= 0) {
      navPagination.goToIndex(idx)
      return
    }
  } else if (props.activeProjectId !== null && props.activeProjectId !== undefined) {
    const idx = projectResults.value.findIndex((p) => p.id === props.activeProjectId)
    if (idx >= 0) {
      navPagination.goToIndex(idx)
      return
    }
  }
  navPagination.resetPage()
}

watch(keyword, () => {
  navPagination.resetPage()
})

watch(navPagination.page, () => {
  nextTick(() => {
    if (list.value) list.value.scrollTop = 0
  })
})

function revealPopover() {
  popover.value?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
}

function show() {
  mode.value = 'groups'
  term.value = ''
  syncSelectionPage('groups')
  open.value = true
  nextTick(() => {
    search.value?.focus({ preventScroll: true })
    revealPopover()
  })
}

function close(restoreFocus = true) {
  open.value = false
  if (restoreFocus) trigger.value?.focus()
}

function switchMode(value: Mode, focusSearch = true) {
  mode.value = value
  if (!keyword.value) {
    syncSelectionPage(value)
  } else {
    navPagination.resetPage()
  }
  nextTick(() => {
    if (list.value) list.value.scrollTop = 0
    if (focusSearch) search.value?.focus()
    else root.value?.querySelector<HTMLButtonElement>('[role="tab"][aria-selected="true"]')?.focus()
  })
}

function select(item: Result) {
  if (mode.value === 'groups') {
    close()
    emit('selectGroup', item.id)
  } else if (item.id !== null) {
    close(false)
    emit('openProject', item.id)
  }
}

function focusOption(index: number) {
  const options = list.value?.querySelectorAll<HTMLButtonElement>('[role="option"]')
  if (!options?.length) return
  const pos = Math.min(Math.max(index, 0), options.length - 1)
  options[pos].focus({ preventScroll: true })
  options[pos].scrollIntoView({ block: 'nearest' })
}

function onSearchKey(event: KeyboardEvent) {
  if (event.isComposing) return
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    focusOption(event.key === 'ArrowDown' ? 0 : visibleResults.value.length - 1)
  } else if (event.key === 'Enter') {
    event.preventDefault()
    if (visibleResults.value.length) select(visibleResults.value[0])
    else if (canSearchProjects.value) switchMode('projects')
  }
}

function onOptionKey(event: KeyboardEvent, index: number) {
  if (event.key === 'ArrowUp' && index === 0) {
    event.preventDefault()
    search.value?.focus()
  } else if (['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) {
    event.preventDefault()
    if (event.key === 'Home') focusOption(0)
    else if (event.key === 'End') focusOption(visibleResults.value.length - 1)
    else focusOption(index + (event.key === 'ArrowUp' ? -1 : 1))
  }
}

function onOutside(event: PointerEvent | FocusEvent) {
  const next = event instanceof FocusEvent ? event.relatedTarget : event.target
  if (open.value && next instanceof Node && !root.value?.contains(next)) close(false)
}

onMounted(() => document.addEventListener('pointerdown', onOutside))
onBeforeUnmount(() => document.removeEventListener('pointerdown', onOutside))
watch(open, (visible, _, onCleanup) => {
  if (!visible) return
  window.addEventListener('resize', revealPopover)
  onCleanup(() => window.removeEventListener('resize', revealPopover))
})
</script>

<template>
  <div ref="root" class="navigator mb-4" @focusout="onOutside">
    <button
      ref="trigger"
      type="button"
      class="btn nav-trigger"
      aria-haspopup="dialog"
      :aria-label="`项目导航：${currentName}${currentEventGroup ? '（内置事件组）' : ''}，查找分组或项目`"
      :aria-expanded="open"
      :aria-controls="`${id}-dialog`"
      @click="open ? close() : show()"
      @keydown.down.prevent="show"
    >
      <span class="current-name" :title="currentName">{{ currentName }}</span>
      <span v-if="currentEventGroup" class="tag tag-event-group">内置事件组</span>
      <span class="trigger-hint">查找分组或项目</span>
      <svg width="12" height="12" viewBox="0 0 12 12" fill="none" aria-hidden="true">
        <path d="m2.5 4.5 3.5 3.5 3.5-3.5" stroke="currentColor" stroke-width="1.5" />
      </svg>
    </button>

    <div
      v-if="open"
      :id="`${id}-dialog`"
      ref="popover"
      class="nav-popover"
      role="dialog"
      aria-label="项目导航"
      @keydown.esc.stop.prevent="close()"
    >
      <div class="nav-tabs" role="tablist" aria-label="导航范围">
        <button
          v-for="tab in (['groups', 'projects'] as const)"
          :id="`${id}-${tab}`"
          :key="tab"
          type="button"
          role="tab"
          :aria-selected="mode === tab"
          :aria-controls="`${id}-panel`"
          :tabindex="mode === tab ? 0 : -1"
          @click="switchMode(tab)"
          @keydown.left.right.prevent="switchMode(mode === 'groups' ? 'projects' : 'groups', false)"
        >{{ tab === 'groups' ? '分组' : '项目' }}</button>
      </div>

      <div :id="`${id}-panel`" role="tabpanel" :aria-labelledby="`${id}-${mode}`">
        <input
          ref="search"
          v-model="term"
          type="search"
          class="input nav-search"
          :aria-label="inputLabel"
          :placeholder="mode === 'groups' ? '搜索分组' : '搜索项目'"
          :aria-controls="`${id}-results`"
          @keydown="onSearchKey"
        />
        <div
          :id="`${id}-results`"
          ref="list"
          class="nav-results"
          role="listbox"
          :aria-label="mode === 'groups' ? '分组结果' : '项目结果'"
        >
          <button
            v-for="(item, index) in visibleResults"
            :key="`${mode}-${item.id}`"
            type="button"
            role="option"
            class="nav-option"
            :aria-selected="(mode === 'groups' && item.id === groupId) || (mode === 'projects' && activeProjectId != null && item.id === activeProjectId)"
            :tabindex="index === 0 ? 0 : -1"
            @click="select(item)"
            @keydown="onOptionKey($event, index)"
          >
            <span class="option-name">{{ item.name }}</span>
            <span v-if="item.eventGroup && mode === 'groups'" class="tag tag-event-group">内置事件组</span>
            <span class="option-detail">{{ item.detail }}</span>
          </button>
        </div>
        <CompactPagination
          v-if="results.length > 0"
          v-model:page="navPagination.page.value"
          :page-size="navPagination.pageSize.value"
          :total="navPagination.total.value"
          :unit="mode === 'groups' ? '个分组' : '个项目'"
          compact
          class="nav-pagination"
        />
        <div v-if="!results.length" class="nav-empty" role="status">
          <span>{{ mode === 'groups' ? '没有匹配的分组' : '没有匹配的项目' }}</span>
          <button v-if="canSearchProjects" type="button" class="btn btn-sm" @click="switchMode('projects')">
            在项目中搜索
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.navigator { position: relative; }
.nav-trigger {
  max-width: 100%;
  gap: 10px;
}
.current-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 600;
}
.nav-trigger svg, .trigger-hint { flex-shrink: 0; }
.nav-trigger svg {
  width: 0.85em;
  height: 0.85em;
}
.trigger-hint {
  padding-left: 10px;
  border-left: 1px solid var(--border);
  color: var(--text-2);
  font-weight: 400;
}
.nav-popover {
  position: absolute;
  z-index: 20;
  top: calc(100% + 6px);
  left: 0;
  width: min(clamp(430px, 28em, 560px), 100%);
  max-height: calc(100dvh - 24px);
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  box-shadow: var(--shadow-2);
}
.nav-tabs {
  display: inline-flex;
  gap: 4px;
  margin-bottom: 10px;
}
.nav-tabs button, .nav-option {
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-1);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.nav-tabs button {
  min-height: var(--ctl-sm);
  padding: 0.25em 0.9em;
}
.nav-tabs [aria-selected="true"], .nav-option[aria-selected="true"] {
  color: var(--primary);
  background: var(--primary-bg);
}
.nav-search { width: 100%; }
.nav-results {
  max-height: min(clamp(320px, 24em, 480px), 44vh);
  overflow-y: auto;
  overscroll-behavior: contain;
  margin-top: 6px;
}
.nav-option {
  display: flex;
  align-items: baseline;
  gap: 8px;
  width: 100%;
  min-height: var(--ctl-md);
  padding: 0.45em 0.6em;
  line-height: 1.4;
}
.nav-option:hover, .nav-tabs button:hover { background: var(--bg-hover); }
.nav-option:focus-visible, .nav-tabs button:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: -2px;
}
.option-name, .option-detail { overflow-wrap: anywhere; }
.option-detail {
  max-width: 43%;
  margin-left: auto;
  text-align: right;
  color: var(--text-2);
}
.nav-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 18px 6px 10px;
  color: var(--text-2);
}
.nav-pagination {
  margin-top: 6px;
  padding-top: 6px;
  border-top: 1px solid var(--border-2);
}
</style>
