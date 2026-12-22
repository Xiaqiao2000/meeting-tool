<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { api, ApiError } from '@/api/client'
import type {
  EventRemediationListItem,
  EventRemediationPlanType,
  Meeting,
  MeetingConclusionTask,
  MeetingProject,
  Milestone,
  TodoPriority,
  WorkItem,
  WorkItemKind
} from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { useAppStore } from '@/stores/app'
import { priorityLabel, shortDate } from '@/utils/format'

const props = withDefaults(
  defineProps<{
    meeting: Meeting
    project: MeetingProject
    milestones?: Milestone[]
    conclusionDirty?: boolean
    compact?: boolean
    fromView?: 'reporter' | 'overview'
  }>(),
  {
    conclusionDirty: false,
    compact: false,
    fromView: 'reporter'
  }
)

const emit = defineEmits<{
  (e: 'meeting-updated', updated: Meeting): void
  (e: 'refresh-meeting'): void
}>()

const store = useAppStore()

const isEnded = computed(() => props.meeting.status === 'ended')
const isEventsProject = computed(() => props.project.group_kind === 'events')
const currentUserId = computed(() => store.state.user?.id || '')

const linkedTasks = computed<MeetingConclusionTask[]>(
  () => props.project.report?.conclusion_tasks || props.project.report?.conclusion_links || []
)

const savedConclusion = computed(() => (props.project.report?.conclusion || '').trim())
const canManageLinks = computed(
  () => !isEnded.value && store.canEditMeetingReport(props.meeting, props.project)
)
const hasSavedCleanConclusion = computed(
  () => Boolean(savedConclusion.value) && !props.conclusionDirty
)

// Standard project: create todo permission
const canCreateNormalTodo = computed(
  () =>
    !isEventsProject.value &&
    canManageLinks.value &&
    store.canCreateTodoInProject(props.project, props.meeting)
)

const canAssignOthersOnTodoCreate = computed(() =>
  store.canAssignOthersOnTodoCreate(props.project, props.meeting)
)

// Events project: daily remediation management permission ONLY (temporary live host cannot create remediation tasks)
const isProjectManager = computed(
  () =>
    store.isDedicatedAdmin.value ||
    (store.isSre.value && store.involvesProject(props.project))
)
const canOpenCreateRemediation = computed(
  () =>
    isEventsProject.value &&
    canManageLinks.value &&
    store.canManageProject(props.project)
)

const showBar = computed(() => linkedTasks.value.length > 0 || canManageLinks.value)

function workItemKindLabel(kind: WorkItemKind | string | undefined): string {
  if (kind === 'short_remediation') return '短期整改'
  if (kind === 'long_remediation') return '长期整改'
  return '普通待办'
}

function workItemKindTagClass(kind: WorkItemKind | string | undefined): string {
  if (kind === 'short_remediation') return 'tag-warning'
  if (kind === 'long_remediation') return 'tag-processing'
  return 'tag-default'
}

function taskStatusMeta(task: MeetingConclusionTask): { cls: string; label: string } {
  if (task.status === 'done' || task.done) return { cls: 'tag-success', label: '已完成' }
  if (task.status === 'deleted') return { cls: 'tag-default', label: '已删除' }
  if (task.overdue) return { cls: 'tag-error', label: '已逾期' }
  if (task.status === 'doing') return { cls: 'tag-processing', label: '进行中' }
  return { cls: 'tag-default', label: '未开始' }
}

function formatTaskExecution(task: MeetingConclusionTask): string {
  if (task.execution_summary) return task.execution_summary
  if (task.status === 'deleted') return '已删除'
  if (task.status === 'done' || task.done) return '已完成'

  let base = ''
  if (task.overdue) {
    const ov =
      typeof task.overdue_days === 'number'
        ? Math.abs(task.overdue_days)
        : typeof task.remaining_days === 'number'
          ? Math.abs(task.remaining_days)
          : null
    base = ov !== null && ov > 0 ? `逾期 ${ov} 天` : '已逾期'
  } else if (typeof task.remaining_days === 'number') {
    if (task.remaining_days === 0) base = '今日到期'
    else if (task.remaining_days > 0) base = `剩余 ${task.remaining_days} 天`
    else base = `逾期 ${Math.abs(task.remaining_days)} 天`
  } else if (typeof task.days_left === 'number') {
    if (task.days_left === 0) base = '今日到期'
    else if (task.days_left > 0) base = `剩余 ${task.days_left} 天`
    else base = `逾期 ${Math.abs(task.days_left)} 天`
  } else if (task.end_date || task.due_date) {
    base = `截止 ${shortDate(task.end_date || task.due_date)}`
  } else {
    base = task.status === 'doing' ? '进行中' : '待跟进'
  }

  if (task.block_reason) {
    return `${base} · 阻塞：${task.block_reason}`
  }
  return base
}

const expandedTaskKey = ref<string | null>(null)

function toggleExpandedTask(task: MeetingConclusionTask) {
  const key = taskUniqueKey(task.item_kind, task.todo_id ?? task.id)
  expandedTaskKey.value = expandedTaskKey.value === key ? null : key
}

function normalizeSingleLineTitle(raw: string, maxLen: number): string {
  return raw
    .replace(/\r?\n+/g, '；')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, maxLen)
}

function emitMutationSynced(updated: Meeting) {
  emit('meeting-updated', updated)
  store.emitLiveSync('meeting', {
    meetingId: props.meeting.id,
    projectId: props.project.id
  })
  if (isEventsProject.value) store.emitLiveSync('event', { projectId: props.project.id })
  store.emitLiveSync('todo', {
    projectId: props.project.id
  })
}

async function handleConflictRefresh(err: unknown, fallbackMsg: string) {
  if (err instanceof ApiError && err.status === 409) {
    emit('refresh-meeting')
  }
  store.notifyError(err, fallbackMsg)
}

// ==================== Unlink ====================
const unlinkingKey = ref<string | null>(null)

function taskUniqueKey(kind: string, id: number): string {
  return `${kind}:${id}`
}

async function handleUnlink(task: MeetingConclusionTask) {
  if (!canManageLinks.value || unlinkingKey.value) return
  const todoId = task.todo_id ?? task.id
  const key = taskUniqueKey(task.item_kind, todoId)
  unlinkingKey.value = key
  try {
    const updated = await api.mutateMeetingConclusionLink(props.meeting.id, {
      project_id: props.project.id,
      version: props.meeting.version,
      action: 'unlink',
      item_kind: task.item_kind,
      todo_id: todoId
    })
    emitMutationSynced(updated)
    store.toast('已解除会议结论与该任务的关联', 'success')
  } catch (err) {
    await handleConflictRefresh(err, '解除关联失败')
  } finally {
    unlinkingKey.value = null
  }
}

// ==================== Link Existing Work Item Modal ====================
const linkModalOpen = ref(false)
const loadingWorkItems = ref(false)
const workItemsError = ref('')
const projectWorkItems = ref<WorkItem[]>([])
const linkSearch = ref('')
const linkStatusFilter = ref<'open' | 'all'>('open')
const linkingKey = ref<string | null>(null)
let workItemsAbort: AbortController | null = null

const alreadyLinkedSet = computed(() => {
  const set = new Set<string>()
  for (const t of linkedTasks.value) {
    set.add(taskUniqueKey(t.item_kind, t.todo_id ?? t.id))
    set.add(taskUniqueKey(t.item_kind, t.id))
  }
  return set
})

const filteredLinkCandidates = computed(() => {
  const q = linkSearch.value.trim().toLowerCase()
  return projectWorkItems.value.filter((item) => {
    if (isEventsProject.value === (item.item_kind === 'todo')) return false
    if (linkStatusFilter.value === 'open' && item.status === 'done') return false
    if (!q) return true
    const assigneeName = item.assignee_name || store.personName(item.assignee)
    const hay = `${item.title} ${assigneeName} ${item.assignee} ${item.jira_key || ''} ${item.event_title || ''} ${workItemKindLabel(item.item_kind)}`.toLowerCase()
    return hay.includes(q)
  })
})

const linkPager = useClientPagination(filteredLinkCandidates, 8)

watch([linkSearch, linkStatusFilter], () => {
  linkPager.resetPage()
})

async function loadProjectWorkItems() {
  workItemsAbort?.abort()
  const controller = new AbortController()
  workItemsAbort = controller
  loadingWorkItems.value = true
  workItemsError.value = ''
  try {
    const isArchived = Boolean(
      props.project.archived_at ||
        props.project.status === 'completed' ||
        props.project.status === 'paused'
    )
    const list = await api.listWorkItems(
      {
        scope: 'all',
        project_id: props.project.id,
        archived: isArchived ? 1 : undefined
      },
      controller.signal
    )
    if (controller.signal.aborted) return
    projectWorkItems.value = Array.isArray(list) ? list : []
  } catch (err) {
    if (controller.signal.aborted) return
    workItemsError.value = err instanceof Error && err.message ? err.message : '读取项目待办失败'
  } finally {
    if (workItemsAbort === controller) {
      workItemsAbort = null
    }
    loadingWorkItems.value = false
  }
}

function openLinkModal() {
  if (!canManageLinks.value) return
  if (!hasSavedCleanConclusion.value) {
    store.toast('保存会议结论后，可生成或关联执行待办', 'info')
    return
  }
  linkSearch.value = ''
  linkStatusFilter.value = 'open'
  linkPager.resetPage()
  linkModalOpen.value = true
  void loadProjectWorkItems()
}

function closeLinkModal() {
  if (linkingKey.value) return
  workItemsAbort?.abort()
  workItemsAbort = null
  linkModalOpen.value = false
}

function isWorkItemLinked(item: WorkItem): boolean {
  return alreadyLinkedSet.value.has(taskUniqueKey(item.item_kind, item.id))
}

async function handleLinkWorkItem(item: WorkItem) {
  if (!canManageLinks.value || linkingKey.value || isWorkItemLinked(item)) return
  const key = taskUniqueKey(item.item_kind, item.id)
  linkingKey.value = key
  try {
    const updated = await api.mutateMeetingConclusionLink(props.meeting.id, {
      project_id: props.project.id,
      version: props.meeting.version,
      action: 'link',
      item_kind: item.item_kind,
      todo_id: item.id
    })
    emitMutationSynced(updated)
    store.toast(`已关联「${item.title}」`, 'success')
  } catch (err) {
    await handleConflictRefresh(err, '关联执行待办失败')
  } finally {
    linkingKey.value = null
  }
}

// ==================== Create Normal Todo & Link Modal ====================
const createTodoModalOpen = ref(false)
const loadingMilestones = ref(false)
const fetchedMilestones = ref<Milestone[]>([])
const savingCreateTodo = ref(false)
let msReqSeq = 0

const availableMilestones = computed<Milestone[]>(() => {
  const map = new Map<number, Milestone>()
  for (const ms of props.project.milestones || []) map.set(ms.id, ms)
  for (const ms of props.milestones || []) map.set(ms.id, { ...map.get(ms.id), ...ms })
  for (const ms of fetchedMilestones.value) map.set(ms.id, { ...map.get(ms.id), ...ms })
  return Array.from(map.values()).sort((a, b) => a.order - b.order || a.id - b.id)
})

const selectableProjectFollowers = computed(() => {
  const list = props.project.followers || []
  const active = store.state.people.length
    ? list.filter((uid) => {
        const p = store.personOf(uid)
        return Boolean(p && p.active && p.role !== 'pending')
      })
    : list
  return store.filterSelectableMemberIds(active)
})

const createTodoForm = reactive({
  milestone_id: 0,
  title: '',
  assignee: '',
  priority: 'medium' as TodoPriority,
  end_date: '',
  description: '',
  error: ''
})

const effectiveTodoAssignee = computed(() =>
  !canAssignOthersOnTodoCreate.value ? currentUserId.value : createTodoForm.assignee
)

async function loadMilestonesForCreate() {
  const seq = ++msReqSeq
  loadingMilestones.value = true
  try {
    const list = await api.listMilestones(props.project.id)
    if (seq !== msReqSeq) return
    fetchedMilestones.value = Array.isArray(list) ? list : []
    if (
      (!createTodoForm.milestone_id ||
        !availableMilestones.value.some((m) => m.id === createTodoForm.milestone_id)) &&
      availableMilestones.value.length > 0
    ) {
      createTodoForm.milestone_id = availableMilestones.value[0]!.id
    }
  } catch {
    // fallback to existing project.milestones
  } finally {
    if (seq === msReqSeq) loadingMilestones.value = false
  }
}

function openCreateTodoModal() {
  if (!canCreateNormalTodo.value) return
  if (!hasSavedCleanConclusion.value) {
    store.toast('保存会议结论后，可生成或关联执行待办', 'info')
    return
  }
  createTodoForm.title = normalizeSingleLineTitle(savedConclusion.value, 60)
  createTodoForm.milestone_id = availableMilestones.value[0]?.id || 0
  const followers = selectableProjectFollowers.value
  if (!canAssignOthersOnTodoCreate.value) {
    createTodoForm.assignee = currentUserId.value
  } else if (followers.includes(props.project.reporter)) {
    createTodoForm.assignee = props.project.reporter
  } else if (followers.includes(currentUserId.value)) {
    createTodoForm.assignee = currentUserId.value
  } else {
    createTodoForm.assignee = followers[0] || ''
  }
  createTodoForm.priority = 'medium'
  createTodoForm.end_date = ''
  createTodoForm.description = `会议结论（${props.meeting.title}）：${savedConclusion.value}`
  createTodoForm.error = ''
  createTodoModalOpen.value = true
  void loadMilestonesForCreate()
}

function closeCreateTodoModal() {
  if (savingCreateTodo.value) return
  createTodoModalOpen.value = false
}

async function submitCreateTodo() {
  if (savingCreateTodo.value || !canCreateNormalTodo.value) return
  if (!hasSavedCleanConclusion.value) {
    createTodoForm.error = '保存会议结论后，可生成或关联执行待办'
    return
  }
  const title = createTodoForm.title.trim()
  if (!title) {
    createTodoForm.error = '请填写待办标题（不超过 60 字）'
    return
  }
  if (!createTodoForm.milestone_id) {
    createTodoForm.error = '该项目暂无可用里程碑，请先在项目中创建里程碑'
    return
  }
  const assignee = effectiveTodoAssignee.value
  if (!assignee || !(props.project.followers || []).includes(assignee)) {
    createTodoForm.error = '跟进人必须从本项目跟进人中选择'
    return
  }
  createTodoForm.error = ''
  savingCreateTodo.value = true
  try {
    const updated = await api.mutateMeetingConclusionLink(props.meeting.id, {
      project_id: props.project.id,
      version: props.meeting.version,
      action: 'create',
      item_kind: 'todo',
      todo: {
        milestone_id: Number(createTodoForm.milestone_id),
        title,
        assignee,
        end_date: createTodoForm.end_date || null,
        priority: createTodoForm.priority,
        description: createTodoForm.description.trim()
      }
    })
    createTodoModalOpen.value = false
    emitMutationSynced(updated)
    store.toast('已一键生成待办并关联至本项目会议结论', 'success')
  } catch (err) {
    await handleConflictRefresh(err, '生成并关联待办失败')
  } finally {
    savingCreateTodo.value = false
  }
}

// ==================== Create Event Remediation Task & Link Modal ====================
const createRemediationModalOpen = ref(false)
const loadingEvents = ref(false)
const projectRemediations = ref<EventRemediationListItem[]>([])
const savingCreateRemediation = ref(false)
let remReqSeq = 0

const manageableEvents = computed(() =>
  projectRemediations.value.filter(
    (ev) => isProjectManager.value || ev.owner === currentUserId.value
  )
)

const createRemediationForm = reactive({
  event_id: 0,
  plan: 'short' as EventRemediationPlanType,
  title: '',
  assignee: '',
  priority: 'high' as TodoPriority,
  due_date: '',
  error: ''
})

async function loadRemediationsForCreate() {
  const seq = ++remReqSeq
  loadingEvents.value = true
  try {
    const list = await api.listProjectRemediations(props.project.id)
    if (seq !== remReqSeq) return
    projectRemediations.value = Array.isArray(list) ? list : []
    const allowed = manageableEvents.value
    const meetingEventIds = new Set((props.project.meeting_events || []).map((e) => e.id))
    const preferred = allowed.find((e) => meetingEventIds.has(e.id)) || allowed[0]
    if (preferred) {
      createRemediationForm.event_id = preferred.id
      if (!createRemediationForm.assignee) {
        const ownerCandidate = store.selectableActivePeople.value.find(
          (p) => p.id === preferred.owner
        )
        if (ownerCandidate) createRemediationForm.assignee = ownerCandidate.id
      }
    } else {
      createRemediationForm.event_id = 0
    }
  } catch {
    projectRemediations.value = []
  } finally {
    if (seq === remReqSeq) loadingEvents.value = false
  }
}

function openCreateRemediationModal() {
  if (!canOpenCreateRemediation.value) return
  if (!hasSavedCleanConclusion.value) {
    store.toast('保存会议结论后，可生成或关联执行待办', 'info')
    return
  }
  createRemediationForm.event_id = 0
  createRemediationForm.plan = 'short'
  createRemediationForm.title = normalizeSingleLineTitle(savedConclusion.value, 200)
  const activePeople = store.selectableActivePeople.value
  const defaultAssignee =
    activePeople.find((p) => p.id === props.project.reporter)?.id ||
    activePeople.find((p) => p.id === currentUserId.value)?.id ||
    activePeople[0]?.id ||
    ''
  createRemediationForm.assignee = defaultAssignee
  createRemediationForm.priority = 'high'
  createRemediationForm.due_date = ''
  createRemediationForm.error = ''
  createRemediationModalOpen.value = true
  void loadRemediationsForCreate()
}

function closeCreateRemediationModal() {
  if (savingCreateRemediation.value) return
  createRemediationModalOpen.value = false
}

async function submitCreateRemediation() {
  if (savingCreateRemediation.value || !canOpenCreateRemediation.value) return
  if (!hasSavedCleanConclusion.value) {
    createRemediationForm.error = '保存会议结论后，可生成或关联执行待办'
    return
  }
  if (!createRemediationForm.event_id) {
    createRemediationForm.error = '请选择关联的生产事件'
    return
  }
  const title = createRemediationForm.title.trim()
  if (!title) {
    createRemediationForm.error = '请填写整改任务标题（不超过 200 字）'
    return
  }
  if (!createRemediationForm.assignee) {
    createRemediationForm.error = '请选择整改跟进人'
    return
  }
  createRemediationForm.error = ''
  savingCreateRemediation.value = true
  const plan = createRemediationForm.plan
  const itemKind = plan === 'short' ? 'short_remediation' : 'long_remediation'
  try {
    const updated = await api.mutateMeetingConclusionLink(props.meeting.id, {
      project_id: props.project.id,
      version: props.meeting.version,
      action: 'create',
      item_kind: itemKind,
      event_id: Number(createRemediationForm.event_id),
      todo: {
        plan,
        title,
        assignee: createRemediationForm.assignee,
        priority: createRemediationForm.priority,
        due_date: createRemediationForm.due_date || null,
        block_reason: ''
      }
    })
    createRemediationModalOpen.value = false
    emitMutationSynced(updated)
    store.toast('已一键生成整改待办并关联至本项目会议结论', 'success')
  } catch (err) {
    await handleConflictRefresh(err, '生成并关联整改待办失败')
  } finally {
    savingCreateRemediation.value = false
  }
}

watch(
  [() => props.meeting.id, () => props.project.id, isEnded],
  () => {
    workItemsAbort?.abort()
    workItemsAbort = null
    linkModalOpen.value = false
    createTodoModalOpen.value = false
    createRemediationModalOpen.value = false
  }
)

onBeforeUnmount(() => {
  ++msReqSeq
  ++remReqSeq
  workItemsAbort?.abort()
  workItemsAbort = null
})
</script>

<template>
  <div v-if="showBar" class="conclusion-tasks-bar" :class="{ 'is-compact': compact }">
    <div class="ct-hd">
      <div class="ct-hd-left">
        <span class="ct-title">结论执行跟踪</span>
        <span v-if="linkedTasks.length > 0" class="tag tag-processing ct-count-tag">
          {{ linkedTasks.length }} 项
        </span>
        <span v-else-if="!compact" class="t-xs t-3">尚未关联执行待办</span>
      </div>

      <div v-if="canManageLinks" class="ct-actions">
        <button
          v-if="canCreateNormalTodo"
          type="button"
          class="btn btn-sm"
          :class="{ 'btn-primary': !compact && hasSavedCleanConclusion }"
          :disabled="!hasSavedCleanConclusion"
          :title="
            hasSavedCleanConclusion
              ? '根据当前已保存会议结论一键生成待办并自动关联'
              : '保存会议结论后，可生成或关联执行待办'
          "
          @click="openCreateTodoModal"
        >
          {{ compact ? '+ 生成待办' : '+ 一键生成待办' }}
        </button>

        <button
          v-else-if="canOpenCreateRemediation"
          type="button"
          class="btn btn-sm"
          :class="{ 'btn-primary': !compact && hasSavedCleanConclusion }"
          :disabled="!hasSavedCleanConclusion"
          :title="
            hasSavedCleanConclusion
              ? '根据当前已保存会议结论一键生成事件整改待办并自动关联'
              : '保存会议结论后，可生成或关联执行待办'
          "
          @click="openCreateRemediationModal"
        >
          {{ compact ? '+ 生成整改' : '+ 一键生成整改待办' }}
        </button>

        <button
          type="button"
          class="btn btn-sm"
          :disabled="!hasSavedCleanConclusion"
          :title="
            hasSavedCleanConclusion
              ? '关联本项目下已有的待办或事件整改任务'
              : '保存会议结论后，可生成或关联执行待办'
          "
          @click="openLinkModal"
        >
          {{ compact ? '关联已有' : isEventsProject ? '关联已有整改待办' : '关联已有待办' }}
        </button>
      </div>
    </div>

    <div v-if="canManageLinks && !hasSavedCleanConclusion" class="ct-prereq-tip">
      保存会议结论后，可生成或关联执行待办
    </div>

    <div v-if="linkedTasks.length > 0" class="ct-list">
      <div
        v-for="task in linkedTasks"
        :key="`${task.item_kind}-${task.todo_id ?? task.id}`"
        class="ct-row"
        :class="{ 'is-done': task.status === 'done' || task.done }"
      >
        <div class="ct-row-main">
          <span class="tag ct-mini-tag" :class="workItemKindTagClass(task.item_kind)">
            {{ workItemKindLabel(task.item_kind) }}
          </span>
          <button
            v-if="task.status !== 'deleted'"
            type="button"
            class="ct-task-title ct-task-btn"
            :aria-expanded="expandedTaskKey === taskUniqueKey(task.item_kind, task.todo_id ?? task.id)"
            @click="toggleExpandedTask(task)"
          >
            {{ task.title }}
          </button>
          <span v-else class="ct-task-title is-deleted">{{ task.title }}</span>
          <span v-if="task.jira_key" class="tag tag-default ct-mini-tag t-num">
            {{ task.jira_key }}
          </span>
        </div>

        <div class="ct-row-meta">
          <span class="t-xs t-2">
            {{ task.assignee_name || store.personName(task.assignee) }}
          </span>
          <span class="tag ct-mini-tag" :class="taskStatusMeta(task).cls">
            {{ taskStatusMeta(task).label }}
          </span>
          <span
            class="t-xs t-num"
            :class="
              task.overdue && task.status !== 'done' && !task.done
                ? 't-error ct-exec-overdue'
                : 't-2'
            "
          >
            {{ formatTaskExecution(task) }}
          </span>
          <button
            v-if="canManageLinks"
            type="button"
            class="btn btn-text btn-sm ct-unlink-btn"
            :disabled="unlinkingKey === taskUniqueKey(task.item_kind, task.todo_id ?? task.id)"
            title="取消关联（不删除原待办任务）"
            @click="handleUnlink(task)"
          >
            {{
              unlinkingKey === taskUniqueKey(task.item_kind, task.todo_id ?? task.id)
                ? '处理中…'
                : compact
                  ? '解绑'
                  : '取消关联'
            }}
          </button>
        </div>

        <div
          v-if="expandedTaskKey === taskUniqueKey(task.item_kind, task.todo_id ?? task.id)"
          class="ct-inline-detail"
        >
          <span>负责人：{{ task.assignee_name || store.personName(task.assignee) }}</span>
          <span v-if="task.end_date || task.due_date"> · 截止：{{ shortDate(task.end_date || task.due_date) }}</span>
          <span> · 执行状态：{{ formatTaskExecution(task) }}</span>
          <span v-if="task.jira_key"> · Jira：{{ task.jira_key }}</span>
        </div>
      </div>
    </div>

    <!-- 弹窗 1：关联已有待办 / 整改 -->
    <AppModal
      :open="linkModalOpen"
      :title="`关联已有执行任务 · ${project.name}`"
      width="680px"
      :dismissible="!linkingKey"
      @close="closeLinkModal"
    >
      <div class="ct-modal-conclusion mb-3">
        <span class="t-xs t-3">当前会议结论：</span>
        <span class="t-sm t-1">{{ savedConclusion }}</span>
      </div>

      <div class="flex items-center gap-2 mb-3" style="flex-wrap: wrap">
        <input
          v-model="linkSearch"
          type="search"
          class="input flex-1"
          style="min-width: 180px"
          placeholder="搜索任务标题、跟进人、事件或 Jira 编号…"
        />
        <div class="chip-group">
          <button
            type="button"
            class="chip"
            :class="{ active: linkStatusFilter === 'open' }"
            @click="linkStatusFilter = 'open'"
          >
            未完成
          </button>
          <button
            type="button"
            class="chip"
            :class="{ active: linkStatusFilter === 'all' }"
            @click="linkStatusFilter = 'all'"
          >
            全部
          </button>
        </div>
      </div>

      <div v-if="loadingWorkItems" class="t-sm t-3" style="padding: var(--sp-4) 0">
        正在读取本项目可关联事项…
      </div>
      <div v-else-if="workItemsError" class="t-sm t-error" style="padding: var(--sp-3) 0">
        {{ workItemsError }}
        <button type="button" class="btn btn-sm" style="margin-left: 8px" @click="loadProjectWorkItems">
          重试
        </button>
      </div>
      <div v-else-if="filteredLinkCandidates.length === 0" class="empty" style="padding: var(--sp-5)">
        <p style="margin-bottom: 0">
          {{
            projectWorkItems.length === 0
              ? '该项目暂无可关联的待办或事件整改任务'
              : '当前筛选条件下没有匹配的任务'
          }}
        </p>
      </div>
      <template v-else>
        <div class="table-wrap">
          <table class="table ct-candidate-table">
            <thead>
              <tr>
                <th>任务名称</th>
                <th style="width: 6.2em">类型</th>
                <th style="width: 6em">跟进人</th>
                <th style="width: 7em">截止日期</th>
                <th style="width: 5.5em">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="item in linkPager.items.value"
                :key="`${item.item_kind}-${item.id}`"
              >
                <td>
                  <div class="t-sm t-1" style="font-weight: 500">{{ item.title }}</div>
                  <div v-if="item.event_title || item.jira_key" class="t-xs t-3 mt-1">
                    <span v-if="item.event_title">事件：{{ item.event_title }}</span>
                    <span v-if="item.event_title && item.jira_key"> · </span>
                    <span v-if="item.jira_key" class="t-num">{{ item.jira_key }}</span>
                  </div>
                </td>
                <td>
                  <span class="tag ct-mini-tag" :class="workItemKindTagClass(item.item_kind)">
                    {{ workItemKindLabel(item.item_kind) }}
                  </span>
                </td>
                <td class="t-sm t-2">
                  {{ item.assignee_name || store.personName(item.assignee) }}
                </td>
                <td
                  class="t-num t-xs"
                  :class="{ 't-error': item.overdue && item.status !== 'done' }"
                >
                  {{ shortDate(item.end_date || item.due_date) }}
                </td>
                <td>
                  <span v-if="isWorkItemLinked(item)" class="tag tag-success ct-mini-tag">
                    已关联
                  </span>
                  <button
                    v-else
                    type="button"
                    class="btn btn-sm btn-primary"
                    :disabled="Boolean(linkingKey)"
                    @click="handleLinkWorkItem(item)"
                  >
                    {{
                      linkingKey === taskUniqueKey(item.item_kind, item.id) ? '关联中…' : '关联'
                    }}
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <CompactPagination
          v-model:page="linkPager.page.value"
          :page-size="linkPager.pageSize.value"
          :total="linkPager.total.value"
          unit="条"
          compact
          class="mt-2"
        />
      </template>

      <template #footer>
        <button type="button" class="btn" :disabled="Boolean(linkingKey)" @click="closeLinkModal">
          关闭
        </button>
      </template>
    </AppModal>

    <!-- 弹窗 2：一键生成普通待办并关联 -->
    <AppModal
      :open="createTodoModalOpen"
      :title="`一键生成执行待办 · ${project.name}`"
      width="560px"
      :dismissible="!savingCreateTodo"
      @close="closeCreateTodoModal"
    >
      <div class="ct-modal-conclusion mb-3">
        <span class="t-xs t-3">关联会议结论：</span>
        <span class="t-sm t-1">{{ savedConclusion }}</span>
      </div>

      <div v-if="loadingMilestones && availableMilestones.length === 0" class="t-sm t-3 mb-3">
        正在读取项目里程碑…
      </div>
      <div
        v-else-if="!loadingMilestones && availableMilestones.length === 0"
        class="ct-alert-warn mb-3"
      >
        请先给项目添加里程碑，再生成普通待办。
      </div>

      <div class="form-item">
        <label class="form-label">待办标题<span class="req">*</span></label>
        <input
          v-model="createTodoForm.title"
          type="text"
          class="input"
          maxlength="60"
          placeholder="请输入执行待办标题（≤60字）"
        />
      </div>

      <div class="flex gap-3" style="flex-wrap: wrap">
        <div class="form-item flex-1" style="min-width: 180px">
          <label class="form-label">所属里程碑<span class="req">*</span></label>
          <select
            v-model.number="createTodoForm.milestone_id"
            class="select"
            :disabled="availableMilestones.length === 0"
          >
            <option v-if="availableMilestones.length === 0" :value="0">暂无可用里程碑</option>
            <option v-for="ms in availableMilestones" :key="ms.id" :value="ms.id">
              {{ ms.title }}
            </option>
          </select>
        </div>

        <div class="form-item flex-1" style="min-width: 180px">
          <label class="form-label">跟进人（限项目跟进人）<span class="req">*</span></label>
          <select
            v-model="createTodoForm.assignee"
            class="select"
            :disabled="!canAssignOthersOnTodoCreate"
          >
            <option v-for="u in selectableProjectFollowers" :key="u" :value="u">
              {{ store.personName(u) }} ({{ u }})
            </option>
          </select>
        </div>
      </div>

      <div class="flex gap-3" style="flex-wrap: wrap">
        <div class="form-item flex-1" style="min-width: 150px">
          <label class="form-label">优先级</label>
          <select v-model="createTodoForm.priority" class="select">
            <option value="urgent">{{ priorityLabel('urgent') }}</option>
            <option value="high">{{ priorityLabel('high') }}</option>
            <option value="medium">{{ priorityLabel('medium') }}</option>
            <option value="low">{{ priorityLabel('low') }}</option>
          </select>
        </div>
        <div class="form-item flex-1" style="min-width: 150px">
          <label class="form-label">截止日期</label>
          <ConfirmedDateTime v-model="createTodoForm.end_date" type="date" class="input" />
        </div>
      </div>

      <div class="form-item" style="margin-bottom: 0">
        <label class="form-label">详细说明</label>
        <textarea
          v-model="createTodoForm.description"
          class="textarea"
          rows="2"
          placeholder="补充交付标准或背景说明…"
        />
        <div class="form-error" :class="{ show: Boolean(createTodoForm.error) }">
          {{ createTodoForm.error }}
        </div>
      </div>

      <template #footer>
        <button type="button" class="btn" :disabled="savingCreateTodo" @click="closeCreateTodoModal">
          取消
        </button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="savingCreateTodo || availableMilestones.length === 0"
          @click="submitCreateTodo"
        >
          {{ savingCreateTodo ? '生成中…' : '生成并关联' }}
        </button>
      </template>
    </AppModal>

    <!-- 弹窗 3：一键生成事件整改待办并关联 -->
    <AppModal
      :open="createRemediationModalOpen"
      :title="`一键生成事件整改待办 · ${project.name}`"
      width="580px"
      :dismissible="!savingCreateRemediation"
      @close="closeCreateRemediationModal"
    >
      <div class="ct-modal-conclusion mb-3">
        <span class="t-xs t-3">关联会议结论：</span>
        <span class="t-sm t-1">{{ savedConclusion }}</span>
      </div>

      <div v-if="loadingEvents" class="t-sm t-3 mb-3">正在读取本项目生产事件…</div>
      <div v-else-if="manageableEvents.length === 0" class="ct-alert-warn mb-3">
        当前项目中暂无您有整改管理权限的生产事件，请先在项目事件页录入事件或直接关联已有整改待办。
      </div>

      <div class="flex gap-3" style="flex-wrap: wrap">
        <div class="form-item flex-1" style="min-width: 220px">
          <label class="form-label">所属生产事件<span class="req">*</span></label>
          <select
            v-model.number="createRemediationForm.event_id"
            class="select"
            :disabled="manageableEvents.length === 0"
          >
            <option v-if="manageableEvents.length === 0" :value="0">暂无可维护事件</option>
            <option v-for="ev in manageableEvents" :key="ev.id" :value="ev.id">
              {{ ev.jira_key ? `[${ev.jira_key}] ` : '' }}{{ ev.title }}
            </option>
          </select>
        </div>

        <div class="form-item" style="width: clamp(140px, 11em, 190px)">
          <label class="form-label">整改分类<span class="req">*</span></label>
          <select v-model="createRemediationForm.plan" class="select">
            <option value="short">短期整改</option>
            <option value="long">长期整改</option>
          </select>
        </div>
      </div>

      <div class="form-item">
        <label class="form-label">整改待办标题<span class="req">*</span></label>
        <input
          v-model="createRemediationForm.title"
          type="text"
          class="input"
          maxlength="200"
          placeholder="请输入整改措施与交付目标（≤200字）"
        />
      </div>

      <div class="flex gap-3" style="flex-wrap: wrap">
        <div class="form-item flex-1" style="min-width: 170px">
          <label class="form-label">跟进人<span class="req">*</span></label>
          <select v-model="createRemediationForm.assignee" class="select">
            <option v-for="p in store.selectableActivePeople.value" :key="p.id" :value="p.id">
              {{ p.name }} ({{ p.id }})
            </option>
          </select>
        </div>
        <div class="form-item" style="width: clamp(110px, 8.5em, 150px)">
          <label class="form-label">优先级</label>
          <select v-model="createRemediationForm.priority" class="select">
            <option value="urgent">{{ priorityLabel('urgent') }}</option>
            <option value="high">{{ priorityLabel('high') }}</option>
            <option value="medium">{{ priorityLabel('medium') }}</option>
            <option value="low">{{ priorityLabel('low') }}</option>
          </select>
        </div>
        <div class="form-item flex-1" style="min-width: 150px">
          <label class="form-label">截止日期</label>
          <ConfirmedDateTime v-model="createRemediationForm.due_date" type="date" class="input" />
        </div>
      </div>

      <div class="form-error" :class="{ show: Boolean(createRemediationForm.error) }">
        {{ createRemediationForm.error }}
      </div>

      <template #footer>
        <button
          type="button"
          class="btn"
          :disabled="savingCreateRemediation"
          @click="closeCreateRemediationModal"
        >
          取消
        </button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="savingCreateRemediation || manageableEvents.length === 0"
          @click="submitCreateRemediation"
        >
          {{ savingCreateRemediation ? '生成中…' : '生成并关联' }}
        </button>
      </template>
    </AppModal>
  </div>
</template>

<style scoped>
.conclusion-tasks-bar {
  margin-top: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg-page);
  border: 1px solid var(--border);
  border-radius: var(--radius);
}

.conclusion-tasks-bar.is-compact {
  margin-top: var(--sp-2);
  padding: var(--sp-2);
}

.ct-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.ct-hd-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.ct-title {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-2);
}

.ct-count-tag,
.ct-mini-tag {
  font-size: calc(var(--fs-xs) * 0.92);
  min-height: var(--ctl-xs);
  height: auto;
  padding: 0.1em 6px;
  line-height: 1.25;
}

.ct-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.ct-prereq-tip {
  margin-top: 6px;
  font-size: var(--fs-xs);
  color: var(--warning-text);
  line-height: 1.45;
}

.ct-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: var(--sp-2);
}

.ct-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  padding: 6px 10px;
  background: var(--bg-card);
  border: 1px solid var(--border-2);
  border-radius: var(--radius-sm);
}

.conclusion-tasks-bar.is-compact .ct-row {
  padding: 4px 8px;
}

.ct-row-main {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
  flex: 1;
}

.ct-task-title {
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--text-1);
  word-break: break-word;
}

.ct-task-title:hover {
  color: var(--primary);
}

.ct-row.is-done .ct-task-title {
  text-decoration: line-through;
  color: var(--text-3);
  font-weight: 400;
}

.ct-task-title.is-deleted {
  text-decoration: line-through;
  color: var(--text-3);
}

.ct-row-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.ct-exec-overdue {
  font-weight: 600;
}

.ct-unlink-btn {
  color: var(--error);
  padding-inline: 4px;
  min-height: var(--ctl-xs);
}

.ct-modal-conclusion {
  padding: var(--sp-2) var(--sp-3);
  background: var(--bg-page);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  line-height: 1.5;
  word-break: break-word;
}

.ct-alert-warn {
  padding: var(--sp-2) var(--sp-3);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  border-radius: var(--radius);
  font-size: var(--fs-xs);
  line-height: 1.5;
}

.ct-candidate-table th,
.ct-candidate-table td {
  padding: var(--sp-2) 10px;
}

.ct-task-btn {
  border: 0;
  background: transparent;
  padding: 0;
  text-align: left;
  cursor: pointer;
  color: var(--primary);
  font-weight: 500;
}

.ct-task-btn:hover {
  text-decoration: underline;
}

.ct-inline-detail {
  width: 100%;
  margin-top: 6px;
  padding: 6px 10px;
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  font-size: var(--fs-xs);
  color: var(--text-2);
}
</style>
