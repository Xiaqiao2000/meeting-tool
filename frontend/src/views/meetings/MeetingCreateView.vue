<script setup lang="ts">
import ResponsiveTable from '@/components/ResponsiveTable.vue'
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import AppModal from '@/components/AppModal.vue'
import MeetingEventList from './MeetingEventList.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import { api } from '@/api/client'
import type {
  EventRemediationListItem,
  MeetingKind,
  MeetingProject,
  Project,
  ProjectSummary,
  StatsSummary
} from '@/api/types'
import { useClientPagination, useKeyedPagination } from '@/composables/useClientPagination'
import { useAppStore } from '@/stores/app'
import {
  projectStatusLabel,
  roleLabel,
  shortMd,
  todayStr,
  toIsoWithLocalOffset
} from '@/utils/format'

const store = useAppStore()
const router = useRouter()

function formatLocalDate(d: Date): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

function getRangePreset(preset: 'lastweek' | 'lastmonth' | 'thismonth'): {
  start: string
  end: string
} {
  const now = new Date()
  if (preset === 'lastweek') {
    const dayOfWeek = now.getDay() || 7 // 1 (Mon) .. 7 (Sun)
    const thisMonday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - (dayOfWeek - 1))
    const lastMonday = new Date(thisMonday)
    lastMonday.setDate(thisMonday.getDate() - 7)
    const lastSunday = new Date(thisMonday)
    lastSunday.setDate(thisMonday.getDate() - 1)
    return {
      start: formatLocalDate(lastMonday),
      end: formatLocalDate(lastSunday)
    }
  }
  if (preset === 'lastmonth') {
    const first = new Date(now.getFullYear(), now.getMonth() - 1, 1)
    const last = new Date(now.getFullYear(), now.getMonth(), 0)
    return {
      start: formatLocalDate(first),
      end: formatLocalDate(last)
    }
  }
  const first = new Date(now.getFullYear(), now.getMonth(), 1)
  return {
    start: formatLocalDate(first),
    end: formatLocalDate(now)
  }
}

const initWeek = getRangePreset('lastweek')

const kind = ref<MeetingKind>('week')
const startDate = ref(initWeek.start)
const endDate = ref(initWeek.end)
const customTitle = ref('')
const scheduledAt = ref(`${todayStr()}T09:30`)
const place = ref('')
const attendees = ref<string[]>([])
const attendeeSearch = ref('')

const errors = reactive({
  range: '',
  attendees: ''
})

// Preview & Projects state
const previewLoading = ref(false)
const submitting = ref(false)
const autoPulledProjects = ref<MeetingProject[]>([])
const allProjects = ref<Project[]>([])
const manualProjectCache = reactive<Record<number, Project>>({})

// Pre-meeting project summaries state (Item 7: at most 1 summary per project)
const summariesLoading = ref(false)
const availableSummaries = ref<ProjectSummary[]>([])
const selectedSummaryByProject = reactive<Record<number, number>>({})
const summarySearch = ref('')

const manualAddedIds = ref<number[]>([])
const summaryAutoAddedIds = ref<number[]>([])
const manualExcludedIds = ref<number[]>([])
const customMinutes = reactive<Record<number, number>>({})
const selectedEventIdsByProject = reactive<Record<number, number[]>>({})
const eventCatalogByProject = reactive<Record<number, EventRemediationListItem[]>>({})
const eventPickerProjectId = ref<number | null>(null)
const eventPickerLoading = ref(false)
const eventPickerError = ref('')
const eventPickerDraft = ref<number[]>([])

function isEventProjectId(projectId: number, groupId: number | null, explicitKind?: string): boolean {
  if (explicitKind === 'events') return true
  const fromAll = allProjects.value.find((x) => x.id === projectId)
  if (fromAll?.group_kind === 'events') return true
  const fromAuto = autoPulledProjects.value.find((x) => x.id === projectId)
  if (fromAuto?.group_kind === 'events') return true
  const grp = groupId ? store.state.groups.find((g) => g.id === groupId) : null
  return grp?.kind === 'events'
}

const eventPickerRow = computed(() =>
  effectiveRows.value.find((r) => r.id === eventPickerProjectId.value) || null
)

const eventPickerItems = computed<EventRemediationListItem[]>(() => {
  const pid = eventPickerProjectId.value
  return pid ? eventCatalogByProject[pid] || [] : []
})

async function openEventPicker(projectId: number) {
  eventPickerProjectId.value = projectId
  eventPickerError.value = ''
  eventPickerDraft.value = [...(selectedEventIdsByProject[projectId] || [])]
  if (eventCatalogByProject[projectId]) return
  eventPickerLoading.value = true
  try {
    const list = await api.listProjectRemediations(projectId)
    eventCatalogByProject[projectId] = Array.isArray(list) ? list : []
  } catch (err) {
    eventPickerError.value = err instanceof Error ? err.message : '加载事件列表失败'
  } finally {
    eventPickerLoading.value = false
  }
}

function toggleEventPickerDraft(eventId: number) {
  const idx = eventPickerDraft.value.indexOf(eventId)
  if (idx >= 0) eventPickerDraft.value.splice(idx, 1)
  else eventPickerDraft.value.push(eventId)
}

function saveEventPickerSelection() {
  const pid = eventPickerProjectId.value
  if (!pid) return
  if (eventPickerDraft.value.length > 0) {
    selectedEventIdsByProject[pid] = Array.from(new Set(eventPickerDraft.value))
  } else {
    delete selectedEventIdsByProject[pid]
  }
  eventPickerProjectId.value = null
}

function clearEventSelectionFor(projectId: number) {
  delete selectedEventIdsByProject[projectId]
}

function cleanupSummaryAutoAdded(projectId?: number) {
  const targets =
    projectId !== undefined ? [projectId] : summaryAutoAddedIds.value.slice()
  const removed = new Set<number>()
  for (const pid of targets) {
    if (!selectedSummaryByProject[pid] && summaryAutoAddedIds.value.includes(pid)) {
      removed.add(pid)
    }
  }
  if (removed.size === 0) return
  summaryAutoAddedIds.value = summaryAutoAddedIds.value.filter((id) => !removed.has(id))
  manualAddedIds.value = manualAddedIds.value.filter((id) => !removed.has(id))
}

const minuteOptions = [5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60]

const autoGeneratedTitle = computed(() => {
  if (!startDate.value || !endDate.value) {
    return kind.value === 'month' ? '月度会议' : '周例会'
  }
  if (kind.value === 'month') {
    return `月度会议 ${startDate.value.slice(0, 7)}`
  }
  return `周例会 ${shortMd(startDate.value)}–${shortMd(endDate.value)}`
})

const isRangeValid = computed(() => {
  if (!startDate.value || !endDate.value) return false
  return startDate.value <= endDate.value
})

function switchKind(nextKind: MeetingKind) {
  if (kind.value === nextKind) return
  kind.value = nextKind
  const preset = getRangePreset(nextKind === 'week' ? 'lastweek' : 'lastmonth')
  startDate.value = preset.start
  endDate.value = preset.end
}

function applyPreset(preset: 'lastweek' | 'lastmonth' | 'thismonth') {
  if (preset === 'lastweek') kind.value = 'week'
  else if (preset === 'lastmonth') kind.value = 'month'
  const r = getRangePreset(preset)
  startDate.value = r.start
  endDate.value = r.end
}

// Attendee picker helpers (Item 8: non-admin excludes reserved admin)
const filteredPeople = computed(() => {
  const q = attendeeSearch.value.trim().toLowerCase()
  const list = store.selectableActivePeople.value
  if (!q) return list
  return list.filter((p) => {
    const rl = roleLabel(p.role).toLowerCase()
    return (
      p.name.toLowerCase().includes(q) ||
      p.id.toLowerCase().includes(q) ||
      rl.includes(q) ||
      (p.dept && p.dept.toLowerCase().includes(q))
    )
  })
})

const attendeePager = useClientPagination(filteredPeople, 12)

watch(attendeeSearch, () => {
  attendeePager.resetPage()
})

function isSelected(username: string): boolean {
  return attendees.value.includes(username)
}

function toggleAttendee(username: string) {
  const idx = attendees.value.indexOf(username)
  if (idx >= 0) {
    attendees.value.splice(idx, 1)
  } else {
    attendees.value.push(username)
  }
  if (attendees.value.length > 0) errors.attendees = ''
}

function selectAllPeople() {
  attendees.value = store.selectableActivePeople.value.map((p) => p.id)
  if (attendees.value.length > 0) errors.attendees = ''
}

function selectAllSre() {
  const sres = store.selectableActivePeople.value
    .filter((p) => p.role === 'sre')
    .map((p) => p.id)
  if (sres.length === 0) {
    store.toast('当前暂无启用的 SRE 账号', 'info')
    return
  }
  const merged = new Set([...attendees.value, ...sres])
  attendees.value = Array.from(merged)
  if (attendees.value.length > 0) errors.attendees = ''
}

function clearAttendees() {
  attendees.value = []
}

// Real-time preview fetching
let previewReqSeq = 0
async function fetchPreview() {
  if (!startDate.value || !endDate.value) {
    errors.range = '请选择周期起止日期'
    autoPulledProjects.value = []
    return
  }
  if (startDate.value > endDate.value) {
    errors.range = '开始日期不能晚于结束日期'
    autoPulledProjects.value = []
    return
  }
  errors.range = ''

  const seq = ++previewReqSeq
  previewLoading.value = true
  try {
    const res = await api.previewMeeting({
      kind: kind.value,
      start_date: startDate.value,
      end_date: endDate.value
    })
    if (seq !== previewReqSeq) return
    autoPulledProjects.value = Array.isArray(res?.projects) ? res.projects : []
  } catch (err) {
    if (seq !== previewReqSeq) return
    store.notifyError(err, '实时预览拉取失败')
  } finally {
    if (seq === previewReqSeq) {
      previewLoading.value = false
    }
  }
}

async function loadAllProjects() {
  try {
    const list = await api.listProjects('navigation')
    allProjects.value = Array.isArray(list) ? list : []
  } catch (err) {
    store.notifyError(err, '加载项目列表失败')
  }
}

let summariesReqSeq = 0
async function fetchAvailableSummaries() {
  if (!startDate.value || !endDate.value || startDate.value > endDate.value) {
    availableSummaries.value = []
    for (const k of Object.keys(selectedSummaryByProject)) {
      delete selectedSummaryByProject[Number(k)]
    }
    cleanupSummaryAutoAdded()
    return
  }
  const seq = ++summariesReqSeq
  summariesLoading.value = true
  try {
    const list = await api.listSummaries({
      start_date: startDate.value,
      end_date: endDate.value
    })
    if (seq !== summariesReqSeq) return
    const rows = Array.isArray(list) ? list : []
    availableSummaries.value = rows

    // Drop stale selections no longer returned for the new date range
    const validIds = new Set(rows.map((s) => s.id))
    for (const [pidStr, sid] of Object.entries(selectedSummaryByProject)) {
      if (!validIds.has(sid)) {
        delete selectedSummaryByProject[Number(pidStr)]
      }
    }
    cleanupSummaryAutoAdded()
  } catch {
    if (seq !== summariesReqSeq) return
    availableSummaries.value = []
  } finally {
    if (seq === summariesReqSeq) {
      summariesLoading.value = false
    }
  }
}

interface SummaryProjectGroup {
  projectId: number
  projectName: string
  items: ProjectSummary[]
}

const groupedSummaries = computed<SummaryProjectGroup[]>(() => {
  const q = summarySearch.value.trim().toLowerCase()
  const map = new Map<number, SummaryProjectGroup>()
  for (const s of availableSummaries.value) {
    if (q) {
      const hay = `${s.project_name || ''} ${s.progress || ''} ${s.risk || ''} ${s.plans || ''} ${s.start_date} ${s.end_date}`.toLowerCase()
      if (!hay.includes(q)) continue
    }
    let grp = map.get(s.project_id)
    if (!grp) {
      grp = {
        projectId: s.project_id,
        projectName:
          s.project_name ||
          allProjects.value.find((p) => p.id === s.project_id)?.name ||
          `项目 #${s.project_id}`,
        items: []
      }
      map.set(s.project_id, grp)
    }
    grp.items.push(s)
  }
  return Array.from(map.values())
})

const summaryGroupPager = useClientPagination(groupedSummaries, 5)
const summaryItemPager = useKeyedPagination(4)

watch(summarySearch, () => {
  summaryGroupPager.resetPage()
  summaryItemPager.reset()
})

watch([startDate, endDate], () => {
  summaryGroupPager.resetPage()
  summaryItemPager.reset()
  fetchAvailableSummaries()
})

const selectedSummaries = computed<ProjectSummary[]>(() => {
  const idSet = new Set(Object.values(selectedSummaryByProject))
  if (idSet.size === 0) return []
  return availableSummaries.value.filter((s) => idSet.has(s.id))
})

const selectedSummaryIds = computed<number[]>(() => selectedSummaries.value.map((s) => s.id))

async function ensureSummaryProjectInAgenda(projectId: number) {
  const inAgenda = effectiveRows.value.some((r) => r.id === projectId)
  if (inAgenda) return
  manualExcludedIds.value = manualExcludedIds.value.filter((id) => id !== projectId)
  if (!autoPulledProjects.value.some((p) => p.id === projectId)) {
    if (!manualAddedIds.value.includes(projectId)) {
      manualAddedIds.value.push(projectId)
      if (!summaryAutoAddedIds.value.includes(projectId)) {
        summaryAutoAddedIds.value.push(projectId)
      }
    }
    if (!manualProjectCache[projectId]) {
      const fromAll = allProjects.value.find((x) => x.id === projectId)
      if (fromAll) {
        manualProjectCache[projectId] = fromAll
      } else {
        try {
          const full = await api.getProject(projectId)
          manualProjectCache[projectId] = full
        } catch {
          // fallback if project detail cannot be loaded
        }
      }
    }
  }
}

async function toggleSummarySelection(s: ProjectSummary) {
  if (selectedSummaryByProject[s.project_id] === s.id) {
    delete selectedSummaryByProject[s.project_id]
    cleanupSummaryAutoAdded(s.project_id)
    return
  }
  selectedSummaryByProject[s.project_id] = s.id
  await ensureSummaryProjectInAgenda(s.project_id)
}

function clearSelectedSummaries() {
  for (const k of Object.keys(selectedSummaryByProject)) {
    delete selectedSummaryByProject[Number(k)]
  }
  cleanupSummaryAutoAdded()
}

watch([kind, startDate, endDate], () => {
  manualExcludedIds.value = []
  for (const k of Object.keys(customMinutes)) {
    delete customMinutes[Number(k)]
  }
  previewPager.resetPage()
  fetchPreview()
})

let offSync: (() => void) | null = null

onMounted(() => {
  // Default select current user if active and activated
  if (store.state.user?.active && store.state.user.role !== 'pending') {
    attendees.value = [store.state.user.id]
  }
  loadAllProjects()
  fetchPreview()
  fetchAvailableSummaries()
  offSync = store.onLiveSync((ev) => {
    if (ev.kind === 'summary') {
      void fetchAvailableSummaries()
    }
  })
})

onBeforeUnmount(() => {
  ++previewReqSeq
  ++summariesReqSeq
  if (offSync) offSync()
})

function emptyStats(): StatsSummary {
  return { total: 0, open: 0, done: 0, overdue: 0, blocked: 0 }
}

const previewEventProjectId = ref<number | null>(null)
const previewEventProject = computed(() => autoPulledProjects.value.find(p => p.id === previewEventProjectId.value))

interface PreviewRow {
  id: number
  name: string
  group_id: number | null
  isEventProject: boolean
  autoEventCount: number
  selectedEventIds: number[]
  reporter: string
  stats: StatsSummary
  submitted: boolean
  minutes: number
  eventReason?: string
  isManual: boolean
}

const effectiveRows = computed<PreviewRow[]>(() => {
  const excludedSet = new Set(manualExcludedIds.value)
  const rows: PreviewRow[] = []
  const seen = new Set<number>()

  for (const p of autoPulledProjects.value) {
    if (excludedSet.has(p.id)) continue
    seen.add(p.id)
    const isEv = isEventProjectId(p.id, p.group_id, p.group_kind)
    rows.push({
      id: p.id,
      name: p.name,
      group_id: p.group_id,
      isEventProject: isEv,
      autoEventCount: p.meeting_events?.length ?? 0,
      selectedEventIds: selectedEventIdsByProject[p.id] || [],
      reporter: p.reporter,
      stats: p.stats || emptyStats(),
      submitted: Boolean(p.report?.submitted),
      minutes: customMinutes[p.id] ?? p.minutes ?? 5,
      eventReason: p.meeting_events?.length
        ? p.meeting_events.length + ' 起事件 · ' + [...new Set(p.meeting_events.flatMap(e => e.reasons))].join('、')
        : '',
      isManual: false
    })
  }

  for (const pid of manualAddedIds.value) {
    if (seen.has(pid) || excludedSet.has(pid)) continue
    const base = manualProjectCache[pid] || allProjects.value.find((x) => x.id === pid)
    if (base) {
      seen.add(pid)
      rows.push({
        id: base.id,
        name: base.name,
        group_id: base.group_id,
        isEventProject: isEventProjectId(base.id, base.group_id, base.group_kind),
        autoEventCount: 0,
        selectedEventIds: selectedEventIdsByProject[base.id] || [],
        reporter: base.reporter,
        stats: base.stats || emptyStats(),
        submitted: Boolean(selectedSummaryByProject[base.id]),
        minutes: customMinutes[base.id] ?? 5,
        isManual: true
      })
      continue
    }
    const matchedSummary = availableSummaries.value.find((s) => s.project_id === pid)
    if (matchedSummary) {
      seen.add(pid)
      rows.push({
        id: pid,
        name: matchedSummary.project_name || `项目 #${pid}`,
        group_id: null,
        isEventProject: false,
        autoEventCount: 0,
        selectedEventIds: [],
        reporter: '',
        stats: emptyStats(),
        submitted: true,
        minutes: customMinutes[pid] ?? 5,
        isManual: true
      })
    }
  }

  return rows
})

const previewSummary = computed(() => {
  let total = 0
  let overdue = 0
  let blocked = 0
  let totalMinutes = 0
  for (const r of effectiveRows.value) {
    total += r.stats.total
    overdue += r.stats.overdue
    blocked += r.stats.blocked
    totalMinutes += r.minutes
  }
  return {
    projectCount: effectiveRows.value.length,
    total,
    overdue,
    blocked,
    totalMinutes
  }
})

interface UnpulledItem {
  project: Project
  reason: string
  wasExcluded: boolean
}

const unpulledActiveProjects = computed<UnpulledItem[]>(() => {
  const inAgenda = new Set(effectiveRows.value.map((r) => r.id))
  const excludedSet = new Set(manualExcludedIds.value)
  return allProjects.value
    .filter((p) => p.status === 'active' && !inAgenda.has(p.id))
    .map((p) => ({
      project: p,
      wasExcluded: excludedSet.has(p.id),
      reason: excludedSet.has(p.id) ? '已从本场议程手动排除' : '本期无匹配事件、待办或汇报'
    }))
})

const unpulledArchivedProjects = computed<UnpulledItem[]>(() => {
  const inAgenda = new Set(effectiveRows.value.map((r) => r.id))
  const statusOrder: Record<string, number> = { not_started: 0, paused: 1, completed: 2 }
  return allProjects.value
    .filter((p) => p.status !== 'active' && !inAgenda.has(p.id))
    .slice()
    .sort((a, b) => (statusOrder[a.status] ?? 9) - (statusOrder[b.status] ?? 9) || a.id - b.id)
    .map((p) => ({
      project: p,
      wasExcluded: false,
      reason: `状态为「${projectStatusLabel(p.status)}」，不自动拉入`
    }))
})

const showArchivedUnpulled = ref(false)

const previewPager = useClientPagination(effectiveRows, 10)
const unpulledActivePager = useClientPagination(unpulledActiveProjects, 8)
const unpulledArchivedPager = useClientPagination(unpulledArchivedProjects, 8)

watch(showArchivedUnpulled, (open) => {
  if (open) unpulledArchivedPager.resetPage()
})

function clampMinutes(val: number): number {
  const rounded = Math.round((Number(val) || 5) / 5) * 5
  return Math.max(5, Math.min(60, rounded))
}

function setRowMinutes(projectId: number, raw: number) {
  customMinutes[projectId] = clampMinutes(raw)
}

function excludeRow(row: PreviewRow) {
  manualAddedIds.value = manualAddedIds.value.filter((id) => id !== row.id)
  summaryAutoAddedIds.value = summaryAutoAddedIds.value.filter((id) => id !== row.id)
  if (autoPulledProjects.value.some((p) => p.id === row.id)) {
    if (!manualExcludedIds.value.includes(row.id)) {
      manualExcludedIds.value.push(row.id)
    }
  }
  if (selectedSummaryByProject[row.id]) {
    delete selectedSummaryByProject[row.id]
    store.toast(`已移出「${row.name}」并取消其会前总结代入`, 'info')
  }
}

async function includeProject(project: Project) {
  manualExcludedIds.value = manualExcludedIds.value.filter((id) => id !== project.id)
  summaryAutoAddedIds.value = summaryAutoAddedIds.value.filter((id) => id !== project.id)
  if (!autoPulledProjects.value.some((p) => p.id === project.id)) {
    if (!manualAddedIds.value.includes(project.id)) {
      manualAddedIds.value.push(project.id)
    }
    if (!manualProjectCache[project.id]) {
      try {
        const full = await api.getProject(project.id)
        manualProjectCache[project.id] = full
      } catch {
        // fallback to list item
      }
    }
  }
}

const hasAgendaCustomization = computed(() => {
  if (manualAddedIds.value.length > 0 || manualExcludedIds.value.length > 0) return true
  if (effectiveRows.value.some((r) => r.selectedEventIds.length > 0)) return true
  return effectiveRows.value.some((r) => customMinutes[r.id] !== undefined && customMinutes[r.id] !== 5)
})

async function handleSubmit() {
  if (submitting.value || previewLoading.value || summariesLoading.value) return
  if (!store.canCreateMeeting.value) {
    store.toast('当前账号暂无创建会议权限', 'error')
    return
  }
  errors.range = ''
  errors.attendees = ''

  if (!startDate.value || !endDate.value) {
    errors.range = '请选择周期起止日期'
  } else if (startDate.value > endDate.value) {
    errors.range = '开始日期不能晚于结束日期'
  }

  const dedupAttendees = Array.from(new Set(attendees.value.filter(Boolean)))
  if (dedupAttendees.length === 0) {
    errors.attendees = '请至少选择 1 名参会人'
  }

  if (errors.range || errors.attendees) {
    return
  }

  const isoScheduled = toIsoWithLocalOffset(scheduledAt.value)
  const finalTitle = customTitle.value.trim() || autoGeneratedTitle.value
  const summaryIds = selectedSummaryIds.value

  submitting.value = true
  try {
    const created = await api.createMeeting({
      kind: kind.value,
      start_date: startDate.value,
      end_date: endDate.value,
      scheduled_at: isoScheduled,
      place: place.value.trim(),
      attendees: dedupAttendees,
      title: finalTitle,
      ...(summaryIds.length > 0 ? { summary_ids: summaryIds } : {})
    })

    if (hasAgendaCustomization.value) {
      const items = effectiveRows.value.map((r) => ({
        project_id: r.id,
        minutes: clampMinutes(r.minutes),
        ...(r.selectedEventIds.length > 0 ? { event_ids: r.selectedEventIds } : {})
      }))
      const itemIds = new Set(items.map((it) => it.project_id))
      const excludedIds = Array.from(new Set(manualExcludedIds.value)).filter((id) => !itemIds.has(id))

      try {
        await api.updateAgenda(created.id, {
          version: created.version,
          items,
          excluded_ids: excludedIds
        })
      } catch (agendaErr) {
        store.emitLiveSync('meeting', { meetingId: created.id })
        store.notifyError(agendaErr, '会议已创建，但自定义议程未保存成功，请在会议预览页继续调整')
        await router.push(`/meetings/${created.id}`)
        return
      }
    }

    store.emitLiveSync('meeting', { meetingId: created.id })
    store.toast(`已创建会议，共 ${effectiveRows.value.length} 个议程项目`, 'success')
    await router.push(`/meetings/${created.id}`)
  } catch (err) {
    store.notifyError(err, '创建会议失败')
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div>
    <div class="page-hd">
      <div>
        <div class="t-sm t-3 mb-2">
          <RouterLink to="/meetings">会议中心</RouterLink>
          <span> / </span>
          <span>创建会议</span>
        </div>
        <h1 class="t-h1">创建会议</h1>
      </div>
    </div>

    <div class="create-wrap">
      <!-- 左侧表单栏 -->
      <form class="form-col panel" @submit.prevent="handleSubmit">
        <div class="form-item">
          <label class="form-label">会议类型<span class="req">*</span></label>
          <div class="kind-choice">
            <button
              type="button"
              class="kind-btn"
              :class="{ active: kind === 'week' }"
              @click="switchKind('week')"
            >
              周例会
            </button>
            <button
              type="button"
              class="kind-btn"
              :class="{ active: kind === 'month' }"
              @click="switchKind('month')"
            >
              月度会议
            </button>
          </div>
        </div>

        <div class="form-item">
          <label class="form-label">时间范围<span class="req">*</span></label>
          <div class="flex gap-2 items-center">
            <ConfirmedDateTime
              v-model="startDate"
              type="date"
              class="input"
              :class="{ 'input-error': Boolean(errors.range) }"
              aria-label="开始日期"
            />
            <span class="t-3">~</span>
            <ConfirmedDateTime
              v-model="endDate"
              type="date"
              class="input"
              :class="{ 'input-error': Boolean(errors.range) }"
              aria-label="结束日期"
            />
          </div>
          <div class="quick-btns">
            <span class="t-xs t-3">快捷范围：</span>
            <button type="button" class="btn btn-sm" @click="applyPreset('lastweek')">上一周</button>
            <button type="button" class="btn btn-sm" @click="applyPreset('lastmonth')">上一月</button>
            <button type="button" class="btn btn-sm" @click="applyPreset('thismonth')">本月</button>
          </div>
          <div class="form-tip">按所选周期统计待办和事件。往期事件如本期有整改进展或仍有逾期待办，也会计入。</div>
          <div class="form-error" :class="{ show: Boolean(errors.range) }">{{ errors.range }}</div>
        </div>

        <!-- 代入会前项目总结（选填） -->
        <div class="form-item summary-import-box">
          <div class="flex items-center justify-between mb-2" style="flex-wrap: wrap; gap: 6px">
            <label class="form-label" style="margin-bottom: 0">
              代入会前项目总结（选填）
              <span v-if="selectedSummaryIds.length > 0" class="t-xs t-3" style="margin-left: 6px">
                已选 <b class="t-num t-primary">{{ selectedSummaryIds.length }}</b> 份
              </span>
            </label>
            <button
              v-if="selectedSummaryIds.length > 0"
              type="button"
              class="btn btn-sm"
              @click="clearSelectedSummaries"
            >
              清空已选
            </button>
          </div>

          <div class="form-tip" style="margin-top: 0; margin-bottom: 8px">
            每个项目最多选 1 份，选中后自动加入议程。建会时复制总结，会中修改不影响原总结和其他会议。
          </div>

          <div v-if="!isRangeValid" class="t-xs t-3">请先选择有效的统计周期</div>
          <div v-else-if="summariesLoading" class="t-xs t-3">正在查找与本期有重叠的项目总结…</div>
          <div v-else-if="availableSummaries.length === 0" class="t-xs t-3">
            本期暂无可代入的项目总结
          </div>
          <template v-else>
            <input
              v-if="availableSummaries.length > 4"
              v-model="summarySearch"
              type="search"
              class="input mb-2"
              placeholder="筛选项目名或总结内容…"
            />

            <div class="summary-picker-list">
              <div
                v-for="grp in summaryGroupPager.items.value"
                :key="grp.projectId"
                class="summary-proj-group"
              >
                <div class="summary-proj-hd">
                  <span class="t-sm t-1" style="font-weight: 500">{{ grp.projectName }}</span>
                  <span class="t-xs t-3">
                    {{
                      selectedSummaryByProject[grp.projectId]
                        ? '已选 1 份'
                        : `可选 ${grp.items.length} 份`
                    }}
                  </span>
                </div>
                <div class="summary-opt-list">
                  <button
                    v-for="s in summaryItemPager.slice(grp.projectId, grp.items)"
                    :key="s.id"
                    type="button"
                    class="summary-opt-item"
                    :class="{ checked: selectedSummaryByProject[grp.projectId] === s.id }"
                    @click="toggleSummarySelection(s)"
                  >
                    <div class="summary-opt-top">
                      <span class="summary-radio-dot" :class="{ checked: selectedSummaryByProject[grp.projectId] === s.id }" />
                      <span class="t-num t-xs t-1" style="font-weight: 500">
                        {{ s.start_date }} ~ {{ s.end_date }}
                      </span>
                    </div>
                    <div v-if="s.progress" class="summary-opt-snippet t-xs t-2">
                      进展：{{ s.progress }}
                    </div>
                    <div v-if="s.risk" class="summary-opt-snippet t-xs t-error">
                      风险：{{ s.risk }}
                    </div>
                    <div v-if="s.plans" class="summary-opt-snippet t-xs t-2">
                      后续计划：{{ s.plans }}
                    </div>
                  </button>
                </div>
                <CompactPagination
                  v-if="grp.items.length > 4"
                  :page="summaryItemPager.getPage(grp.projectId, grp.items.length)"
                  :page-size="4"
                  :total="grp.items.length"
                  unit="份"
                  compact
                  @update:page="(pg) => summaryItemPager.setPage(grp.projectId, pg, grp.items.length)"
                />
              </div>
              <div v-if="groupedSummaries.length === 0" class="t-xs t-3" style="padding: 6px">
                没有匹配的项目总结
              </div>
            </div>

            <CompactPagination
              v-model:page="summaryGroupPager.page.value"
              :page-size="summaryGroupPager.pageSize.value"
              :total="summaryGroupPager.total.value"
              unit="个项目"
              compact
            />

            <div v-if="selectedSummaries.length > 0" class="summary-selected-preview mt-2">
              <div class="t-xs t-2 mb-1" style="font-weight: 500">
                已选代入预览（共 {{ selectedSummaries.length }} 个项目）：
              </div>
              <div
                v-for="sel in selectedSummaries"
                :key="sel.id"
                class="summary-preview-item t-xs t-3"
              >
                <div class="summary-preview-line">
                  <b class="t-1">{{ sel.project_name || `项目 #${sel.project_id}` }}</b>
                  <span class="t-num">（{{ sel.start_date }}~{{ sel.end_date }}）</span>
                  <span v-if="!sel.progress && !sel.risk && !sel.plans">：—</span>
                </div>
                <div v-if="sel.progress" class="summary-opt-snippet t-xs t-2">
                  进展：{{ sel.progress }}
                </div>
                <div v-if="sel.risk" class="summary-opt-snippet t-xs t-error">
                  风险：{{ sel.risk }}
                </div>
                <div v-if="sel.plans" class="summary-opt-snippet t-xs t-2">
                  后续计划：{{ sel.plans }}
                </div>
              </div>
            </div>
          </template>
        </div>

        <div class="form-item">
          <label class="form-label">会议标题</label>
          <input
            v-model="customTitle"
            type="text"
            class="input"
            maxlength="100"
            :placeholder="`留空自动生成：${autoGeneratedTitle}`"
          />
        </div>

        <div class="form-item">
          <label class="form-label">会议时间</label>
          <ConfirmedDateTime v-model="scheduledAt" type="datetime-local" class="input" />
        </div>

        <div class="form-item">
          <label class="form-label">会议地点</label>
          <input
            v-model="place"
            type="text"
            class="input"
            maxlength="50"
            placeholder="如：会议室 A / 腾讯会议线上"
          />
        </div>

        <div class="form-item">
          <div class="flex items-center justify-between mb-2">
            <label class="form-label" style="margin-bottom: 0">
              参会人<span class="req">*</span>
              <span class="t-xs t-3" style="margin-left: 6px">
                已选 <b class="t-num t-primary">{{ attendees.length }}</b> 人
              </span>
            </label>
            <div class="flex gap-1">
              <button type="button" class="btn btn-sm" @click="selectAllSre">全选 SRE</button>
              <button type="button" class="btn btn-sm" @click="selectAllPeople">全选</button>
              <button
                v-if="attendees.length > 0"
                type="button"
                class="btn btn-sm"
                @click="clearAttendees"
              >
                清空
              </button>
            </div>
          </div>

          <input
            v-model="attendeeSearch"
            type="search"
            class="input mb-2"
            placeholder="搜索姓名、账号或角色…"
          />

          <div class="person-picker-list">
            <label
              v-for="p in attendeePager.items.value"
              :key="p.id"
              class="person-check"
              :class="{ checked: isSelected(p.id) }"
            >
              <input
                type="checkbox"
                :checked="isSelected(p.id)"
                @change="toggleAttendee(p.id)"
              />
              <span class="ellipsis" :title="`${p.name} (${p.id}) · ${roleLabel(p.role)}`">
                {{ p.name }}
                <span class="t-xs t-3">{{ p.role === 'sre' ? '·SRE' : '' }}</span>
              </span>
            </label>
            <div v-if="filteredPeople.length === 0" class="t-xs t-3" style="grid-column: 1 / -1; padding: 8px">
              未找到匹配的启用人员
            </div>
          </div>

          <CompactPagination
            v-model:page="attendeePager.page.value"
            :page-size="attendeePager.pageSize.value"
            :total="attendeePager.total.value"
            unit="人"
            compact
          />

          <div class="form-error" :class="{ show: Boolean(errors.attendees) }">
            {{ errors.attendees }}
          </div>
        </div>

        <div class="footer-line">
          <button type="button" class="btn" @click="router.push('/meetings')">取消</button>
          <button
            type="submit"
            class="btn btn-primary"
            :disabled="submitting || previewLoading || summariesLoading || !store.canCreateMeeting.value"
          >
            {{ submitting ? '创建中…' : previewLoading || summariesLoading ? '加载预览中…' : '创建并生成议程' }}
          </button>
        </div>
      </form>

      <!-- 右侧实时拉取预览栏 -->
      <div class="prev-col">
        <div class="panel">
          <div class="card-hd">
            <div>
              <h3>拉取预览</h3>
              <div class="t-xs t-3 mt-1">
                预计总时长 <b class="t-num t-1">{{ previewSummary.totalMinutes }}</b> 分钟
              </div>
            </div>
            <span v-if="previewLoading" class="tag tag-processing">计算中…</span>
            <span v-else-if="isRangeValid" class="tag tag-default">
              {{ startDate }} ~ {{ endDate }}
            </span>
          </div>

          <div v-if="!isRangeValid" class="alert-warn mb-3">
            开始日期不能晚于结束日期。
          </div>

          <template v-else>
            <!-- 汇总指标卡 -->
            <div class="sum-grid">
              <div class="sum-box">
                <div class="sum-num">{{ previewSummary.projectCount }}</div>
                <div class="sum-lbl">议程项目数</div>
              </div>
              <div class="sum-box">
                <div class="sum-num">{{ previewSummary.total }}</div>
                <div class="sum-lbl">拉取待办数</div>
              </div>
              <div class="sum-box">
                <div class="sum-num" :class="{ warn: previewSummary.overdue > 0 }">
                  {{ previewSummary.overdue }}
                </div>
                <div class="sum-lbl">其中逾期</div>
              </div>
              <div class="sum-box">
                <div class="sum-num" :class="{ block: previewSummary.blocked > 0 }">
                  {{ previewSummary.blocked }}
                </div>
                <div class="sum-lbl">其中阻塞</div>
              </div>
            </div>

            <div v-if="!previewLoading && effectiveRows.length === 0" class="alert-warn mb-3">
              可创建空议程，也可从下方添加项目。
            </div>

            <!-- 拟入议程项目明细表 -->
            <div class="table-wrap">
              <ResponsiveTable :stack-below="590" class="prev-tbl">
                <thead>
                  <tr>
                    <th data-full class="col-proj">项目名称</th>
                    <th style="width: 5.5em">汇报人</th>
                    <th style="width: 3.8em; text-align: right">待办</th>
                    <th style="width: 3.6em; text-align: right">逾期</th>
                    <th style="width: 3.6em; text-align: right">阻塞</th>
                    <th style="width: 5.4em">状态</th>
                    <th style="width: 6.2em">用时</th>
                    <th class="col-op" style="width: 4em">操作</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-if="effectiveRows.length === 0">
                    <td colspan="8">
                      <div class="empty" style="padding: var(--sp-6)">
                        <p style="margin-bottom: 0">暂无议程项目，可从下方手动加入</p>
                      </div>
                    </td>
                  </tr>
                  <tr v-for="row in previewPager.items.value" :key="row.id">
                    <td>
                      <div class="flex items-center gap-2" style="flex-wrap: wrap">
                        <span class="t-1 proj-name-cell">{{ row.name }}</span>
                        <span v-if="row.isManual" class="tag tag-processing">手动加入</span>
                      </div>
                      <div class="t-xs t-3">{{ store.groupName(row.group_id) }}</div>
                      <div v-if="row.isEventProject || row.eventReason" class="flex items-center gap-2 flex-wrap mt-1">
                        <button
                          v-if="row.eventReason && row.selectedEventIds.length === 0"
                          type="button"
                          class="btn btn-sm"
                          @click="previewEventProjectId = row.id"
                        >
                          {{ row.eventReason }}
                        </button>
                        <button
                          v-if="row.isEventProject"
                          type="button"
                          class="btn btn-sm"
                          :class="{ 'btn-primary': row.selectedEventIds.length > 0 }"
                          @click="openEventPicker(row.id)"
                        >
                          {{
                            row.selectedEventIds.length > 0
                              ? `已指定 ${row.selectedEventIds.length} 起事件 · 修改`
                              : '指定拉取事件'
                          }}
                        </button>
                        <button
                          v-if="row.selectedEventIds.length > 0"
                          type="button"
                          class="btn btn-sm"
                          @click="clearEventSelectionFor(row.id)"
                        >
                          恢复全部
                        </button>
                      </div>
                    </td>
                    <td class="t-2">{{ store.personName(row.reporter) }}</td>
                    <td class="t-num" style="text-align: right">{{ row.stats.total }}</td>
                    <td
                      class="t-num"
                      :style="{
                        textAlign: 'right',
                        color: row.stats.overdue > 0 ? 'var(--error)' : 'inherit',
                        fontWeight: row.stats.overdue > 0 ? '600' : '400'
                      }"
                    >
                      {{ row.stats.overdue }}
                    </td>
                    <td
                      class="t-num"
                      :style="{
                        textAlign: 'right',
                        color: row.stats.blocked > 0 ? 'var(--warning-text)' : 'inherit'
                      }"
                    >
                      {{ row.stats.blocked }}
                    </td>
                    <td>
                      <span v-if="row.submitted" class="tag tag-success">已就绪</span>
                      <span v-else class="tag tag-default">未提交</span>
                    </td>
                    <td>
                      <select
                        class="select prev-min-select"
                        :value="row.minutes"
                        @change="setRowMinutes(row.id, Number(($event.target as HTMLSelectElement).value))"
                      >
                        <option v-for="m in minuteOptions" :key="m" :value="m">{{ m }} 分钟</option>
                      </select>
                    </td>
                    <td class="col-op">
                      <a
                        class="link link-danger"
                        style="margin-right: 0"
                        @click.prevent="excludeRow(row)"
                      >
                        排除
                      </a>
                    </td>
                  </tr>
                </tbody>
              </ResponsiveTable>
            </div>

            <CompactPagination
              v-model:page="previewPager.page.value"
              v-model:page-size="previewPager.pageSize.value"
              :total="previewPager.total.value"
              :page-sizes="[10, 20, 50]"
              unit="个项目"
              compact
            />

            <!-- 未自动拉取 / 已排除的进行中项目 -->
            <div class="notp-section">
              <div class="flex items-center justify-between mb-2">
                <span class="t-sm t-1" style="font-weight: 600">
                  未进入议程的进行中项目（{{ unpulledActiveProjects.length }}）
                </span>
              </div>

              <div v-if="unpulledActiveProjects.length === 0" class="t-xs t-3" style="padding: 6px 0">
                进行中项目已全部在议程内
              </div>

              <div v-else class="notp-list">
                <div v-for="item in unpulledActivePager.items.value" :key="item.project.id" class="notp-row">
                  <div class="flex-1" style="min-width: 0">
                    <span class="t-sm t-1">{{ item.project.name }}</span>
                    <span class="t-xs t-3" style="margin-left: 8px">
                      汇报人：{{ store.personName(item.project.reporter) }}
                    </span>
                  </div>
                  <span
                    class="tag"
                    :class="item.wasExcluded ? 'tag-warning' : 'tag-default'"
                  >
                    {{ item.reason }}
                  </span>
                  <button
                    type="button"
                    class="btn btn-sm"
                    @click="includeProject(item.project)"
                  >
                    + 手动加入
                  </button>
                </div>
                <CompactPagination
                  v-model:page="unpulledActivePager.page.value"
                  :page-size="unpulledActivePager.pageSize.value"
                  :total="unpulledActivePager.total.value"
                  unit="个"
                  compact
                />
              </div>

              <!-- 非进行中项目（未开始/已完成/暂缓）折叠提示 -->
              <div v-if="unpulledArchivedProjects.length > 0" class="mt-3">
                <button
                  type="button"
                  class="btn btn-text btn-sm"
                  style="padding-left: 0"
                  @click="showArchivedUnpulled = !showArchivedUnpulled"
                >
                  {{ showArchivedUnpulled ? '▾ 收起' : '▸ 展开' }}非进行中项目（{{ unpulledArchivedProjects.length }}）
                </button>
                <div v-if="showArchivedUnpulled" class="notp-list mt-2">
                  <div v-for="item in unpulledArchivedPager.items.value" :key="item.project.id" class="notp-row">
                    <div class="flex-1" style="min-width: 0">
                      <span class="t-sm t-2">{{ item.project.name }}</span>
                    </div>
                    <span class="t-xs t-3">{{ item.reason }}</span>
                    <button
                      type="button"
                      class="btn btn-sm"
                      @click="includeProject(item.project)"
                    >
                      + 手动加入
                    </button>
                  </div>
                  <CompactPagination
                    v-model:page="unpulledArchivedPager.page.value"
                    :page-size="unpulledArchivedPager.pageSize.value"
                    :total="unpulledArchivedPager.total.value"
                    unit="个"
                    compact
                  />
                </div>
              </div>
            </div>
          </template>
        </div>
      </div>
    </div>
  </div>
  <AppModal :open="Boolean(previewEventProject)" :title="previewEventProject?.name || '事件明细'" width="820px" @close="previewEventProjectId = null">
    <MeetingEventList v-if="previewEventProject" :key="previewEventProject.id" :events="previewEventProject.meeting_events" />
  </AppModal>

  <AppModal
    :open="Boolean(eventPickerProjectId)"
    :title="`指定本场拉取的事件 · ${eventPickerRow?.name || ''}`"
    width="760px"
    @close="eventPickerProjectId = null"
  >
    <div class="t-xs t-2 mb-3">
      勾选本次会议需要过会的单起或多起事件；若不勾选任何事件，将按统计周期自动拉取全部符合条件的事件。
    </div>
    <div v-if="eventPickerLoading" class="t-sm t-3" style="padding: 16px 0">正在加载项目事件列表…</div>
    <div v-else-if="eventPickerError" class="t-sm t-error" style="padding: 12px 0">{{ eventPickerError }}</div>
    <div v-else-if="eventPickerItems.length === 0" class="t-sm t-3" style="padding: 12px 0">
      该事件专项下暂无事件记录
    </div>
    <div v-else class="ev-picker-list">
      <label
        v-for="ev in eventPickerItems"
        :key="ev.id"
        class="ev-picker-item"
        :class="{ checked: eventPickerDraft.includes(ev.id) }"
      >
        <input
          type="checkbox"
          :checked="eventPickerDraft.includes(ev.id)"
          @change="toggleEventPickerDraft(ev.id)"
        />
        <div class="ev-picker-body">
          <div class="flex items-center gap-2 flex-wrap">
            <span v-if="ev.level" class="tag tag-warning">{{ ev.level }}</span>
            <span v-if="ev.jira_key" class="tag tag-processing t-num">{{ ev.jira_key }}</span>
            <b class="t-sm t-1">{{ ev.title }}</b>
          </div>
          <div class="t-xs t-3 mt-1">
            负责人：{{ ev.owner_name || '待指派' }} · 整改待办 {{ ev.done }}/{{ ev.total }}
            <template v-if="ev.occurred_at"> · 发生于 {{ ev.occurred_at.slice(0, 16).replace('T', ' ') }}</template>
          </div>
        </div>
      </label>
    </div>
    <template #footer>
      <div class="flex items-center justify-between" style="width: 100%">
        <span class="t-xs t-2">
          {{ eventPickerDraft.length > 0 ? `已选 ${eventPickerDraft.length} 起指定事件` : '未指定（按周期自动拉取全部）' }}
        </span>
        <div class="flex items-center gap-2">
          <button
            v-if="eventPickerDraft.length > 0"
            type="button"
            class="btn btn-sm"
            @click="eventPickerDraft = []"
          >
            清空（恢复自动拉取全部）
          </button>
          <button type="button" class="btn btn-sm" @click="eventPickerProjectId = null">取消</button>
          <button type="button" class="btn btn-sm btn-primary" @click="saveEventPickerSelection">
            确认选择
          </button>
        </div>
      </div>
    </template>
  </AppModal>
</template>

<style scoped>
.create-wrap {
  display: flex;
  gap: var(--sp-5);
  align-items: flex-start;
}

.form-col {
  width: clamp(430px, 32vw, 600px);
  flex-shrink: 0;
}

.prev-col {
  flex: 1;
  min-width: 0;
}

@media (max-width: 1100px) {
  .create-wrap {
    flex-direction: column;
  }
  .form-col,
  .prev-col {
    width: 100%;
  }
}

.kind-choice {
  display: flex;
  gap: var(--sp-2);
}

.kind-btn {
  flex: 1;
  min-height: var(--ctl-lg);
  height: auto;
  padding: 0.25em var(--sp-3);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  color: var(--text-2);
  font-size: var(--fs-body);
  cursor: pointer;
  transition: 0.15s;
}

.kind-btn:hover {
  border-color: var(--primary-border);
  color: var(--primary);
}

.kind-btn.active {
  border-color: var(--primary);
  background: var(--primary-bg);
  color: var(--primary);
  font-weight: 600;
}

.quick-btns {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin-top: var(--sp-2);
}

.footer-line {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-2);
  margin-top: var(--sp-6);
  padding-top: var(--sp-4);
  border-top: 1px solid var(--border-2);
}

.sum-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: var(--sp-3);
  margin-bottom: var(--sp-4);
}

.sum-box {
  background: var(--bg-page);
  border-radius: var(--radius);
  padding: var(--sp-3) var(--sp-4);
}

.sum-num {
  font-size: var(--fs-kpi);
  font-weight: 700;
  font-family: var(--font-num);
  color: var(--primary);
  line-height: 1.2;
}

.sum-num.warn {
  color: var(--error);
}

.sum-num.block {
  color: var(--warning-text);
}

.sum-lbl {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: 2px;
}

.prev-tbl th,
.prev-tbl td {
  padding: var(--sp-2) var(--sp-2);
}

.prev-tbl td {
  font-size: var(--fs-sm);
}

.prev-tbl .col-proj {
  min-width: 10em;
}

.proj-name-cell {
  font-weight: 500;
  word-break: break-word;
}

.prev-min-select {
  min-height: var(--ctl-sm);
  height: auto;
  padding: 0.15em 6px;
  font-size: var(--fs-xs);
  width: clamp(72px, 5.6em, 102px);
}

.alert-warn {
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-3);
  font-size: var(--fs-sm);
}

.notp-section {
  border-top: 1px dashed var(--border);
  margin-top: var(--sp-4);
  padding-top: var(--sp-4);
}

.notp-list {
  display: flex;
  flex-direction: column;
}

.notp-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2) var(--sp-3);
  padding: var(--sp-2) 0;
  border-bottom: 1px solid var(--border-2);
}

.notp-row:last-child {
  border-bottom: none;
}

.mt-1 {
  margin-top: 2px;
}

.summary-import-box {
  background: var(--bg-page);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: var(--sp-3);
}

.summary-picker-list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.summary-proj-group {
  background: var(--bg-card);
  border: 1px solid var(--border-2);
  border-radius: var(--radius-sm);
  padding: var(--sp-2);
}

.summary-proj-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}

.summary-opt-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.summary-opt-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  text-align: left;
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.summary-opt-item:hover {
  border-color: var(--primary-border);
  background: var(--bg-hover);
}

.summary-opt-item.checked {
  border-color: var(--primary);
  background: var(--primary-bg);
}

.summary-opt-top {
  display: flex;
  align-items: center;
  gap: 6px;
}

.summary-radio-dot {
  width: 0.85em;
  height: 0.85em;
  border-radius: var(--radius-full);
  border: 1.5px solid var(--border);
  flex-shrink: 0;
  background: var(--bg-card);
}

.summary-radio-dot.checked {
  border-color: var(--primary);
  background: var(--primary);
  box-shadow: inset 0 0 0 2px var(--bg-card);
}

.summary-opt-snippet {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 1;
  overflow: hidden;
  word-break: break-word;
}

.summary-selected-preview {
  background: var(--bg-card);
  border: 1px dashed var(--primary-border);
  border-radius: var(--radius-sm);
  padding: 6px 8px;
}

.summary-preview-item + .summary-preview-item {
  margin-top: 4px;
  padding-top: 4px;
  border-top: 1px dashed var(--border-2);
}

.summary-preview-line {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  line-height: 1.5;
}

.ev-picker-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 52vh;
  overflow-y: auto;
}

.ev-picker-item {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}

.ev-picker-item:hover,
.ev-picker-item.checked {
  border-color: var(--primary);
  background: var(--primary-bg);
}

.ev-picker-body {
  flex: 1;
  min-width: 0;
}
</style>
