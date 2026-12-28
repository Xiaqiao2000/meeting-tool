<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import SprintDailyTaskList from '@/components/SprintDailyTaskList.vue'
import SprintDragBuilderModal from '@/components/SprintDragBuilderModal.vue'
import SprintGanttChart from '@/components/SprintGanttChart.vue'
import SprintTaskEditModal from '@/components/SprintTaskEditModal.vue'
import { api, ApiError } from '@/api/client'
import type {
  Project,
  SprintBoardResponse,
  SprintCandidate,
  SprintTaskItem,
  Todo
} from '@/api/types'
import { useAppStore } from '@/stores/app'
import { confirmLinkedCompletion } from '@/stores/jiraCompletion'
import { formatTargetDelta, riskMeta } from '@/utils/sprintGantt'

const props = defineProps<{
  projectId: number
  project: Project
}>()

const emit = defineEmits<{
  (e: 'updated'): void
}>()

const store = useAppStore()

const loading = ref(true)
const errorMsg = ref('')
const board = ref<SprintBoardResponse | null>(null)
const viewMode = ref<'gantt' | 'daily'>('gantt')
const onlyRisk = ref(false)
const showYesterdayDone = ref(false)
const showAllScopeTemp = ref(false)
const quickFocus = ref('') // "" | "<groupId>" | "<groupId>:short|long"

const targetDateDraft = ref('')
const builderOpen = ref(false)
const savingMeta = ref(false)
const editingRisk = ref(false)
const riskVersion = ref<number | null>(null)
const riskDraft = ref('')

const busyIds = reactive(new Set<string>())
const editingItem = ref<SprintTaskItem | null>(null)
const editModalOpen = ref(false)

let reqSeq = 0

async function loadPanel(silent = false) {
  const seq = ++reqSeq
  if (!silent) loading.value = true
  errorMsg.value = ''
  try {
    const res = await api.getSprintBoard(props.projectId, { allScope: showAllScopeTemp.value })
    if (seq !== reqSeq) return
    board.value = res
    const sp = res.projects[0]
    if (sp) {
      targetDateDraft.value = sp.sprint_target_date || ''
    }
  } catch (err) {
    if (seq !== reqSeq) return
    errorMsg.value = err instanceof Error && err.message ? err.message : '加载项目甘特冲刺数据失败'
  } finally {
    if (seq === reqSeq) loading.value = false
  }
}

const sprintProject = computed(() => board.value?.projects[0] || null)
const panelReady = computed(() => sprintProject.value?.id === props.projectId && !loading.value && !errorMsg.value)
const scopeUnitLabel = computed(() => (sprintProject.value?.group_kind === 'events' ? '子事件/阶段' : '里程碑/待办'))

// Adapt single SprintProject to SprintCandidate[] so the exact same Drag-and-Drop Builder works inside a single project!
const singleCandidateList = computed<SprintCandidate[]>(() => {
  const sp = sprintProject.value
  if (!sp) return []
  return [
    {
      id: sp.id,
      name: sp.name,
      group_id: sp.group_id,
      group_name: sp.group_name,
      group_kind: sp.group_kind,
      status: sp.status,
      start_date: sp.start_date,
      end_date: sp.end_date,
      sprint_active: sp.sprint_active,
      sprint_target_date: sp.sprint_target_date,
      sprint_scope: sp.sprint_scope || {},
      scope_options: sp.scope_options || [],
      reporter: sp.reporter,
      reporter_name: sp.reporter_name,
      can_manage: sp.can_manage,
      version: sp.version
    }
  ]
})

const focusOptions = computed(() => {
  const sp = sprintProject.value
  if (!sp) return []
  const list: Array<{ value: string; label: string }> = []
  for (const g of sp.groups) {
    list.push({
      value: g.id,
      label: `${g.jira_key ? `${g.jira_key} · ` : ''}${g.title}（未完${g.stats.open}）`
    })
    if (g.kind === 'event') {
      const sItems = g.items.filter((i) => i.plan === 'short')
      const lItems = g.items.filter((i) => i.plan === 'long')
      if (sItems.length > 0) {
        list.push({
          value: `${g.id}:short`,
          label: `　├ ◆ 短期整改里程碑（${sItems.filter((i) => !i.done).length}/${sItems.length}未完）`
        })
      }
      if (lItems.length > 0) {
        list.push({
          value: `${g.id}:long`,
          label: `　└ ◆ 长期整改里程碑（${lItems.filter((i) => !i.done).length}/${lItems.length}未完）`
        })
      }
    }
  }
  return list
})

const displayProject = computed(() => {
  const sp = sprintProject.value
  if (!sp) return null
  if (!quickFocus.value) return sp
  const [targetGid, targetPlan] = quickFocus.value.split(':')
  const groups = sp.groups
    .filter((g) => g.id === targetGid)
    .map((g) => {
      if (!targetPlan) return g
      return { ...g, items: g.items.filter((i) => i.plan === targetPlan) }
    })
  return { ...sp, groups }
})

const allItems = computed(() => {
  const sp = displayProject.value
  if (!sp) return []
  const rows: SprintTaskItem[] = []
  for (const g of sp.groups) rows.push(...g.items)
  return rows
})

const targetDateChanged = computed(() => {
  const sp = sprintProject.value
  if (!sp) return false
  return (targetDateDraft.value || '') !== (sp.sprint_target_date || '')
})

async function toggleSprintActive() {
  const sp = sprintProject.value
  if (!sp || !sp.can_manage || savingMeta.value) return
  savingMeta.value = true
  try {
    const next = !sp.sprint_active
    await api.updateProject(sp.id, {
      version: sp.version,
      sprint_active: next,
      sprint_target_date: targetDateDraft.value || null
    })
    store.emitLiveSync('project', { projectId: sp.id })
    store.toast(next ? '已将本项目加入全局冲刺作战室' : '已将本项目移出冲刺', 'success')
    await loadPanel(true)
    emit('updated')
  } catch (err) {
    store.notifyError(err, '更新冲刺状态失败')
    await loadPanel(true)
  } finally {
    savingMeta.value = false
  }
}

async function saveTargetDate() {
  const sp = sprintProject.value
  if (!sp || !sp.can_manage || savingMeta.value) return
  savingMeta.value = true
  try {
    await api.updateProject(sp.id, {
      version: sp.version,
      sprint_target_date: targetDateDraft.value || null
    })
    store.emitLiveSync('project', { projectId: sp.id })
    store.toast('已更新冲刺目标日', 'success')
    await loadPanel(true)
    emit('updated')
  } catch (err) {
    store.notifyError(err, '更新冲刺目标日失败')
    await loadPanel(true)
  } finally {
    savingMeta.value = false
  }
}

async function toggleAllScopeTemp() {
  showAllScopeTemp.value = !showAllScopeTemp.value
  quickFocus.value = ''
  await loadPanel(false)
}

function toggleRisk() {
  const sp = sprintProject.value
  if (savingMeta.value || !panelReady.value || !sp?.can_manage) return
  editingRisk.value = !editingRisk.value
  if (editingRisk.value) {
    riskVersion.value = sp.version
    riskDraft.value = sp.risk || ''
  }
}

async function saveRisk() {
  const sp = sprintProject.value
  if (!sp?.can_manage || savingMeta.value || !editingRisk.value || riskVersion.value !== sp.version) return
  savingMeta.value = true
  try {
    await api.updateProject(sp.id, {
      version: riskVersion.value,
      risk: riskDraft.value.trim()
    })
    store.emitLiveSync('project', { projectId: sp.id })
    store.toast('已保存项目风险与应对', 'success')
    editingRisk.value = false
    await loadPanel(true)
    emit('updated')
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      riskVersion.value = null
      await loadPanel()
    } else {
      store.notifyError(err, '保存风险说明失败')
    }
  } finally {
    savingMeta.value = false
  }
}

function openEditModal(item: SprintTaskItem) {
  if (!panelReady.value) return
  editingItem.value = item
  editModalOpen.value = true
}

async function handleQuickToggle(item: SprintTaskItem) {
  if (!item.can_toggle || busyIds.has(item.id)) return
  if (item.item_kind === 'todo' && !item.done && item.jira_key && !item.jira_gateway) {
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
    const ok = await confirmLinkedCompletion(todoLike, 'done', sprintProject.value)
    if (!ok) return
  }
  busyIds.add(item.id)
  try {
    if (item.item_kind === 'todo') {
      await api.updateTodo(item.raw_id, {
        version: item.version,
        status: item.done ? 'open' : 'done'
      })
      store.emitLiveSync('todo', { projectId: item.project_id })
    } else if (item.event_id) {
      await api.updateEventRemediationTask(item.project_id, item.event_id, item.raw_id, {
        version: item.version,
        done: !item.done
      })
      store.emitLiveSync('event', { projectId: item.project_id })
    }
    store.toast(item.done ? '已恢复为跟进中' : '已标记完成', 'success')
    await loadPanel(true)
    emit('updated')
  } catch (err) {
    store.notifyError(err, '更新任务状态失败')
    await loadPanel(true)
  } finally {
    busyIds.delete(item.id)
  }
}

function onTaskOrBuilderSaved() {
  showAllScopeTemp.value = false
  quickFocus.value = ''
  void loadPanel(true)
  emit('updated')
}

watch(
  () => props.projectId,
  () => {
    board.value = null
    editModalOpen.value = false
    editingItem.value = null
    editingRisk.value = false
    builderOpen.value = false
    showAllScopeTemp.value = false
    quickFocus.value = ''
    void loadPanel()
  }
)

let offSync: (() => void) | null = null
onMounted(() => {
  void loadPanel()
  offSync = store.onLiveSync((ev) => {
    if (
      (ev.kind === 'todo' || ev.kind === 'event' || ev.kind === 'project') &&
      (!ev.projectId || ev.projectId === props.projectId)
    ) {
      void loadPanel(true)
    }
  })
})

onBeforeUnmount(() => {
  if (offSync) offSync()
})
</script>

<template>
  <div class="psp-root">
    <div v-if="errorMsg" class="panel psp-error" role="alert">
      <span>{{ errorMsg }}</span>
      <button type="button" class="btn btn-sm" @click="loadPanel(false)">重试</button>
    </div>

    <div v-if="loading && !board" class="panel">
      <div class="skeleton" style="width: 40%; height: 1.4em" />
      <div class="skeleton" style="width: 88%" />
      <div class="skeleton" style="width: 72%" />
    </div>

    <template v-else-if="board && sprintProject && displayProject">
      <!-- Top Control Card -->
      <div class="panel psp-bar">
        <div class="psp-bar-left">
          <span
            class="psp-status-pill"
            :class="sprintProject.sprint_active ? 'is-on' : 'is-off'"
          >
            {{ sprintProject.sprint_active ? '● 冲刺中' : '○ 未开启冲刺' }}
          </span>
          <span
            class="psp-risk-pill"
            :style="{
              color: riskMeta(sprintProject.project_risk).color,
              backgroundColor: riskMeta(sprintProject.project_risk).bg,
              borderColor: riskMeta(sprintProject.project_risk).border
            }"
          >
            {{ riskMeta(sprintProject.project_risk).label }}
          </span>
          <span class="t-xs t-2 t-num">
            高风险 {{ sprintProject.stats.red }} · 阻塞 {{ sprintProject.stats.orange }} · 临期
            {{ sprintProject.stats.yellow }} · 完成率 {{ sprintProject.stats.completion_pct }}%
          </span>
          <span
            v-if="sprintProject.target_date"
            class="psp-target-badge t-num"
            :class="{ 'is-overdue': (sprintProject.days_to_target ?? 0) < 0 }"
          >
            目标日 {{ sprintProject.target_date }}（{{ formatTargetDelta(sprintProject.days_to_target) }}）
          </span>
        </div>

        <div class="psp-bar-right">
          <template v-if="sprintProject.can_manage && !sprintProject.archived">
            <button
              v-if="sprintProject.scope_total_count > 0"
              type="button"
              class="btn btn-sm"
              :class="{ 'btn-scope-active': sprintProject.scope_selected_count > 0 }"
              :disabled="!panelReady || savingMeta"
              @click="builderOpen = true"
            >
              ⇄
              {{
                sprintProject.scope_selected_count > 0
                  ? `拖拽编排范围（已选 ${sprintProject.scope_selected_count} 项）`
                  : `拖拽编排${scopeUnitLabel}`
              }}
            </button>
            <label class="psp-date-field">
              <span class="t-xs t-3">目标日</span>
              <input
                v-model="targetDateDraft"
                type="date"
                class="input psp-date-input"
                :disabled="savingMeta"
              />
            </label>
            <button
              v-if="targetDateChanged"
              type="button"
              class="btn btn-sm btn-primary"
              :disabled="savingMeta"
              @click="saveTargetDate"
            >
              保存目标日
            </button>
            <button
              type="button"
              class="btn btn-sm"
              :class="sprintProject.sprint_active ? 'btn-danger-outline' : 'btn-primary'"
              :disabled="savingMeta"
              @click="toggleSprintActive"
            >
              {{ sprintProject.sprint_active ? '移出冲刺' : '+ 开启冲刺' }}
            </button>
          </template>
          <RouterLink to="/sprints" class="btn btn-sm">
            全局项目冲刺 →
          </RouterLink>
        </div>
      </div>

      <!-- View Switch & Instant Sub-Event/Milestone Filter Bar -->
      <div class="psp-subbar">
        <div class="psp-seg">
          <button
            type="button"
            class="btn btn-sm"
            :class="{ 'btn-primary': viewMode === 'gantt' }"
            @click="viewMode = 'gantt'"
          >
            风险甘特图
          </button>
          <button
            type="button"
            class="btn btn-sm"
            :class="{ 'btn-primary': viewMode === 'daily' }"
            @click="viewMode = 'daily'"
          >
            每日速过清单
          </button>
          <select
            v-if="focusOptions.length > 0"
            v-model="quickFocus"
            class="input psp-group-select"
            :title="`快速聚焦单个${scopeUnitLabel}`"
          >
            <option value="">全部当前范围 ({{ sprintProject.groups.length }})</option>
            <option v-for="opt in focusOptions" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
          <button
            v-if="sprintProject.scope_selected_count > 0 || sprintProject.scope_filtered || sprintProject.scope_stale"
            type="button"
            class="btn btn-sm"
            @click="toggleAllScopeTemp"
          >
            {{ showAllScopeTemp ? '切回已编排冲刺范围' : '临时查看全部范围' }}
          </button>
          <button
            type="button"
            class="btn btn-sm"
            :class="{ 'btn-risk-active': onlyRisk }"
            @click="onlyRisk = !onlyRisk"
          >
            {{ onlyRisk ? '✓ 仅看风险项' : '仅看风险项' }}
          </button>
          <label v-if="viewMode === 'daily'" class="psp-check-lbl">
            <input v-model="showYesterdayDone" type="checkbox" />
            <span>展开昨/今日已完成</span>
          </label>
        </div>

        <div class="psp-subbar-right">
          <button
            v-if="sprintProject.can_manage"
            type="button"
            class="btn btn-sm"
            :disabled="!panelReady || savingMeta"
            @click="toggleRisk"
          >
            {{ editingRisk ? '收起风险编辑' : '编辑风险与应对' }}
          </button>
          <button type="button" class="btn btn-sm" @click="loadPanel(false)">刷新</button>
        </div>
      </div>

      <!-- Inline Project Risk Editor / Display -->
      <div v-if="editingRisk" class="panel psp-risk-edit">
        <span v-if="riskVersion !== sprintProject.version || !sprintProject.can_manage" role="alert">
          项目或权限已变化，本次修改未保存。请保留所需内容，关闭后重新编辑。
        </span>
        <textarea
          v-model="riskDraft"
          class="input"
          rows="2"
          placeholder="记录本项目冲刺风险、依赖阻塞与应对方案..."
        />
        <div class="psp-risk-actions">
          <button type="button" class="btn btn-sm" :disabled="savingMeta" @click="editingRisk = false">取消</button>
          <button
            type="button"
            class="btn btn-sm btn-primary"
            :disabled="savingMeta || !sprintProject.can_manage || riskVersion !== sprintProject.version"
            @click="saveRisk"
          >
            {{ savingMeta ? '保存中...' : '保存风险说明' }}
          </button>
        </div>
      </div>
      <div v-else-if="sprintProject.risk" class="info-risk psp-risk-banner">
        <span class="t-xs">⚠ 风险与应对：</span>
        <span>{{ sprintProject.risk }}</span>
      </div>

      <div v-if="sprintProject.scope_stale && !showAllScopeTemp" class="info-risk psp-risk-banner">
        <span class="t-xs">⚠ 原编排的子事件/里程碑或待办已删除，当前范围为空。可点「临时查看全部范围」或「⇄ 拖拽编排」重新配置。</span>
      </div>

      <!-- Gantt or Daily View -->
      <div v-if="viewMode === 'gantt'" class="panel psp-content-panel">
        <SprintGanttChart
          :projects="[displayProject]"
          :today="board.today"
          :single-project="true"
          :only-risk="onlyRisk"
          :busy-ids="busyIds"
          @edit-item="openEditModal"
          @quick-toggle="handleQuickToggle"
        />
      </div>
      <div v-else class="panel psp-content-panel">
        <SprintDailyTaskList
          :items="allItems"
          :only-risk="onlyRisk"
          :show-yesterday-done="showYesterdayDone"
          :busy-ids="busyIds"
          @quick-toggle="handleQuickToggle"
          @edit-item="openEditModal"
        />
      </div>
    </template>

    <SprintTaskEditModal
      :open="editModalOpen"
      :item="editingItem"
      :project="sprintProject"
      :today="board?.today || ''"
      @close="editModalOpen = false"
      @conflict="loadPanel()"
      @saved="onTaskOrBuilderSaved"
    />

    <!-- Reuse exact same Drag-and-Drop Builder scoped to this single project! -->
    <SprintDragBuilderModal
      :open="builderOpen"
      :candidates="singleCandidateList"
      :focus-project-id="projectId"
      :single-project-mode="true"
      @close="builderOpen = false"
      @conflict="loadPanel()"
      @saved="onTaskOrBuilderSaved"
    />
  </div>
</template>

<style scoped>
.psp-root {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.psp-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: var(--error-bg);
  border-color: var(--error-border);
  color: var(--error-text);
}

.psp-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 12px 14px;
}

.psp-bar-left,
.psp-bar-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.psp-status-pill {
  font-size: var(--fs-xs);
  font-weight: 600;
  padding: 2px 10px;
  border-radius: var(--radius-full);
}

.psp-status-pill.is-on {
  background: #f6ffed;
  border: 1px solid #b7eb8f;
  color: #237804;
}

.psp-status-pill.is-off {
  background: var(--border-2);
  border: 1px solid var(--border);
  color: var(--text-2);
}

.psp-risk-pill {
  font-size: var(--fs-xs);
  font-weight: 600;
  padding: 2px 8px;
  border-radius: var(--radius-full);
  border: 1px solid transparent;
}

.psp-target-badge {
  font-size: var(--fs-xs);
  padding: 2px 8px;
  border-radius: var(--radius-full);
  background: var(--primary-bg);
  color: var(--primary-active);
}

.psp-target-badge.is-overdue {
  background: var(--error-bg);
  color: var(--error-text);
  font-weight: 600;
}

.btn-scope-active {
  background: #f0f5ff;
  border-color: #91caff;
  color: #0958d9;
  font-weight: 600;
}

.psp-date-field {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.psp-date-input {
  width: 142px;
  padding: 4px 8px;
}

.psp-subbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.psp-seg,
.psp-subbar-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.psp-group-select {
  max-width: 280px;
  padding: 4px 8px;
}

.psp-check-lbl {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: var(--fs-xs);
  color: var(--text-2);
  cursor: pointer;
}

.btn-risk-active {
  background: #fff2f0;
  border-color: #ff4d4f;
  color: #cf1322;
  font-weight: 600;
}

.btn-danger-outline {
  background: #fff2f0;
  border-color: #ffccc7;
  color: #cf1322;
}

.psp-risk-edit {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.psp-risk-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.psp-risk-banner {
  margin: 0;
}

.psp-content-panel {
  padding: 12px;
}
</style>
