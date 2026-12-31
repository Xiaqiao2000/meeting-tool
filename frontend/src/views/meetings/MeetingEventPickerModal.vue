<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import AppModal from '@/components/AppModal.vue'
import { api } from '@/api/client'
import type { EventRemediationListItem } from '@/api/types'

const props = withDefaults(
  defineProps<{
    open: boolean
    projectId: number | null
    projectName?: string
    selectedEventIds?: number[]
    selectionInvalid?: boolean
    saving?: boolean
    confirmLabel?: string
  }>(),
  {
    projectName: '',
    selectedEventIds: () => [],
    selectionInvalid: false,
    saving: false,
    confirmLabel: '确认选择'
  }
)

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'confirm', payload: { projectId: number; eventIds: number[]; explicitAuto: boolean }): void
  (e: 'invalidated', payload: { projectId: number; droppedIds: number[]; allInvalid: boolean }): void
}>()

const loading = ref(false)
const error = ref('')
const items = ref<EventRemediationListItem[]>([])
const draft = ref<number[]>([])
const droppedIds = ref<number[]>([])
const allOriginallyInvalid = ref(false)
let reqSeq = 0
let unmounted = false

function normalizeIds(raw: number[] | undefined): number[] {
  if (!Array.isArray(raw)) return []
  return Array.from(new Set(raw.filter((id) => Number.isInteger(id) && id > 0)))
}

const modalTitle = computed(() =>
  props.projectName ? `指定本场拉取的事件 · ${props.projectName}` : '指定本场拉取的事件'
)

const hadPriorSelection = computed(
  () => normalizeIds(props.selectedEventIds).length > 0 || Boolean(props.selectionInvalid)
)

const isActionBlocked = computed(
  () => !props.projectId || props.saving || loading.value || Boolean(error.value)
)

const isConfirmDisabled = computed(() => {
  if (isActionBlocked.value) return true
  // 原指定事件全部失效时，绝不悄悄按空勾选切回自动全量；必须勾选存活事件或点击明确的「恢复按周期自动拉取」
  if (allOriginallyInvalid.value && draft.value.length === 0) return true
  return false
})

const canRestoreAuto = computed(() => {
  if (isActionBlocked.value) return false
  return allOriginallyInvalid.value || draft.value.length > 0 || hadPriorSelection.value
})

const footerStatusText = computed(() => {
  if (loading.value) return '正在核对项目事件…'
  if (error.value) return '加载失败，请重试后再保存'
  if (draft.value.length > 0) return `已选 ${draft.value.length} 起指定事件`
  if (allOriginallyInvalid.value) return '原指定事件已全部失效，请重选或明确恢复按周期自动拉取'
  return '未指定（按周期自动拉取全部）'
})

async function loadEvents(projectId: number) {
  const seq = ++reqSeq
  const initialIds = normalizeIds(props.selectedEventIds)
  loading.value = true
  error.value = ''
  items.value = []
  droppedIds.value = []
  allOriginallyInvalid.value = Boolean(props.selectionInvalid)
  draft.value = [...initialIds]

  try {
    const list = await api.listProjectRemediations(projectId)
    if (seq !== reqSeq || unmounted || !props.open || props.projectId !== projectId) return
    const rows = Array.isArray(list) ? list : []
    items.value = rows
    const validIds = new Set(rows.map((ev) => ev.id))
    const surviving = initialIds.filter((id) => validIds.has(id))
    const dropped = initialIds.filter((id) => !validIds.has(id))
    draft.value = surviving
    droppedIds.value = dropped
    const allInvalid = Boolean(props.selectionInvalid) || (initialIds.length > 0 && surviving.length === 0)
    allOriginallyInvalid.value = allInvalid
    if (dropped.length > 0 || allInvalid) {
      emit('invalidated', { projectId, droppedIds: dropped, allInvalid })
    }
  } catch (err) {
    if (seq !== reqSeq || unmounted || !props.open || props.projectId !== projectId) return
    error.value = err instanceof Error ? err.message : '加载事件列表失败'
  } finally {
    if (seq === reqSeq && !unmounted) {
      loading.value = false
    }
  }
}

watch(
  [() => props.open, () => props.projectId],
  ([isOpen, pid]) => {
    if (isOpen && pid) {
      void loadEvents(pid)
    } else {
      ++reqSeq
      loading.value = false
      error.value = ''
      items.value = []
      draft.value = []
      droppedIds.value = []
      allOriginallyInvalid.value = false
    }
  },
  { immediate: true }
)

onBeforeUnmount(() => {
  unmounted = true
  ++reqSeq
})

function toggleDraft(eventId: number) {
  const idx = draft.value.indexOf(eventId)
  if (idx >= 0) {
    draft.value.splice(idx, 1)
  } else if (Number.isInteger(eventId) && eventId > 0) {
    draft.value.push(eventId)
  }
}

function retryLoad() {
  if (props.open && props.projectId) {
    void loadEvents(props.projectId)
  }
}

function submitSelection() {
  if (isConfirmDisabled.value || !props.projectId) return
  const validIds = new Set(items.value.map((ev) => ev.id))
  const nextIds = normalizeIds(draft.value).filter((id) => validIds.has(id))
  if (allOriginallyInvalid.value && nextIds.length === 0) return
  emit('confirm', {
    projectId: props.projectId,
    eventIds: nextIds,
    explicitAuto: nextIds.length === 0
  })
}

function restoreAutoPull() {
  if (!canRestoreAuto.value || !props.projectId) return
  emit('confirm', {
    projectId: props.projectId,
    eventIds: [],
    explicitAuto: true
  })
}
</script>

<template>
  <AppModal
    :open="open && Boolean(projectId)"
    :title="modalTitle"
    width="760px"
    @close="emit('close')"
  >
    <div class="t-xs t-2 mb-3">
      勾选本次会议要讨论的事件，可多选。需要按会议周期筛选时，请点「恢复按周期自动拉取」。
    </div>

    <div v-if="!loading && !error && allOriginallyInvalid" class="ev-picker-alert is-error mb-3" role="alert">
      <b>原指定事件已全部失效。</b>
      <span>
        事件已删除或已移出该项目。请重新选择事件，或恢复按周期自动拉取。
      </span>
    </div>
    <div
      v-else-if="!loading && !error && droppedIds.length > 0"
      class="ev-picker-alert is-warn mb-3"
      role="status"
    >
      <b>部分原指定事件已失效。</b>
      <span>已自动剔除 {{ droppedIds.length }} 起已不存在的事件，请核对剩余勾选并确认保存。</span>
    </div>

    <div v-if="loading" class="t-sm t-3" style="padding: 16px 0">正在加载项目事件列表…</div>
    <div v-else-if="error" class="ev-picker-error" role="alert">
      <span class="t-sm t-error">{{ error }}</span>
      <button type="button" class="btn btn-sm" @click="retryLoad">重试</button>
    </div>
    <div v-else-if="items.length === 0" class="t-sm t-3" style="padding: 12px 0">
      该项目暂无可选事件
    </div>
    <div v-else class="ev-picker-list">
      <label
        v-for="ev in items"
        :key="ev.id"
        class="ev-picker-item"
        :class="{ checked: draft.includes(ev.id) }"
      >
        <input
          type="checkbox"
          :checked="draft.includes(ev.id)"
          @change="toggleDraft(ev.id)"
        />
        <div class="ev-picker-body">
          <div class="flex items-center gap-2 flex-wrap">
            <span v-if="ev.level" class="tag tag-warning">{{ ev.level }}</span>
            <span v-if="ev.jira_key" class="tag tag-processing t-num">{{ ev.jira_key }}</span>
            <span v-if="ev.event_status === 'archived' || ev.archived_at" class="tag tag-default">已归档</span>
            <b class="t-sm t-1">{{ ev.title }}</b>
          </div>
          <div class="t-xs t-3 mt-1">
            负责人：{{ ev.owner_name || '待指派' }} · 整改待办 {{ ev.done }}/{{ ev.total }}
            <template v-if="ev.occurred_at"> · 发生于 {{ ev.occurred_at.slice(0, 16).replace('T', ' ') }}</template>
          </div>
        </div>
      </label>
    </div>

    <template #footer>
      <div class="flex items-center justify-between gap-2 flex-wrap" style="width: 100%">
        <span class="t-xs" :class="allOriginallyInvalid && draft.length === 0 ? 't-error' : 't-2'">
          {{ footerStatusText }}
        </span>
        <div class="flex items-center gap-2 flex-wrap">
          <button
            v-if="canRestoreAuto"
            type="button"
            class="btn btn-sm"
            :disabled="isActionBlocked"
            @click="restoreAutoPull"
          >
            恢复按周期自动拉取
          </button>
          <button type="button" class="btn btn-sm" @click="emit('close')">取消</button>
          <button
            type="button"
            class="btn btn-sm btn-primary"
            :disabled="isConfirmDisabled"
            @click="submitSelection"
          >
            {{ confirmLabel }}
          </button>
        </div>
      </div>
    </template>
  </AppModal>
</template>

<style scoped>
.ev-picker-alert {
  padding: 8px 12px;
  border-radius: var(--radius);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.ev-picker-alert.is-error {
  border: 1px solid var(--error-border, var(--error));
  background: var(--error-bg, rgba(220, 38, 38, 0.08));
  color: var(--error);
}

.ev-picker-alert.is-warn {
  border: 1px solid var(--warning-border, var(--warning));
  background: var(--warning-bg, rgba(217, 119, 6, 0.08));
  color: var(--warning-text, var(--text-1));
}

.ev-picker-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 0;
}

.ev-picker-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 52vh;
  overflow-y: auto;
}

.ev-picker-item {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.ev-picker-item:hover,
.ev-picker-item.checked {
  border-color: var(--primary);
  background: var(--primary-bg);
}

.ev-picker-body {
  flex: 1;
  min-width: 0;
}
</style>
