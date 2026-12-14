<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import type { RouteLocationRaw } from 'vue-router'
import { api } from '@/api/client'
import type { ListRead } from '@/api/listReads'
import type { Meeting, Project, Todo } from '@/api/types'
import CompactPagination from '@/components/CompactPagination.vue'
import ProgressBar from '@/components/ProgressBar.vue'
import { useClientPagination } from '@/composables/useClientPagination'
import { buildMeetingPath, buildProjectDetailLocation } from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import type { LiveSyncEvent } from '@/stores/app'
import {
  calcRate,
  formatDateTime,
  meetingKindLabel,
  meetingStatusLabel,
  meetingStatusTagClass,
  priorityLabel,
  priorityTagClass,
  priorityWeight,
  shortDate,
  shortMd,
  todoStatusMeta
} from '@/utils/format'

const store = useAppStore()
const router = useRouter()

const loading = ref(true)
const detailsLoading = ref(false)
const projects = ref<Project[]>([])
const todos = ref<Todo[]>([])
const meetings = ref<Meeting[]>([])
const activeMeetingDetails = ref<Record<number, Meeting>>({})

const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']

const todayHeaderText = computed(() => {
  const now = new Date()
  const y = now.getFullYear()
  const m = now.getMonth() + 1
  const d = now.getDate()
  const wk = WEEKDAYS[now.getDay()]
  return `今天是 ${y}年${m}月${d}日 ${wk}`
})

const currentUserId = computed(() => store.state.user?.id || '')

const projectMap = computed(() => {
  const map = new Map<number, Project>()
  for (const p of projects.value) {
    map.set(p.id, p)
  }
  return map
})

function projectNameOf(projectId: number): string {
  return projectMap.value.get(projectId)?.name || `项目 #${projectId}`
}

const projectTodoStats = computed(() => {
  const map = new Map<
    number,
    { total: number; open: number; done: number; overdue: number; rate: number | null }
  >()
  for (const p of projects.value) {
    map.set(p.id, { total: 0, open: 0, done: 0, overdue: 0, rate: null })
  }
  for (const t of todos.value) {
    let st = map.get(t.project_id)
    if (!st) {
      st = { total: 0, open: 0, done: 0, overdue: 0, rate: null }
      map.set(t.project_id, st)
    }
    st.total += 1
    if (t.status === 'done') {
      st.done += 1
    } else {
      st.open += 1
      if (t.overdue) st.overdue += 1
    }
  }
  for (const st of map.values()) {
    st.rate = calcRate(st.done, st.total)
  }
  return map
})

const myOpenTodos = computed(() => {
  const uid = currentUserId.value
  if (!uid) return []
  return todos.value
    .filter((t) => t.assignee === uid && t.status !== 'done')
    .slice()
    .sort((a, b) => {
      if (a.overdue !== b.overdue) return a.overdue ? -1 : 1
      const pw = priorityWeight(a.priority) - priorityWeight(b.priority)
      if (pw !== 0) return pw
      const da = a.end_date || '9999-99-99'
      const db = b.end_date || '9999-99-99'
      if (da !== db) return da < db ? -1 : 1
      return a.id - b.id
    })
})

const myOverdueTodos = computed(() => myOpenTodos.value.filter((t) => t.overdue))

const myProjects = computed(() => {
  const uid = currentUserId.value
  if (!uid) return []
  return projects.value
    .filter(
      (p) =>
        !p.deleted &&
        !store.isArchivedProject(p) &&
        p.status === 'active' &&
        store.involvesProject(p)
    )
    .map((p) => {
      const st = projectTodoStats.value.get(p.id) || {
        total: 0,
        open: 0,
        done: 0,
        overdue: 0,
        rate: null
      }
      return { project: p, stats: st }
    })
    .sort((a, b) => b.stats.overdue - a.stats.overdue || b.stats.open - a.stats.open)
})

interface PendingActionItem {
  key: string
  badge: string
  badgeCls: string
  title: string
  meta: string
  actionText: string
  to: RouteLocationRaw
}

const pendingItems = computed<PendingActionItem[]>(() => {
  const uid = currentUserId.value
  if (!uid) return []

  const list: PendingActionItem[] = []

  // 1. Overdue todos assigned to me (placed at top per requirement)
  for (const t of myOverdueTodos.value) {
    list.push({
      key: `todo-${t.id}`,
      badge: '逾期',
      badgeCls: 'tag-error',
      title: t.title,
      meta: `${projectNameOf(t.project_id)} · 截止 ${shortDate(t.end_date)}`,
      actionText: '去处理',
      to: buildProjectDetailLocation(t.project_id, { from: '/workbench', ms: t.milestone_id })
    })
  }

  // 2. Active/upcoming meetings where I am project reporter and report is not submitted yet
  const activeMs = meetings.value.filter((m) => m.status !== 'ended' && !m.voided_at)
  for (const m of activeMs) {
    const detail = activeMeetingDetails.value[m.id]
    if (!detail || !Array.isArray(detail.projects)) continue
    for (const mp of detail.projects) {
      if (!mp.deleted && store.isProjectReporter(mp) && (!mp.report || !mp.report.submitted)) {
        list.push({
          key: `report-${m.id}-${mp.id}`,
          badge: '待汇报',
          badgeCls: 'tag-processing',
          title: `${mp.name} · 本期汇报未提交`,
          meta: `${m.title || meetingKindLabel(m.kind)}（${shortMd(m.start_date)}–${shortMd(m.end_date)}） · ${meetingStatusLabel(m.status)}`,
          actionText: '去提交',
          to: buildMeetingPath(m.id, { view: 'reporter', p: mp.id })
        })
      }
    }
  }

  return list
})

const sortedMeetings = computed(() => {
  const statusRank: Record<string, number> = {
    live: 0,
    locked: 1,
    draft: 2,
    ended: 3
  }
  return meetings.value
    .slice()
    .sort((a, b) => {
      const ra = statusRank[a.status] ?? 4
      const rb = statusRank[b.status] ?? 4
      if (ra !== rb) return ra - rb
      if (a.start_date !== b.start_date) return a.start_date > b.start_date ? -1 : 1
      return b.id - a.id
    })
})

const pendingPager = useClientPagination(pendingItems, 6)
const myTodosPager = useClientPagination(myOpenTodos, 8)
const myProjectsPager = useClientPagination(myProjects, 9)
const recentMeetingsPager = useClientPagination(sortedMeetings, 5)

watch(currentUserId, () => {
  pendingPager.resetPage()
  myTodosPager.resetPage()
  myProjectsPager.resetPage()
  recentMeetingsPager.resetPage()
})

function meetingAgendaCount(m: Meeting): number | null {
  const detail = activeMeetingDetails.value[m.id]
  if (detail && Array.isArray(detail.projects)) {
    return detail.projects.length
  }
  if (Array.isArray(m.projects)) {
    return m.projects.length
  }
  return null
}

function goKpiPending() {
  if (myOverdueTodos.value.length > 0) {
    router.push({ path: '/todos', query: { tab: 'personal', filter: 'overdue' } })
    return
  }
  const firstReport = pendingItems.value[0]
  if (firstReport) {
    router.push(firstReport.to)
    return
  }
  router.push({ path: '/todos', query: { filter: 'mine' } })
}

function isEventsProject(p: Project): boolean {
  return p.group_kind === 'events'
}

function goKpiProjects() {
  router.push({ path: '/projects', query: { filter: 'mine' } })
}

function goKpiMyTodos() {
  router.push({ path: '/todos', query: { filter: 'mine' } })
}

function goKpiOverdue() {
  router.push({ path: '/todos', query: { tab: 'personal', filter: 'overdue' } })
}

let loadSeq = 0
let detailSeq = 0
let unmounted = false
let syncRunning = false
const pendingSyncKinds = new Set<LiveSyncEvent['kind']>()

function pickActiveMeetingDetailIds(onlyDraft = false): number[] {
  const active = meetings.value.filter((m) => m.status !== 'ended')

  if (!active.length) return []

  const uid = currentUserId.value
  const isReporterOfAnyProject = Boolean(
    uid && projects.value.some((p) => !p.deleted && store.isProjectReporter(p))
  )
  if (isReporterOfAnyProject) {
    return active.slice(0, 8).filter(m => !onlyDraft || m.status === 'draft').map(m => m.id)
  }

  // Non-reporters never have "待汇报" pending items; only load non-ended meetings shown on page 1
  const visibleRecentIds = new Set(sortedMeetings.value.slice(0, 5).map((m) => m.id))
  return active.filter(m => visibleRecentIds.has(m.id) && (!onlyDraft || m.status === 'draft')).map(m => m.id)
}

async function loadActiveMeetingDetails(ids: number[], mergeIntoExisting = false, silent = false) {
  if (unmounted) return
  const seq = ++detailSeq
  if (!silent) {
    detailsLoading.value = ids.length > 0
  }
  if (!ids.length) {
    if (!mergeIntoExisting) activeMeetingDetails.value = {}
    if (!silent) detailsLoading.value = false
    return
  }
  const detailResults = await Promise.allSettled(ids.map((id) => api.getMeeting(id)))
  if (unmounted || seq !== detailSeq) return
  if (!silent) detailsLoading.value = false

  const nextMap: Record<number, Meeting> = mergeIntoExisting
    ? { ...activeMeetingDetails.value }
    : {}
  for (const r of detailResults) {
    if (r.status === 'fulfilled' && r.value) {
      nextMap[r.value.id] = r.value
    }
  }
  activeMeetingDetails.value = nextMap
}

async function loadData(silent = false) {
  const seq = ++loadSeq
  const readMode: ListRead = silent ? 'fresh' : 'navigation'
  if (!silent) loading.value = true
  try {
    const [projList, todoList, meetingList] = await Promise.all([
      api.listProjects(readMode),
      api.listTodos(undefined, readMode),
      api.listMeetings(readMode)
    ])
    if (unmounted || seq !== loadSeq) return
    projects.value = Array.isArray(projList) ? projList : []
    todos.value = Array.isArray(todoList) ? todoList : []
    meetings.value = Array.isArray(meetingList) ? meetingList : []
    // Release primary skeleton immediately once core lists arrive instead of blocking on meeting details
    loading.value = false

    const activeIds = pickActiveMeetingDetailIds(false)
    await loadActiveMeetingDetails(activeIds, false, silent)
  } catch (err) {
    if (!unmounted && seq === loadSeq && !silent) store.notifyError(err, '加载工作台数据失败')
  } finally {
    if (!unmounted && seq === loadSeq) loading.value = false
  }
}

async function flushPendingSync() {
  if (unmounted || syncRunning || pendingSyncKinds.size === 0) return
  syncRunning = true
  try {
    while (!unmounted && pendingSyncKinds.size > 0) {
      const batch = new Set(pendingSyncKinds)
      pendingSyncKinds.clear()

      const seq = ++loadSeq
      const needProjects = batch.has('project')
      const needEvents = batch.has('event')
      const needTodos = batch.has('todo') || needProjects
      const needMeetings = batch.has('meeting')

      let nextProjects: Project[] | null = null
      let nextTodos: Todo[] | null = null
      let nextMeetings: Meeting[] | null = null

      const tasks: Promise<void>[] = []
      if (needProjects || needEvents) {
        tasks.push(
          api.listProjects('fresh').then((list) => {
            nextProjects = Array.isArray(list) ? list : []
          })
        )
      }
      if (needTodos) {
        tasks.push(
          api.listTodos(undefined, 'fresh').then((list) => {
            nextTodos = Array.isArray(list) ? list : []
          })
        )
      }
      if (needMeetings) {
        tasks.push(
          api.listMeetings('fresh').then((list) => {
            nextMeetings = Array.isArray(list) ? list : []
          })
        )
      }
      if (tasks.length) {
        await Promise.allSettled(tasks)
      }
      if (unmounted || seq !== loadSeq) return

      if (nextProjects !== null) projects.value = nextProjects
      if (nextTodos !== null) todos.value = nextTodos
      if (nextMeetings !== null) meetings.value = nextMeetings

      if (needMeetings || needProjects) {
        await loadActiveMeetingDetails(pickActiveMeetingDetailIds(false), false, true)
      } else if (needTodos || needEvents) {
        const draftIds = pickActiveMeetingDetailIds(true)
        if (draftIds.length) {
          await loadActiveMeetingDetails(draftIds, true, true)
        }
      }
    }
  } finally {
    syncRunning = false
    if (!unmounted && pendingSyncKinds.size > 0) {
      void flushPendingSync()
    }
  }
}

let offSync: (() => void) | null = null

onMounted(() => {
  void loadData(false)
  offSync = store.onLiveSync((ev) => {
    if (unmounted || ev.kind === 'present' || ev.kind === 'summary') return
    if (ev.kind === 'catalog') {
      void store.refreshCatalog()
      return
    }
    pendingSyncKinds.add(ev.kind)
    void flushPendingSync()
  })
})

onBeforeUnmount(() => {
  unmounted = true
  loadSeq += 1
  detailSeq += 1
  pendingSyncKinds.clear()
  if (offSync) offSync()
})
</script>

<template>
  <div>
    <div class="page-hd wk-page-hd">
      <h1 class="t-h1">工作台</h1>
      <span class="head-date">{{ todayHeaderText }}</span>
    </div>

    <!-- 顶部 4 个可点击指标卡 -->
    <div class="kpis">
      <button
        type="button"
        class="kpi-card"
        :class="{ warn: pendingItems.length > 0 }"
        @click="goKpiPending"
      >
        <div class="n">{{ loading || detailsLoading ? '—' : pendingItems.length }}</div>
        <div class="l">待我处理</div>
      </button>

      <button type="button" class="kpi-card" @click="goKpiProjects">
        <div class="n">{{ loading ? '—' : myProjects.length }}</div>
        <div class="l">我负责的项目</div>
      </button>

      <button type="button" class="kpi-card" @click="goKpiMyTodos">
        <div class="n">{{ loading ? '—' : myOpenTodos.length }}</div>
        <div class="l">我的未完成待办</div>
      </button>

      <button
        type="button"
        class="kpi-card"
        :class="{ warn: myOverdueTodos.length > 0 }"
        @click="goKpiOverdue"
      >
        <div class="n">{{ loading ? '—' : myOverdueTodos.length }}</div>
        <div class="l">我的逾期待办</div>
      </button>
    </div>

    <!-- 1. 等我处理 -->
    <section class="sec">
      <div class="sec-hd">
        <h3>等我处理</h3>
        <RouterLink class="t-sm" :to="{ path: '/todos', query: { filter: 'mine' } }">
          查看全部 ›
        </RouterLink>
      </div>
      <div v-if="loading || detailsLoading" class="panel">
        <div class="skeleton" style="width: 60%" />
        <div class="skeleton" style="width: 45%; margin-bottom: 0" />
      </div>
      <template v-else-if="pendingItems.length > 0">
        <div class="pending-list">
          <div v-for="item in pendingPager.items.value" :key="item.key" class="todo-item">
            <span class="tag" :class="item.badgeCls">{{ item.badge }}</span>
            <div class="t">
              <div class="tt ellipsis">{{ item.title }}</div>
              <div class="ss">{{ item.meta }}</div>
            </div>
            <RouterLink class="btn btn-sm" :to="item.to">{{ item.actionText }}</RouterLink>
          </div>
        </div>
        <CompactPagination
          v-model:page="pendingPager.page.value"
          :page-size="pendingPager.pageSize.value"
          :total="pendingPager.total.value"
          compact
          hide-single-page
          unit="项"
          class="wk-pager"
        />
      </template>
      <div v-else class="wk-empty">暂无逾期待办或待提交汇报</div>
    </section>

    <!-- 2. 我的待办 -->
    <section class="sec">
      <div class="sec-hd">
        <h3>我的待办</h3>
        <RouterLink class="t-sm" :to="{ path: '/todos', query: { filter: 'mine' } }">
          查看全部 ({{ myOpenTodos.length }}) ›
        </RouterLink>
      </div>
      <div v-if="loading" class="panel">
        <div class="skeleton" style="width: 75%" />
        <div class="skeleton" style="width: 55%" />
        <div class="skeleton" style="width: 65%; margin-bottom: 0" />
      </div>
      <div v-else-if="myOpenTodos.length > 0" class="panel" style="padding: 0; overflow: hidden">
        <div class="table-wrap">
          <table class="table wk-todo-table">
            <thead>
              <tr>
                <th>待办标题</th>
                <th class="col-proj">所属项目</th>
                <th class="col-prio">优先级</th>
                <th class="col-due">截止日期</th>
                <th class="col-status">状态</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="t in myTodosPager.items.value"
                :key="t.id"
                class="clickable-row"
                @click="router.push(buildProjectDetailLocation(t.project_id, { from: '/workbench', ms: t.milestone_id }))"
              >
                <td>
                  <span class="t-1">{{ t.title }}</span>
                  <span v-if="t.block_reason" class="tag tag-warning" style="margin-left: 6px">
                    阻塞
                  </span>
                </td>
                <td class="t-2">{{ projectNameOf(t.project_id) }}</td>
                <td>
                  <span class="tag" :class="priorityTagClass(t.priority)">
                    {{ priorityLabel(t.priority) }}
                  </span>
                </td>
                <td class="t-num" :class="{ 't-error': t.overdue }">
                  {{ shortDate(t.end_date) }}
                </td>
                <td>
                  <span class="tag" :class="todoStatusMeta(t).cls">
                    {{ todoStatusMeta(t).label }}
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="myTodosPager.totalPages.value > 1" class="wk-panel-pager">
          <CompactPagination
            v-model:page="myTodosPager.page.value"
            :page-size="myTodosPager.pageSize.value"
            :total="myTodosPager.total.value"
            compact
            hide-single-page
            unit="条"
          />
        </div>
      </div>
      <div v-else class="wk-empty">暂无未完成待办</div>
    </section>

    <!-- 3. 我负责的项目 -->
    <section class="sec">
      <div class="sec-hd">
        <h3>我负责的项目</h3>
        <RouterLink class="t-sm" to="/projects">项目管理 ›</RouterLink>
      </div>
      <div v-if="loading" class="proj-grid">
        <div v-for="i in 3" :key="i" class="proj-card" style="cursor: default">
          <div class="skeleton" style="width: 60%" />
          <div class="skeleton" style="width: 40%" />
          <div class="skeleton" style="width: 80%; margin-bottom: 0" />
        </div>
      </div>
      <template v-else-if="myProjects.length > 0">
        <div class="proj-grid">
          <div
            v-for="{ project: p, stats: st } in myProjectsPager.items.value"
            :key="p.id"
            class="proj-card"
            @click="router.push(buildProjectDetailLocation(p.id, { from: '/workbench' }))"
          >
            <div class="pn-row">
              <div class="pn ellipsis">{{ p.name }}</div>
              <span v-if="isEventsProject(p)" class="tag tag-processing">事件维护</span>
            </div>
            <div class="pm ellipsis">
              {{ store.groupName(p.group_id) }} · 汇报人 {{ store.personName(p.reporter) }}
            </div>
            <div v-if="isEventsProject(p)" class="pr">
              <span class="t-num">事件 {{ p.event_count ?? 0 }} 条</span>
              <span style="margin-left: auto" class="t-num">
                {{ p.last_event_at ? `更新 ${formatDateTime(p.last_event_at).slice(5, 16)}` : '暂无事件更新' }}
              </span>
            </div>
            <div v-else class="pr">
              <ProgressBar :rate="st.rate" width="76px" />
              <span style="margin-left: auto" class="t-num">
                未完成 {{ st.open }}
                <template v-if="st.overdue > 0">
                  · <b class="t-error">逾期 {{ st.overdue }}</b>
                </template>
              </span>
            </div>
          </div>
        </div>
        <CompactPagination
          v-model:page="myProjectsPager.page.value"
          :page-size="myProjectsPager.pageSize.value"
          :total="myProjectsPager.total.value"
          compact
          hide-single-page
          unit="个项目"
          class="wk-pager"
        />
      </template>
      <div v-else class="wk-empty">
        暂无进行中项目，请联系管理员或系统 SRE 加入项目
      </div>
    </section>

    <!-- 4. 近期会议 -->
    <section class="sec">
      <div class="sec-hd">
        <h3>近期会议</h3>
        <div class="flex items-center gap-3">
          <RouterLink v-if="store.canCreateMeeting.value" class="btn btn-sm" to="/meetings/new">
            + 创建会议
          </RouterLink>
          <RouterLink class="t-sm" to="/meetings">会议中心 ›</RouterLink>
        </div>
      </div>
      <div v-if="loading" class="panel">
        <div class="skeleton" style="width: 50%" />
        <div class="skeleton" style="width: 35%; margin-bottom: 0" />
      </div>
      <template v-else-if="sortedMeetings.length > 0">
        <div class="pending-list">
          <div
            v-for="m in recentMeetingsPager.items.value"
            :key="m.id"
            class="todo-item clickable-row"
            @click="router.push(`/meetings/${m.id}`)"
          >
            <span class="tag" :class="meetingStatusTagClass(m.status)">
              {{ meetingStatusLabel(m.status) }}
            </span>
            <div class="t">
              <div class="tt ellipsis">
                {{ m.title || `${meetingKindLabel(m.kind)} ${shortMd(m.start_date)}–${shortMd(m.end_date)}` }}
              </div>
              <div class="ss">
                {{ meetingKindLabel(m.kind) }} · 周期 {{ shortMd(m.start_date) }}–{{ shortMd(m.end_date) }}
                <template v-if="m.scheduled_at">
                  · {{ formatDateTime(m.scheduled_at).slice(0, 16) }}
                </template>
                <template v-if="m.place"> · {{ m.place }}</template>
                · 主持人 {{ store.personName(m.host) }}
                <template v-if="meetingAgendaCount(m) !== null">
                  · {{ meetingAgendaCount(m) }} 个项目
                </template>
              </div>
            </div>
            <span class="t-sm t-primary">进入 ›</span>
          </div>
        </div>
        <CompactPagination
          v-model:page="recentMeetingsPager.page.value"
          :page-size="recentMeetingsPager.pageSize.value"
          :total="recentMeetingsPager.total.value"
          compact
          hide-single-page
          unit="场会议"
          class="wk-pager"
        />
      </template>
      <div v-else class="wk-empty">近期暂无会议安排</div>
    </section>
  </div>
</template>

<style scoped>
.wk-page-hd {
  flex-wrap: wrap;
  gap: var(--sp-2);
}

.head-date {
  font-size: var(--fs-sm);
  color: var(--text-3);
}

.kpis {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--sp-4);
  margin-bottom: var(--sp-4);
}

.kpi-card {
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  padding: var(--sp-4) var(--sp-5);
  min-height: clamp(80px, 5rem + 0.8vw, 112px);
  height: auto;
  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: flex-start;
  text-align: left;
  cursor: pointer;
  border: 1px solid var(--border-2);
  box-shadow: var(--shadow-1);
  transition: 0.15s;
}

.kpi-card:hover {
  border-color: var(--primary);
  box-shadow: var(--shadow-2);
}

.kpi-card .n {
  font-size: var(--fs-kpi);
  font-weight: 700;
  font-family: var(--font-num);
  color: var(--primary);
  line-height: 1.2;
}

.kpi-card.warn .n {
  color: var(--error);
}

.kpi-card .l {
  font-size: var(--fs-sm);
  color: var(--text-3);
  margin-top: 2px;
}

.sec {
  margin-bottom: var(--sp-5);
}

.sec-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--sp-3);
}

.sec-hd h3 {
  font-size: var(--fs-h3);
}

.pending-list {
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-1);
  overflow: hidden;
  border: 1px solid var(--border-2);
}

.todo-item {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg-card);
  border-bottom: 1px solid var(--border-2);
}

.todo-item:last-child {
  border-bottom: none;
}

.todo-item .t {
  flex: 1;
  min-width: 0;
}

.todo-item .t .tt {
  font-size: var(--fs-body);
  color: var(--text-1);
}

.todo-item .t .ss {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: 2px;
}

.todo-item > .tag,
.todo-item > .btn,
.todo-item > .t-primary {
  flex-shrink: 0;
}

.wk-todo-table .col-proj {
  width: clamp(160px, 18%, 280px);
}

.wk-todo-table .col-prio {
  width: clamp(82px, 6.2em, 120px);
}

.wk-todo-table .col-due {
  width: clamp(108px, 8.2em, 152px);
}

.wk-todo-table .col-status {
  width: clamp(92px, 7em, 132px);
}

.clickable-row {
  cursor: pointer;
}

.clickable-row:hover {
  background: var(--bg-hover);
}

.proj-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--sp-4);
}

.proj-card {
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  padding: var(--sp-4);
  cursor: pointer;
  border: 1px solid var(--border-2);
  box-shadow: var(--shadow-1);
  transition: 0.15s;
}

.proj-card:hover {
  border-color: var(--primary);
  box-shadow: var(--shadow-2);
}

.proj-card .pn-row {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin-bottom: var(--sp-1);
}

.proj-card .pn-row .tag {
  flex-shrink: 0;
}

.proj-card .pn {
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-1);
  min-width: 0;
}

.proj-card .pm {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-bottom: var(--sp-3);
}

.proj-card .pr {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.wk-pager {
  margin-top: var(--sp-2);
}

.wk-panel-pager {
  padding: 2px var(--sp-4) 4px;
  border-top: 1px solid var(--border-2);
  background: var(--bg-card);
}

.wk-empty {
  padding: var(--sp-8);
  text-align: center;
  color: var(--text-3);
  font-size: var(--fs-sm);
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  border: 1px solid var(--border-2);
}

@media (min-width: 2200px) {
  .proj-grid {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }
}

@media (max-width: 1100px) {
  .proj-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .kpis {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 680px) {
  .proj-grid,
  .kpis {
    grid-template-columns: 1fr;
  }
}
</style>
