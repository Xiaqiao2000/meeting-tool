<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import ProgressBar from '@/components/ProgressBar.vue'
import SprintDailyTaskList from '@/components/SprintDailyTaskList.vue'
import SprintDragBuilderModal from '@/components/SprintDragBuilderModal.vue'
import SprintGanttChart from '@/components/SprintGanttChart.vue'
import SprintTaskEditModal from '@/components/SprintTaskEditModal.vue'
import { api, ApiError } from '@/api/client'
import type {
  SprintBoardResponse,
  SprintProject,
  SprintTaskItem,
  Todo
} from '@/api/types'
import { useAppStore } from '@/stores/app'
import { confirmLinkedCompletion } from '@/stores/jiraCompletion'
import { formatTargetDelta, groupItemsByPersonDedup, riskMeta } from '@/utils/sprintGantt'

const store = useAppStore()

const loading = ref(true)
const errorMsg = ref('')
const board = ref<SprintBoardResponse | null>(null)
const boardReady = computed(() => !!board.value && !loading.value && !errorMsg.value)
const activeTab = ref<'daily' | 'gantt'>('daily')
const dailyGroupBy = ref<'project' | 'person'>('project')
const onlyRisk = ref(false)
const showYesterdayDone = ref(false)
const searchKeyword = ref('')
const quickFocusGroup = ref('') // "" | "p:<pid>" | "g:<pid>:<gid>" | "gp:<pid>:<gid>:short|long"
const quickKindFilter = ref<'all' | 'todo' | 'short_remediation' | 'long_remediation'>('all')
const presenting = ref(false)
const overloadDrawerOpen = ref(false)

const busyIds = reactive(new Set<string>())
const editingItem = ref<SprintTaskItem | null>(null)
const editModalOpen = ref(false)

// Inline Project Risk editing state
const editingRiskProjectId = ref<number | null>(null)
const riskVersion = ref<number | null>(null)
const riskDraft = ref('')
const savingRisk = ref(false)

// Drag-and-drop Sprint Panel Builder modal
const builderOpen = ref(false)
const builderFocusProjectId = ref<number | null>(null)

let reqSeq = 0

async function loadBoard(silent = false) {
  const seq = ++reqSeq
  if (!silent) loading.value = true
  errorMsg.value = ''
  try {
    const res = await api.getSprintBoard()
    if (seq !== reqSeq) return
    board.value = res
  } catch (err) {
    if (seq !== reqSeq) return
    errorMsg.value = err instanceof Error && err.message ? err.message : '加载项目冲刺数据失败'
  } finally {
    if (seq === reqSeq) loading.value = false
  }
}

const allProjects = computed(() => board.value?.projects || [])

// Quick focus options: Project -> Sub-Event / Milestone -> Sub-Event Short/Long Milestone Stage
const focusOptions = computed(() => {
  const list: Array<{ value: string; label: string }> = []
  for (const p of allProjects.value) {
    list.push({
      value: `p:${p.id}`,
      label: `【${p.group_kind === 'events' ? '事件项目' : '项目'}】${p.name}`
    })
    for (const g of p.groups) {
      const prefix = g.kind === 'event' ? (g.jira_key ? `${g.jira_key} ` : '事件 ') : '里程碑 '
      list.push({
        value: `g:${p.id}:${g.id}`,
        label: `　└ ${prefix}${g.title} (${g.stats.open}未完${g.stats.overdue > 0 ? `/逾${g.stats.overdue}` : ''})`
      })
      if (g.kind === 'event') {
        const shortItems = g.items.filter((i) => i.plan === 'short')
        const longItems = g.items.filter((i) => i.plan === 'long')
        if (shortItems.length > 0) {
          const sOpen = shortItems.filter((i) => !i.done).length
          list.push({
            value: `gp:${p.id}:${g.id}:short`,
            label: `　　├ ◆ 短期整改里程碑 (${sOpen}/${shortItems.length}未完)`
          })
        }
        if (longItems.length > 0) {
          const lOpen = longItems.filter((i) => !i.done).length
          list.push({
            value: `gp:${p.id}:${g.id}:long`,
            label: `　　└ ◆ 长期整改里程碑 (${lOpen}/${longItems.length}未完)`
          })
        }
      }
    }
  }
  return list
})

const filteredProjects = computed(() => {
  const kw = searchKeyword.value.trim().toLowerCase()
  const focus = quickFocusGroup.value
  const kind = quickKindFilter.value

  return allProjects.value
    .map((p) => {
      if (focus.startsWith('p:') && focus !== `p:${p.id}`) return null
      if (focus.startsWith('g:') && !focus.startsWith(`g:${p.id}:`)) return null
      if (focus.startsWith('gp:') && !focus.startsWith(`gp:${p.id}:`)) return null

      const projectMatchedKw = !kw || p.name.toLowerCase().includes(kw) || p.group_name.toLowerCase().includes(kw)

      const groups = p.groups
        .map((g) => {
          if (focus.startsWith('g:') && focus !== `g:${p.id}:${g.id}`) return null
          let forcedPlan: 'short' | 'long' | null = null
          if (focus.startsWith('gp:')) {
            const prefix = `gp:${p.id}:${g.id}:`
            if (!focus.startsWith(prefix)) return null
            forcedPlan = focus.slice(prefix.length) as 'short' | 'long'
          }
          const groupMatchedKw =
            projectMatchedKw ||
            g.title.toLowerCase().includes(kw) ||
            (g.jira_key || '').toLowerCase().includes(kw)
          const items = g.items.filter((i) => {
            if (forcedPlan && i.plan !== forcedPlan) return false
            if (kind !== 'all' && i.item_kind !== kind) return false
            if (groupMatchedKw) return true
            return `${i.title} ${i.assignee_name} ${i.assignee} ${i.jira_key || ''}`.toLowerCase().includes(kw)
          })
          if (items.length === 0 && (forcedPlan || kind !== 'all' || !groupMatchedKw)) return null
          return { ...g, items }
        })
        .filter((g): g is NonNullable<typeof g> => g !== null)

      if (groups.length === 0 && (focus || kind !== 'all' || !projectMatchedKw)) return null
      return { ...p, groups }
    })
    .filter((p): p is SprintProject => p !== null)
})

const personGroups = computed(() =>
  groupItemsByPersonDedup(filteredProjects.value, {
    onlyRisk: onlyRisk.value,
    keyword: searchKeyword.value,
    includeDone: showYesterdayDone.value
  })
)

const overloadedPeople = computed(() =>
  (board.value?.person_loads || []).filter((p) => p.overloaded)
)

const editingProject = computed(() => {
  const item = editingItem.value
  if (!item) return null
  return allProjects.value.find((p) => p.id === item.project_id) || null
})

watch(focusOptions, (opts) => {
  if (quickFocusGroup.value && !opts.some((o) => o.value === quickFocusGroup.value)) {
    quickFocusGroup.value = ''
  }
})

function openBuilder(focusProjectId: number | null = null) {
  if (!boardReady.value) return
  builderFocusProjectId.value = focusProjectId
  builderOpen.value = true
}

function projectAllItems(project: SprintProject): SprintTaskItem[] {
  const list: SprintTaskItem[] = []
  for (const g of project.groups) {
    list.push(...g.items)
  }
  return list
}

function openEditModal(item: SprintTaskItem) {
  if (!boardReady.value) return
  editingItem.value = item
  editModalOpen.value = true
}

async function handleQuickToggle(item: SprintTaskItem) {
  if (!item.can_toggle || busyIds.has(item.id)) return
  if (item.item_kind === 'todo' && !item.done && item.jira_key && !item.jira_gateway) {
    const proj = allProjects.value.find((p) => p.id === item.project_id) || null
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
    const ok = await confirmLinkedCompletion(todoLike, 'done', proj)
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
    await loadBoard(true)
  } catch (err) {
    store.notifyError(err, '更新任务状态失败')
    await loadBoard(true)
  } finally {
    busyIds.delete(item.id)
  }
}

function startEditRisk(project: SprintProject) {
  if (savingRisk.value || !project.can_manage) return
  if (editingRiskProjectId.value === project.id) {
    editingRiskProjectId.value = null
    return
  }
  if (!boardReady.value) return
  editingRiskProjectId.value = project.id
  riskVersion.value = project.version
  riskDraft.value = project.risk || ''
}

async function saveProjectRisk(project: SprintProject) {
  if (savingRisk.value || !project.can_manage || editingRiskProjectId.value !== project.id ||
      riskVersion.value !== project.version) return
  savingRisk.value = true
  try {
    await api.updateProject(project.id, {
      version: riskVersion.value,
      risk: riskDraft.value.trim()
    })
    store.emitLiveSync('project', { projectId: project.id })
    store.toast('已保存项目风险与应对', 'success')
    editingRiskProjectId.value = null
    await loadBoard(true)
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      riskVersion.value = null
      await loadBoard()
    } else {
      store.notifyError(err, '保存风险说明失败')
    }
  } finally {
    savingRisk.value = false
  }
}

function togglePresentation() {
  presenting.value = !presenting.value
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && presenting.value && !editModalOpen.value && !builderOpen.value) {
    presenting.value = false
  }
}

let offSync: (() => void) | null = null

onMounted(() => {
  void loadBoard()
  window.addEventListener('keydown', onKeydown)
  offSync = store.onLiveSync((ev) => {
    if (ev.kind === 'project' || ev.kind === 'todo' || ev.kind === 'event') {
      void loadBoard(true)
    }
  })
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  if (offSync) offSync()
})
</script>

<template>
  <div class="swr-page" :class="{ 'is-presenting': presenting }">
    <!-- Top Header -->
    <div class="swr-header">
      <div class="swr-header-left">
        <h1 class="t-h1 swr-title">项目冲刺</h1>
        <span v-if="board" class="swr-today-tag t-num">北京时间 {{ board.today }}</span>
        <span class="t-xs t-3">拖拉拽编排 · 支持整项目 / 子事件 / 短期·长期里程碑 / 单条待办</span>
      </div>
      <div class="swr-header-actions">
        <button type="button" class="btn btn-primary btn-sm" :disabled="!boardReady" @click="openBuilder(null)">
          ⇄ 拖拽编排冲刺面板
        </button>
        <button
          type="button"
          class="btn btn-sm"
          :class="{ 'btn-risk-active': onlyRisk }"
          @click="onlyRisk = !onlyRisk"
        >
          {{ onlyRisk ? '✓ 仅看风险项' : '仅看风险项' }}
        </button>
        <button type="button" class="btn btn-sm" @click="togglePresentation">
          {{ presenting ? '退出投屏 (Esc)' : '全屏投屏' }}
        </button>
        <button type="button" class="btn btn-sm" :disabled="loading" @click="loadBoard(false)">
          刷新
        </button>
      </div>
    </div>

    <div v-if="errorMsg" class="panel swr-error" role="alert">
      <span>{{ errorMsg }}</span>
      <button type="button" class="btn btn-sm" @click="loadBoard(false)">重试</button>
    </div>

    <!-- Loading skeleton -->
    <div v-if="loading && !board" class="panel">
      <div class="skeleton" style="width: 35%; height: 1.5em" />
      <div class="skeleton" style="width: 90%" />
      <div class="skeleton" style="width: 75%" />
    </div>

    <template v-else-if="board">
      <!-- KPI Summary Strip -->
      <div class="swr-kpi-grid">
        <div class="swr-kpi-card">
          <div class="swr-kpi-lbl">冲刺项目</div>
          <div class="swr-kpi-val t-num">
            <strong>{{ board.summary.sprint_project_count }}</strong>
            <span class="swr-kpi-sub">个（风险 {{ board.summary.at_risk_projects }}）</span>
          </div>
        </div>
        <button
          type="button"
          class="swr-kpi-card swr-kpi-btn kpi-red"
          :class="{ 'is-active': onlyRisk }"
          @click="onlyRisk = !onlyRisk"
        >
          <div class="swr-kpi-lbl">🔴 高风险 / 逾期</div>
          <div class="swr-kpi-val t-num">
            <strong>{{ board.summary.red }}</strong>
            <span class="swr-kpi-sub">其中逾期 {{ board.summary.overdue }}</span>
          </div>
        </button>
        <button
          type="button"
          class="swr-kpi-card swr-kpi-btn kpi-orange"
          @click="onlyRisk = true"
        >
          <div class="swr-kpi-lbl">🟠 阻塞卡点</div>
          <div class="swr-kpi-val t-num">
            <strong>{{ board.summary.orange }}</strong>
            <span class="swr-kpi-sub">项待协调</span>
          </div>
        </button>
        <div class="swr-kpi-card kpi-yellow">
          <div class="swr-kpi-lbl">🟡 临期 / 滞后</div>
          <div class="swr-kpi-val t-num">
            <strong>{{ board.summary.yellow }}</strong>
            <span class="swr-kpi-sub">含 2 天内到期</span>
          </div>
        </div>
        <button
          type="button"
          class="swr-kpi-card swr-kpi-btn kpi-load"
          @click="overloadDrawerOpen = !overloadDrawerOpen"
        >
          <div class="swr-kpi-lbl">⚡ 人力并行过载</div>
          <div class="swr-kpi-val t-num">
            <strong>{{ board.summary.overloaded_people }}</strong>
            <span class="swr-kpi-sub">人（近3天 ≥{{ board.summary.overload_threshold }}项）</span>
          </div>
        </button>
      </div>

      <!-- Collapsible Overload Strip -->
      <div v-if="overloadDrawerOpen || overloadedPeople.length > 0" class="swr-overload-strip">
        <span class="swr-ol-label">近 3 天高负荷跟进人（已按共享事件去重）：</span>
        <template v-if="overloadedPeople.length > 0">
          <button
            v-for="pl in overloadedPeople"
            :key="pl.assignee"
            type="button"
            class="swr-ol-chip"
            @click="activeTab = 'daily'; dailyGroupBy = 'person'; searchKeyword = pl.assignee_name"
          >
            <span>⚡ {{ pl.assignee_name }}</span>
            <span class="t-num">并行 {{ pl.active_3d_count }} 项</span>
            <span v-if="pl.overdue_count > 0" class="swr-ol-red">逾期 {{ pl.overdue_count }}</span>
          </button>
        </template>
        <span v-else class="t-xs t-3">当前无人超过近 3 天并行 {{ board.summary.overload_threshold }} 项阈值。</span>
      </div>

      <!-- Empty State when no sprint projects -->
      <div v-if="allProjects.length === 0" class="panel swr-empty-card">
        <div class="swr-empty-title">通过拖拉拽快速组建今日冲刺面板</div>
        <p class="t-sm t-2">
          打开双栏拖拽工作台，可自由拖入整项目、单个子事件、子事件的「短期/长期整改里程碑」、普通项目里程碑或单条重点待办，立即生成每日任务清单与 4 色风险甘特图。
        </p>
        <button type="button" class="btn btn-primary" @click="openBuilder(null)">
          ⇄ 打开拖拽编排工作台
        </button>
      </div>

      <!-- Main Tabs & Views -->
      <template v-else>
        <div class="swr-view-bar">
          <div class="tabs swr-tabs" role="tablist">
            <button
              type="button"
              role="tab"
              class="tab"
              :class="{ active: activeTab === 'daily' }"
              :aria-selected="activeTab === 'daily'"
              @click="activeTab = 'daily'"
            >
              每日任务清单
            </button>
            <button
              type="button"
              role="tab"
              class="tab"
              :class="{ active: activeTab === 'gantt' }"
              :aria-selected="activeTab === 'gantt'"
              @click="activeTab = 'gantt'"
            >
              风险甘特图
            </button>
          </div>

          <div class="swr-filters">
            <div v-if="activeTab === 'daily'" class="swr-seg">
              <button
                type="button"
                class="btn btn-sm"
                :class="{ 'btn-primary': dailyGroupBy === 'project' }"
                @click="dailyGroupBy = 'project'"
              >
                按项目
              </button>
              <button
                type="button"
                class="btn btn-sm"
                :class="{ 'btn-primary': dailyGroupBy === 'person' }"
                @click="dailyGroupBy = 'person'"
              >
                按人（去重）
              </button>
            </div>
            <select
              v-model="quickFocusGroup"
              class="input swr-focus-select"
              title="快速定位项目 / 子事件 / 子事件短期·长期里程碑 / 普通里程碑"
            >
              <option value="">全部冲刺范围</option>
              <option v-for="opt in focusOptions" :key="opt.value" :value="opt.value">
                {{ opt.label }}
              </option>
            </select>
            <select
              v-model="quickKindFilter"
              class="input swr-kind-select"
              title="按待办/整改类型筛选"
            >
              <option value="all">全部类型</option>
              <option value="todo">普通待办</option>
              <option value="short_remediation">短期整改</option>
              <option value="long_remediation">长期整改</option>
            </select>
            <label v-if="activeTab === 'daily'" class="swr-check-label">
              <input v-model="showYesterdayDone" type="checkbox" />
              <span>展开昨/今日已完成</span>
            </label>
            <input
              v-model="searchKeyword"
              type="search"
              class="input swr-search"
              placeholder="搜任务 / 事件 / 里程碑 / 负责人..."
            />
          </div>
        </div>

        <!-- Tab 1: Daily Fast-Pass -->
        <div v-if="activeTab === 'daily'" class="swr-daily-wrap">
          <!-- Mode A: Group by Project -->
          <template v-if="dailyGroupBy === 'project'">
            <div v-if="filteredProjects.length === 0" class="panel swr-empty-inline">
              当前筛选条件下没有匹配的冲刺项目或任务。
            </div>

            <section
              v-for="project in filteredProjects"
              :key="project.id"
              class="panel swr-proj-card"
            >
              <div class="swr-proj-hd">
                <div class="swr-proj-hd-left">
                  <span
                    class="swr-proj-badge"
                    :style="{
                      color: riskMeta(project.project_risk).color,
                      backgroundColor: riskMeta(project.project_risk).bg,
                      borderColor: riskMeta(project.project_risk).border
                    }"
                  >
                    {{ riskMeta(project.project_risk).shortLabel }}
                  </span>
                  <RouterLink
                    :to="`/projects/${project.id}?tab=sprint&from=/sprints`"
                    class="swr-proj-link"
                  >
                    {{ project.name }}
                  </RouterLink>
                  <span v-if="project.group_kind === 'events'" class="tag tag-processing">事件维护</span>
                  <span class="tag">{{ project.group_name }}</span>
                  <span
                    v-if="project.scope_filtered"
                    class="swr-scope-pill"
                    title="已按细粒度编排过滤，点击右侧拖拽编排可随时增减"
                  >
                    精简编排 · {{ project.scope_selected_count }} 项
                  </span>
                  <span
                    v-if="project.target_date"
                    class="swr-target-chip t-num"
                    :class="{ 'is-overdue': (project.days_to_target ?? 0) < 0 }"
                  >
                    目标 {{ project.target_date }} · {{ formatTargetDelta(project.days_to_target) }}
                  </span>
                </div>

                <div class="swr-proj-hd-right">
                  <div class="swr-proj-progress">
                    <span class="t-xs t-3 t-num">{{ project.stats.done }}/{{ project.stats.total }}</span>
                    <ProgressBar :rate="project.stats.completion_pct" width="76px" />
                  </div>
                  <button
                    v-if="project.can_manage"
                    type="button"
                    class="btn btn-sm"
                    :disabled="!boardReady"
                    @click="openBuilder(project.id)"
                  >
                    ⇄ 编排范围
                  </button>
                  <button
                    v-if="project.can_manage"
                    type="button"
                    class="btn btn-sm"
                    :disabled="savingRisk || !boardReady"
                    @click="startEditRisk(project)"
                  >
                    {{ editingRiskProjectId === project.id ? '收起风险编辑' : '风险与应对' }}
                  </button>
                </div>
              </div>

              <!-- Current Risk Banner or Inline Editor -->
              <div v-if="editingRiskProjectId === project.id" class="swr-risk-editor">
                <span v-if="riskVersion !== project.version || !project.can_manage" role="alert">
                  项目或权限已变化，本次修改未保存。请保留所需内容，关闭后重新编辑。
                </span>
                <textarea
                  v-model="riskDraft"
                  class="input"
                  rows="2"
                  placeholder="记录该项目当前核心风险、依赖协调事项与应对计划..."
                />
                <div class="swr-risk-editor-actions">
                  <button type="button" class="btn btn-sm" :disabled="savingRisk" @click="editingRiskProjectId = null">
                    取消
                  </button>
                  <button
                    type="button"
                    class="btn btn-sm btn-primary"
                    :disabled="savingRisk || !project.can_manage || riskVersion !== project.version"
                    @click="saveProjectRisk(project)"
                  >
                    {{ savingRisk ? '保存中...' : '保存风险说明' }}
                  </button>
                </div>
              </div>
              <div v-else-if="project.risk" class="info-risk swr-risk-banner">
                <span class="t-xs">⚠ 风险与应对：</span>
                <span>{{ project.risk }}</span>
              </div>

              <div v-if="project.scope_stale" class="info-risk swr-risk-banner">
                <span class="t-xs">⚠ 原编排的子事件/里程碑或待办已删除，当前范围为空。请点右上角「⇄ 编排范围」重新勾选。</span>
              </div>

              <SprintDailyTaskList
                :items="projectAllItems(project)"
                :only-risk="onlyRisk"
                :show-yesterday-done="showYesterdayDone"
                :busy-ids="busyIds"
                @quick-toggle="handleQuickToggle"
                @edit-item="openEditModal"
              />
            </section>
          </template>

          <!-- Mode B: Group by Person (deduplicated across shared incidents) -->
          <template v-else>
            <div v-if="personGroups.length === 0" class="panel swr-empty-inline">
              当前筛选条件下暂无跟进人任务。
            </div>

            <section
              v-for="pg in personGroups"
              :key="pg.assignee"
              class="panel swr-person-card"
              :class="{ 'is-overloaded': pg.overloaded }"
            >
              <div class="swr-person-hd">
                <div class="swr-person-left">
                  <span class="swr-person-name">{{ pg.assignee_name }}</span>
                  <span class="t-xs t-3 t-num">{{ pg.assignee }}</span>
                  <span v-if="pg.overloaded" class="swr-ol-pill">
                    ⚡ 近 3 天并行 {{ pg.active_3d_count }} 项（过载预警）
                  </span>
                  <span v-else class="tag t-num">近 3 天并行 {{ pg.active_3d_count }} 项</span>
                </div>
                <div class="swr-person-stats t-xs t-num">
                  <span v-if="pg.overdue_count > 0" class="t-error">逾期 {{ pg.overdue_count }}</span>
                  <span v-if="pg.blocked_count > 0" class="swr-orange-txt">阻塞 {{ pg.blocked_count }}</span>
                  <span class="t-2">待办 {{ pg.items.length }} 项</span>
                </div>
              </div>

              <SprintDailyTaskList
                :items="pg.items"
                :show-project="true"
                :only-risk="onlyRisk"
                :show-yesterday-done="showYesterdayDone"
                :busy-ids="busyIds"
                @quick-toggle="handleQuickToggle"
                @edit-item="openEditModal"
              />
            </section>
          </template>
        </div>

        <!-- Tab 2: 4-Color Risk Gantt -->
        <div v-else class="panel swr-gantt-panel">
          <SprintGanttChart
            :projects="filteredProjects"
            :today="board.today"
            :only-risk="onlyRisk"
            :presenting="presenting"
            :busy-ids="busyIds"
            @edit-item="openEditModal"
            @quick-toggle="handleQuickToggle"
          />
        </div>
      </template>
    </template>

    <!-- Quick Edit Modal -->
    <SprintTaskEditModal
      :open="editModalOpen"
      :item="editingItem"
      :project="editingProject"
      :today="board?.today || ''"
      @close="editModalOpen = false"
      @conflict="loadBoard()"
      @saved="loadBoard(true)"
    />

    <!-- Dual-Pane Drag-and-Drop Sprint Panel Builder -->
    <SprintDragBuilderModal
      :open="builderOpen"
      :candidates="board?.candidates || []"
      :focus-project-id="builderFocusProjectId"
      @close="builderOpen = false"
      @conflict="loadBoard()"
      @saved="loadBoard(true)"
    />
  </div>
</template>

<style scoped>
.swr-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding-bottom: 48px;
}

.swr-page.is-presenting {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: 200;
  background: var(--bg-page);
  padding: 18px 24px;
  overflow-y: auto;
}

.swr-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
}

.swr-header-left {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 10px;
}

.swr-title {
  margin: 0;
}

.swr-today-tag {
  padding: 2px 8px;
  border-radius: var(--radius-full);
  background: var(--primary-bg);
  color: var(--primary-active);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.swr-header-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.btn-risk-active {
  background: #fff2f0;
  border-color: #ff4d4f;
  color: #cf1322;
  font-weight: 600;
}

.swr-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  color: var(--error-text);
  border-color: var(--error-border);
  background: var(--error-bg);
}

.swr-kpi-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
}

@media (max-width: 1024px) {
  .swr-kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.swr-kpi-card {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  text-align: left;
}

.swr-kpi-btn {
  cursor: pointer;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.swr-kpi-btn:hover {
  border-color: var(--primary);
  box-shadow: var(--shadow-1);
}

.swr-kpi-card.kpi-red.is-active {
  border-color: #ff4d4f;
  background: #fff2f0;
}

.swr-kpi-lbl {
  font-size: var(--fs-xs);
  color: var(--text-2);
  font-weight: 500;
}

.swr-kpi-val {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.swr-kpi-val strong {
  font-size: 22px;
  line-height: 1.2;
  color: var(--text-1);
}

.kpi-red strong { color: #cf1322; }
.kpi-orange strong { color: #d46b08; }
.kpi-yellow strong { color: #ad8b00; }
.kpi-load strong { color: #722ed1; }

.swr-kpi-sub {
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.swr-overload-strip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  border-radius: var(--radius);
  background: #fff2f0;
  border: 1px solid #ffccc7;
  font-size: var(--fs-xs);
}

.swr-ol-label {
  font-weight: 600;
  color: #cf1322;
}

.swr-ol-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border-radius: var(--radius-full);
  background: #ffffff;
  border: 1px solid #ffa39e;
  color: var(--text-1);
  font-size: var(--fs-xs);
  cursor: pointer;
}

.swr-ol-chip:hover {
  border-color: #cf1322;
}

.swr-ol-red {
  color: #cf1322;
  font-weight: 600;
}

.swr-empty-card {
  padding: 40px 24px;
  text-align: center;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
}

.swr-empty-title {
  font-size: var(--fs-h3);
  font-weight: 600;
  color: var(--text-1);
}

.swr-empty-inline {
  padding: 24px;
  text-align: center;
  color: var(--text-3);
}

.swr-view-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.swr-tabs {
  margin-bottom: 0;
}

.swr-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.swr-seg {
  display: inline-flex;
  gap: 4px;
}

.swr-focus-select {
  max-width: 260px;
  padding: 4px 8px;
}

.swr-kind-select {
  width: 112px;
  padding: 4px 8px;
}

.swr-check-label {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: var(--fs-xs);
  color: var(--text-2);
  cursor: pointer;
}

.swr-search {
  width: 210px;
}

.swr-daily-wrap {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.swr-proj-card,
.swr-person-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.swr-person-card.is-overloaded {
  border-color: #ffa39e;
}

.swr-proj-hd,
.swr-person-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.swr-proj-hd-left,
.swr-person-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.swr-proj-hd-right,
.swr-person-stats {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.swr-proj-badge {
  padding: 2px 8px;
  border-radius: var(--radius-full);
  border: 1px solid transparent;
  font-size: var(--fs-xs);
  font-weight: 600;
}

.swr-proj-link {
  font-size: var(--fs-h3);
  font-weight: 600;
  color: var(--text-1);
  text-decoration: none;
}

.swr-proj-link:hover {
  color: var(--primary);
  text-decoration: underline;
}

.swr-scope-pill {
  font-size: var(--fs-xs);
  padding: 2px 8px;
  border-radius: var(--radius-full);
  background: #f0f5ff;
  border: 1px solid #adc6ff;
  color: #1d39c4;
  font-weight: 600;
}

.swr-target-chip {
  font-size: var(--fs-xs);
  padding: 2px 8px;
  border-radius: var(--radius-full);
  background: var(--primary-bg);
  color: var(--primary-active);
}

.swr-target-chip.is-overdue {
  background: var(--error-bg);
  color: var(--error-text);
  font-weight: 600;
}

.swr-proj-progress {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.swr-risk-editor {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border);
}

.swr-risk-editor-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.swr-risk-banner {
  margin: 0;
}

.swr-person-name {
  font-size: var(--fs-h3);
  font-weight: 600;
  color: var(--text-1);
}

.swr-ol-pill {
  padding: 2px 8px;
  border-radius: var(--radius-full);
  background: #fff1f0;
  border: 1px solid #ffa39e;
  color: #cf1322;
  font-size: var(--fs-xs);
  font-weight: 600;
}

.swr-orange-txt {
  color: #d46b08;
  font-weight: 600;
}

.swr-gantt-panel {
  padding: 12px;
}
</style>
