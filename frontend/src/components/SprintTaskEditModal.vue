<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import AppModal from '@/components/AppModal.vue'
import { api, ApiError } from '@/api/client'
import type { SprintProject, SprintTaskItem, Todo, TodoPriority, TodoStatus } from '@/api/types'
import { useAppStore } from '@/stores/app'
import { confirmLinkedCompletion } from '@/stores/jiraCompletion'
import { addDaysIso } from '@/utils/workItemStatus'
import { itemKindLabel, riskMeta } from '@/utils/sprintGantt'

const props = defineProps<{
  open: boolean
  item: SprintTaskItem | null
  project?: Pick<SprintProject, 'id' | 'reporter' | 'followers'> | null
  today: string
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'saved'): void
  (e: 'conflict'): void
}>()

const store = useAppStore()
const saving = ref(false)
const conflicted = ref(false)
const errorMsg = ref('')

const form = reactive({
  status: 'open' as TodoStatus,
  done: false,
  start_date: '',
  end_date: '',
  priority: 'medium' as TodoPriority,
  block_reason: ''
})

const isTodo = computed(() => props.item?.item_kind === 'todo')
const canFullEdit = computed(() => Boolean(props.item?.can_edit))
const canToggleOnly = computed(() => Boolean(props.item && !props.item.can_edit && props.item.can_toggle))
const isReadOnly = computed(() => Boolean(props.item && !props.item.can_edit && !props.item.can_toggle))
const wasDoneTodo = computed(() => Boolean(isTodo.value && props.item?.status === 'done'))

const modalTitle = computed(() => {
  if (!props.item) return '任务详情'
  if (isReadOnly.value) return '查看冲刺任务'
  if (canToggleOnly.value) return '更新整改完成状态'
  return isTodo.value ? '快速更新待办排期与风险' : '快速更新整改待办排期与风险'
})

watch(
  () => [props.open, props.item] as const,
  ([open, item]) => {
    if (!open || !item) return
    errorMsg.value = ''
    conflicted.value = false
    form.status = item.status
    form.done = item.done
    form.start_date = item.start_date || ''
    form.end_date = item.end_date || ''
    form.priority = item.priority
    form.block_reason = item.block_reason || ''
  },
  { immediate: true }
)

function shiftEndDate(days: number) {
  const base = form.end_date || props.today
  const next = days === 0 ? props.today : addDaysIso(base, days)
  form.end_date = next
  if (isTodo.value && form.start_date && form.start_date > next) {
    form.start_date = next
  }
}

function clearBlock() {
  form.block_reason = ''
}

function selectTodoStatus(next: TodoStatus) {
  if (wasDoneTodo.value && next === 'doing') {
    form.status = 'open'
    return
  }
  form.status = next
}

async function handleSave() {
  const item = props.item
  if (!props.open || !item || saving.value || conflicted.value || isReadOnly.value) return
  errorMsg.value = ''

  if (canFullEdit.value && isTodo.value && form.start_date && form.end_date && form.start_date > form.end_date) {
    errorMsg.value = '开始日期不能晚于截止日期'
    return
  }

  if (isTodo.value && form.status === 'done' && item.status !== 'done' && item.jira_key && !item.jira_gateway) {
    const todoLike = {
      id: item.raw_id,
      project_id: item.project_id,
      milestone_id: item.milestone_id ?? 0,
      title: item.title,
      assignee: item.assignee,
      status: item.status,
      jira_key: item.jira_key,
      jira_gateway: item.jira_gateway,
      jira_assignee_account: item.jira_assignee_account
    } as Todo
    const ok = await confirmLinkedCompletion(todoLike, 'done', props.project)
    if (!ok) return
  }

  saving.value = true
  try {
    if (isTodo.value) {
      await api.updateTodo(item.raw_id, {
        version: item.version,
        status: form.status,
        start_date: form.start_date || null,
        end_date: form.end_date || null,
        priority: form.priority,
        block_reason: form.block_reason.trim()
      })
      store.emitLiveSync('todo', { projectId: item.project_id })
    } else if (item.event_id) {
      if (canToggleOnly.value) {
        await api.updateEventRemediationTask(item.project_id, item.event_id, item.raw_id, {
          version: item.version,
          done: form.done
        })
      } else {
        await api.updateEventRemediationTask(item.project_id, item.event_id, item.raw_id, {
          version: item.version,
          done: form.done,
          due_date: form.end_date || null,
          priority: form.priority,
          block_reason: form.block_reason.trim()
        })
      }
      store.emitLiveSync('event', { projectId: item.project_id })
    }
    store.toast('已更新任务状态', 'success')
    emit('saved')
    emit('close')
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      conflicted.value = true
      errorMsg.value = (err.message || '任务已变化') + '。本次修改未保存，请保留所需内容，关闭后重新打开核对。'
      emit('conflict')
    } else {
      errorMsg.value = err instanceof Error && err.message ? err.message : '保存失败，请重试'
    }
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <AppModal :open="open" :title="modalTitle" width="540px" :dismissible="!saving" @close="emit('close')">
    <div v-if="item" class="stem-body">
      <div class="stem-summary">
        <div class="stem-badges">
          <span
            class="stem-risk-pill"
            :style="{
              color: riskMeta(item.risk_level).color,
              backgroundColor: riskMeta(item.risk_level).bg,
              borderColor: riskMeta(item.risk_level).border
            }"
          >
            {{ riskMeta(item.risk_level).shortLabel }}
          </span>
          <span class="tag" :class="item.plan === 'short' ? 'tag-warning' : item.plan === 'long' ? 'tag-processing' : ''">
            {{ itemKindLabel(item) }}
          </span>
          <span v-if="item.jira_key" class="tag tag-processing t-num">{{ item.jira_key }}</span>
          <span v-if="item.assignee_overloaded && !item.done" class="stem-overload-pill">
            ⚡ {{ item.assignee_name }}近3天并行 {{ item.assignee_load_count }} 项
          </span>
        </div>
        <div class="stem-title">{{ item.title }}</div>
        <div class="stem-meta">
          <span>项目：<b>{{ item.project_name }}</b></span>
          <span>·</span>
          <span>{{ item.event_id ? '关联事件' : '里程碑' }}：<b>{{ item.group_title }}</b></span>
          <span>·</span>
          <span>负责人：<b>{{ item.assignee_name || item.assignee }}</b></span>
        </div>
        <div v-if="item.risk_reasons.length > 0" class="stem-reasons">
          <span v-for="(r, idx) in item.risk_reasons" :key="idx" class="stem-reason-chip">{{ r }}</span>
        </div>
      </div>

      <div v-if="errorMsg" class="stem-alert stem-alert-error" role="alert">
        {{ errorMsg }}
      </div>
      <div v-if="canToggleOnly" class="stem-alert stem-alert-info">
        您当前为该整改待办跟进人，可切换完成状态；改期或修改阻塞说明需由事件负责人或项目 SRE 操作。
      </div>
      <div v-else-if="isReadOnly" class="stem-alert stem-alert-info">
        您当前仅具备查看权限，如需调整排期或解除阻塞请联系负责人或项目 SRE。
      </div>

      <!-- Status / Done -->
      <div class="stem-field">
        <label class="stem-label">当前状态</label>
        <div v-if="isTodo" class="stem-status-group">
          <button
            type="button"
            class="btn btn-sm"
            :class="{ 'btn-primary': form.status === 'open' }"
            :disabled="isReadOnly"
            @click="selectTodoStatus('open')"
          >
            未开始
          </button>
          <button
            type="button"
            class="btn btn-sm"
            :class="{ 'btn-primary': form.status === 'doing' }"
            :disabled="isReadOnly || wasDoneTodo"
            :title="wasDoneTodo ? '已完成待办取消完成后须先回到未开始' : ''"
            @click="selectTodoStatus('doing')"
          >
            进行中
          </button>
          <button
            type="button"
            class="btn btn-sm"
            :class="{ 'btn-primary': form.status === 'done' }"
            :disabled="isReadOnly"
            @click="selectTodoStatus('done')"
          >
            已完成
          </button>
        </div>
        <div v-else class="stem-status-group">
          <button
            type="button"
            class="btn btn-sm"
            :class="{ 'btn-primary': !form.done }"
            :disabled="isReadOnly"
            @click="form.done = false"
          >
            跟进中
          </button>
          <button
            type="button"
            class="btn btn-sm"
            :class="{ 'btn-primary': form.done }"
            :disabled="isReadOnly"
            @click="form.done = true"
          >
            已完成
          </button>
        </div>
      </div>

      <!-- Full edit fields -->
      <template v-if="canFullEdit">
        <div class="stem-dates-grid" :class="{ 'single-col': !isTodo }">
          <div v-if="isTodo" class="stem-field">
            <label class="stem-label" for="stem-start-date">计划开始日</label>
            <input
              id="stem-start-date"
              v-model="form.start_date"
              type="date"
              class="input"
            />
          </div>
          <div class="stem-field">
            <label class="stem-label" for="stem-end-date">
              {{ isTodo ? '计划截止日' : '整改截止日' }}
            </label>
            <input
              id="stem-end-date"
              v-model="form.end_date"
              type="date"
              class="input"
            />
          </div>
        </div>

        <div class="stem-quick-shifts">
          <span class="t-xs t-3">快捷改期：</span>
          <button type="button" class="btn btn-sm" @click="shiftEndDate(0)">设为今天</button>
          <button type="button" class="btn btn-sm" @click="shiftEndDate(1)">延后 +1 天</button>
          <button type="button" class="btn btn-sm" @click="shiftEndDate(3)">延后 +3 天</button>
          <button type="button" class="btn btn-sm" @click="shiftEndDate(7)">延后 +7 天</button>
        </div>

        <div class="stem-field">
          <label class="stem-label" for="stem-priority">优先级</label>
          <select id="stem-priority" v-model="form.priority" class="input">
            <option value="urgent">紧急</option>
            <option value="high">高</option>
            <option value="medium">中</option>
            <option value="low">低</option>
          </select>
        </div>

        <div class="stem-field">
          <div class="stem-label-row">
            <label class="stem-label" for="stem-block">阻塞原因（填写即标橙预警，清空即解除阻塞）</label>
            <button
              v-if="form.block_reason.trim()"
              type="button"
              class="btn btn-text btn-sm"
              @click="clearBlock"
            >
              清空解除阻塞
            </button>
          </div>
          <textarea
            id="stem-block"
            v-model="form.block_reason"
            class="input stem-textarea"
            rows="2"
            maxlength="200"
            placeholder="例如：等待网络防火墙策略审批、等待上游环境窗口..."
          />
        </div>
      </template>

      <div v-else class="stem-readonly-dates">
        <div>
          <span class="t-xs t-3">排期：</span>
          <span class="t-num">
            {{ item.start_date ? `${item.start_date} ~ ` : '' }}{{ item.end_date || '未设截止日' }}
          </span>
        </div>
        <div v-if="item.block_reason">
          <span class="t-xs t-3">阻塞说明：</span>
          <span>{{ item.block_reason }}</span>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="stem-footer">
        <button type="button" class="btn" :disabled="saving" @click="emit('close')">
          {{ isReadOnly ? '关闭' : '取消' }}
        </button>
        <button
          v-if="!isReadOnly"
          type="button"
          class="btn btn-primary"
          :disabled="saving || conflicted"
          @click="handleSave"
        >
          {{ saving ? '保存中...' : '保存修改' }}
        </button>
      </div>
    </template>
  </AppModal>
</template>

<style scoped>
.stem-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.stem-summary {
  padding: 12px 14px;
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.stem-badges {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.stem-risk-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: var(--radius-full);
  border: 1px solid transparent;
  font-size: var(--fs-xs);
  font-weight: 600;
}

.stem-overload-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: var(--radius-full);
  background: #fff1f0;
  border: 1px solid #ffa39e;
  color: #cf1322;
  font-size: var(--fs-xs);
  font-weight: 600;
}

.stem-title {
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-1);
  line-height: 1.4;
}

.stem-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.stem-reasons {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 2px;
}

.stem-reason-chip {
  font-size: var(--fs-xs);
  padding: 2px 8px;
  border-radius: var(--radius-sm);
  background: #ffffff;
  border: 1px solid var(--border);
  color: var(--text-2);
}

.stem-alert {
  padding: 8px 12px;
  border-radius: var(--radius);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.stem-alert-error {
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
}

.stem-alert-info {
  background: var(--info-bg);
  border: 1px solid var(--primary-border);
  color: var(--info-text);
}

.stem-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.stem-label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.stem-label {
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--text-2);
}

.stem-status-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.stem-dates-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.stem-dates-grid.single-col {
  grid-template-columns: 1fr;
}

.stem-quick-shifts {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.stem-textarea {
  resize: vertical;
  min-height: 60px;
}

.stem-readonly-dates {
  padding: 10px 12px;
  border-radius: var(--radius);
  border: 1px dashed var(--border);
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: var(--fs-sm);
  color: var(--text-2);
}

.stem-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
