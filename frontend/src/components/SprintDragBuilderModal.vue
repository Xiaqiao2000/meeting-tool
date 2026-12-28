<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import AppModal from '@/components/AppModal.vue'
import { api, ApiError } from '@/api/client'
import type {
  EventRemediationPlanType,
  SprintCandidate,
  SprintScopeOption,
  SprintScopePlanOption
} from '@/api/types'
import { useAppStore } from '@/stores/app'
import {
  addAllOverdueToDraft,
  diffDraftToPatches,
  dropPayloadIntoDraft,
  initDraftFromCandidates,
  removeChipFromDraft,
  reorderDraftProjects,
  type SprintDragPayload,
  type SprintPanelDraftEntry
} from '@/utils/sprintDragBuilder'

const props = withDefaults(
  defineProps<{
    open: boolean
    candidates: SprintCandidate[]
    focusProjectId?: number | null
    singleProjectMode?: boolean
  }>(),
  {
    focusProjectId: null,
    singleProjectMode: false
  }
)

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'saved'): void
  (e: 'conflict'): void
}>()

const store = useAppStore()

const search = ref('')
const kindFilter = ref<'all' | 'events' | 'standard' | 'overdue'>('all')
const draft = ref<SprintPanelDraftEntry[]>([])
const baseline = ref<SprintCandidate[]>([])
const conflict = ref('')
const saving = ref(false)

// Tree expansion states (Left resource panel)
const expandedProjects = reactive(new Set<number>())
const expandedGroups = reactive(new Set<string>()) // "e:<pid>:<eid>" or "m:<pid>:<mid>"
const expandedPlans = reactive(new Set<string>()) // "p:<pid>:<eid>:<short|long>"

// Drag state
const draggingSource = ref<SprintDragPayload | null>(null)
const draggingCardPid = ref<number | null>(null)
const dropZoneHot = ref(false)
const dropOverCardPid = ref<number | null>(null)

const candidateById = computed(() => {
  const map = new Map<number, SprintCandidate>()
  for (const c of baseline.value) map.set(c.id, c)
  return map
})

watch(
  () => props.open,
  (isOpen) => {
    // 基线与草稿同时建立，后台刷新不能单独替换版本号或增减待比较的项目。
    baseline.value = isOpen ? props.candidates.map(c => ({ ...c })) : []
    draft.value = initDraftFromCandidates(baseline.value)
    conflict.value = ''
    if (!isOpen) return
    expandedProjects.clear()
    expandedGroups.clear()
    expandedPlans.clear()
    if (props.focusProjectId) {
      expandedProjects.add(props.focusProjectId)
    } else {
      // Auto-expand first event project and first standard project so user immediately sees draggable sub-events & milestones
      const firstEv = baseline.value.find((c) => c.group_kind === 'events')
      const firstStd = baseline.value.find((c) => c.group_kind === 'standard')
      if (firstEv) expandedProjects.add(firstEv.id)
      if (firstStd) expandedProjects.add(firstStd.id)
    }
  },
  { immediate: true }
)

const pendingPatches = computed(() =>
  diffDraftToPatches(draft.value, baseline.value, { preserveOrder: props.singleProjectMode })
)

function optionMatchesQuery(opt: SprintScopeOption, kw: string): boolean {
  if (!kw) return true
  if (
    opt.title.toLowerCase().includes(kw) ||
    (opt.jira_key || '').toLowerCase().includes(kw) ||
    (opt.level || '').toLowerCase().includes(kw)
  ) {
    return true
  }
  if ((opt.tasks || []).some((t) => t.title.toLowerCase().includes(kw) || t.assignee_name.toLowerCase().includes(kw))) {
    return true
  }
  return (opt.plans || []).some(
    (pl) =>
      pl.label.toLowerCase().includes(kw) ||
      pl.tasks.some((t) => t.title.toLowerCase().includes(kw) || t.assignee_name.toLowerCase().includes(kw))
  )
}

const filteredCandidates = computed(() => {
  const kw = search.value.trim().toLowerCase()
  return baseline.value.filter((c) => {
    if (kindFilter.value === 'events' && c.group_kind !== 'events') return false
    if (kindFilter.value === 'standard' && c.group_kind !== 'standard') return false
    if (kindFilter.value === 'overdue') {
      const hasOver = (c.scope_options || []).some((o) => o.overdue_count > 0)
      if (!hasOver) return false
    }
    if (!kw) return true
    if (c.name.toLowerCase().includes(kw) || c.group_name.toLowerCase().includes(kw)) return true
    return (c.scope_options || []).some((o) => optionMatchesQuery(o, kw))
  })
})

function visibleOptionsFor(c: SprintCandidate): SprintScopeOption[] {
  const kw = search.value.trim().toLowerCase()
  let list = c.scope_options || []
  if (kindFilter.value === 'overdue') {
    list = list.filter((o) => o.overdue_count > 0)
  }
  if (!kw) return list
  if (c.name.toLowerCase().includes(kw)) return list
  const matched = list.filter((o) => optionMatchesQuery(o, kw))
  return matched.length > 0 ? matched : list
}

function toggleProject(pid: number) {
  if (expandedProjects.has(pid)) expandedProjects.delete(pid)
  else expandedProjects.add(pid)
}

function toggleGroup(key: string) {
  if (expandedGroups.has(key)) expandedGroups.delete(key)
  else expandedGroups.add(key)
}

function togglePlan(key: string) {
  if (expandedPlans.has(key)) expandedPlans.delete(key)
  else expandedPlans.add(key)
}

// Selection state checks for subtle badges on left tree
function entryOf(pid: number): SprintPanelDraftEntry | undefined {
  return draft.value.find((d) => d.projectId === pid)
}

function isProjectSelected(pid: number): boolean {
  return Boolean(entryOf(pid)?.fullProject)
}

function isEventSelected(pid: number, eid: number): boolean {
  const e = entryOf(pid)
  return Boolean(e && (e.fullProject || e.eventIds.includes(eid)))
}

function isPlanSelected(pid: number, eid: number, plan: EventRemediationPlanType): boolean {
  const e = entryOf(pid)
  return Boolean(
    e &&
      (e.fullProject ||
        e.eventIds.includes(eid) ||
        e.eventPlans.some((p) => p.event_id === eid && p.plan === plan))
  )
}

function isRemTaskSelected(pid: number, eid: number, plan: EventRemediationPlanType, tid: number): boolean {
  const e = entryOf(pid)
  if (!e) return false
  return (
    isPlanSelected(pid, eid, plan) ||
    e.taskPairs.some((t) => t.event_id === eid && t.task_id === tid)
  )
}

function isMilestoneSelected(pid: number, mid: number): boolean {
  const e = entryOf(pid)
  return Boolean(e && (e.fullProject || e.milestoneIds.includes(mid)))
}

function isTodoSelected(pid: number, mid: number, tid: number): boolean {
  const e = entryOf(pid)
  return Boolean(e && (isMilestoneSelected(pid, mid) || e.todoIds.includes(tid)))
}

// HTML5 Drag & Drop Handlers (Left -> Right)
function onSourceDragStart(payload: SprintDragPayload, e: DragEvent) {
  draggingSource.value = payload
  draggingCardPid.value = null
  if (e.dataTransfer) {
    e.dataTransfer.effectAllowed = 'copy'
    e.dataTransfer.setData('application/x-sprint-item', JSON.stringify(payload))
  }
}

function onSourceDragEnd() {
  draggingSource.value = null
  dropZoneHot.value = false
}

function onDropZoneDragOver(e: DragEvent) {
  if (!draggingSource.value) return
  e.preventDefault()
  dropZoneHot.value = true
  if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy'
}

function onDropZoneDragLeave(e: DragEvent) {
  const current = e.currentTarget as HTMLElement | null
  const related = e.relatedTarget as Node | null
  if (current && related && current.contains(related)) return
  dropZoneHot.value = false
}

function onDropZoneDrop(e: DragEvent) {
  e.preventDefault()
  dropZoneHot.value = false
  let payload = draggingSource.value
  if (!payload && e.dataTransfer) {
    try {
      const raw = e.dataTransfer.getData('application/x-sprint-item')
      if (raw) payload = JSON.parse(raw) as SprintDragPayload
    } catch {
      payload = null
    }
  }
  draggingSource.value = null
  if (!payload) return
  addPayload(payload)
}

function addPayload(payload: SprintDragPayload) {
  const cand = candidateById.value.get(payload.projectId)
  if (!cand?.can_manage) {
    store.toast('需项目汇报人或项目 SRE 权限才能编排该项目', 'info')
    return
  }
  draft.value = dropPayloadIntoDraft(draft.value, baseline.value, payload)
}

function removePayload(payload: SprintDragPayload) {
  const cand = candidateById.value.get(payload.projectId)
  if (!cand?.can_manage) return
  draft.value = removeChipFromDraft(draft.value, payload)
}

// HTML5 Drag & Drop Reordering inside Right Panel
function onCardDragStart(pid: number, e: DragEvent) {
  if (props.singleProjectMode || !candidateById.value.get(pid)?.can_manage) {
    e.preventDefault()
    return
  }
  draggingCardPid.value = pid
  draggingSource.value = null
  if (e.dataTransfer) {
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', String(pid))
  }
}

function onCardDragOver(targetPid: number, e: DragEvent) {
  if (draggingCardPid.value !== null && draggingCardPid.value !== targetPid) {
    e.preventDefault()
    dropOverCardPid.value = targetPid
  }
}

function onCardDrop(targetPid: number, e: DragEvent) {
  if (draggingCardPid.value !== null) {
    e.preventDefault()
    e.stopPropagation()
    draft.value = reorderDraftProjects(draft.value, draggingCardPid.value, targetPid)
    draggingCardPid.value = null
    dropOverCardPid.value = null
  }
}

function onCardDragEnd() {
  draggingCardPid.value = null
  dropOverCardPid.value = null
}

function handleAddAllOverdue() {
  const beforeCount = JSON.stringify(draft.value)
  draft.value = addAllOverdueToDraft(draft.value, baseline.value)
  if (JSON.stringify(draft.value) === beforeCount) {
    store.toast('所有逾期子事件阶段与里程碑均已在冲刺面板中', 'info')
  } else {
    store.toast('已一键将全部逾期子事件阶段与里程碑拖入冲刺面板', 'success')
  }
}

function handleClearPanel() {
  draft.value = draft.value.filter((entry) => !candidateById.value.get(entry.projectId)?.can_manage)
}

// Display helpers for Right Panel Chips
function eventLabel(pid: number, eid: number): string {
  const opt = candidateById.value.get(pid)?.scope_options.find((o) => o.id === eid)
  if (!opt) return `事件 #${eid}`
  return opt.jira_key ? `${opt.jira_key} · ${opt.title}` : opt.title
}

function remTaskLabel(pid: number, eid: number, tid: number): string {
  const opt = candidateById.value.get(pid)?.scope_options.find((o) => o.id === eid)
  for (const pl of opt?.plans || []) {
    const t = pl.tasks.find((x) => x.id === tid)
    if (t) return `${pl.plan === 'short' ? '短期' : '长期'}：${t.title}`
  }
  return `整改待办 #${tid}`
}

function milestoneLabel(pid: number, mid: number): string {
  const opt = candidateById.value.get(pid)?.scope_options.find((o) => o.id === mid)
  return opt ? opt.title : `里程碑 #${mid}`
}

function todoLabel(pid: number, tid: number): string {
  const c = candidateById.value.get(pid)
  for (const ms of c?.scope_options || []) {
    const t = (ms.tasks || []).find((x) => x.id === tid)
    if (t) return `${ms.title} / ${t.title}`
  }
  return `待办 #${tid}`
}

function planBadge(pl: SprintScopePlanOption): string {
  return pl.plan === 'short' ? '短期里程碑' : '长期里程碑'
}

function reportConflict(suffix = '') {
  conflict.value = '项目或权限已变化' + suffix + '，请关闭后重新打开编排并核对。'
  emit('conflict')
}

async function handleApply() {
  if (saving.value || conflict.value || !props.open) return
  const patches = pendingPatches.value
  if (patches.length === 0) {
    emit('close')
    return
  }
  const live = new Map(props.candidates.map(c => [c.id, c]))
  if (patches.some(p => {
    const current = live.get(p.projectId)
    return !current?.can_manage || current.version !== p.version
  })) {
    reportConflict()
    return
  }
  saving.value = true
  let succeeded = 0
  try {
    for (const p of patches) {
      const updated = await api.updateProject(p.projectId, {
        version: p.version,
        sprint_active: p.sprint_active,
        sprint_target_date: p.sprint_target_date,
        sprint_scope: p.sprint_scope
      })
      // 部分成功后重试时，只推进已确认保存的项目，保留其余项目的原始版本。
      const saved = candidateById.value.get(p.projectId)
      if (saved) {
        saved.version = updated.version
        saved.sprint_active = p.sprint_active
        saved.sprint_target_date = p.sprint_target_date
        saved.sprint_scope = p.sprint_scope
      }
      succeeded += 1
      store.emitLiveSync('project', { projectId: p.projectId })
    }
    store.toast(`冲刺面板已更新（保存 ${patches.length} 个项目配置）`, 'success')
    emit('saved')
    emit('close')
  } catch (err) {
    const suffix = succeeded > 0 ? `（此前已成功保存 ${succeeded} 个项目）` : ''
    if (err instanceof ApiError && err.status === 409) {
      reportConflict(suffix)
    } else {
      store.notifyError(err, `保存冲刺面板失败${suffix}，请核对后重试`)
      if (succeeded > 0) emit('saved')
    }
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <AppModal
    :open="open"
    :dismissible="!saving"
    title="拖拉拽编排冲刺面板（支持整项目 / 子事件 / 短期·长期里程碑 / 单条待办）"
    width="1080px"
    @close="emit('close')"
  >
    <div class="sdb-grid">
      <!-- ==================== LEFT: DRAGGABLE 3-LEVEL RESOURCE TREE ==================== -->
      <section class="sdb-pane sdb-left">
        <div class="sdb-pane-hd">
          <div class="sdb-pane-title">
            <span>① 资源库</span>
            <span class="t-xs t-3">按住卡片拖拽到右侧，或点「+」快速加入</span>
          </div>
          <input
            v-model="search"
            type="search"
            class="input sdb-search"
            placeholder="搜项目、子事件单号、短期/长期方案、里程碑、待办..."
          />
          <div class="sdb-filter-pills">
            <button
              type="button"
              class="sdb-pill"
              :class="{ active: kindFilter === 'all' }"
              @click="kindFilter = 'all'"
            >
              全部
            </button>
            <button
              type="button"
              class="sdb-pill"
              :class="{ active: kindFilter === 'events' }"
              @click="kindFilter = 'events'"
            >
              仅事件项目
            </button>
            <button
              type="button"
              class="sdb-pill"
              :class="{ active: kindFilter === 'standard' }"
              @click="kindFilter = 'standard'"
            >
              仅普通项目
            </button>
            <button
              type="button"
              class="sdb-pill"
              :class="{ active: kindFilter === 'overdue' }"
              @click="kindFilter = 'overdue'"
            >
              🔴 仅含逾期
            </button>
          </div>
        </div>

        <div class="sdb-scroll">
          <div v-if="filteredCandidates.length === 0" class="sdb-empty">
            没有匹配的项目、子事件或里程碑。
          </div>

          <div v-for="c in filteredCandidates" :key="c.id" class="sdb-tree-proj">
            <!-- Level 1: Project Card -->
            <div
              class="sdb-node sdb-node-proj"
              :class="{ 'is-selected': isProjectSelected(c.id), 'is-disabled': !c.can_manage }"
              :draggable="c.can_manage"
              @dragstart="onSourceDragStart({ kind: 'project', projectId: c.id }, $event)"
              @dragend="onSourceDragEnd"
            >
              <button
                type="button"
                class="sdb-expand-btn"
                :aria-expanded="expandedProjects.has(c.id)"
                @click.stop="toggleProject(c.id)"
              >
                {{ expandedProjects.has(c.id) ? '▾' : '▸' }}
              </button>
              <span class="sdb-grip" title="按住拖入右侧">⋮⋮</span>
              <span class="tag" :class="c.group_kind === 'events' ? 'tag-processing' : ''">
                {{ c.group_kind === 'events' ? '事件项目' : c.group_name }}
              </span>
              <span
                class="sdb-node-title ellipsis"
                :title="c.name"
                @click="toggleProject(c.id)"
              >
                {{ c.name }}
              </span>
              <span class="t-xs t-3 t-num">{{ c.scope_options?.length || 0 }}项</span>
              <button
                type="button"
                class="sdb-add-btn"
                :disabled="!c.can_manage"
                :title="c.can_manage ? '将整项目加入冲刺面板' : '无管理权限'"
                @click.stop="addPayload({ kind: 'project', projectId: c.id })"
              >
                {{ isProjectSelected(c.id) ? '✓ 整项' : '+ 整项' }}
              </button>
            </div>

            <!-- Level 2: Sub-Events (for event project) OR Milestones (for standard project) -->
            <div v-if="expandedProjects.has(c.id)" class="sdb-children">
              <div v-if="visibleOptionsFor(c).length === 0" class="sdb-sub-empty">
                该项目下暂无{{ c.group_kind === 'events' ? '子事件' : '里程碑' }}
              </div>

              <!-- Event Project -> Sub-Events -> Short/Long Milestone Stages -> Remediation Tasks -->
              <template v-if="c.group_kind === 'events'">
                <div v-for="ev in visibleOptionsFor(c)" :key="ev.id" class="sdb-branch">
                  <div
                    class="sdb-node sdb-node-group"
                    :class="{ 'is-selected': isEventSelected(c.id, ev.id), 'is-disabled': !c.can_manage }"
                    :draggable="c.can_manage"
                    @dragstart="onSourceDragStart({ kind: 'event', projectId: c.id, eventId: ev.id }, $event)"
                    @dragend="onSourceDragEnd"
                  >
                    <button
                      type="button"
                      class="sdb-expand-btn"
                      @click.stop="toggleGroup(`e:${c.id}:${ev.id}`)"
                    >
                      {{ expandedGroups.has(`e:${c.id}:${ev.id}`) ? '▾' : '▸' }}
                    </button>
                    <span class="sdb-grip">⋮⋮</span>
                    <span v-if="ev.level" class="sdb-badge-lvl">{{ ev.level }}</span>
                    <span v-if="ev.jira_key" class="sdb-badge-key t-num">{{ ev.jira_key }}</span>
                    <span
                      class="sdb-node-title ellipsis"
                      :title="ev.title"
                      @click="toggleGroup(`e:${c.id}:${ev.id}`)"
                    >
                      {{ ev.title }}
                    </span>
                    <span v-if="ev.overdue_count > 0" class="sdb-badge-red t-num">
                      逾{{ ev.overdue_count }}
                    </span>
                    <button
                      type="button"
                      class="sdb-add-btn"
                      :disabled="!c.can_manage || isEventSelected(c.id, ev.id)"
                      :title="isEventSelected(c.id, ev.id) ? '已包含在当前冲刺范围内' : '加入该子事件'"
                      @click.stop="addPayload({ kind: 'event', projectId: c.id, eventId: ev.id })"
                    >
                      {{ isEventSelected(c.id, ev.id) ? '✓' : '+' }}
                    </button>
                  </div>

                  <!-- Level 3: Sub-Event Milestone Stages (短期整改 / 长期整改) -->
                  <div v-if="expandedGroups.has(`e:${c.id}:${ev.id}`)" class="sdb-children-l3">
                    <div v-if="!ev.plans || ev.plans.length === 0" class="sdb-sub-empty">
                      该子事件暂未拆解短期/长期整改待办
                    </div>
                    <div v-for="pl in ev.plans || []" :key="pl.plan" class="sdb-branch">
                      <div
                        class="sdb-node sdb-node-plan"
                        :class="{ 'is-selected': isPlanSelected(c.id, ev.id, pl.plan), 'is-disabled': !c.can_manage }"
                        :draggable="c.can_manage"
                        @dragstart="
                          onSourceDragStart(
                            { kind: 'event_plan', projectId: c.id, eventId: ev.id, plan: pl.plan },
                            $event
                          )
                        "
                        @dragend="onSourceDragEnd"
                      >
                        <button
                          type="button"
                          class="sdb-expand-btn"
                          @click.stop="togglePlan(`p:${c.id}:${ev.id}:${pl.plan}`)"
                        >
                          {{ expandedPlans.has(`p:${c.id}:${ev.id}:${pl.plan}`) ? '▾' : '▸' }}
                        </button>
                        <span class="sdb-grip">⋮⋮</span>
                        <span
                          class="sdb-plan-pill"
                          :class="pl.plan === 'short' ? 'plan-short' : 'plan-long'"
                        >
                          ◆ {{ planBadge(pl) }}
                        </span>
                        <span class="sdb-node-title t-num">
                          未完 {{ pl.open_count }}/{{ pl.total_count }}
                        </span>
                        <span v-if="pl.overdue_count > 0" class="sdb-badge-red t-num">
                          逾{{ pl.overdue_count }}
                        </span>
                        <button
                          type="button"
                          class="sdb-add-btn"
                          :disabled="!c.can_manage || isPlanSelected(c.id, ev.id, pl.plan)"
                          :title="isPlanSelected(c.id, ev.id, pl.plan) ? '已包含在当前冲刺范围内' : '拖入该子事件的短期/长期阶段里程碑'"
                          @click.stop="
                            addPayload({
                              kind: 'event_plan',
                              projectId: c.id,
                              eventId: ev.id,
                              plan: pl.plan
                            })
                          "
                        >
                          {{ isPlanSelected(c.id, ev.id, pl.plan) ? '✓' : '+' }}
                        </button>
                      </div>

                      <!-- Level 4: Individual Remediation Tasks -->
                      <div
                        v-if="expandedPlans.has(`p:${c.id}:${ev.id}:${pl.plan}`)"
                        class="sdb-children-l4"
                      >
                        <div
                          v-for="t in pl.tasks"
                          :key="t.id"
                          class="sdb-node sdb-node-task"
                          :class="{
                            'is-selected': isRemTaskSelected(c.id, ev.id, pl.plan, t.id),
                            'is-done': t.done,
                            'is-disabled': !c.can_manage
                          }"
                          :draggable="c.can_manage"
                          @dragstart="
                            onSourceDragStart(
                              {
                                kind: 'remediation_task',
                                projectId: c.id,
                                eventId: ev.id,
                                taskId: t.id
                              },
                              $event
                            )
                          "
                          @dragend="onSourceDragEnd"
                        >
                          <span class="sdb-grip">⋮⋮</span>
                          <span class="sdb-node-title ellipsis" :title="t.title">{{ t.title }}</span>
                          <span class="t-xs t-3">{{ t.assignee_name }}</span>
                          <span v-if="t.overdue" class="sdb-badge-red">逾期</span>
                          <span v-else-if="t.blocked" class="sdb-badge-orange">阻塞</span>
                          <button
                            type="button"
                            class="sdb-add-btn"
                            :disabled="!c.can_manage || isRemTaskSelected(c.id, ev.id, pl.plan, t.id)"
                            :title="isRemTaskSelected(c.id, ev.id, pl.plan, t.id) ? '已包含在当前冲刺范围内' : '加入单条整改待办'"
                            @click.stop="
                              addPayload({
                                kind: 'remediation_task',
                                projectId: c.id,
                                eventId: ev.id,
                                taskId: t.id
                              })
                            "
                          >
                            {{ isRemTaskSelected(c.id, ev.id, pl.plan, t.id) ? '✓' : '+' }}
                          </button>
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              </template>

              <!-- Standard Project -> Milestones -> Individual Todos -->
              <template v-else>
                <div v-for="ms in visibleOptionsFor(c)" :key="ms.id" class="sdb-branch">
                  <div
                    class="sdb-node sdb-node-group"
                    :class="{ 'is-selected': isMilestoneSelected(c.id, ms.id), 'is-disabled': !c.can_manage }"
                    :draggable="c.can_manage"
                    @dragstart="onSourceDragStart({ kind: 'milestone', projectId: c.id, milestoneId: ms.id }, $event)"
                    @dragend="onSourceDragEnd"
                  >
                    <button
                      type="button"
                      class="sdb-expand-btn"
                      @click.stop="toggleGroup(`m:${c.id}:${ms.id}`)"
                    >
                      {{ expandedGroups.has(`m:${c.id}:${ms.id}`) ? '▾' : '▸' }}
                    </button>
                    <span class="sdb-grip">⋮⋮</span>
                    <span class="sdb-badge-ms">◆ 里程碑</span>
                    <span
                      class="sdb-node-title ellipsis"
                      :title="ms.title"
                      @click="toggleGroup(`m:${c.id}:${ms.id}`)"
                    >
                      {{ ms.title }}
                    </span>
                    <span class="t-xs t-3 t-num">{{ ms.open_count }}/{{ ms.total_count }}</span>
                    <span v-if="ms.overdue_count > 0" class="sdb-badge-red t-num">
                      逾{{ ms.overdue_count }}
                    </span>
                    <button
                      type="button"
                      class="sdb-add-btn"
                      :disabled="!c.can_manage || isMilestoneSelected(c.id, ms.id)"
                      :title="isMilestoneSelected(c.id, ms.id) ? '已包含在当前冲刺范围内' : '加入该里程碑'"
                      @click.stop="addPayload({ kind: 'milestone', projectId: c.id, milestoneId: ms.id })"
                    >
                      {{ isMilestoneSelected(c.id, ms.id) ? '✓' : '+' }}
                    </button>
                  </div>

                  <!-- Level 3: Individual Todos -->
                  <div v-if="expandedGroups.has(`m:${c.id}:${ms.id}`)" class="sdb-children-l3">
                    <div v-if="!ms.tasks || ms.tasks.length === 0" class="sdb-sub-empty">
                      该里程碑下暂无待办
                    </div>
                    <div
                      v-for="t in ms.tasks || []"
                      :key="t.id"
                      class="sdb-node sdb-node-task"
                      :class="{
                        'is-selected': isTodoSelected(c.id, ms.id, t.id),
                        'is-done': t.done,
                        'is-disabled': !c.can_manage
                      }"
                      :draggable="c.can_manage"
                      @dragstart="onSourceDragStart({ kind: 'todo', projectId: c.id, todoId: t.id }, $event)"
                      @dragend="onSourceDragEnd"
                    >
                      <span class="sdb-grip">⋮⋮</span>
                      <span class="sdb-node-title ellipsis" :title="t.title">{{ t.title }}</span>
                      <span class="t-xs t-3">{{ t.assignee_name }}</span>
                      <span v-if="t.overdue" class="sdb-badge-red">逾期</span>
                      <span v-else-if="t.blocked" class="sdb-badge-orange">阻塞</span>
                      <button
                        type="button"
                        class="sdb-add-btn"
                        :disabled="!c.can_manage || isTodoSelected(c.id, ms.id, t.id)"
                        :title="isTodoSelected(c.id, ms.id, t.id) ? '已包含在当前冲刺范围内' : '加入单条待办'"
                        @click.stop="addPayload({ kind: 'todo', projectId: c.id, todoId: t.id })"
                      >
                        {{ isTodoSelected(c.id, ms.id, t.id) ? '✓' : '+' }}
                      </button>
                    </div>
                  </div>
                </div>
              </template>
            </div>
          </div>
        </div>
      </section>

      <!-- ==================== RIGHT: DROP ZONE SPRINT PANEL ==================== -->
      <section
        class="sdb-pane sdb-right"
        :class="{ 'is-drop-hot': dropZoneHot }"
        @dragover="onDropZoneDragOver"
        @dragleave="onDropZoneDragLeave"
        @drop="onDropZoneDrop"
      >
        <div class="sdb-pane-hd">
          <div class="sdb-right-top">
            <div class="sdb-pane-title">
              <span>② 今日冲刺面板</span>
              <span class="sdb-count-badge t-num">{{ draft.length }} 个项目</span>
            </div>
            <div class="sdb-right-btns">
              <button type="button" class="btn btn-sm btn-overdue-quick" @click="handleAddAllOverdue">
                ⚡ 一键拖入全部逾期
              </button>
              <button
                v-if="draft.length > 0"
                type="button"
                class="btn btn-sm"
                @click="handleClearPanel"
              >
                清空面板
              </button>
            </div>
          </div>
          <div class="t-xs t-3">
            将左侧任意项目、子事件、短期/长期里程碑或单条待办拖到此区域；拖动右侧卡片可调整冲刺展示顺序
          </div>
        </div>

        <div class="sdb-scroll sdb-drop-area">
          <div v-if="dropZoneHot" class="sdb-drop-banner">
            松开鼠标，立即加入右侧冲刺面板
          </div>

          <div v-if="draft.length === 0" class="sdb-drop-empty">
            <div class="sdb-drop-icon">⇄</div>
            <div class="sdb-drop-title">把左侧卡片拖到这里，快速组成你的冲刺面板</div>
            <p class="t-xs t-3">
              支持把「某个子事件的短期整改里程碑」「某普通项目的关键里程碑」甚至「单条逾期任务」自由混搭进同一个冲刺面板。
            </p>
          </div>

          <div
            v-for="(entry, idx) in draft"
            :key="entry.projectId"
            class="sdb-panel-card"
            :class="{ 'is-drop-target': dropOverCardPid === entry.projectId }"
            :draggable="!singleProjectMode && Boolean(candidateById.get(entry.projectId)?.can_manage)"
            @dragstart="onCardDragStart(entry.projectId, $event)"
            @dragover="onCardDragOver(entry.projectId, $event)"
            @drop="onCardDrop(entry.projectId, $event)"
            @dragend="onCardDragEnd"
          >
            <div class="sdb-card-hd">
              <div class="sdb-card-title-row">
                <span class="sdb-grip" title="上下拖动调整展示顺序">⋮⋮</span>
                <span class="sdb-order-num t-num">#{{ idx + 1 }}</span>
                <span class="sdb-card-name ellipsis">
                  {{ candidateById.get(entry.projectId)?.name || `项目 #${entry.projectId}` }}
                </span>
                <span
                  v-if="candidateById.get(entry.projectId)?.group_kind === 'events'"
                  class="tag tag-processing"
                >
                  事件维护
                </span>
              </div>
              <div class="sdb-card-controls">
                <input
                  v-model="entry.targetDate"
                  type="date"
                  class="input sdb-date-input"
                  :disabled="!candidateById.get(entry.projectId)?.can_manage"
                  title="冲刺目标日（留空则沿用项目结束日）"
                />
                <button
                  type="button"
                  class="btn btn-sm btn-danger-outline"
                  :disabled="!candidateById.get(entry.projectId)?.can_manage"
                  @click="removePayload({ kind: 'project', projectId: entry.projectId })"
                >
                  移出
                </button>
              </div>
            </div>

            <!-- Granular Scope Chips -->
            <div class="sdb-chips">
              <span v-if="entry.fullProject" class="sdb-chip chip-full">
                <span>整项目全部范围</span>
              </span>

              <template v-else>
                <!-- Whole sub-events -->
                <span
                  v-for="eid in entry.eventIds"
                  :key="`ev-${eid}`"
                  class="sdb-chip chip-event"
                >
                  <span>⚡ 子事件：{{ eventLabel(entry.projectId, eid) }}</span>
                  <button
                    v-if="candidateById.get(entry.projectId)?.can_manage"
                    type="button"
                    class="sdb-chip-x"
                    aria-label="移除"
                    @click="removePayload({ kind: 'event', projectId: entry.projectId, eventId: eid })"
                  >
                    ×
                  </button>
                </span>

                <!-- Sub-event milestone stages (短期整改 / 长期整改) -->
                <span
                  v-for="ep in entry.eventPlans"
                  :key="`ep-${ep.event_id}-${ep.plan}`"
                  class="sdb-chip"
                  :class="ep.plan === 'short' ? 'chip-short' : 'chip-long'"
                >
                  <span>
                    ◆ {{ eventLabel(entry.projectId, ep.event_id) }} ·
                    {{ ep.plan === 'short' ? '短期里程碑' : '长期里程碑' }}
                  </span>
                  <button
                    v-if="candidateById.get(entry.projectId)?.can_manage"
                    type="button"
                    class="sdb-chip-x"
                    aria-label="移除"
                    @click="
                      removePayload({
                        kind: 'event_plan',
                        projectId: entry.projectId,
                        eventId: ep.event_id,
                        plan: ep.plan
                      })
                    "
                  >
                    ×
                  </button>
                </span>

                <!-- Single remediation tasks -->
                <span
                  v-for="tp in entry.taskPairs"
                  :key="`tp-${tp.event_id}-${tp.task_id}`"
                  class="sdb-chip chip-task"
                >
                  <span>• {{ remTaskLabel(entry.projectId, tp.event_id, tp.task_id) }}</span>
                  <button
                    v-if="candidateById.get(entry.projectId)?.can_manage"
                    type="button"
                    class="sdb-chip-x"
                    aria-label="移除"
                    @click="
                      removePayload({
                        kind: 'remediation_task',
                        projectId: entry.projectId,
                        eventId: tp.event_id,
                        taskId: tp.task_id
                      })
                    "
                  >
                    ×
                  </button>
                </span>

                <!-- Standard milestones -->
                <span
                  v-for="mid in entry.milestoneIds"
                  :key="`ms-${mid}`"
                  class="sdb-chip chip-ms"
                >
                  <span>◆ 里程碑：{{ milestoneLabel(entry.projectId, mid) }}</span>
                  <button
                    v-if="candidateById.get(entry.projectId)?.can_manage"
                    type="button"
                    class="sdb-chip-x"
                    aria-label="移除"
                    @click="removePayload({ kind: 'milestone', projectId: entry.projectId, milestoneId: mid })"
                  >
                    ×
                  </button>
                </span>

                <!-- Single standard todos -->
                <span
                  v-for="tid in entry.todoIds"
                  :key="`td-${tid}`"
                  class="sdb-chip chip-task"
                >
                  <span>• {{ todoLabel(entry.projectId, tid) }}</span>
                  <button
                    v-if="candidateById.get(entry.projectId)?.can_manage"
                    type="button"
                    class="sdb-chip-x"
                    aria-label="移除"
                    @click="removePayload({ kind: 'todo', projectId: entry.projectId, todoId: tid })"
                  >
                    ×
                  </button>
                </span>
              </template>
            </div>
          </div>
        </div>
      </section>
    </div>

    <template #footer>
      <div class="sdb-footer">
        <span class="t-xs t-2">
          <span v-if="conflict" role="alert">{{ conflict }}</span>
          <template v-else-if="pendingPatches.length > 0">
            待保存变更：<b class="t-primary t-num">{{ pendingPatches.length }}</b> 个项目
          </template>
          <template v-else>暂无待保存变更</template>
        </span>
        <div class="sdb-footer-btns">
          <button type="button" class="btn" :disabled="saving" @click="emit('close')">取消</button>
          <button
            type="button"
            class="btn btn-primary"
            :disabled="saving || !!conflict"
            @click="handleApply"
          >
            {{ saving ? '正在生成面板...' : '应用并生成冲刺面板' }}
          </button>
        </div>
      </div>
    </template>
  </AppModal>
</template>

<style scoped>
.sdb-grid {
  display: grid;
  grid-template-columns: minmax(0, 48fr) minmax(0, 52fr);
  gap: 14px;
  height: 560px;
  height: min(68vh, 580px);
}

@media (max-width: 900px) {
  .sdb-grid {
    grid-template-columns: 1fr;
    height: auto;
  }
}

.sdb-pane {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  min-height: 0;
  overflow: hidden;
}

.sdb-right {
  background: #f8fafd;
  border: 2px dashed #c9cdd4;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.sdb-right.is-drop-hot {
  border-color: #1677ff;
  background: #edf5ff;
}

.sdb-pane-hd {
  flex-shrink: 0;
  padding: 10px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--bg-page);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.sdb-pane-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
}

.sdb-right-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px;
}

.sdb-right-btns {
  display: flex;
  align-items: center;
  gap: 6px;
}

.sdb-count-badge {
  padding: 1px 8px;
  border-radius: var(--radius-full);
  background: var(--primary-bg);
  color: var(--primary-active);
  font-size: 11px;
  font-weight: 600;
}

.sdb-search {
  width: 100%;
  padding: 5px 10px;
  font-size: var(--fs-xs);
}

.sdb-filter-pills {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.sdb-pill {
  border: 1px solid var(--border);
  background: #ffffff;
  color: var(--text-2);
  border-radius: var(--radius-full);
  padding: 2px 10px;
  font-size: 11px;
  cursor: pointer;
}

.sdb-pill.active {
  background: var(--primary);
  border-color: var(--primary);
  color: #ffffff;
  font-weight: 600;
}

.sdb-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: scroll;
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.sdb-scroll::-webkit-scrollbar {
  width: 8px;
}

.sdb-scroll::-webkit-scrollbar-track {
  background: #f2f3f5;
  border-radius: 4px;
}

.sdb-scroll::-webkit-scrollbar-thumb {
  background: #c9cdd4;
  border-radius: 4px;
}

.sdb-scroll::-webkit-scrollbar-thumb:hover {
  background: #86909c;
}

.sdb-empty,
.sdb-sub-empty {
  padding: 14px;
  text-align: center;
  color: var(--text-3);
  font-size: var(--fs-xs);
}

.sdb-tree-proj {
  flex-shrink: 0;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: #ffffff;
}

.sdb-branch {
  flex-shrink: 0;
}

.sdb-node {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 8px;
  font-size: var(--fs-xs);
  cursor: grab;
  user-select: none;
}

.sdb-node:active {
  cursor: grabbing;
}

.sdb-node.is-disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.sdb-node-proj {
  background: #fafbfc;
  font-weight: 600;
  border-radius: var(--radius);
}

.sdb-node-proj:hover {
  background: #f0f7ff;
}

.sdb-node-group {
  border-top: 1px solid var(--border-2);
  padding-left: 16px;
}

.sdb-node-group:hover,
.sdb-node-plan:hover,
.sdb-node-task:hover {
  background: #f5f9ff;
}

.sdb-node-plan {
  border-top: 1px dashed var(--border-2);
  padding-left: 30px;
  background: #fcfdff;
}

.sdb-node-task {
  border-top: 1px solid var(--border-2);
  padding-left: 44px;
  font-size: 11px;
}

.sdb-node.is-selected {
  background: #e6f4ff;
}

.sdb-node.is-done .sdb-node-title {
  text-decoration: line-through;
  color: var(--text-3);
}

.sdb-children,
.sdb-children-l3,
.sdb-children-l4 {
  display: flex;
  flex-direction: column;
}

.sdb-expand-btn {
  border: none;
  background: transparent;
  width: 18px;
  height: 18px;
  padding: 0;
  cursor: pointer;
  color: var(--text-3);
  font-size: 11px;
  flex-shrink: 0;
}

.sdb-grip {
  color: #b8bec8;
  font-size: 12px;
  letter-spacing: -1px;
  flex-shrink: 0;
}

.sdb-node-title {
  flex: 1;
  min-width: 0;
  color: var(--text-1);
}

.sdb-badge-lvl {
  padding: 1px 4px;
  border-radius: 3px;
  background: #fff1f0;
  color: #cf1322;
  font-weight: 600;
  font-size: 10px;
  flex-shrink: 0;
}

.sdb-badge-key {
  color: #0958d9;
  font-weight: 600;
  font-size: 11px;
  flex-shrink: 0;
}

.sdb-badge-ms {
  padding: 1px 5px;
  border-radius: 3px;
  background: #edf2ff;
  color: #2f54eb;
  font-weight: 600;
  font-size: 10px;
  flex-shrink: 0;
}

.sdb-plan-pill {
  padding: 1px 6px;
  border-radius: 3px;
  font-weight: 600;
  font-size: 11px;
  flex-shrink: 0;
}

.plan-short {
  background: #fff7e6;
  color: #d46b08;
  border: 1px solid #ffd591;
}

.plan-long {
  background: #e6f4ff;
  color: #0958d9;
  border: 1px solid #91caff;
}

.sdb-badge-red {
  padding: 0 5px;
  border-radius: var(--radius-full);
  background: #fff2f0;
  color: #cf1322;
  font-weight: 600;
  font-size: 10px;
  flex-shrink: 0;
}

.sdb-badge-orange {
  padding: 0 5px;
  border-radius: var(--radius-full);
  background: #fff7e6;
  color: #d46b08;
  font-weight: 600;
  font-size: 10px;
  flex-shrink: 0;
}

.sdb-add-btn {
  border: 1px solid #91caff;
  background: #ffffff;
  color: #0958d9;
  border-radius: 4px;
  padding: 1px 7px;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  flex-shrink: 0;
}

.sdb-add-btn:hover:not(:disabled) {
  background: #1677ff;
  border-color: #1677ff;
  color: #ffffff;
}

.sdb-add-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

/* Right panel cards */
.sdb-drop-banner {
  flex-shrink: 0;
  padding: 8px 12px;
  border-radius: var(--radius);
  background: #1677ff;
  color: #ffffff;
  font-size: var(--fs-xs);
  font-weight: 600;
  text-align: center;
}

.sdb-drop-empty {
  margin: auto 0;
  padding: 36px 20px;
  text-align: center;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
}

.sdb-drop-icon {
  width: 44px;
  height: 44px;
  border-radius: 50%;
  background: #e6f4ff;
  color: #1677ff;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 20px;
  font-weight: 700;
}

.sdb-drop-title {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
}

.sdb-panel-card {
  flex-shrink: 0;
  background: #ffffff;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  box-shadow: var(--shadow-1);
  cursor: grab;
}

.sdb-panel-card.is-drop-target {
  border: 2px solid #1677ff;
}

.sdb-card-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.sdb-card-title-row {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex: 1;
}

.sdb-order-num {
  font-size: 11px;
  font-weight: 700;
  color: #0958d9;
  background: #e6f4ff;
  padding: 1px 6px;
  border-radius: 4px;
  flex-shrink: 0;
}

.sdb-card-name {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
}

.sdb-card-controls {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.sdb-date-input {
  width: 134px;
  padding: 3px 6px;
  font-size: var(--fs-xs);
}

.sdb-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.sdb-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 8px;
  border-radius: var(--radius-full);
  font-size: 11px;
  font-weight: 500;
  border: 1px solid transparent;
  max-width: 100%;
}

.chip-full {
  background: #f6ffed;
  border-color: #b7eb8f;
  color: #237804;
}

.chip-event {
  background: #fff1f0;
  border-color: #ffa39e;
  color: #cf1322;
}

.chip-short {
  background: #fff7e6;
  border-color: #ffd591;
  color: #d46b08;
}

.chip-long {
  background: #e6f4ff;
  border-color: #91caff;
  color: #0958d9;
}

.chip-ms {
  background: #edf2ff;
  border-color: #adc6ff;
  color: #1d39c4;
}

.chip-task {
  background: #f2f3f5;
  border-color: #d9dce3;
  color: var(--text-1);
}

.sdb-chip-x {
  border: none;
  background: transparent;
  padding: 0 2px;
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
  color: inherit;
  opacity: 0.7;
}

.sdb-chip-x:hover {
  opacity: 1;
}

.btn-overdue-quick {
  background: #fff2f0;
  border-color: #ffa39e;
  color: #cf1322;
  font-weight: 600;
}

.btn-overdue-quick:hover {
  background: #ffccc7;
}

.btn-danger-outline {
  background: #fff2f0;
  border-color: #ffccc7;
  color: #cf1322;
}

.sdb-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
}

.sdb-footer-btns {
  display: flex;
  align-items: center;
  gap: 8px;
}
</style>
