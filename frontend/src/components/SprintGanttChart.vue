<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import type { SprintGroup, SprintProject, SprintTaskItem } from '@/api/types'
import {
  computeBarGeometry,
  computeTimelineWindow,
  dateOffsetPx,
  defaultExpandedGroupIds,
  formatTargetDelta,
  itemKindLabel,
  riskMeta,
  type GanttZoom
} from '@/utils/sprintGantt'

const props = withDefaults(
  defineProps<{
    projects: SprintProject[]
    today: string
    singleProject?: boolean
    onlyRisk?: boolean
    presenting?: boolean
    busyIds?: Set<string>
  }>(),
  {
    singleProject: false,
    onlyRisk: false,
    presenting: false
  }
)

const emit = defineEmits<{
  (e: 'edit-item', item: SprintTaskItem): void
  (e: 'quick-toggle', item: SprintTaskItem): void
}>()

const zoom = ref<GanttZoom>('day')
const scrollWrapRef = ref<HTMLElement | null>(null)
const expandedGroups = ref<Set<string>>(new Set())
const hoveredItem = ref<SprintTaskItem | null>(null)
const tooltipPos = ref({ x: 0, y: 0 })

const filteredProjects = computed(() => {
  if (!props.onlyRisk) return props.projects
  return props.projects
    .map((p) => {
      const groups = p.groups
        .map((g) => ({
          ...g,
          items: g.items.filter(
            (i) =>
              i.risk_level === 'red' ||
              i.risk_level === 'orange' ||
              i.risk_level === 'yellow' ||
              (!i.done && !i.has_schedule)
          )
        }))
        .filter((g) => g.items.length > 0)
      return { ...p, groups }
    })
    .filter((p) => p.groups.length > 0)
})

const timeline = computed(() =>
  computeTimelineWindow(filteredProjects.value, props.today, zoom.value)
)

const totalVisibleTasks = computed(() =>
  filteredProjects.value.reduce(
    (sum, p) => sum + p.groups.reduce((gs, g) => gs + g.items.length, 0),
    0
  )
)

const knownGroupKeys = new Set<string>()

watch(
  () => props.projects,
  (list) => {
    const currentKeys = new Set<string>()
    for (const p of list) {
      for (const g of p.groups) currentKeys.add(groupKey(p.id, g.id))
    }
    if (knownGroupKeys.size === 0) {
      expandedGroups.value = defaultExpandedGroupIds(list)
      for (const k of currentKeys) knownGroupKeys.add(k)
      return
    }
    const defaults = defaultExpandedGroupIds(list)
    const next = new Set<string>()
    for (const k of expandedGroups.value) {
      if (currentKeys.has(k)) next.add(k)
    }
    for (const k of currentKeys) {
      if (!knownGroupKeys.has(k)) {
        knownGroupKeys.add(k)
        if (defaults.has(k)) next.add(k)
      }
    }
    expandedGroups.value = next
  },
  { immediate: true }
)

function groupKey(projectId: number, groupId: string): string {
  return `${projectId}:${groupId}`
}

function isExpanded(projectId: number, groupId: string): boolean {
  if (props.onlyRisk) return true
  return expandedGroups.value.has(groupKey(projectId, groupId))
}

function toggleGroup(projectId: number, groupId: string) {
  const key = groupKey(projectId, groupId)
  const next = new Set(expandedGroups.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  expandedGroups.value = next
}

function expandAll() {
  const next = new Set<string>()
  for (const p of filteredProjects.value) {
    for (const g of p.groups) {
      next.add(groupKey(p.id, g.id))
    }
  }
  expandedGroups.value = next
}

function expandRiskOnly() {
  expandedGroups.value = defaultExpandedGroupIds(filteredProjects.value)
}

function scrollToToday(smooth = true) {
  const wrap = scrollWrapRef.value
  const offset = timeline.value.todayOffsetPx
  if (!wrap || offset === null) return
  const visibleTimelineW = Math.max(240, wrap.clientWidth - 330)
  const targetLeft = Math.max(0, offset - Math.round(visibleTimelineW * 0.28))
  wrap.scrollTo({
    left: targetLeft,
    behavior: smooth ? 'smooth' : 'auto'
  })
}

watch(zoom, () => {
  void nextTick(() => scrollToToday(false))
})

onMounted(() => {
  void nextTick(() => scrollToToday(false))
})

function scheduledItems(group: SprintGroup): SprintTaskItem[] {
  return group.items.filter((i) => i.has_schedule)
}

function unscheduledItems(group: SprintGroup): SprintTaskItem[] {
  return group.items.filter((i) => !i.has_schedule && !i.done)
}

function doneUnscheduledCount(group: SprintGroup): number {
  return group.items.filter((i) => !i.has_schedule && i.done).length
}

function onCheckboxToggle(item: SprintTaskItem, event: Event) {
  const input = event.target as HTMLInputElement | null
  if (input) input.checked = item.done
  emit('quick-toggle', item)
}

function projectBarGeom(project: SprintProject) {
  const start = project.start_date || project.groups.find((g) => g.start_date)?.start_date || null
  const end = project.target_date || project.end_date || null
  return computeBarGeometry(
    start,
    end,
    timeline.value.startIso,
    timeline.value.totalDays,
    timeline.value.dayWidthPx,
    props.today,
    false
  )
}

function groupBarGeom(group: SprintGroup) {
  return computeBarGeometry(
    group.start_date,
    group.end_date,
    timeline.value.startIso,
    timeline.value.totalDays,
    timeline.value.dayWidthPx,
    props.today,
    false
  )
}

function taskBarGeom(item: SprintTaskItem) {
  return computeBarGeometry(
    item.visual_start_date,
    item.visual_end_date,
    timeline.value.startIso,
    timeline.value.totalDays,
    timeline.value.dayWidthPx,
    props.today,
    !item.done && item.overdue_days > 0
  )
}

function targetLineLeftPx(project: SprintProject): number | null {
  return dateOffsetPx(
    project.target_date,
    timeline.value.startIso,
    timeline.value.totalDays,
    timeline.value.dayWidthPx,
    'end'
  )
}

function barShortLabel(item: SprintTaskItem): string {
  if (item.done) return '已完成'
  if (item.overdue_days > 0) return `逾期${item.overdue_days}天`
  if (item.block_reason) return '阻塞'
  return item.assignee_name || item.assignee
}

function showTooltip(item: SprintTaskItem, event: MouseEvent) {
  hoveredItem.value = item
  const vw = typeof window !== 'undefined' ? window.innerWidth : 1280
  const vh = typeof window !== 'undefined' ? window.innerHeight : 800
  const x = Math.min(vw - 320, Math.max(12, event.clientX + 14))
  const y = Math.min(vh - 200, Math.max(12, event.clientY + 14))
  tooltipPos.value = { x, y }
}

function hideTooltip() {
  hoveredItem.value = null
}
</script>

<template>
  <div class="sgc-root" :class="{ 'is-presenting': presenting }">
    <!-- Toolbar & 4-Color Risk Legend -->
    <div class="sgc-toolbar">
      <div class="sgc-controls">
        <div class="sgc-zoom-group" role="group" aria-label="时间刻度">
          <button
            type="button"
            class="btn btn-sm"
            :class="{ 'btn-primary': zoom === 'day' }"
            @click="zoom = 'day'"
          >
            按天
          </button>
          <button
            type="button"
            class="btn btn-sm"
            :class="{ 'btn-primary': zoom === 'week' }"
            @click="zoom = 'week'"
          >
            按周
          </button>
        </div>
        <button type="button" class="btn btn-sm" @click="scrollToToday(true)">
          定位今天
        </button>
        <button type="button" class="btn btn-sm" @click="expandAll">
          全部展开
        </button>
        <button type="button" class="btn btn-sm" @click="expandRiskOnly">
          仅展开风险
        </button>
      </div>

      <div class="sgc-legend" aria-label="风险图例">
        <span class="sgc-leg-item"><i class="sgc-dot dot-red" />高风险/逾期</span>
        <span class="sgc-leg-item"><i class="sgc-dot dot-orange" />阻塞</span>
        <span class="sgc-leg-item"><i class="sgc-dot dot-yellow" />临期/滞后</span>
        <span class="sgc-leg-item"><i class="sgc-dot dot-green" />正常</span>
        <span class="sgc-leg-item"><i class="sgc-dot dot-done" />已完成</span>
        <span class="sgc-leg-item"><i class="sgc-line-sample line-today" />今日线</span>
        <span class="sgc-leg-item"><i class="sgc-line-sample line-target" />目标日</span>
      </div>
    </div>

    <!-- Empty state -->
    <div v-if="filteredProjects.length === 0 || totalVisibleTasks === 0" class="sgc-empty">
      <template v-if="onlyRisk">
        当前冲刺项目暂无红/橙/黄风险或未排期项，进展健康。
      </template>
      <template v-else>
        暂无可展示的里程碑或事件整改任务。
      </template>
    </div>

    <!-- Unified scrollable Gantt canvas (sticky left tree + timeline right) -->
    <div v-else ref="scrollWrapRef" class="sgc-scroll">
      <div class="sgc-canvas" :style="{ width: `${330 + timeline.totalWidthPx}px` }">
        <!-- Sticky Timeline Header -->
        <div class="sgc-row sgc-header-row">
          <div class="sgc-left sgc-header-left">
            <span>{{ singleProject ? '里程碑 / 事件 / 任务' : '冲刺项目 / 里程碑 / 事件 / 任务' }}</span>
            <span class="t-xs t-3">点击条块改期</span>
          </div>
          <div class="sgc-right sgc-header-right" :style="{ width: `${timeline.totalWidthPx}px` }">
            <!-- Month strip -->
            <div class="sgc-month-strip">
              <div
                v-for="m in timeline.months"
                :key="m.key"
                class="sgc-month-cell"
                :style="{ width: `${m.widthPx}px` }"
              >
                {{ m.label }}
              </div>
            </div>
            <!-- Day strip -->
            <div class="sgc-day-strip">
              <div
                v-for="d in timeline.days"
                :key="d.iso"
                class="sgc-day-cell"
                :class="{
                  'is-weekend': d.isWeekend,
                  'is-today': d.isToday,
                  'is-week-zoom': zoom === 'week'
                }"
                :style="{ width: `${timeline.dayWidthPx}px` }"
                :title="`${d.iso} 周${d.weekdayLabel}`"
              >
                <template v-if="zoom === 'day'">
                  <span class="sgc-day-num t-num">{{ d.dayNum }}</span>
                  <span class="sgc-day-wd">{{ d.isToday ? '今' : d.weekdayLabel }}</span>
                </template>
                <template v-else>
                  <span v-if="d.weekday === 1 || d.isToday || d.isMonthStart" class="sgc-day-num t-num">
                    {{ d.dayNum }}
                  </span>
                </template>
              </div>
            </div>
          </div>
        </div>

        <!-- Project & Group & Task Rows -->
        <template v-for="project in filteredProjects" :key="project.id">
          <!-- Project Row -->
          <div v-if="!singleProject" class="sgc-row sgc-project-row">
            <div class="sgc-left sgc-project-left">
              <span
                class="sgc-proj-dot"
                :style="{ backgroundColor: riskMeta(project.project_risk).barBg }"
              />
              <span class="sgc-proj-name ellipsis" :title="project.name">{{ project.name }}</span>
              <span v-if="project.group_kind === 'events'" class="sgc-mini-tag tag-ev">事件</span>
              <span class="sgc-proj-pct t-num">{{ project.stats.completion_pct }}%</span>
              <span
                v-if="project.target_date"
                class="sgc-target-pill t-num"
                :class="{ 'is-overdue': (project.days_to_target ?? 0) < 0 }"
              >
                {{ formatTargetDelta(project.days_to_target) }}
              </span>
            </div>
            <div class="sgc-right sgc-timeline-cell" :style="{ width: `${timeline.totalWidthPx}px` }">
              <div class="sgc-grid-bg">
                <span
                  v-for="d in timeline.days"
                  :key="d.iso"
                  class="sgc-grid-col"
                  :class="{ 'is-weekend': d.isWeekend, 'is-today-col': d.isToday }"
                  :style="{ width: `${timeline.dayWidthPx}px` }"
                />
              </div>
              <div
                v-if="timeline.todayOffsetPx !== null"
                class="sgc-today-line"
                :style="{ left: `${timeline.todayOffsetPx}px` }"
              />
              <div
                v-if="targetLineLeftPx(project) !== null"
                class="sgc-target-line"
                :style="{ left: `${targetLineLeftPx(project)}px` }"
                :title="`冲刺目标日：${project.target_date}`"
              >
                <span class="sgc-target-flag">目标 {{ project.target_date?.slice(5) }}</span>
              </div>
              <div
                v-if="projectBarGeom(project)"
                class="sgc-project-span"
                :style="{
                  left: `${projectBarGeom(project)!.leftPx}px`,
                  width: `${projectBarGeom(project)!.widthPx}px`
                }"
              />
            </div>
          </div>

          <!-- Group Rows (Milestones or Events) -->
          <template v-for="(group, gIdx) in project.groups" :key="groupKey(project.id, group.id)">
            <div class="sgc-row sgc-group-row" @click="toggleGroup(project.id, group.id)">
              <div class="sgc-left sgc-group-left">
                <span class="sgc-chevron">{{ isExpanded(project.id, group.id) ? '▾' : '▸' }}</span>
                <span class="sgc-group-badge" :class="group.kind === 'event' ? 'badge-ev' : 'badge-ms'">
                  {{ group.kind === 'event' ? (group.level || '事件') : '里程碑' }}
                </span>
                <span class="sgc-group-title ellipsis" :title="group.title">{{ group.title }}</span>
                <span v-if="group.shared_project_count > 1" class="sgc-mini-tag" title="跨项目共享事件">
                  共享
                </span>
                <span class="sgc-group-counts t-num">
                  <span v-if="group.stats.red > 0" class="cnt-red">红{{ group.stats.red }}</span>
                  <span v-if="group.stats.orange > 0" class="cnt-orange">阻{{ group.stats.orange }}</span>
                  <span class="cnt-total">{{ group.stats.done }}/{{ group.stats.total }}</span>
                </span>
              </div>
              <div class="sgc-right sgc-timeline-cell" :style="{ width: `${timeline.totalWidthPx}px` }">
                <div class="sgc-grid-bg">
                  <span
                    v-for="d in timeline.days"
                    :key="d.iso"
                    class="sgc-grid-col"
                    :class="{ 'is-weekend': d.isWeekend, 'is-today-col': d.isToday }"
                    :style="{ width: `${timeline.dayWidthPx}px` }"
                  />
                </div>
                <div
                  v-if="timeline.todayOffsetPx !== null"
                  class="sgc-today-line"
                  :style="{ left: `${timeline.todayOffsetPx}px` }"
                />
                <div
                  v-if="targetLineLeftPx(project) !== null"
                  class="sgc-target-line"
                  :style="{ left: `${targetLineLeftPx(project)}px` }"
                >
                  <span v-if="singleProject && gIdx === 0" class="sgc-target-flag">
                    目标 {{ project.target_date?.slice(5) }}
                  </span>
                </div>
                <div
                  v-if="groupBarGeom(group)"
                  class="sgc-group-bar"
                  :style="{
                    left: `${groupBarGeom(group)!.leftPx}px`,
                    width: `${groupBarGeom(group)!.widthPx}px`
                  }"
                  :title="`${group.title}：${group.start_date || '—'} ~ ${group.end_date || '—'}`"
                />
              </div>
            </div>

            <!-- Scheduled Task Rows -->
            <template v-if="isExpanded(project.id, group.id)">
              <div
                v-for="item in scheduledItems(group)"
                :key="item.id"
                class="sgc-row sgc-task-row"
                :class="{ 'is-done': item.done }"
              >
                <div class="sgc-left sgc-task-left">
                  <input
                    v-if="item.can_toggle"
                    type="checkbox"
                    class="sgc-check"
                    :checked="item.done"
                    :disabled="busyIds?.has(item.id)"
                    :title="item.done ? '取消完成' : '标记完成'"
                    @click.stop
                    @change="onCheckboxToggle(item, $event)"
                  />
                  <span v-else class="sgc-check-placeholder" />
                  <span
                    v-if="item.plan"
                    class="sgc-plan-tag"
                    :class="item.plan === 'short' ? 'plan-short' : 'plan-long'"
                  >
                    {{ item.plan === 'short' ? '短期' : '长期' }}
                  </span>
                  <button
                    type="button"
                    class="sgc-task-name ellipsis"
                    :title="`${item.title}（点击编辑/改期）`"
                    @click="emit('edit-item', item)"
                  >
                    {{ item.title }}
                  </button>
                  <span class="sgc-assignee">{{ item.assignee_name || item.assignee }}</span>
                  <span
                    v-if="item.assignee_overloaded && !item.done"
                    class="sgc-overload"
                    :title="`${item.assignee_name}近3天并行${item.assignee_load_count}项任务`"
                  >
                    ⚡{{ item.assignee_load_count }}
                  </span>
                </div>

                <div class="sgc-right sgc-timeline-cell" :style="{ width: `${timeline.totalWidthPx}px` }">
                  <div class="sgc-grid-bg">
                    <span
                      v-for="d in timeline.days"
                      :key="d.iso"
                      class="sgc-grid-col"
                      :class="{ 'is-weekend': d.isWeekend, 'is-today-col': d.isToday }"
                      :style="{ width: `${timeline.dayWidthPx}px` }"
                    />
                  </div>
                  <div
                    v-if="timeline.todayOffsetPx !== null"
                    class="sgc-today-line"
                    :style="{ left: `${timeline.todayOffsetPx}px` }"
                  />
                  <div
                    v-if="targetLineLeftPx(project) !== null"
                    class="sgc-target-line"
                    :style="{ left: `${targetLineLeftPx(project)}px` }"
                  />

                  <template v-if="taskBarGeom(item)">
                    <!-- Main Gantt bar -->
                    <button
                      type="button"
                      class="sgc-bar"
                      :class="[`risk-${item.risk_level}`, { 'is-clamped-l': taskBarGeom(item)!.clampedLeft, 'is-clamped-r': taskBarGeom(item)!.clampedRight }]"
                      :style="{
                        left: `${taskBarGeom(item)!.leftPx}px`,
                        width: `${taskBarGeom(item)!.widthPx}px`,
                        backgroundColor: riskMeta(item.risk_level).barBg,
                        borderColor: riskMeta(item.risk_level).barBorder
                      }"
                      @click="emit('edit-item', item)"
                      @mouseenter="showTooltip(item, $event)"
                      @mousemove="showTooltip(item, $event)"
                      @mouseleave="hideTooltip"
                    >
                      <span v-if="taskBarGeom(item)!.widthPx >= 44" class="sgc-bar-text ellipsis">
                        {{ barShortLabel(item) }}
                      </span>
                    </button>

                    <!-- Striped overdue trailing bar from due date to today -->
                    <div
                      v-if="taskBarGeom(item)!.overdueLeftPx !== null && taskBarGeom(item)!.overdueWidthPx > 0"
                      class="sgc-overdue-trail"
                      :style="{
                        left: `${taskBarGeom(item)!.overdueLeftPx}px`,
                        width: `${taskBarGeom(item)!.overdueWidthPx}px`
                      }"
                      @click="emit('edit-item', item)"
                      @mouseenter="showTooltip(item, $event)"
                      @mouseleave="hideTooltip"
                    />
                  </template>
                </div>
              </div>

              <!-- Unscheduled tasks callout row (never silently hidden!) -->
              <div v-if="unscheduledItems(group).length > 0" class="sgc-row sgc-unsched-row">
                <div class="sgc-left sgc-unsched-left">
                  <span class="sgc-unsched-flag">⚠ 未设截止日 ({{ unscheduledItems(group).length }})</span>
                </div>
                <div class="sgc-right sgc-unsched-right" :style="{ width: `${timeline.totalWidthPx}px` }">
                  <div class="sgc-unsched-chips">
                    <button
                      v-for="uItem in unscheduledItems(group)"
                      :key="uItem.id"
                      type="button"
                      class="sgc-unsched-chip"
                      @click="emit('edit-item', uItem)"
                    >
                      <span>+ 补排期：{{ uItem.title }}</span>
                      <span class="t-3">· {{ uItem.assignee_name }}</span>
                    </button>
                  </div>
                </div>
              </div>
              <!-- Completed-only unscheduled notice -->
              <div
                v-if="scheduledItems(group).length === 0 && unscheduledItems(group).length === 0 && doneUnscheduledCount(group) > 0"
                class="sgc-row sgc-done-unsched-row"
              >
                <div class="sgc-left sgc-task-left">
                  <span class="t-xs t-3">该分组含 {{ doneUnscheduledCount(group) }} 条已完成且无排期的历史任务</span>
                </div>
                <div class="sgc-right" :style="{ width: `${timeline.totalWidthPx}px` }" />
              </div>
            </template>
          </template>
        </template>
      </div>
    </div>

    <!-- Floating Hover Tooltip Bubble -->
    <div
      v-if="hoveredItem"
      class="sgc-tooltip"
      :style="{ left: `${tooltipPos.x}px`, top: `${tooltipPos.y}px` }"
    >
      <div class="sgc-tt-head">
        <span
          class="sgc-tt-pill"
          :style="{
            color: riskMeta(hoveredItem.risk_level).color,
            backgroundColor: riskMeta(hoveredItem.risk_level).bg,
            borderColor: riskMeta(hoveredItem.risk_level).border
          }"
        >
          {{ riskMeta(hoveredItem.risk_level).label }}
        </span>
        <span class="t-xs t-3">{{ itemKindLabel(hoveredItem) }}</span>
      </div>
      <div class="sgc-tt-title">{{ hoveredItem.title }}</div>
      <div class="sgc-tt-meta">
        <span>负责人：<b>{{ hoveredItem.assignee_name }}</b></span>
        <span class="t-num">
          排期：{{ hoveredItem.start_date || hoveredItem.visual_start_date || '—' }} ~ {{ hoveredItem.end_date || '未设' }}
        </span>
        <span v-if="hoveredItem.jira_key" class="t-num">Jira：{{ hoveredItem.jira_key }}</span>
      </div>
      <ul v-if="hoveredItem.risk_reasons.length > 0" class="sgc-tt-reasons">
        <li v-for="(r, i) in hoveredItem.risk_reasons" :key="i">{{ r }}</li>
      </ul>
      <div class="sgc-tt-hint">点击色条即可快速改期、标阻塞或切换完成</div>
    </div>
  </div>
</template>

<style scoped>
.sgc-root {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.sgc-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 8px 12px;
  background: var(--bg-page);
  border: 1px solid var(--border);
  border-radius: var(--radius);
}

.sgc-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.sgc-zoom-group {
  display: inline-flex;
  gap: 4px;
}

.sgc-legend {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.sgc-leg-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.sgc-dot {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 3px;
}

.dot-red { background: #ff4d4f; }
.dot-orange { background: #fa8c16; }
.dot-yellow { background: #faad14; }
.dot-green { background: #52c41a; }
.dot-done { background: #c9cdd4; }

.sgc-line-sample {
  display: inline-block;
  width: 14px;
  height: 0;
}

.line-today { border-top: 2px solid #ff4d4f; }
.line-target { border-top: 2px dashed #1677ff; }

.sgc-empty {
  padding: 40px 16px;
  text-align: center;
  color: var(--text-3);
  border: 1px dashed var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
}

.sgc-scroll {
  width: 100%;
  overflow-x: auto;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
}

.sgc-canvas {
  position: relative;
  min-width: 100%;
}

.sgc-row {
  display: flex;
  align-items: stretch;
  border-bottom: 1px solid var(--border-2);
}

.sgc-row:last-child {
  border-bottom: none;
}

.sgc-left {
  position: sticky;
  left: 0;
  z-index: 4;
  width: 330px;
  min-width: 330px;
  max-width: 330px;
  box-sizing: border-box;
  border-right: 1px solid var(--border);
  background: var(--bg-card);
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 10px;
}

.sgc-right {
  position: relative;
  flex-shrink: 0;
}

/* Header */
.sgc-header-row {
  background: var(--bg-page);
  border-bottom: 1px solid var(--border);
}

.sgc-header-left {
  background: var(--bg-page);
  justify-content: space-between;
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-2);
  height: 52px;
}

.sgc-header-right {
  display: flex;
  flex-direction: column;
  height: 52px;
}

.sgc-month-strip {
  display: flex;
  height: 22px;
  border-bottom: 1px solid var(--border-2);
}

.sgc-month-cell {
  box-sizing: border-box;
  border-right: 1px solid var(--border);
  font-size: 11px;
  font-weight: 600;
  color: var(--text-2);
  padding: 0 6px;
  display: flex;
  align-items: center;
  overflow: hidden;
  white-space: nowrap;
}

.sgc-day-strip {
  display: flex;
  height: 30px;
}

.sgc-day-cell {
  box-sizing: border-box;
  border-right: 1px solid var(--border-2);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  line-height: 1.1;
  color: var(--text-2);
}

.sgc-day-cell.is-weekend {
  background: rgba(15, 23, 42, 0.03);
  color: var(--text-3);
}

.sgc-day-cell.is-today {
  background: #fff2f0;
  color: #cf1322;
  font-weight: 700;
}

.sgc-day-wd {
  font-size: 10px;
  opacity: 0.75;
}

/* Project row */
.sgc-project-row {
  height: 38px;
  background: #f5f8ff;
}

.sgc-project-left {
  background: #f5f8ff;
  font-weight: 600;
}

.sgc-proj-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  flex-shrink: 0;
}

.sgc-proj-name {
  font-size: var(--fs-sm);
  color: var(--text-1);
  flex: 1;
  min-width: 0;
}

.sgc-proj-pct {
  font-size: 11px;
  color: var(--text-2);
  flex-shrink: 0;
}

.sgc-target-pill {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: var(--radius-full);
  background: var(--primary-bg);
  color: var(--primary-active);
  flex-shrink: 0;
}

.sgc-target-pill.is-overdue {
  background: var(--error-bg);
  color: var(--error-text);
}

.sgc-project-span {
  position: absolute;
  top: 13px;
  height: 12px;
  border-radius: 6px;
  background: rgba(22, 119, 255, 0.16);
  border: 1px solid rgba(22, 119, 255, 0.35);
  z-index: 1;
}

/* Group row */
.sgc-group-row {
  height: 34px;
  cursor: pointer;
  background: #fafbfc;
}

.sgc-group-row:hover .sgc-group-left,
.sgc-group-row:hover {
  background: #f2f5fa;
}

.sgc-group-left {
  background: #fafbfc;
  padding-left: 14px;
}

.sgc-chevron {
  width: 14px;
  font-size: 11px;
  color: var(--text-3);
  flex-shrink: 0;
}

.sgc-group-badge {
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 3px;
  font-weight: 600;
  flex-shrink: 0;
}

.badge-ms {
  background: #edf2ff;
  color: #2f54eb;
}

.badge-ev {
  background: #fff1f0;
  color: #cf1322;
}

.sgc-group-title {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-1);
  flex: 1;
  min-width: 0;
}

.sgc-mini-tag {
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 3px;
  background: var(--border-2);
  color: var(--text-2);
  flex-shrink: 0;
}

.sgc-mini-tag.tag-ev {
  background: #e6f4ff;
  color: #0958d9;
}

.sgc-group-counts {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  flex-shrink: 0;
}

.cnt-red { color: #cf1322; font-weight: 600; }
.cnt-orange { color: #d46b08; font-weight: 600; }
.cnt-total { color: var(--text-3); }

.sgc-group-bar {
  position: absolute;
  top: 13px;
  height: 8px;
  border-radius: 4px;
  background: rgba(78, 89, 105, 0.25);
  border: 1px solid rgba(78, 89, 105, 0.45);
  z-index: 1;
}

/* Task row */
.sgc-task-row {
  height: 34px;
  background: var(--bg-card);
}

.sgc-task-row:hover,
.sgc-task-row:hover .sgc-task-left {
  background: #f8fbff;
}

.sgc-task-row.is-done .sgc-task-name {
  text-decoration: line-through;
  color: var(--text-3);
}

.sgc-task-left {
  padding-left: 26px;
}

.sgc-check {
  margin: 0;
  cursor: pointer;
  flex-shrink: 0;
}

.sgc-check-placeholder {
  width: 13px;
  flex-shrink: 0;
}

.sgc-plan-tag {
  font-size: 10px;
  padding: 1px 4px;
  border-radius: 3px;
  font-weight: 600;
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

.sgc-task-name {
  border: none;
  background: transparent;
  padding: 0;
  text-align: left;
  font-size: var(--fs-xs);
  color: var(--text-1);
  cursor: pointer;
  flex: 1;
  min-width: 0;
}

.sgc-task-name:hover {
  color: var(--primary);
  text-decoration: underline;
}

.sgc-assignee {
  font-size: 11px;
  color: var(--text-3);
  flex-shrink: 0;
  max-width: 56px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sgc-overload {
  font-size: 10px;
  padding: 1px 4px;
  border-radius: var(--radius-full);
  background: #fff1f0;
  color: #cf1322;
  font-weight: 700;
  flex-shrink: 0;
}

/* Grid & Vertical Lines */
.sgc-timeline-cell {
  overflow: hidden;
}

.sgc-grid-bg {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  display: flex;
  pointer-events: none;
}

.sgc-grid-col {
  box-sizing: border-box;
  height: 100%;
  border-right: 1px solid var(--border-2);
}

.sgc-grid-col.is-weekend {
  background: rgba(15, 23, 42, 0.025);
}

.sgc-grid-col.is-today-col {
  background: rgba(255, 77, 79, 0.05);
}

.sgc-today-line {
  position: absolute;
  top: 0;
  bottom: 0;
  width: 2px;
  background: #ff4d4f;
  z-index: 2;
  pointer-events: none;
}

.sgc-target-line {
  position: absolute;
  top: 0;
  bottom: 0;
  width: 0;
  border-left: 2px dashed #1677ff;
  z-index: 2;
  pointer-events: none;
}

.sgc-target-flag {
  position: absolute;
  top: 2px;
  left: 4px;
  font-size: 10px;
  font-weight: 600;
  color: #0958d9;
  background: rgba(230, 244, 255, 0.94);
  padding: 1px 5px;
  border-radius: 3px;
  white-space: nowrap;
}

/* Task bars */
.sgc-bar {
  position: absolute;
  top: 6px;
  height: 22px;
  border-radius: 5px;
  border: 1px solid transparent;
  padding: 0 6px;
  display: flex;
  align-items: center;
  cursor: pointer;
  z-index: 3;
  box-sizing: border-box;
  transition: transform 0.12s ease, box-shadow 0.12s ease;
}

.sgc-bar:hover {
  transform: translateY(-1px);
  box-shadow: 0 3px 10px rgba(15, 23, 42, 0.2);
}

.sgc-bar.is-clamped-l {
  border-top-left-radius: 0;
  border-bottom-left-radius: 0;
}

.sgc-bar.is-clamped-r {
  border-top-right-radius: 0;
  border-bottom-right-radius: 0;
}

.sgc-bar-text {
  font-size: 11px;
  font-weight: 600;
  color: #ffffff;
  text-shadow: 0 1px 1px rgba(0, 0, 0, 0.18);
}

.sgc-bar.risk-done .sgc-bar-text {
  color: #4e5969;
  text-shadow: none;
}

.sgc-overdue-trail {
  position: absolute;
  top: 9px;
  height: 16px;
  border-radius: 0 4px 4px 0;
  background-image: repeating-linear-gradient(
    -45deg,
    rgba(255, 77, 79, 0.34),
    rgba(255, 77, 79, 0.34) 5px,
    rgba(255, 77, 79, 0.12) 5px,
    rgba(255, 77, 79, 0.12) 10px
  );
  border: 1px dashed #ff4d4f;
  border-left: none;
  z-index: 2;
  cursor: pointer;
}

/* Unscheduled row */
.sgc-unsched-row {
  min-height: 34px;
  background: #fffbe6;
}

.sgc-unsched-left {
  background: #fffbe6;
  padding-left: 26px;
}

.sgc-unsched-flag {
  font-size: 11px;
  font-weight: 600;
  color: #ad8b00;
}

.sgc-unsched-right {
  display: flex;
  align-items: center;
  padding: 4px 10px;
}

.sgc-unsched-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.sgc-unsched-chip {
  border: 1px solid #ffe58f;
  background: #ffffff;
  color: var(--text-1);
  border-radius: var(--radius-full);
  padding: 2px 10px;
  font-size: 11px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.sgc-unsched-chip:hover {
  border-color: var(--primary);
  color: var(--primary);
}

/* Floating Tooltip */
.sgc-tooltip {
  position: fixed;
  z-index: 9999;
  width: 296px;
  padding: 10px 12px;
  border-radius: var(--radius);
  background: #ffffff;
  border: 1px solid var(--border);
  box-shadow: var(--shadow-2);
  pointer-events: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.sgc-tt-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.sgc-tt-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 1px 7px;
  border-radius: var(--radius-full);
  border: 1px solid transparent;
}

.sgc-tt-title {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
  line-height: 1.35;
}

.sgc-tt-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.sgc-tt-reasons {
  margin: 0;
  padding-left: 16px;
  font-size: var(--fs-xs);
  color: #cf1322;
}

.sgc-tt-hint {
  font-size: 11px;
  color: var(--text-3);
  border-top: 1px solid var(--border-2);
  padding-top: 5px;
}

/* Presentation mode boost */
.sgc-root.is-presenting .sgc-task-row,
.sgc-root.is-presenting .sgc-group-row {
  height: 38px;
}

.sgc-root.is-presenting .sgc-bar {
  top: 7px;
  height: 24px;
}
</style>
