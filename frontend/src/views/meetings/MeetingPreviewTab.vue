<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import AppDrawer from '@/components/AppDrawer.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import type { Meeting, MeetingProject, MeetingReviewItem, Project } from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { useAppStore } from '@/stores/app'
import { buildMeetingPath, buildProjectDetailLocation, parsePositiveIntQuery, restoredPageSize } from '@/router/navigation'
import { projectStatusLabel, shortDate } from '@/utils/format'

const props = defineProps<{
  meeting: Meeting
  allProjects: Project[]
  savingAgenda: boolean
  initialPage?: number
}>()

const emit = defineEmits<{
  (
    e: 'update-agenda',
    payload: {
      items: Array<{ project_id: number; minutes: number }>
      excluded_ids: number[]
    }
  ): void
  (e: 'select-project', projectId: number, targetView: 'reporter'): void
  (e: 'update:page', page: number): void
}>()

const store = useAppStore()

const isDraft = computed(() => props.meeting.status === 'draft')
const isEnded = computed(() => props.meeting.status === 'ended')
const canEditAgenda = computed(
  () => isDraft.value && store.canControlMeeting(props.meeting) && !isEnded.value
)

function canEditProjectReport(p: MeetingProject): boolean {
  return store.canEditMeetingReport(props.meeting, p)
}

const projects = computed<MeetingProject[]>(() => props.meeting.projects || [])
const totalMinutes = computed(() =>
  projects.value.reduce((sum, p) => sum + (Number(p.minutes) || 5), 0)
)
const returnQuery = useRoute().query
const agendaPager = useClientPagination(projects, restoredPageSize(returnQuery.sz, [10, 20, 50]))

if (props.initialPage && props.initialPage > 1) {
  agendaPager.page.value = props.initialPage
}

watch(
  () => props.initialPage,
  (pg) => {
    const normalized = pg && pg > 0 ? pg : 1
    if (agendaPager.page.value !== normalized) {
      agendaPager.page.value = normalized
    }
  }
)

watch(
  () => agendaPager.page.value,
  (pg) => {
    emit('update:page', pg)
  }
)

function projectDetailLocationFor(projectId: number) {
  return buildProjectDetailLocation(projectId, {
    from: buildMeetingPath(props.meeting.id, {
      view: 'preview',
      p: projectId,
      pg: agendaPager.page.value,
      list: {
        sz: agendaPager.pageSize.value === 10 ? undefined : agendaPager.pageSize.value,
        review: reviewDrawerOpen.value ? reviewFilter.value : undefined,
        rp: reviewDrawerOpen.value && reviewPager.page.value > 1 ? reviewPager.page.value : undefined,
        rs: reviewDrawerOpen.value && reviewPager.pageSize.value !== 10 ? reviewPager.pageSize.value : undefined
      }
    }),
    mid: props.meeting.id
  })
}

const minuteOptions = [5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60]

// Review summary & drawer
const savedReview = returnQuery.review
const reviewDrawerOpen = ref(Boolean(savedReview && props.meeting.review?.meeting_id))
const reviewFilter = ref<'all' | 'done' | 'open' | 'overdue'>(
  savedReview === 'open' || savedReview === 'overdue' || savedReview === 'done' ? savedReview : 'all'
)

const hasPreviousMeeting = computed(() => Boolean(props.meeting.review?.meeting_id))
const reviewItems = computed<MeetingReviewItem[]>(() => props.meeting.review?.items || [])

const reviewSummary = computed(() => {
  const items = reviewItems.value
  let done = 0
  let open = 0
  let overdue = 0
  for (const it of items) {
    if (it.current_status === 'done') {
      done++
    } else {
      open++
      if (it.current_status !== 'deleted' && it.overdue) {
        overdue++
      }
    }
  }
  return {
    total: items.length,
    done,
    open,
    overdue
  }
})

const filteredReviewItems = computed(() => {
  const items = reviewItems.value
  if (reviewFilter.value === 'done') {
    return items.filter((it) => it.current_status === 'done')
  }
  if (reviewFilter.value === 'open') {
    return items.filter((it) => it.current_status !== 'done')
  }
  if (reviewFilter.value === 'overdue') {
    return items.filter(
      (it) => it.current_status !== 'done' && it.current_status !== 'deleted' && it.overdue
    )
  }
  return items
})

const reviewPager = useClientPagination(filteredReviewItems, restoredPageSize(returnQuery.rs, [10, 20, 50]))
reviewPager.page.value = parsePositiveIntQuery(returnQuery.rp) || 1

watch(reviewFilter, () => {
  reviewPager.resetPage()
})

function openReviewDrawer(filter: 'all' | 'done' | 'open' | 'overdue' = 'all') {
  if (!hasPreviousMeeting.value) return
  reviewFilter.value = filter
  reviewPager.resetPage()
  reviewDrawerOpen.value = true
}

function projectNameById(pid: number): string {
  const inMeeting = projects.value.find((p) => p.id === pid)
  if (inMeeting) return inMeeting.name
  const inAll = props.allProjects.find((p) => p.id === pid)
  return inAll ? inAll.name : `项目 #${pid}`
}

function currentStatusBadge(item: MeetingReviewItem): { cls: string; label: string } {
  if (item.current_status === 'done') return { cls: 'tag-success', label: '现已完成' }
  if (item.current_status === 'deleted') return { cls: 'tag-default', label: '已删除' }
  if (item.overdue) return { cls: 'tag-error', label: '仍逾期' }
  if (item.current_status === 'doing') return { cls: 'tag-processing', label: '进行中' }
  return { cls: 'tag-warning', label: '仍未开始' }
}

// Agenda manipulation
function clampMinutes(v: number): number {
  const rounded = Math.round((Number(v) || 5) / 5) * 5
  return Math.max(5, Math.min(60, rounded))
}

function emitAgendaItems(
  nextItems: Array<{ project_id: number; minutes: number }>,
  nextExcluded: number[]
) {
  const itemSet = new Set(nextItems.map((x) => x.project_id))
  const cleanExcluded = Array.from(new Set(nextExcluded)).filter((id) => !itemSet.has(id))
  emit('update-agenda', {
    items: nextItems,
    excluded_ids: cleanExcluded
  })
}

function moveItem(realIndex: number, delta: -1 | 1) {
  if (!canEditAgenda.value || props.savingAgenda) return
  const target = realIndex + delta
  if (target < 0 || target >= projects.value.length) return
  const list = projects.value.map((p) => ({
    project_id: p.id,
    minutes: clampMinutes(p.minutes)
  }))
  const tmp = list[realIndex]!
  list[realIndex] = list[target]!
  list[target] = tmp
  agendaPager.goToIndex(target)
  emitAgendaItems(list, props.meeting.excluded_ids || [])
}

function changeMinutes(projectId: number, rawMinutes: number) {
  if (!canEditAgenda.value || props.savingAgenda) return
  const mins = clampMinutes(rawMinutes)
  const list = projects.value.map((p) => ({
    project_id: p.id,
    minutes: p.id === projectId ? mins : clampMinutes(p.minutes)
  }))
  emitAgendaItems(list, props.meeting.excluded_ids || [])
}

function excludeProject(projectId: number) {
  if (!canEditAgenda.value || props.savingAgenda) return
  const list = projects.value
    .filter((p) => p.id !== projectId)
    .map((p) => ({
      project_id: p.id,
      minutes: clampMinutes(p.minutes)
    }))
  const nextExcluded = [...(props.meeting.excluded_ids || []), projectId]
  emitAgendaItems(list, nextExcluded)
}

function includeProject(projectId: number) {
  if (!canEditAgenda.value || props.savingAgenda) return
  const list = [
    ...projects.value.map((p) => ({
      project_id: p.id,
      minutes: clampMinutes(p.minutes)
    })),
    { project_id: projectId, minutes: 5 }
  ]
  const nextExcluded = (props.meeting.excluded_ids || []).filter((id) => id !== projectId)
  emitAgendaItems(list, nextExcluded)
}

const unpulledSearch = ref('')

const unpulledProjects = computed(() => {
  const agendaIds = new Set(projects.value.map((p) => p.id))
  const excludedSet = new Set(props.meeting.excluded_ids || [])
  return props.allProjects
    .filter((p) => !agendaIds.has(p.id))
    .map((p) => {
      const wasExcluded = excludedSet.has(p.id)
      let reason = '本期无匹配事件、待办或汇报'
      if (wasExcluded) {
        reason = '已手动移出本场议程'
      } else if (p.status !== 'active') {
        reason = `项目状态为「${projectStatusLabel(p.status)}」`
      }
      return {
        project: p,
        wasExcluded,
        reason
      }
    })
    .sort((a, b) => {
      if (a.wasExcluded !== b.wasExcluded) return a.wasExcluded ? -1 : 1
      if ((a.project.status === 'active') !== (b.project.status === 'active')) {
        return a.project.status === 'active' ? -1 : 1
      }
      return a.project.id - b.project.id
    })
})

const filteredUnpulledProjects = computed(() => {
  const q = unpulledSearch.value.trim().toLowerCase()
  if (!q) return unpulledProjects.value
  return unpulledProjects.value.filter(({ project }) => {
    const hay = `${project.name} ${store.groupName(project.group_id)} ${store.personName(project.reporter)} ${project.reporter}`.toLowerCase()
    return hay.includes(q)
  })
})

const unpulledPager = useClientPagination(filteredUnpulledProjects, 10)

watch(unpulledSearch, () => {
  unpulledPager.resetPage()
})

watch(
  () => props.meeting.id,
  () => {
    const nextPg = props.initialPage && props.initialPage > 0 ? props.initialPage : 1
    agendaPager.page.value = nextPg
    unpulledSearch.value = ''
    unpulledPager.resetPage()
    reviewPager.resetPage()
  }
)
</script>

<template>
  <div>
    <!-- 上期回顾卡 -->
    <div
      v-if="hasPreviousMeeting"
      class="review-card"
      role="button"
      tabindex="0"
      @click="openReviewDrawer('all')"
      @keydown.enter="openReviewDrawer('all')"
    >
      <div>
        <div class="t-body t-1" style="font-weight: 600">上期遗留回顾</div>
        <div class="t-xs t-3 mt-1">上期未完成待办的最新状态</div>
      </div>

      <div class="review-metrics" @click.stop>
        <button type="button" class="metric-btn" @click="openReviewDrawer('all')">
          <span class="v t-primary">{{ reviewSummary.total }}</span>
          <span class="k">上期遗留总数</span>
        </button>
        <button type="button" class="metric-btn" @click="openReviewDrawer('done')">
          <span class="v" style="color: var(--success)">{{ reviewSummary.done }}</span>
          <span class="k">现已完成</span>
        </button>
        <button type="button" class="metric-btn" @click="openReviewDrawer('open')">
          <span class="v t-1">{{ reviewSummary.open }}</span>
          <span class="k">仍未完成</span>
        </button>
        <button type="button" class="metric-btn" @click="openReviewDrawer('overdue')">
          <span class="v" :style="{ color: reviewSummary.overdue > 0 ? 'var(--error)' : 'var(--text-2)' }">
            {{ reviewSummary.overdue }}
          </span>
          <span class="k">其中逾期</span>
        </button>
      </div>

      <span class="t-sm t-primary" style="margin-left: auto; font-weight: 500">查看明细 ›</span>
    </div>

    <div v-else class="review-card review-empty">
      <div>
        <div class="t-body t-2" style="font-weight: 500">上期遗留回顾 · 暂无历史对比</div>
        <div class="t-xs t-3 mt-1">本场结会冻结快照后，下期自动生成对比</div>
      </div>
    </div>

    <!-- 本场议程表 -->
    <div class="panel" style="padding: 0; overflow: hidden">
      <div class="agenda-hd">
        <div class="flex items-center gap-2">
          <h3 class="t-h3">本场议程（{{ projects.length }}）</h3>
          <span v-if="savingAgenda" class="tag tag-processing">保存中…</span>
        </div>
        <div class="t-sm t-3">
          预计总时长 <b class="t-num t-1">{{ totalMinutes }}</b> 分钟
          <template v-if="canEditAgenda"> · 调整仅影响本场议程，不改动原项目</template>
          <template v-else-if="meeting.status === 'locked' || meeting.status === 'live'"> · 议程顺序已锁定</template>
        </div>
      </div>

      <div v-if="projects.length === 0" class="empty">
        <div class="ico">◈</div>
        <p>本期没有拉取到项目{{ canEditAgenda ? '，请从下方项目列表手动加入' : '' }}</p>
      </div>

      <template v-else>
        <div class="table-wrap">
          <table class="table agenda-table">
            <thead>
              <tr>
                <th class="col-seq">#</th>
                <th class="col-proj">项目名称</th>
                <th class="col-reporter">汇报人</th>
                <th class="col-num">待办</th>
                <th class="col-num">逾期</th>
                <th class="col-num">阻塞</th>
                <th class="col-report-status">汇报状态</th>
                <th class="col-mins">预计用时</th>
                <th class="col-op" :class="{ 'col-op-draft': canEditAgenda, 'col-op-readonly': !canEditAgenda }">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="{ item: p, index: realIdx } in agendaPager.indexedItems.value" :key="p.id">
                <td class="t-num t-3 col-seq">{{ realIdx + 1 }}</td>
                <td class="col-proj">
                  <div class="flex items-center gap-2" style="flex-wrap: wrap">
                    <span
                      class="proj-link"
                      @click="emit('select-project', p.id, 'reporter')"
                    >
                      {{ p.name }}
                    </span>
                    <span
                      v-if="meeting.current_project_id === p.id && (meeting.status === 'live' || meeting.status === 'locked')"
                      class="tag tag-processing"
                    >
                      当前投屏
                    </span>
                  </div>
                  <div class="t-xs t-3 mt-1">
                    {{ store.groupName(p.group_id) }}
                    <span v-if="p.meeting_events?.length"> · 本场 {{ p.meeting_events.length }} 起事件</span>
                    <span> · </span>
                    <RouterLink :to="projectDetailLocationFor(p.id)" class="t-xs">
                      项目详情
                    </RouterLink>
                  </div>
                </td>
                <td class="t-2">{{ store.personName(p.reporter) }}</td>
                <td class="t-num" style="text-align: right">{{ p.stats?.total ?? 0 }}</td>
                <td
                  class="t-num"
                  :style="{
                    textAlign: 'right',
                    color: (p.stats?.overdue ?? 0) > 0 ? 'var(--error)' : 'inherit',
                    fontWeight: (p.stats?.overdue ?? 0) > 0 ? '600' : '400'
                  }"
                >
                  {{ p.stats?.overdue ?? 0 }}
                </td>
                <td
                  class="t-num"
                  :style="{
                    textAlign: 'right',
                    color: (p.stats?.blocked ?? 0) > 0 ? 'var(--warning-text)' : 'inherit',
                    fontWeight: (p.stats?.blocked ?? 0) > 0 ? '600' : '400'
                  }"
                >
                  {{ p.stats?.blocked ?? 0 }}
                </td>
                <td>
                  <span v-if="p.report?.submitted" class="tag tag-success">已就绪</span>
                  <span v-else class="tag tag-default">未提交</span>
                </td>
                <td>
                  <select
                    v-if="canEditAgenda"
                    class="select agenda-min-select"
                    :disabled="savingAgenda"
                    :value="p.minutes || 5"
                    @change="changeMinutes(p.id, Number(($event.target as HTMLSelectElement).value))"
                  >
                    <option v-for="m in minuteOptions" :key="m" :value="m">{{ m }} 分钟</option>
                  </select>
                  <span v-else class="t-num t-sm t-2">{{ p.minutes || 5 }} 分钟</span>
                </td>
                <td class="col-op">
                  <div class="agenda-op-group">
                    <template v-if="canEditAgenda">
                      <button
                        type="button"
                        class="btn btn-sm agenda-op-btn"
                        title="上移讲解顺序"
                        :disabled="realIdx === 0 || savingAgenda"
                        @click="moveItem(realIdx, -1)"
                      >
                        上移
                      </button>
                      <button
                        type="button"
                        class="btn btn-sm agenda-op-btn"
                        title="下移讲解顺序"
                        :disabled="realIdx === projects.length - 1 || savingAgenda"
                        @click="moveItem(realIdx, 1)"
                      >
                        下移
                      </button>
                      <button
                        type="button"
                        class="btn btn-sm agenda-op-btn agenda-op-danger"
                        title="仅移出本场会议议程，不删除原项目"
                        :disabled="savingAgenda"
                        @click="excludeProject(p.id)"
                      >
                        移出
                      </button>
                    </template>
                    <button
                      type="button"
                      class="btn btn-sm agenda-report-btn"
                      :class="canEditProjectReport(p) ? 'btn-primary' : 'btn-report-view'"
                      @click="emit('select-project', p.id, 'reporter')"
                    >
                      {{ canEditProjectReport(p) ? '进入汇报' : '查看汇报' }}
                    </button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="panel-pg-footer">
          <CompactPagination
            v-model:page="agendaPager.page.value"
            v-model:page-size="agendaPager.pageSize.value"
            :total="agendaPager.total.value"
            :page-sizes="[10, 20, 50]"
            unit="个项目"
          />
        </div>
      </template>
    </div>

    <!-- 未拉取 / 已排除项目区（筹备态展示） -->
    <div v-if="isDraft && unpulledProjects.length > 0" class="panel mt-4">
      <div class="flex items-center justify-between mb-3 gap-2" style="flex-wrap: wrap">
        <div>
          <h3 class="t-h3">未拉取 / 已排除项目（{{ unpulledProjects.length }}）</h3>
          <div class="t-xs t-3 mt-1">
            {{
              canEditAgenda
                ? '手动加入仅影响本场议程，不改动原项目状态'
                : '仅系统管理员、SRE 或主持人可调整议程'
            }}
          </div>
        </div>
        <input
          v-model="unpulledSearch"
          type="search"
          class="input unpulled-search"
          placeholder="搜索项目名 / 汇报人 / 分组"
        />
      </div>

      <div v-if="filteredUnpulledProjects.length === 0" class="t-xs t-3" style="padding: 8px 0">
        没有匹配的可添加项目
      </div>

      <div v-else class="unpulled-list">
        <div v-for="item in unpulledPager.items.value" :key="item.project.id" class="unpulled-row">
          <div class="flex-1" style="min-width: 0">
            <span class="t-body t-1" style="font-weight: 500">{{ item.project.name }}</span>
            <span class="t-xs t-3" style="margin-left: 8px">
              {{ store.groupName(item.project.group_id) }} · 汇报人 {{ store.personName(item.project.reporter) }}
            </span>
          </div>
          <span class="tag" :class="item.wasExcluded ? 'tag-warning' : 'tag-default'">
            {{ item.reason }}
          </span>
          <button
            v-if="canEditAgenda"
            type="button"
            class="btn btn-sm"
            :disabled="savingAgenda"
            @click="includeProject(item.project.id)"
          >
            + 加入议程
          </button>
        </div>

        <CompactPagination
          v-model:page="unpulledPager.page.value"
          v-model:page-size="unpulledPager.pageSize.value"
          :total="unpulledPager.total.value"
          :page-sizes="[10, 20, 50]"
          unit="个项目"
          compact
        />
      </div>
    </div>

    <!-- 上期回顾明细抽屉 -->
    <AppDrawer
      :open="reviewDrawerOpen"
      title="上期遗留待办回顾明细"
      width="680px"
      @close="reviewDrawerOpen = false"
    >
      <div class="mb-3">
        <div class="t-sm t-2 mb-3">
          以下为上期结会时未完成待办的最新状态：
        </div>
        <div class="chip-group">
          <button
            type="button"
            class="chip"
            :class="{ active: reviewFilter === 'all' }"
            @click="reviewFilter = 'all'"
          >
            <span>全部</span>
            <span class="cnt">{{ reviewSummary.total }}</span>
          </button>
          <button
            type="button"
            class="chip"
            :class="{ active: reviewFilter === 'open' }"
            @click="reviewFilter = 'open'"
          >
            <span>仍未完成</span>
            <span class="cnt">{{ reviewSummary.open }}</span>
          </button>
          <button
            type="button"
            class="chip"
            :class="{ active: reviewFilter === 'overdue' }"
            @click="reviewFilter = 'overdue'"
          >
            <span>其中逾期</span>
            <span class="cnt">{{ reviewSummary.overdue }}</span>
          </button>
          <button
            type="button"
            class="chip"
            :class="{ active: reviewFilter === 'done' }"
            @click="reviewFilter = 'done'"
          >
            <span>现已完成</span>
            <span class="cnt">{{ reviewSummary.done }}</span>
          </button>
        </div>
      </div>

      <div v-if="filteredReviewItems.length === 0" class="empty" style="padding: var(--sp-8)">
        <p>该筛选条件下暂无上期遗留待办</p>
      </div>

      <template v-else>
        <div class="table-wrap">
          <table class="table">
            <thead>
              <tr>
                <th>待办标题</th>
                <th style="width: 9em">所属项目</th>
                <th style="width: 6em">跟进人</th>
                <th style="width: 7.5em">截止日期</th>
                <th style="width: 6.5em">现状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="it in reviewPager.items.value" :key="it.id">
                <td>
                  <div class="t-1">{{ it.title }}</div>
                  <div v-if="it.block_reason && it.current_status !== 'done'" class="t-xs t-error mt-1">
                    阻塞：{{ it.block_reason }}
                  </div>
                </td>
                <td class="t-sm t-2">
                  <RouterLink
                    :to="projectDetailLocationFor(it.project_id)"
                    @click="reviewDrawerOpen = false"
                  >
                    {{ projectNameById(it.project_id) }}
                  </RouterLink>
                </td>
                <td class="t-sm t-2">{{ store.personName(it.assignee) }}</td>
                <td class="t-num t-sm">{{ shortDate(it.end_date) }}</td>
                <td>
                  <span class="tag" :class="currentStatusBadge(it).cls">
                    {{ currentStatusBadge(it).label }}
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <CompactPagination
          v-model:page="reviewPager.page.value"
          v-model:page-size="reviewPager.pageSize.value"
          :total="reviewPager.total.value"
          :page-sizes="[10, 20, 50]"
          unit="条"
          compact
        />
      </template>

      <template #footer>
        <button type="button" class="btn" @click="reviewDrawerOpen = false">关闭</button>
      </template>
    </AppDrawer>
  </div>
</template>

<style scoped>
.review-card {
  display: flex;
  align-items: center;
  gap: var(--sp-5);
  flex-wrap: wrap;
  background: linear-gradient(90deg, var(--primary-bg), var(--bg-card));
  border: 1px solid var(--primary-border);
  border-radius: var(--radius-lg);
  padding: var(--sp-4) var(--sp-5);
  margin-bottom: var(--sp-4);
  cursor: pointer;
}

.review-card.review-empty {
  cursor: default;
  background: var(--bg-card);
  border-color: var(--border);
}

.review-metrics {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.metric-btn {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 4px 12px;
  border: 1px solid transparent;
  border-radius: var(--radius);
  background: var(--bg-card);
  cursor: pointer;
  transition: 0.15s;
}

.metric-btn:hover {
  border-color: var(--primary);
  background: var(--bg-card);
}

.metric-btn .v {
  font-size: var(--fs-h2);
  font-weight: 700;
  font-family: var(--font-num);
  line-height: 1.2;
}

.metric-btn .k {
  font-size: var(--fs-xs);
  color: var(--text-2);
  margin-top: 2px;
}

.agenda-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  padding: var(--sp-4) var(--sp-5);
  border-bottom: 1px solid var(--border-2);
}

.agenda-table th,
.agenda-table td {
  padding: var(--sp-2) 10px;
}

.agenda-table th:first-child,
.agenda-table td:first-child {
  padding-left: var(--sp-4);
}

.agenda-table th:last-child,
.agenda-table td:last-child {
  padding-right: var(--sp-4);
}

.agenda-table .col-seq {
  width: 2.8em;
}

.agenda-table .col-proj {
  min-width: 12em;
  word-break: break-word;
}

.agenda-table .col-reporter {
  width: 6em;
}

.agenda-table .col-num {
  width: 3.8em;
  text-align: right;
}

.agenda-table .col-report-status {
  width: 5.6em;
}

.agenda-table .col-mins {
  width: 6.4em;
}

.agenda-table .col-op-draft {
  width: 15.5em;
}

.agenda-table .col-op-readonly {
  width: 7.5em;
}

.agenda-min-select {
  min-height: var(--ctl-sm);
  height: auto;
  padding: 0.15em 6px;
  font-size: var(--fs-xs);
  width: clamp(72px, 5.6em, 102px);
}

.proj-link {
  font-weight: 500;
  color: var(--text-1);
  cursor: pointer;
  word-break: break-word;
}

.proj-link:hover {
  color: var(--primary);
  text-decoration: underline;
}

.agenda-op-group {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 4px;
  white-space: nowrap;
}

.agenda-op-btn {
  min-height: var(--ctl-sm);
  height: auto;
  padding: 0.15em 0.5em;
  font-size: var(--fs-xs);
}

.agenda-report-btn {
  min-height: var(--ctl-sm);
  height: auto;
  padding: 0.15em 0.7em;
  font-size: var(--fs-xs);
  font-weight: 500;
}

.agenda-op-danger:hover:not(:disabled) {
  border-color: var(--error);
  color: var(--error);
}

.unpulled-search {
  width: clamp(190px, 16vw, 280px);
}

.btn-report-view {
  color: var(--primary);
  border-color: var(--primary);
  background: var(--primary-bg);
  font-weight: 500;
}

.btn-report-view:hover:not(:disabled) {
  background: var(--bg-card);
  border-color: var(--primary);
  color: var(--primary);
}

.unpulled-list {
  display: flex;
  flex-direction: column;
}

.unpulled-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-2) 0;
  border-bottom: 1px solid var(--border-2);
}

.unpulled-row:last-child {
  border-bottom: none;
}

.mt-1 {
  margin-top: 2px;
}

.panel-pg-footer {
  padding: 0 var(--sp-5) var(--sp-2);
  border-top: 1px solid var(--border-2);
}
</style>
