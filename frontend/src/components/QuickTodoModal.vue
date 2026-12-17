<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '@/api/client'
import type { Milestone, Project, ProjectListItem, TodoPriority } from '@/api/types'
import { useAppStore } from '@/stores/app'
import type { AssistantDraft } from './AssistantDraftCard.vue'

const props = defineProps<{
  open: boolean
  draft: AssistantDraft | null
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'created', payload: { todoId: number; projectId: number; milestoneId: number; title: string }): void
}>()

const store = useAppStore()
const router = useRouter()

const TODO_TITLE_MAX_LEN = 60
const DESCRIPTION_MAX_LEN = 2000
const BLOCK_REASON_MAX_LEN = 200

const projects = ref<ProjectListItem[]>([])
const loadingProjects = ref(false)
const selectedProjectDetail = ref<Project | null>(null)
const milestones = ref<Milestone[]>([])
const milestonesProjectId = ref(0)
const loadingMilestones = ref(false)
const saving = ref(false)
const error = ref('')
const projectNotice = ref('')
const assigneeNotice = ref('')
const createdRoute = ref('')

let openSessionSeq = 0
let milestoneReqSeq = 0
let assigneeInitialized = false

const form = reactive({
  project_id: 0,
  milestone_id: 0,
  title: '',
  assignee: '',
  priority: 'medium' as TodoPriority,
  end_date: '',
  description: '',
  block_reason: ''
})

function canUseProject(project: Project): boolean {
  return !project.deleted && !project.deleted_at && !project.archived_at && project.status !== 'completed' &&
    project.status !== 'paused' && project.group_kind !== 'events' &&
    store.canCreateTodoInProject(project, null)
}

const activeProjects = computed(() => projects.value.filter(canUseProject))

const currentProject = computed(() => {
  const project = activeProjects.value.find((p) => p.id === form.project_id)
  if (!project) return null
  const detail = selectedProjectDetail.value
  return detail?.id === form.project_id ? detail : project
})
const selectedProjectValid = computed(() => Boolean(currentProject.value && canUseProject(currentProject.value)))

const people = computed(() => {
  const project = currentProject.value
  if (!project || !selectedProjectValid.value) return []
  const canAssignOthers = store.canAssignOthersOnTodoCreate(project, null)
  const me = store.state.user?.id
  return store.selectableActivePeople.value.filter((u) =>
    u.active && u.role !== 'pending' && project.followers.includes(u.id) && (canAssignOthers || u.id === me)
  )
})

const titleLength = computed(() => Array.from(form.title.trim()).length)
const titleTooLong = computed(() => titleLength.value > TODO_TITLE_MAX_LEN)
const descriptionTooLong = computed(() => Array.from(form.description.trim()).length > DESCRIPTION_MAX_LEN)
const blockReasonTooLong = computed(() => Array.from(form.block_reason.trim()).length > BLOCK_REASON_MAX_LEN)

const selectedAssigneeValid = computed(
  () => Boolean(form.assignee) && people.value.some((u) => u.id === form.assignee)
)

const selectedMilestone = computed(() => {
  if (!selectedProjectValid.value || milestonesProjectId.value !== form.project_id || !form.milestone_id) {
    return null
  }
  return (
    milestones.value.find(
      (m) => m.id === form.milestone_id && m.project_id === form.project_id
    ) || null
  )
})

const canSubmit = computed(
  () =>
    !loadingProjects.value &&
    !loadingMilestones.value &&
    !saving.value &&
    selectedProjectValid.value &&
    Boolean(selectedMilestone.value) &&
    titleLength.value > 0 &&
    !titleTooLong.value &&
    !descriptionTooLong.value &&
    !blockReasonTooLong.value &&
    selectedAssigneeValid.value
)

function reconcileAssignee(fromProjectDetail: boolean) {
  if (!selectedProjectValid.value) {
    form.assignee = ''
    assigneeNotice.value = ''
    return
  }
  const allowed = people.value
  if (form.assignee) {
    if (allowed.some((u) => u.id === form.assignee)) {
      assigneeNotice.value = ''
      assigneeInitialized = true
      return
    }
    form.assignee = ''
    assigneeInitialized = true
    assigneeNotice.value = allowed.length
      ? '已选跟进人不在当前项目跟进人范围内，请重新选择本项目跟进人'
      : '当前项目暂无可选的在用跟进人，请先在项目成员中维护跟进人'
    return
  }
  if (!assigneeInitialized) {
    const me = store.state.user?.id || ''
    if (me && allowed.some((u) => u.id === me)) {
      form.assignee = me
      assigneeNotice.value = ''
      assigneeInitialized = true
      return
    }
    if (fromProjectDetail) {
      assigneeInitialized = true
      assigneeNotice.value = allowed.length
        ? '当前账号不在该项目跟进人范围内，请手动选择本项目跟进人'
        : '当前项目暂无可选的在用跟进人，请先在项目成员中维护跟进人'
    }
    return
  }
  if (fromProjectDetail) {
    if (!allowed.length) {
      assigneeNotice.value = '当前项目暂无可选的在用跟进人，请先在项目成员中维护跟进人'
    } else if (!assigneeNotice.value) {
      assigneeNotice.value = '请选择本项目跟进人'
    }
  }
}

function invalidateMilestones() {
  milestoneReqSeq += 1
  selectedProjectDetail.value = null
  milestones.value = []
  milestonesProjectId.value = 0
  form.milestone_id = 0
  loadingMilestones.value = false
}

async function loadProjects(session: number): Promise<boolean> {
  loadingProjects.value = true
  try {
    const list = await api.listProjects('fresh')
    if (session !== openSessionSeq || !props.open) return false
    projects.value = Array.isArray(list) ? list : []
    return true
  } catch {
    if (session !== openSessionSeq || !props.open) return false
    projects.value = []
    error.value = '加载项目列表失败，请关闭重试'
    return false
  } finally {
    if (session === openSessionSeq) {
      loadingProjects.value = false
    }
  }
}

async function loadMilestones(projectId: number) {
  const seq = ++milestoneReqSeq
  const session = openSessionSeq
  selectedProjectDetail.value = null
  milestones.value = []
  milestonesProjectId.value = 0
  form.milestone_id = 0
  if (!props.open || !projectId || projectId <= 0) {
    loadingMilestones.value = false
    return
  }
  loadingMilestones.value = true
  try {
    const proj: Project = await api.getProject(projectId)
    if (
      seq !== milestoneReqSeq ||
      session !== openSessionSeq ||
      !props.open ||
      form.project_id !== projectId
    ) {
      return
    }
    if (!proj || proj.id !== projectId || !canUseProject(proj)) {
      selectedProjectDetail.value = null
      milestones.value = []
      milestonesProjectId.value = 0
      form.milestone_id = 0
      error.value = '当前项目已变更或无法新建待办，请重新选择项目'
      return
    }
    selectedProjectDetail.value = proj
    const rawList = Array.isArray(proj?.milestones) ? proj.milestones : []
    const validList = rawList.filter(
      (m) =>
        m &&
        typeof m.id === 'number' &&
        m.id > 0 &&
        m.project_id === projectId
    )
    milestones.value = validList
    milestonesProjectId.value = projectId
    if (validList.length > 0) {
      form.milestone_id = validList[0]!.id
    }
    reconcileAssignee(true)
  } catch {
    if (
      seq !== milestoneReqSeq ||
      session !== openSessionSeq ||
      !props.open ||
      form.project_id !== projectId
    ) {
      return
    }
    selectedProjectDetail.value = null
    milestones.value = []
    milestonesProjectId.value = 0
    form.milestone_id = 0
    error.value = '加载所属里程碑失败，请稍后重试'
  } finally {
    if (seq === milestoneReqSeq && session === openSessionSeq) {
      loadingMilestones.value = false
    }
  }
}

watch(
  () => props.open,
  async (isOpen) => {
    const session = ++openSessionSeq
    assigneeInitialized = false
    invalidateMilestones()
    form.project_id = 0
    form.assignee = ''
    error.value = ''
    projectNotice.value = ''
    assigneeNotice.value = ''
    createdRoute.value = ''
    saving.value = false
    if (!isOpen) {
      loadingProjects.value = false
      return
    }
    const d = props.draft
    form.title = (d?.fields?.title || d?.title || '').trim()
    form.description = (d?.fields?.description || d?.text || '').trim()
    form.priority = d?.fields?.priority || 'medium'
    form.block_reason = (d?.fields?.block_reason || '').trim()
    form.end_date = ''

    const ok = await loadProjects(session)
    if (!ok || session !== openSessionSeq || !props.open) return

    const draftPid = Number(d?.project_id || 0)
    if (draftPid > 0) {
      if (activeProjects.value.some((p) => p.id === draftPid)) {
        form.project_id = draftPid
      } else {
        const rawProj = projects.value.find((p) => p.id === draftPid)
        if (rawProj?.group_kind === 'events') {
          projectNotice.value = `草稿对应的事件项目「${rawProj.name}」不可新建普通待办，请手动选择目标项目`
        } else if (rawProj) {
          projectNotice.value = `草稿对应的项目「${rawProj.name}」当前不可新建待办，请手动选择目标项目`
        } else {
          projectNotice.value = '草稿对应的项目不可新建普通待办，请手动选择目标项目'
        }
        form.project_id = 0
      }
      return
    }

    projectNotice.value = activeProjects.value.length
      ? '草稿未指定所属项目，请手动选择目标项目'
      : '当前暂无可新建待办的普通项目'
  },
  { immediate: true, flush: 'sync' }
)

watch(
  () => form.project_id,
  (pid, oldPid) => {
    if (!props.open) return
    if (pid === oldPid) return
    if (pid > 0) {
      projectNotice.value = ''
      error.value = ''
      invalidateMilestones()
      reconcileAssignee(false)
      void loadMilestones(pid)
    } else {
      invalidateMilestones()
      reconcileAssignee(false)
    }
  },
  { flush: 'sync' }
)

watch(
  () => form.assignee,
  (assignee) => {
    if (assignee && selectedAssigneeValid.value) {
      assigneeNotice.value = ''
    }
  },
  { flush: 'sync' }
)

onBeforeUnmount(() => {
  openSessionSeq += 1
  milestoneReqSeq += 1
})

async function handleSubmit() {
  if (!props.open || createdRoute.value || saving.value || loadingProjects.value || loadingMilestones.value) return
  error.value = ''
  if (!selectedProjectValid.value) {
    error.value = projectNotice.value || '请选择目标项目'
    return
  }
  const targetMilestone = selectedMilestone.value
  if (!targetMilestone) {
    error.value =
      milestonesProjectId.value !== form.project_id
        ? '当前项目的里程碑尚未就绪，请稍候或重新选择项目'
        : '该项目暂无可用里程碑，请先在项目内创建里程碑'
    return
  }
  const title = form.title.trim()
  if (!title) {
    error.value = '请填写待办标题'
    return
  }
  if (titleTooLong.value) {
    error.value = `待办标题不能超过 ${TODO_TITLE_MAX_LEN} 个字`
    return
  }
  if (descriptionTooLong.value || blockReasonTooLong.value) {
    error.value = '请精简超过字数上限的说明或阻塞原因'
    return
  }
  if (!form.assignee) {
    error.value = assigneeNotice.value || '请选择本项目跟进人'
    return
  }
  if (!selectedAssigneeValid.value) {
    error.value = '请选择本项目跟进人范围内的成员'
    return
  }
  const submitProjectId = form.project_id
  const submitMilestoneId = targetMilestone.id
  const session = openSessionSeq
  saving.value = true
  try {
    const saved = await api.createTodo({
      milestone_id: submitMilestoneId,
      title,
      assignee: form.assignee,
      priority: form.priority,
      status: 'open',
      end_date: form.end_date || null,
      description: form.description.trim(),
      block_reason: form.block_reason.trim()
    })
    const confirmedProjectId = Number(saved?.project_id) || submitProjectId
    const confirmedMilestoneId = Number(saved?.milestone_id) || submitMilestoneId
    store.emitLiveSync('todo', { projectId: confirmedProjectId })
    if (session !== openSessionSeq || !props.open) return
    createdRoute.value = `/projects/${confirmedProjectId}?tab=milestones&ms=${confirmedMilestoneId}&todo_id=${saved.id}`
    store.toast(`已新建待办「${saved.title}」`, 'success')
    emit('created', {
      todoId: saved.id,
      projectId: confirmedProjectId,
      milestoneId: confirmedMilestoneId,
      title: saved.title
    })
  } catch (err) {
    if (session !== openSessionSeq || !props.open) return
    error.value = err instanceof Error ? err.message : '创建待办失败，请核对权限和字段后重试'
  } finally {
    if (session === openSessionSeq) {
      saving.value = false
    }
  }
}

function jumpToCreated() {
  if (!createdRoute.value) return
  const target = createdRoute.value
  emit('close')
  void router.push(target)
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="quick-todo-backdrop" @click.self="!saving && emit('close')">
      <section class="quick-todo-dialog" role="dialog" aria-modal="true" aria-label="快速新建待办">
        <header class="qt-hd">
          <h3>原地新建待办</h3>
          <button type="button" class="btn btn-text" aria-label="关闭" :disabled="saving" @click="emit('close')">✕</button>
        </header>

        <div v-if="createdRoute" class="qt-success">
          <p class="qt-success-title">待办已创建成功，你仍停留在当前页面。</p>
          <div class="qt-actions">
            <button type="button" class="btn" @click="emit('close')">继续当前工作</button>
            <button type="button" class="btn btn-primary" @click="jumpToCreated">前往查看待办 →</button>
          </div>
        </div>

        <form v-else class="qt-body" @submit.prevent="handleSubmit">
          <p v-if="projectNotice" class="qt-warning" role="alert">{{ projectNotice }}</p>
          <p v-if="assigneeNotice" class="qt-warning" role="alert">{{ assigneeNotice }}</p>
          <p v-if="error" class="qt-error" role="alert">{{ error }}</p>

          <div class="qt-grid">
            <label class="qt-field">
              <span>所属项目</span>
              <select v-model.number="form.project_id" class="select" :disabled="loadingProjects || saving">
                <option :value="0" disabled>{{ loadingProjects ? '加载中…' : '选择普通项目' }}</option>
                <option v-for="p in activeProjects" :key="p.id" :value="p.id">{{ p.name }}</option>
              </select>
            </label>

            <label class="qt-field">
              <span>所属里程碑</span>
              <select v-model.number="form.milestone_id" class="select" :disabled="loadingProjects || loadingMilestones || saving || !milestones.length">
                <option :value="0" disabled>
                  {{ loadingMilestones ? '加载里程碑…' : !form.project_id ? '请先选择项目' : milestones.length ? '选择里程碑' : '当前项目暂无里程碑' }}
                </option>
                <option v-for="m in milestones" :key="m.id" :value="m.id">{{ m.title }}</option>
              </select>
            </label>
          </div>

          <label class="qt-field">
            <span>待办标题（{{ titleLength }}/{{ TODO_TITLE_MAX_LEN }}）</span>
            <input
              v-model="form.title"
              class="input"
              required
              :disabled="saving"
              placeholder="清晰描述要完成的事项（最多 60 字）"
            />
            <span v-if="titleTooLong" class="qt-field-err" role="alert">待办标题不能超过 {{ TODO_TITLE_MAX_LEN }} 个字</span>
          </label>

          <div class="qt-grid qt-grid-3">
            <label class="qt-field">
              <span>跟进人</span>
              <select
                v-model="form.assignee"
                class="select"
                :disabled="loadingProjects || loadingMilestones || saving || !people.length"
              >
                <option value="" disabled>
                  {{
                    !form.project_id
                      ? '请先选择项目'
                      : loadingMilestones
                        ? '加载跟进人…'
                        : people.length
                          ? '选择本项目跟进人'
                          : '当前项目暂无可选跟进人'
                  }}
                </option>
                <option v-for="u in people" :key="u.id" :value="u.id">{{ u.name || u.id }}</option>
              </select>
            </label>

            <label class="qt-field">
              <span>优先级</span>
              <select v-model="form.priority" class="select" :disabled="saving">
                <option value="high">高</option>
                <option value="medium">中</option>
                <option value="low">低</option>
              </select>
            </label>

            <label class="qt-field">
              <span>截止日期（可选）</span>
              <input v-model="form.end_date" type="date" class="input" :disabled="saving" />
            </label>
          </div>

          <label class="qt-field">
            <span>补充说明</span>
            <textarea v-model="form.description" class="textarea" rows="4" :disabled="saving" />
            <span v-if="descriptionTooLong" class="qt-field-err" role="alert">补充说明不能超过 {{ DESCRIPTION_MAX_LEN }} 个字</span>
          </label>

          <label v-if="form.block_reason" class="qt-field">
            <span>当前阻塞原因</span>
            <input v-model="form.block_reason" class="input" :disabled="saving" />
            <span v-if="blockReasonTooLong" class="qt-field-err" role="alert">阻塞原因不能超过 {{ BLOCK_REASON_MAX_LEN }} 个字</span>
          </label>

          <footer class="qt-actions">
            <button type="button" class="btn" :disabled="saving" @click="emit('close')">取消</button>
            <button type="submit" class="btn btn-primary" :disabled="!canSubmit">
              {{ saving ? '创建中…' : loadingProjects || loadingMilestones ? '加载中…' : '确认创建' }}
            </button>
          </footer>
        </form>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.quick-todo-backdrop {
  position: fixed;
  inset: 0;
  z-index: 220;
  background: rgba(15, 23, 42, 0.45);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--sp-4);
}

.quick-todo-dialog {
  width: min(560px, 100%);
  max-height: 90vh;
  overflow-y: auto;
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-2, 0 12px 32px rgba(0, 0, 0, 0.18));
}

.qt-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--sp-3) var(--sp-4);
  border-bottom: 1px solid var(--border);
}

.qt-hd h3 {
  margin: 0;
  font-size: var(--fs-h3);
  font-weight: 600;
}

.qt-body,
.qt-success {
  padding: var(--sp-4);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.qt-success-title {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--success-strong, var(--text-1));
}

.qt-warning {
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  border: 1px solid var(--warning-border);
  background: var(--warning-bg);
  color: var(--warning-text);
  font-size: var(--fs-sm);
}

.qt-error {
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  background: var(--error-bg);
  color: var(--error-text);
  font-size: var(--fs-sm);
}

.qt-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-3);
}

.qt-grid-3 {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}

.qt-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.qt-field-err {
  color: var(--error-text);
  font-size: var(--fs-xs);
}

.qt-actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-2);
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}

@media (max-width: 560px) {
  .qt-grid,
  .qt-grid-3 {
    grid-template-columns: 1fr;
  }
}
</style>
