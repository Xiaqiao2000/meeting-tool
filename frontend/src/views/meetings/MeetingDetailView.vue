<script setup lang="ts">
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  onBeforeRouteLeave,
  onBeforeRouteUpdate,
  RouterLink,
  useRoute,
  useRouter
} from 'vue-router'
import DeleteMeetingModal from './DeleteMeetingModal.vue'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import { api, ApiError } from '@/api/client'
import type { Meeting, MeetingAgenda, MeetingKind, MeetingViewMode, Project } from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { useLiveMeetingRefresh } from '@/composables/useLiveMeetingRefresh'
import { normalizeMeetingView, parsePositiveIntQuery } from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import {
  formatDateTime,
  meetingKindLabel,
  meetingStatusLabel,
  meetingStatusTagClass,
  roleLabel,
  toDatetimeLocalInput,
  toIsoWithLocalOffset
} from '@/utils/format'
import MeetingLeaderTab from './MeetingLeaderTab.vue'
import MeetingPreviewTab from './MeetingPreviewTab.vue'
import MeetingReporterTab from './MeetingReporterTab.vue'

const store = useAppStore()
const route = useRoute()
const router = useRouter()

const loading = ref(true)
const meeting = ref<Meeting | null>(null)
const allProjects = ref<Project[]>([])

const activeView = ref<MeetingViewMode>(normalizeMeetingView(route.query.view))
const currentProjectId = ref<number | null>(parsePositiveIntQuery(route.query.p))
const currentPage = ref<number>(parsePositiveIntQuery(route.query.pg) ?? 1)

const reporterTabRef = ref<InstanceType<typeof MeetingReporterTab> | null>(null)
const overviewTabRef = ref<InstanceType<typeof MeetingLeaderTab> | null>(null)

const savingAgenda = ref(false)
const lifecycleBusy = ref(false)
const broadcastingProjectId = ref<number | null>(null)
const lockModalOpen = ref(false)
const endModalOpen = ref(false)
const deleteModalOpen = ref(false)
const voidModalOpen = ref(false)

// Unsaved draft confirmation modal
const discardModalOpen = ref(false)
const discardModalMessage = ref('')
let discardResolver: ((confirmed: boolean) => void) | null = null
let skipNextRouteUpdateGuard = false
let bypassLeaveGuard = false

function clearActiveDraftState() {
  reporterTabRef.value?.clearDraftState?.()
  overviewTabRef.value?.clearDraftState?.()
}

function hasActiveUnsavedDraft(): boolean {
  if (activeView.value === 'reporter') {
    return Boolean(reporterTabRef.value?.hasUnsavedDraft?.())
  }
  if (activeView.value === 'overview') {
    return Boolean(overviewTabRef.value?.hasUnsavedDraft?.())
  }
  return false
}

function confirmDiscardDraft(message: string): Promise<boolean> {
  if (!hasActiveUnsavedDraft()) {
    return Promise.resolve(true)
  }
  if (discardResolver) {
    discardResolver(false)
    discardResolver = null
  }
  discardModalMessage.value = message
  discardModalOpen.value = true
  return new Promise((resolve) => {
    discardResolver = resolve
  })
}

function resolveDiscardModal(confirmed: boolean) {
  discardModalOpen.value = false
  const fn = discardResolver
  discardResolver = null
  if (fn) fn(confirmed)
}

function handleBeforeUnload(e: BeforeUnloadEvent) {
  if (hasActiveUnsavedDraft()) {
    e.preventDefault()
    e.returnValue = ''
  }
}

// Edit basic info modal (draft only)
const editModalOpen = ref(false)
const savingEdit = ref(false)
const editAttendeeSearch = ref('')
const droppedInactiveCount = ref(0)

const editForm = reactive({
  title: '',
  kind: 'week' as MeetingKind,
  start_date: '',
  end_date: '',
  scheduled_at: '',
  place: '',
  attendees: [] as string[],
  error: ''
})

const filteredEditPeople = computed(() => {
  const q = editAttendeeSearch.value.trim().toLowerCase()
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

const hiddenSelectedEditAttendees = computed(() =>
  editForm.attendees.filter((id) => store.isPickerHiddenPerson(id))
)

const editAttendeePager = useClientPagination(filteredEditPeople, 12)

watch(editAttendeeSearch, () => {
  editAttendeePager.resetPage()
})

function openEditModal() {
  const m = meeting.value
  if (!m || m.status !== 'draft' || !store.canControlMeeting(m)) return
  editForm.title = m.title || ''
  editForm.kind = m.kind || 'week'
  editForm.start_date = m.start_date || ''
  editForm.end_date = m.end_date || ''
  editForm.scheduled_at = toDatetimeLocalInput(m.scheduled_at)
  editForm.place = m.place || ''
  const rawAttendees = Array.from(new Set(m.attendees || []))
  const activeIds = new Set(store.activePeople.value.map((p) => p.id))
  if (activeIds.size > 0) {
    const valid = rawAttendees.filter((id) => activeIds.has(id))
    droppedInactiveCount.value = rawAttendees.length - valid.length
    editForm.attendees = valid
  } else {
    droppedInactiveCount.value = 0
    editForm.attendees = rawAttendees
  }
  editForm.error = ''
  editAttendeeSearch.value = ''
  editAttendeePager.resetPage()
  editModalOpen.value = true
}

function closeEditModal() {
  if (savingEdit.value) return
  editModalOpen.value = false
}

function isEditAttendeeSelected(username: string): boolean {
  return editForm.attendees.includes(username)
}

function toggleEditAttendee(username: string) {
  const idx = editForm.attendees.indexOf(username)
  if (idx >= 0) {
    editForm.attendees.splice(idx, 1)
  } else {
    editForm.attendees.push(username)
  }
  if (editForm.attendees.length > 0 && editForm.error) {
    editForm.error = ''
  }
}

function selectAllEditPeople() {
  const merged = new Set([
    ...hiddenSelectedEditAttendees.value,
    ...store.selectableActivePeople.value.map((p) => p.id)
  ])
  editForm.attendees = Array.from(merged)
  if (editForm.attendees.length > 0) editForm.error = ''
}

function selectAllEditSre() {
  const sres = store.selectableActivePeople.value
    .filter((p) => p.role === 'sre')
    .map((p) => p.id)
  if (sres.length === 0) {
    store.toast('当前暂无启用的 SRE 账号', 'info')
    return
  }
  const merged = new Set([...editForm.attendees, ...sres])
  editForm.attendees = Array.from(merged)
  if (editForm.attendees.length > 0) editForm.error = ''
}

function clearEditAttendees() {
  editForm.attendees = [...hiddenSelectedEditAttendees.value]
}

async function submitEditMeeting() {
  const m = meeting.value
  if (!m || savingEdit.value) return

  const title = editForm.title.trim()
  if (!title) {
    editForm.error = '请填写会议标题'
    return
  }
  if (!editForm.start_date || !editForm.end_date) {
    editForm.error = '请选择统计周期起止日期'
    return
  }
  if (editForm.start_date > editForm.end_date) {
    editForm.error = '开始日期不能晚于结束日期'
    return
  }
  const dedupAttendees = Array.from(new Set(editForm.attendees.filter(Boolean)))
  if (dedupAttendees.length === 0) {
    editForm.error = '请至少选择 1 名有效参会人'
    return
  }

  editForm.error = ''
  savingEdit.value = true
  try {
    const updated = await api.updateMeeting(m.id, {
      version: m.version,
      title,
      kind: editForm.kind,
      start_date: editForm.start_date,
      end_date: editForm.end_date,
      scheduled_at: toIsoWithLocalOffset(editForm.scheduled_at),
      place: editForm.place.trim(),
      attendees: dedupAttendees
    })
    applyMeeting(updated)
    editModalOpen.value = false
    store.emitLiveSync('meeting', { meetingId: m.id })
    store.toast('会议资料已更新', 'success')
  } catch (err) {
    store.notifyError(err, '更新会议资料失败')
    loadMeeting(true)
  } finally {
    savingEdit.value = false
  }
}

async function onMeetingDeleted() {
  deleteModalOpen.value = false
  clearActiveDraftState()
  bypassLeaveGuard = true
  await router.replace('/meetings')
}

async function promptVoidMeeting() {
  if (!meeting.value || lifecycleBusy.value) return
  if (hasActiveUnsavedDraft()) {
    const ok = await confirmDiscardDraft(
      '当前有未保存的汇报、事件评审或结论修改，作废会议将放弃未保存修改并返回会议中心，确认继续？'
    )
    if (!ok) return
  }
  if (!meeting.value || !store.canVoidMeeting(meeting.value) || lifecycleBusy.value) return
  voidModalOpen.value = true
}

async function confirmVoidMeeting() {
  const m = meeting.value
  if (!m || lifecycleBusy.value) return
  lifecycleBusy.value = true
  let voided = false
  try {
    await api.voidMeeting(m.id, m.version)
    clearActiveDraftState()
    voidModalOpen.value = false
    store.emitLiveSync('meeting', { meetingId: m.id })
    store.toast('会议已作废，可随时在会议中心「已作废」中恢复', 'success')
    voided = true
  } catch (err) {
    store.notifyError(err, '作废会议失败')
    loadMeeting(true)
  } finally {
    lifecycleBusy.value = false
  }
  if (voided) {
    bypassLeaveGuard = true
    try {
      await router.push('/meetings')
    } finally {
      bypassLeaveGuard = false
    }
  }
}

const meetingId = computed(() => Number(route.params.id) || 0)
const isEnded = computed(() => meeting.value?.status === 'ended')
const isLockedOrLive = computed(
  () => meeting.value?.status === 'locked' || meeting.value?.status === 'live'
)

const lockedOrLiveBannerText = computed(() => {
  const m = meeting.value
  if (!m) return ''
  if (store.isLiveHostOfMeeting(m)) {
    return '主持人可更新议程内项目的汇报，为普通项目新增里程碑、维护待办，也可为普通待办和已有整改待办代建 Jira。'
  }
  if (store.isDedicatedAdmin.value) {
    return '议程顺序固定，汇报、里程碑和待办仍可编辑并实时同步到项目。'
  }
  if (m.status === 'locked' && m.host === store.state.user?.id) {
    return '议程顺序已固定。开始会议后，主持人可更新项目汇报、为普通项目新增里程碑和维护待办，并为议程内项目代建 Jira。'
  }
  return '议程顺序固定。可按权限编辑，修改实时同步到项目。'
})

const endedBannerText = computed(() =>
  store.canReviseMinutes.value
    ? '会议记录已冻结。可查看、导出或修订纪要。'
    : '会议记录已冻结。可查看或导出纪要。'
)

const lockModalHintText = computed(() =>
  store.isDedicatedAdmin.value
    ? '锁定后仍可提交汇报及编辑里程碑与待办。'
    : '锁定后按项目权限更新。开始会议后，主持人可更新汇报、为普通项目新增里程碑和维护待办，并为议程内项目代建 Jira。'
)

const currentPresentingName = computed(() => {
  const m = meeting.value
  if (!m?.current_project_id) return ''
  const found = (m.projects || []).find((p) => p.id === m.current_project_id)
  return found ? found.name : ''
})

const screenLink = computed(() => {
  const m = meeting.value
  if (!m) return '/screen'
  const sp = new URLSearchParams()
  sp.set('mid', String(m.id))
  sp.set('mode', 'report')
  if (currentProjectId.value) {
    sp.set('p', String(currentProjectId.value))
  }
  sp.set('back', route.fullPath)
  return `/screen?${sp.toString()}`
})

function isLegacyViewParam(raw: unknown): boolean {
  const val = Array.isArray(raw) ? raw[0] : raw
  return val === 'audience' || val === 'leader'
}

function syncQueryParams(
  nextView: MeetingViewMode,
  nextPid: number | null,
  nextPage = currentPage.value
) {
  const q: Record<string, string> = { view: nextView }
  if (normalizeMeetingView(route.query.view) === nextView) {
    for (const key of ['q', 'sz', 'bp', 'bs', 'op', 'os', 'review', 'rp', 'rs']) {
      const value = route.query[key]
      if (typeof value === 'string') q[key] = value
    }
  }
  if (nextPid && nextPid > 0) q.p = String(nextPid)
  if (nextPage > 1 && (nextView === 'preview' || nextView === 'overview')) {
    q.pg = String(nextPage)
  }
  skipNextRouteUpdateGuard = true
  router
    .replace({ query: q })
    .catch(() => {})
    .finally(() => {
      skipNextRouteUpdateGuard = false
    })
}

function ensureValidCurrentProject(m: Meeting) {
  const projs = m.projects || []
  if (projs.length === 0) {
    currentProjectId.value = null
    return
  }

  if (currentProjectId.value && projs.some((p) => p.id === currentProjectId.value)) {
    return
  }

  if (m.current_project_id && projs.some((p) => p.id === m.current_project_id)) {
    currentProjectId.value = m.current_project_id
    return
  }

  currentProjectId.value = projs[0]?.id ?? null
}

let meetingReqSeq = 0
const pendingMeetingRead = ref(0)

function displayMeeting(updated: Meeting) {
  reporterTabRef.value?.preserveDraftBeforeMeetingUpdate?.(updated)
  overviewTabRef.value?.preserveDraftsBeforeMeetingUpdate?.(updated)
  meeting.value = updated
  ensureValidCurrentProject(updated)
}

function applyMeeting(updated: Meeting) {
  ++meetingReqSeq
  pendingMeetingRead.value = 0
  loading.value = false
  displayMeeting(updated)
}

useLiveMeetingRefresh(
  () => !pendingMeetingRead.value && store.state.user && meeting.value?.id === meetingId.value
    ? meeting.value : null,
  applyMeeting,
  () => { meeting.value = null }
)

async function loadMeeting(silent = false) {
  if (!meetingId.value) return
  const seq = ++meetingReqSeq
  pendingMeetingRead.value = seq
  if (!silent) loading.value = true
  try {
    const data = await api.getMeeting(meetingId.value)
    if (seq !== meetingReqSeq) return
    displayMeeting(data)
  } catch (err) {
    if (seq !== meetingReqSeq) return
    if (err instanceof ApiError && [401, 403, 404].includes(err.status)) meeting.value = null
    if (!silent) {
      store.notifyError(err, '加载会议详情失败')
    }
  } finally {
    if (pendingMeetingRead.value === seq) {
      pendingMeetingRead.value = 0
      loading.value = false
    }
  }
}

async function loadAllProjects(refresh = false) {
  try {
    const list = await api.listProjects(refresh ? 'fresh' : 'navigation')
    allProjects.value = Array.isArray(list) ? list : []
  } catch {
    // ignore secondary project catalog failure
  }
}

async function switchView(nextView: MeetingViewMode) {
  if (nextView === activeView.value) return
  const ok = await confirmDiscardDraft('当前有未保存的汇报、事件评审或结论修改，切换视角将丢失修改，确认切换？')
  if (!ok) return
  activeView.value = nextView
  currentPage.value = 1
  syncQueryParams(nextView, currentProjectId.value, 1)
}

function handlePageChange(nextPage: number) {
  const normalized = nextPage > 0 ? nextPage : 1
  if (normalized === currentPage.value) return
  currentPage.value = normalized
  syncQueryParams(activeView.value, currentProjectId.value, normalized)
}

// Local project navigation ONLY — never broadcasts to OPS screen
async function handleSelectProject(projectId: number, targetView?: 'reporter') {
  const switchingProjectInReporter =
    activeView.value === 'reporter' && projectId !== currentProjectId.value
  const switchingFromOverview = activeView.value === 'overview' && targetView === 'reporter'
  if (switchingProjectInReporter || switchingFromOverview) {
    const ok = await confirmDiscardDraft(
      '当前有未保存的汇报、事件评审或结论修改，切换项目将丢失修改，确认切换？'
    )
    if (!ok) return
  }

  currentProjectId.value = projectId
  let nextPage = currentPage.value
  if (targetView === 'reporter' && activeView.value !== 'reporter') {
    activeView.value = 'reporter'
    currentPage.value = 1
    nextPage = 1
  }
  syncQueryParams(activeView.value, projectId, nextPage)
}

// Explicit OPS screen broadcast action (host/SRE/admin only, locked or live)
async function handleBroadcastProject(projectId: number) {
  const m = meeting.value
  if (!m || broadcastingProjectId.value !== null) return
  if (!store.canControlMeeting(m) || (m.status !== 'locked' && m.status !== 'live')) return
  broadcastingProjectId.value = projectId
  try {
    const updated = await api.presentProject(m.id, projectId, m.version)
    applyMeeting(updated)
    store.emitLiveSync('present', {
      meetingId: m.id,
      projectId
    })
    const projName =
      (updated.projects || m.projects || []).find((p) => p.id === projectId)?.name || '该项目'
    store.toast(`已将「${projName}」投屏到大屏`, 'success')
  } catch (err) {
    store.notifyError(err, '投屏切换失败')
    loadMeeting(true)
  } finally {
    broadcastingProjectId.value = null
  }
}

function onMeetingUpdated(updated: Meeting) {
  applyMeeting(updated)
}

// Agenda update in Preview tab
async function handleUpdateAgenda(payload: MeetingAgenda) {
  const m = meeting.value
  if (!m || savingAgenda.value) return
  savingAgenda.value = true
  try {
    const updated = await api.updateAgenda(m.id, {
      version: m.version,
      items: payload.items,
      excluded_ids: payload.excluded_ids
    })
    applyMeeting(updated)
    store.emitLiveSync('meeting', { meetingId: m.id })
    store.toast('议程已更新', 'success')
  } catch (err) {
    store.notifyError(err, '更新议程失败')
    loadMeeting(true)
  } finally {
    savingAgenda.value = false
  }
}

// Lifecycle actions: Lock / Start / End
function promptLockMeeting() {
  if (!meeting.value) return
  if (!(meeting.value.projects || []).length) {
    store.toast('议程为空，请先加入至少一个项目再锁定议程', 'error')
    return
  }
  lockModalOpen.value = true
}

async function confirmLockMeeting() {
  const m = meeting.value
  if (!m || lifecycleBusy.value) return
  lifecycleBusy.value = true
  try {
    const updated = await api.lockMeeting(m.id, m.version)
    applyMeeting(updated)
    lockModalOpen.value = false
    store.emitLiveSync('meeting', { meetingId: m.id })
    store.toast('议程已锁定，可点击「开始会议」进入正式讲解', 'success')
  } catch (err) {
    store.notifyError(err, '锁定议程失败')
    loadMeeting(true)
  } finally {
    lifecycleBusy.value = false
  }
}

async function handleStartMeeting() {
  const m = meeting.value
  if (!m || lifecycleBusy.value) return
  lifecycleBusy.value = true
  try {
    const updated = await api.startMeeting(m.id, m.version)
    applyMeeting(updated)
    store.emitLiveSync('meeting', { meetingId: m.id })
    store.toast('会议已开始，可打开 OPS 投屏或在「项目汇报」中显式投屏项目', 'success')
  } catch (err) {
    store.notifyError(err, '开始会议失败')
    loadMeeting(true)
  } finally {
    lifecycleBusy.value = false
  }
}

async function promptEndMeeting() {
  if (!meeting.value || lifecycleBusy.value) return
  if (hasActiveUnsavedDraft()) {
    const ok = await confirmDiscardDraft(
      '当前有未保存的汇报、事件评审或结论修改，结束会议将冻结已保存数据并放弃未保存修改，确认继续？'
    )
    if (!ok) return
  }
  if (!meeting.value || meeting.value.status !== 'live' || lifecycleBusy.value) return
  endModalOpen.value = true
}

async function confirmEndMeeting(jumpToMinutes = true) {
  const m = meeting.value
  if (!m || lifecycleBusy.value) return
  lifecycleBusy.value = true
  let ended = false
  try {
    const updated = await api.endMeeting(m.id, m.version)
    clearActiveDraftState()
    applyMeeting(updated)
    endModalOpen.value = false
    store.emitLiveSync('meeting', { meetingId: m.id })
    store.toast('会议已结束，项目与待办快照已冻结', 'success')
    ended = true
  } catch (err) {
    store.notifyError(err, '结束会议失败')
    loadMeeting(true)
  } finally {
    lifecycleBusy.value = false
  }
  if (ended && jumpToMinutes) {
    bypassLeaveGuard = true
    try {
      await router.push(`/meetings/${m.id}/minutes`)
    } finally {
      bypassLeaveGuard = false
    }
  }
}

// BroadcastChannel LiveSync & route guards
let offLiveSync: (() => void) | null = null

onBeforeRouteLeave(async () => {
  if (bypassLeaveGuard) {
    bypassLeaveGuard = false
    return true
  }
  if (!hasActiveUnsavedDraft()) return true
  return confirmDiscardDraft('当前有未保存的汇报、事件评审或结论修改，离开会议页面将丢失未保存修改，确认离开？')
})

onBeforeRouteUpdate(async (to, from) => {
  if (skipNextRouteUpdateGuard || !hasActiveUnsavedDraft()) return true
  const idChanged = to.params.id !== from.params.id
  const nextView = normalizeMeetingView(to.query.view)
  const viewChanged = nextView !== activeView.value
  const nextPid = parsePositiveIntQuery(to.query.p)
  const projectChangedInReporter =
    activeView.value === 'reporter' && nextPid !== null && nextPid !== currentProjectId.value
  if (!idChanged && !viewChanged && !projectChangedInReporter) return true
  return confirmDiscardDraft('当前有未保存的汇报、事件评审或结论修改，继续跳转将丢失未保存修改，确认继续？')
})

watch(
  () => route.params.id,
  (newId, oldId) => {
    if (newId && newId !== oldId) {
      activeView.value = normalizeMeetingView(route.query.view)
      currentProjectId.value = parsePositiveIntQuery(route.query.p)
      currentPage.value = parsePositiveIntQuery(route.query.pg) ?? 1
      if (isLegacyViewParam(route.query.view)) {
        syncQueryParams(activeView.value, currentProjectId.value, currentPage.value)
      }
      loadMeeting(false)
      loadAllProjects()
    }
  }
)

watch(
  () => route.query.view,
  (v) => {
    const parsed = normalizeMeetingView(v)
    if (parsed !== activeView.value) {
      activeView.value = parsed
    }
    if (isLegacyViewParam(v)) {
      syncQueryParams(parsed, currentProjectId.value, currentPage.value)
    }
  }
)

watch(
  () => route.query.p,
  (p) => {
    const parsed = parsePositiveIntQuery(p)
    if (parsed !== null && parsed !== currentProjectId.value) {
      const projs = meeting.value?.projects || []
      if (!meeting.value || projs.some((item) => item.id === parsed)) {
        currentProjectId.value = parsed
      }
    }
  }
)

watch(
  () => route.query.pg,
  (pg) => {
    const parsed = parsePositiveIntQuery(pg) ?? 1
    if (parsed !== currentPage.value) {
      currentPage.value = parsed
    }
  }
)

onMounted(async () => {
  window.addEventListener('beforeunload', handleBeforeUnload)
  if (isLegacyViewParam(route.query.view)) {
    syncQueryParams(activeView.value, currentProjectId.value, currentPage.value)
  }
  await Promise.all([loadMeeting(false), loadAllProjects()])

  offLiveSync = store.onLiveSync((ev) => {
    const isSameMeeting = ev.meetingId === meetingId.value
    if (ev.kind === 'present') {
      if (isSameMeeting) {
        loadMeeting(true)
      }
      return
    }
    const ended = meeting.value?.status === 'ended'
    if (ended) {
      // Report snapshots remain frozen. Conclusion task statuses are joined live.
      if ((ev.kind === 'meeting' && (!ev.meetingId || isSameMeeting)) ||
          ((ev.kind === 'event' || ev.kind === 'todo') &&
           (!ev.projectId || meeting.value?.projects?.some(p => p.id === ev.projectId)))) {
        loadMeeting(true)
      }
      return
    }
    if (
      ev.kind === 'meeting' ||
      ev.kind === 'todo' ||
      ev.kind === 'event' ||
      ev.kind === 'project'
    ) {
      const affectsAgendaProject =
        !ev.projectId || (meeting.value?.projects || []).some((p) => p.id === ev.projectId)
      const draftProjectCatalogChange =
        meeting.value?.status === 'draft' && ev.kind === 'project'
      if (!ev.meetingId || isSameMeeting || affectsAgendaProject || draftProjectCatalogChange) {
        loadMeeting(true)
      }
      if (ev.kind === 'project') {
        loadAllProjects(true)
      }
    }
  })
})

watch(
  () => meeting.value?.status,
  (status) => {
    if (!status) {
      editModalOpen.value = false
      lockModalOpen.value = false
      endModalOpen.value = false
      voidModalOpen.value = false
      deleteModalOpen.value = false
      return
    }
    if (status !== 'draft') {
      editModalOpen.value = false
      lockModalOpen.value = false
    }
    if (status !== 'live') {
      endModalOpen.value = false
    }
    if (meeting.value && !store.canVoidMeeting(meeting.value)) {
      voidModalOpen.value = false
    }
  }
)

watch(
  () => (meeting.value ? { id: meeting.value.id, title: meeting.value.title } : null),
  (m) => {
    ;(store as unknown as { setActiveEntityContext?: (ctx: Record<string, unknown>) => void })
      .setActiveEntityContext?.({ meeting: m })
  },
  { immediate: true }
)

onBeforeUnmount(() => {
  ;(store as unknown as { clearActiveEntityContext?: () => void }).clearActiveEntityContext?.()
  ++meetingReqSeq
  window.removeEventListener('beforeunload', handleBeforeUnload)
  if (offLiveSync) offLiveSync()
  if (discardResolver) {
    discardResolver(false)
    discardResolver = null
  }
})
</script>

<template>
  <div>
    <div class="t-sm t-3 mb-2">
      <RouterLink to="/meetings">会议中心</RouterLink>
      <span> / </span>
      <span>{{ meeting?.title || '会议详情' }}</span>
    </div>

    <div v-if="loading" class="panel">
      <div class="skeleton" style="width: 40%; height: 22px" />
      <div class="skeleton" style="width: 75%" />
      <div class="skeleton" style="width: 60%" />
    </div>

    <div v-else-if="!meeting" class="panel empty">
      <div class="ico">◈</div>
      <p>未找到该会议或已被移除</p>
      <button type="button" class="btn" @click="router.push('/meetings')">返回会议中心</button>
    </div>

    <template v-else>
      <!-- 顶部会议信息条 -->
      <div class="mbar" :class="{ 'reporter-mbar': activeView === 'reporter' }">
        <div class="mbar-summary" style="min-width: 0">
          <div class="flex items-center gap-2" style="flex-wrap: wrap">
            <h1 class="t-h2" style="margin: 0">{{ meeting.title }}</h1>
            <span class="tag tag-default">{{ meetingKindLabel(meeting.kind) }}</span>
            <span class="tag" :class="meetingStatusTagClass(meeting.status)">
              {{ meetingStatusLabel(meeting.status) }}
            </span>
          </div>
          <div class="mbar-meta">
            <span>统计周期：<b class="t-num">{{ meeting.start_date }} ~ {{ meeting.end_date }}</b></span>
            <span>·</span>
            <span>
              会议时间：
              <b class="t-num">
                {{ meeting.scheduled_at ? formatDateTime(meeting.scheduled_at).slice(0, 16) : '未设置' }}
              </b>
            </span>
            <span>·</span>
            <span>地点：{{ meeting.place || '未设置' }}</span>
            <span>·</span>
            <span>
              规模：<b class="t-num">{{ (meeting.projects || []).length }}</b> 个项目 /
              <b class="t-num">{{ meeting.stats?.total ?? 0 }}</b> 条待办
            </span>
            <span>·</span>
            <span>主持人：{{ store.personName(meeting.host) }}</span>
          </div>
        </div>

        <div class="mbar-ops">
          <!-- 状态推进按钮（系统管理员、系统 SRE 或本场主持人可见） -->
          <button
            v-if="meeting.status === 'draft' && store.canControlMeeting(meeting)"
            type="button"
            class="btn"
            :disabled="lifecycleBusy"
            @click="openEditModal"
          >
            编辑资料
          </button>

          <button
            v-if="meeting.status === 'draft' && store.canControlMeeting(meeting)"
            type="button"
            class="btn btn-primary"
            :disabled="lifecycleBusy"
            @click="promptLockMeeting"
          >
            锁定议程
          </button>

          <button
            v-if="meeting.status === 'locked' && store.canControlMeeting(meeting)"
            type="button"
            class="btn btn-primary"
            :disabled="lifecycleBusy"
            @click="handleStartMeeting"
          >
            {{ lifecycleBusy ? '启动中…' : '开始会议' }}
          </button>

          <button
            v-if="meeting.status === 'live' && store.canControlMeeting(meeting)"
            type="button"
            class="btn btn-danger"
            :disabled="lifecycleBusy"
            @click="promptEndMeeting"
          >
            结束会议
          </button>

          <!-- 纪要与投屏常驻入口 -->
          <RouterLink
            :to="`/meetings/${meeting.id}/minutes`"
            class="btn"
            :class="{ 'btn-primary': isEnded }"
          >
            {{ isEnded ? '查看纪要' : '纪要预览' }}
          </RouterLink>

          <RouterLink :to="screenLink" class="btn">
            OPS 投屏
          </RouterLink>

          <button
            v-if="store.canVoidMeeting(meeting)"
            type="button"
            class="btn btn-void"
            :disabled="lifecycleBusy"
            @click="promptVoidMeeting"
          >
            作废会议
          </button>
          <button v-if="store.canDeleteMeeting(meeting)" type="button" class="btn btn-danger"
            :disabled="lifecycleBusy" @click="deleteModalOpen = true">删除会议</button>
        </div>
      </div>

      <!-- 议程锁定 / 进行中提示条 -->
      <div v-if="isLockedOrLive" class="banner-locked">
        <div>
          <b>{{ meeting.status === 'live' ? '会议进行中' : '议程已锁定' }}：</b>
          {{ lockedOrLiveBannerText }}
          <span v-if="currentPresentingName" style="margin-left: 8px">
            · 当前投屏：<b>{{ currentPresentingName }}</b>
          </span>
        </div>
      </div>

      <!-- 已结束只读快照横幅 -->
      <div v-if="isEnded" class="banner-ended">
        <div>
          <b>已结束（只读快照）：</b>
          {{ endedBannerText }}
        </div>
        <RouterLink :to="`/meetings/${meeting.id}/minutes`" class="link" style="margin-right: 0">
          查看正式纪要 ›
        </RouterLink>
      </div>

      <!-- 三视角胶囊/Tab 切换栏 -->
      <div class="view-switch-bar">
        <div class="chip-group" role="tablist" aria-label="会议三视角工作台">
          <button
            type="button"
            role="tab"
            class="chip"
            :class="{ active: activeView === 'preview' }"
            :aria-selected="activeView === 'preview'"
            @click="switchView('preview')"
          >
            会议内容预览
          </button>
          <button
            type="button"
            role="tab"
            class="chip"
            :class="{ active: activeView === 'reporter' }"
            :aria-selected="activeView === 'reporter'"
            @click="switchView('reporter')"
          >
            项目汇报
          </button>
          <button
            type="button"
            role="tab"
            class="chip"
            :class="{ active: activeView === 'overview' }"
            :aria-selected="activeView === 'overview'"
            @click="switchView('overview')"
          >
            整体概览
          </button>
        </div>

        <span v-if="isLockedOrLive && store.canControlMeeting(meeting)" class="t-xs t-3">
          大屏只在「项目汇报」点击「投屏此项目」后切换
        </span>
      </div>

      <!-- 视角一：会议内容预览 -->
      <MeetingPreviewTab
        v-if="activeView === 'preview'"
        :meeting="meeting"
        :all-projects="allProjects"
        :saving-agenda="savingAgenda"
        :initial-page="currentPage"
        @update-agenda="handleUpdateAgenda"
        @select-project="handleSelectProject"
        @update:page="handlePageChange"
      />

      <!-- 视角二：项目汇报 -->
      <MeetingReporterTab
        v-else-if="activeView === 'reporter'"
        ref="reporterTabRef"
        :meeting="meeting"
        :current-project-id="currentProjectId"
        :broadcasting-project-id="broadcastingProjectId"
        @select-project="handleSelectProject"
        @present-project="handleBroadcastProject"
        @meeting-updated="onMeetingUpdated"
        @refresh-meeting="loadMeeting(true)"
      />

      <!-- 视角三：整体概览 -->
      <MeetingLeaderTab
        v-else
        ref="overviewTabRef"
        :meeting="meeting"
        :initial-page="currentPage"
        @meeting-updated="onMeetingUpdated"
        @select-project="handleSelectProject"
        @update:page="handlePageChange"
      />

      <!-- 编辑会议资料弹窗（筹备中） -->
      <AppModal
        :open="editModalOpen"
        title="编辑会议基本资料"
        width="620px"
        :dismissible="!savingEdit"
        @close="closeEditModal"
      >
        <div class="form-item">
          <label class="form-label">会议标题<span class="req">*</span></label>
          <input
            v-model="editForm.title"
            type="text"
            class="input"
            maxlength="100"
            placeholder="请输入会议标题（≤100字）"
          />
        </div>

        <div class="flex gap-3">
          <div class="form-item" style="width: clamp(150px, 11em, 210px)">
            <label class="form-label">会议类型<span class="req">*</span></label>
            <select v-model="editForm.kind" class="select">
              <option value="week">周例会</option>
              <option value="month">月度会议</option>
            </select>
          </div>

          <div class="form-item flex-1">
            <label class="form-label">统计周期<span class="req">*</span></label>
            <div class="flex items-center gap-2">
              <ConfirmedDateTime v-model="editForm.start_date" type="date" class="input" aria-label="开始日期" />
              <span class="t-3">~</span>
              <ConfirmedDateTime v-model="editForm.end_date" type="date" class="input" aria-label="结束日期" />
            </div>
          </div>
        </div>

        <div class="flex gap-3">
          <div class="form-item flex-1">
            <label class="form-label">会议时间</label>
            <ConfirmedDateTime v-model="editForm.scheduled_at" type="datetime-local" class="input" />
          </div>
          <div class="form-item flex-1">
            <label class="form-label">会议地点</label>
            <input
              v-model="editForm.place"
              type="text"
              class="input"
              maxlength="100"
              placeholder="如：会议室 A / 腾讯会议线上"
            />
          </div>
        </div>

        <div class="form-item" style="margin-bottom: 0">
          <div class="flex items-center justify-between mb-2" style="flex-wrap: wrap; gap: 6px">
            <label class="form-label" style="margin-bottom: 0">
              参会人<span class="req">*</span>
              <span class="t-xs t-3" style="margin-left: 6px">
                已选 <b class="t-num t-primary">{{ editForm.attendees.length }}</b> 人
              </span>
            </label>
            <div class="flex gap-1">
              <button type="button" class="btn btn-sm" @click="selectAllEditSre">全选 SRE</button>
              <button type="button" class="btn btn-sm" @click="selectAllEditPeople">全选</button>
              <button
                v-if="editForm.attendees.length > hiddenSelectedEditAttendees.length"
                type="button"
                class="btn btn-sm"
                @click="clearEditAttendees"
              >
                清空
              </button>
            </div>
          </div>

          <div v-if="droppedInactiveCount > 0" class="t-xs t-3 mb-2">
            原参会人中有 {{ droppedInactiveCount }} 名已停用或待开通账号，保存时将自动移除。
          </div>
          <div v-if="hiddenSelectedEditAttendees.length > 0" class="t-xs t-3 mb-2">
            已只读保留原参会人：{{
              hiddenSelectedEditAttendees.map((id) => store.personName(id)).join('、')
            }}
          </div>

          <input
            v-model="editAttendeeSearch"
            type="search"
            class="input mb-2"
            placeholder="搜索姓名、账号、部门或角色…"
          />

          <div class="person-picker-list">
            <label
              v-for="p in editAttendeePager.items.value"
              :key="p.id"
              class="person-check"
              :class="{ checked: isEditAttendeeSelected(p.id) }"
            >
              <input
                type="checkbox"
                :checked="isEditAttendeeSelected(p.id)"
                @change="toggleEditAttendee(p.id)"
              />
              <span class="ellipsis" :title="`${p.name} (${p.id}) · ${roleLabel(p.role)}`">
                {{ p.name }}
                <span class="t-xs t-3">{{ p.role === 'sre' ? '·SRE' : '' }}</span>
              </span>
            </label>
            <div
              v-if="filteredEditPeople.length === 0"
              class="t-xs t-3"
              style="grid-column: 1 / -1; padding: 8px"
            >
              未找到匹配的启用人员
            </div>
          </div>

          <CompactPagination
            v-model:page="editAttendeePager.page.value"
            :page-size="editAttendeePager.pageSize.value"
            :total="editAttendeePager.total.value"
            unit="人"
            compact
          />

          <div class="form-error" :class="{ show: Boolean(editForm.error) }">
            {{ editForm.error }}
          </div>
        </div>

        <template #footer>
          <button type="button" class="btn" :disabled="savingEdit" @click="closeEditModal">
            取消
          </button>
          <button
            type="button"
            class="btn btn-primary"
            :disabled="savingEdit"
            @click="submitEditMeeting"
          >
            {{ savingEdit ? '保存中…' : '保存修改' }}
          </button>
        </template>
      </AppModal>

      <DeleteMeetingModal v-if="deleteModalOpen" :meeting="meeting" @close="deleteModalOpen = false"
        @refresh="loadMeeting(true)" @deleted="onMeetingDeleted" />

      <!-- 作废会议二次确认弹窗 -->
      <AppModal
        :open="voidModalOpen"
        title="确认作废会议记录"
        width="480px"
        :dismissible="!lifecycleBusy"
        @close="voidModalOpen = false"
      >
        <p class="t-body t-1">
          确认作废会议「<b>{{ meeting.title }}</b>」（当前阶段：<b>{{ meetingStatusLabel(meeting.status) }}</b>）吗？
        </p>
        <ul class="end-notes mt-2">
          <li>作废后将返回会议中心，并从有效列表中隐藏；</li>
          <li>保留全部议程、汇报、冻结快照与纪要数据；</li>
          <li>可随时在「已作废」列表中恢复回原阶段（{{ meetingStatusLabel(meeting.status) }}）。</li>
        </ul>
        <template #footer>
          <button type="button" class="btn" :disabled="lifecycleBusy" @click="voidModalOpen = false">
            取消
          </button>
          <button
            type="button"
            class="btn btn-danger"
            :disabled="lifecycleBusy"
            @click="confirmVoidMeeting"
          >
            {{ lifecycleBusy ? '作废中…' : '确认作废' }}
          </button>
        </template>
      </AppModal>

      <!-- 锁定议程二次确认弹窗 -->
      <AppModal
        :open="lockModalOpen"
        title="确认锁定本场会议议程"
        width="500px"
        :dismissible="!lifecycleBusy"
        @close="!lifecycleBusy && (lockModalOpen = false)"
      >
        <p class="t-body t-1">
          锁定后，本场 <b class="t-num">{{ (meeting.projects || []).length }}</b> 个议程项目与顺序将固定，不再自动增减。
        </p>
        <p class="t-sm t-2 mt-2">
          {{ lockModalHintText }}
        </p>
        <template #footer>
          <button type="button" class="btn" :disabled="lifecycleBusy" @click="lockModalOpen = false">取消</button>
          <button
            type="button"
            class="btn btn-primary"
            :disabled="lifecycleBusy"
            @click="confirmLockMeeting"
          >
            {{ lifecycleBusy ? '锁定中…' : '确认锁定议程' }}
          </button>
        </template>
      </AppModal>

      <!-- 结束会议二次确认弹窗 -->
      <AppModal
        :open="endModalOpen"
        title="确认结束会议并冻结纪要快照"
        width="540px"
        :dismissible="!lifecycleBusy"
        @close="!lifecycleBusy && (endModalOpen = false)"
      >
        <p class="t-body t-1">
          确认结束「<b>{{ meeting.title }}</b>」吗？
        </p>
        <ul class="end-notes mt-2">
          <li>立即冻结当前所有项目、汇报结论与待办快照；</li>
          <li>结束后本场会议变为<b>只读快照</b>，不可恢复编辑或修改议程；</li>
          <li>冻结后可导出执行版与 KM 版正式会议纪要。</li>
        </ul>
        <template #footer>
          <button type="button" class="btn" :disabled="lifecycleBusy" @click="endModalOpen = false">取消</button>
          <button
            type="button"
            class="btn"
            :disabled="lifecycleBusy"
            @click="confirmEndMeeting(false)"
          >
            结束并留在当前页
          </button>
          <button
            type="button"
            class="btn btn-primary"
            :disabled="lifecycleBusy"
            @click="confirmEndMeeting(true)"
          >
            {{ lifecycleBusy ? '处理中…' : '结束会议并查看纪要' }}
          </button>
        </template>
      </AppModal>
      <!-- 未保存草稿离开/切换确认弹窗 -->
      <AppModal
        :open="discardModalOpen"
        title="未保存草稿提醒"
        width="460px"
        @close="resolveDiscardModal(false)"
      >
        <p class="t-body t-1">{{ discardModalMessage }}</p>
        <template #footer>
          <button type="button" class="btn" @click="resolveDiscardModal(false)">
            留在当前编辑
          </button>
          <button type="button" class="btn btn-danger" @click="resolveDiscardModal(true)">
            放弃修改并继续
          </button>
        </template>
      </AppModal>
    </template>
  </div>
</template>

<style scoped>
.mbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-4);
  flex-wrap: wrap;
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  padding: var(--sp-4) var(--sp-5);
  margin-bottom: var(--sp-3);
  box-shadow: var(--shadow-1);
}

/* Keep meeting controls visible without a separate row above the report. */
@media (min-width: 1100px) {
  .reporter-mbar {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 6px var(--sp-3);
    padding: var(--sp-3) var(--sp-4);
  }
  .reporter-mbar .mbar-summary { display: contents; }
  .reporter-mbar .mbar-meta { grid-column: 1 / -1; grid-row: 2; margin-top: 0; }
  .reporter-mbar .mbar-ops { grid-column: 2; grid-row: 1; }
}

.mbar h1 {
  word-break: break-word;
  overflow-wrap: anywhere;
}

.mbar-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-2);
  margin-top: 6px;
}

.mbar-ops {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  margin-left: auto;
}

.banner-locked {
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-4);
  font-size: var(--fs-sm);
  margin-bottom: var(--sp-3);
}

.banner-ended {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  background: var(--fill-muted);
  border: 1px solid var(--border);
  color: var(--text-2);
  border-radius: var(--radius);
  padding: var(--sp-3) var(--sp-4);
  font-size: var(--fs-sm);
  margin-bottom: var(--sp-3);
}

.view-switch-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-3);
  margin-bottom: var(--sp-4);
}

.end-notes {
  list-style: disc;
  padding-left: var(--sp-5);
  font-size: var(--fs-sm);
  color: var(--text-2);
  line-height: 1.7;
}

.btn-void {
  color: var(--error);
}

.btn-void:hover:not([disabled]) {
  border-color: var(--error);
  color: var(--error);
}
</style>
