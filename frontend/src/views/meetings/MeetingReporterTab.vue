<script setup lang="ts">
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { confirmLinkedCompletion } from '@/stores/jiraCompletion'
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import AppDrawer from '@/components/AppDrawer.vue'
import ActionDropdown, { type DropdownMenuItem } from '@/components/ActionDropdown.vue'
import AppModal from '@/components/AppModal.vue'
import AiSummaryTrigger from '@/components/AiSummaryTrigger.vue'
import MeetingEventSwitch from './MeetingEventSwitch.vue'
import MeetingEventList from './MeetingEventList.vue'
import MeetingConclusionTasksBar from './MeetingConclusionTasksBar.vue'
import ProjectEventRemediationPanel from '@/views/projects/ProjectEventRemediationPanel.vue'
import ProjectSingleAnalyticsPanel from '@/views/projects/ProjectSingleAnalyticsPanel.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import JiraStatus from '@/components/JiraStatus.vue'
import JiraSyncModal from '@/components/JiraSyncModal.vue'
import ProgressBar from '@/components/ProgressBar.vue'
import { api, ApiError } from '@/api/client'
import type {
  EventRemediationDetail,
  EventRemediationListItem,
  Meeting,
  MeetingConclusionTask,
  MeetingProject,
  MeetingReport,
  MeetingReviewItem,
  Milestone,
  Project,
  ProjectSummary,
  Todo,
  TodoPriority,
  TodoStatus,
  WritingGenerateResponse,
  WorkItemKind
} from '@/api/types'
import { useClientPagination, useKeyedPagination } from '@/composables/useClientPagination'
import { useAppStore } from '@/stores/app'
import {
  calcRate,
  formatDateTime,
  priorityLabel,
  priorityTagClass,
  priorityWeight,
  shortDate,
  shortMd,
  todoStatusMeta
} from '@/utils/format'
import {
  canRetryJiraTodo,
  formatJiraActionLabel
} from '@/utils/jiraActions'

const props = defineProps<{
  meeting: Meeting
  currentProjectId: number | null
  broadcastingProjectId?: number | null
}>()

const emit = defineEmits<{
  (e: 'select-project', projectId: number): void
  (e: 'present-project', projectId: number): void
  (e: 'meeting-updated', updated: Meeting): void
  (e: 'refresh-meeting'): void
}>()

const store = useAppStore()

const isEnded = computed(() => props.meeting.status === 'ended')
const projects = computed<MeetingProject[]>(() => props.meeting.projects || [])

const currentProject = computed<MeetingProject | null>(() => {
  if (!projects.value.length) return null
  return (
    projects.value.find((p) => p.id === props.currentProjectId) ||
    projects.value[0] ||
    null
  )
})

const currentIndex = computed(() => {
  if (!currentProject.value) return -1
  return projects.value.findIndex((p) => p.id === currentProject.value?.id)
})

// Left project sidebar search & pagination (auto-locates current project's page)
const savedSearch = useRoute().query.q
const projectSearch = ref(typeof savedSearch === 'string' ? savedSearch : '')
const filteredAgendaProjects = computed(() => {
  const q = projectSearch.value.trim().toLowerCase()
  return projects.value
    .map((project, agendaIndex) => ({ project, agendaIndex }))
    .filter(({ project }) => {
      if (!q) return true
      const hay = `${project.name} ${store.groupName(project.group_id)} ${store.personName(project.reporter)} ${project.reporter}`.toLowerCase()
      return hay.includes(q)
    })
})
const projectPager = useClientPagination(filteredAgendaProjects, 10)

watch(projectSearch, () => {
  projectPager.resetPage()
})

watch(
  [() => currentProject.value?.id, filteredAgendaProjects],
  ([pid]) => {
    if (!pid) return
    const idx = filteredAgendaProjects.value.findIndex((entry) => entry.project.id === pid)
    if (idx >= 0) {
      projectPager.goToIndex(idx)
    }
  },
  { immediate: true }
)

// 左侧议程栏可收起（汇报时最大化正文空间）+ 事件大项目下可下拉展开子事件 1, 2, 3
const agendaSidebarCollapsed = ref(false)
const expandedEventProjects = reactive(new Set<number>())

function toggleEventProjectDropdown(projectId: number) {
  if (expandedEventProjects.has(projectId)) {
    expandedEventProjects.delete(projectId)
  } else {
    expandedEventProjects.add(projectId)
  }
}

function eventsForAgendaProject(project: MeetingProject) {
  if (project.id === currentProject.value?.id && showAllProjectEvents.value) {
    return allProjectEvents.value
  }
  return project.meeting_events || []
}

function selectSidebarProject(projectId: number) {
  const target = projects.value.find((p) => p.id === projectId)
  if (target?.group_kind === 'events') {
    if (projectId === currentProject.value?.id) {
      toggleEventProjectDropdown(projectId)
      return
    }
    expandedEventProjects.add(projectId)
  }
  emit('select-project', projectId)
}

function selectSidebarEvent(projectId: number, eventId: number) {
  expandedEventProjects.add(projectId)
  if (currentProject.value?.id !== projectId) {
    jumpInMeetingToProject(projectId, eventId)
    return
  }
  if (!isEnded.value) {
    eventWorkspaceMode.value = 'workspace'
  }
  selectMeetingEvent(eventId)
}

watch(
  () => currentProject.value,
  (proj) => {
    if (proj?.group_kind === 'events') {
      expandedEventProjects.add(proj.id)
    }
  },
  { immediate: true }
)

const embeddedReportMode = ref<'edit' | 'preview'>('preview')

const isEmbeddedEventArchived = computed(() => {
  const d = activeEmbeddedEventDetail.value
  if (d) return Boolean(d.event_status === 'archived' || d.archived_at)
  const s = activeMeetingEventSummary.value
  return Boolean(s && (s.event_status === 'archived' || s.archived_at))
})

const projectNavMoreItems = computed<DropdownMenuItem[]>(() => {
  if (isEnded.value || isCurrentEventProject.value) return []
  return [
    {
      key: 'toggle_analytics',
      label: inlineAnalyticsOpen.value ? '收起项目待办分析' : '项目待办分析',
      active: inlineAnalyticsOpen.value
    }
  ]
})

function onProjectNavMoreSelect(key: string) {
  if (key === 'toggle_analytics') {
    inlineAnalyticsOpen.value = !inlineAnalyticsOpen.value
  }
}

const eventWorkspaceMoreItems = computed<DropdownMenuItem[]>(() => {
  const d = activeEmbeddedEventDetail.value
  const pid = currentProject.value?.id
  const items: DropdownMenuItem[] = [
    {
      key: 'toggle_controls',
      label: eventControlsExpanded.value ? '收起流程图与质量测评' : '展开流程图与质量测评',
      active: eventControlsExpanded.value
    },
    {
      key: 'toggle_event_header',
      label:
        eventControlsExpanded.value && embeddedPanelRef.value?.headerExpanded
          ? '收起事件概览与进度'
          : '展开事件概览与进度'
    },
    {
      key: 'toggle_analytics',
      label: inlineAnalyticsOpen.value ? '收起项目待办分析' : '项目待办分析',
      active: inlineAnalyticsOpen.value
    }
  ]

  if (d && pid) {
    if (d.can_manage && embeddedWorkspaceTab.value === 'report') {
      items.push({
        key: 'ai_draft',
        label: 'AI 填充报告初稿',
        dividerBefore: true
      })
    }
    if (d.can_manage && (embeddedWorkspaceTab.value === 'tasks' || d.report_stage === 'published')) {
      items.push({
        key: 'ai_tasks',
        label: 'AI 拆解改进计划 → 待办 & Jira',
        primary: true,
        dividerBefore: embeddedWorkspaceTab.value === 'tasks'
      })
    }
    if (embeddedWorkspaceTab.value === 'report' && typeof api.incidentReportExportUrl === 'function') {
      items.push({
        key: 'export_docx',
        label: '导出报告 Word',
        href: api.incidentReportExportUrl(pid, d.event.id, 'docx'),
        download: true,
        dividerBefore: true
      })
      items.push({
        key: 'export_md',
        label: '导出报告 MD',
        href: api.incidentReportExportUrl(pid, d.event.id, 'md'),
        download: true
      })
    }
    if (d.can_manage) {
      items.push({
        key: 'toggle_archive',
        label: embeddedPanelRef.value?.togglingArchive
          ? '处理中…'
          : isEmbeddedEventArchived.value
            ? '取消归档（恢复进行中）'
            : '归档该事件',
        disabled: Boolean(embeddedPanelRef.value?.togglingArchive),
        dividerBefore: true
      })
    }
  }

  items.push(
    {
      key: 'summary',
      label: '查看本场事件摘要',
      dividerBefore: true
    },
    {
      key: 'scope',
      label: loadingAllProjectEvents.value
        ? '加载中…'
        : showAllProjectEvents.value
          ? '返回本场事件'
          : '查看项目全部事件',
      disabled: loadingAllProjectEvents.value
    },
    {
      key: 'refresh_event',
      label: '刷新当前事件',
      dividerBefore: true
    }
  )
  return items
})

function onEventWorkspaceMoreSelect(key: string) {
  if (key === 'toggle_controls') {
    eventControlsExpanded.value = !eventControlsExpanded.value
  } else if (key === 'toggle_event_header') {
    if (!eventControlsExpanded.value) {
      eventControlsExpanded.value = true
      if (!embeddedPanelRef.value?.headerExpanded) {
        embeddedPanelRef.value?.toggleHeader?.()
      }
    } else {
      embeddedPanelRef.value?.toggleHeader?.()
    }
  } else if (key === 'toggle_analytics') {
    inlineAnalyticsOpen.value = !inlineAnalyticsOpen.value
  } else if (key === 'ai_draft') {
    embeddedReportMode.value = 'edit'
    void embeddedPanelRef.value?.openAiDraft?.()
  } else if (key === 'ai_tasks') {
    embeddedPanelRef.value?.openAiTasks?.()
  } else if (key === 'toggle_archive') {
    void embeddedPanelRef.value?.toggleArchive?.()
  } else if (key === 'summary') {
    summaryOpen.value = true
  } else if (key === 'scope') {
    void toggleShowAllProjectEvents()
  } else if (key === 'refresh_event') {
    void embeddedPanelRef.value?.refreshDetail?.()
  }
}

const currentUserId = computed(() => store.state.user?.id || '')

const canEditReport = computed(() =>
  store.canEditMeetingReport(props.meeting, currentProject.value)
)

const canManageMs = computed(() => !isEnded.value && store.canManageProject(currentProject.value))
const canCreateMs = computed(() => store.canCreateMilestone(currentProject.value, props.meeting))

const isLiveHostTempMode = computed(
  () =>
    !store.isDedicatedAdmin.value &&
    !store.involvesProject(currentProject.value) &&
    store.isLiveHostOfMeeting(props.meeting, currentProject.value?.id)
)

const canControlBroadcast = computed(
  () =>
    store.canControlMeeting(props.meeting) &&
    (props.meeting.status === 'locked' || props.meeting.status === 'live')
)

const isCurrentProjectPresenting = computed(() =>
  Boolean(currentProject.value && props.meeting.current_project_id === currentProject.value.id)
)

// 会中项目分析和事件评审独立展开，事件列表常显
const inlineAnalyticsOpen = ref(false)
const activeMeetingEventId = ref<number | null>(null)
const eventWorkspaceMode = ref<'workspace' | 'summary'>(isEnded.value ? 'summary' : 'workspace')
const eventControlsExpanded = ref(false)
const summaryOpen = ref(false)
const embeddedWorkspaceTab = ref<'report' | 'tasks'>('report')
const activeEmbeddedEventDetail = ref<EventRemediationDetail | null>(null)
const embeddedPanelRef = ref<InstanceType<typeof ProjectEventRemediationPanel> | null>(null)
const allProjectEvents = ref<EventRemediationListItem[]>([])
const showAllProjectEvents = ref(false)
const loadingAllProjectEvents = ref(false)
let allProjectEventsReqSeq = 0
let pendingJumpEvent: { pid: number; eventId: number } | null = null

const isCurrentEventProject = computed(() => currentProject.value?.group_kind === 'events')
const currentMeetingEvents = computed(() => currentProject.value?.meeting_events || [])

const meetingProgress = computed(() => currentMeetingEvents.value.reduce((sum, ev) => ({
  done: sum.done + (ev.done ?? 0),
  total: sum.total + (ev.total ?? 0)
}), { done: 0, total: 0 }))

const activeMeetingEventSummary = computed(() => {
  const eid = activeMeetingEventId.value
  if (!eid) return null
  return switchableEvents.value.find((ev) => ev.id === eid) || null
})

function onEmbeddedEventDetailLoaded(d: EventRemediationDetail) {
  if (d.event.id === activeMeetingEventId.value) {
    activeEmbeddedEventDetail.value = d
  }
}

const switchableEvents = computed(() =>
  showAllProjectEvents.value ? allProjectEvents.value : currentMeetingEvents.value
)

function confirmDiscardEmbeddedReportDraft(): boolean {
  if (isEnded.value || !embeddedPanelRef.value?.hasUnsavedDraft?.()) return true
  if (typeof window === 'undefined' || typeof window.confirm !== 'function') return true
  return window.confirm('当前事件有未保存的报告、质检或评审修改，切换将丢失这些内容。确认继续？')
}

function selectMeetingEvent(eventId: number) {
  if (isEnded.value || activeMeetingEventId.value === eventId ||
      !switchableEvents.value.some((ev) => ev.id === eventId)) return
  if (!confirmDiscardEmbeddedReportDraft()) return
  activeMeetingEventId.value = eventId
}

function handleEmbeddedSelectEvent(eid: number | null) {
  if (eid) {
    selectMeetingEvent(eid)
    return
  }
  const deletedId = activeMeetingEventId.value
  const remaining = switchableEvents.value.filter((ev) => ev.id !== deletedId)
  allProjectEvents.value = allProjectEvents.value.filter((ev) => ev.id !== deletedId)
  activeEmbeddedEventDetail.value = null
  activeMeetingEventId.value = remaining[0]?.id ?? null
  emit('refresh-meeting')
}

async function refreshAllProjectEvents(projectId: number, switching = false) {
  const seq = ++allProjectEventsReqSeq
  loadingAllProjectEvents.value = true
  try {
    const list = await api.listProjectRemediations(projectId)
    if (seq !== allProjectEventsReqSeq || isUnmounted || isEnded.value || currentProject.value?.id !== projectId) return
    const items = Array.isArray(list) ? list : []
    if (!items.some((ev) => ev.id === activeMeetingEventId.value)) {
      // Never discard a draft because a background refresh dropped its event.
      if (switching ? !confirmDiscardEmbeddedReportDraft() : embeddedPanelRef.value?.hasUnsavedDraft?.()) return
      activeMeetingEventId.value = items[0]?.id ?? null
    }
    allProjectEvents.value = items
    if (switching) showAllProjectEvents.value = true
  } catch (err) {
    if (seq !== allProjectEventsReqSeq || isUnmounted || currentProject.value?.id !== projectId) return
    store.notifyError(err, '加载该项目全部事件失败')
  } finally {
    if (seq === allProjectEventsReqSeq) loadingAllProjectEvents.value = false
  }
}

function refreshEventWorkspace() {
  emit('refresh-meeting')
  if (showAllProjectEvents.value && currentProject.value && !isEnded.value) {
    void refreshAllProjectEvents(currentProject.value.id)
  }
}

async function toggleShowAllProjectEvents() {
  const proj = currentProject.value
  if (!proj || proj.group_kind !== 'events' || isEnded.value || loadingAllProjectEvents.value) return
  if (!showAllProjectEvents.value) {
    await refreshAllProjectEvents(proj.id, true)
    return
  }
  if (!currentMeetingEvents.value.some((ev) => ev.id === activeMeetingEventId.value)) {
    if (!confirmDiscardEmbeddedReportDraft()) return
    activeMeetingEventId.value = currentMeetingEvents.value[0]?.id ?? null
  }
  showAllProjectEvents.value = false
}

function openEmbeddedEvent(eventId: number) {
  if (isEnded.value) return
  if (eventWorkspaceMode.value === 'workspace' && activeMeetingEventId.value !== eventId) {
    if (!confirmDiscardEmbeddedReportDraft()) return
  }
  summaryOpen.value = false
  showAllProjectEvents.value = false
  ++allProjectEventsReqSeq
  loadingAllProjectEvents.value = false
  activeMeetingEventId.value = eventId
  eventWorkspaceMode.value = 'workspace'
}

watch(
  () => currentProject.value?.id,
  (pid) => {
    ++allProjectEventsReqSeq
    loadingAllProjectEvents.value = false
    allProjectEvents.value = []
    inlineAnalyticsOpen.value = false
    showAllProjectEvents.value = false
    eventWorkspaceMode.value = isEnded.value ? 'summary' : 'workspace'
    eventControlsExpanded.value = false
    summaryOpen.value = false
    embeddedWorkspaceTab.value = 'report'
    embeddedReportMode.value = 'preview'
    activeEmbeddedEventDetail.value = null
    if (pid && pendingJumpEvent && pendingJumpEvent.pid === pid) {
      const targetEv = pendingJumpEvent.eventId
      pendingJumpEvent = null
      activeMeetingEventId.value = targetEv
      if (!isEnded.value) {
        eventWorkspaceMode.value = 'workspace'
      }
      return
    }
    pendingJumpEvent = null
    const firstEv = currentProject.value?.meeting_events?.[0]
    activeMeetingEventId.value = firstEv ? firstEv.id : null
  },
  { immediate: true }
)

watch(activeMeetingEventId, (nextId) => {
  if (!nextId || activeEmbeddedEventDetail.value?.event.id !== nextId) {
    activeEmbeddedEventDetail.value = null
  }
  embeddedWorkspaceTab.value = 'report'
  embeddedReportMode.value = 'preview'
})

watch(
  currentMeetingEvents,
  (list) => {
    if (!showAllProjectEvents.value && !list.some((ev) => ev.id === activeMeetingEventId.value)) {
      if (embeddedPanelRef.value?.hasUnsavedDraft?.() && !isEnded.value) return
      activeMeetingEventId.value = list[0]?.id ?? null
    }
  }
)

function isProjectInAgenda(pid: number): boolean {
  return projects.value.some((p) => p.id === pid)
}

function jumpInMeetingToProject(pid: number, eventId?: number | null) {
  if (!isProjectInAgenda(pid)) return
  if (currentProject.value?.id !== pid) {
    pendingJumpEvent = eventId ? { pid, eventId } : null
    emit('select-project', pid)
    return
  }
  if (eventId) {
    if (activeMeetingEventId.value !== eventId && !confirmDiscardEmbeddedReportDraft()) return
    activeMeetingEventId.value = eventId
    if (!isEnded.value) {
      eventWorkspaceMode.value = 'workspace'
    }
  }
}

function canInlineCreateJira(todo: Todo): boolean {
  return !isEnded.value && store.canCreateTodoJira(todo, currentProject.value, props.meeting)
}

function canSelectJira(todo: Todo): boolean {
  return todo.status !== 'done' && canInlineCreateJira(todo)
}

function canRetryJira(todo: Todo): boolean {
  return canRetryJiraTodo(
    todo,
    store.canManageTodoJira(todo, currentProject.value),
    isEnded.value
  )
}

function jiraCheckboxTitle(todo: Todo): string {
  if (todo.status === 'done') return '已完成待办不可勾选'
  if (canInlineCreateJira(todo)) return '勾选用于批量转 Jira'
  if (todo.jira_key || todo.sync_state !== 'unlinked') return '已关联或正在同步 Jira，无需勾选'
  return '当前账号没有该待办的建单权限'
}

const canCreateTodo = computed(
  () => !isEnded.value && store.canCreateTodoInProject(currentProject.value, props.meeting)
)

const canAssignOthersOnCreate = computed(() =>
  store.canAssignOthersOnTodoCreate(currentProject.value, props.meeting)
)

function canEditTodo(todo: Todo): boolean {
  return !isEnded.value && store.canEditTodoInProject(todo, currentProject.value, props.meeting)
}

function canDeleteTodo(todo: Todo): boolean {
  return !isEnded.value && store.canDeleteTodoInProject(todo, currentProject.value, props.meeting)
}

function canCompleteTodo(todo: Todo): boolean {
  return !isEnded.value && store.canCompleteTodoInProject(todo, currentProject.value, props.meeting)
}

const activeProjectFollowers = computed(() => {
  const list = currentProject.value?.followers || []
  if (!store.state.people.length) return list
  return list.filter((uid) => {
    const p = store.personOf(uid)
    return Boolean(p && p.active && p.role !== 'pending')
  })
})

const selectableProjectFollowers = computed(() =>
  store.filterSelectableMemberIds(activeProjectFollowers.value)
)

const milestoneFollowerOptions = computed(() => {
  const cur = editingMs.value?.assignee
  return Array.from(new Set([...selectableProjectFollowers.value, ...(cur ? [cur] : [])]))
})

const todoFollowerOptions = computed(() => {
  const cur = editingTodo.value?.assignee
  return Array.from(new Set([...selectableProjectFollowers.value, ...(cur ? [cur] : [])]))
})

const projectRate = computed(() => {
  const st = currentProject.value?.stats
  if (!st) return null
  return calcRate(st.done, st.total)
})

// Navigation (local view switch only — never broadcasts)
function goPrev() {
  if (currentIndex.value <= 0) return
  const prev = projects.value[currentIndex.value - 1]
  if (prev) emit('select-project', prev.id)
}

function goNext() {
  if (currentIndex.value < 0 || currentIndex.value >= projects.value.length - 1) return
  const next = projects.value[currentIndex.value + 1]
  if (next) emit('select-project', next.id)
}

function onSelectDropdown(event: Event) {
  const el = event.target as HTMLSelectElement
  const pid = Number(el.value)
  if (currentProject.value) {
    // Keep DOM select synced to currentProject until parent confirms switch
    el.value = String(currentProject.value.id)
  }
  if (pid && pid !== currentProject.value?.id) {
    emit('select-project', pid)
  }
}

const REPORT_TEXT_MAX_LEN = 5000

// Report & conclusion state (with report_version optimistic locking)
const reportForm = reactive({
  progress: '',
  risk: '',
  plans: '',
  conclusion: ''
})
const reportBaseSnapshot = reactive({
  progress: '',
  risk: '',
  plans: '',
  conclusion: ''
})
const reportBaseVersion = ref(0)
const reportBaseConclusion = ref('')
const reportBasePeriod = ref('')
const reportBaseMeetingId = ref(props.meeting.id)
const reportBaseProjectId = ref<number | null>(null)
const reportBaseProjectName = ref('')
const meetingBaseVersion = ref(props.meeting.version)
const reportDirty = ref(false)
const savingReport = ref(false)
let reportSaveSeq = 0
const lastSubmittedFlag = ref(false)
const conflictServerReport = ref<MeetingReport | null>(null)
const conflictMeetingVersion = ref(0)
const conflictMessage = ref('')
const loadingConflict = ref(false)

const isConclusionDraftDirty = computed(
  () =>
    reportDirty.value &&
    reportForm.conclusion.trim() !== (currentProject.value?.report?.conclusion || '').trim()
)

interface PreservedReportDraft {
  projectName: string
  reason: string
  progress: string
  risk: string
  plans: string
  conclusion: string
}
const preservedDraft = ref<PreservedReportDraft | null>(null)

function savePreservedDraft(projectName: string, reason: string) {
  preservedDraft.value = {
    projectName: projectName || '原项目',
    reason,
    progress: reportForm.progress,
    risk: reportForm.risk,
    plans: reportForm.plans,
    conclusion: reportForm.conclusion
  }
}

function dismissPreservedDraft() {
  preservedDraft.value = null
}

function preserveDraftBeforeMeetingUpdate(nextMeeting: Meeting) {
  if (!reportDirty.value || !canEditReport.value) return
  if (nextMeeting.id !== props.meeting.id) return
  const basePid = reportBaseProjectId.value ?? currentProject.value?.id ?? null
  const baseName =
    reportBaseProjectName.value ||
    currentProject.value?.name ||
    (basePid ? `项目 #${basePid}` : '原项目')
  if (nextMeeting.status === 'ended' && props.meeting.status !== 'ended') {
    savePreservedDraft(
      baseName,
      '会议已被外部结束并冻结快照，以下为您的未保存草稿，可复制保存'
    )
    store.toast('会议已结束，您的未保存草稿已保留在备份区供复制', 'info', 4200)
    return
  }
  if (basePid !== null && !(nextMeeting.projects || []).some((p) => p.id === basePid)) {
    savePreservedDraft(
      baseName,
      '原项目已被移出本场议程，以下为您的未保存草稿，可复制保存'
    )
    store.toast('当前汇报项目已被移出议程，您的未保存草稿已保留在备份区供复制', 'info', 4200)
  }
}

function meetingPeriodKey(m: Meeting): string {
  return `${m.kind}|${m.start_date}|${m.end_date}`
}

function syncReportFormFromProject(proj: MeetingProject | null) {
  reportForm.progress = proj?.report?.progress || ''
  reportForm.risk = proj?.report?.risk || ''
  reportForm.plans = proj?.report?.plans || ''
  reportForm.conclusion = proj?.report?.conclusion || ''
  reportBaseSnapshot.progress = reportForm.progress
  reportBaseSnapshot.risk = reportForm.risk
  reportBaseSnapshot.plans = reportForm.plans
  reportBaseSnapshot.conclusion = reportForm.conclusion
  reportBaseVersion.value = proj?.report?.version ?? 0
  reportBaseConclusion.value = proj?.report?.conclusion || ''
  reportBasePeriod.value = meetingPeriodKey(props.meeting)
  reportBaseMeetingId.value = props.meeting.id
  reportBaseProjectId.value = proj?.id ?? null
  reportBaseProjectName.value = proj?.name || ''
  meetingBaseVersion.value = props.meeting.version
  reportDirty.value = false
  conflictServerReport.value = null
  conflictMeetingVersion.value = 0
  conflictMessage.value = ''
}

function clearDraftState() {
  syncReportFormFromProject(currentProject.value)
}

function closeAllWriteModals() {
  ++reportSaveSeq
  savingReport.value = false
  loadingConflict.value = false
  ++summaryImportReqSeq
  summaryImportOpen.value = false
  summaryImportLoading.value = false
  jiraModalOpen.value = false
  singleJiraTodo.value = null
  msModalOpen.value = false
  editingMs.value = null
  msTargetProjectId.value = null
  deletingMs.value = null
  todoDrawerOpen.value = false
  editingTodo.value = null
  todoTargetProjectId.value = null
  blockingTodo.value = null
  deletingTodo.value = null
}

const refreshTimers = new Set<ReturnType<typeof setTimeout>>()
let isUnmounted = false

function clearScheduledRefreshes() {
  for (const timer of refreshTimers) {
    clearTimeout(timer)
  }
  refreshTimers.clear()
}

function scheduleRefresh(fn: () => void, ms: number) {
  if (isUnmounted) return
  const expectedMeetingId = props.meeting.id
  const timer = setTimeout(() => {
    refreshTimers.delete(timer)
    if (isUnmounted || props.meeting.id !== expectedMeetingId) return
    fn()
  }, ms)
  refreshTimers.add(timer)
}

watch(
  () => props.meeting.id,
  () => {
    clearScheduledRefreshes()
    closeAllWriteModals()
    preservedDraft.value = null
    clearDraftState()
  }
)

onBeforeUnmount(() => {
  isUnmounted = true
  ++msReqSeq
  ++summaryImportReqSeq
  clearScheduledRefreshes()
})

// Live full project milestones & todos fetched when !isEnded so meeting view matches ProjectDetailView 1:1
const liveProjectDetail = ref<Project | null>(null)
const extraMilestones = ref<Milestone[]>([])
let msReqSeq = 0
const collapsedMs = reactive<Record<number, boolean>>({})
const selectedTodoIds = ref<number[]>([])
const msTodoPager = useKeyedPagination(10)

async function loadExtraMilestones(projectId: number) {
  const seq = ++msReqSeq
  const proj = currentProject.value
  // 未结束会议拉取实时项目全量数据；已结束旧快照若无 all_todos 也按需补齐历史已完成待办（只读展示）
  const needsLegacyEndedBackfill = Boolean(isEnded.value && proj && !Array.isArray(proj.all_todos))
  if ((!needsLegacyEndedBackfill && isEnded.value) || proj?.group_kind === 'events') {
    liveProjectDetail.value = null
    extraMilestones.value = []
    return
  }
  try {
    if (typeof api.getProject === 'function') {
      const full = await api.getProject(projectId)
      if (
        isUnmounted ||
        seq !== msReqSeq ||
        currentProject.value?.id !== projectId
      ) {
        return
      }
      liveProjectDetail.value = full || null
      extraMilestones.value = Array.isArray(full?.milestones) ? full.milestones : []
      return
    }
    if (isEnded.value) return
    const list = await api.listMilestones(projectId)
    if (
      isUnmounted ||
      seq !== msReqSeq ||
      isEnded.value ||
      currentProject.value?.id !== projectId
    ) {
      return
    }
    liveProjectDetail.value = null
    extraMilestones.value = Array.isArray(list) ? list : []
  } catch {
    // ignore and keep meeting snapshot fallback
  }
}

watch(
  () => currentProject.value?.id,
  (pid, oldPid) => {
    if (oldPid !== undefined) {
      closeAllWriteModals()
    }
    syncReportFormFromProject(currentProject.value)
    selectedTodoIds.value = []
    liveProjectDetail.value = null
    if (pid) {
      loadExtraMilestones(pid)
    } else {
      ++msReqSeq
      extraMilestones.value = []
    }
  },
  { immediate: true }
)

watch(
  () => props.meeting,
  () => {
    const proj = currentProject.value
    if (!proj) return
    if (!reportDirty.value) {
      syncReportFormFromProject(proj)
    } else if (
      !isEnded.value &&
      !conflictServerReport.value &&
      props.meeting.id === reportBaseMeetingId.value &&
      proj.id === reportBaseProjectId.value &&
      (proj.report?.version ?? 0) === reportBaseVersion.value &&
      (proj.report?.progress || '') === reportBaseSnapshot.progress &&
      (proj.report?.risk || '') === reportBaseSnapshot.risk &&
      (proj.report?.plans || '') === reportBaseSnapshot.plans &&
      (proj.report?.conclusion || '') === reportBaseConclusion.value &&
      meetingPeriodKey(props.meeting) === reportBasePeriod.value
    ) {
      meetingBaseVersion.value = props.meeting.version
    }
    if (!isEnded.value && proj.group_kind !== 'events') {
      void loadExtraMilestones(proj.id)
    }
  }
)

// Import / copy from pre-meeting ProjectSummary (/api/projects/{id}/summaries)
const summaryImportOpen = ref(false)
const summaryImportLoading = ref(false)
const summaryImportError = ref('')
const projectSummaries = ref<ProjectSummary[]>([])
const summaryImportPager = useClientPagination(projectSummaries, 6)
let summaryImportReqSeq = 0

function isSummaryOverlappingMeeting(s: ProjectSummary): boolean {
  return Boolean(
    s.start_date <= props.meeting.end_date && s.end_date >= props.meeting.start_date
  )
}

function onApplyConclusionSummary(doc: WritingGenerateResponse, done: () => void) {
  if (!canEditReport.value || isEnded.value) return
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
  const existing = (reportForm.conclusion || '').trim()
  if (existing && !window.confirm('是否将提炼结果追加到当前会议结论？')) return
  reportForm.conclusion = existing ? `${existing}\n${text}` : text
  reportDirty.value = true
  done()
  store.toast('已填入会议结论，核对后请保存', 'success')
}

async function openSummaryImportModal() {
  const proj = currentProject.value
  if (!proj || !canEditReport.value || isEnded.value) return
  summaryImportOpen.value = true
  summaryImportError.value = ''
  projectSummaries.value = []
  summaryImportPager.resetPage()
  const seq = ++summaryImportReqSeq
  const targetPid = proj.id
  summaryImportLoading.value = true
  try {
    const list = await api.listProjectSummaries(targetPid)
    if (isUnmounted || seq !== summaryImportReqSeq || currentProject.value?.id !== targetPid) {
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

function applyProjectSummaryToReport(s: ProjectSummary) {
  if (!canEditReport.value || isEnded.value) return
  const hasExisting = Boolean(
    reportForm.progress.trim() || reportForm.risk.trim() || reportForm.plans.trim()
  )
  if (hasExisting) {
    const ok = window.confirm(
      '当前汇报编辑框已有内容，是否用所选项目总结覆盖进展、风险与后续计划？'
    )
    if (!ok) return
  }
  reportForm.progress = s.progress || ''
  reportForm.risk = s.risk || ''
  reportForm.plans = s.plans || ''
  reportDirty.value = true
  summaryImportOpen.value = false
  store.toast('已将项目周期总结复制至当前汇报编辑框，请核对后保存或提交', 'success')
}

async function saveReport(submitted: boolean) {
  const proj = currentProject.value
  if (!proj || !canEditReport.value || savingReport.value) return
  if (reportForm.progress.length > REPORT_TEXT_MAX_LEN) {
    store.toast(`本期进展不能超过 ${REPORT_TEXT_MAX_LEN} 字`, 'error')
    return
  }
  if (reportForm.risk.length > REPORT_TEXT_MAX_LEN) {
    store.toast(`风险与需协调事项不能超过 ${REPORT_TEXT_MAX_LEN} 字`, 'error')
    return
  }
  if (reportForm.plans.length > REPORT_TEXT_MAX_LEN) {
    store.toast(`后续计划不能超过 ${REPORT_TEXT_MAX_LEN} 字`, 'error')
    return
  }
  const seq = ++reportSaveSeq
  const mid = props.meeting.id
  const current = () => !isUnmounted && seq === reportSaveSeq &&
    props.meeting.id === mid && currentProject.value?.id === proj.id
  const sent = { ...reportForm }
  lastSubmittedFlag.value = submitted
  savingReport.value = true
  try {
    const updated = await api.submitReport(props.meeting.id, {
      project_id: proj.id,
      progress: reportForm.progress,
      risk: reportForm.risk,
      plans: reportForm.plans,
      conclusion: reportForm.conclusion,
      submitted,
      version: meetingBaseVersion.value,
      report_version: reportBaseVersion.value
    })
    if (!current()) return
    const updatedProj = (updated.projects || []).find((p) => p.id === proj.id)
    reportBaseSnapshot.progress = updatedProj?.report?.progress ?? reportForm.progress
    reportBaseSnapshot.risk = updatedProj?.report?.risk ?? reportForm.risk
    reportBaseSnapshot.plans = updatedProj?.report?.plans ?? reportForm.plans
    reportBaseSnapshot.conclusion = updatedProj?.report?.conclusion ?? reportForm.conclusion
    reportBaseVersion.value = updatedProj?.report?.version ?? reportBaseVersion.value + 1
    reportBaseConclusion.value = updatedProj?.report?.conclusion ?? reportForm.conclusion
    reportBasePeriod.value = meetingPeriodKey(updated)
    reportBaseMeetingId.value = updated.id
    reportBaseProjectId.value = proj.id
    meetingBaseVersion.value = updated.version
    reportDirty.value = sent.progress !== reportForm.progress || sent.risk !== reportForm.risk ||
      sent.plans !== reportForm.plans || sent.conclusion !== reportForm.conclusion
    conflictServerReport.value = null
    conflictMessage.value = ''
    emit('meeting-updated', updated)
    store.emitLiveSync('meeting', {
      meetingId: props.meeting.id,
      projectId: proj.id
    })
    store.toast(submitted ? '本期汇报已提交（状态：已就绪）' : '汇报草稿已保存', 'success')
  } catch (err) {
    if (!current()) return
    if (err instanceof ApiError && err.status === 409) {
      if (err.message && err.message.includes('解除执行任务关联')) {
        reportDirty.value = true
        store.notifyError(err, '请先解除执行任务关联，再清空会议结论')
        return
      }
      // Preserve draft strictly — never clear or overwrite reportForm
      reportDirty.value = true
      conflictMessage.value =
        err.message || '其他人已更新了本项目的本期汇报，您的未保存草稿已完整保留'
      loadingConflict.value = true
      try {
        const latest = await api.getMeeting(props.meeting.id)
        if (!current()) return
        const latestProj = (latest.projects || []).find((p) => p.id === proj.id)
        if (latest.status === 'ended') {
          savePreservedDraft(
            proj.name,
            '会议已结束并冻结快照，以下为您的未保存草稿，可复制保存'
          )
          syncReportFormFromProject(latestProj ?? null)
          emit('meeting-updated', latest)
          store.toast('会议已结束，已加载结会快照，您的未保存草稿已保留在备份区供复制', 'info', 4200)
          return
        }
        if (!latestProj) {
          savePreservedDraft(
            proj.name,
            '原项目已被移出本场议程，以下为您的未保存草稿，可复制保存'
          )
          reportDirty.value = false
          conflictServerReport.value = null
          conflictMessage.value = ''
          emit('meeting-updated', latest)
          store.toast('原项目已被移出本场议程，您的未保存草稿已保留在备份区供复制', 'info', 4200)
          return
        }
        conflictMeetingVersion.value = latest.version
        conflictServerReport.value = latestProj.report ?? {
          progress: '',
          risk: '',
          plans: '',
          conclusion: '',
          submitted: false,
          version: reportBaseVersion.value
        }
        emit('meeting-updated', latest)
      } catch (loadError) {
        if (!current()) return
        conflictServerReport.value = null
        store.notifyError(loadError, '读取最新汇报失败，草稿已保留，请稍后重试保存')
      } finally {
        if (seq === reportSaveSeq) loadingConflict.value = false
      }
      store.toast('汇报版本已更新，草稿已保留，请先核对最新版', 'error', 4200)
      return
    }
    store.notifyError(err, '保存汇报失败')
  } finally {
    if (seq === reportSaveSeq) savingReport.value = false
  }
}

async function resubmitDraftOnLatest() {
  if (!conflictServerReport.value || savingReport.value) return
  meetingBaseVersion.value = conflictMeetingVersion.value
  reportBaseVersion.value = conflictServerReport.value.version ?? reportBaseVersion.value
  reportBaseConclusion.value = conflictServerReport.value.conclusion || ''
  reportBasePeriod.value = meetingPeriodKey(props.meeting)
  conflictServerReport.value = null
  conflictMessage.value = ''
  await saveReport(lastSubmittedFlag.value)
}

function discardDraftAndLoadLatest() {
  if (!conflictServerReport.value) return
  meetingBaseVersion.value = conflictMeetingVersion.value
  reportForm.progress = conflictServerReport.value.progress || ''
  reportForm.risk = conflictServerReport.value.risk || ''
  reportForm.plans = conflictServerReport.value.plans || ''
  reportForm.conclusion = conflictServerReport.value.conclusion || ''
  reportBaseSnapshot.progress = reportForm.progress
  reportBaseSnapshot.risk = reportForm.risk
  reportBaseSnapshot.plans = reportForm.plans
  reportBaseSnapshot.conclusion = reportForm.conclusion
  reportBaseVersion.value = conflictServerReport.value.version ?? 0
  reportBaseConclusion.value = conflictServerReport.value.conclusion || ''
  reportBasePeriod.value = meetingPeriodKey(props.meeting)
  reportBaseMeetingId.value = props.meeting.id
  reportBaseProjectId.value = currentProject.value?.id ?? null
  reportDirty.value = false
  conflictServerReport.value = null
  conflictMessage.value = ''
  store.toast('已放弃草稿并加载最新版汇报', 'info')
}

// Todo scope filter & search (aligned with ProjectDetailView: 全部 / 未完成 / 已完成 / 我的 + 搜索)
type ReporterTodoScope = 'all' | 'open' | 'done' | 'mine'
const todoScope = ref<ReporterTodoScope>('all')
const todoKeyword = ref('')
const expandedTodoExtraIds = ref<Set<number>>(new Set())

const TODO_EXTRA_FIELD_DEFS = [
  { key: 'description', label: '待办说明' },
  { key: 'progress', label: '当前进展' },
  { key: 'outcome', label: '交付成果' },
  { key: 'impact', label: '影响评估' },
  { key: 'next_steps', label: '后续推进' }
] as const

function todoExtraEntries(todo: Todo): Array<{ key: string; label: string; value: string }> {
  const out: Array<{ key: string; label: string; value: string }> = []
  for (const def of TODO_EXTRA_FIELD_DEFS) {
    const val = (todo[def.key] || '').trim()
    if (val) out.push({ key: def.key, label: def.label, value: val })
  }
  return out
}

function hasTodoDetails(todo: Todo): boolean {
  return todoExtraEntries(todo).length > 0
}

function toggleTodoExtra(todoId: number) {
  const next = new Set(expandedTodoExtraIds.value)
  if (next.has(todoId)) next.delete(todoId)
  else next.add(todoId)
  expandedTodoExtraIds.value = next
}

function isTodoExtraExpanded(todoId: number): boolean {
  return expandedTodoExtraIds.value.has(todoId)
}

function compareProjectTodos(a: Todo, b: Todo) {
  if (a.status === 'done' && b.status === 'done') {
    const ca = a.completed_at || ''
    const cb = b.completed_at || ''
    return ca === cb ? b.id - a.id : ca < cb ? 1 : -1
  }
  if (a.status === 'done') return 1
  if (b.status === 'done') return -1
  const p = priorityWeight(a.priority) - priorityWeight(b.priority)
  if (p !== 0) return p
  const ea = a.end_date || '9999-99-99'
  const eb = b.end_date || '9999-99-99'
  return ea === eb ? a.id - b.id : ea < eb ? -1 : 1
}

const allProjectTodos = computed<Todo[]>(() => {
  const proj = currentProject.value
  if (!proj) return []
  if (
    !isEnded.value &&
    liveProjectDetail.value &&
    liveProjectDetail.value.id === proj.id &&
    Array.isArray(liveProjectDetail.value.todos)
  ) {
    return liveProjectDetail.value.todos
  }
  if (Array.isArray(proj.all_todos)) {
    return proj.all_todos
  }
  // 兼容旧版已结束快照：保留冻结待办状态，同时补齐未收入快照的历史已完成/周期外待办
  if (
    isEnded.value &&
    liveProjectDetail.value &&
    liveProjectDetail.value.id === proj.id &&
    Array.isArray(liveProjectDetail.value.todos)
  ) {
    const base = proj.todos || []
    const baseIds = new Set(base.map((t) => t.id))
    const extras = liveProjectDetail.value.todos.filter((t) => !baseIds.has(t.id))
    return [...base, ...extras]
  }
  return proj.todos || []
})

const displayProjectStats = computed(() => {
  const list = allProjectTodos.value
  const total = list.length
  const done = list.filter((t) => t.status === 'done').length
  const open = total - done
  const overdue = list.filter((t) => t.status !== 'done' && t.overdue).length
  const blocked = list.filter((t) => t.status !== 'done' && Boolean(t.block_reason)).length
  return {
    total,
    done,
    open,
    overdue,
    blocked,
    rate: calcRate(done, total)
  }
})

// Merged milestones & todos grouping (aligned with ProjectDetailView)
interface MilestoneGroup {
  milestone: Milestone
  seq: number
  todos: Todo[]
  totalCount: number
  doneCount: number
  overdueCount: number
  rate: number | null
}

const allMilestoneGroups = computed<MilestoneGroup[]>(() => {
  const proj = currentProject.value
  if (!proj) return []

  const msMap = new Map<number, Milestone>()
  const baseMilestones = Array.isArray(proj.all_milestones) ? proj.all_milestones : proj.milestones || []
  for (const ms of baseMilestones) {
    msMap.set(ms.id, ms)
  }
  if (!isEnded.value || !Array.isArray(proj.all_milestones)) {
    for (const ms of extraMilestones.value) {
      const existing = msMap.get(ms.id)
      // Prefer latest version & description from live project detail
      msMap.set(ms.id, existing ? { ...existing, ...ms } : ms)
    }
  }

  const ordered = Array.from(msMap.values()).sort(
    (a, b) => a.order - b.order || a.id - b.id
  )
  const todosByMs = new Map<number, Todo[]>()
  for (const t of allProjectTodos.value) {
    const bucket = todosByMs.get(t.milestone_id) || []
    bucket.push(t)
    todosByMs.set(t.milestone_id, bucket)
  }
  for (const list of todosByMs.values()) {
    list.sort(compareProjectTodos)
  }

  const groups: MilestoneGroup[] = ordered.map((ms, idx) => {
    const list = todosByMs.get(ms.id) || []
    todosByMs.delete(ms.id)
    const doneCount = list.filter((t) => t.status === 'done').length
    const overdueCount = list.filter((t) => t.status !== 'done' && t.overdue).length
    return {
      milestone: ms,
      seq: idx + 1,
      todos: list,
      totalCount: list.length,
      doneCount,
      overdueCount,
      rate: calcRate(doneCount, list.length)
    }
  })

  // Fallback group for any orphan todos in snapshot
  for (const [msId, list] of todosByMs.entries()) {
    const doneCount = list.filter((t) => t.status === 'done').length
    const overdueCount = list.filter((t) => t.status !== 'done' && t.overdue).length
    groups.push({
      milestone: {
        id: msId,
        project_id: proj.id,
        title: `里程碑 #${msId}`,
        description: '',
        assignee: null,
        order: 9999,
        start_date: null,
        end_date: null,
        version: 1
      },
      seq: groups.length + 1,
      todos: list,
      totalCount: list.length,
      doneCount,
      overdueCount,
      rate: calcRate(doneCount, list.length)
    })
  }

  return groups
})

const milestoneTitleMap = computed(
  () => new Map(allMilestoneGroups.value.map((g) => [g.milestone.id, g.milestone.title]))
)

const normalizedTodoKeyword = computed(() => todoKeyword.value.trim().toLowerCase())

const searchedProjectTodos = computed<Todo[]>(() => {
  const kw = normalizedTodoKeyword.value
  if (!kw) return allProjectTodos.value
  return allProjectTodos.value.filter((t) =>
    [
      t.title,
      t.jira_key,
      t.assignee,
      store.personName(t.assignee),
      milestoneTitleMap.value.get(t.milestone_id)
    ].some((v) => v?.toLowerCase().includes(kw))
  )
})

const reporterTodoScopes = computed(() => {
  const list = searchedProjectTodos.value
  const total = list.length
  const done = list.filter((t) => t.status === 'done').length
  const mine = list.filter((t) => t.assignee === currentUserId.value).length
  return [
    { key: 'all' as const, label: '全部', count: total },
    { key: 'open' as const, label: '未完成', count: total - done },
    { key: 'done' as const, label: '已完成', count: done },
    { key: 'mine' as const, label: '我的', count: mine }
  ]
})

const visibleProjectTodos = computed<Todo[]>(() => {
  const list = searchedProjectTodos.value
  if (todoScope.value === 'open') return list.filter((t) => t.status !== 'done')
  if (todoScope.value === 'done') return list.filter((t) => t.status === 'done')
  if (todoScope.value === 'mine') return list.filter((t) => t.assignee === currentUserId.value)
  return list
})

const hasTodoFilters = computed(
  () => Boolean(normalizedTodoKeyword.value) || todoScope.value !== 'all'
)

function resetTodoFilters() {
  todoScope.value = 'all'
  todoKeyword.value = ''
}

const milestoneGroups = computed<MilestoneGroup[]>(() => {
  if (!hasTodoFilters.value) return allMilestoneGroups.value
  const visibleIds = new Set(visibleProjectTodos.value.map((t) => t.id))
  const filtered: MilestoneGroup[] = []
  for (const grp of allMilestoneGroups.value) {
    const matched = grp.todos.filter((t) => visibleIds.has(t.id))
    if (matched.length > 0) {
      filtered.push({
        ...grp,
        todos: matched
      })
    }
  }
  return filtered
})

const allMilestonesCollapsed = computed(
  () =>
    milestoneGroups.value.length > 0 &&
    milestoneGroups.value.every((g) => Boolean(collapsedMs[g.milestone.id]))
)

function toggleAllMilestonesCollapse() {
  const nextCollapsed = !allMilestonesCollapsed.value
  for (const g of milestoneGroups.value) {
    collapsedMs[g.milestone.id] = nextCollapsed
  }
}

const visibleTodosWithDetails = computed(() =>
  visibleProjectTodos.value.filter((t) => hasTodoDetails(t))
)

const allTodoDetailsExpanded = computed(
  () =>
    visibleTodosWithDetails.value.length > 0 &&
    visibleTodosWithDetails.value.every((t) => expandedTodoExtraIds.value.has(t.id))
)

function toggleAllTodoDetails() {
  if (allTodoDetailsExpanded.value) {
    expandedTodoExtraIds.value = new Set()
  } else {
    expandedTodoExtraIds.value = new Set(visibleTodosWithDetails.value.map((t) => t.id))
  }
}

const msToolbarMoreItems = computed<DropdownMenuItem[]>(() => {
  const items: DropdownMenuItem[] = []
  if (!isEnded.value && canCreateMs.value && allMilestoneGroups.value.length > 0) {
    items.push({ key: 'add_ms', label: '+ 新增里程碑' })
  }
  if (milestoneGroups.value.length > 0) {
    items.push({
      key: 'toggle_collapse',
      label: allMilestonesCollapsed.value ? '展开全部里程碑' : '收起全部里程碑',
      dividerBefore: items.length > 0
    })
  }
  if (visibleTodosWithDetails.value.length > 0) {
    items.push({
      key: 'toggle_details',
      label: allTodoDetailsExpanded.value ? '收起全部进展详情' : '展开全部进展详情'
    })
  }
  if (hasTodoFilters.value) {
    items.push({ key: 'reset_filters', label: '重置待办筛选', dividerBefore: items.length > 0 })
  }
  return items
})

function onMsToolbarMoreSelect(key: string) {
  if (key === 'add_ms') openAddMilestone()
  else if (key === 'toggle_collapse') toggleAllMilestonesCollapse()
  else if (key === 'toggle_details') toggleAllTodoDetails()
  else if (key === 'reset_filters') resetTodoFilters()
}

function milestoneTableColspan(grp: MilestoneGroup): number {
  return (
    6 +
    (hasAnyBatchableTodoInMilestone(grp) ? 1 : 0) +
    (hasAnyTodoActionInMilestone(grp) ? 1 : 0)
  )
}

function hasAnyBatchableTodoInMilestone(grp: MilestoneGroup): boolean {
  return !isEnded.value && grp.todos.some((t) => canSelectJira(t))
}

function isMilestoneAllSelected(grp: MilestoneGroup): boolean {
  const selectable = grp.todos.filter(canSelectJira)
  if (selectable.length === 0) return false
  return selectable.every((t) => selectedTodoIds.value.includes(t.id))
}

function isMilestonePartiallySelected(grp: MilestoneGroup): boolean {
  const selectable = grp.todos.filter(canSelectJira)
  if (selectable.length === 0) return false
  const cnt = selectable.filter((t) => selectedTodoIds.value.includes(t.id)).length
  return cnt > 0 && cnt < selectable.length
}

function toggleSelectMilestoneAll(grp: MilestoneGroup, checked: boolean) {
  const selectable = grp.todos.filter(canSelectJira)
  const next = new Set(selectedTodoIds.value)
  for (const t of selectable) {
    if (checked) next.add(t.id)
    else next.delete(t.id)
  }
  selectedTodoIds.value = Array.from(next)
}

function hasAnyTodoActionInMilestone(grp: MilestoneGroup): boolean {
  if (isEnded.value) return false
  return grp.todos.some((t) => canCompleteTodo(t) || canEditTodo(t) || canDeleteTodo(t))
}

const milestonePager = useClientPagination(milestoneGroups, 8)

watch([todoScope, normalizedTodoKeyword], () => {
  milestonePager.resetPage()
  msTodoPager.reset()
  if (hasTodoFilters.value) {
    for (const g of allMilestoneGroups.value) {
      collapsedMs[g.milestone.id] = false
    }
  }
})

watch(
  () => currentProject.value?.id,
  () => {
    todoScope.value = 'all'
    todoKeyword.value = ''
    expandedTodoExtraIds.value = new Set()
    milestonePager.resetPage()
    msTodoPager.reset()
  }
)

// Previous meeting carryover review (上期遗留回顾) with pagination
const hasPreviousMeeting = computed(() => Boolean(props.meeting.review?.meeting_id))
const allReviewItems = computed<MeetingReviewItem[]>(() => props.meeting.review?.items || [])
const allReviewConclusionTasks = computed<MeetingConclusionTask[]>(
  () => props.meeting.review?.conclusion_tasks || []
)
const reviewMode = ref<'conclusions' | 'todos'>(
  allReviewConclusionTasks.value.length > 0 ? 'conclusions' : 'todos'
)
const reviewScope = ref<'project' | 'all'>('project')
const reviewFilter = ref<'all' | 'open' | 'overdue' | 'done'>('all')
const reviewExpanded = ref(true)

watch(
  () => allReviewConclusionTasks.value.length,
  (len) => {
    if (len > 0 && allReviewItems.value.length === 0) {
      reviewMode.value = 'conclusions'
    } else if (len === 0) {
      reviewMode.value = 'todos'
    }
  }
)

const currentProjectReviewItems = computed(() => {
  const pid = currentProject.value?.id
  if (!pid) return []
  return allReviewItems.value.filter((it) => it.project_id === pid)
})

const currentProjectConclusionTasks = computed(() => {
  const pid = currentProject.value?.id
  if (!pid) return []
  return allReviewConclusionTasks.value.filter((it) => it.project_id === pid)
})

const scopedReviewItems = computed(() =>
  reviewScope.value === 'project' ? currentProjectReviewItems.value : allReviewItems.value
)

const scopedConclusionTasks = computed(() =>
  reviewScope.value === 'project'
    ? currentProjectConclusionTasks.value
    : allReviewConclusionTasks.value
)

function isConclusionTaskDone(task: MeetingConclusionTask): boolean {
  return task.status === 'done' || Boolean(task.done)
}

function isConclusionTaskOverdue(task: MeetingConclusionTask): boolean {
  return !isConclusionTaskDone(task) && task.status !== 'deleted' && Boolean(task.overdue)
}

const filteredReviewItems = computed(() => {
  const items = scopedReviewItems.value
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
  const list = scopedConclusionTasks.value
  if (reviewFilter.value === 'done') return list.filter(isConclusionTaskDone)
  if (reviewFilter.value === 'open') return list.filter((it) => !isConclusionTaskDone(it))
  if (reviewFilter.value === 'overdue') return list.filter(isConclusionTaskOverdue)
  return list
})

// 事件维护类项目：上期遗留回顾严格限定为「当前选中事件本身的整改待办」，不混入其他项目或其他事件
interface EventSelfReviewTask {
  id: number
  plan: 'short' | 'long'
  title: string
  assignee_name: string
  due_date: string | null
  done: boolean
  overdue: boolean
  block_reason: string
  jira_key: string | null
}

const activeEventSelfReviewTasks = computed<EventSelfReviewTask[]>(() => {
  if (!isCurrentEventProject.value) return []
  const eid = activeMeetingEventId.value
  const today = new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' })
  let raw: Array<{
    id: number
    plan: 'short' | 'long'
    title: string
    assignee_name?: string
    assignee?: string
    due_date?: string | null
    done?: boolean
    block_reason?: string
    jira_key?: string | null
  }> = []
  if (!isEnded.value && activeEmbeddedEventDetail.value && activeEmbeddedEventDetail.value.event.id === eid) {
    raw = activeEmbeddedEventDetail.value.tasks || []
  } else {
    const matched = eid
      ? currentMeetingEvents.value.find((ev) => ev.id === eid)
      : currentMeetingEvents.value[0]
    raw = matched?.tasks || []
  }
  return raw
    .map((t) => {
      const done = Boolean(t.done)
      const due = t.due_date || null
      return {
        id: t.id,
        plan: t.plan === 'long' ? ('long' as const) : ('short' as const),
        title: t.title,
        assignee_name: t.assignee_name || (t.assignee ? store.personName(t.assignee) : '—'),
        due_date: due,
        done,
        overdue: Boolean(!done && due && due < today),
        block_reason: t.block_reason || '',
        jira_key: t.jira_key || null
      }
    })
    .sort((a, b) => {
      const pa = a.plan === 'short' ? 0 : 1
      const pb = b.plan === 'short' ? 0 : 1
      if (pa !== pb) return pa - pb
      return a.id - b.id
    })
})

const activeEventSelfReviewStats = computed(() => {
  const list = activeEventSelfReviewTasks.value
  const total = list.length
  const done = list.filter((t) => t.done).length
  const open = total - done
  const overdue = list.filter((t) => t.overdue).length
  return { total, done, open, overdue }
})

const filteredActiveEventReviewTasks = computed(() => {
  const list = activeEventSelfReviewTasks.value
  if (reviewFilter.value === 'done') return list.filter((t) => t.done)
  if (reviewFilter.value === 'open') return list.filter((t) => !t.done)
  if (reviewFilter.value === 'overdue') return list.filter((t) => t.overdue)
  return list
})

const activeEventReviewPager = useClientPagination(filteredActiveEventReviewTasks, 8)

const reviewPager = useClientPagination(filteredReviewItems, 8)
const conclusionReviewPager = useClientPagination(filteredConclusionTasks, 8)

watch([reviewMode, reviewScope, reviewFilter, () => currentProject.value?.id, activeMeetingEventId], () => {
  reviewPager.resetPage()
  conclusionReviewPager.resetPage()
  activeEventReviewPager.resetPage()
})

watch(
  () => currentProject.value?.id,
  () => {
    const hasCurrentProjItems =
      currentProjectConclusionTasks.value.length > 0 || currentProjectReviewItems.value.length > 0
    reviewScope.value = hasCurrentProjItems ? 'project' : 'all'
    if (allReviewConclusionTasks.value.length > 0) {
      reviewMode.value = 'conclusions'
    } else {
      reviewMode.value = 'todos'
    }
  },
  { immediate: true }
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

function toggleMsCollapse(msId: number) {
  collapsedMs[msId] = !collapsedMs[msId]
}

async function afterTodoOrMsMutation() {
  const proj = currentProject.value
  if (proj && !isEnded.value) {
    await loadExtraMilestones(proj.id)
  }
  emit('refresh-meeting')
  if (proj) {
    store.emitLiveSync('todo', {
      meetingId: props.meeting.id,
      projectId: proj.id
    })
  }
}

const selectableJiraTodos = computed(() => visibleProjectTodos.value.filter(canSelectJira))
const selectedJiraTodos = computed(() => {
  const set = new Set(selectedTodoIds.value)
  return selectableJiraTodos.value.filter((t) => set.has(t.id))
})
const selectedJiraButtonLabel = computed(() =>
  formatJiraActionLabel(selectedJiraTodos.value.length)
)
const allTodosSelected = computed(
  () =>
    selectableJiraTodos.value.length > 0 &&
    selectableJiraTodos.value.every((t) => selectedTodoIds.value.includes(t.id))
)

watch(selectableJiraTodos, (list) => {
  if (!selectedTodoIds.value.length) return
  const validIds = new Set(list.map((t) => t.id))
  const next = selectedTodoIds.value.filter((id) => validIds.has(id))
  if (next.length !== selectedTodoIds.value.length) {
    selectedTodoIds.value = next
  }
})

watch(isEnded, (ended) => {
  if (ended) {
    if (reportDirty.value && !preservedDraft.value) {
      savePreservedDraft(
        reportBaseProjectName.value || currentProject.value?.name || '原项目',
        '会议已被外部结束并冻结快照，以下为您的未保存草稿，可复制保存'
      )
    }
    ++msReqSeq
    ++allProjectEventsReqSeq
    loadingAllProjectEvents.value = false
    inlineAnalyticsOpen.value = false
    showAllProjectEvents.value = false
    eventWorkspaceMode.value = 'summary'
    summaryOpen.value = false
    allProjectEvents.value = []
    activeEmbeddedEventDetail.value = null
    liveProjectDetail.value = null
    extraMilestones.value = []
    selectedTodoIds.value = []
    closeAllWriteModals()
    clearDraftState()
  }
})

function toggleSelectAllTodos(checked: boolean) {
  if (checked && !isEnded.value) {
    selectedTodoIds.value = selectableJiraTodos.value.map((t) => t.id)
  } else {
    selectedTodoIds.value = []
  }
}

function toggleSelectTodo(todo: Todo) {
  if (!canSelectJira(todo)) return
  const idx = selectedTodoIds.value.indexOf(todo.id)
  if (idx >= 0) selectedTodoIds.value.splice(idx, 1)
  else selectedTodoIds.value.push(todo.id)
}

const jiraModalOpen = ref(false)
const singleJiraTodo = ref<Todo | null>(null)
const retryingTodoId = ref<number | null>(null)

function openSingleJira(todo: Todo) {
  if (!canInlineCreateJira(todo) || retryingTodoId.value === todo.id || jiraModalOpen.value) {
    return
  }
  singleJiraTodo.value = todo
  jiraModalOpen.value = true
}

function openSelectedJira() {
  if (isEnded.value || jiraModalOpen.value) return
  if (selectedJiraTodos.value.length === 0) {
    store.toast('所选待办均已关联 Jira 或无建单权限', 'info')
    return
  }
  singleJiraTodo.value = null
  jiraModalOpen.value = true
}

function closeJiraModal() {
  jiraModalOpen.value = false
}

async function handleRetrySingleJira(todo: Todo) {
  if (!canRetryJira(todo) || retryingTodoId.value === todo.id) return
  const targetMeetingId = props.meeting.id
  retryingTodoId.value = todo.id
  try {
    const res = await api.retryJira([todo.id])
    const item = res?.[0]
    if (item && item.state === 'failed' && item.error) {
      store.toast(item.error, 'error')
    } else {
      store.toast('已提交 Jira 重试请求', 'info')
    }
    if (isUnmounted || props.meeting.id !== targetMeetingId) return
    await afterTodoOrMsMutation()
    scheduleRefresh(() => {
      emit('refresh-meeting')
    }, 1500)
  } catch (err) {
    store.notifyError(err, 'Jira 重试失败')
  } finally {
    retryingTodoId.value = null
  }
}

// Milestone Add/Edit/Delete Modal
const msModalOpen = ref(false)
const editingMs = ref<Milestone | null>(null)
const msTargetProjectId = ref<number | null>(null)
const savingMs = ref(false)
const msForm = reactive({
  title: '',
  assignee: '',
  start_date: '',
  end_date: '',
  order: 0,
  description: '',
  error: ''
})

function openAddMilestone() {
  if (!canCreateMs.value || !currentProject.value) return
  editingMs.value = null
  msTargetProjectId.value = currentProject.value.id
  msForm.title = ''
  msForm.assignee = ''
  msForm.start_date = ''
  msForm.end_date = ''
  msForm.order = allMilestoneGroups.value.length + 1
  msForm.description = ''
  msForm.error = ''
  msModalOpen.value = true
}

function openEditMilestone(ms: Milestone) {
  if (!canManageMs.value) return
  editingMs.value = ms
  msTargetProjectId.value = ms.project_id
  msForm.title = ms.title
  msForm.assignee = ms.assignee || ''
  msForm.start_date = ms.start_date || ''
  msForm.end_date = ms.end_date || ''
  msForm.order = ms.order ?? 0
  msForm.description = ms.description || ''
  msForm.error = ''
  msModalOpen.value = true
}

async function submitMilestone() {
  if (savingMs.value || isEnded.value) return
  const targetPid = editingMs.value ? editingMs.value.project_id : msTargetProjectId.value
  const proj = targetPid ? projects.value.find((p) => p.id === targetPid) || null : null
  if (!proj || proj.id !== currentProject.value?.id) {
    msModalOpen.value = false
    editingMs.value = null
    msTargetProjectId.value = null
    store.toast('当前汇报项目已变更，请重新打开里程碑表单', 'info')
    return
  }
  if (editingMs.value ? !canManageMs.value : !canCreateMs.value) {
    msModalOpen.value = false
    editingMs.value = null
    msTargetProjectId.value = null
    store.toast('当前会议状态或权限已变更，无法保存里程碑', 'error')
    return
  }
  const title = msForm.title.trim()
  if (!title) {
    msForm.error = '请填写里程碑标题（不超过 30 字）'
    return
  }
  if (msForm.start_date && msForm.end_date && msForm.start_date > msForm.end_date) {
    msForm.error = '开始日期不能晚于结束日期'
    return
  }
  msForm.error = ''
  savingMs.value = true
  try {
    if (editingMs.value) {
      await api.updateMilestone(editingMs.value.id, {
        version: editingMs.value.version,
        meeting_id: props.meeting.id,
        title,
        assignee: msForm.assignee || null,
        start_date: msForm.start_date || null,
        end_date: msForm.end_date || null,
        order: Math.max(0, Number(msForm.order) || 0),
        description: msForm.description.trim()
      })
      store.toast('里程碑已更新', 'success')
    } else {
      await api.createMilestone({
        project_id: proj.id,
        meeting_id: props.meeting.id,
        title,
        assignee: msForm.assignee || null,
        start_date: msForm.start_date || null,
        end_date: msForm.end_date || null,
        order: Math.max(0, Number(msForm.order) || 0),
        description: msForm.description.trim()
      })
      store.toast('已新增里程碑并同步至项目', 'success')
    }
    msModalOpen.value = false
    editingMs.value = null
    msTargetProjectId.value = null
    await afterTodoOrMsMutation()
  } catch (err) {
    store.notifyError(err, '保存里程碑失败')
  } finally {
    savingMs.value = false
  }
}

const deletingMs = ref<Milestone | null>(null)
const deletingMsBusy = ref(false)

function promptDeleteMilestone(group: MilestoneGroup) {
  if (!canManageMs.value) return
  const fullGroup = allMilestoneGroups.value.find((g) => g.milestone.id === group.milestone.id)
  if ((fullGroup ? fullGroup.todos.length : group.todos.length) > 0) {
    store.toast('该里程碑下仍有待办，请先转移或删除待办后再删除里程碑', 'error')
    return
  }
  deletingMs.value = group.milestone
}

async function confirmDeleteMilestone() {
  if (!deletingMs.value || deletingMsBusy.value) return
  if (isEnded.value || !canManageMs.value) {
    deletingMs.value = null
    store.toast('当前会议状态或权限已变更，无法删除里程碑', 'error')
    return
  }
  deletingMsBusy.value = true
  try {
    await api.deleteMilestone(deletingMs.value.id, deletingMs.value.version, props.meeting.id)
    store.toast('里程碑已删除', 'success')
    deletingMs.value = null
    await afterTodoOrMsMutation()
  } catch (err) {
    store.notifyError(err, '删除里程碑失败')
  } finally {
    deletingMsBusy.value = false
  }
}

// Todo Add/Edit Drawer
const todoDrawerOpen = ref(false)
const editingTodo = ref<Todo | null>(null)
const todoTargetProjectId = ref<number | null>(null)
const savingTodo = ref(false)
const savingTodoAndJira = ref(false)

const todoForm = reactive({
  title: '',
  milestone_id: 0,
  assignee: '',
  priority: 'medium' as TodoPriority,
  status: 'open' as TodoStatus,
  start_date: '',
  end_date: '',
  description: '',
  block_reason: '',
  error: ''
})

function openAddTodo(presetMsId?: number) {
  const proj = currentProject.value
  if (!proj || !canCreateTodo.value) return
  if (allMilestoneGroups.value.length === 0) {
    if (canCreateMs.value) {
      store.toast('该项目暂无里程碑，请先新建一个里程碑', 'info')
      openAddMilestone()
    } else {
      store.toast('该项目暂无里程碑，请联系项目汇报人或系统管理员/参与 SRE 先创建里程碑', 'error')
    }
    return
  }
  editingTodo.value = null
  todoTargetProjectId.value = proj.id
  todoForm.title = ''
  todoForm.milestone_id = presetMsId || allMilestoneGroups.value[0]?.milestone.id || 0
  const followers = selectableProjectFollowers.value
  if (!canAssignOthersOnCreate.value) {
    todoForm.assignee = currentUserId.value
  } else {
    todoForm.assignee = followers.includes(currentUserId.value)
      ? currentUserId.value
      : followers[0] || ''
  }
  todoForm.priority = 'medium'
  todoForm.status = 'open'
  todoForm.start_date = ''
  todoForm.end_date = ''
  todoForm.description = ''
  todoForm.block_reason = ''
  todoForm.error = ''
  todoDrawerOpen.value = true
}

function openEditTodo(todo: Todo) {
  if (!canEditTodo(todo)) return
  editingTodo.value = todo
  todoTargetProjectId.value = todo.project_id
  todoForm.title = todo.title
  todoForm.milestone_id = todo.milestone_id
  todoForm.assignee = todo.assignee
  todoForm.priority = todo.priority
  todoForm.status = todo.status
  todoForm.start_date = todo.start_date || ''
  todoForm.end_date = todo.end_date || ''
  todoForm.description = todo.description || ''
  todoForm.block_reason = todo.block_reason || ''
  todoForm.error = ''
  todoDrawerOpen.value = true
}

const effectiveDrawerAssignee = computed(() =>
  !editingTodo.value && !canAssignOthersOnCreate.value ? currentUserId.value : todoForm.assignee
)

const canSaveAndOpenJiraInDrawer = computed(() => {
  if (isEnded.value || !currentProject.value) return false
  const assignee = effectiveDrawerAssignee.value
  if (!assignee) return false
  return store.canCreateTodoJira({ ...editingTodo.value, assignee }, currentProject.value, props.meeting)
})

const canChangeTodoDoneInDrawer = computed(() => {
  if (!editingTodo.value) return false
  return (
    store.canCompleteTodoInProject(editingTodo.value, currentProject.value, props.meeting) &&
    todoForm.assignee === editingTodo.value.assignee
  )
})

async function submitTodoForm(andOpenJira = false) {
  if (savingTodo.value || isEnded.value) return
  const targetPid = editingTodo.value ? editingTodo.value.project_id : todoTargetProjectId.value
  const proj = targetPid ? projects.value.find((p) => p.id === targetPid) || null : null
  if (!proj || proj.id !== currentProject.value?.id) {
    todoDrawerOpen.value = false
    editingTodo.value = null
    todoTargetProjectId.value = null
    store.toast('当前汇报项目已变更，请重新打开待办表单', 'info')
    return
  }
  if (editingTodo.value ? !canEditTodo(editingTodo.value) : !canCreateTodo.value) {
    todoDrawerOpen.value = false
    editingTodo.value = null
    todoTargetProjectId.value = null
    store.toast('当前会议状态或权限已变更，无法保存待办', 'error')
    return
  }
  const title = todoForm.title.trim()
  if (!title) {
    todoForm.error = '请填写待办标题（不超过 60 字）'
    return
  }
  if (!todoForm.milestone_id) {
    todoForm.error = '请选择所属里程碑'
    return
  }
  const effectiveAssignee = effectiveDrawerAssignee.value
  if (!effectiveAssignee || !(proj.followers || []).includes(effectiveAssignee)) {
    todoForm.error = '跟进人必须从本项目跟进人中选择'
    return
  }
  if (todoForm.start_date && todoForm.end_date && todoForm.start_date > todoForm.end_date) {
    todoForm.error = '开始日期不能晚于截止日期'
    return
  }
  todoForm.error = ''
  savingTodo.value = true
  savingTodoAndJira.value = andOpenJira

  try {
    let saved: Todo | null = null
    if (editingTodo.value) {
      let nextStatus = todoForm.status
      // Respect backend rule: done->doing is forbidden (must revert to open), and only authorized completer (without reassigning) can change to/from done
      if (editingTodo.value.status === 'done' && nextStatus === 'doing') {
        nextStatus = 'open'
      }
      if (
        !canChangeTodoDoneInDrawer.value &&
        (editingTodo.value.status === 'done' || nextStatus === 'done')
      ) {
        nextStatus = editingTodo.value.status
      }

      if (!(await confirmLinkedCompletion(editingTodo.value, nextStatus, currentProject.value))) return
      saved = await api.updateTodo(editingTodo.value.id, {
        version: editingTodo.value.version,
        milestone_id: Number(todoForm.milestone_id),
        title,
        assignee: effectiveAssignee,
        priority: todoForm.priority,
        status: nextStatus,
        start_date: todoForm.start_date || null,
        end_date: todoForm.end_date || null,
        description: todoForm.description.trim(),
        block_reason: todoForm.block_reason.trim(),
        meeting_id: props.meeting.id
      })
      store.toast('待办已更新并同步至项目', 'success')
    } else {
      const createStatus: TodoStatus = todoForm.status === 'doing' ? 'doing' : 'open'
      saved = await api.createTodo({
        milestone_id: Number(todoForm.milestone_id),
        title,
        assignee: effectiveAssignee,
        priority: todoForm.priority,
        status: createStatus,
        start_date: todoForm.start_date || null,
        end_date: todoForm.end_date || null,
        description: todoForm.description.trim(),
        block_reason: todoForm.block_reason.trim(),
        meeting_id: props.meeting.id
      })
      store.toast('已新增待办，项目详情页立即可见', 'success')
    }

    todoDrawerOpen.value = false
    editingTodo.value = null
    todoTargetProjectId.value = null
    await afterTodoOrMsMutation()
    if (andOpenJira && saved && canInlineCreateJira(saved)) {
      openSingleJira(saved)
    }
  } catch (err) {
    store.notifyError(err, '保存待办失败')
  } finally {
    savingTodo.value = false
    savingTodoAndJira.value = false
  }
}

// Inline complete / unblock / block / delete
const busyTodoId = ref<number | null>(null)

async function toggleCompleteTodo(todo: Todo) {
  if (!canCompleteTodo(todo) || busyTodoId.value === todo.id) return
  const nextStatus: TodoStatus = todo.status === 'done' ? 'open' : 'done'
  if (!(await confirmLinkedCompletion(todo, nextStatus, currentProject.value))) return
  busyTodoId.value = todo.id
  try {
    await api.updateTodo(todo.id, {
      version: todo.version,
      status: nextStatus,
      meeting_id: props.meeting.id
    })
    store.toast(nextStatus === 'done' ? '已完成待办并同步至项目' : '已取消完成', 'success')
    await afterTodoOrMsMutation()
  } catch (err) {
    store.notifyError(err, '切换完成状态失败')
  } finally {
    busyTodoId.value = null
  }
}

const blockingTodo = ref<Todo | null>(null)
const blockReasonInput = ref('')
const blockError = ref('')
const savingBlock = ref(false)

async function handleBlockClick(todo: Todo) {
  if (!canEditTodo(todo)) return
  if (todo.block_reason) {
    // Unblock directly
    busyTodoId.value = todo.id
    try {
      await api.updateTodo(todo.id, {
        version: todo.version,
        block_reason: '',
        meeting_id: props.meeting.id
      })
      store.toast('已解除阻塞', 'success')
      await afterTodoOrMsMutation()
    } catch (err) {
      store.notifyError(err, '解除阻塞失败')
    } finally {
      busyTodoId.value = null
    }
  } else {
    blockingTodo.value = todo
    blockReasonInput.value = ''
    blockError.value = ''
  }
}

async function confirmBlockTodo() {
  if (!blockingTodo.value || savingBlock.value) return
  if (isEnded.value || !canEditTodo(blockingTodo.value)) {
    blockingTodo.value = null
    store.toast('当前会议状态或权限已变更，无法标记阻塞', 'error')
    return
  }
  const reason = blockReasonInput.value.trim()
  if (!reason) {
    blockError.value = '请填写阻塞原因'
    return
  }
  blockError.value = ''
  savingBlock.value = true
  try {
    await api.updateTodo(blockingTodo.value.id, {
      version: blockingTodo.value.version,
      block_reason: reason,
      meeting_id: props.meeting.id
    })
    store.toast('已标记阻塞并同步至项目', 'success')
    blockingTodo.value = null
    await afterTodoOrMsMutation()
  } catch (err) {
    store.notifyError(err, '标记阻塞失败')
  } finally {
    savingBlock.value = false
  }
}

const deletingTodo = ref<Todo | null>(null)
const deletingTodoBusy = ref(false)

async function confirmDeleteTodo() {
  if (!deletingTodo.value || deletingTodoBusy.value) return
  if (isEnded.value || !canDeleteTodo(deletingTodo.value)) {
    deletingTodo.value = null
    store.toast('当前会议状态或权限已变更，无法删除待办', 'error')
    return
  }
  const targetMeetingId = props.meeting.id
  deletingTodoBusy.value = true
  try {
    const res = await api.deleteTodo(
      deletingTodo.value.id,
      deletingTodo.value.version,
      targetMeetingId
    )
    selectedTodoIds.value = selectedTodoIds.value.filter((id) => id !== deletingTodo.value?.id)
    if (res && typeof res === 'object') {
      store.toast('已提交删除请求，正在排队同步删除 Jira 任务', 'info')
      if (!isUnmounted && props.meeting.id === targetMeetingId) {
        scheduleRefresh(() => emit('refresh-meeting'), 1500)
        scheduleRefresh(() => emit('refresh-meeting'), 3200)
      }
    } else {
      store.toast('待办已删除', 'success')
    }
    deletingTodo.value = null
    if (!isUnmounted && props.meeting.id === targetMeetingId) {
      await afterTodoOrMsMutation()
    }
  } catch (err) {
    store.notifyError(err, '删除待办失败')
  } finally {
    deletingTodoBusy.value = false
  }
}
defineExpose({
  hasUnsavedDraft: () =>
    (reportDirty.value && canEditReport.value) ||
    Boolean(!isEnded.value && embeddedPanelRef.value?.hasUnsavedDraft?.()),
  clearDraftState,
  preserveDraftBeforeMeetingUpdate
})
</script>

<template>
  <div>
    <!-- 项目移出议程 / 外部结会草稿备份横幅（供人工复制保存） -->
    <div v-if="preservedDraft" class="preserved-draft-banner mb-4" role="alert">
      <div class="flex items-center justify-between gap-2 mb-2" style="flex-wrap: wrap">
        <div class="t-sm">
          <b>草稿已自动备份（{{ preservedDraft.projectName }}）：</b>
          <span>{{ preservedDraft.reason }}</span>
        </div>
        <button type="button" class="btn btn-sm" @click="dismissPreservedDraft">
          关闭草稿备份
        </button>
      </div>
      <div class="conflict-server-preview">
        <div class="conflict-preview-item">
          <span class="t-xs t-3">未保存 · 本期进展：</span>
          <span class="t-xs t-1" style="white-space: pre-wrap">{{ preservedDraft.progress || '（空）' }}</span>
        </div>
        <div class="conflict-preview-item">
          <span class="t-xs t-3">未保存 · 风险与需协调：</span>
          <span class="t-xs t-1" style="white-space: pre-wrap">{{ preservedDraft.risk || '（空）' }}</span>
        </div>
        <div class="conflict-preview-item">
          <span class="t-xs t-3">未保存 · 后续计划：</span>
          <span class="t-xs t-1" style="white-space: pre-wrap">{{ preservedDraft.plans || '（空）' }}</span>
        </div>
        <div class="conflict-preview-item">
          <span class="t-xs t-3">未保存 · 本项目会议结论：</span>
          <span class="t-xs t-1" style="white-space: pre-wrap">{{ preservedDraft.conclusion || '（空）' }}</span>
        </div>
      </div>
    </div>

    <div v-if="!currentProject" class="panel empty">
      <div class="ico">◈</div>
      <p>本场会议议程暂无项目，请先在「内容预览」视角加入项目</p>
    </div>

    <template v-else>
      <div class="reporter-layout" :class="{ 'is-sidebar-hidden': agendaSidebarCollapsed }">
        <!-- 左侧可隐藏议程项目栏（事件项目下方支持下拉展开事件 1, 2, 3） -->
        <aside v-if="!agendaSidebarCollapsed" class="reporter-sidebar panel">
          <div class="sidebar-hd">
            <div class="flex items-center gap-1">
              <h3 class="t-h3">议程项目（{{ projects.length }}）</h3>
              <span class="mr-bubble-host" tabindex="0" aria-label="草稿说明">
                <span class="mr-hint-icon" aria-hidden="true">ⓘ</span>
                <span class="mr-hover-bubble" role="tooltip">翻页或切换事件时自动保留未保存草稿</span>
              </span>
            </div>
            <button
              type="button"
              class="btn btn-sm btn-ghost sidebar-hide-btn"
              title="收起议程项目栏，扩大汇报视野"
              @click="agendaSidebarCollapsed = true"
            >
              ‹ 收起
            </button>
          </div>

          <input
            v-model="projectSearch"
            type="search"
            class="input sidebar-search"
            placeholder="搜索项目 / 汇报人…"
          />

          <div v-if="filteredAgendaProjects.length === 0" class="t-xs t-3" style="padding: 12px 4px">
            未找到匹配的议程项目
          </div>

          <div v-else class="sidebar-list">
            <div
              v-for="entry in projectPager.items.value"
              :key="entry.project.id"
              class="sidebar-item-group"
            >
              <button
                type="button"
                class="sidebar-item"
                :class="{ active: entry.project.id === currentProject.id }"
                @click="selectSidebarProject(entry.project.id)"
              >
                <div class="sidebar-item-top">
                  <span class="t-num t-xs t-3">{{ entry.agendaIndex + 1 }}.</span>
                  <span class="sidebar-item-name ellipsis" :title="entry.project.name">
                    {{ entry.project.name }}
                  </span>
                  <span
                    v-if="entry.project.group_kind === 'events'"
                    class="sidebar-ev-caret"
                    :class="{ open: expandedEventProjects.has(entry.project.id) }"
                    :title="expandedEventProjects.has(entry.project.id) ? '收起子事件列表' : '展开子事件列表'"
                    @click.stop="toggleEventProjectDropdown(entry.project.id)"
                  >
                    {{ eventsForAgendaProject(entry.project).length }}起 {{ expandedEventProjects.has(entry.project.id) ? '▾' : '▸' }}
                  </span>
                </div>
                <div class="sidebar-item-meta">
                  <span class="t-xs t-3 ellipsis">{{ store.personName(entry.project.reporter) }}</span>
                  <div class="flex items-center gap-1">
                    <span
                      v-if="(entry.project.stats?.overdue ?? 0) > 0"
                      class="tag tag-error sidebar-mini-tag"
                    >
                      逾{{ entry.project.stats.overdue }}
                    </span>
                    <span
                      class="tag sidebar-mini-tag"
                      :class="entry.project.report?.submitted ? 'tag-success' : 'tag-default'"
                    >
                      {{ entry.project.report?.submitted ? '已就绪' : '未提交' }}
                    </span>
                  </div>
                </div>
              </button>

              <!-- 事件大项目下的可下拉子事件列表（事件 1, 2, 3…） -->
              <div
                v-if="entry.project.group_kind === 'events' && expandedEventProjects.has(entry.project.id)"
                class="sidebar-event-dropdown"
              >
                <div
                  v-if="entry.project.id === currentProject.id && !isEnded"
                  class="sidebar-ev-dd-hd"
                >
                  <span class="t-xs t-3">
                    {{ showAllProjectEvents ? '项目全部事件' : '本场事件' }} ({{ eventsForAgendaProject(entry.project).length }})
                  </span>
                  <button
                    type="button"
                    class="sidebar-ev-scope-btn"
                    :disabled="loadingAllProjectEvents"
                    @click="toggleShowAllProjectEvents"
                  >
                    {{ loadingAllProjectEvents ? '加载中…' : showAllProjectEvents ? '仅本场' : '全部事件' }}
                  </button>
                </div>

                <div v-if="eventsForAgendaProject(entry.project).length === 0" class="t-xs t-3 sidebar-ev-empty">
                  暂无事件
                </div>
                <div v-else class="sidebar-ev-list" role="group" aria-label="子事件切换列表">
                  <button
                    v-for="(ev, evIdx) in eventsForAgendaProject(entry.project)"
                    :key="ev.id"
                    type="button"
                    class="sidebar-ev-row"
                    :class="{ active: entry.project.id === currentProject.id && activeMeetingEventId === ev.id }"
                    :title="ev.title"
                    @click="selectSidebarEvent(entry.project.id, ev.id)"
                  >
                    <span class="t-num sidebar-ev-idx">{{ evIdx + 1 }}.</span>
                    <span
                      v-if="ev.level"
                      class="sidebar-ev-lv"
                      :class="{ severe: ['P1', 'P2'].includes(ev.level) }"
                    >
                      {{ ev.level }}
                    </span>
                    <span class="sidebar-ev-title ellipsis">
                      <span class="sidebar-ev-no t-num">{{ ev.jira_key || `INC-${ev.id}` }}</span>
                      {{ ev.title }}
                    </span>
                    <span
                      v-if="ev.event_status === 'archived' || ev.archived_at"
                      class="sidebar-ev-arch"
                    >
                      归档
                    </span>
                    <span v-if="ev.overdue > 0" class="sidebar-ev-late t-num">逾{{ ev.overdue }}</span>
                    <span class="sidebar-ev-cnt t-num">{{ ev.done }}/{{ ev.total }}</span>
                  </button>
                </div>
              </div>
            </div>
          </div>

          <CompactPagination
            v-model:page="projectPager.page.value"
            :page-size="projectPager.pageSize.value"
            :total="projectPager.total.value"
            unit="项"
            compact
          />
        </aside>

        <div class="reporter-main">
          <!-- 顶部汇报项目切换条 -->
          <div class="reporter-nav">
            <div class="reporter-nav-row">
              <button
                v-if="agendaSidebarCollapsed"
                type="button"
                class="btn btn-sm"
                title="展开左侧议程项目列表"
                @click="agendaSidebarCollapsed = false"
              >
                ☰ 议程 ({{ projects.length }})
              </button>

              <button
                type="button"
                class="btn btn-sm"
                :disabled="currentIndex <= 0"
                @click="goPrev"
              >
                ‹ 上一项
              </button>

              <div class="flex items-center gap-2" style="flex-wrap: wrap; min-width: 0">
                <span class="t-sm t-3 t-num">第 {{ currentIndex + 1 }}/{{ projects.length }} 项 ·</span>
                <select
                  class="select reporter-proj-select"
                  :value="currentProject.id"
                  aria-label="切换汇报项目"
                  @change="onSelectDropdown($event)"
                >
                  <option v-for="(p, idx) in projects" :key="p.id" :value="p.id">
                    {{ idx + 1 }}. {{ p.name }}（{{ store.personName(p.reporter) }}）
                  </option>
                </select>
                <button
                  type="button"
                  class="btn btn-sm"
                  :disabled="currentIndex >= projects.length - 1"
                  @click="goNext"
                >
                  下一项 ›
                </button>
                <span
                  v-if="isLiveHostTempMode"
                  class="mr-bubble-host"
                  tabindex="0"
                  aria-label="主持人协作说明"
                >
                  <span class="mr-hint-icon" aria-hidden="true">ⓘ</span>
                  <span class="mr-hover-bubble" role="tooltip">
                    <template v-if="currentProject.group_kind === 'events'">会中可编辑本项目汇报，进入事件详情后可为已有整改待办代建 Jira。</template>
                    <template v-else>会中可编辑汇报、新增里程碑、新建或转交待办，也可为项目成员代建 Jira。</template>
                  </span>
                </span>
              </div>

              <div
                v-if="projectNavMoreItems.length > 0"
                class="flex items-center gap-2"
                style="margin-left: auto"
              >
                <ActionDropdown
                  label="项目工具"
                  :items="projectNavMoreItems"
                  align="right"
                  stealth
                  title="展开或收起项目待办分析"
                  @select="onProjectNavMoreSelect"
                />
              </div>
            </div>
          </div>

      <!-- 项目概览信息条 -->
      <div class="pinfo-bar" :class="{ 'event-pinfo': isCurrentEventProject }">
        <div class="pinfo-item">
          <span class="lbl">汇报人</span>
          <b>{{ store.personName(currentProject.reporter) }}</b>
        </div>
        <div class="pinfo-item">
          <span class="lbl">项目跟进人</span>
          <b>
            {{
              (currentProject.followers || []).length
                ? currentProject.followers.map((u) => store.personName(u)).join('、')
                : '—'
            }}
          </b>
        </div>
        <div class="pinfo-item">
          <span class="lbl">计划周期</span>
          <b class="t-num t-sm">
            {{
              currentProject.start_date || currentProject.end_date
                ? `${shortDate(currentProject.start_date)} ~ ${shortDate(currentProject.end_date)}`
                : '未设置'
            }}
          </b>
        </div>
        <div v-if="isCurrentEventProject" class="pinfo-item">
          <span class="lbl">本场整改</span>
          <b class="t-num">已完成 {{ meetingProgress.done }}/{{ meetingProgress.total }}</b>
        </div>
        <template v-else>
        <div class="pinfo-item">
          <span class="lbl">完成率（{{ displayProjectStats.done }}/{{ displayProjectStats.total }}）</span>
          <div class="mt-1">
            <ProgressBar :rate="displayProjectStats.rate" />
          </div>
        </div>
        <div class="pinfo-item">
          <span class="lbl">逾期</span>
          <b :style="{ color: displayProjectStats.overdue > 0 ? 'var(--error)' : 'var(--text-1)' }">
            {{ displayProjectStats.overdue }} 条
          </b>
        </div>
        <div class="pinfo-item">
          <span class="lbl">阻塞</span>
          <b
            :style="{
              color: displayProjectStats.blocked > 0 ? 'var(--warning-text)' : 'var(--text-1)'
            }"
          >
            {{ displayProjectStats.blocked }} 条
          </b>
        </div>
        </template>
      </div>

      <!-- 会中原地展开项目待办管理分析（无需跳转到项目页） -->
      <div v-if="inlineAnalyticsOpen && !isEnded" class="panel mb-4">
        <ProjectSingleAnalyticsPanel :project="currentProject" compact />
      </div>

      <!-- 事件导航已移至左侧议程事件大项目下方下拉展示；右侧仅保留紧凑单行工具栏 -->
      <section v-if="currentProject.group_kind === 'events'" class="panel mb-4 meeting-event-workspace">
        <template v-if="!isEnded && eventWorkspaceMode === 'workspace'">
          <div v-if="!switchableEvents.length && !activeMeetingEventId" class="empty">
            {{ showAllProjectEvents ? '该项目暂无可选事件。' : '本场暂无事件，可查看项目全部事件。' }}
            <button
              v-if="!showAllProjectEvents"
              type="button"
              class="btn btn-sm mt-2"
              :disabled="loadingAllProjectEvents"
              @click="toggleShowAllProjectEvents"
            >
              {{ loadingAllProjectEvents ? '加载中…' : '查看项目全部事件' }}
            </button>
          </div>
          <div v-else-if="activeMeetingEventId">
            <p v-if="!activeMeetingEventSummary" role="status" class="t-warning">
              当前事件已不在列表中，请先保留未保存的内容。
            </p>
            <div class="mew-controls">
              <div class="flex items-center gap-2 flex-wrap" style="min-width: 0">
                <div class="mew-tabs" role="group" aria-label="当前事件内容">
                  <button type="button" :aria-pressed="embeddedWorkspaceTab === 'report'"
                          @click="embeddedWorkspaceTab = 'report'">事件报告</button>
                  <button type="button" :aria-pressed="embeddedWorkspaceTab === 'tasks'"
                          @click="embeddedWorkspaceTab = 'tasks'">整改待办
                    <span class="t-num">{{ activeEmbeddedEventDetail
                      ? activeEmbeddedEventDetail.tasks.filter(t => t.done).length + '/' + activeEmbeddedEventDetail.tasks.length
                      : (activeMeetingEventSummary?.done ?? 0) + '/' + (activeMeetingEventSummary?.total ?? 0) }}</span>
                  </button>
                </div>
                <select
                  v-if="agendaSidebarCollapsed && switchableEvents.length > 1"
                  class="select select-compact mew-collapsed-ev-select"
                  :value="activeMeetingEventId"
                  aria-label="切换当前事件"
                  @change="selectMeetingEvent(Number(($event.target as HTMLSelectElement).value))"
                >
                  <option v-for="(ev, idx) in switchableEvents" :key="ev.id" :value="ev.id">
                    {{ idx + 1 }}. {{ ev.jira_key || `INC-${ev.id}` }} {{ ev.title }}
                  </option>
                </select>
                <span
                  class="tag"
                  :class="isEmbeddedEventArchived ? 'tag-default mew-archived-tag' : 'tag-success'"
                >
                  {{ isEmbeddedEventArchived ? '已归档' : '进行中' }}
                </span>
                <span v-if="currentProject.event_selection_invalid && !showAllProjectEvents" class="tag tag-warning">
                  原指定事件已失效
                </span>
              </div>
              <div class="flex items-center gap-2">
                <span v-if="embeddedPanelRef?.hasUnsavedDraft?.()" class="tag tag-warning">有未保存修改</span>
                <div
                  v-if="embeddedWorkspaceTab === 'report'"
                  class="mew-report-mode-switch"
                  role="tablist"
                  aria-label="事件报告编辑与正式预览切换"
                >
                  <button
                    type="button"
                    role="tab"
                    class="mew-report-mode-btn"
                    :class="{ active: embeddedReportMode === 'edit' }"
                    :aria-selected="embeddedReportMode === 'edit'"
                    :disabled="Boolean(activeEmbeddedEventDetail && !activeEmbeddedEventDetail.can_manage)"
                    :title="activeEmbeddedEventDetail && !activeEmbeddedEventDetail.can_manage ? '当前账号对该事件报告只读' : '切换到编辑报告模式'"
                    @click="embeddedReportMode = 'edit'"
                  >
                    <span aria-hidden="true">✎</span> 编辑报告
                  </button>
                  <button
                    type="button"
                    role="tab"
                    class="mew-report-mode-btn"
                    :class="{ active: embeddedReportMode === 'preview' }"
                    :aria-selected="embeddedReportMode === 'preview'"
                    @click="embeddedReportMode = 'preview'"
                  >
                    <span aria-hidden="true">📄</span> 正式预览
                  </button>
                </div>
                <ActionDropdown
                  label="事件与报告工具"
                  :items="eventWorkspaceMoreItems"
                  align="right"
                  stealth
                  title="流程图与质量测评、项目分析、导出、事件归档或切换全部事件"
                  @select="onEventWorkspaceMoreSelect"
                />
              </div>
            </div>
            <ProjectEventRemediationPanel
              ref="embeddedPanelRef"
              :key="currentProject.id + ':' + activeMeetingEventId"
              :project="currentProject"
              :selected-event-id="activeMeetingEventId"
              :live-meeting="meeting.status === 'live' ? meeting : null"
              :refresh-project="refreshEventWorkspace"
              :compact-chrome="!eventControlsExpanded"
              :hide-detail-action-menu="true"
              v-model:workspace-tab="embeddedWorkspaceTab"
              v-model:report-mode="embeddedReportMode"
              embedded
              @detail-loaded="onEmbeddedEventDetailLoaded"
              @select-event="handleEmbeddedSelectEvent"
            />
          </div>
          <AppModal v-if="summaryOpen" :open="summaryOpen" title="本场事件摘要" width="960px" @close="summaryOpen = false">
            <MeetingEventList :events="currentProject.meeting_events">
              <template #event-actions="{ event }">
                <button type="button" class="btn btn-sm btn-primary" @click="openEmbeddedEvent(event.id)">查看报告与整改待办</button>
              </template>
            </MeetingEventList>
          </AppModal>
        </template>
        <MeetingEventList v-else :key="currentProject.id" :events="currentProject.meeting_events" />
      </section>

      <!-- 本期汇报与本项目结论卡片 -->
      <div class="panel mb-4">
        <div class="flex items-center justify-between mb-3" style="flex-wrap: wrap; gap: 8px">
          <div class="flex items-center gap-2" style="flex-wrap: wrap">
            <h3 class="t-h3">
              本期汇报与会议结论（{{ meeting.start_date }} ~ {{ meeting.end_date }}）
            </h3>
            <span v-if="currentProject.report?.submitted" class="tag tag-success">已就绪</span>
            <span v-else class="tag tag-default">未提交</span>
            <span v-if="reportDirty" class="tag tag-warning">有未保存修改</span>
          </div>
          <div class="flex items-center gap-2" style="flex-wrap: wrap">
            <AiSummaryTrigger
              scene="conclusion"
              button-label="提炼结论与行动项"
              modal-title="提炼结论与行动项"
              :meeting-id="meeting.id"
              :project-id="currentProject.id"
              :context-ready="Boolean(meeting?.id && currentProject?.id)"
              :apply-label="canEditReport && !isEnded ? '填入会议结论' : ''"
              note="请分别核对已记录的结论、已关联的执行任务和普通待办。"
              @apply="onApplyConclusionSummary"
            />
            <button
              v-if="canEditReport && !isEnded"
              type="button"
              class="btn btn-sm"
              @click="openSummaryImportModal"
            >
              从项目总结导入
            </button>
            <span v-if="!canEditReport && !isEnded" class="mr-bubble-host" tabindex="0" aria-label="编辑权限说明">
              <span class="mr-hint-icon" aria-hidden="true">ⓘ</span>
              <span class="mr-hover-bubble mr-hover-right" role="tooltip">
                仅系统管理员、参与本项目的 SRE 和汇报人（{{ store.personName(currentProject.reporter) }}）可编辑。会议进行中，主持人也可编辑。
              </span>
            </span>
          </div>
        </div>

        <!-- 版本冲突对比提示条（严格保留本地草稿） -->
        <div
          v-if="conflictMessage || conflictServerReport"
          class="report-conflict-box mb-3"
          role="alert"
        >
          <div class="flex items-center justify-between gap-2 mb-2" style="flex-wrap: wrap">
            <div class="t-sm">
              <b>版本已更新，草稿已保留，请核对最新版：</b>
              <span>{{ conflictMessage }}</span>
              <span v-if="conflictServerReport" class="t-xs t-2" style="margin-left: 6px">
                （最新版 v{{ conflictServerReport.version ?? 0 }}，当前草稿基于 v{{ reportBaseVersion }}）
              </span>
            </div>
            <div class="flex items-center gap-2">
              <button
                type="button"
                class="btn btn-sm"
                :disabled="savingReport || loadingConflict"
                @click="discardDraftAndLoadLatest"
              >
                加载最新版覆盖草稿
              </button>
              <button
                type="button"
                class="btn btn-sm btn-primary"
                :disabled="savingReport || loadingConflict || !conflictServerReport"
                @click="resubmitDraftOnLatest"
              >
                {{
                  savingReport
                    ? '提交中…'
                    : conflictServerReport
                      ? `按 v${conflictServerReport.version ?? 0} 提交草稿`
                      : '基于最新版提交草稿'
                }}
              </button>
            </div>
          </div>

          <div v-if="loadingConflict" class="t-xs t-3">正在读取最新版汇报…</div>
          <div v-else-if="conflictServerReport" class="conflict-server-preview">
            <div class="conflict-preview-item">
              <span class="t-xs t-3">最新版 · 本期进展：</span>
              <span class="t-xs t-1">{{ conflictServerReport.progress || '（空）' }}</span>
            </div>
            <div class="conflict-preview-item">
              <span class="t-xs t-3">最新版 · 风险与需协调：</span>
              <span class="t-xs t-1">{{ conflictServerReport.risk || '（空）' }}</span>
            </div>
            <div class="conflict-preview-item">
              <span class="t-xs t-3">最新版 · 后续计划：</span>
              <span class="t-xs t-1">{{ conflictServerReport.plans || '（空）' }}</span>
            </div>
            <div class="conflict-preview-item">
              <span class="t-xs t-3">最新版 · 本项目会议结论：</span>
              <span class="t-xs t-1">{{ conflictServerReport.conclusion || '（空）' }}</span>
            </div>
          </div>
        </div>

        <div class="report-form-grid">
          <div>
            <div class="report-label-row">
              <label class="form-label" style="margin-bottom: 0">本期进展</label>
              <span
                class="t-xs t-num"
                :class="reportForm.progress.length > REPORT_TEXT_MAX_LEN ? 't-error' : 't-3'"
              >
                {{ reportForm.progress.length }} / {{ REPORT_TEXT_MAX_LEN }}
              </span>
            </div>
            <textarea
              v-model="reportForm.progress"
              class="textarea"
              rows="3"
              :maxlength="REPORT_TEXT_MAX_LEN"
              :readonly="!canEditReport"
              :disabled="isEnded"
              placeholder="本期完成了什么？还有哪些工作在进行？"
              @input="reportDirty = true"
            />
          </div>
          <div>
            <div class="report-label-row">
              <label class="form-label" style="margin-bottom: 0">风险与需协调事项</label>
              <span
                class="t-xs t-num"
                :class="reportForm.risk.length > REPORT_TEXT_MAX_LEN ? 't-error' : 't-3'"
              >
                {{ reportForm.risk.length }} / {{ REPORT_TEXT_MAX_LEN }}
              </span>
            </div>
            <textarea
              v-model="reportForm.risk"
              class="textarea"
              rows="3"
              :maxlength="REPORT_TEXT_MAX_LEN"
              :readonly="!canEditReport"
              :disabled="isEnded"
              placeholder="有哪些风险？需要谁协助？"
              @input="reportDirty = true"
            />
          </div>
          <div style="grid-column: 1 / -1">
            <div class="report-label-row">
              <label class="form-label" style="margin-bottom: 0">后续计划</label>
              <span
                class="t-xs t-num"
                :class="reportForm.plans.length > REPORT_TEXT_MAX_LEN ? 't-error' : 't-3'"
              >
                {{ reportForm.plans.length }} / {{ REPORT_TEXT_MAX_LEN }}
              </span>
            </div>
            <textarea
              v-model="reportForm.plans"
              class="textarea"
              rows="3"
              :maxlength="REPORT_TEXT_MAX_LEN"
              :readonly="!canEditReport"
              :disabled="isEnded"
              placeholder="下一步做什么，何时完成？（选填）"
              @input="reportDirty = true"
            />
          </div>
          <div style="grid-column: 1 / -1">
            <label class="form-label">本项目会议结论</label>
            <textarea
              v-model="reportForm.conclusion"
              class="textarea"
              style="min-height: 64px"
              rows="2"
              :readonly="!canEditReport"
              :disabled="isEnded"
              placeholder="会议结论或下一步要求，会自动写入纪要"
              @input="reportDirty = true"
            />
          </div>
        </div>

        <div v-if="canEditReport" class="flex justify-end gap-2 mt-3">
          <button
            type="button"
            class="btn"
            :disabled="savingReport"
            @click="saveReport(false)"
          >
            {{ savingReport ? '保存中…' : '保存草稿' }}
          </button>
          <button
            type="button"
            class="btn btn-primary"
            :disabled="savingReport"
            @click="saveReport(true)"
          >
            {{ savingReport ? '提交中…' : '提交汇报' }}
          </button>
        </div>

        <MeetingConclusionTasksBar
          :meeting="meeting"
          :project="currentProject"
          :milestones="allMilestoneGroups.map((g) => g.milestone)"
          :conclusion-dirty="isConclusionDraftDirty"
          from-view="reporter"
          @meeting-updated="(u) => emit('meeting-updated', u)"
          @refresh-meeting="emit('refresh-meeting')"
        />
      </div>

      <!-- 里程碑与待办（与《项目管理》项目详情页里程碑与待办视图完全对齐；结会快照保留只读历史记录） -->
      <div
        v-if="currentProject.group_kind !== 'events' || (isEnded && (currentProject.milestones?.length || currentProject.todos?.length))"
        class="reporter-ms-wrap"
      >
        <div class="ms-toolbar-surface">
          <div class="ms-toolbar-row">
            <div class="todo-filters">
              <div class="todo-scopes" role="group" aria-label="待办状态筛选">
                <button
                  v-for="sc in reporterTodoScopes"
                  :key="sc.key"
                  type="button"
                  :aria-pressed="todoScope === sc.key"
                  @click="todoScope = sc.key"
                >
                  {{ sc.label }} <span class="t-num">{{ sc.count }}</span>
                </button>
              </div>
              <input
                v-model="todoKeyword"
                type="search"
                class="input input-sm todo-search"
                aria-label="搜索待办、Jira 单号、里程碑或跟进人"
                placeholder="待办、Jira 单号、里程碑或跟进人"
              />
            </div>

            <div class="flex items-center gap-2 ms-toolbar-actions" style="flex-wrap: wrap">
              <button
                v-if="!isEnded && selectedJiraTodos.length > 0"
                type="button"
                class="btn btn-sm btn-primary"
                :disabled="jiraModalOpen"
                @click="openSelectedJira"
              >
                {{ selectedJiraButtonLabel }}
              </button>
              <button
                v-if="!isEnded && canCreateTodo && allMilestoneGroups.length > 0"
                type="button"
                class="btn btn-sm btn-primary"
                @click="openAddTodo()"
              >
                + 新增待办
              </button>
              <button
                v-else-if="!isEnded && canCreateMs && allMilestoneGroups.length === 0"
                type="button"
                class="btn btn-sm btn-primary"
                @click="openAddMilestone"
              >
                + 新增里程碑
              </button>
              <ActionDropdown
                v-if="msToolbarMoreItems.length > 0"
                label="里程碑与待办工具"
                :items="msToolbarMoreItems"
                align="right"
                stealth
                title="新增里程碑、全部展开或收起"
                @select="onMsToolbarMoreSelect"
              />
            </div>
          </div>
        </div>

        <div v-if="hasTodoFilters" class="todo-filter-summary mb-3 t-xs" role="status">
          <span>匹配 {{ milestoneGroups.length }} 个里程碑 · {{ visibleProjectTodos.length }} 条待办</span>
          <button type="button" class="btn btn-sm btn-ghost" @click="resetTodoFilters">查看全部待办</button>
        </div>

        <div v-if="allMilestoneGroups.length === 0" class="panel empty">
          <div class="ico">▢</div>
          <p>暂无里程碑</p>
          <button
            v-if="!isEnded && canCreateMs"
            type="button"
            class="btn btn-primary btn-sm"
            @click="openAddMilestone"
          >
            + 新增里程碑
          </button>
        </div>

        <div v-else-if="milestoneGroups.length === 0" class="panel empty">
          <div class="ico">☑</div>
          <p>没有符合筛选条件的待办</p>
          <button type="button" class="btn btn-sm" @click="resetTodoFilters">
            查看全部待办 ({{ allProjectTodos.length }})
          </button>
        </div>

        <!-- 独立里程碑折叠卡片列表（与《项目管理》一致） -->
        <div v-else>
          <div
            v-for="grp in milestonePager.items.value"
            :key="grp.milestone.id"
            :data-ms-id="grp.milestone.id"
            class="ms-card"
            :class="{
              open: !collapsedMs[grp.milestone.id],
              'is-ms-done': grp.totalCount > 0 && grp.doneCount === grp.totalCount,
              'is-ms-overdue': grp.overdueCount > 0
            }"
          >
            <div class="ms-hd" @click="toggleMsCollapse(grp.milestone.id)">
              <span class="caret">▶</span>
              <div class="ms-hd-main">
                <div class="flex items-center gap-2 ms-title-row">
                  <span class="t-xs t-3 t-num ms-seq">#{{ grp.seq }}</span>
                  <span class="ms-title">{{ grp.milestone.title }}</span>
                  <span v-if="grp.milestone.description" class="t-xs t-3 ellipsis ms-desc">
                    — {{ grp.milestone.description }}
                  </span>
                </div>
                <div class="ms-meta">
                  <span>负责人：{{ grp.milestone.assignee ? store.personName(grp.milestone.assignee) : '未指定' }}</span>
                  <template v-if="grp.milestone.start_date || grp.milestone.end_date">
                    <span>·</span>
                    <span class="t-num">{{ shortMd(grp.milestone.start_date) }} ~ {{ shortMd(grp.milestone.end_date) }}</span>
                  </template>
                </div>
              </div>

              <div class="ms-right" @click.stop>
                <span class="t-num">
                  {{ grp.doneCount }}/{{ grp.totalCount }} 完成
                </span>
                <span v-if="grp.overdueCount > 0" class="t-error t-num">
                  {{ grp.overdueCount }} 逾期
                </span>
                <ProgressBar :rate="grp.rate" width="56px" />
                <template v-if="!isEnded && canManageMs">
                  <span class="link t-xs" @click="openEditMilestone(grp.milestone)">编辑</span>
                  <span
                    class="link link-danger t-xs"
                    style="margin-right: 0"
                    @click="promptDeleteMilestone(grp)"
                  >
                    删除
                  </span>
                </template>
              </div>
            </div>

            <div v-if="!collapsedMs[grp.milestone.id]" class="ms-bd">
              <div v-if="grp.todos.length === 0" class="empty" style="padding: 24px">
                <p style="margin-bottom: 0" class="t-sm">暂无待办</p>
              </div>

              <template v-else>
                <div class="table-wrap">
                  <table class="table ms-todo-table">
                    <thead>
                      <tr>
                        <th v-if="hasAnyBatchableTodoInMilestone(grp)" class="col-check">
                          <input
                            type="checkbox"
                            :checked="isMilestoneAllSelected(grp)"
                            :indeterminate="isMilestonePartiallySelected(grp)"
                            title="全选本里程碑可转 Jira 的未完成待办"
                            @change="toggleSelectMilestoneAll(grp, ($event.target as HTMLInputElement).checked)"
                          />
                        </th>
                        <th class="col-todo">待办标题</th>
                        <th class="col-assignee col-compact-hide">跟进人</th>
                        <th class="col-priority col-compact-hide">优先级</th>
                        <th class="col-date col-compact-hide">起止日期</th>
                        <th class="col-status col-compact-hide">状态</th>
                        <th class="col-jira">Jira 状态</th>
                        <th v-if="hasAnyTodoActionInMilestone(grp)" class="col-op">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      <template
                        v-for="t in msTodoPager.slice(grp.milestone.id, grp.todos)"
                        :key="t.id"
                      >
                      <tr
                        :data-todo-id="t.id"
                        :class="{
                          selected: canSelectJira(t) && selectedTodoIds.includes(t.id),
                          'done-row': t.status === 'done',
                          'has-detail-open': hasTodoDetails(t) && isTodoExtraExpanded(t.id)
                        }"
                      >
                        <td v-if="hasAnyBatchableTodoInMilestone(grp)" class="col-check">
                          <input
                            v-if="canSelectJira(t)"
                            type="checkbox"
                            :checked="selectedTodoIds.includes(t.id)"
                            :title="jiraCheckboxTitle(t)"
                            @change="toggleSelectTodo(t)"
                          />
                        </td>

                        <td class="col-todo">
                          <div class="flex items-center gap-1" style="flex-wrap: wrap">
                            <span class="t-1 todo-title-text" :class="{ 'is-done': t.status === 'done' }">
                              {{ t.title }}
                            </span>
                            <span
                              v-if="t.assignee === currentUserId"
                              class="tag tag-processing my-todo-tag"
                            >
                              我的
                            </span>
                            <button
                              v-if="hasTodoDetails(t)"
                              type="button"
                              class="todo-detail-trigger"
                              :class="{ open: isTodoExtraExpanded(t.id) }"
                              :aria-expanded="isTodoExtraExpanded(t.id)"
                              @click.stop="toggleTodoExtra(t.id)"
                            >
                              <span class="todo-detail-caret" aria-hidden="true">▸</span>
                              <span>{{ isTodoExtraExpanded(t.id) ? '收起详情' : `进展详情 (${todoExtraEntries(t).length})` }}</span>
                            </button>
                          </div>
                          <div v-if="t.status === 'done' && t.completed_at" class="t-xs t-3 t-num mt-1">
                            完成于 {{ formatDateTime(t.completed_at) }}
                          </div>
                          <div
                            v-if="t.status !== 'done' && t.block_reason"
                            class="t-xs mt-1"
                            style="color: var(--warning-text)"
                          >
                            ⛔ 阻塞原因：{{ t.block_reason }}
                          </div>
                          <div class="todo-compact-meta">
                            <span>{{ store.personName(t.assignee) }}</span>
                            <span class="tag" :class="priorityTagClass(t.priority)">
                              {{ priorityLabel(t.priority) }}
                            </span>
                            <span class="t-num">
                              <span>{{ shortMd(t.start_date) }}</span>
                              <span class="t-3"> ~ </span>
                              <span
                                :class="{ 't-error': t.overdue && t.status !== 'done' }"
                                :style="{ fontWeight: t.overdue && t.status !== 'done' ? 600 : 400 }"
                              >
                                {{ shortMd(t.end_date) }}
                              </span>
                            </span>
                            <span class="tag" :class="todoStatusMeta(t).cls">
                              {{ todoStatusMeta(t).label }}
                            </span>
                          </div>
                        </td>

                        <td class="col-assignee col-compact-hide">{{ store.personName(t.assignee) }}</td>

                        <td class="col-priority col-compact-hide">
                          <span class="tag" :class="priorityTagClass(t.priority)">
                            {{ priorityLabel(t.priority) }}
                          </span>
                        </td>

                        <td class="col-date col-compact-hide t-num t-sm">
                          <span>{{ shortMd(t.start_date) }}</span>
                          <span class="t-3"> ~ </span>
                          <span
                            :class="{ 't-error': t.overdue && t.status !== 'done' }"
                            :style="{ fontWeight: t.overdue && t.status !== 'done' ? 600 : 400 }"
                          >
                            {{ shortMd(t.end_date) }}
                          </span>
                        </td>

                        <td class="col-status col-compact-hide">
                          <span class="tag" :class="todoStatusMeta(t).cls">
                            {{ todoStatusMeta(t).label }}
                          </span>
                        </td>

                        <td class="col-jira">
                          <template v-if="canInlineCreateJira(t)">
                            <button
                              type="button"
                              class="btn btn-sm inline-jira-btn"
                              :disabled="retryingTodoId === t.id || jiraModalOpen"
                              @click="openSingleJira(t)"
                            >
                              转 Jira
                            </button>
                          </template>
                          <template v-else>
                            <div class="jira-cell-row">
                              <JiraStatus :item="t" />
                              <button
                                v-if="canRetryJira(t)"
                                type="button"
                                class="btn btn-sm inline-jira-retry"
                                :disabled="retryingTodoId === t.id"
                                @click="handleRetrySingleJira(t)"
                              >
                                {{ retryingTodoId === t.id ? '…' : '重试' }}
                              </button>
                            </div>
                          </template>
                        </td>

                        <td v-if="hasAnyTodoActionInMilestone(grp)" class="col-op">
                          <div class="op-actions">
                            <button
                              v-if="canCompleteTodo(t)"
                              type="button"
                              class="link"
                              :disabled="busyTodoId === t.id"
                              @click="toggleCompleteTodo(t)"
                            >
                              {{ t.status === 'done' ? '取消完成' : '完成' }}
                            </button>
                            <template v-if="canEditTodo(t)">
                              <template v-if="t.status !== 'done'">
                                <span class="link" @click="handleBlockClick(t)">
                                  {{ t.block_reason ? '解除阻塞' : '标阻塞' }}
                                </span>
                              </template>
                              <span class="link" @click="openEditTodo(t)">编辑</span>
                            </template>
                            <span
                              v-if="canDeleteTodo(t)"
                              class="link link-danger"
                              @click="deletingTodo = t"
                            >
                              删除
                            </span>
                            <span
                              v-if="!canCompleteTodo(t) && !canEditTodo(t) && !canDeleteTodo(t)"
                              class="t-3"
                            >
                              —
                            </span>
                          </div>
                        </td>
                      </tr>
                      <tr
                        v-if="hasTodoDetails(t) && isTodoExtraExpanded(t.id)"
                        class="todo-detail-row"
                      >
                        <td :colspan="milestoneTableColspan(grp)" class="todo-detail-cell">
                          <div class="todo-detail-panel">
                            <div
                              v-for="entry in todoExtraEntries(t)"
                              :key="entry.key"
                              class="todo-detail-item"
                            >
                              <span class="todo-detail-label">{{ entry.label }}</span>
                              <span class="todo-detail-val">{{ entry.value }}</span>
                            </div>
                          </div>
                        </td>
                      </tr>
                      </template>
                    </tbody>
                  </table>
                </div>

                <CompactPagination
                  :page="msTodoPager.getPage(grp.milestone.id, grp.todos.length)"
                  :page-size="10"
                  :total="grp.todos.length"
                  :slider-label="grp.milestone.title + '待办页码'"
                  unit="条待办"
                  compact
                  class="ms-todo-pagination"
                  @update:page="(p) => msTodoPager.setPage(grp.milestone.id, p, grp.todos.length)"
                />
              </template>

              <div v-if="!isEnded && canCreateTodo" class="ms-ft">
                <button type="button" class="btn btn-sm" @click="openAddTodo(grp.milestone.id)">
                  + 在此里程碑下新增待办
                </button>
              </div>
            </div>
          </div>

          <CompactPagination
            v-model:page="milestonePager.page.value"
            v-model:page-size="milestonePager.pageSize.value"
            :total="milestonePager.total.value"
            :page-sizes="[8, 15, 30]"
            slider-label="里程碑页码"
            unit="个里程碑"
            class="mt-3"
          />
        </div>
      </div>

      <!-- 上期遗留回顾：事件类项目严格仅回顾「当前事件本身的整改待办」，不混入其他项目 -->
      <div
        v-if="isCurrentEventProject && activeMeetingEventId"
        class="panel mt-4"
        style="padding: 0; overflow: hidden"
      >
        <div class="ms-toolbar review-toolbar" @click="reviewExpanded = !reviewExpanded">
          <div class="flex items-center gap-2" style="flex-wrap: wrap">
            <span class="t-sm t-3">{{ reviewExpanded ? '▾' : '▸' }}</span>
            <h3 class="t-h3">上期遗留回顾（仅当前事件）</h3>
            <span class="tag tag-processing t-num">
              {{ activeMeetingEventSummary?.jira_key || `INC-${activeMeetingEventId}` }}
            </span>
            <span class="tag tag-default t-num">本事件 {{ activeEventSelfReviewStats.total }} 条</span>
            <span
              v-if="activeEventSelfReviewStats.open > 0"
              class="tag tag-warning t-num"
            >
              未完成 {{ activeEventSelfReviewStats.open }} 条
            </span>
            <span
              v-if="activeEventSelfReviewStats.overdue > 0"
              class="tag tag-error t-num"
            >
              逾期 {{ activeEventSelfReviewStats.overdue }} 条
            </span>
          </div>
          <div v-if="reviewExpanded" class="flex items-center gap-2" style="flex-wrap: wrap" @click.stop>
            <select v-model="reviewFilter" class="select review-filter-select" aria-label="事件待办状态筛选">
              <option value="all">全部状态</option>
              <option value="open">仍未完成</option>
              <option value="overdue">其中逾期</option>
              <option value="done">现已完成</option>
            </select>
          </div>
        </div>

        <div v-show="reviewExpanded">
          <div
            v-if="filteredActiveEventReviewTasks.length === 0"
            class="t-sm t-3"
            style="padding: var(--sp-4) var(--sp-5)"
          >
            {{
              activeEventSelfReviewTasks.length === 0
                ? '当前事件暂无整改待办任务'
                : '当前筛选条件下暂无符合的事件整改待办'
            }}
          </div>
          <template v-else>
            <div class="table-wrap">
              <table class="table">
                <thead>
                  <tr>
                    <th style="width: 4em; text-align: center">序号</th>
                    <th style="width: 6.5em">方案类型</th>
                    <th>本事件整改待办</th>
                    <th style="width: 6.5em">跟进人</th>
                    <th style="width: 7.5em">截止日期</th>
                    <th style="width: 6.5em">当前状态</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(task, idx) in activeEventReviewPager.items.value" :key="task.id">
                    <td class="t-num t-2" style="text-align: center">
                      {{ (activeEventReviewPager.page.value - 1) * activeEventReviewPager.pageSize.value + idx + 1 }}
                    </td>
                    <td>
                      <span
                        class="tag"
                        :class="task.plan === 'short' ? 'tag-warning' : 'tag-processing'"
                      >
                        {{ task.plan === 'short' ? '短期方案' : '长期方案' }}
                      </span>
                    </td>
                    <td>
                      <div class="flex items-center gap-1" style="flex-wrap: wrap">
                        <span class="t-1" style="font-weight: 500">{{ task.title }}</span>
                        <span v-if="task.jira_key" class="tag tag-default my-todo-tag t-num">
                          {{ task.jira_key }}
                        </span>
                      </div>
                      <div v-if="task.block_reason && !task.done" class="t-xs t-error mt-1">
                        阻塞：{{ task.block_reason }}
                      </div>
                    </td>
                    <td class="t-sm t-2">{{ task.assignee_name }}</td>
                    <td
                      class="t-num t-sm"
                      :class="{ 't-error': task.overdue }"
                      :style="{ fontWeight: task.overdue ? 600 : 400 }"
                    >
                      {{ shortDate(task.due_date) }}
                    </td>
                    <td>
                      <span
                        class="tag"
                        :class="task.done ? 'tag-success' : task.overdue ? 'tag-error' : 'tag-warning'"
                      >
                        {{ task.done ? '已完成' : task.overdue ? '已逾期' : '未完成' }}
                      </span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-if="activeEventReviewPager.totalPages.value > 1" class="panel-pg-footer">
              <CompactPagination
                v-model:page="activeEventReviewPager.page.value"
                v-model:page-size="activeEventReviewPager.pageSize.value"
                :total="activeEventReviewPager.total.value"
                :page-sizes="[8, 15, 30]"
                unit="条"
                compact
              />
            </div>
          </template>
        </div>
      </div>

      <!-- 普通项目上期遗留回顾（分页，翻页不丢汇报草稿或待办状态） -->
      <div
        v-else-if="!isCurrentEventProject && ((hasPreviousMeeting && allReviewItems.length > 0) || allReviewConclusionTasks.length > 0)"
        class="panel mt-4"
        style="padding: 0; overflow: hidden"
      >
        <div class="ms-toolbar review-toolbar" @click="reviewExpanded = !reviewExpanded">
          <div class="flex items-center gap-2" style="flex-wrap: wrap">
            <span class="t-sm t-3">{{ reviewExpanded ? '▾' : '▸' }}</span>
            <h3 class="t-h3">
              {{ allReviewConclusionTasks.length > 0 ? '上次会议结论与遗留回顾' : '上期遗留回顾' }}
            </h3>
            <template v-if="reviewMode === 'conclusions' && allReviewConclusionTasks.length > 0">
              <span class="tag tag-processing">本项目结论 {{ currentProjectConclusionTasks.length }} 条</span>
              <span class="tag tag-default">全会议结论 {{ allReviewConclusionTasks.length }} 条</span>
            </template>
            <template v-else>
              <span class="tag tag-default">本项目 {{ currentProjectReviewItems.length }} 条</span>
              <span class="tag tag-default">全会议 {{ allReviewItems.length }} 条</span>
            </template>
          </div>
          <div v-if="reviewExpanded" class="flex items-center gap-2" style="flex-wrap: wrap" @click.stop>
            <div
              v-if="allReviewConclusionTasks.length > 0 && allReviewItems.length > 0"
              class="chip-group"
            >
              <button
                type="button"
                class="chip"
                :class="{ active: reviewMode === 'conclusions' }"
                @click="reviewMode = 'conclusions'"
              >
                <span>上次结论跟踪</span>
                <span class="cnt">{{ scopedConclusionTasks.length }}</span>
              </button>
              <button
                type="button"
                class="chip"
                :class="{ active: reviewMode === 'todos' }"
                @click="reviewMode = 'todos'"
              >
                <span>上期未完待办</span>
                <span class="cnt">{{ scopedReviewItems.length }}</span>
              </button>
            </div>
            <div class="chip-group">
              <button
                type="button"
                class="chip"
                :class="{ active: reviewScope === 'project' }"
                @click="reviewScope = 'project'"
              >
                <span>本项目</span>
                <span class="cnt">
                  {{
                    reviewMode === 'conclusions' && allReviewConclusionTasks.length > 0
                      ? currentProjectConclusionTasks.length
                      : currentProjectReviewItems.length
                  }}
                </span>
              </button>
              <button
                type="button"
                class="chip"
                :class="{ active: reviewScope === 'all' }"
                @click="reviewScope = 'all'"
              >
                <span>全部项目</span>
                <span class="cnt">
                  {{
                    reviewMode === 'conclusions' && allReviewConclusionTasks.length > 0
                      ? allReviewConclusionTasks.length
                      : allReviewItems.length
                  }}
                </span>
              </button>
            </div>
            <select v-model="reviewFilter" class="select review-filter-select" aria-label="上期遗留状态筛选">
              <option value="all">全部状态</option>
              <option value="open">仍未完成</option>
              <option value="overdue">其中逾期</option>
              <option value="done">现已完成</option>
            </select>
          </div>
        </div>

        <div v-show="reviewExpanded">
          <!-- 模式 A：上次会议结论跟踪 -->
          <template v-if="reviewMode === 'conclusions' && allReviewConclusionTasks.length > 0">
            <div
              v-if="filteredConclusionTasks.length === 0"
              class="t-sm t-3"
              style="padding: var(--sp-4) var(--sp-5)"
            >
              当前筛选条件下暂无上次会议关联结论任务
            </div>
            <template v-else>
              <div class="table-wrap">
                <table class="table">
                  <thead>
                    <tr>
                      <th>上次会议要求</th>
                      <th v-if="reviewScope === 'all'" style="width: 10em">所属项目</th>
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
                            class="tag my-todo-tag"
                            :class="conclusionKindTagClass(task.item_kind)"
                          >
                            {{ conclusionKindLabel(task.item_kind) }}
                          </span>
                          <button
                            v-if="task.status !== 'deleted' && isProjectInAgenda(task.project_id)"
                            type="button"
                            class="btn-inline-proj t-1"
                            @click="jumpInMeetingToProject(task.project_id, task.event_id)"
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
                            class="tag tag-default my-todo-tag t-num"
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
                      <td v-if="reviewScope === 'all'" class="t-sm t-2">
                        <button
                          v-if="isProjectInAgenda(task.project_id)"
                          type="button"
                          class="btn-inline-proj"
                          @click="jumpInMeetingToProject(task.project_id)"
                        >
                          {{ task.project_name || reviewProjectName(task.project_id) }}
                        </button>
                        <span v-else>{{ task.project_name || reviewProjectName(task.project_id) }}</span>
                      </td>
                      <td class="t-sm t-2">
                        {{ task.assignee_name || store.personName(task.assignee) }}
                      </td>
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
                </table>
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

          <!-- 模式 B：原有上期遗留待办 -->
          <template v-else>
            <div v-if="filteredReviewItems.length === 0" class="t-sm t-3" style="padding: var(--sp-4) var(--sp-5)">
              当前筛选条件下暂无上期遗留待办
            </div>
            <template v-else>
              <div class="table-wrap">
                <table class="table">
                  <thead>
                    <tr>
                      <th>待办标题</th>
                      <th v-if="reviewScope === 'all'" style="width: 10em">所属项目</th>
                      <th style="width: 6.5em">跟进人</th>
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
                      <td v-if="reviewScope === 'all'" class="t-sm t-2">
                        {{ reviewProjectName(it.project_id) }}
                      </td>
                      <td class="t-sm t-2">{{ store.personName(it.assignee) }}</td>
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
          </template>
        </div>
      </div>
        </div>
      </div>

      <!-- 从项目周期总结导入弹窗 -->
      <AppModal
        :open="summaryImportOpen"
        :title="`从项目总结导入 · ${currentProject.name}`"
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
                    class="tag tag-processing my-todo-tag"
                  >
                    与本期有重叠
                  </span>
                </div>
                <button
                  type="button"
                  class="btn btn-sm btn-primary"
                  @click="applyProjectSummaryToReport(s)"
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

      <!-- 转 Jira 弹窗（单条或批量） -->
      <JiraSyncModal
        :open="jiraModalOpen"
        :todos="singleJiraTodo ? [singleJiraTodo] : selectedJiraTodos"
        :open-only="!singleJiraTodo"
        :meeting="meeting"
        @close="closeJiraModal"
        @updated="afterTodoOrMsMutation"
      />

      <!-- 新增 / 编辑里程碑弹窗 -->
      <AppModal
        :open="msModalOpen"
        :title="editingMs ? '编辑里程碑' : '新增里程碑'"
        width="520px"
        :dismissible="!savingMs"
        @close="!savingMs && (msModalOpen = false)"
      >
        <div class="form-item">
          <label class="form-label">里程碑名称<span class="req">*</span></label>
          <input
            v-model="msForm.title"
            type="text"
            class="input"
            maxlength="30"
            placeholder="如：割接方案评审（≤30字）"
          />
        </div>

        <div class="flex gap-3">
          <div class="form-item flex-1">
            <label class="form-label">负责人（限项目跟进人）</label>
            <select v-model="msForm.assignee" class="select">
              <option value="">未指定</option>
              <option v-for="u in milestoneFollowerOptions" :key="u" :value="u">
                {{ store.personName(u) }} ({{ u }})
              </option>
            </select>
          </div>
          <div class="form-item" style="width: clamp(104px, 8em, 150px)">
            <label class="form-label">排序号</label>
            <input v-model.number="msForm.order" type="number" min="0" class="input" />
          </div>
        </div>

        <div class="flex gap-3">
          <div class="form-item flex-1">
            <label class="form-label">开始日期</label>
            <ConfirmedDateTime v-model="msForm.start_date" type="date" class="input"
              :min="currentProject?.start_date || undefined" :max="currentProject?.end_date || undefined" />
          </div>
          <div class="form-item flex-1">
            <label class="form-label">截止日期</label>
            <ConfirmedDateTime v-model="msForm.end_date" type="date" class="input"
              :min="currentProject?.start_date || undefined" :max="currentProject?.end_date || undefined" />
          </div>
        </div>

        <div class="form-item" style="margin-bottom: 0">
          <label class="form-label">说明</label>
          <textarea
            v-model="msForm.description"
            class="textarea"
            rows="2"
            placeholder="可选填里程碑交付标准…"
          />
          <div class="form-error" :class="{ show: Boolean(msForm.error) }">{{ msForm.error }}</div>
        </div>

        <template #footer>
          <button type="button" class="btn" :disabled="savingMs" @click="msModalOpen = false">取消</button>
          <button
            type="button"
            class="btn btn-primary"
            :disabled="savingMs"
            @click="submitMilestone"
          >
            {{ savingMs ? '保存中…' : '保存并同步至项目' }}
          </button>
        </template>
      </AppModal>

      <!-- 删除里程碑二次确认 -->
      <AppModal
        :open="Boolean(deletingMs)"
        title="确认删除里程碑"
        width="440px"
        :dismissible="!deletingMsBusy"
        @close="!deletingMsBusy && (deletingMs = null)"
      >
        <p class="t-body t-1">
          确认删除里程碑「<b>{{ deletingMs?.title }}</b>」吗？删除后项目详情页将同步移除该里程碑。
        </p>
        <template #footer>
          <button type="button" class="btn" :disabled="deletingMsBusy" @click="deletingMs = null">取消</button>
          <button
            type="button"
            class="btn btn-danger"
            :disabled="deletingMsBusy"
            @click="confirmDeleteMilestone"
          >
            {{ deletingMsBusy ? '删除中…' : '确认删除' }}
          </button>
        </template>
      </AppModal>

      <!-- 新增 / 编辑待办抽屉 -->
      <AppDrawer
        :open="todoDrawerOpen"
        :title="editingTodo ? '编辑待办' : '新增待办'"
        width="640px"
        @close="!savingTodo && (todoDrawerOpen = false)"
      >
        <div class="form-item">
          <label class="form-label">待办标题<span class="req">*</span></label>
          <input
            v-model="todoForm.title"
            type="text"
            class="input"
            maxlength="60"
            placeholder="一句话说清要交付的事项（≤60字）"
          />
        </div>

        <div class="flex gap-3">
          <div class="form-item flex-1">
            <label class="form-label">所属里程碑<span class="req">*</span></label>
            <select v-model.number="todoForm.milestone_id" class="select">
              <option v-for="grp in allMilestoneGroups" :key="grp.milestone.id" :value="grp.milestone.id">
                {{ grp.milestone.title }}
              </option>
            </select>
          </div>
          <div class="form-item flex-1">
            <label class="form-label">跟进人（仅限本项目跟进人）<span class="req">*</span></label>
            <select
              v-model="todoForm.assignee"
              class="select"
              :disabled="!editingTodo && !canAssignOthersOnCreate"
            >
              <option v-for="u in todoFollowerOptions" :key="u" :value="u">
                {{ store.personName(u) }} ({{ u }})
              </option>
            </select>
            <div v-if="!editingTodo && !canAssignOthersOnCreate" class="form-tip">
              普通跟进人新建待办时默认归属本人
            </div>
            <div v-else-if="editingTodo?.jira_key" class="form-tip todo-jira-reassign-tip">
              改派仅更新本地跟进人，已建 Jira 工单经办人保持原值
            </div>
          </div>
        </div>

        <div class="flex gap-3">
          <div class="form-item flex-1">
            <label class="form-label">优先级</label>
            <select v-model="todoForm.priority" class="select">
              <option value="urgent">紧急</option>
              <option value="high">高</option>
              <option value="medium">中</option>
              <option value="low">低</option>
            </select>
          </div>
          <div class="form-item flex-1">
            <label class="form-label">当前状态</label>
            <select v-model="todoForm.status" class="select">
              <option
                value="open"
                :disabled="Boolean(editingTodo?.status === 'done' && !canChangeTodoDoneInDrawer)"
              >
                未开始
              </option>
              <option
                value="doing"
                :disabled="Boolean(editingTodo?.status === 'done')"
              >
                进行中
              </option>
              <option
                v-if="editingTodo"
                value="done"
                :disabled="!canChangeTodoDoneInDrawer && editingTodo.status !== 'done'"
              >
                已完成（限跟进人/管理员/参与SRE/进行中主持人）
              </option>
            </select>
          </div>
        </div>

        <div class="flex gap-3">
          <div class="form-item flex-1">
            <label class="form-label">开始日期</label>
            <ConfirmedDateTime v-model="todoForm.start_date" type="date" class="input" />
          </div>
          <div class="form-item flex-1">
            <label class="form-label">截止日期</label>
            <ConfirmedDateTime v-model="todoForm.end_date" type="date" class="input" />
          </div>
        </div>

        <div class="form-item">
          <label class="form-label">阻塞原因（留空表示无阻塞）</label>
          <input
            v-model="todoForm.block_reason"
            type="text"
            class="input"
            maxlength="200"
            placeholder="若推进受阻，请填写阻塞原因与需协调资源…"
          />
        </div>

        <div class="form-item" style="margin-bottom: 0">
          <label class="form-label">详细说明</label>
          <textarea
            v-model="todoForm.description"
            class="textarea"
            rows="3"
            placeholder="补充背景说明或验收要求…"
          />
          <div class="form-error" :class="{ show: Boolean(todoForm.error) }">
            {{ todoForm.error }}
          </div>
        </div>

        <template #footer>
          <button type="button" class="btn" :disabled="savingTodo" @click="todoDrawerOpen = false">
            取消
          </button>
          <button
            v-if="canSaveAndOpenJiraInDrawer"
            type="button"
            class="btn"
            :disabled="savingTodo"
            @click="submitTodoForm(true)"
          >
            {{ savingTodo && savingTodoAndJira ? '保存中…' : '保存并转 Jira' }}
          </button>
          <button
            type="button"
            class="btn btn-primary"
            :disabled="savingTodo"
            @click="submitTodoForm(false)"
          >
            {{ savingTodo && !savingTodoAndJira ? '保存中…' : '保存并同步至项目' }}
          </button>
        </template>
      </AppDrawer>

      <!-- 标记阻塞弹窗 -->
      <AppModal
        :open="Boolean(blockingTodo)"
        title="标记待办阻塞"
        width="480px"
        :dismissible="!savingBlock"
        @close="!savingBlock && (blockingTodo = null)"
      >
        <div class="mb-2 t-sm t-2">待办：{{ blockingTodo?.title }}</div>
        <div class="form-item" style="margin-bottom: 0">
          <label class="form-label">阻塞原因<span class="req">*</span></label>
          <textarea
            v-model="blockReasonInput"
            class="textarea"
            rows="3"
            maxlength="200"
            placeholder="请填写具体卡点或需要协调的外部依赖…"
          />
          <div class="form-error" :class="{ show: Boolean(blockError) }">{{ blockError }}</div>
        </div>
        <template #footer>
          <button type="button" class="btn" :disabled="savingBlock" @click="blockingTodo = null">取消</button>
          <button
            type="button"
            class="btn btn-primary"
            :disabled="savingBlock"
            @click="confirmBlockTodo"
          >
            {{ savingBlock ? '保存中…' : '确认标记阻塞' }}
          </button>
        </template>
      </AppModal>

      <!-- 删除待办二次确认 -->
      <AppModal
        :open="Boolean(deletingTodo)"
        title="确认删除待办"
        width="460px"
        :dismissible="!deletingTodoBusy"
        @close="!deletingTodoBusy && (deletingTodo = null)"
      >
        <p class="t-body t-1">
          确认删除待办「<b>{{ deletingTodo?.title }}</b>」吗？
        </p>
        <p v-if="deletingTodo?.jira_key" class="t-xs t-2 mt-2">
          已关联 Jira（{{ deletingTodo.jira_key }}），删除后将同步移除关联工单。
        </p>
        <template #footer>
          <button type="button" class="btn" :disabled="deletingTodoBusy" @click="deletingTodo = null">取消</button>
          <button
            type="button"
            class="btn btn-danger"
            :disabled="deletingTodoBusy"
            @click="confirmDeleteTodo"
          >
            {{ deletingTodoBusy ? '处理中…' : '确认删除' }}
          </button>
        </template>
      </AppModal>
    </template>
  </div>
</template>

<style scoped>
.reporter-layout {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-4);
}

.reporter-sidebar {
  width: clamp(232px, 16vw, 320px);
  flex-shrink: 0;
  padding: var(--sp-3);
}

.reporter-main {
  flex: 1;
  min-width: 0;
}

@media (max-width: 1080px) {
  .reporter-layout {
    flex-direction: column;
  }
  .reporter-sidebar {
    width: 100%;
  }
}

.sidebar-hd {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: var(--sp-2);
}

.sidebar-search {
  margin-bottom: var(--sp-2);
  min-height: var(--ctl-sm);
  height: auto;
  padding-block: 0.2em;
  font-size: var(--fs-xs);
}

.sidebar-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.sidebar-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  text-align: left;
  padding: 8px 10px;
  border: 1px solid var(--border-2);
  border-radius: var(--radius);
  background: var(--bg-card);
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.sidebar-item:hover {
  border-color: var(--primary-border);
  background: var(--bg-hover);
}

.sidebar-item.active {
  border-color: var(--primary);
  background: var(--primary-bg);
}

.sidebar-item-top {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.sidebar-item-name {
  font-size: var(--fs-sm);
  font-weight: 500;
  color: var(--text-1);
}

.sidebar-item.active .sidebar-item-name {
  color: var(--primary);
  font-weight: 600;
}

.sidebar-item-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  min-width: 0;
}

.sidebar-mini-tag {
  font-size: calc(var(--fs-xs) * 0.92);
  min-height: var(--ctl-xs);
  height: auto;
  padding: 0.1em 5px;
  line-height: 1.25;
}

.sidebar-hide-btn {
  padding: 2px 6px;
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.sidebar-item-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.sidebar-ev-caret {
  margin-left: auto;
  flex-shrink: 0;
  font-size: 11px;
  color: var(--primary-active, var(--primary));
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  border-radius: 999px;
  padding: 0 6px;
  line-height: 1.5;
  white-space: nowrap;
}

.sidebar-event-dropdown {
  margin-left: 8px;
  padding: 6px 6px 6px 8px;
  border-left: 2px solid var(--primary-border);
  background: var(--bg-page);
  border-radius: 0 var(--radius) var(--radius) 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.sidebar-ev-dd-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 0 2px;
}

.sidebar-ev-scope-btn {
  border: 0;
  background: transparent;
  color: var(--primary-active, var(--primary));
  font-size: 11px;
  cursor: pointer;
  padding: 1px 4px;
  border-radius: 4px;
}

.sidebar-ev-scope-btn:hover {
  background: var(--primary-bg);
}

.sidebar-ev-empty {
  padding: 4px 2px;
}

.sidebar-ev-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 260px;
  overflow-y: auto;
  padding-right: 2px;
}

.sidebar-ev-row {
  display: flex;
  align-items: center;
  gap: 5px;
  width: 100%;
  padding: 5px 7px;
  border: 1px solid var(--border-2);
  border-radius: 6px;
  background: var(--bg-card);
  color: var(--text-1);
  font-size: var(--fs-xs);
  text-align: left;
  cursor: pointer;
  min-width: 0;
  transition: border-color 0.14s ease, background 0.14s ease;
}

.sidebar-ev-row:hover {
  border-color: var(--primary-border);
  background: var(--bg-hover);
}

.sidebar-ev-row.active {
  border-color: var(--primary);
  background: var(--primary-bg);
  box-shadow: inset 2px 0 0 var(--primary);
}

.sidebar-ev-idx {
  color: var(--text-3);
  flex-shrink: 0;
}

.sidebar-ev-lv {
  padding: 0 4px;
  border-radius: 3px;
  font-size: 10.5px;
  background: #fff5dc;
  color: #955700;
  flex-shrink: 0;
}

.sidebar-ev-lv.severe {
  background: #fff0ee;
  color: #b32824;
}

.sidebar-ev-title {
  flex: 1;
  min-width: 0;
  line-height: 1.35;
}

.sidebar-ev-no {
  color: var(--primary-active, var(--primary));
  font-weight: 600;
  margin-right: 4px;
}

.sidebar-ev-late {
  font-size: 10.5px;
  padding: 0 4px;
  border-radius: 3px;
  background: #fff0ee;
  color: #b32824;
  flex-shrink: 0;
}

.sidebar-ev-cnt {
  font-size: 10.5px;
  color: var(--text-3);
  flex-shrink: 0;
}

.mew-collapsed-ev-select {
  max-width: 360px;
}

.mr-bubble-host {
  position: relative;
  display: inline-flex;
  align-items: center;
  outline: none;
}

.mr-hint-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  font-size: 12px;
  color: var(--text-3);
  cursor: help;
}

.mr-bubble-host:hover .mr-hint-icon,
.mr-bubble-host:focus .mr-hint-icon {
  color: var(--primary);
  background: var(--primary-bg);
}

.mr-hover-bubble {
  position: absolute;
  left: 0;
  top: calc(100% + 6px);
  z-index: 60;
  width: 260px;
  max-width: 80vw;
  padding: 8px 10px;
  border-radius: var(--radius-lg, var(--radius));
  border: 1px solid var(--border);
  background: var(--bg-card);
  color: var(--text-2);
  font-size: var(--fs-xs);
  line-height: 1.5;
  box-shadow: 0 10px 24px rgba(15, 23, 42, 0.14);
  opacity: 0;
  visibility: hidden;
  pointer-events: none;
  transform: translateY(-4px);
  transition: opacity 0.14s ease, transform 0.14s ease, visibility 0.14s ease;
  white-space: normal;
}

.mr-hover-bubble.mr-hover-right {
  left: auto;
  right: 0;
}

.mr-bubble-host:hover .mr-hover-bubble,
.mr-bubble-host:focus .mr-hover-bubble,
.mr-bubble-host:focus-within .mr-hover-bubble {
  opacity: 1;
  visibility: visible;
  pointer-events: auto;
  transform: translateY(0);
}

.ms-todo-pg {
  padding: 0 var(--sp-4) var(--sp-2);
  border-top: 1px solid var(--border-2);
}

.panel-pg-footer {
  padding: 0 var(--sp-5) var(--sp-2);
  border-top: 1px solid var(--border-2);
}

.review-toolbar {
  cursor: pointer;
}

.live-host-banner {
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--primary);
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-4);
  font-size: var(--fs-xs);
  line-height: 1.6;
  margin-bottom: var(--sp-3);
}

.btn-presented {
  background: var(--success-bg);
  border-color: var(--success-border);
  color: var(--success-text);
  font-weight: 500;
  opacity: 1 !important;
}

.preserved-draft-banner {
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  border-radius: var(--radius);
  padding: var(--sp-3) var(--sp-4);
}

.report-conflict-box {
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
  border-radius: var(--radius);
  padding: var(--sp-3) var(--sp-4);
}

.conflict-server-preview {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  border: 1px solid var(--border-2);
}

.conflict-preview-item {
  line-height: 1.5;
  word-break: break-word;
}

.my-todo-tag {
  font-size: calc(var(--fs-xs) * 0.92);
  min-height: var(--ctl-xs);
  height: auto;
  padding: 0.1em 5px;
  line-height: 1.25;
}

.todo-jira-reassign-tip {
  color: var(--warning-text);
}

.reporter-nav {
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  padding: 10px var(--sp-4);
  margin-bottom: var(--sp-2);
  box-shadow: var(--shadow-1);
}

.reporter-nav-row {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
}

.reporter-proj-select {
  width: clamp(210px, 20vw, 380px);
  max-width: 100%;
  font-weight: 600;
}

.review-filter-select {
  width: clamp(110px, 8.5em, 150px);
  min-height: var(--ctl-sm);
  height: auto;
  font-size: var(--fs-xs);
}

.pinfo-bar {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-5);
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  padding: var(--sp-4) var(--sp-5);
  margin-bottom: var(--sp-4);
  box-shadow: var(--shadow-1);
}

.pinfo-bar.event-pinfo {
  gap: 6px 13px;
  padding: 10px var(--sp-4);
  margin-bottom: var(--sp-3);
}
.event-pinfo .pinfo-item { display:flex;align-items:baseline;gap:5px; }
.event-pinfo .pinfo-item b { margin:0;font-size:var(--fs-sm); }
.pinfo-item {
  min-width: 0;
  max-width: 100%;
}

.pinfo-item .lbl {
  display: block;
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.pinfo-item b {
  display: block;
  font-size: var(--fs-body);
  font-weight: 500;
  color: var(--text-1);
  margin-top: 2px;
  word-break: break-word;
}

.report-form-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: var(--sp-3);
}

.report-label-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: 4px;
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

@media (max-width: 860px) {
  .report-form-grid {
    grid-template-columns: 1fr;
  }
}

/* ==================== 里程碑与待办卡片（与项目管理完全对齐） ==================== */
.reporter-ms-wrap {
  min-width: 0;
}
.ms-toolbar-surface {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  padding: var(--sp-3) var(--sp-4);
  margin-bottom: var(--sp-4);
  box-shadow: var(--shadow-1);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}
.ms-toolbar-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
}
.todo-filters,
.todo-scopes {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}
.todo-filters {
  flex-wrap: wrap;
}
.todo-search {
  width: 240px;
}
.todo-scopes {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  gap: 0;
  overflow: hidden;
}
.todo-scopes button,
.op-actions button.link {
  border: 0;
  padding: 0;
  background: transparent;
  font: inherit;
  cursor: pointer;
}
.todo-scopes button {
  padding: 5px 12px;
  color: var(--text-2);
  font-size: var(--fs-sm);
  white-space: nowrap;
}
.todo-scopes button + button {
  border-left: 1px solid var(--border);
}
.todo-scopes button:not(:disabled):hover {
  background: var(--bg-hover);
}
.todo-scopes button[aria-pressed='true'] {
  background: var(--primary-bg);
  color: var(--primary);
  font-weight: 600;
}
.todo-filter-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: 6px 10px;
  border-radius: var(--radius);
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--primary-active, var(--primary));
}
.ms-card {
  border: 1px solid var(--border);
  border-left: 3px solid var(--primary-border);
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  box-shadow: var(--shadow-1);
  margin-bottom: var(--sp-4);
  overflow: hidden;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}
.ms-card.open {
  border-left-color: var(--primary);
}
.ms-card.is-ms-done {
  border-left-color: var(--success);
}
.ms-card.is-ms-overdue {
  border-left-color: var(--error);
}
.ms-seq {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 1px 6px;
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  color: var(--text-2);
  font-weight: 600;
}
.ms-hd {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  min-height: clamp(50px, 3.2em, 64px);
  cursor: pointer;
  transition: background 0.15s;
}
.ms-hd:hover {
  background: var(--bg-hover);
}
.ms-hd-main {
  flex: 1 1 220px;
  min-width: 0;
}
.ms-title-row {
  flex-wrap: wrap;
}
.ms-desc {
  max-width: clamp(220px, 24em, 520px);
}
.ms-hd .caret {
  color: var(--text-3);
  font-size: calc(var(--fs-xs) * 0.92);
  width: 1.2em;
  flex-shrink: 0;
  transition: transform 0.15s;
}
.ms-card.open .ms-hd .caret {
  transform: rotate(90deg);
}
.ms-title {
  font-weight: 600;
  font-size: var(--fs-body);
  color: var(--text-1);
  overflow-wrap: anywhere;
}
.ms-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: 2px;
}
.ms-right {
  margin-left: auto;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-4);
  font-size: var(--fs-xs);
  color: var(--text-2);
  flex-shrink: 0;
}
.ms-bd {
  border-top: 1px solid var(--border-2);
}
.ms-ft {
  padding: var(--sp-2) var(--sp-3);
  border-top: 1px dashed var(--border-2);
  background: var(--bg-card);
}
.ms-todo-pagination {
  padding: 6px var(--sp-3);
  border-top: 1px solid var(--border-2);
  background: var(--bg-card);
}
.ms-todo-table th {
  padding: 9px var(--sp-3);
  font-size: var(--fs-xs);
  font-weight: 500;
  color: var(--text-2);
}
.ms-todo-table td {
  padding: 10px var(--sp-3);
  font-size: var(--fs-sm);
  vertical-align: middle;
}
.ms-todo-table .col-check {
  width: clamp(38px, 2.6em, 52px);
}
.ms-todo-table .col-todo {
  min-width: 0;
  word-break: break-word;
  overflow-wrap: anywhere;
}
.ms-todo-table .col-assignee {
  width: clamp(92px, 6.5em, 140px);
}
.ms-todo-table .col-priority {
  width: clamp(72px, 5em, 104px);
}
.ms-todo-table .col-date {
  width: clamp(142px, 9.8em, 200px);
  white-space: nowrap;
}
.ms-todo-table .col-status {
  width: clamp(82px, 5.8em, 120px);
}
.ms-todo-table .col-jira {
  width: clamp(160px, 11.5em, 240px);
}
.ms-todo-table .col-op {
  width: clamp(185px, 13em, 260px);
}
.todo-detail-trigger {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1px 7px;
  border-radius: var(--radius-full);
  border: 1px solid var(--border);
  background: var(--bg-page);
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 1.5;
  cursor: pointer;
  white-space: nowrap;
  transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}
.todo-detail-trigger:hover,
.todo-detail-trigger.open {
  border-color: var(--primary-border);
  background: var(--primary-bg);
  color: var(--primary-active, var(--primary));
}
.todo-detail-caret {
  display: inline-block;
  font-size: 10px;
  transition: transform 0.15s ease;
}
.todo-detail-trigger.open .todo-detail-caret {
  transform: rotate(90deg);
}
.ms-todo-table tr.has-detail-open > td {
  border-bottom-color: transparent;
}
.ms-todo-table tr.todo-detail-row:hover > td {
  background: transparent;
}
.ms-todo-table td.todo-detail-cell {
  padding: 0 var(--sp-4) 12px var(--sp-4);
  background: transparent;
}
.todo-detail-panel {
  width: 100%;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 14px;
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  border-left: 3px solid var(--primary);
  font-size: var(--fs-sm);
  line-height: 1.55;
}
.todo-detail-item {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  min-width: 0;
}
.todo-detail-label {
  flex-shrink: 0;
  padding: 1px 8px;
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  border: 1px solid var(--border);
  color: var(--text-2);
  font-size: var(--fs-xs);
  font-weight: 600;
  line-height: 1.5;
  white-space: nowrap;
}
.todo-detail-val {
  flex: 1;
  min-width: 0;
  color: var(--text-1);
  white-space: pre-wrap;
  word-break: break-word;
  overflow-wrap: anywhere;
}

.ms-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-3);
  padding: var(--sp-4) var(--sp-5);
  border-bottom: 1px solid var(--border-2);
}

.ms-section {
  border-bottom: 1px solid var(--border-2);
}

.ms-section:last-child {
  border-bottom: none;
}

.ms-section-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-5);
  background: var(--bg-page);
  cursor: pointer;
}

.mt-1 {
  margin-top: 2px;
}

.reporter-todo-table th,
.reporter-todo-table td {
  padding: var(--sp-2) var(--sp-3);
}

.reporter-todo-table td {
  min-height: 44px;
  font-size: var(--fs-sm);
  vertical-align: middle;
}

.reporter-todo-table .col-check {
  width: 2.6em;
}

.reporter-todo-table .col-todo {
  min-width: 11em;
  word-break: break-word;
}

.reporter-todo-table .col-assignee {
  width: calc(5.5em + 2 * var(--sp-3));
  min-width: calc(5em + 2 * var(--sp-3));
  overflow-wrap: anywhere;
}

.reporter-todo-table .col-priority {
  width: 4.8em;
}

.reporter-todo-table .col-date {
  width: calc(10ch + 2 * var(--sp-3));
  white-space: nowrap;
}

.todo-compact-meta .t-num {
  white-space: nowrap;
}

.reporter-todo-table .col-status {
  width: 5.5em;
}

.reporter-todo-table .col-jira {
  width: 9.5em;
}

.reporter-todo-table .col-op {
  width: 11.5em;
}

.todo-title-text {
  color: var(--text-1);
  font-weight: 500;
  font-size: var(--fs-body);
}

.todo-title-text.is-done {
  text-decoration: line-through;
  color: var(--text-3);
  font-weight: 400;
}

.done-row td {
  color: var(--text-3);
}

.todo-compact-meta {
  display: none;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
  margin-top: 6px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.inline-jira-btn {
  color: var(--primary);
  border-color: var(--primary-border);
  background: var(--bg-card);
}

.inline-jira-btn:hover:not([disabled]) {
  border-color: var(--primary);
  background: var(--primary-bg);
  color: var(--primary);
}

.jira-cell-row {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.inline-jira-retry {
  min-height: var(--ctl-xs);
  height: auto;
  padding: 0.1em 6px;
}


.op-actions {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--sp-3);
}

.op-actions .link {
  margin-right: 0;
}

@container (max-width: 920px) {
  .ms-todo-table th,
  .ms-todo-table td,
  .reporter-todo-table th,
  .reporter-todo-table td {
    padding: 10px 8px;
  }

  .ms-todo-table .col-compact-hide,
  .reporter-todo-table .col-compact-hide {
    display: none;
  }

  .ms-todo-table .todo-compact-meta,
  .reporter-todo-table .todo-compact-meta {
    display: flex;
  }

  .ms-todo-table .col-check,
  .reporter-todo-table .col-check {
    width: 32px;
    padding-left: 8px;
    padding-right: 4px;
  }

  .ms-todo-table .col-jira,
  .reporter-todo-table .col-jira {
    width: 108px;
  }

  .ms-todo-table .col-op,
  .reporter-todo-table .col-op {
    width: 116px;
    white-space: normal;
  }

  .ms-todo-table .op-actions,
  .reporter-todo-table .op-actions {
    flex-wrap: wrap;
    gap: 4px 8px;
  }
}

.meeting-event-workspace { padding:var(--sp-3) var(--sp-4) var(--sp-4); }
.mew-controls,.mew-tabs {display:flex;align-items:center;}
.mew-controls {justify-content:space-between;gap:10px;margin:8px 0 10px;border-bottom:1px solid var(--border);}
.mew-tabs {gap:20px;}
.mew-tabs button {cursor:pointer;background:transparent;color:var(--text-2);border:0;border-bottom:2px solid transparent;padding:10px 3px;margin-bottom:-1px;font:inherit;font-size:var(--fs-sm);font-weight:500;}
.mew-tabs button[aria-pressed=true] {color:var(--primary-active);font-weight:650;border-bottom-color:var(--primary);}
.mew-tabs button:hover {color:var(--primary-active);}
.mew-tabs .t-num {font-size:var(--fs-xs);margin-left:3px;}
.mew-report-mode-switch {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border-radius: 8px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
}
.mew-report-mode-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 0;
  background: transparent;
  color: #1d4ed8;
  padding: 4px 11px;
  border-radius: 6px;
  font-size: var(--fs-xs);
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.15s ease, color 0.15s ease, box-shadow 0.15s ease;
}
.mew-report-mode-btn:hover:not(.active) {
  background: rgba(255, 255, 255, 0.78);
}
.mew-report-mode-btn.active {
  background: var(--primary);
  color: #fff;
  font-weight: 600;
  box-shadow: 0 2px 6px rgba(22, 119, 255, 0.25);
}
.mew-archived-tag {
  background: #f1f5f9;
  border-color: #cbd5e1;
  color: #475569;
}
.sidebar-ev-arch {
  flex-shrink: 0;
  padding: 0 5px;
  border-radius: 4px;
  background: #e2e8f0;
  color: #475569;
  font-size: 10px;
  font-weight: 600;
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
