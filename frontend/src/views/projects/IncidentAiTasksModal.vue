<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import AppModal from '@/components/AppModal.vue'
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { api, ApiError } from '@/api/client'
import type {
  EventRemediationDetail,
  EventRemediationPlanType,
  IncidentAiTaskDraft,
  IncidentPlanItem,
  TodoPriority
} from '@/api/types'
import { useAppStore } from '@/stores/app'
import { todayStr } from '@/utils/format'

interface EditableTaskRow extends IncidentAiTaskDraft {
  _key: number
  selected: boolean
}

const props = defineProps<{
  open: boolean
  projectId: number
  eventId: number
  shortPlan: string
  longPlan: string
  shortPlanItems?: IncidentPlanItem[]
  longPlanItems?: IncidentPlanItem[]
  defaultAssignee: string
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'created', detail: EventRemediationDetail): void
}>()

const store = useAppStore()
const loading = ref(false)
const submitting = ref(false)
const errorMsg = ref('')
const noticeMsg = ref('')
const modelLabel = ref('')
const rows = ref<EditableTaskRow[]>([])
let keySeq = 1

const peopleOptions = computed(() =>
  store.selectableActivePeople.value.map((p) => ({ id: p.id, name: p.name }))
)

const selectedRows = computed(() => rows.value.filter((r) => r.selected && r.title.trim()))
const allSelected = computed(
  () => rows.value.length > 0 && rows.value.every((r) => r.selected)
)

function toggleAll(checked: boolean) {
  rows.value.forEach((r) => {
    r.selected = checked
  })
}

function addBlankRow(plan: EventRemediationPlanType = 'short') {
  const fallbackPerson =
    peopleOptions.value.find((p) => p.id === props.defaultAssignee)?.id ||
    peopleOptions.value[0]?.id ||
    ''
  rows.value.push({
    _key: keySeq++,
    selected: true,
    plan,
    title: '',
    assignee: fallbackPerson,
    priority: plan === 'short' ? 'high' : 'medium',
    start_date: todayStr(),
    due_date: null,
    create_jira: true,
    rationale: '手工补充'
  })
}

function removeRow(key: number) {
  rows.value = rows.value.filter((r) => r._key !== key)
}

async function extractTasks() {
  loading.value = true
  errorMsg.value = ''
  noticeMsg.value = ''
  try {
    const res = await api.aiExtractIncidentTasks(props.projectId, props.eventId, {
      short_plan: props.shortPlan,
      long_plan: props.longPlan,
      ...(props.shortPlanItems ? { short_plan_items: props.shortPlanItems } : {}),
      ...(props.longPlanItems ? { long_plan_items: props.longPlanItems } : {})
    })
    const validIds = new Set(peopleOptions.value.map((p) => p.id))
    const fallbackPerson =
      (props.defaultAssignee && validIds.has(props.defaultAssignee) ? props.defaultAssignee : '') ||
      peopleOptions.value[0]?.id ||
      ''
    rows.value = (res.tasks || []).map((t) => ({
      ...t,
      start_date: t.start_date || todayStr(),
      assignee: t.assignee && validIds.has(t.assignee) ? t.assignee : fallbackPerson,
      _key: keySeq++,
      selected: true
    }))
    modelLabel.value = res.model_label || ''
    noticeMsg.value = res.notice || ''
  } catch (err) {
    errorMsg.value = err instanceof ApiError && err.message ? err.message : 'AI 拆解整改待办失败，请重试'
    rows.value = []
  } finally {
    loading.value = false
  }
}

async function submitBatch() {
  if (submitting.value) return
  const targets = selectedRows.value
  if (targets.length === 0) {
    errorMsg.value = '请至少勾选并填写 1 条待办'
    return
  }
  for (const r of targets) {
    if (!r.assignee.trim()) {
      errorMsg.value = `请为「${r.title.slice(0, 24)}」选择跟进人`
      return
    }
    if (r.start_date && r.due_date && r.start_date > r.due_date) {
      errorMsg.value = `「${r.title.slice(0, 24)}」的结束时间不能早于开始时间`
      return
    }
  }
  submitting.value = true
  errorMsg.value = ''
  try {
    const payload = targets.map((r) => ({
      plan: r.plan,
      title: r.title.trim(),
      assignee: r.assignee.trim(),
      priority: r.priority as TodoPriority,
      start_date: r.start_date || null,
      due_date: r.due_date || null,
      create_jira: Boolean(r.create_jira)
    }))
    const res = await api.batchCreateIncidentTasks(props.projectId, props.eventId, payload)
    const parts = [`已批量创建 ${res.created} 条整改待办`]
    if (res.jira_queued > 0) parts.push(`已提交 ${res.jira_queued} 条 Jira 建单`)
    if (res.jira_skipped.length > 0) {
      parts.push(`另有 ${res.jira_skipped.length} 条需在待办行点击「转 Jira」补填网关选项`)
    }
    store.toast(parts.join('，'), 'success', 4800)
    emit('created', res.detail)
    emit('close')
  } catch (err) {
    errorMsg.value = err instanceof ApiError && err.message ? err.message : '批量创建待办失败'
  } finally {
    submitting.value = false
  }
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      void extractTasks()
    }
  }
)
</script>

<template>
  <AppModal
    :open="open"
    title="改进计划一键生成待办与 Jira"
    width="920px"
    :dismissible="!submitting"
    @close="emit('close')"
  >
    <div class="ai-tasks-wrap">
      <div class="ai-tasks-bar">
        <div class="ai-tasks-bar-left">
          <span v-if="modelLabel" class="tag tag-processing">{{ modelLabel }}</span>
          <span v-if="rows.length" class="t-xs t-2">
            共映射 <b>{{ rows.length }}</b> 条，已勾选 <b>{{ selectedRows.length }}</b> 条
          </span>
        </div>
        <div class="ai-tasks-bar-right">
          <button type="button" class="btn btn-sm" :disabled="loading || submitting" @click="addBlankRow('short')">
            + 短期事项
          </button>
          <button type="button" class="btn btn-sm" :disabled="loading || submitting" @click="addBlankRow('long')">
            + 长期事项
          </button>
          <button type="button" class="btn btn-sm" :disabled="loading || submitting" @click="extractTasks">
            {{ loading ? '拆解中…' : '重新同步/拆解' }}
          </button>
        </div>
      </div>

      <div v-if="noticeMsg" class="ai-tasks-notice">{{ noticeMsg }}</div>
      <div v-if="errorMsg" class="ai-tasks-error" role="alert">{{ errorMsg }}</div>

      <div v-if="loading" class="ai-tasks-skeleton">
        <div class="skeleton" style="width: 72%; height: 22px; margin-bottom: 10px" />
        <div class="skeleton" style="width: 92%; height: 22px; margin-bottom: 10px" />
        <div class="skeleton" style="width: 84%; height: 22px" />
      </div>

      <div v-else-if="rows.length === 0" class="empty" style="padding: 28px">
        <p class="t-2">未能从「四、改进计划」中提取到待办，可点击上方按钮手工新增或先在报告中完善方案条目。</p>
      </div>

      <div v-else class="ai-tasks-list">
        <div class="ai-tasks-head">
          <label class="ai-check-all">
            <input
              type="checkbox"
              :checked="allSelected"
              @change="toggleAll(($event.target as HTMLInputElement).checked)"
            />
            <span>全选</span>
          </label>
          <span>方案类型与整改事项（事）</span>
          <span>跟进人 · 开始时间 · 结束时间 · 优先级 · 转 Jira</span>
        </div>

        <div
          v-for="row in rows"
          :key="row._key"
          class="ai-task-card"
          :class="{ unchecked: !row.selected }"
        >
          <div class="ai-task-row-top">
            <input v-model="row.selected" type="checkbox" class="ai-row-check" />
            <select v-model="row.plan" class="select select-compact ai-plan-sel" aria-label="方案类型">
              <option value="short">短期解决方案</option>
              <option value="long">长期解决方案</option>
            </select>
            <input
              v-model="row.title"
              type="text"
              maxlength="200"
              class="input input-sm ai-title-input"
              placeholder="输入整改事项"
            />
            <button
              type="button"
              class="btn btn-sm btn-ghost ai-del-btn"
              title="移除该项"
              @click="removeRow(row._key)"
            >
              ×
            </button>
          </div>
          <div class="ai-task-row-meta">
            <label class="ai-field-inline">
              <span class="t-xs t-3">跟进人</span>
              <select v-model="row.assignee" class="select select-compact" aria-label="跟进人">
                <option value="" disabled>选择跟进人</option>
                <option v-for="p in peopleOptions" :key="p.id" :value="p.id">{{ p.name }}</option>
              </select>
            </label>
            <label class="ai-field-inline">
              <span class="t-xs t-3">开始</span>
              <ConfirmedDateTime
                :model-value="row.start_date || ''"
                type="date"
                class="input input-sm t-num"
                @update:model-value="row.start_date = $event || null"
              />
            </label>
            <label class="ai-field-inline">
              <span class="t-xs t-3">结束</span>
              <ConfirmedDateTime
                :model-value="row.due_date || ''"
                type="date"
                class="input input-sm t-num"
                @update:model-value="row.due_date = $event || null"
              />
            </label>
            <select v-model="row.priority" class="select select-compact" aria-label="优先级">
              <option value="urgent">紧急</option>
              <option value="high">高</option>
              <option value="medium">中</option>
              <option value="low">低</option>
            </select>
            <label class="ai-jira-toggle" title="创建待办后自动发起 Jira 建单">
              <input v-model="row.create_jira" type="checkbox" />
              <span>同时转 Jira</span>
            </label>
          </div>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="flex items-center justify-between w-full gap-2">
        <span class="t-xs t-3">创建的待办将携带跟进人、开始时间与结束时间，并归入本事件整改待办跟进。</span>
        <div class="flex gap-2">
          <button type="button" class="btn" :disabled="submitting" @click="emit('close')">取消</button>
          <button
            type="button"
            class="btn btn-primary"
            :disabled="loading || submitting || selectedRows.length === 0"
            @click="submitBatch"
          >
            {{ submitting ? '正在创建…' : `一键创建所选待办 (${selectedRows.length})` }}
          </button>
        </div>
      </div>
    </template>
  </AppModal>
</template>

<style scoped>
.ai-tasks-wrap {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.ai-tasks-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.ai-tasks-bar-left,
.ai-tasks-bar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ai-tasks-notice {
  padding: 8px 12px;
  border-radius: var(--radius);
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--primary-active);
  font-size: var(--fs-xs);
}
.ai-tasks-error {
  padding: 8px 12px;
  border-radius: var(--radius);
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
  font-size: var(--fs-xs);
}
.ai-tasks-skeleton {
  padding: 16px 4px;
}
.ai-tasks-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 10px;
  font-size: var(--fs-xs);
  color: var(--text-3);
  border-bottom: 1px solid var(--border-2);
}
.ai-check-all {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  color: var(--text-1);
  font-weight: 500;
}
.ai-tasks-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 54vh;
  overflow-y: auto;
  padding-right: 2px;
}
.ai-task-card {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 10px 12px;
  background: var(--bg-card);
  display: flex;
  flex-direction: column;
  gap: 8px;
  transition: opacity 0.15s ease, border-color 0.15s ease;
}
.ai-task-card.unchecked {
  opacity: 0.55;
  background: var(--bg-page);
}
.ai-task-row-top {
  display: flex;
  align-items: center;
  gap: 8px;
}
.ai-row-check {
  width: 15px;
  height: 15px;
  flex-shrink: 0;
}
.ai-plan-sel {
  width: 122px;
  flex-shrink: 0;
}
.ai-title-input {
  flex: 1;
  min-width: 180px;
}
.ai-del-btn {
  padding: 0 8px;
  color: var(--text-3);
}
.ai-del-btn:hover {
  color: var(--error-text);
}
.ai-task-row-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding-left: 23px;
}
.ai-field-inline {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.ai-task-row-meta .select,
.ai-task-row-meta .input {
  width: auto;
  min-width: 106px;
}
.ai-jira-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: var(--fs-xs);
  color: var(--text-2);
  cursor: pointer;
  white-space: nowrap;
  margin-left: auto;
}
</style>
