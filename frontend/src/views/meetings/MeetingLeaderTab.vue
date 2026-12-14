<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import MeetingEventList from './MeetingEventList.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import ProgressBar from '@/components/ProgressBar.vue'
import { api, ApiError } from '@/api/client'
import type { Meeting, MeetingProject, MeetingReviewItem, Todo } from '@/api/types'
import { useClientPagination, useKeyedPagination } from '@/composables/useClientPagination'
import {
  buildMeetingPath,
  buildProjectDetailHref,
  buildProjectDetailLocation,
  parsePositiveIntQuery,
  restoredPageSize
} from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import { calcRate, priorityLabel, priorityTagClass, shortDate, todoStatusMeta } from '@/utils/format'

const props = defineProps<{
  meeting: Meeting
  initialPage?: number
}>()

const emit = defineEmits<{
  (e: 'meeting-updated', updated: Meeting): void
  (e: 'select-project', projectId: number, targetView: 'reporter'): void
  (e: 'update:page', page: number): void
}>()

const store = useAppStore()

const isEnded = computed(() => props.meeting.status === 'ended')
const projects = computed<MeetingProject[]>(() => props.meeting.projects || [])

const summaryKpis = computed(() => {
  const st = props.meeting.stats
  if (st) {
    return {
      projectCount: projects.value.length,
      total: st.total,
      done: st.done,
      overdue: st.overdue,
      blocked: st.blocked
    }
  }
  let total = 0
  let done = 0
  let overdue = 0
  let blocked = 0
  for (const p of projects.value) {
    total += p.stats?.total ?? 0
    done += p.stats?.done ?? 0
    overdue += p.stats?.overdue ?? 0
    blocked += p.stats?.blocked ?? 0
  }
  return {
    projectCount: projects.value.length,
    total,
    done,
    overdue,
    blocked
  }
})

interface CrossProjectTodo {
  project: MeetingProject
  todo: Todo
}

const blockedList = computed<CrossProjectTodo[]>(() => {
  const rows: CrossProjectTodo[] = []
  for (const p of projects.value) {
    for (const t of p.todos || []) {
      if (t.status !== 'done' && Boolean(t.block_reason)) {
        rows.push({ project: p, todo: t })
      }
    }
  }
  return rows
})

const overdueList = computed<CrossProjectTodo[]>(() => {
  const rows: CrossProjectTodo[] = []
  for (const p of projects.value) {
    for (const t of p.todos || []) {
      if (t.status !== 'done' && t.overdue) {
        rows.push({ project: p, todo: t })
      }
    }
  }
  return rows
})

const rankedProjects = computed<MeetingProject[]>(() => {
  return projects.value.slice().sort((a, b) => {
    const ovDiff = (b.stats?.overdue ?? 0) - (a.stats?.overdue ?? 0)
    if (ovDiff !== 0) return ovDiff
    const blkDiff = (b.stats?.blocked ?? 0) - (a.stats?.blocked ?? 0)
    if (blkDiff !== 0) return blkDiff
    return (b.stats?.open ?? 0) - (a.stats?.open ?? 0)
  })
})

const returnQuery = useRoute().query
const blockedPager = useClientPagination(blockedList, restoredPageSize(returnQuery.bs, [8, 15, 30]))
const overduePager = useClientPagination(overdueList, restoredPageSize(returnQuery.os, [8, 15, 30]))
blockedPager.page.value = parsePositiveIntQuery(returnQuery.bp) || 1
overduePager.page.value = parsePositiveIntQuery(returnQuery.op) || 1

const projectSearch = ref(typeof returnQuery.q === 'string' ? returnQuery.q : '')
const filteredRankedProjects = computed(() => {
  const q = projectSearch.value.trim().toLowerCase()
  if (!q) return rankedProjects.value
  return rankedProjects.value.filter((p) => {
    const hay = `${p.name} ${store.groupName(p.group_id)} ${store.personName(p.reporter)} ${p.reporter}`.toLowerCase()
    return hay.includes(q)
  })
})
const projectPager = useClientPagination(filteredRankedProjects, restoredPageSize(returnQuery.sz, [10, 20, 50]))
const expandedProjects = reactive<Record<number, boolean>>({})
const projectTodoPager = useKeyedPagination(8)

if (props.initialPage && props.initialPage > 1) {
  projectPager.page.value = props.initialPage
}

watch(
  () => props.initialPage,
  (pg) => {
    const normalized = pg && pg > 0 ? pg : 1
    if (projectPager.page.value !== normalized) {
      projectPager.page.value = normalized
    }
  }
)

watch(
  () => projectPager.page.value,
  (pg) => {
    emit('update:page', pg)
  }
)

watch(projectSearch, () => {
  projectPager.resetPage()
})

function overviewFromPath(projectId: number): string {
  return buildMeetingPath(props.meeting.id, {
    view: 'overview',
    p: projectId,
    pg: projectPager.page.value,
    list: {
      q: projectSearch.value,
      sz: projectPager.pageSize.value === 10 ? undefined : projectPager.pageSize.value,
      bp: blockedPager.page.value > 1 ? blockedPager.page.value : undefined,
      bs: blockedPager.pageSize.value !== 8 ? blockedPager.pageSize.value : undefined,
      op: overduePager.page.value > 1 ? overduePager.page.value : undefined,
      os: overduePager.pageSize.value !== 8 ? overduePager.pageSize.value : undefined,
      review: reviewExpanded.value ? reviewFilter.value : undefined,
      rp: reviewPager.page.value > 1 ? reviewPager.page.value : undefined,
      rs: reviewPager.pageSize.value !== 8 ? reviewPager.pageSize.value : undefined
    }
  })
}

function projectDetailLocationFor(projectId: number) {
  return buildProjectDetailLocation(projectId, {
    from: overviewFromPath(projectId),
    mid: props.meeting.id
  })
}

function projectDetailHrefFor(projectId: number): string {
  return buildProjectDetailHref(projectId, {
    from: overviewFromPath(projectId),
    mid: props.meeting.id
  })
}

function toggleProjectExpand(projectId: number) {
  expandedProjects[projectId] = !expandedProjects[projectId]
}

// Previous meeting carryover review (上期遗留回顾)
const hasPreviousMeeting = computed(() => Boolean(props.meeting.review?.meeting_id))
const reviewItems = computed<MeetingReviewItem[]>(() => props.meeting.review?.items || [])
const reviewExpanded = ref(Boolean(returnQuery.review))
const savedReview = returnQuery.review
const reviewFilter = ref<'all' | 'open' | 'overdue' | 'done'>(
  savedReview === 'open' || savedReview === 'overdue' || savedReview === 'done' ? savedReview : 'all'
)

const filteredReviewItems = computed(() => {
  const items = reviewItems.value
  if (reviewFilter.value === 'done') return items.filter((it) => it.current_status === 'done')
  if (reviewFilter.value === 'open') return items.filter((it) => it.current_status !== 'done')
  if (reviewFilter.value === 'overdue') {
    return items.filter(
      (it) => it.current_status !== 'done' && it.current_status !== 'deleted' && it.overdue
    )
  }
  return items
})

const reviewPager = useClientPagination(filteredReviewItems, restoredPageSize(returnQuery.rs, [8, 15, 30]))
reviewPager.page.value = parsePositiveIntQuery(returnQuery.rp) || 1

watch(reviewFilter, () => {
  reviewPager.resetPage()
})

watch(
  () => props.meeting.id,
  () => {
    blockedPager.resetPage()
    overduePager.resetPage()
    projectSearch.value = ''
    projectPager.page.value = props.initialPage && props.initialPage > 0 ? props.initialPage : 1
    projectTodoPager.reset()
    reviewFilter.value = 'all'
    reviewPager.resetPage()
    for (const k of Object.keys(expandedProjects)) delete expandedProjects[Number(k)]
    for (const k of Object.keys(dirtyMap)) delete dirtyMap[Number(k)]
    for (const k of Object.keys(conflictMap)) delete conflictMap[Number(k)]
    preservedConclusionDrafts.value = []
  }
)

function reviewProjectName(pid: number): string {
  const found = projects.value.find((p) => p.id === pid)
  return found ? found.name : `项目 #${pid}`
}

function reviewStatusBadge(item: MeetingReviewItem): { cls: string; label: string } {
  if (item.current_status === 'done') return { cls: 'tag-success', label: '现已完成' }
  if (item.current_status === 'deleted') return { cls: 'tag-default', label: '已删除' }
  if (item.overdue) return { cls: 'tag-error', label: '仍逾期' }
  if (item.current_status === 'doing') return { cls: 'tag-processing', label: '进行中' }
  return { cls: 'tag-warning', label: '仍未开始' }
}

// Quick conclusion inputs (with report_version optimistic locking)
const conclusionDrafts = reactive<Record<number, string>>({})
const conclusionBaseTexts = reactive<Record<number, string>>({})
const conclusionBasePeriods = reactive<Record<number, string>>({})
const conclusionBaseMeetingIds = reactive<Record<number, number>>({})
const conclusionBaseVersions = reactive<Record<number, number>>({})
const meetingBaseVersions = reactive<Record<number, number>>({})
const dirtyMap = reactive<Record<number, boolean>>({})
const conflictMap = reactive<
  Record<number, { serverConclusion: string; serverVersion: number; meetingVersion: number; message: string } | undefined>
>({})
const savingConclusionId = ref<number | null>(null)

interface PreservedConclusionDraft {
  projectId: number
  projectName: string
  text: string
}
const preservedConclusionDrafts = ref<PreservedConclusionDraft[]>([])

function captureUnsavedConclusionDrafts() {
  const list: PreservedConclusionDraft[] = []
  for (const [pidStr, dirty] of Object.entries(dirtyMap)) {
    if (!dirty) continue
    const pid = Number(pidStr)
    const proj = projects.value.find((p) => p.id === pid)
    list.push({
      projectId: pid,
      projectName: proj?.name || `项目 #${pid}`,
      text: conclusionDrafts[pid] ?? ''
    })
  }
  if (list.length > 0) {
    preservedConclusionDrafts.value = list
  }
}

function dismissPreservedConclusionDrafts() {
  preservedConclusionDrafts.value = []
}

function preserveDraftsBeforeMeetingUpdate(nextMeeting: Meeting) {
  if (nextMeeting.id !== props.meeting.id) return
  if (nextMeeting.status === 'ended' && props.meeting.status !== 'ended') {
    const hadDirty = Object.entries(dirtyMap).some(([pid, dirty]) => {
      if (!dirty) return false
      const proj = projects.value.find((p) => p.id === Number(pid))
      return Boolean(proj && canSaveConclusion(proj))
    })
    if (hadDirty) {
      captureUnsavedConclusionDrafts()
      store.toast('会议已结束，您的未保存结论草稿已保留在顶部备份区供复制', 'info', 4200)
    }
  }
}

function meetingPeriodKey(m: Meeting): string {
  return `${m.kind}|${m.start_date}|${m.end_date}`
}

function clearDraftState() {
  for (const k of Object.keys(dirtyMap)) delete dirtyMap[Number(k)]
  for (const k of Object.keys(conflictMap)) delete conflictMap[Number(k)]
  for (const k of Object.keys(conclusionDrafts)) delete conclusionDrafts[Number(k)]
  for (const k of Object.keys(conclusionBaseTexts)) delete conclusionBaseTexts[Number(k)]
  for (const k of Object.keys(conclusionBasePeriods)) delete conclusionBasePeriods[Number(k)]
  for (const k of Object.keys(conclusionBaseMeetingIds)) delete conclusionBaseMeetingIds[Number(k)]
  for (const k of Object.keys(conclusionBaseVersions)) delete conclusionBaseVersions[Number(k)]
  for (const k of Object.keys(meetingBaseVersions)) delete meetingBaseVersions[Number(k)]
  const periodKey = meetingPeriodKey(props.meeting)
  for (const p of projects.value) {
    conclusionDrafts[p.id] = p.report?.conclusion || ''
    conclusionBaseTexts[p.id] = p.report?.conclusion || ''
    conclusionBasePeriods[p.id] = periodKey
    conclusionBaseMeetingIds[p.id] = props.meeting.id
    conclusionBaseVersions[p.id] = p.report?.version ?? 0
    meetingBaseVersions[p.id] = props.meeting.version
  }
}

watch(isEnded, (ended) => {
  if (ended) {
    if (preservedConclusionDrafts.value.length === 0) {
      captureUnsavedConclusionDrafts()
    }
    clearDraftState()
  }
})

watch(
  [projects, () => props.meeting.id, () => props.meeting.version, () => meetingPeriodKey(props.meeting)],
  ([list]) => {
    const latestPeriod = meetingPeriodKey(props.meeting)
    for (const p of list) {
      const latestConclusion = p.report?.conclusion || ''
      const latestReportVer = p.report?.version ?? 0
      if (!dirtyMap[p.id]) {
        conclusionDrafts[p.id] = latestConclusion
        conclusionBaseTexts[p.id] = latestConclusion
        conclusionBasePeriods[p.id] = latestPeriod
        conclusionBaseMeetingIds[p.id] = props.meeting.id
        conclusionBaseVersions[p.id] = latestReportVer
        meetingBaseVersions[p.id] = props.meeting.version
      } else if (
        !isEnded.value &&
        !conflictMap[p.id] &&
        conclusionBaseMeetingIds[p.id] === props.meeting.id &&
        latestReportVer === (conclusionBaseVersions[p.id] ?? 0) &&
        latestConclusion === (conclusionBaseTexts[p.id] ?? '') &&
        latestPeriod === (conclusionBasePeriods[p.id] ?? '')
      ) {
        meetingBaseVersions[p.id] = props.meeting.version
      }
    }
  },
  { immediate: true }
)

function canSaveConclusion(p: MeetingProject): boolean {
  return store.canEditMeetingReport(props.meeting, p)
}

async function saveProjectConclusion(p: MeetingProject) {
  if (!canSaveConclusion(p) || savingConclusionId.value === p.id) return
  savingConclusionId.value = p.id
  try {
    const baseVer = conclusionBaseVersions[p.id] ?? p.report?.version ?? 0
    const updated = await api.submitReport(props.meeting.id, {
      project_id: p.id,
      conclusion: (conclusionDrafts[p.id] ?? '').trim(),
      version: meetingBaseVersions[p.id] ?? props.meeting.version,
      report_version: baseVer
    })
    const updatedProj = (updated.projects || []).find((x) => x.id === p.id)
    conclusionBaseTexts[p.id] = updatedProj?.report?.conclusion ?? (conclusionDrafts[p.id] ?? '').trim()
    conclusionBasePeriods[p.id] = meetingPeriodKey(updated)
    conclusionBaseMeetingIds[p.id] = updated.id
    conclusionBaseVersions[p.id] = updatedProj?.report?.version ?? baseVer + 1
    meetingBaseVersions[p.id] = updated.version
    dirtyMap[p.id] = false
    delete conflictMap[p.id]
    emit('meeting-updated', updated)
    store.emitLiveSync('meeting', {
      meetingId: props.meeting.id,
      projectId: p.id
    })
    store.toast(`已保存「${p.name}」的会议结论`, 'success')
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      // Strictly preserve unsaved conclusion draft
      dirtyMap[p.id] = true
      let serverConclusion = p.report?.conclusion || ''
      let serverVersion = p.report?.version ?? 0
      let meetingVersion: number
      try {
        const latest = await api.getMeeting(props.meeting.id)
        meetingVersion = latest.version
        if (latest.status === 'ended') {
          captureUnsavedConclusionDrafts()
          clearDraftState()
          emit('meeting-updated', latest)
          store.toast('会议已结束，已加载结会快照，您的未保存结论草稿已保留在顶部备份区供复制', 'info', 4200)
          return
        }
        emit('meeting-updated', latest)
        const latestProj = (latest.projects || []).find((x) => x.id === p.id)
        if (latestProj) {
          serverConclusion = latestProj.report?.conclusion || ''
          serverVersion = latestProj.report?.version ?? 0
        }
      } catch (loadError) {
        delete conflictMap[p.id]
        store.notifyError(loadError, '读取最新结论失败，草稿已保留，请稍后重试保存')
        return
      }
      conflictMap[p.id] = {
        serverConclusion,
        serverVersion,
        meetingVersion,
        message: err.message || '该项目汇报已有更新，您的草稿已保留'
      }
      store.toast(`「${p.name}」汇报存在版本冲突，草稿已保留，请核对最新版`, 'error', 4200)
      return
    }
    store.notifyError(err, '保存项目结论失败')
  } finally {
    savingConclusionId.value = null
  }
}

async function resubmitConclusionOnLatest(p: MeetingProject) {
  const conflict = conflictMap[p.id]
  if (!conflict || savingConclusionId.value === p.id) return
  const latestProj = projects.value.find((x) => x.id === p.id) || p
  conclusionBaseTexts[p.id] = conflict.serverConclusion
  conclusionBasePeriods[p.id] = meetingPeriodKey(props.meeting)
  conclusionBaseMeetingIds[p.id] = props.meeting.id
  conclusionBaseVersions[p.id] = conflict.serverVersion
  meetingBaseVersions[p.id] = conflict.meetingVersion
  delete conflictMap[p.id]
  await saveProjectConclusion(latestProj)
}

function adoptLatestConclusion(p: MeetingProject) {
  const conflict = conflictMap[p.id]
  if (!conflict) return
  const latestProj = projects.value.find((x) => x.id === p.id) || p
  conclusionDrafts[p.id] = conflict.serverConclusion
  conclusionBaseTexts[p.id] = conflict.serverConclusion
  conclusionBasePeriods[p.id] = meetingPeriodKey(props.meeting)
  conclusionBaseMeetingIds[p.id] = props.meeting.id
  meetingBaseVersions[p.id] = conflict.meetingVersion
  conclusionBaseVersions[p.id] = conflict.serverVersion
  dirtyMap[p.id] = false
  delete conflictMap[p.id]
  store.toast(`已加载「${p.name}」服务端最新结论`, 'info')
}

defineExpose({
  hasUnsavedDraft: () =>
    Object.entries(dirtyMap).some(([pid, dirty]) => {
      if (!dirty) return false
      const proj = projects.value.find((p) => p.id === Number(pid))
      return Boolean(proj && canSaveConclusion(proj))
    }),
  clearDraftState,
  preserveDraftsBeforeMeetingUpdate
})
</script>

<template>
  <div>
    <!-- 外部结会未保存结论草稿备份横幅 -->
    <div v-if="preservedConclusionDrafts.length > 0" class="preserved-conclusion-banner mb-4" role="alert">
      <div class="flex items-center justify-between gap-2 mb-2" style="flex-wrap: wrap">
        <div class="t-sm">
          <b>结论草稿已自动备份：</b>
          <span>会议已结束并冻结快照，以下为您的未保存会议结论草稿，可复制保存。</span>
        </div>
        <button type="button" class="btn btn-sm" @click="dismissPreservedConclusionDrafts">
          关闭草稿备份
        </button>
      </div>
      <div class="preserved-conclusion-list">
        <div v-for="item in preservedConclusionDrafts" :key="item.projectId" class="preserved-conclusion-item t-xs">
          <b class="t-1">{{ item.projectName }}：</b>
          <span class="t-1" style="white-space: pre-wrap">{{ item.text || '（空）' }}</span>
        </div>
      </div>
    </div>

    <!-- 顶部 5 张跨项目汇总指标卡 -->
    <div class="leader-kpi-grid">
      <div class="kpi-box">
        <div class="kpi-num">{{ summaryKpis.projectCount }}</div>
        <div class="kpi-lbl">议程项目数</div>
      </div>
      <div class="kpi-box">
        <div class="kpi-num">{{ summaryKpis.total }}</div>
        <div class="kpi-lbl">总待办数</div>
      </div>
      <div class="kpi-box">
        <div class="kpi-num" style="color: var(--success)">{{ summaryKpis.done }}</div>
        <div class="kpi-lbl">已完成</div>
      </div>
      <div class="kpi-box">
        <div
          class="kpi-num"
          :style="{ color: summaryKpis.overdue > 0 ? 'var(--error)' : 'var(--text-1)' }"
        >
          {{ summaryKpis.overdue }}
        </div>
        <div class="kpi-lbl">逾期</div>
      </div>
      <div class="kpi-box">
        <div
          class="kpi-num"
          :style="{ color: summaryKpis.blocked > 0 ? 'var(--warning-text)' : 'var(--text-1)' }"
        >
          {{ summaryKpis.blocked }}
        </div>
        <div class="kpi-lbl">阻塞</div>
      </div>
    </div>

    <!-- 置顶预警一：阻塞清单 -->
    <div class="panel mb-4" style="padding: 0; overflow: hidden">
      <div class="warn-hd">
        <div class="flex items-center gap-2">
          <span class="tag tag-warning">阻塞置顶</span>
          <h3 class="t-h3">跨项目阻塞清单（{{ blockedList.length }}）</h3>
        </div>
      </div>

      <div v-if="blockedList.length === 0" class="t-sm t-3" style="padding: var(--sp-4) var(--sp-5)">
        当前议程项目无阻塞待办
      </div>

      <template v-else>
        <div class="table-wrap">
          <table class="table">
            <thead>
              <tr>
                <th style="width: 12em">所属项目</th>
                <th>待办标题</th>
                <th style="width: 6.5em">跟进人</th>
                <th>阻塞原因</th>
                <th style="width: 7.5em">截止日期</th>
                <th class="col-op" style="width: 6em">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="{ project, todo } in blockedPager.items.value" :key="todo.id">
                <td style="font-weight: 500">{{ project.name }}</td>
                <td>{{ todo.title }}</td>
                <td>{{ store.personName(todo.assignee) }}</td>
                <td class="t-error t-sm">{{ todo.block_reason }}</td>
                <td class="t-num t-sm">{{ shortDate(todo.end_date) }}</td>
                <td class="col-op">
                  <RouterLink
                    :to="projectDetailLocationFor(project.id)"
                    class="link"
                    style="margin-right: 0"
                  >
                    下钻项目
                  </RouterLink>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="panel-pg-footer">
          <CompactPagination
            v-model:page="blockedPager.page.value"
            v-model:page-size="blockedPager.pageSize.value"
            :total="blockedPager.total.value"
            :page-sizes="[8, 15, 30]"
            unit="条"
            compact
          />
        </div>
      </template>
    </div>

    <!-- 置顶预警二：逾期清单 -->
    <div class="panel mb-4" style="padding: 0; overflow: hidden">
      <div class="warn-hd">
        <div class="flex items-center gap-2">
          <span class="tag tag-error">逾期置顶</span>
          <h3 class="t-h3">跨项目逾期清单（{{ overdueList.length }}）</h3>
        </div>
      </div>

      <div v-if="overdueList.length === 0" class="t-sm t-3" style="padding: var(--sp-4) var(--sp-5)">
        当前议程项目无逾期待办
      </div>

      <template v-else>
        <div class="table-wrap">
          <table class="table">
            <thead>
              <tr>
                <th style="width: 12em">所属项目</th>
                <th>待办标题</th>
                <th style="width: 6.5em">跟进人</th>
                <th style="width: 5.5em">优先级</th>
                <th style="width: 7.5em">截止日期</th>
                <th class="col-op" style="width: 6em">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="{ project, todo } in overduePager.items.value" :key="todo.id">
                <td style="font-weight: 500">{{ project.name }}</td>
                <td>
                  <div>{{ todo.title }}</div>
                  <div v-if="todo.block_reason" class="t-xs t-error mt-1">
                    同时阻塞：{{ todo.block_reason }}
                  </div>
                </td>
                <td>{{ store.personName(todo.assignee) }}</td>
                <td>
                  <span class="tag" :class="priorityTagClass(todo.priority)">
                    {{ priorityLabel(todo.priority) }}
                  </span>
                </td>
                <td class="t-num t-sm t-error" style="font-weight: 600">
                  {{ shortDate(todo.end_date) }}
                </td>
                <td class="col-op">
                  <RouterLink
                    :to="projectDetailLocationFor(project.id)"
                    class="link"
                    style="margin-right: 0"
                  >
                    下钻项目
                  </RouterLink>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="panel-pg-footer">
          <CompactPagination
            v-model:page="overduePager.page.value"
            v-model:page-size="overduePager.pageSize.value"
            :total="overduePager.total.value"
            :page-sizes="[8, 15, 30]"
            unit="条"
            compact
          />
        </div>
      </template>
    </div>

    <!-- 上期遗留回顾（可展开，分页） -->
    <div v-if="hasPreviousMeeting && reviewItems.length > 0" class="panel mb-4" style="padding: 0; overflow: hidden">
      <div class="warn-hd clickable-hd" @click="reviewExpanded = !reviewExpanded">
        <div class="flex items-center gap-2">
          <span class="t-sm t-3">{{ reviewExpanded ? '▾' : '▸' }}</span>
          <h3 class="t-h3">上期遗留回顾（{{ reviewItems.length }}）</h3>
        </div>
        <div v-if="reviewExpanded" class="chip-group" @click.stop>
          <button
            type="button"
            class="chip"
            :class="{ active: reviewFilter === 'all' }"
            @click="reviewFilter = 'all'"
          >
            全部
          </button>
          <button
            type="button"
            class="chip"
            :class="{ active: reviewFilter === 'open' }"
            @click="reviewFilter = 'open'"
          >
            仍未完成
          </button>
          <button
            type="button"
            class="chip"
            :class="{ active: reviewFilter === 'overdue' }"
            @click="reviewFilter = 'overdue'"
          >
            其中逾期
          </button>
          <button
            type="button"
            class="chip"
            :class="{ active: reviewFilter === 'done' }"
            @click="reviewFilter = 'done'"
          >
            现已完成
          </button>
        </div>
      </div>

      <div v-show="reviewExpanded">
        <div v-if="filteredReviewItems.length === 0" class="t-sm t-3" style="padding: var(--sp-4) var(--sp-5)">
          当前筛选条件下暂无上期遗留待办
        </div>
        <template v-else>
          <div class="table-wrap">
            <table class="table">
              <thead>
                <tr>
                  <th style="width: 12em">所属项目</th>
                  <th>待办标题</th>
                  <th style="width: 6.5em">跟进人</th>
                  <th style="width: 7.5em">截止日期</th>
                  <th style="width: 6.5em">现状态</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="it in reviewPager.items.value" :key="it.id">
                  <td style="font-weight: 500">
                    <RouterLink :to="projectDetailLocationFor(it.project_id)">
                      {{ reviewProjectName(it.project_id) }}
                    </RouterLink>
                  </td>
                  <td>
                    <div>{{ it.title }}</div>
                    <div v-if="it.block_reason && it.current_status !== 'done'" class="t-xs t-error mt-1">
                      阻塞：{{ it.block_reason }}
                    </div>
                  </td>
                  <td>{{ store.personName(it.assignee) }}</td>
                  <td class="t-num t-sm">{{ shortDate(it.end_date) }}</td>
                  <td>
                    <span class="tag" :class="reviewStatusBadge(it).cls">
                      {{ reviewStatusBadge(it).label }}
                    </span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="panel-pg-footer">
            <CompactPagination
              v-model:page="reviewPager.page.value"
              v-model:page-size="reviewPager.pageSize.value"
              :total="reviewPager.total.value"
              :page-sizes="[8, 15, 30]"
              unit="条"
              compact
            />
          </div>
        </template>
      </div>
    </div>

    <!-- 下方：项目完成率总览表（按逾期数降序） -->
    <div class="panel" style="padding: 0; overflow: hidden">
      <div class="warn-hd">
        <div>
          <h3 class="t-h3">项目完成率总览表（{{ rankedProjects.length }}）</h3>
          <div class="t-xs t-3 mt-1">按逾期数降序 · 翻页保留未保存结论草稿</div>
        </div>
        <input
          v-model="projectSearch"
          type="search"
          class="input overview-search"
          placeholder="搜索项目名 / 汇报人 / 分组"
        />
      </div>

      <div v-if="rankedProjects.length === 0" class="empty">
        <div class="ico">◈</div>
        <p>本场议程暂无项目</p>
      </div>

      <div v-else-if="filteredRankedProjects.length === 0" class="empty" style="padding: var(--sp-6)">
        <p style="margin-bottom: 0">未找到匹配的议程项目</p>
      </div>

      <template v-else>
        <div class="table-wrap">
          <table class="table overview-table">
            <thead>
              <tr>
                <th style="width: 11.5em">项目名称</th>
                <th style="width: 5.5em">汇报人</th>
                <th style="width: 8.5em">完成率</th>
                <th style="width: 4.8em; text-align: right">已完成</th>
                <th style="width: 3.6em; text-align: right">逾期</th>
                <th style="width: 3.6em; text-align: right">阻塞</th>
                <th class="col-summary">进展与风险</th>
                <th style="width: 15.5em">会议结论</th>
                <th class="col-op" style="width: 8.5em">操作</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="p in projectPager.items.value" :key="p.id">
                <tr>
                  <td>
                    <div
                      class="proj-title"
                      @click="emit('select-project', p.id, 'reporter')"
                    >
                      {{ p.name }}
                    </div>
                    <div class="t-xs t-3 mt-1">{{ store.groupName(p.group_id) }}</div>
                  </td>
                  <td class="t-2">{{ store.personName(p.reporter) }}</td>
                  <td>
                    <ProgressBar :rate="calcRate(p.stats.done, p.stats.total)" />
                  </td>
                  <td class="t-num" style="text-align: right">
                    {{ p.stats.done }}/{{ p.stats.total }}
                  </td>
                  <td
                    class="t-num"
                    :style="{
                      textAlign: 'right',
                      color: p.stats.overdue > 0 ? 'var(--error)' : 'inherit',
                      fontWeight: p.stats.overdue > 0 ? '600' : '400'
                    }"
                  >
                    {{ p.stats.overdue }}
                  </td>
                  <td
                    class="t-num"
                    :style="{
                      textAlign: 'right',
                      color: p.stats.blocked > 0 ? 'var(--warning-text)' : 'inherit',
                      fontWeight: p.stats.blocked > 0 ? '600' : '400'
                    }"
                  >
                    {{ p.stats.blocked }}
                  </td>
                  <td class="t-sm">
                    <div v-if="p.report?.progress" class="t-1 summary-clamp">
                      {{ p.report.progress }}
                    </div>
                    <div v-else class="t-3">—</div>
                    <div v-if="p.report?.risk || p.risk" class="t-xs t-error mt-1 summary-clamp">
                      风险：{{ p.report?.risk || p.risk }}
                    </div>
                  </td>
                  <td>
                    <template v-if="canSaveConclusion(p)">
                      <div class="flex gap-1 items-center">
                        <input
                          v-model="conclusionDrafts[p.id]"
                          type="text"
                          class="input conclusion-input"
                          placeholder="填写本项目会议结论…"
                          @input="dirtyMap[p.id] = true"
                          @keydown.enter.prevent="saveProjectConclusion(p)"
                        />
                        <button
                          type="button"
                          class="btn btn-sm"
                          :disabled="savingConclusionId === p.id"
                          @click="saveProjectConclusion(p)"
                        >
                          {{ savingConclusionId === p.id ? '…' : '保存' }}
                        </button>
                      </div>
                      <div v-if="conflictMap[p.id]" class="overview-conflict-tip mt-1">
                        <div class="t-xs t-error">
                          冲突(v{{ conflictMap[p.id]?.serverVersion }})：服务端最新「{{ conflictMap[p.id]?.serverConclusion || '空' }}」
                        </div>
                        <div class="flex gap-2 mt-1">
                          <a class="link t-xs" @click.prevent="resubmitConclusionOnLatest(p)">
                            用草稿重提
                          </a>
                          <a
                            class="link t-xs"
                            style="margin-right: 0"
                            @click.prevent="adoptLatestConclusion(p)"
                          >
                            加载最新版
                          </a>
                        </div>
                      </div>
                    </template>
                    <div v-else class="t-sm t-2">
                      {{ p.report?.conclusion || '—' }}
                    </div>
                  </td>
                  <td class="col-op">
                    <a
                      v-if="p.meeting_events?.length || (p.todos || []).length > 0"
                      class="link"
                      @click.prevent="toggleProjectExpand(p.id)"
                    >
                      {{ expandedProjects[p.id] ? '收起' : p.meeting_events?.length ? '展开本场事件' : `待办(${p.todos.length})` }}
                    </a>
                    <RouterLink :to="projectDetailLocationFor(p.id)" class="link">下钻</RouterLink>
                    <a
                      :href="projectDetailHrefFor(p.id)"
                      target="_blank"
                      rel="noopener"
                      class="link"
                      style="margin-right: 0"
                      title="在新标签页打开项目详情"
                    >
                      ↗
                    </a>
                  </td>
                </tr>

                <tr v-if="expandedProjects[p.id]" class="expand-detail-row">
                  <td colspan="9" style="padding: 0">
                    <div class="expand-box">
                      <MeetingEventList v-if="p.meeting_events?.length" :events="p.meeting_events" />
                      <div v-if="!(p.todos || []).length && !p.meeting_events?.length" class="t-xs t-3" style="padding: 8px 0">
                        该项目在本周期暂无待办
                      </div>
                      <template v-else-if="p.todos?.length">
                        <table class="table expand-sub-table">
                          <thead>
                            <tr>
                              <th>待办事项</th>
                              <th style="width: 6.8em">跟进人</th>
                              <th style="width: 5.5em">优先级</th>
                              <th style="width: 7.5em">截止日期</th>
                              <th style="width: 6em">状态</th>
                            </tr>
                          </thead>
                          <tbody>
                            <tr v-for="t in projectTodoPager.slice(p.id, p.todos || [])" :key="t.id">
                              <td>
                                <span
                                  :style="{
                                    textDecoration: t.status === 'done' ? 'line-through' : 'none',
                                    color: t.status === 'done' ? 'var(--text-3)' : 'var(--text-1)'
                                  }"
                                >
                                  {{ t.title }}
                                </span>
                                <span v-if="t.block_reason && t.status !== 'done'" class="t-xs t-error" style="margin-left: 8px">
                                  阻塞：{{ t.block_reason }}
                                </span>
                              </td>
                              <td class="t-sm t-2">{{ store.personName(t.assignee) }}</td>
                              <td>
                                <span class="tag" :class="priorityTagClass(t.priority)">
                                  {{ priorityLabel(t.priority) }}
                                </span>
                              </td>
                              <td
                                class="t-num t-sm"
                                :class="{ 't-error': t.overdue && t.status !== 'done' }"
                              >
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

                        <CompactPagination
                          :page="projectTodoPager.getPage(p.id, (p.todos || []).length)"
                          :page-size="8"
                          :total="(p.todos || []).length"
                          unit="条待办"
                          compact
                          @update:page="(pg) => projectTodoPager.setPage(p.id, pg, (p.todos || []).length)"
                        />
                      </template>
                    </div>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>

        <div class="panel-pg-footer">
          <CompactPagination
            v-model:page="projectPager.page.value"
            v-model:page-size="projectPager.pageSize.value"
            :total="projectPager.total.value"
            :page-sizes="[10, 20, 50]"
            unit="个项目"
          />
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.leader-kpi-grid {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: var(--sp-3);
  margin-bottom: var(--sp-4);
}

@media (max-width: 960px) {
  .leader-kpi-grid {
    grid-template-columns: repeat(2, 1fr);
  }
}

.kpi-box {
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  padding: var(--sp-4);
  text-align: center;
  box-shadow: var(--shadow-1);
}

.kpi-num {
  font-size: var(--fs-kpi);
  font-weight: 700;
  font-family: var(--font-num);
  color: var(--primary);
  line-height: 1.2;
}

.kpi-lbl {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: 4px;
}

.warn-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-5);
  border-bottom: 1px solid var(--border-2);
}

.overview-search {
  width: clamp(190px, 16vw, 280px);
}

.overview-table th,
.overview-table td {
  padding: var(--sp-2) 10px;
}

.overview-table th:first-child,
.overview-table td:first-child {
  padding-left: var(--sp-4);
}

.overview-table th:last-child,
.overview-table td:last-child {
  padding-right: var(--sp-4);
}

.overview-table .col-summary {
  min-width: 11em;
}

.conclusion-input {
  min-height: var(--ctl-sm);
  height: auto;
  font-size: var(--fs-xs);
  padding: 0.15em 8px;
}

.proj-title {
  font-weight: 500;
  color: var(--text-1);
  cursor: pointer;
  word-break: break-word;
}

.proj-title:hover {
  color: var(--primary);
  text-decoration: underline;
}

.summary-clamp {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  word-break: break-word;
}

.mt-1 {
  margin-top: 2px;
}

.clickable-hd {
  cursor: pointer;
}

.panel-pg-footer {
  padding: 0 var(--sp-5) var(--sp-2);
  border-top: 1px solid var(--border-2);
}

.expand-detail-row:hover {
  background: transparent !important;
}

.expand-box {
  background: var(--bg-page);
  padding: var(--sp-3) var(--sp-5);
  border-bottom: 1px solid var(--border-2);
}

.expand-sub-table th,
.expand-sub-table td {
  padding: 8px 10px;
  font-size: var(--fs-xs);
}

.preserved-conclusion-banner {
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  border-radius: var(--radius);
  padding: var(--sp-3) var(--sp-4);
}

.preserved-conclusion-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  border: 1px solid var(--border-2);
}

.preserved-conclusion-item {
  line-height: 1.5;
  word-break: break-word;
}

.overview-conflict-tip {
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  border-radius: var(--radius-sm);
  padding: 4px 6px;
}
</style>
