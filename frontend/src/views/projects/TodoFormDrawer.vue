<script setup lang="ts">
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { confirmLinkedCompletion } from '@/stores/jiraCompletion'
import { computed, reactive, ref, watch } from 'vue'
import AppDrawer from '@/components/AppDrawer.vue'
import { api } from '@/api/client'
import type { Meeting, Milestone, Project, Todo, TodoPriority, TodoStatus } from '@/api/types'
import { useAppStore } from '@/stores/app'
import { todayStr } from '@/utils/format'

const props = withDefaults(
  defineProps<{
    open: boolean
    todo?: Todo | null
    project: Project | null
    milestones: Milestone[]
    defaultMilestoneId?: number | null
    liveMeeting?: Meeting | null
  }>(),
  {
    todo: null,
    defaultMilestoneId: null,
    liveMeeting: null
  }
)

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'saved', todo: Todo): void
  (e: 'saved-and-jira', todo: Todo): void
}>()

const store = useAppStore()
const savingMode = ref<'save' | 'jira' | null>(null)
const saving = computed(() => savingMode.value !== null)

const form = reactive({
  title: '',
  milestone_id: 0 as number,
  assignee: '',
  priority: 'medium' as TodoPriority,
  status: 'open' as TodoStatus,
  start_date: '',
  end_date: '',
  description: '',
  block_reason: ''
})

const errors = reactive({
  title: '',
  milestone_id: '',
  assignee: '',
  date: '',
  description: '',
  block_reason: ''
})

const isEdit = computed(() => Boolean(props.todo?.id))

// Strictly restrict assignee options to selectable active non-pending project.followers (plus historical assignee on edit)!
const followerOptions = computed(() => {
  const followers = props.project?.followers || []
  const selectableIds = store.filterSelectableMemberIds(followers)
  const options = selectableIds
    .filter((uid) => {
      const p = store.personOf(uid)
      return Boolean(p && p.active && p.role !== 'pending')
    })
    .map((uid) => {
      const p = store.personOf(uid)
      return {
        id: uid,
        name: p?.name || uid,
        active: true,
        notFollower: false,
        hiddenAdmin: false,
        disabled: false
      }
    })
  const currentAssignee = props.todo?.assignee
  if (currentAssignee && !options.some((item) => item.id === currentAssignee)) {
    const p = store.personOf(currentAssignee)
    if (!p || p.role !== 'pending') {
      options.unshift({
        id: currentAssignee,
        name: p?.name || currentAssignee,
        active: p ? p.active : true,
        notFollower: !followers.includes(currentAssignee),
        hiddenAdmin: store.isPickerHiddenPerson(currentAssignee),
        disabled: true
      })
    }
  }
  return options
})

const canSubmitTodo = computed(() => {
  if (!props.project) return false
  if (props.todo) {
    return store.canEditTodoInProject(props.todo, props.project, props.liveMeeting)
  }
  return store.canCreateTodoInProject(props.project, props.liveMeeting)
})

const isCreateAssigneeLocked = computed(
  () => !isEdit.value && !store.canAssignOthersOnTodoCreate(props.project, props.liveMeeting)
)

const effectiveAssignee = computed(() =>
  isCreateAssigneeLocked.value ? store.state.user?.id || form.assignee : form.assignee
)

const canSaveAndJira = computed(() => {
  if (!props.project || !canSubmitTodo.value) return false
  if (props.liveMeeting?.status === 'ended') return false
  const assignee = effectiveAssignee.value
  if (!assignee) return false
  return store.canCreateTodoJira({ ...props.todo, assignee }, props.project, props.liveMeeting)
})

const hasLinkedJira = computed(() => Boolean(isEdit.value && props.todo?.jira_key))

const canMarkDoneInForm = computed(() => {
  if (!props.todo) return false
  return (
    store.canCompleteTodoInProject(props.todo, props.project, props.liveMeeting) &&
    form.assignee === props.todo.assignee
  )
})

const statusSelectOptions = computed(() => {
  if (!props.todo) {
    return [
      { value: 'open' as TodoStatus, label: '未开始', disabled: false },
      { value: 'doing' as TodoStatus, label: '进行中', disabled: false }
    ]
  }
  if (props.todo.status === 'done') {
    const canReopen = canMarkDoneInForm.value
    return [
      { value: 'done' as TodoStatus, label: '已完成', disabled: false },
      {
        value: 'open' as TodoStatus,
        label: canReopen
          ? '未开始（取消完成）'
          : '未开始（无权或已改派）',
        disabled: !canReopen
      }
    ]
  }
  return [
    { value: 'open' as TodoStatus, label: '未开始', disabled: false },
    { value: 'doing' as TodoStatus, label: '进行中', disabled: false },
    {
      value: 'done' as TodoStatus,
      label: canMarkDoneInForm.value
        ? '已完成'
        : '已完成（无权或已改派）',
      disabled: !canMarkDoneInForm.value
    }
  ]
})

function resetErrors() {
  errors.title = ''
  errors.milestone_id = ''
  errors.assignee = ''
  errors.date = ''
  errors.description = ''
  errors.block_reason = ''
}

watch(
  () => props.open,
  (val) => {
    if (!val) return
    resetErrors()
    if (props.todo) {
      form.title = props.todo.title || ''
      form.milestone_id = props.todo.milestone_id
      form.assignee = props.todo.assignee || followerOptions.value[0]?.id || ''
      form.priority = props.todo.priority || 'medium'
      form.status = props.todo.status || 'open'
      form.start_date = props.todo.start_date || ''
      form.end_date = props.todo.end_date || ''
      form.description = props.todo.description || ''
      form.block_reason = props.todo.block_reason || ''
    } else {
      const defaultMs =
        props.defaultMilestoneId && props.milestones.some((m) => m.id === props.defaultMilestoneId)
          ? props.defaultMilestoneId
          : props.milestones[0]?.id || 0
      const currentUid = store.state.user?.id || ''
      const defaultAssignee = isCreateAssigneeLocked.value
        ? currentUid
        : followerOptions.value.some((f) => f.id === currentUid && f.active)
          ? currentUid
          : followerOptions.value.find((f) => f.active)?.id || followerOptions.value[0]?.id || ''

      form.title = ''
      form.milestone_id = defaultMs
      form.assignee = defaultAssignee
      form.priority = 'medium'
      form.status = 'open'
      form.start_date = todayStr()
      form.end_date = ''
      form.description = ''
      form.block_reason = ''
    }
  }
)

watch(
  () => form.assignee,
  (newAssignee) => {
    if (!props.todo) return
    if (props.todo.status !== 'done' && form.status === 'done' && newAssignee !== props.todo.assignee) {
      form.status = props.todo.status
    } else if (props.todo.status === 'done' && form.status !== 'done' && newAssignee !== props.todo.assignee) {
      form.status = 'done'
    }
  }
)

function validate(): boolean {
  resetErrors()
  let ok = true

  const title = form.title.trim()
  if (!title) {
    errors.title = '请输入待办标题'
    ok = false
  } else if (title.length > 60) {
    errors.title = '待办标题不能超过 60 个字'
    ok = false
  }

  if (!form.milestone_id || !props.milestones.some((m) => m.id === Number(form.milestone_id))) {
    errors.milestone_id = '请选择所属里程碑'
    ok = false
  }

  const allowedFollowers = props.project?.followers || []
  const assigneeVal = effectiveAssignee.value
  const isPreservedHistoricalAdmin = Boolean(
    props.todo?.assignee &&
      assigneeVal === props.todo.assignee &&
      store.isPickerHiddenPerson(assigneeVal)
  )
  if (!assigneeVal || !allowedFollowers.includes(assigneeVal)) {
    errors.assignee = '请选择本项目跟进人范围内的成员'
    ok = false
  } else if (!isPreservedHistoricalAdmin && store.isPickerHiddenPerson(assigneeVal)) {
    errors.assignee = '请选择可选的项目跟进人'
    ok = false
  } else {
    const p = store.personOf(assigneeVal)
    const allowInactiveOnDone = Boolean(
      props.todo &&
        assigneeVal === props.todo.assignee &&
        form.status === 'done' &&
        p &&
        !p.active &&
        p.role !== 'pending'
    )
    if (p && (p.role === 'pending' || (!p.active && !allowInactiveOnDone))) {
      errors.assignee =
        p.role === 'pending'
          ? '待开通账号不能作为待办跟进人'
          : '该成员已停用，请更换其他项目跟进人'
      ok = false
    }
  }

  if (form.start_date && form.end_date && form.end_date < form.start_date) {
    errors.date = '结束时间不能早于开始时间'
    ok = false
  }

  if (form.description.trim().length > 500) {
    errors.description = '描述不能超过 500 字'
    ok = false
  }

  if (form.block_reason.trim().length > 200) {
    errors.block_reason = '阻塞原因不能超过 200 字'
    ok = false
  }

  return ok
}

async function handleSave(andJira = false) {
  if (saving.value) return
  if (!canSubmitTodo.value) {
    store.toast('当前账号无权操作该待办', 'error')
    return
  }
  if (andJira && !canSaveAndJira.value) {
    store.toast('当前待办不支持保存并转 Jira', 'error')
    return
  }
  if (!validate()) return
  savingMode.value = andJira ? 'jira' : 'save'
  try {
    const meetingExtra = props.liveMeeting ? { meeting_id: props.liveMeeting.id } : {}
    const commonFields = {
      milestone_id: Number(form.milestone_id),
      title: form.title.trim(),
      priority: form.priority,
      status: form.status,
      start_date: form.start_date ? form.start_date : null,
      end_date: form.end_date ? form.end_date : null,
      description: form.description.trim(),
      block_reason: form.block_reason.trim(),
      ...meetingExtra
    }

    let saved: Todo
    if (props.todo) {
      if (!(await confirmLinkedCompletion(props.todo, form.status, props.project))) return
      saved = await api.updateTodo(props.todo.id, {
        ...commonFields,
        assignee: form.assignee,
        version: props.todo.version
      })
      store.toast(andJira ? '待办已保存，请确认转 Jira' : '待办已保存', 'success')
    } else {
      const createAssignee = effectiveAssignee.value
      saved = await api.createTodo({
        ...commonFields,
        assignee: createAssignee
      })
      store.toast(andJira ? '待办已新增，请确认转 Jira' : '待办已新增', 'success')
    }

    const pid = props.project?.id || saved.project_id
    store.emitLiveSync('todo', { projectId: pid })
    if (andJira) {
      emit('saved-and-jira', saved)
    } else {
      emit('saved', saved)
    }
    emit('close')
  } catch (err) {
    store.notifyError(err, props.todo ? '保存待办失败' : '新增待办失败')
  } finally {
    savingMode.value = null
  }
}
</script>

<template>
  <AppDrawer :open="open" :title="isEdit ? '编辑待办' : '新增待办'" width="640px" @close="emit('close')">
    <form @submit.prevent="handleSave(false)">
      <div v-if="project" class="mb-3 t-xs t-3 project-meta-line">
        所属项目：<b class="t-1">{{ project.name }}</b>
      </div>

      <div class="form-item">
        <label class="form-label">待办标题<span class="req">*</span></label>
        <input
          v-model="form.title"
          type="text"
          class="input"
          :class="{ 'input-error': errors.title }"
          maxlength="60"
          placeholder="请输入待办标题"
          @input="errors.title = ''"
        />
        <div class="flex justify-between items-center">
          <div class="form-error" :class="{ show: Boolean(errors.title) }">{{ errors.title }}</div>
          <div class="form-tip tip-count">{{ form.title.trim().length }}/60</div>
        </div>
      </div>

      <div class="form-item">
        <label class="form-label">所属里程碑<span class="req">*</span></label>
        <select
          v-model.number="form.milestone_id"
          class="select"
          :class="{ 'input-error': errors.milestone_id }"
          @change="errors.milestone_id = ''"
        >
          <option :value="0" disabled>请选择里程碑</option>
          <option v-for="m in milestones" :key="m.id" :value="m.id">
            {{ m.title }}
          </option>
        </select>
        <div class="form-error" :class="{ show: Boolean(errors.milestone_id) }">{{ errors.milestone_id }}</div>
      </div>

      <div class="form-item">
        <label class="form-label">跟进人<span class="req">*</span></label>
        <select
          v-model="form.assignee"
          class="select"
          :class="{ 'input-error': errors.assignee }"
          :disabled="isCreateAssigneeLocked"
          @change="errors.assignee = ''"
        >
          <option value="" disabled>请选择跟进人</option>
          <option
            v-for="f in followerOptions"
            :key="f.id"
            :value="f.id"
            :disabled="f.disabled || !f.active"
          >
            {{ f.name }} ({{ f.id }}){{ !f.active ? ' · 已停用' : f.notFollower ? ' · 非当前跟进人' : f.hiddenAdmin ? ' · 历史只读' : '' }}
          </option>
        </select>
        <div class="form-tip">
          <template v-if="hasLinkedJira">
            改派仅更新本地跟进人，已建 Jira 工单经办人保持原值
          </template>
          <template v-else-if="isCreateAssigneeLocked">
            新建默认指派给本人，创建后可转交给其他跟进人
          </template>
          <template v-else>
            仅可选择本项目跟进人
          </template>
        </div>
        <div class="form-error" :class="{ show: Boolean(errors.assignee) }">{{ errors.assignee }}</div>
      </div>

      <div class="form-two-col">
        <div class="form-item flex-1">
          <label class="form-label">优先级<span class="req">*</span></label>
          <select v-model="form.priority" class="select">
            <option value="urgent">紧急</option>
            <option value="high">高</option>
            <option value="medium">中</option>
            <option value="low">低</option>
          </select>
        </div>

        <div class="form-item flex-1">
          <label class="form-label">状态<span class="req">*</span></label>
          <select v-model="form.status" class="select">
            <option
              v-for="opt in statusSelectOptions"
              :key="opt.value"
              :value="opt.value"
              :disabled="opt.disabled"
            >
              {{ opt.label }}
            </option>
          </select>
        </div>
      </div>

      <div class="form-two-col">
        <div class="form-item flex-1">
          <label class="form-label">开始日期</label>
          <ConfirmedDateTime
            v-model="form.start_date"
            type="date"
            class="input"
            :class="{ 'input-error': errors.date }"
            @update:model-value="errors.date = ''"
          />
        </div>
        <div class="form-item flex-1">
          <label class="form-label">截止日期</label>
          <ConfirmedDateTime
            v-model="form.end_date"
            type="date"
            class="input"
            :class="{ 'input-error': errors.date }"
            @update:model-value="errors.date = ''"
          />
        </div>
      </div>
      <div v-if="errors.date" class="form-error show date-error">
        {{ errors.date }}
      </div>

      <div class="form-item">
        <label class="form-label">描述说明</label>
        <textarea
          v-model="form.description"
          class="textarea"
          :class="{ 'input-error': errors.description }"
          maxlength="500"
          placeholder="选填，转 Jira 时会同步为任务描述"
          @input="errors.description = ''"
        />
        <div class="flex justify-between items-center">
          <div class="form-error" :class="{ show: Boolean(errors.description) }">{{ errors.description }}</div>
          <div class="form-tip tip-count">{{ form.description.trim().length }}/500</div>
        </div>
      </div>

      <div class="form-item form-item-last">
        <label class="form-label">阻塞原因</label>
        <textarea
          v-model="form.block_reason"
          class="textarea block-textarea"
          :class="{ 'input-error': errors.block_reason }"
          maxlength="200"
          placeholder="填写即标记阻塞，清空即解除（选填）"
          @input="errors.block_reason = ''"
        />
        <div class="flex justify-between items-center">
          <div class="form-error" :class="{ show: Boolean(errors.block_reason) }">{{ errors.block_reason }}</div>
          <div class="form-tip tip-count">{{ form.block_reason.trim().length }}/200</div>
        </div>
      </div>
    </form>

    <template #footer>
      <button type="button" class="btn" :disabled="saving" @click="emit('close')">取消</button>
      <button
        v-if="canSaveAndJira"
        type="button"
        class="btn btn-jira-save"
        :disabled="saving"
        @click="handleSave(true)"
      >
        {{ savingMode === 'jira' ? '保存中…' : '保存并转 Jira' }}
      </button>
      <button type="button" class="btn btn-primary" :disabled="saving" @click="handleSave(false)">
        {{ savingMode === 'save' ? '保存中…' : '保存' }}
      </button>
    </template>
  </AppDrawer>
</template>

<style scoped>
.project-meta-line {
  overflow-wrap: anywhere;
}
.form-two-col {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-4);
}
.form-two-col > .form-item {
  flex: 1 1 200px;
  min-width: 0;
}
.block-textarea {
  min-height: clamp(64px, 4.5em, 96px);
}
.tip-count {
  margin-left: auto;
}
.form-item-last {
  margin-bottom: 0;
}
.date-error {
  margin-top: calc(-1 * var(--sp-3));
  margin-bottom: var(--sp-3);
}
.btn-jira-save:not([disabled]) {
  color: var(--primary);
  border-color: var(--primary-border);
  background: var(--bg-card);
}
.btn-jira-save:hover:not([disabled]) {
  border-color: var(--primary);
  background: var(--primary-bg);
  color: var(--primary);
}
</style>
