<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import ResponsiveTable from '@/components/ResponsiveTable.vue'
import AppModal from '@/components/AppModal.vue'
import AiSummaryTrigger from '@/components/AiSummaryTrigger.vue'
import MeetingEventList from './MeetingEventList.vue'
import MeetingConclusionTasksBar from './MeetingConclusionTasksBar.vue'
import ProjectSingleAnalyticsPanel from '@/views/projects/ProjectSingleAnalyticsPanel.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import ProgressBar from '@/components/ProgressBar.vue'
import { api, ApiError } from '@/api/client'
import type {
  Meeting,
  MeetingConclusionTask,
  MeetingProject,
  MeetingReport,
  MeetingReviewItem,
  ProjectSummary,
  Todo,
  WorkItemKind,
  WritingGenerateResponse
} from '@/api/types'
import { useClientPagination, useKeyedPagination } from '@/composables/useClientPagination'
import { parsePositiveIntQuery, restoredPageSize } from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import { calcRate, priorityLabel, priorityTagClass, priorityWeight, shortDate, shortMd, todoStatusMeta } from '@/utils/format'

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

function projectDisplayTodos(p: MeetingProject): Todo[] {
  return Array.isArray(p.all_todos) ? p.all_todos : p.todos || []
}

function projectDisplayStats(p: MeetingProject) {
  if (p.all_stats) return p.all_stats
  if (Array.isArray(p.all_todos)) {
    const list = p.all_todos
    const done = list.filter((t) => t.status === 'done').length
    return {
      total: list.length,
      open: list.length - done,
      done,
      overdue: list.filter((t) => t.status !== 'done' && t.overdue).length,
      blocked: list.filter((t) => t.status !== 'done' && Boolean(t.block_reason)).length
    }
  }
  return p.stats
}

function projectMilestoneTitle(p: MeetingProject, milestoneId: number): string {
  const list = Array.isArray(p.all_milestones) ? p.all_milestones : p.milestones || []
  return list.find((m) => m.id === milestoneId)?.title || ''
}

function sortedProjectDisplayTodos(p: MeetingProject): Todo[] {
  const msList = Array.isArray(p.all_milestones) ? p.all_milestones : p.milestones || []
  const msOrder = new Map(msList.map((m, i) => [m.id, i]))
  return projectDisplayTodos(p)
    .slice()
    .sort((a, b) => {
      const ma = msOrder.get(a.milestone_id) ?? 9999
      const mb = msOrder.get(b.milestone_id) ?? 9999
      if (ma !== mb) return ma - mb
      if ((a.status === 'done') !== (b.status === 'done')) return a.status === 'done' ? 1 : -1
      const pw = priorityWeight(a.priority) - priorityWeight(b.priority)
      if (pw !== 0) return pw
      const ea = a.end_date || '9999-99-99'
      const eb = b.end_date || '9999-99-99'
      return ea === eb ? a.id - b.id : ea < eb ? -1 : 1
    })
}

const summaryKpis = computed(() => {
  let total = 0
  let done = 0
  let overdue = 0
  let blocked = 0
  for (const p of projects.value) {
    const st = projectDisplayStats(p)
    total += st?.total ?? 0
    done += st?.done ?? 0
    overdue += st?.overdue ?? 0
    blocked += st?.blocked ?? 0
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

const expandedAnalyticsProjects = reactive<Record<number, boolean>>({})

function toggleProjectExpand(projectId: number) {
  expandedProjects[projectId] = !expandedProjects[projectId]
}

function toggleProjectAnalytics(projectId: number) {
  expandedAnalyticsProjects[projectId] = !expandedAnalyticsProjects[projectId]
}

function isProjectInMeeting(projectId: number): boolean {
  return projects.value.some((p) => p.id === projectId)
}

function openProjectInMeeting(projectId: number) {
  if (!isProjectInMeeting(projectId)) return
  emit('select-project', projectId, 'reporter')
}

// Previous meeting carryover review (上期遗留回顾)
const hasPreviousMeeting = computed(() => Boolean(props.meeting.review?.meeting_id))
const reviewItems = computed<MeetingReviewItem[]>(() => props.meeting.review?.items || [])
const conclusionReviewTasks = computed<MeetingConclusionTask[]>(
  () => props.meeting.review?.conclusion_tasks || []
)
const reviewMode = ref<'conclusions' | 'todos'>(
  conclusionReviewTasks.value.length > 0 ? 'conclusions' : 'todos'
)
const reviewExpanded = ref(
  Boolean(returnQuery.review) || conclusionReviewTasks.value.length > 0
)
const savedReview = returnQuery.review
const reviewFilter = ref<'all' | 'open' | 'overdue' | 'done'>(
  savedReview === 'open' || savedReview === 'overdue' || savedReview === 'done' ? savedReview : 'all'
)

watch(
  () => conclusionReviewTasks.value.length,
  (len, prevLen) => {
    if (len > 0 && !prevLen) {
      reviewMode.value = 'conclusions'
      reviewExpanded.value = true
    } else if (len === 0) {
      reviewMode.value = 'todos'
    }
  }
)

function isConclusionTaskDone(task: MeetingConclusionTask): boolean {
  return task.status === 'done' || Boolean(task.done)
}

function isConclusionTaskOverdue(task: MeetingConclusionTask): boolean {
  return !isConclusionTaskDone(task) && task.status !== 'deleted' && Boolean(task.overdue)
}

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

const filteredConclusionTasks = computed(() => {
  const list = conclusionReviewTasks.value
  if (reviewFilter.value === 'done') return list.filter(isConclusionTaskDone)
  if (reviewFilter.value === 'open') return list.filter((it) => !isConclusionTaskDone(it))
  if (reviewFilter.value === 'overdue') return list.filter(isConclusionTaskOverdue)
  return list
})

const reviewPager = useClientPagination(filteredReviewItems, restoredPageSize(returnQuery.rs, [8, 15, 30]))
const conclusionReviewPager = useClientPagination(
  filteredConclusionTasks,
  restoredPageSize(returnQuery.rs, [8, 15, 30])
)
reviewPager.page.value = parsePositiveIntQuery(returnQuery.rp) || 1
conclusionReviewPager.page.value = parsePositiveIntQuery(returnQuery.rp) || 1

watch([reviewFilter, reviewMode], () => {
  reviewPager.resetPage()
  conclusionReviewPager.resetPage()
})

watch(
  () => props.meeting.id,
  () => {
    ++summaryImportReqSeq
    summaryImportOpen.value = false
    summaryImportLoading.value = false
    blockedPager.resetPage()
    overduePager.resetPage()
    projectSearch.value = ''
    projectPager.page.value = props.initialPage && props.initialPage > 0 ? props.initialPage : 1
    projectTodoPager.reset()
    reviewFilter.value = 'all'
    reviewMode.value = conclusionReviewTasks.value.length > 0 ? 'conclusions' : 'todos'
    reviewPager.resetPage()
    conclusionReviewPager.resetPage()
    for (const k of Object.keys(expandedProjects)) delete expandedProjects[Number(k)]
    clearDraftState()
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

function conclusionKindLabel(kind: WorkItemKind | string | undefined): string {
  if (kind === 'short_remediation') return '短期整改'
  if (kind === 'long_remediation') return '长期整改'
  return '普通待办'
}

function conclusionKindTagClass(kind: WorkItemKind | string | undefined): string {
  if (kind === 'short_remediation') return 'tag-warning'
  if (kind === 'long_remediation') return 'tag-processing'
  return 'tag-default'
}

function conclusionStatusBadge(task: MeetingConclusionTask): { cls: string; label: string } {
  if (isConclusionTaskDone(task)) return { cls: 'tag-success', label: '已完成' }
  if (task.status === 'deleted') return { cls: 'tag-default', label: '已删除' }
  if (task.overdue) return { cls: 'tag-error', label: '已逾期' }
  if (task.status === 'doing') return { cls: 'tag-processing', label: '进行中' }
  return { cls: 'tag-default', label: '未开始' }
}

function formatConclusionExecution(task: MeetingConclusionTask): string {
  if (task.execution_summary) return task.execution_summary
  if (task.status === 'deleted') return '已删除'
  if (isConclusionTaskDone(task)) return '已完成'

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

  if (task.block_reason) return `${base} · 阻塞：${task.block_reason}`
  return base
}

async function reloadLatestMeeting() {
  try {
    const latest = await api.getMeeting(props.meeting.id)
    emit('meeting-updated', latest)
  } catch {
    // ignore transient reload failure
  }
}

const REPORT_TEXT_MAX_LEN = 5000

interface ProjectReportDraft {
  progress: string
  risk: string
  plans: string
  conclusion: string
}

interface ProjectReportConflict {
  serverReport: MeetingReport
  serverVersion: number
  meetingVersion: number
  message: string
}

// Per-project report & conclusion drafts (with report_version optimistic locking)
const reportDrafts = reactive<Record<number, ProjectReportDraft>>({})
const reportBaseSnapshots = reactive<Record<number, ProjectReportDraft>>({})
const conclusionBasePeriods = reactive<Record<number, string>>({})
const conclusionBaseMeetingIds = reactive<Record<number, number>>({})
const conclusionBaseVersions = reactive<Record<number, number>>({})
const meetingBaseVersions = reactive<Record<number, number>>({})
const dirtyMap = reactive<Record<number, boolean>>({})
const conflictMap = reactive<Record<number, ProjectReportConflict | undefined>>({})
const lastSubmittedMap = reactive<Record<number, boolean | undefined>>({})
const savingConclusionId = ref<number | null>(null)

function snapshotFromProject(p: MeetingProject | null | undefined): ProjectReportDraft {
  return {
    progress: p?.report?.progress || '',
    risk: p?.report?.risk || '',
    plans: p?.report?.plans || '',
    conclusion: p?.report?.conclusion || ''
  }
}

function ensureProjectDraft(p: MeetingProject): ProjectReportDraft {
  if (!reportDrafts[p.id]) {
    const snap = snapshotFromProject(p)
    reportDrafts[p.id] = { ...snap }
    reportBaseSnapshots[p.id] = { ...snap }
  }
  return reportDrafts[p.id]!
}

function markProjectDirty(projectId: number) {
  dirtyMap[projectId] = true
}

// Active / selected agenda project for full report editing & AI draft preview
const activeProjectId = ref<number | null>(
  parsePositiveIntQuery(returnQuery.p) || props.meeting.current_project_id || null
)

watch(
  [projects, () => props.meeting.current_project_id],
  ([list, presentingId]) => {
    if (!list.length) {
      activeProjectId.value = null
      return
    }
    if (activeProjectId.value && list.some((p) => p.id === activeProjectId.value)) {
      return
    }
    if (presentingId && list.some((p) => p.id === presentingId)) {
      activeProjectId.value = presentingId
      return
    }
    activeProjectId.value = rankedProjects.value[0]?.id ?? list[0]?.id ?? null
  },
  { immediate: true }
)

const activeProject = computed<MeetingProject | null>(() => {
  if (!projects.value.length) return null
  return (
    projects.value.find((p) => p.id === activeProjectId.value) ||
    rankedProjects.value[0] ||
    projects.value[0] ||
    null
  )
})

const activeReportDraft = computed<ProjectReportDraft | null>(() =>
  activeProject.value ? ensureProjectDraft(activeProject.value) : null
)

const canEditCurrentReport = computed(() =>
  Boolean(activeProject.value && canSaveConclusion(activeProject.value))
)

function selectActiveProject(nextPid: number, selectEl?: HTMLSelectElement) {
  const cur = activeProject.value
  if (!nextPid || nextPid === cur?.id) return
  if (cur && dirtyMap[cur.id] && canSaveConclusion(cur)) {
    const ok = window.confirm(
      `「${cur.name}」有未保存的汇报或结论修改（切换后未保存草稿仍保留在本页，但尚未提交服务端），确认切换到其他项目吗？`
    )
    if (!ok) {
      if (selectEl) selectEl.value = String(cur.id)
      return
    }
  }
  ++summaryImportReqSeq
  summaryImportOpen.value = false
  summaryImportLoading.value = false
  activeProjectId.value = nextPid
}

function onApplyConclusionSummary(doc: WritingGenerateResponse, done: () => void) {
  const draft = activeReportDraft.value
  if (!draft || !activeProject.value || !canEditCurrentReport.value || isEnded.value) return
  const parts: string[] = []
  const plans = doc.sections?.find((s) => s.key === 'plans')?.text?.trim()
  if (plans && !['—', '暂无可核实记录。', '暂无可核实记录'].includes(plans)) {
    parts.push(plans)
  } else if (doc.brief?.trim()) {
    parts.push(doc.brief.trim())
  }
  const text = parts.join('\n').trim()
  if (!text) {
    store.toast('当前暂无可填入的结论内容', 'info')
    return
  }
  const existing = (draft.conclusion || '').trim()
  if (existing && !window.confirm('是否将提炼结果追加到当前会议结论？')) return
  draft.conclusion = existing ? `${existing}\n${text}` : text
  markProjectDirty(activeProject.value.id)
  done()
  store.toast('已填入会议结论，核对后请保存', 'success')
}

function onActiveProjectDropdown(event: Event) {
  const el = event.target as HTMLSelectElement
  const nextPid = Number(el.value)
  selectActiveProject(nextPid, el)
}

// Import / copy from pre-meeting ProjectSummary (/api/projects/{id}/summaries)
const summaryImportOpen = ref(false)
const summaryImportLoading = ref(false)
const summaryImportError = ref('')
const projectSummaries = ref<ProjectSummary[]>([])
const summaryImportPager = useClientPagination(projectSummaries, 6)
let summaryImportReqSeq = 0
let isUnmounted = false

onBeforeUnmount(() => {
  isUnmounted = true
  ++summaryImportReqSeq
})

function isSummaryOverlappingMeeting(s: ProjectSummary): boolean {
  return Boolean(
    s.start_date <= props.meeting.end_date && s.end_date >= props.meeting.start_date
  )
}

async function openSummaryImportModal(targetProj?: MeetingProject | null) {
  const proj = targetProj || activeProject.value
  if (!proj || !canSaveConclusion(proj) || isEnded.value) return
  if (activeProject.value?.id !== proj.id) {
    activeProjectId.value = proj.id
  }
  summaryImportOpen.value = true
  summaryImportError.value = ''
  projectSummaries.value = []
  summaryImportPager.resetPage()
  const seq = ++summaryImportReqSeq
  const targetPid = proj.id
  summaryImportLoading.value = true
  try {
    const list = await api.listProjectSummaries(targetPid)
    if (isUnmounted || seq !== summaryImportReqSeq || activeProject.value?.id !== targetPid) {
      return
    }
    projectSummaries.value = Array.isArray(list) ? list : []
  } catch (err) {
    if (isUnmounted || seq !== summaryImportReqSeq) return
    summaryImportError.value =
      err instanceof Error && err.message ? err.message : '加载项目周期总结失败'
    store.notifyError(err, '加载项目周期总结失败')
  } finally {
    if (seq === summaryImportReqSeq) {
      summaryImportLoading.value = false
    }
  }
}

function applyProjectSummaryToActiveReport(s: ProjectSummary) {
  const proj = activeProject.value
  if (!proj || !canSaveConclusion(proj) || isEnded.value) return
  const draft = ensureProjectDraft(proj)
  const hasExisting = Boolean(
    draft.progress.trim() || draft.risk.trim() || draft.plans.trim()
  )
  if (hasExisting) {
    const ok = window.confirm(
      '当前汇报编辑框已有内容，是否用所选项目总结覆盖进展、风险与后续计划？'
    )
    if (!ok) return
  }
  draft.progress = s.progress || ''
  draft.risk = s.risk || ''
  draft.plans = s.plans || ''
  markProjectDirty(proj.id)
  summaryImportOpen.value = false
  store.toast(`已将项目周期总结复制至「${proj.name}」汇报编辑框，请核对后保存`, 'success')
}

interface PreservedConclusionDraft {
  projectId: number
  projectName: string
  progress: string
  risk: string
  plans: string
  conclusion: string
}
const preservedConclusionDrafts = ref<PreservedConclusionDraft[]>([])

function captureUnsavedConclusionDrafts() {
  const list: PreservedConclusionDraft[] = []
  for (const [pidStr, dirty] of Object.entries(dirtyMap)) {
    if (!dirty) continue
    const pid = Number(pidStr)
    const proj = projects.value.find((p) => p.id === pid)
    const draft = reportDrafts[pid]
    list.push({
      projectId: pid,
      projectName: proj?.name || `项目 #${pid}`,
      progress: draft?.progress ?? '',
      risk: draft?.risk ?? '',
      plans: draft?.plans ?? '',
      conclusion: draft?.conclusion ?? ''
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
      store.toast('会议已结束，您的未保存汇报与结论草稿已保留在顶部备份区供复制', 'info', 4200)
    }
  }
}

function meetingPeriodKey(m: Meeting): string {
  return `${m.kind}|${m.start_date}|${m.end_date}`
}

function clearDraftState() {
  for (const k of Object.keys(dirtyMap)) delete dirtyMap[Number(k)]
  for (const k of Object.keys(conflictMap)) delete conflictMap[Number(k)]
  for (const k of Object.keys(lastSubmittedMap)) delete lastSubmittedMap[Number(k)]
  for (const k of Object.keys(reportDrafts)) delete reportDrafts[Number(k)]
  for (const k of Object.keys(reportBaseSnapshots)) delete reportBaseSnapshots[Number(k)]
  for (const k of Object.keys(conclusionBasePeriods)) delete conclusionBasePeriods[Number(k)]
  for (const k of Object.keys(conclusionBaseMeetingIds)) delete conclusionBaseMeetingIds[Number(k)]
  for (const k of Object.keys(conclusionBaseVersions)) delete conclusionBaseVersions[Number(k)]
  for (const k of Object.keys(meetingBaseVersions)) delete meetingBaseVersions[Number(k)]
  const periodKey = meetingPeriodKey(props.meeting)
  for (const p of projects.value) {
    const snap = snapshotFromProject(p)
    reportDrafts[p.id] = { ...snap }
    reportBaseSnapshots[p.id] = { ...snap }
    conclusionBasePeriods[p.id] = periodKey
    conclusionBaseMeetingIds[p.id] = props.meeting.id
    conclusionBaseVersions[p.id] = p.report?.version ?? 0
    meetingBaseVersions[p.id] = props.meeting.version
  }
}

watch(isEnded, (ended) => {
  if (ended) {
    ++summaryImportReqSeq
    summaryImportOpen.value = false
    summaryImportLoading.value = false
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
      const latestSnap = snapshotFromProject(p)
      const latestReportVer = p.report?.version ?? 0
      const baseSnap = reportBaseSnapshots[p.id]
      if (!dirtyMap[p.id]) {
        reportDrafts[p.id] = { ...latestSnap }
        reportBaseSnapshots[p.id] = { ...latestSnap }
        conclusionBasePeriods[p.id] = latestPeriod
        conclusionBaseMeetingIds[p.id] = props.meeting.id
        conclusionBaseVersions[p.id] = latestReportVer
        meetingBaseVersions[p.id] = props.meeting.version
      } else if (
        !isEnded.value &&
        !conflictMap[p.id] &&
        conclusionBaseMeetingIds[p.id] === props.meeting.id &&
        latestReportVer === (conclusionBaseVersions[p.id] ?? 0) &&
        baseSnap &&
        latestSnap.progress === baseSnap.progress &&
        latestSnap.risk === baseSnap.risk &&
        latestSnap.plans === baseSnap.plans &&
        latestSnap.conclusion === baseSnap.conclusion &&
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

async function saveProjectConclusion(p: MeetingProject, explicitSubmitted?: boolean) {
  if (!canSaveConclusion(p) || savingConclusionId.value === p.id) return
  const draft = ensureProjectDraft(p)
  if (draft.progress.length > REPORT_TEXT_MAX_LEN) {
    store.toast(`「${p.name}」本期进展不能超过 ${REPORT_TEXT_MAX_LEN} 字`, 'error')
    return
  }
  if (draft.risk.length > REPORT_TEXT_MAX_LEN) {
    store.toast(`「${p.name}」风险与需协调事项不能超过 ${REPORT_TEXT_MAX_LEN} 字`, 'error')
    return
  }
  if (draft.plans.length > REPORT_TEXT_MAX_LEN) {
    store.toast(`「${p.name}」后续计划不能超过 ${REPORT_TEXT_MAX_LEN} 字`, 'error')
    return
  }
  const mid = props.meeting.id
  const sent = { ...draft }
  lastSubmittedMap[p.id] = explicitSubmitted
  savingConclusionId.value = p.id
  try {
    const baseVer = conclusionBaseVersions[p.id] ?? p.report?.version ?? 0
    const updated = await api.submitReport(props.meeting.id, {
      project_id: p.id,
      progress: draft.progress,
      risk: draft.risk,
      plans: draft.plans,
      conclusion: draft.conclusion.trim(),
      ...(explicitSubmitted !== undefined ? { submitted: explicitSubmitted } : {}),
      version: meetingBaseVersions[p.id] ?? props.meeting.version,
      report_version: baseVer
    })
    if (isUnmounted || props.meeting.id !== mid) return
    const updatedProj = (updated.projects || []).find((x) => x.id === p.id)
    const nextSnap = updatedProj ? snapshotFromProject(updatedProj) : { ...draft, conclusion: draft.conclusion.trim() }
    const edited = sent.progress !== draft.progress || sent.risk !== draft.risk ||
      sent.plans !== draft.plans || sent.conclusion !== draft.conclusion
    if (!edited) reportDrafts[p.id] = { ...nextSnap }
    reportBaseSnapshots[p.id] = { ...nextSnap }
    conclusionBasePeriods[p.id] = meetingPeriodKey(updated)
    conclusionBaseMeetingIds[p.id] = updated.id
    conclusionBaseVersions[p.id] = updatedProj?.report?.version ?? baseVer + 1
    meetingBaseVersions[p.id] = updated.version
    dirtyMap[p.id] = edited
    delete conflictMap[p.id]
    emit('meeting-updated', updated)
    store.emitLiveSync('meeting', {
      meetingId: props.meeting.id,
      projectId: p.id
    })
    store.toast(
      explicitSubmitted === true
        ? `已提交「${p.name}」本期汇报（已就绪）`
        : explicitSubmitted === false
          ? `已保存「${p.name}」汇报草稿`
          : `已保存「${p.name}」的汇报与会议结论`,
      'success'
    )
  } catch (err) {
    if (isUnmounted || props.meeting.id !== mid) return
    if (err instanceof ApiError && err.status === 409) {
      if (err.message && err.message.includes('解除执行任务关联')) {
        dirtyMap[p.id] = true
        store.notifyError(err, '请先解除执行任务关联，再清空会议结论')
        return
      }
      // Strictly preserve unsaved report & plans draft
      dirtyMap[p.id] = true
      let serverReport: MeetingReport = p.report ?? {
        progress: '',
        risk: '',
        plans: '',
        conclusion: '',
        submitted: false,
        version: 0
      }
      let serverVersion = p.report?.version ?? 0
      let meetingVersion: number
      try {
        const latest = await api.getMeeting(mid)
        if (isUnmounted || props.meeting.id !== mid) return
        meetingVersion = latest.version
        if (latest.status === 'ended') {
          captureUnsavedConclusionDrafts()
          clearDraftState()
          emit('meeting-updated', latest)
          store.toast('会议已结束，已加载结会快照，您的未保存草稿已保留在顶部备份区供复制', 'info', 4200)
          return
        }
        emit('meeting-updated', latest)
        const latestProj = (latest.projects || []).find((x) => x.id === p.id)
        if (latestProj) {
          serverReport = latestProj.report ?? serverReport
          serverVersion = latestProj.report?.version ?? 0
        }
      } catch (loadError) {
        delete conflictMap[p.id]
        store.notifyError(loadError, '读取最新汇报失败，草稿已保留，请稍后重试保存')
        return
      }
      conflictMap[p.id] = {
        serverReport,
        serverVersion,
        meetingVersion,
        message: err.message || '该项目汇报已有更新，您的草稿已保留'
      }
      store.toast(`「${p.name}」汇报存在版本冲突，草稿已保留，请核对最新版`, 'error', 4200)
      return
    }
    store.notifyError(err, '保存项目汇报与结论失败')
  } finally {
    if (savingConclusionId.value === p.id) savingConclusionId.value = null
  }
}

async function resubmitConclusionOnLatest(p: MeetingProject) {
  const conflict = conflictMap[p.id]
  if (!conflict || savingConclusionId.value === p.id) return
  const latestProj = projects.value.find((x) => x.id === p.id) || p
  reportBaseSnapshots[p.id] = {
    progress: conflict.serverReport.progress || '',
    risk: conflict.serverReport.risk || '',
    plans: conflict.serverReport.plans || '',
    conclusion: conflict.serverReport.conclusion || ''
  }
  conclusionBasePeriods[p.id] = meetingPeriodKey(props.meeting)
  conclusionBaseMeetingIds[p.id] = props.meeting.id
  conclusionBaseVersions[p.id] = conflict.serverVersion
  meetingBaseVersions[p.id] = conflict.meetingVersion
  delete conflictMap[p.id]
  await saveProjectConclusion(latestProj, lastSubmittedMap[p.id])
}

function adoptLatestConclusion(p: MeetingProject) {
  const conflict = conflictMap[p.id]
  if (!conflict) return
  const snap: ProjectReportDraft = {
    progress: conflict.serverReport.progress || '',
    risk: conflict.serverReport.risk || '',
    plans: conflict.serverReport.plans || '',
    conclusion: conflict.serverReport.conclusion || ''
  }
  reportDrafts[p.id] = { ...snap }
  reportBaseSnapshots[p.id] = { ...snap }
  conclusionBasePeriods[p.id] = meetingPeriodKey(props.meeting)
  conclusionBaseMeetingIds[p.id] = props.meeting.id
  meetingBaseVersions[p.id] = conflict.meetingVersion
  conclusionBaseVersions[p.id] = conflict.serverVersion
  dirtyMap[p.id] = false
  delete conflictMap[p.id]
  store.toast(`已加载「${p.name}」服务端最新汇报与结论`, 'info')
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
          <span>会议已结束，记录已冻结。请复制下方未保存的草稿。</span>
        </div>
        <button type="button" class="btn btn-sm" @click="dismissPreservedConclusionDrafts">
          关闭草稿备份
        </button>
      </div>
      <div class="preserved-conclusion-list">
        <div v-for="item in preservedConclusionDrafts" :key="item.projectId" class="preserved-conclusion-item t-xs">
          <b class="t-1">{{ item.projectName }}</b>
          <div v-if="item.progress"><span class="t-3">进展：</span><span class="t-1" style="white-space: pre-wrap">{{ item.progress }}</span></div>
          <div v-if="item.risk"><span class="t-3">风险：</span><span class="t-1" style="white-space: pre-wrap">{{ item.risk }}</span></div>
          <div v-if="item.plans"><span class="t-3">后续计划：</span><span class="t-1" style="white-space: pre-wrap">{{ item.plans }}</span></div>
          <div><span class="t-3">会议结论：</span><span class="t-1" style="white-space: pre-wrap">{{ item.conclusion || '（空）' }}</span></div>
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
          <ResponsiveTable :stack-below="590">
            <thead>
              <tr>
                <th data-full style="width: 12em">所属项目</th>
                <th data-full>待办标题</th>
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
                  <button
                    type="button"
                    class="btn btn-sm"
                    @click="openProjectInMeeting(project.id)"
                  >
                    切换该项目
                  </button>
                </td>
              </tr>
            </tbody>
          </ResponsiveTable>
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
          <ResponsiveTable :stack-below="590">
            <thead>
              <tr>
                <th data-full style="width: 12em">所属项目</th>
                <th data-full>待办标题</th>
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
                  <button
                    type="button"
                    class="btn btn-sm"
                    @click="openProjectInMeeting(project.id)"
                  >
                    切换该项目
                  </button>
                </td>
              </tr>
            </tbody>
          </ResponsiveTable>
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
    <div
      v-if="(hasPreviousMeeting && reviewItems.length > 0) || conclusionReviewTasks.length > 0"
      class="panel mb-4"
      style="padding: 0; overflow: hidden"
    >
      <div class="warn-hd clickable-hd" @click="reviewExpanded = !reviewExpanded">
        <div class="flex items-center gap-2" style="flex-wrap: wrap">
          <span class="t-sm t-3">{{ reviewExpanded ? '▾' : '▸' }}</span>
          <h3 class="t-h3">
            {{
              conclusionReviewTasks.length > 0
                ? `上次会议结论与遗留回顾（结论 ${conclusionReviewTasks.length}${reviewItems.length > 0 ? ` · 待办 ${reviewItems.length}` : ''}）`
                : `上期遗留回顾（${reviewItems.length}）`
            }}
          </h3>
        </div>
        <div v-if="reviewExpanded" class="flex items-center gap-2" style="flex-wrap: wrap" @click.stop>
          <div
            v-if="conclusionReviewTasks.length > 0 && reviewItems.length > 0"
            class="chip-group"
          >
            <button
              type="button"
              class="chip"
              :class="{ active: reviewMode === 'conclusions' }"
              @click="reviewMode = 'conclusions'"
            >
              <span>上次结论跟踪</span>
              <span class="cnt">{{ conclusionReviewTasks.length }}</span>
            </button>
            <button
              type="button"
              class="chip"
              :class="{ active: reviewMode === 'todos' }"
              @click="reviewMode = 'todos'"
            >
              <span>上期未完待办</span>
              <span class="cnt">{{ reviewItems.length }}</span>
            </button>
          </div>

          <div class="chip-group">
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
      </div>

      <div v-show="reviewExpanded">
        <template v-if="reviewMode === 'conclusions' && conclusionReviewTasks.length > 0">
          <div
            v-if="filteredConclusionTasks.length === 0"
            class="t-sm t-3"
            style="padding: var(--sp-4) var(--sp-5)"
          >
            当前筛选条件下暂无上次会议关联结论任务
          </div>
          <template v-else>
            <div class="table-wrap">
              <ResponsiveTable :stack-below="590">
                <thead>
                  <tr>
                    <th data-full>上次会议要求</th>
                    <th style="width: 11em">所属项目</th>
                    <th style="width: 6.5em">跟进人</th>
                    <th style="width: 6.5em">当前状态</th>
                    <th style="width: 11em">执行情况</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="task in conclusionReviewPager.items.value"
                    :key="`${task.item_kind}-${task.todo_id ?? task.id}`"
                  >
                    <td>
                      <div class="flex items-center gap-1" style="flex-wrap: wrap">
                        <span
                          class="tag overview-mini-tag"
                          :class="conclusionKindTagClass(task.item_kind)"
                        >
                          {{ conclusionKindLabel(task.item_kind) }}
                        </span>
                        <button
                          v-if="task.status !== 'deleted' && isProjectInMeeting(task.project_id)"
                          type="button"
                          class="btn-inline-proj t-1"
                          @click="openProjectInMeeting(task.project_id)"
                        >
                          {{ task.title }}
                        </button>
                        <span v-else-if="task.status !== 'deleted'" class="t-1" style="font-weight: 500">
                          {{ task.title }}
                        </span>
                        <span v-else class="t-3" style="text-decoration: line-through">
                          {{ task.title }}
                        </span>
                        <span
                          v-if="task.jira_key"
                          class="tag tag-default overview-mini-tag t-num"
                        >
                          {{ task.jira_key }}
                        </span>
                      </div>
                      <div
                        v-if="task.conclusion && task.conclusion.trim() !== task.title.trim()"
                        class="t-xs t-3 mt-1"
                      >
                        上次结论：{{ task.conclusion }}
                      </div>
                    </td>
                    <td style="font-weight: 500">
                      <button
                        v-if="isProjectInMeeting(task.project_id)"
                        type="button"
                        class="btn-inline-proj"
                        @click="openProjectInMeeting(task.project_id)"
                      >
                        {{ task.project_name || reviewProjectName(task.project_id) }}
                      </button>
                      <span v-else>{{ task.project_name || reviewProjectName(task.project_id) }}</span>
                    </td>
                    <td>{{ task.assignee_name || store.personName(task.assignee) }}</td>
                    <td>
                      <span class="tag" :class="conclusionStatusBadge(task).cls">
                        {{ conclusionStatusBadge(task).label }}
                      </span>
                    </td>
                    <td
                      class="t-sm t-num"
                      :class="{ 't-error': isConclusionTaskOverdue(task) }"
                      :style="{ fontWeight: isConclusionTaskOverdue(task) ? 600 : 400 }"
                    >
                      {{ formatConclusionExecution(task) }}
                    </td>
                  </tr>
                </tbody>
              </ResponsiveTable>
            </div>
            <div class="panel-pg-footer">
              <CompactPagination
                v-model:page="conclusionReviewPager.page.value"
                v-model:page-size="conclusionReviewPager.pageSize.value"
                :total="conclusionReviewPager.total.value"
                :page-sizes="[8, 15, 30]"
                unit="条"
                compact
              />
            </div>
          </template>
        </template>

        <template v-else>
          <div v-if="filteredReviewItems.length === 0" class="t-sm t-3" style="padding: var(--sp-4) var(--sp-5)">
            当前筛选条件下暂无上期遗留待办
          </div>
          <template v-else>
            <div class="table-wrap">
              <ResponsiveTable :stack-below="590">
                <thead>
                  <tr>
                    <th data-full style="width: 12em">所属项目</th>
                    <th data-full>待办标题</th>
                    <th style="width: 6.5em">跟进人</th>
                    <th style="width: 7.5em">截止日期</th>
                    <th style="width: 6.5em">现状态</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="it in reviewPager.items.value" :key="it.id">
                    <td style="font-weight: 500">
                      <button
                        v-if="isProjectInMeeting(it.project_id)"
                        type="button"
                        class="btn-inline-proj"
                        @click="openProjectInMeeting(it.project_id)"
                      >
                        {{ reviewProjectName(it.project_id) }}
                      </button>
                      <span v-else>{{ reviewProjectName(it.project_id) }}</span>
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
              </ResponsiveTable>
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
        </template>
      </div>
    </div>

    <!-- 当前议程项目的汇报、后续计划与结论提炼 -->
    <div v-if="activeProject && activeReportDraft" class="panel mb-4">
      <div class="flex items-center justify-between gap-2 mb-3" style="flex-wrap: wrap">
        <div class="flex items-center gap-2" style="flex-wrap: wrap; min-width: 0">
          <h3 class="t-h3" style="margin: 0">项目汇报与结论编辑</h3>
          <select
            class="select active-proj-select"
            :value="activeProject.id"
            aria-label="选择议程项目"
            @change="onActiveProjectDropdown($event)"
          >
            <option v-for="(proj, idx) in projects" :key="proj.id" :value="proj.id">
              {{ idx + 1 }}. {{ proj.name }}（{{ store.personName(proj.reporter) }}）
            </option>
          </select>
          <span v-if="activeProject.report?.submitted" class="tag tag-success">已就绪</span>
          <span v-else class="tag tag-default">未提交</span>
          <span v-if="dirtyMap[activeProject.id]" class="tag tag-warning">有未保存修改</span>
        </div>

        <div class="flex items-center gap-2" style="flex-wrap: wrap">
          <AiSummaryTrigger
            scene="conclusion"
            button-label="提炼结论与行动项"
            modal-title="提炼结论与行动项"
            :meeting-id="meeting.id"
            :project-id="activeProject.id"
            :context-ready="Boolean(meeting?.id && activeProject?.id)"
            :apply-label="canEditCurrentReport && !isEnded ? '填入会议结论' : ''"
            note="请分别核对已记录的结论、已关联的执行任务和普通待办。"
            @apply="onApplyConclusionSummary"
          />
          <button
            v-if="canEditCurrentReport && !isEnded"
            type="button"
            class="btn btn-sm"
            @click="openSummaryImportModal(activeProject)"
          >
            从项目总结导入
          </button>
          <button
            type="button"
            class="btn btn-sm"
            @click="emit('select-project', activeProject.id, 'reporter')"
          >
            单项目汇报视角 ›
          </button>
        </div>
      </div>

      <div
        v-if="conflictMap[activeProject.id]"
        class="overview-conflict-box mb-3"
        role="alert"
      >
        <div class="flex items-center justify-between gap-2 mb-2" style="flex-wrap: wrap">
          <div class="t-xs t-error">
            <b>版本冲突（最新 v{{ conflictMap[activeProject.id]?.serverVersion }}）：</b>
            {{ conflictMap[activeProject.id]?.message }}
          </div>
          <div class="flex items-center gap-2">
            <button
              type="button"
              class="btn btn-sm"
              :disabled="savingConclusionId === activeProject.id"
              @click="adoptLatestConclusion(activeProject)"
            >
              加载最新版覆盖草稿
            </button>
            <button
              type="button"
              class="btn btn-sm btn-primary"
              :disabled="savingConclusionId === activeProject.id"
              @click="resubmitConclusionOnLatest(activeProject)"
            >
              用草稿重提
            </button>
          </div>
        </div>
        <div class="overview-conflict-preview t-xs">
          <div><span class="t-3">最新版 · 本期进展：</span><span class="t-1">{{ conflictMap[activeProject.id]?.serverReport.progress || '（空）' }}</span></div>
          <div><span class="t-3">最新版 · 风险与需协调：</span><span class="t-1">{{ conflictMap[activeProject.id]?.serverReport.risk || '（空）' }}</span></div>
          <div><span class="t-3">最新版 · 后续计划：</span><span class="t-1">{{ conflictMap[activeProject.id]?.serverReport.plans || '（空）' }}</span></div>
          <div><span class="t-3">最新版 · 会议结论：</span><span class="t-1">{{ conflictMap[activeProject.id]?.serverReport.conclusion || '（空）' }}</span></div>
        </div>
      </div>

      <template v-if="canEditCurrentReport">
        <div class="leader-report-grid">
          <div>
            <div class="leader-label-row">
              <label class="form-label" style="margin-bottom: 0">本期进展</label>
              <span
                class="t-xs t-num"
                :class="activeReportDraft.progress.length > REPORT_TEXT_MAX_LEN ? 't-error' : 't-3'"
              >
                {{ activeReportDraft.progress.length }} / {{ REPORT_TEXT_MAX_LEN }}
              </span>
            </div>
            <textarea
              v-model="activeReportDraft.progress"
              class="textarea"
              rows="3"
              :maxlength="REPORT_TEXT_MAX_LEN"
              placeholder="本期完成了什么？还有哪些工作在进行？"
              @input="markProjectDirty(activeProject.id)"
            />
          </div>
          <div>
            <div class="leader-label-row">
              <label class="form-label" style="margin-bottom: 0">风险与需协调事项</label>
              <span
                class="t-xs t-num"
                :class="activeReportDraft.risk.length > REPORT_TEXT_MAX_LEN ? 't-error' : 't-3'"
              >
                {{ activeReportDraft.risk.length }} / {{ REPORT_TEXT_MAX_LEN }}
              </span>
            </div>
            <textarea
              v-model="activeReportDraft.risk"
              class="textarea"
              rows="3"
              :maxlength="REPORT_TEXT_MAX_LEN"
              placeholder="有哪些风险？需要谁协助？"
              @input="markProjectDirty(activeProject.id)"
            />
          </div>
          <div style="grid-column: 1 / -1">
            <div class="leader-label-row">
              <label class="form-label" style="margin-bottom: 0">后续计划</label>
              <span
                class="t-xs t-num"
                :class="activeReportDraft.plans.length > REPORT_TEXT_MAX_LEN ? 't-error' : 't-3'"
              >
                {{ activeReportDraft.plans.length }} / {{ REPORT_TEXT_MAX_LEN }}
              </span>
            </div>
            <textarea
              v-model="activeReportDraft.plans"
              class="textarea"
              rows="2"
              :maxlength="REPORT_TEXT_MAX_LEN"
              placeholder="下一步做什么，何时完成？（选填）"
              @input="markProjectDirty(activeProject.id)"
            />
          </div>
          <div style="grid-column: 1 / -1">
            <label class="form-label">本项目会议结论</label>
            <textarea
              v-model="activeReportDraft.conclusion"
              class="textarea"
              rows="2"
              placeholder="会议结论或下一步要求，会自动写入纪要"
              @input="markProjectDirty(activeProject.id)"
            />
          </div>
        </div>
        <div class="flex justify-end gap-2 mt-3">
          <button
            type="button"
            class="btn btn-sm"
            :disabled="savingConclusionId === activeProject.id"
            @click="saveProjectConclusion(activeProject, false)"
          >
            {{ savingConclusionId === activeProject.id ? '保存中…' : '保存草稿' }}
          </button>
          <button
            type="button"
            class="btn btn-sm btn-primary"
            :disabled="savingConclusionId === activeProject.id"
            @click="saveProjectConclusion(activeProject, true)"
          >
            {{ savingConclusionId === activeProject.id ? '提交中…' : '提交汇报' }}
          </button>
        </div>
      </template>

      <div v-else class="leader-readonly-grid">
        <div class="leader-readonly-card">
          <div class="t-xs t-3 mb-1">本期进展</div>
          <div class="t-sm t-1 leader-prewrap">{{ activeProject.report?.progress || '—' }}</div>
        </div>
        <div class="leader-readonly-card">
          <div class="t-xs t-3 mb-1">风险与需协调事项</div>
          <div
            class="t-sm leader-prewrap"
            :class="activeProject.report?.risk || activeProject.risk ? 't-error' : 't-3'"
          >
            {{ activeProject.report?.risk || activeProject.risk || '—' }}
          </div>
        </div>
        <div class="leader-readonly-card">
          <div class="t-xs t-3 mb-1">后续计划</div>
          <div class="t-sm t-1 leader-prewrap">{{ activeProject.report?.plans || '—' }}</div>
        </div>
        <div class="leader-readonly-card">
          <div class="t-xs t-3 mb-1">本项目会议结论</div>
          <div class="t-sm t-1 leader-prewrap">{{ activeProject.report?.conclusion || '—' }}</div>
        </div>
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
          <ResponsiveTable :stack-below="1010" class="overview-table">
            <thead>
              <tr>
                <th data-full style="width: 11.5em">项目名称</th>
                <th style="width: 5.5em">汇报人</th>
                <th style="width: 8.5em">完成率</th>
                <th style="width: 4.8em; text-align: right">已完成</th>
                <th style="width: 3.6em; text-align: right">逾期</th>
                <th style="width: 3.6em; text-align: right">阻塞</th>
                <th data-full class="col-summary">进展、风险与计划</th>
                <th data-full style="width: 19em">会议结论与执行跟踪</th>
                <th class="col-op" style="width: 10.5em">操作</th>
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
                    <ProgressBar :rate="calcRate(projectDisplayStats(p).done, projectDisplayStats(p).total)" />
                  </td>
                  <td class="t-num" style="text-align: right">
                    {{ projectDisplayStats(p).done }}/{{ projectDisplayStats(p).total }}
                  </td>
                  <td
                    class="t-num"
                    :style="{
                      textAlign: 'right',
                      color: projectDisplayStats(p).overdue > 0 ? 'var(--error)' : 'inherit',
                      fontWeight: projectDisplayStats(p).overdue > 0 ? '600' : '400'
                    }"
                  >
                    {{ projectDisplayStats(p).overdue }}
                  </td>
                  <td
                    class="t-num"
                    :style="{
                      textAlign: 'right',
                      color: projectDisplayStats(p).blocked > 0 ? 'var(--warning-text)' : 'inherit',
                      fontWeight: projectDisplayStats(p).blocked > 0 ? '600' : '400'
                    }"
                  >
                    {{ projectDisplayStats(p).blocked }}
                  </td>
                  <td class="t-sm">
                    <div v-if="p.report?.progress" class="t-1 summary-clamp" :title="p.report.progress">
                      进展：{{ p.report.progress }}
                    </div>
                    <div
                      v-if="p.report?.risk || p.risk"
                      class="t-xs t-error mt-1 summary-clamp"
                      :title="p.report?.risk || p.risk"
                    >
                      风险：{{ p.report?.risk || p.risk }}
                    </div>
                    <div
                      v-if="p.report?.plans"
                      class="t-xs t-2 mt-1 summary-clamp"
                      :title="p.report.plans"
                    >
                      后续计划：{{ p.report.plans }}
                    </div>
                    <div
                      v-if="!p.report?.progress && !p.report?.risk && !p.risk && !p.report?.plans"
                      class="t-3"
                    >
                      —
                    </div>
                  </td>
                  <td>
                    <template v-if="canSaveConclusion(p)">
                      <div class="flex gap-1 items-center">
                        <input
                          v-model="ensureProjectDraft(p).conclusion"
                          type="text"
                          class="input conclusion-input"
                          placeholder="填写本项目会议结论…"
                          @input="markProjectDirty(p.id)"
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
                          冲突(v{{ conflictMap[p.id]?.serverVersion }})：最新结论「{{ conflictMap[p.id]?.serverReport.conclusion || '空' }}」
                          <template v-if="conflictMap[p.id]?.serverReport.plans">
                            · 计划「{{ conflictMap[p.id]?.serverReport.plans }}」
                          </template>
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

                    <MeetingConclusionTasksBar
                      :meeting="meeting"
                      :project="p"
                      :conclusion-dirty="Boolean(dirtyMap[p.id])"
                      compact
                      from-view="overview"
                      @meeting-updated="(u) => emit('meeting-updated', u)"
                      @refresh-meeting="reloadLatestMeeting"
                    />
                  </td>
                  <td class="col-op">
                    <a
                      v-if="activeProject?.id !== p.id"
                      class="link"
                      @click.prevent="selectActiveProject(p.id)"
                    >
                      编辑/草稿
                    </a>
                    <span v-else class="t-xs t-primary" style="margin-right: 8px; font-weight: 600">
                      当前编辑
                    </span>
                    <a
                      v-if="p.meeting_events?.length || projectDisplayTodos(p).length > 0"
                      class="link"
                      @click.prevent="toggleProjectExpand(p.id)"
                    >
                      {{ expandedProjects[p.id] ? '收起' : p.meeting_events?.length ? '展开本场事件' : `待办(${projectDisplayTodos(p).length})` }}
                    </a>
                    <button
                      type="button"
                      class="btn btn-sm"
                      style="margin-right: 4px"
                      @click="openProjectInMeeting(p.id)"
                    >
                      会中汇报
                    </button>
                    <button
                      v-if="!isEnded"
                      type="button"
                      class="btn btn-sm"
                      :class="{ 'btn-primary': expandedAnalyticsProjects[p.id] }"
                      @click="toggleProjectAnalytics(p.id)"
                    >
                      {{ expandedAnalyticsProjects[p.id] ? '收起分析 ▴' : '待办分析 ▾' }}
                    </button>
                  </td>
                </tr>

                <tr v-if="!isEnded && expandedAnalyticsProjects[p.id]" class="expand-detail-row">
                  <td colspan="9" style="padding: 12px 16px">
                    <ProjectSingleAnalyticsPanel :project="p" compact />
                  </td>
                </tr>

                <tr v-if="expandedProjects[p.id]" class="expand-detail-row">
                  <td colspan="9" style="padding: 0">
                    <div class="expand-box">
                      <MeetingEventList v-if="p.meeting_events?.length" :events="p.meeting_events" />
                      <div v-if="!projectDisplayTodos(p).length && !p.meeting_events?.length" class="t-xs t-3" style="padding: 8px 0">
                        该项目暂无待办
                      </div>
                      <template v-else-if="projectDisplayTodos(p).length">
                        <ResponsiveTable :stack-below="545" class="expand-sub-table">
                          <thead>
                            <tr>
                              <th style="width: 11em">所属里程碑</th>
                              <th data-full>待办事项</th>
                              <th style="width: 6.8em">跟进人</th>
                              <th style="width: 5.5em">优先级</th>
                              <th style="width: 9em">起止日期</th>
                              <th style="width: 6em">状态</th>
                            </tr>
                          </thead>
                          <tbody>
                            <tr v-for="t in projectTodoPager.slice(p.id, sortedProjectDisplayTodos(p))" :key="t.id">
                              <td class="t-xs t-2">
                                {{ projectMilestoneTitle(p, t.milestone_id) || '—' }}
                              </td>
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
                              <td class="t-num t-sm">
                                <span>{{ shortMd(t.start_date) }}</span>
                                <span class="t-3"> ~ </span>
                                <span :class="{ 't-error': t.overdue && t.status !== 'done' }">
                                  {{ shortMd(t.end_date) }}
                                </span>
                              </td>
                              <td>
                                <span class="tag" :class="todoStatusMeta(t).cls">
                                  {{ todoStatusMeta(t).label }}
                                </span>
                              </td>
                            </tr>
                          </tbody>
                        </ResponsiveTable>

                        <CompactPagination
                          :page="projectTodoPager.getPage(p.id, projectDisplayTodos(p).length)"
                          :page-size="8"
                          :total="projectDisplayTodos(p).length"
                          unit="条待办"
                          compact
                          @update:page="(pg) => projectTodoPager.setPage(p.id, pg, projectDisplayTodos(p).length)"
                        />
                      </template>
                    </div>
                  </td>
                </tr>
              </template>
            </tbody>
          </ResponsiveTable>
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

    <!-- 从项目周期总结导入弹窗 -->
    <AppModal
      :open="summaryImportOpen"
      :title="`从项目总结导入 · ${activeProject?.name || ''}`"
      width="640px"
      @close="summaryImportOpen = false"
    >
      <div class="t-xs t-3 mb-3">
        导入只复制进展、风险和后续计划，不改动原总结，也不会自动提交。
      </div>

      <div v-if="summaryImportLoading" class="t-sm t-3" style="padding: var(--sp-4) 0">
        正在加载该项目的周期总结…
      </div>
      <div v-else-if="summaryImportError" class="t-sm t-error" style="padding: var(--sp-3) 0">
        {{ summaryImportError }}
      </div>
      <div v-else-if="projectSummaries.length === 0" class="empty" style="padding: var(--sp-6)">
        <p style="margin-bottom: 0">暂无可导入的项目总结</p>
      </div>
      <template v-else>
        <div class="summary-import-list">
          <div
            v-for="s in summaryImportPager.items.value"
            :key="s.id"
            class="summary-import-card"
          >
            <div class="flex items-center justify-between gap-2 mb-1" style="flex-wrap: wrap">
              <div class="flex items-center gap-2">
                <b class="t-sm t-num">{{ s.start_date }} ~ {{ s.end_date }}</b>
                <span
                  v-if="isSummaryOverlappingMeeting(s)"
                  class="tag tag-processing overview-mini-tag"
                >
                  与本期有重叠
                </span>
              </div>
              <button
                type="button"
                class="btn btn-sm btn-primary"
                @click="applyProjectSummaryToActiveReport(s)"
              >
                复制到汇报编辑框
              </button>
            </div>
            <div v-if="s.progress" class="t-xs t-2 summary-import-line">
              <b>进展：</b>{{ s.progress }}
            </div>
            <div v-if="s.risk" class="t-xs t-error summary-import-line">
              <b>风险：</b>{{ s.risk }}
            </div>
            <div v-if="s.plans" class="t-xs t-2 summary-import-line">
              <b>后续计划：</b>{{ s.plans }}
            </div>
            <div v-if="!s.progress && !s.risk && !s.plans" class="t-xs t-3">（无正文内容）</div>
          </div>
        </div>
        <div class="mt-2">
          <CompactPagination
            v-model:page="summaryImportPager.page.value"
            :page-size="summaryImportPager.pageSize.value"
            :total="summaryImportPager.total.value"
            unit="份"
            compact
          />
        </div>
      </template>

      <template #footer>
        <button type="button" class="btn" @click="summaryImportOpen = false">关闭</button>
      </template>
    </AppModal>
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

.overview-mini-tag {
  font-size: calc(var(--fs-xs) * 0.92);
  min-height: var(--ctl-xs);
  height: auto;
  padding: 0.1em 5px;
  line-height: 1.25;
}

.active-proj-select {
  width: clamp(200px, 20vw, 360px);
  max-width: 100%;
  font-weight: 600;
}

.leader-report-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: var(--sp-3);
}

@media (max-width: 860px) {
  .leader-report-grid {
    grid-template-columns: 1fr;
  }
}

.leader-label-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: 4px;
}

.leader-readonly-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: var(--sp-3);
}

@media (max-width: 860px) {
  .leader-readonly-grid {
    grid-template-columns: 1fr;
  }
}

.leader-readonly-card {
  padding: var(--sp-3);
  border: 1px solid var(--border-2);
  border-radius: var(--radius);
  background: var(--bg-page);
}

.leader-prewrap {
  white-space: pre-wrap;
  word-break: break-word;
  line-height: 1.55;
}

.overview-conflict-box {
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  border-radius: var(--radius);
  padding: var(--sp-3);
}

.overview-conflict-preview {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  border: 1px solid var(--border-2);
  line-height: 1.5;
  word-break: break-word;
}

.summary-import-list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.summary-import-card {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: var(--sp-3);
  background: var(--bg-page);
}

.summary-import-line {
  margin-top: 4px;
  white-space: pre-wrap;
  word-break: break-word;
  line-height: 1.5;
}

.btn-inline-proj {
  border: 0;
  background: transparent;
  padding: 0;
  color: var(--primary);
  font: inherit;
  font-weight: 600;
  cursor: pointer;
  text-align: left;
}

.btn-inline-proj:hover {
  text-decoration: underline;
}
</style>
