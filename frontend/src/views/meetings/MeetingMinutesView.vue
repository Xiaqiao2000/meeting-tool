<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, RouterLink, useRoute, useRouter } from 'vue-router'
import { api, ApiError, sessionUnauthorizedEvent } from '@/api/client'
import { clearListReads } from '@/api/listReads'
import type {
  Meeting,
  MinutesEdition,
  MinutesResponse,
  MinutesRevisionMeta,
  MinutesSection,
  WritingGenerateResponse
} from '@/api/types'
import AiWritingPanel from '@/components/AiWritingPanel.vue'
import { focusDraftField } from '@/utils/personalDrafts'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import { useClientPagination } from '@/composables/useClientPagination'
import { useAppStore } from '@/stores/app'
import { copyText } from '@/utils/clipboard'
import {
  formatDateTime,
  meetingKindLabel,
  meetingStatusLabel,
  meetingStatusTagClass
} from '@/utils/format'

interface DraftSection {
  uid: number
  heading: string
  linesText: string
}

const store = useAppStore()
const route = useRoute()
const router = useRouter()

const meetingId = computed(() => Number(route.params.id) || 0)

function parseQueryEdition(raw: unknown): MinutesEdition {
  const val = Array.isArray(raw) ? raw[0] : raw
  return val === 'km' ? 'km' : 'execution'
}

function parseQueryRevision(raw: unknown): number | undefined {
  const val = Array.isArray(raw) ? raw[0] : raw
  if (typeof val !== 'string' || !/^\d+$/.test(val)) return undefined
  const num = Number(val)
  return Number.isSafeInteger(num) && num > 0 ? num : undefined
}

const edition = ref<MinutesEdition>(parseQueryEdition(route.query.edition))
const selectedRevision = ref<number | undefined>(parseQueryRevision(route.query.revision))

const loadingMeeting = ref(true)
const loadingMinutes = ref(true)
const exportingDocx = ref(false)

const meeting = ref<Meeting | null>(null)
const minutes = ref<MinutesResponse | null>(null)
const checkedIndexes = ref<number[]>([])

// Online revision state
const isRevising = ref(false)
const baseRevision = ref(0)
const baselineSections = ref<MinutesSection[]>([])
const draftSections = ref<DraftSection[]>([])
const validationError = ref('')
const invalidSectionUid = ref<number | null>(null)
const publishing = ref(false)
const publishConfirmOpen = ref(false)

// Conflict (409) & external live-sync update state
const conflictActive = ref(false)
const conflictMessage = ref('')
const externalUpdateNotice = ref(false)
const latestCompareOpen = ref(false)
const loadingLatestCompare = ref(false)
const latestCompareError = ref('')
const latestSnapshot = ref<MinutesResponse | null>(null)

// Unsaved draft discard confirmation modal
const discardModalOpen = ref(false)
const discardModalMessage = ref('')
let discardResolver: ((confirmed: boolean) => void) | null = null

// Manual copy fallback modal
const manualCopyModalOpen = ref(false)
const manualCopyText = ref('')
const manualCopyTextareaRef = ref<HTMLTextAreaElement | null>(null)

let syncingRouteQuery = false
let syncRouteQuerySeq = 0

let draftUidSeq = 1
let meetingReqSeq = 0
let minutesReqSeq = 0
let minutesAbort: AbortController | null = null
let compareReqSeq = 0
let compareAbort: AbortController | null = null

const isEnded = computed(() => meeting.value?.status === 'ended')
const currentRevision = computed(() => minutes.value?.revision ?? 0)
const latestRevision = computed(() => minutes.value?.latest_revision ?? 0)
const activeRevisionNumber = computed<number | null>(() => {
  if (isRevising.value && baseRevision.value > 0) {
    return baseRevision.value
  }
  if (currentRevision.value > 0) {
    return currentRevision.value
  }
  if (selectedRevision.value && selectedRevision.value > 0) {
    return selectedRevision.value
  }
  return null
})
const revisions = computed<MinutesRevisionMeta[]>(() => minutes.value?.revisions ?? [])
const allSections = computed<MinutesSection[]>(() => minutes.value?.sections ?? [])

const isViewingHistorical = computed(
  () =>
    isEnded.value &&
    currentRevision.value > 0 &&
    latestRevision.value > 0 &&
    currentRevision.value < latestRevision.value
)

const isViewingLatest = computed(
  () =>
    isEnded.value &&
    currentRevision.value > 0 &&
    latestRevision.value > 0 &&
    currentRevision.value === latestRevision.value
)

const currentRevisionMeta = computed<MinutesRevisionMeta | null>(() => {
  if (!currentRevision.value) return null
  return revisions.value.find((r) => r.revision === currentRevision.value) ?? null
})

const versionBadge = computed<{ label: string; tagClass: string } | null>(() => {
  if (!isEnded.value || currentRevision.value <= 0) return null
  if (isViewingHistorical.value) {
    return { label: `v${currentRevision.value} 历史版本`, tagClass: 'tag-warning' }
  }
  if (currentRevision.value === 1 && latestRevision.value === 1) {
    return { label: 'v1 原版', tagClass: 'tag-success' }
  }
  return { label: `v${currentRevision.value} 最新`, tagClass: 'tag-processing' }
})

const editionLabel = computed(() =>
  edition.value === 'execution' ? '执行版' : 'KM 版'
)

const canStartRevise = computed(() =>
  Boolean(
    isEnded.value &&
      minutes.value &&
      minutes.value.can_revise &&
      store.canReviseMinutes.value &&
      minutes.value.latest_revision > 0 &&
      minutes.value.revision === minutes.value.latest_revision &&
      !loadingMinutes.value
  )
)

const visibleSections = computed<MinutesSection[]>(() => {
  const checkedSet = new Set(checkedIndexes.value)
  return allSections.value.filter((_, idx) => checkedSet.has(idx))
})

watch(
  () => allSections.value.length,
  (len) => {
    const valid = checkedIndexes.value.filter((idx) => idx >= 0 && idx < len)
    if (valid.length !== checkedIndexes.value.length) {
      checkedIndexes.value = valid
    }
  }
)

// Client-side pagination
const revPagination = useClientPagination(revisions, 6)
const sectionPagination = useClientPagination(allSections, 10)
const editorPagination = useClientPagination(draftSections, 6)

function cloneSections(list: MinutesSection[]): MinutesSection[] {
  return list.map((sec) => ({
    heading: sec.heading,
    lines: [...(sec.lines || [])]
  }))
}

function parseLinesText(raw: string): string[] {
  if (!raw || !raw.trim()) return []
  return raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0)
}

function normalizeSections(list: MinutesSection[]): MinutesSection[] {
  return list.map((sec) => ({
    heading: sec.heading.trim(),
    lines: (sec.lines || []).map((line) => line.trim()).filter((line) => line.length > 0)
  }))
}

function buildDraftPayload(): MinutesSection[] {
  return draftSections.value.map((sec) => ({
    heading: sec.heading.trim(),
    lines: parseLinesText(sec.linesText)
  }))
}

function sectionsEqual(a: MinutesSection[], b: MinutesSection[]): boolean {
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i++) {
    if (a[i].heading !== b[i].heading) return false
    if (a[i].lines.length !== b[i].lines.length) return false
    for (let j = 0; j < a[i].lines.length; j++) {
      if (a[i].lines[j] !== b[i].lines[j]) return false
    }
  }
  return true
}

const hasDraftChanges = computed(() => {
  if (!isRevising.value) return false
  return !sectionsEqual(buildDraftPayload(), normalizeSections(baselineSections.value))
})

const latestCompareSections = computed<MinutesSection[]>(
  () => latestSnapshot.value?.sections ?? []
)

const latestCompareMeta = computed<MinutesRevisionMeta | null>(() => {
  if (!latestSnapshot.value) return null
  return (
    latestSnapshot.value.revisions.find((r) => r.revision === latestSnapshot.value?.revision) ??
    null
  )
})

const draftCompareSections = computed<MinutesSection[]>(() => buildDraftPayload())
const compareCount = computed(() => Math.max(latestCompareSections.value.length, draftCompareSections.value.length))
const comparePage = ref(1)
const comparePageSize = 6
const compareOffset = computed(() => (comparePage.value - 1) * comparePageSize)

function revisionEditorName(editor: string | null | undefined): string {
  return editor ? store.personName(editor) : '系统冻结原版'
}

function isAbortError(err: unknown): boolean {
  return (
    (err instanceof DOMException && err.name === 'AbortError') ||
    (err instanceof Error && err.name === 'AbortError')
  )
}

function exitRevisionState() {
  isRevising.value = false
  baseRevision.value = 0
  baselineSections.value = []
  draftSections.value = []
  validationError.value = ''
  invalidSectionUid.value = null
  publishConfirmOpen.value = false
  conflictActive.value = false
  conflictMessage.value = ''
  externalUpdateNotice.value = false
  closeLatestCompareModal()
}

function confirmDiscardDraft(message: string): Promise<boolean> {
  if (!isRevising.value || !hasDraftChanges.value) {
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

async function loadMeeting() {
  if (!meetingId.value) return
  const seq = ++meetingReqSeq
  loadingMeeting.value = true
  try {
    const res = await api.getMeeting(meetingId.value)
    if (seq !== meetingReqSeq) return
    meeting.value = res
  } catch (err) {
    if (seq !== meetingReqSeq) return
    meeting.value = null
    store.notifyError(err, '加载会议信息失败')
  } finally {
    if (seq === meetingReqSeq) loadingMeeting.value = false
  }
}

async function loadMinutes() {
  if (!meetingId.value) return
  minutesAbort?.abort()
  const controller = new AbortController()
  minutesAbort = controller
  const seq = ++minutesReqSeq
  loadingMinutes.value = true
  try {
    const res = await api.getMinutes(meetingId.value, edition.value, {
      revision: selectedRevision.value,
      signal: controller.signal
    })
    if (seq !== minutesReqSeq || controller.signal.aborted) return
    minutes.value = res
    // If requested revision is actually the latest, normalize selectedRevision to undefined
    if (selectedRevision.value !== undefined && res.revision === res.latest_revision) {
      selectedRevision.value = undefined
    }
    checkedIndexes.value = (res.sections || []).map((_, idx) => idx)
  } catch (err) {
    if (seq !== minutesReqSeq || controller.signal.aborted || isAbortError(err)) return
    minutes.value = null
    checkedIndexes.value = []
    store.notifyError(err, '加载会议纪要失败')
  } finally {
    if (seq === minutesReqSeq) {
      loadingMinutes.value = false
    }
  }
}

function syncRouteQuery() {
  const nextQuery: Record<string, any> = { ...route.query, edition: edition.value }
  if (selectedRevision.value && selectedRevision.value > 0) {
    nextQuery.revision = String(selectedRevision.value)
  } else {
    delete nextQuery.revision
  }
  const curEdition = Array.isArray(route.query.edition)
    ? route.query.edition[0]
    : route.query.edition
  const curRevision = Array.isArray(route.query.revision)
    ? route.query.revision[0]
    : route.query.revision
  if (curEdition === nextQuery.edition && curRevision === nextQuery.revision) {
    return
  }
  const seq = ++syncRouteQuerySeq
  syncingRouteQuery = true
  void router
    .replace({ query: nextQuery })
    .catch(() => {})
    .finally(() => {
      if (seq === syncRouteQuerySeq) {
        syncingRouteQuery = false
      }
    })
}

async function selectEdition(next: MinutesEdition) {
  if (edition.value === next) return
  const ok = await confirmDiscardDraft(
    '当前有未发布的修订草稿，切换纪要版式将丢失这些修改，确认切换？'
  )
  if (!ok) return
  if (isRevising.value) exitRevisionState()
  edition.value = next
  selectedRevision.value = undefined
  revPagination.resetPage()
  sectionPagination.resetPage()
  syncRouteQuery()
  loadMinutes()
}

async function selectRevision(targetRevision?: number) {
  const wantLatest =
    targetRevision === undefined ||
    (latestRevision.value > 0 && targetRevision === latestRevision.value)
  const nextSelected = wantLatest ? undefined : targetRevision

  if (
    !isRevising.value &&
    ((wantLatest && isViewingLatest.value) ||
      (!wantLatest && currentRevision.value === targetRevision))
  ) {
    return
  }

  const ok = await confirmDiscardDraft(
    '当前有未发布的修订草稿，切换版本将丢失这些修改，确认切换？'
  )
  if (!ok) return
  if (isRevising.value) exitRevisionState()

  selectedRevision.value = nextSelected
  sectionPagination.resetPage()
  syncRouteQuery()
  loadMinutes()
}

function backToLatestRevision() {
  selectRevision(undefined)
}

function handleBeforeUnload(e: BeforeUnloadEvent) {
  if (isRevising.value && hasDraftChanges.value) {
    e.preventDefault()
    e.returnValue = ''
  }
}

onBeforeRouteLeave(async () => {
  if (!isRevising.value || !hasDraftChanges.value) return true
  return confirmDiscardDraft('当前有未发布的纪要修订草稿，离开页面将丢失未发布内容，确认离开？')
})

onBeforeRouteUpdate(async (to, from) => {
  if (to.params.id === from.params.id) {
    if (syncingRouteQuery) return true
    const nextEdition = parseQueryEdition(to.query.edition)
    const nextRevision = parseQueryRevision(to.query.revision)
    const editionChanged = nextEdition !== edition.value
    const revisionChanged = nextRevision !== selectedRevision.value
    if (!editionChanged && !revisionChanged) return true
    const ok = await confirmDiscardDraft(
      '当前有未发布的纪要修订草稿，切换纪要版式或版本将丢失未发布内容，确认切换？'
    )
    if (!ok) return false
    if (isRevising.value) exitRevisionState()
    edition.value = nextEdition
    selectedRevision.value = nextRevision
    if (editionChanged) revPagination.resetPage()
    sectionPagination.resetPage()
    void loadMinutes()
    return true
  }
  if (!isRevising.value || !hasDraftChanges.value) return true
  return confirmDiscardDraft('当前有未发布的纪要修订草稿，切换会议将丢失未发布内容，确认切换？')
})

watch(
  () => route.params.id,
  (newId, oldId) => {
    if (newId && newId !== oldId) {
      exitRevisionState()
      meeting.value = null
      minutes.value = null
      edition.value = parseQueryEdition(route.query.edition)
      selectedRevision.value = parseQueryRevision(route.query.revision)
      revPagination.resetPage()
      sectionPagination.resetPage()
      loadMeeting()
      loadMinutes()
    }
  }
)

let offSync: (() => void) | null = null
onMounted(() => {
  window.addEventListener('beforeunload', handleBeforeUnload)
  loadMeeting()
  loadMinutes()
  offSync = store.onLiveSync((ev) => {
    const isSameMeeting = ev.meetingId === meetingId.value
    if (ev.kind === 'present') return
    let shouldSync = false
    if (isEnded.value) {
      shouldSync = ev.kind === 'meeting' && (!ev.meetingId || isSameMeeting)
    } else if (
      ev.kind === 'meeting' ||
      ev.kind === 'todo' ||
      ev.kind === 'event' ||
      ev.kind === 'project'
    ) {
      const affectsAgendaProject =
        !ev.projectId || (meeting.value?.projects || []).some((p) => p.id === ev.projectId)
      const draftProjectCatalogChange =
        meeting.value?.status === 'draft' && ev.kind === 'project'
      shouldSync =
        !ev.meetingId || isSameMeeting || affectsAgendaProject || draftProjectCatalogChange
    }
    if (!shouldSync) return
    if (isRevising.value) {
      // Protect active draft: notify instead of silently overwriting
      externalUpdateNotice.value = true
      return
    }
    loadMeeting()
    loadMinutes()
  })
})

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
  window.removeEventListener('beforeunload', handleBeforeUnload)
  minutesAbort?.abort()
  compareAbort?.abort()
  if (offSync) offSync()
  if (discardResolver) {
    discardResolver(false)
    discardResolver = null
  }
})

// Section checkbox controls (always operate on full checkedIndexes using real global index)
function isSectionChecked(realIndex: number): boolean {
  return checkedIndexes.value.includes(realIndex)
}

function toggleSection(realIndex: number) {
  const pos = checkedIndexes.value.indexOf(realIndex)
  if (pos >= 0) {
    checkedIndexes.value.splice(pos, 1)
  } else {
    checkedIndexes.value.push(realIndex)
    checkedIndexes.value.sort((a, b) => a - b)
  }
}

function selectAllSections() {
  checkedIndexes.value = allSections.value.map((_, idx) => idx)
}

function clearAllSections() {
  checkedIndexes.value = []
}

// Online revision controls
function startRevision() {
  if (!canStartRevise.value || !minutes.value) return
  const sourceSections = minutes.value.sections || []
  baseRevision.value = minutes.value.revision
  baselineSections.value = cloneSections(sourceSections)
  draftSections.value =
    sourceSections.length > 0
      ? sourceSections.map((sec) => ({
          uid: draftUidSeq++,
          heading: sec.heading,
          linesText: (sec.lines || []).join('\n')
        }))
      : [{ uid: draftUidSeq++, heading: '', linesText: '' }]
  validationError.value = ''
  invalidSectionUid.value = null
  conflictActive.value = false
  conflictMessage.value = ''
  externalUpdateNotice.value = false
  isRevising.value = true
  editorPagination.resetPage()
}

async function cancelRevision() {
  const ok = await confirmDiscardDraft('确定放弃当前未发布的修订草稿并退出修订模式吗？')
  if (!ok) return
  const hadExternalUpdate = externalUpdateNotice.value || conflictActive.value
  exitRevisionState()
  if (hadExternalUpdate) {
    loadMeeting()
    loadMinutes()
  }
}

function addDraftSection() {
  const nextItem: DraftSection = { uid: draftUidSeq++, heading: '', linesText: '' }
  draftSections.value.push(nextItem)
  const targetIndex = draftSections.value.length - 1
  nextTick(() => {
    editorPagination.goToIndex(targetIndex)
  })
}

function insertDraftSectionAfter(realIndex: number) {
  const nextItem: DraftSection = { uid: draftUidSeq++, heading: '', linesText: '' }
  const targetIndex = realIndex + 1
  draftSections.value.splice(targetIndex, 0, nextItem)
  nextTick(() => {
    editorPagination.goToIndex(targetIndex)
  })
}

function moveDraftSection(realIndex: number, delta: -1 | 1) {
  const targetIndex = realIndex + delta
  if (targetIndex < 0 || targetIndex >= draftSections.value.length) return
  const list = draftSections.value
  const item = list[realIndex]
  list.splice(realIndex, 1)
  list.splice(targetIndex, 0, item)
  editorPagination.goToIndex(targetIndex)
}

function removeDraftSection(realIndex: number) {
  if (draftSections.value.length <= 1) {
    store.toast('纪要至少需要保留 1 个段落', 'error')
    return
  }
  const removed = draftSections.value[realIndex]
  draftSections.value.splice(realIndex, 1)
  if (removed && invalidSectionUid.value === removed.uid) {
    invalidSectionUid.value = null
    validationError.value = ''
  }
}

function clearValidationIfMatch(uid: number) {
  if (invalidSectionUid.value === uid) {
    invalidSectionUid.value = null
    validationError.value = ''
  }
}

function onApplyMinutesDraft(doc: WritingGenerateResponse, done: () => void) {
  if (!isRevising.value || publishing.value) return
  const incoming: Array<{ heading: string; linesText: string }> = []
  for (const sec of doc.sections || []) {
    const heading = (sec.label || sec.key || '生成段落').trim()
    const lines = parseLinesText(sec.text || '')
      .filter((line) => line !== '—' && line !== '暂无可核实记录。' && line !== '暂无可核实记录')
    if (!heading || lines.length === 0) continue
    incoming.push({
      heading,
      linesText: lines.join('\n')
    })
  }
  if (doc.suggestions?.length) {
    const sugLines = doc.suggestions
      .map((s) => (s || '').trim())
      .filter((s) => s.length > 0 && s !== '暂无可核实记录。' && s !== '暂无可核实记录')
    if (sugLines.length > 0) {
      incoming.push({
        heading: '建议与下一步',
        linesText: sugLines.join('\n')
      })
    }
  }
  if (incoming.length === 0) {
    store.toast('当前生成结果暂无可核实记录，未改动纪要内容', 'info')
    return
  }
  if (incoming.some(item => item.heading.length > 255 || parseLinesText(item.linesText).some(line => line.length > 65535))) {
    store.toast('未追加，原修订内容已保留。请将标题控制在 255 字内、每行正文控制在 65535 字内再试。', 'error')
    return
  }

  const ok = window.confirm(
    `确认将 ${incoming.length} 个生成段落追加至当前纪要编辑区吗？（仅更新本地修订内容，不会自动发布新版本）`
  )
  if (!ok) return

  const hasOnlyEmptyPlaceholder =
    draftSections.value.length === 1 &&
    !draftSections.value[0].heading.trim() &&
    !draftSections.value[0].linesText.trim()

  const nextDraftItems: DraftSection[] = incoming.map((item) => ({
    uid: draftUidSeq++,
    heading: item.heading,
    linesText: item.linesText
  }))

  let firstAddedIdx = draftSections.value.length
  if (hasOnlyEmptyPlaceholder) {
    draftSections.value = nextDraftItems
    firstAddedIdx = 0
  } else {
    draftSections.value.push(...nextDraftItems)
  }
  validationError.value = ''
  invalidSectionUid.value = null
  editorPagination.goToIndex(firstAddedIdx)
  done()
  focusDraftField(`sec-lines-${nextDraftItems[0].uid}`)
  store.toast('已追加生成段落至当前纪要编辑区，请核对后手动发布', 'success')
}

function validateDraft(): boolean {
  validationError.value = ''
  invalidSectionUid.value = null
  if (draftSections.value.length === 0) {
    validationError.value = '纪要至少需要一个段落'
    store.toast(validationError.value, 'error')
    return false
  }
  for (let i = 0; i < draftSections.value.length; i++) {
    const sec = draftSections.value[i]
    const heading = sec.heading.trim()
    if (!heading) {
      invalidSectionUid.value = sec.uid
      validationError.value = `第 ${i + 1} 段标题不能为空`
      editorPagination.goToIndex(i)
      store.toast(validationError.value, 'error')
      return false
    }
    if (heading.length > 255) {
      invalidSectionUid.value = sec.uid
      validationError.value = `第 ${i + 1} 段标题不能超过 255 个字符（当前 ${heading.length} 字符）`
      editorPagination.goToIndex(i)
      store.toast(validationError.value, 'error')
      return false
    }
    const lines = parseLinesText(sec.linesText)
    for (let j = 0; j < lines.length; j++) {
      if (lines[j].length > 65535) {
        invalidSectionUid.value = sec.uid
        validationError.value = `第 ${i + 1} 段第 ${j + 1} 行正文长度超出限制`
        editorPagination.goToIndex(i)
        store.toast(validationError.value, 'error')
        return false
      }
    }
  }
  return true
}

function requestPublishRevision() {
  if (!isRevising.value || publishing.value) return
  if (!validateDraft()) return
  const payload = buildDraftPayload()
  if (sectionsEqual(payload, normalizeSections(baselineSections.value))) {
    store.toast('内容未发生变化，无需发布新版本', 'info')
    return
  }
  publishConfirmOpen.value = true
}

async function confirmPublishRevision() {
  if (!isRevising.value || publishing.value || !meetingId.value) return
  if (!validateDraft()) {
    publishConfirmOpen.value = false
    return
  }
  const payloadSections = buildDraftPayload()
  publishing.value = true
  try {
    const res = await api.reviseMinutes(meetingId.value, edition.value, {
      base_revision: baseRevision.value,
      sections: payloadSections
    })
    publishConfirmOpen.value = false
    minutes.value = res
    selectedRevision.value = undefined
    checkedIndexes.value = (res.sections || []).map((_, idx) => idx)
    revPagination.resetPage()
    sectionPagination.resetPage()
    exitRevisionState()
    syncRouteQuery()
    store.toast(`已发布新版本 v${res.revision}`, 'success')
    store.emitLiveSync('meeting', { meetingId: meetingId.value })
  } catch (err) {
    publishConfirmOpen.value = false
    if (err instanceof ApiError && err.status === 409) {
      // Strictly preserve user's unsaved draft on 409 conflict!
      conflictActive.value = true
      conflictMessage.value =
        err.message || '纪要已有新版本，请核对最新版后再提交'
      store.toast('版本已更新，草稿已保留，请先查看最新版核对', 'error', 4200)
      return
    }
    store.notifyError(err, '发布纪要新版本失败')
  } finally {
    publishing.value = false
  }
}

// Conflict / external-update read-only latest comparison modal
function closeLatestCompareModal() {
  compareAbort?.abort()
  compareAbort = null
  latestCompareOpen.value = false
}

async function openLatestCompareModal() {
  if (!meetingId.value) return
  comparePage.value = 1
  latestCompareOpen.value = true
  await fetchLatestForCompare()
}

async function fetchLatestForCompare() {
  if (!meetingId.value) return
  compareAbort?.abort()
  const controller = new AbortController()
  compareAbort = controller
  const seq = ++compareReqSeq
  loadingLatestCompare.value = true
  latestCompareError.value = ''
  latestSnapshot.value = null
  try {
    const res = await api.getMinutes(meetingId.value, edition.value, {
      signal: controller.signal
    })
    if (seq !== compareReqSeq || controller.signal.aborted) return
    latestSnapshot.value = res
  } catch (err) {
    if (seq !== compareReqSeq || controller.signal.aborted || isAbortError(err)) return
    latestCompareError.value =
      err instanceof ApiError ? err.message : '加载最新版纪要失败，请稍后重试'
  } finally {
    if (seq === compareReqSeq) {
      loadingLatestCompare.value = false
    }
  }
}

function adoptLatestBaseline() {
  if (!latestSnapshot.value || latestSnapshot.value.revision <= 0) return
  const nextLatest = latestSnapshot.value
  baseRevision.value = nextLatest.revision
  baselineSections.value = cloneSections(nextLatest.sections || [])
  // Keep draftSections untouched while refreshing surrounding metadata/history
  minutes.value = nextLatest
  checkedIndexes.value = (nextLatest.sections || []).map((_, idx) => idx)
  conflictActive.value = false
  conflictMessage.value = ''
  externalUpdateNotice.value = false
  closeLatestCompareModal()
  store.toast(
    `已按最新版 v${nextLatest.revision} 继续编辑，草稿已完整保留`,
    'success'
  )
}

// Export & Copy helpers
function sanitizeFileName(raw: string): string {
  return raw.replace(/[\\/:*?"<>|]/g, '-').trim()
}

function exportVersionSuffix(): string {
  return isEnded.value && currentRevision.value > 0 ? `-v${currentRevision.value}` : ''
}

function buildMarkdownText(): string {
  if (!minutes.value) return ''
  const parts: string[] = [`# ${minutes.value.title}`]
  if (meeting.value) {
    const metaItems = [
      `统计周期：${meeting.value.start_date} ~ ${meeting.value.end_date}`,
      `会议时间：${meeting.value.scheduled_at ? formatDateTime(meeting.value.scheduled_at).slice(0, 16) : '未设置'}`,
      `地点：${meeting.value.place || '未设置'}`,
      `主持人：${store.personName(meeting.value.host)}`,
      `参会人数：${(meeting.value.attendees || []).length} 人`
    ]
    if (isEnded.value && currentRevision.value > 0) {
      metaItems.push(`版本：v${currentRevision.value}`)
    }
    parts.push(`> ${metaItems.join(' · ')}`)
  }

  for (const sec of visibleSections.value) {
    parts.push(`## ${sec.heading}`)
    if (!sec.lines || sec.lines.length === 0) {
      parts.push('本期无')
    } else if (sec.heading === '会议概况') {
      parts.push(sec.lines.join('\n\n'))
    } else {
      parts.push(sec.lines.map((line) => `- ${line}`).join('\n'))
    }
  }

  return parts.join('\n\n') + '\n'
}

async function handleExportDocx() {
  if (!isEnded.value || !meetingId.value || exportingDocx.value || isRevising.value) return
  const validChecked = checkedIndexes.value
    .filter((idx) => idx >= 0 && idx < allSections.value.length)
    .sort((a, b) => a - b)
  if (validChecked.length === 0) {
    store.toast('请至少勾选一个内容段落后再导出', 'error')
    return
  }
  exportingDocx.value = true
  try {
    const selectedSections =
      validChecked.length < allSections.value.length ? validChecked : undefined
    const rev = currentRevision.value > 0 ? currentRevision.value : undefined
    const url = api.getMinutesDocxUrl(meetingId.value, edition.value, {
      revision: rev,
      sections: selectedSections
    })
    const baseTitle = sanitizeFileName(minutes.value?.title || `会议纪要-${meetingId.value}`)
    const fileName = `${baseTitle}-${edition.value}${exportVersionSuffix()}.docx`
    const res = await fetch(url, { credentials: 'same-origin', cache: 'no-store' })
    if (!res.ok) {
      if (res.status === 401 || res.status === 403) {
        clearListReads()
      }
      if (res.status === 401) {
        window.dispatchEvent(new Event(sessionUnauthorizedEvent))
      }
      let errMsg = `导出 Word 失败 (${res.status})`
      let parsed: unknown = null
      try {
        parsed = await res.json()
        if (parsed && typeof parsed === 'object' && 'error' in parsed && typeof parsed.error === 'string' && parsed.error) {
          errMsg = parsed.error
        }
      } catch {
        // ignore JSON parse failure
      }
      store.notifyError(new ApiError(errMsg, res.status, parsed))
      return
    }

    const blob = await res.blob()
    const blobUrl = URL.createObjectURL(blob)

    const a = document.createElement('a')
    a.href = blobUrl
    a.download = fileName
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(blobUrl)
    store.toast(
      rev ? `已导出 v${rev} 正式 Word 纪要 (.docx)` : '已导出正式 Word 纪要 (.docx)',
      'success'
    )
  } catch (err) {
    store.notifyError(err, '导出 Word 纪要失败')
  } finally {
    exportingDocx.value = false
  }
}

function handleExportMarkdown() {
  if (!isEnded.value || !minutes.value || isRevising.value) return
  if (visibleSections.value.length === 0) {
    store.toast('请至少勾选一个内容段落后再导出', 'error')
    return
  }
  const md = buildMarkdownText()
  const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' })
  const blobUrl = URL.createObjectURL(blob)
  const baseTitle = sanitizeFileName(minutes.value.title || `会议纪要-${meetingId.value}`)
  const a = document.createElement('a')
  a.href = blobUrl
  a.download = `${baseTitle}-${edition.value}${exportVersionSuffix()}.md`
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(blobUrl)
  store.toast(
    currentRevision.value > 0
      ? `已导出 v${currentRevision.value} 正式 Markdown 纪要 (.md)`
      : '已导出正式 Markdown 纪要 (.md)',
    'success'
  )
}

function selectManualCopyText() {
  const el = manualCopyTextareaRef.value
  if (!el) return
  el.focus()
  el.select()
  try {
    el.setSelectionRange(0, el.value.length)
  } catch {
    // ignore selection errors
  }
}

function closeManualCopyModal() {
  manualCopyModalOpen.value = false
}

async function handleCopyPreview() {
  if (!minutes.value || isRevising.value) return
  if (visibleSections.value.length === 0) {
    store.toast('请至少勾选一个内容段落后再复制', 'error')
    return
  }
  const md = buildMarkdownText()
  const copied = await copyText(md)
  if (copied) {
    store.toast(
      isEnded.value
        ? `纪要内容${currentRevision.value > 0 ? ` (v${currentRevision.value})` : ''}已复制到剪贴板`
        : '实时预览内容已复制到剪贴板',
      'success'
    )
    return
  }
  manualCopyText.value = md
  manualCopyModalOpen.value = true
  await nextTick()
  selectManualCopyText()
}
</script>

<template>
  <div>
    <!-- 顶部面包屑与操作栏 -->
    <div class="page-hd" style="flex-wrap: wrap; gap: var(--sp-3)">
      <div>
        <div class="t-sm t-3 mb-2">
          <RouterLink to="/meetings">会议中心</RouterLink>
          <span> / </span>
          <RouterLink :to="`/meetings/${meetingId}`">
            {{ meeting?.title || '会议详情' }}
          </RouterLink>
          <span> / </span>
          <span>会议纪要</span>
        </div>

        <div class="flex items-center gap-2" style="flex-wrap: wrap">
          <h1 class="t-h1" style="margin: 0">会议纪要</h1>
          <span v-if="meeting" class="tag tag-default">{{ meetingKindLabel(meeting.kind) }}</span>
          <span v-if="meeting" class="tag" :class="meetingStatusTagClass(meeting.status)">
            {{ meetingStatusLabel(meeting.status) }}
          </span>
          <span v-if="versionBadge" class="tag t-num" :class="versionBadge.tagClass">
            {{ versionBadge.label }}
          </span>
          <span v-if="isRevising" class="tag tag-warning t-num">
            修订中 · 基于 v{{ baseRevision }}
          </span>
        </div>
      </div>

      <div class="flex items-center gap-2" style="flex-wrap: wrap">
        <button
          type="button"
          class="btn"
          @click="router.push(`/meetings/${meetingId}`)"
        >
          ‹ 返回会议详情
        </button>

        <template v-if="isRevising">
          <button
            type="button"
            class="btn"
            :disabled="publishing"
            @click="cancelRevision"
          >
            取消修订
          </button>
          <button
            type="button"
            class="btn btn-primary"
            :disabled="publishing"
            @click="requestPublishRevision"
          >
            {{ publishing ? '发布中…' : `发布新版本 (v${baseRevision + 1})` }}
          </button>
        </template>

        <template v-else>
          <button
            v-if="canStartRevise"
            type="button"
            class="btn"
            @click="startRevision"
          >
            修订纪要
          </button>

          <button
            type="button"
            class="btn"
            :disabled="!minutes || loadingMinutes"
            @click="handleCopyPreview"
          >
            {{ isEnded ? '复制 Markdown' : '复制预览' }}
          </button>

          <button
            type="button"
            class="btn"
            :disabled="!isEnded || !minutes || loadingMinutes"
            :title="
              !isEnded
                ? '会议结束后可导出正式 Markdown 纪要'
                : '将当前版本勾选的段落导出为 .md 文件'
            "
            @click="handleExportMarkdown"
          >
            导出 Markdown (.md)
          </button>

          <button
            type="button"
            class="btn btn-primary"
            :disabled="!isEnded || !minutes || exportingDocx || loadingMinutes"
            :title="
              !isEnded
                ? '会议结束后可导出正式 Word 纪要'
                : '下载当前版本的正式 .docx Word 会议纪要'
            "
            @click="handleExportDocx"
          >
            {{ exportingDocx ? '导出中…' : '导出 Word (.docx)' }}
          </button>
        </template>
      </div>
    </div>

    <!-- 会议状态与版本提示横幅 -->
    <div v-if="!loadingMeeting && meeting && !isEnded" class="minutes-warn-banner">
      <div>
        <b>实时预览：</b>
        会议结束时冻结记录，之后可导出正式 Word 或 Markdown 纪要。
      </div>
      <RouterLink :to="`/meetings/${meetingId}`" class="link" style="margin-right: 0">
        返回会议详情 ›
      </RouterLink>
    </div>

    <div
      v-else-if="!loadingMeeting && meeting && isEnded && isViewingHistorical"
      class="minutes-history-banner"
    >
      <div>
        <b>历史版本 v{{ currentRevision }}（最新 v{{ latestRevision }}）：</b>
        仅支持查看与导出，修订请切回最新版。
      </div>
      <button type="button" class="btn btn-sm btn-primary" @click="backToLatestRevision">
        回到最新版 (v{{ latestRevision }})
      </button>
    </div>

    <div
      v-else-if="!loadingMeeting && meeting && isEnded && !isRevising"
      class="minutes-frozen-banner"
    >
      <span>
        <b>正式快照纪要<template v-if="versionBadge">（{{ versionBadge.label }}）</template>：</b>
        会议结束时已冻结记录，后续项目变更不影响纪要。
      </span>
    </div>

    <!-- 版本冲突提醒横幅（保留草稿，绝不覆盖） -->
    <div v-if="isRevising && conflictActive" class="minutes-conflict-banner" role="alert">
      <div class="conflict-copy">
        <b>版本已更新，草稿已保留，请核对最新版：</b>
        <span>
          {{ conflictMessage }}（当前草稿基于 v{{ baseRevision }}）。
        </span>
      </div>
      <button type="button" class="btn btn-sm btn-danger" @click="openLatestCompareModal">
        查看最新版
      </button>
    </div>

    <!-- 外部实时同步更新提示横幅（修订中不静默覆盖） -->
    <div
      v-else-if="isRevising && externalUpdateNotice"
      class="minutes-warn-banner"
      role="status"
    >
      <div>
        <b>会议记录已更新。</b>
        为保留草稿，已暂停自动刷新。
      </div>
      <button type="button" class="btn btn-sm" @click="openLatestCompareModal">
        查看最新版
      </button>
    </div>

    <!-- 会议纪要 AI 整理 -->
    <AiWritingPanel
      scene="minutes"
      :meeting-id="meetingId"
      :edition="edition"
      :revision="activeRevisionNumber"
      compact
      :default-open="false"
      title="AI 整理会议纪要"
      generate-label="AI 生成纪要"
      regenerate-label="重新生成"
      :apply-label="isRevising ? '追加至当前纪要编辑区' : ''"
      class="mb-4"
      @apply="onApplyMinutesDraft"
    />

    <div class="minutes-layout">
      <!-- 左侧控制面板：版式切换 + 版本历史 + 段落勾选 -->
      <aside class="minutes-side panel">
        <div class="side-title">纪要版式</div>
        <div class="edition-list" role="radiogroup" aria-label="纪要版式选择">
          <button
            type="button"
            role="radio"
            :aria-checked="edition === 'execution'"
            class="edition-opt"
            :class="{ active: edition === 'execution' }"
            @click="selectEdition('execution')"
          >
            <span class="radio-dot" :class="{ checked: edition === 'execution' }" aria-hidden="true" />
            <div class="opt-body">
              <div class="opt-name">执行版</div>
              <div class="opt-desc">含概况、结论及按跟进人分组待办</div>
            </div>
          </button>

          <button
            type="button"
            role="radio"
            :aria-checked="edition === 'km'"
            class="edition-opt"
            :class="{ active: edition === 'km' }"
            @click="selectEdition('km')"
          >
            <span class="radio-dot" :class="{ checked: edition === 'km' }" aria-hidden="true" />
            <div class="opt-body">
              <div class="opt-name">KM 版</div>
              <div class="opt-desc">按项目聚合进展、风险与待办明细</div>
            </div>
          </button>
        </div>

        <!-- 版本历史（会议已结束时展示，执行版与 KM 版各自独立） -->
        <template v-if="isEnded">
          <div class="divider" />

          <div class="flex items-center justify-between mb-2">
            <span class="side-title" style="margin-bottom: 0">
              版本历史（{{ revisions.length }}）
            </span>
            <span v-if="latestRevision > 0" class="t-xs t-3 t-num">
              最新 v{{ latestRevision }}
            </span>
          </div>

          <div v-if="loadingMinutes && revisions.length === 0" class="mt-2">
            <div class="skeleton" style="width: 78%" />
            <div class="skeleton" style="width: 64%" />
          </div>

          <div v-else-if="revisions.length === 0" class="t-xs t-3">
            暂无版本历史记录
          </div>

          <template v-else>
            <div class="rev-list">
              <button
                v-for="rev in revPagination.items.value"
                :key="`${edition}-rev-${rev.revision}`"
                type="button"
                class="rev-item"
                :class="{ active: rev.revision === currentRevision }"
                @click="selectRevision(rev.revision)"
              >
                <div class="rev-item-top">
                  <span class="rev-ver t-num">v{{ rev.revision }}</span>
                  <div class="flex items-center gap-1">
                    <span v-if="rev.revision === 1" class="tag tag-default rev-tag">原版</span>
                    <span
                      v-if="rev.revision === latestRevision"
                      class="tag tag-processing rev-tag"
                    >
                      最新
                    </span>
                  </div>
                </div>
                <div class="rev-meta ellipsis" :title="revisionEditorName(rev.editor)">
                  {{ revisionEditorName(rev.editor) }}
                </div>
                <div class="rev-time t-num">
                  {{ formatDateTime(rev.at) }}
                </div>
              </button>
            </div>

            <CompactPagination
              v-model:page="revPagination.page.value"
              :page-size="revPagination.pageSize.value"
              :total="revPagination.total.value"
              unit="个版本"
              compact
            />
          </template>
        </template>

        <div class="divider" />

        <!-- 内容段落勾选长列表（分页，翻页不丢勾选） -->
        <div class="flex items-center justify-between mb-2">
          <span class="side-title" style="margin-bottom: 0">
            内容段落（{{ visibleSections.length }}/{{ allSections.length }}）
          </span>
          <div class="flex gap-1">
            <button
              type="button"
              class="btn btn-text btn-sm"
              style="padding: 0 4px"
              :disabled="isRevising || allSections.length === 0"
              @click="selectAllSections"
            >
              全选
            </button>
            <button
              type="button"
              class="btn btn-text btn-sm"
              style="padding: 0 4px"
              :disabled="isRevising || allSections.length === 0"
              @click="clearAllSections"
            >
              清空
            </button>
          </div>
        </div>

        <div class="t-xs t-3 mb-2">
          <template v-if="isRevising">
            修订中不可调整导出范围
          </template>
          <template v-else>
            取消勾选仅影响预览和导出，不改变原记录
          </template>
        </div>

        <div v-if="loadingMinutes" class="mt-2">
          <div class="skeleton" style="width: 80%" />
          <div class="skeleton" style="width: 65%" />
          <div class="skeleton" style="width: 72%" />
        </div>

        <template v-else>
          <div class="section-checks" :class="{ 'is-disabled': isRevising }">
            <label
              v-for="{ item: sec, index } in sectionPagination.indexedItems.value"
              :key="`${edition}-${currentRevision}-${index}-${sec.heading}`"
              class="sec-chk"
            >
              <input
                type="checkbox"
                :checked="isSectionChecked(index)"
                :disabled="isRevising"
                @change="toggleSection(index)"
              />
              <span class="sec-idx t-num">{{ index + 1 }}.</span>
              <span class="ellipsis" :title="sec.heading">{{ sec.heading }}</span>
            </label>
          </div>

          <CompactPagination
            v-model:page="sectionPagination.page.value"
            :page-size="sectionPagination.pageSize.value"
            :total="sectionPagination.total.value"
            unit="段"
            compact
          />
        </template>
      </aside>

      <!-- 右侧纸张式正文预览 / 在线修订编辑区 -->
      <section class="minutes-paper">
        <div v-if="loadingMinutes && !isRevising" style="padding: var(--sp-4)">
          <div class="skeleton" style="width: 50%; height: 24px; margin: 0 auto 20px" />
          <div class="skeleton" style="width: 90%" />
          <div class="skeleton" style="width: 82%" />
          <div class="skeleton" style="width: 76%" />
        </div>

        <div v-else-if="!minutes" class="empty">
          <div class="ico">◈</div>
          <p>未能读取此版本的会议纪要</p>
          <button type="button" class="btn btn-sm" @click="loadMinutes">重新读取纪要</button>
        </div>

        <!-- 在线修订模式 -->
        <template v-else-if="isRevising">
          <div class="editor-hd">
            <div>
              <div class="flex items-center gap-2" style="flex-wrap: wrap">
                <h2 class="t-h2" style="margin: 0">在线修订：{{ minutes.title }}</h2>
                <span class="tag tag-warning t-num">基于 v{{ baseRevision }} → 发布 v{{ baseRevision + 1 }}</span>
              </div>
              <div class="t-xs t-3 mt-2">
                共 <b class="t-1 t-num">{{ draftSections.length }}</b> 段 · 翻页保留草稿，发布后记入审计日志
              </div>
            </div>

            <div class="flex items-center gap-2" style="flex-wrap: wrap">
              <button
                type="button"
                class="btn btn-sm"
                :disabled="publishing"
                @click="addDraftSection"
              >
                + 新增段落
              </button>
              <button
                v-if="conflictActive || externalUpdateNotice"
                type="button"
                class="btn btn-sm"
                @click="openLatestCompareModal"
              >
                查看最新版
              </button>
            </div>
          </div>

          <div v-if="validationError" class="editor-error-bar" role="alert">
            {{ validationError }}
          </div>

          <div class="editor-list">
            <div
              v-for="{ item: sec, index } in editorPagination.indexedItems.value"
              :key="sec.uid"
              class="editor-card"
              :class="{ 'is-invalid': invalidSectionUid === sec.uid }"
            >
              <div class="editor-card-hd">
                <div class="flex items-center gap-2">
                  <span class="editor-seq t-num">#{{ index + 1 }}</span>
                  <span class="t-xs t-3">
                    {{ parseLinesText(sec.linesText).length }} 行正文
                  </span>
                </div>

                <div class="flex items-center gap-1" style="flex-wrap: wrap">
                  <button
                    type="button"
                    class="btn btn-sm"
                    :disabled="index === 0 || publishing"
                    title="上移一段"
                    @click="moveDraftSection(index, -1)"
                  >
                    ↑ 上移
                  </button>
                  <button
                    type="button"
                    class="btn btn-sm"
                    :disabled="index === draftSections.length - 1 || publishing"
                    title="下移一段"
                    @click="moveDraftSection(index, 1)"
                  >
                    ↓ 下移
                  </button>
                  <button
                    type="button"
                    class="btn btn-sm"
                    :disabled="publishing"
                    title="在此段下方插入新段落"
                    @click="insertDraftSectionAfter(index)"
                  >
                    + 下方插入
                  </button>
                  <button
                    type="button"
                    class="btn btn-sm editor-del-btn"
                    :disabled="draftSections.length <= 1 || publishing"
                    :title="
                      draftSections.length <= 1 ? '纪要至少保留 1 个段落' : '删除该段落'
                    "
                    @click="removeDraftSection(index)"
                  >
                    删除
                  </button>
                </div>
              </div>

              <div class="editor-field">
                <label class="form-label" :for="`sec-heading-${sec.uid}`">
                  段落标题 <span class="req">*</span>
                  <span class="t-xs t-3 t-num" style="margin-left: 6px">
                    ({{ sec.heading.trim().length }}/255)
                  </span>
                </label>
                <input
                  :id="`sec-heading-${sec.uid}`"
                  v-model="sec.heading"
                  type="text"
                  class="input"
                  :class="{ 'input-error': invalidSectionUid === sec.uid }"
                  maxlength="255"
                  placeholder="请输入段落标题（必填，不超过 255 字）"
                  @input="clearValidationIfMatch(sec.uid)"
                />
              </div>

              <div class="editor-field" style="margin-bottom: 0">
                <label class="form-label" :for="`sec-lines-${sec.uid}`">
                  段落正文（每行一条内容）
                </label>
                <textarea
                  :id="`sec-lines-${sec.uid}`"
                  v-model="sec.linesText"
                  class="textarea editor-textarea"
                  rows="4"
                  placeholder="每行一条内容，空行自动忽略"
                  @input="clearValidationIfMatch(sec.uid)"
                />
              </div>
            </div>
          </div>

          <CompactPagination
            v-model:page="editorPagination.page.value"
            :page-size="editorPagination.pageSize.value"
            :total="editorPagination.total.value"
            unit="段"
          />

          <div class="editor-ft">
            <button
              type="button"
              class="btn"
              :disabled="publishing"
              @click="addDraftSection"
            >
              + 新增段落
            </button>
            <div class="flex items-center gap-2">
              <button
                type="button"
                class="btn"
                :disabled="publishing"
                @click="cancelRevision"
              >
                取消修订
              </button>
              <button
                type="button"
                class="btn btn-primary"
                :disabled="publishing"
                @click="requestPublishRevision"
              >
                {{ publishing ? '发布中…' : `发布新版本 (v${baseRevision + 1})` }}
              </button>
            </div>
          </div>
        </template>

        <!-- 只读正文预览模式（正文阅读区不强制拆页） -->
        <template v-else>
          <header class="paper-hd">
            <div class="paper-title-row">
              <h2 class="paper-title">{{ minutes.title }}</h2>
              <span v-if="versionBadge" class="tag t-num" :class="versionBadge.tagClass">
                {{ versionBadge.label }}
              </span>
            </div>

            <div v-if="meeting" class="paper-meta">
              <span>统计周期：{{ meeting.start_date }} ~ {{ meeting.end_date }}</span>
              <span>·</span>
              <span>
                会议时间：
                {{ meeting.scheduled_at ? formatDateTime(meeting.scheduled_at).slice(0, 16) : '未排期' }}
              </span>
              <span>·</span>
              <span>地点：{{ meeting.place || '未设置' }}</span>
              <span>·</span>
              <span>主持人：{{ store.personName(meeting.host) }}</span>
              <span>·</span>
              <span>参会 {{ (meeting.attendees || []).length }} 人</span>
            </div>

            <div v-if="isEnded && currentRevisionMeta" class="paper-rev-meta">
              <span>当前版本：<b class="t-num t-1">v{{ currentRevisionMeta.revision }}</b></span>
              <span>·</span>
              <span>
                {{ currentRevisionMeta.editor ? '修订人' : '来源' }}：
                {{ revisionEditorName(currentRevisionMeta.editor) }}
              </span>
              <span>·</span>
              <span>时间：<span class="t-num">{{ formatDateTime(currentRevisionMeta.at) }}</span></span>
            </div>
          </header>

          <div v-if="visibleSections.length === 0" class="empty" style="padding: var(--sp-8)">
            <p>请在左侧勾选要预览的段落</p>
            <button type="button" class="btn btn-sm" @click="selectAllSections">恢复全选</button>
          </div>

          <div v-else class="paper-body">
            <article
              v-for="(sec, idx) in visibleSections"
              :key="`${edition}-${currentRevision}-sec-${idx}-${sec.heading}`"
              class="paper-sec"
            >
              <h3 class="sec-heading">{{ sec.heading }}</h3>

              <p v-if="!sec.lines || sec.lines.length === 0" class="t-3">本期无</p>

              <template v-else-if="sec.heading === '会议概况'">
                <p v-for="(line, lIdx) in sec.lines" :key="lIdx" class="sec-para">
                  {{ line }}
                </p>
              </template>

              <ul v-else class="sec-list">
                <li v-for="(line, lIdx) in sec.lines" :key="lIdx">
                  {{ line }}
                </li>
              </ul>
            </article>
          </div>
        </template>
      </section>
    </div>

    <!-- 发布新版本二次确认弹窗 -->
    <AppModal
      :open="publishConfirmOpen"
      title="确认发布会议纪要新版本"
      width="500px"
      :dismissible="!publishing"
      @close="publishConfirmOpen = false"
    >
      <div class="confirm-body">
        <p class="mb-3">
          即将为 <b>{{ editionLabel }}</b> 基于
          <b class="t-num">v{{ baseRevision }}</b> 发布新版本
          <b class="t-num t-primary">v{{ baseRevision + 1 }}</b>（共
          <b class="t-num">{{ draftSections.length }}</b> 个段落）。
        </p>
        <div class="confirm-notice">
          <div>· 历史版本（含原版 v1）将完整保留，随时可查看与导出。</div>
          <div>· 发布将记录修订人与时间，并写入变更审计日志。</div>
        </div>
      </div>

      <template #footer>
        <button
          type="button"
          class="btn"
          :disabled="publishing"
          @click="publishConfirmOpen = false"
        >
          取消
        </button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="publishing"
          @click="confirmPublishRevision"
        >
          {{ publishing ? '发布中…' : `确认发布 v${baseRevision + 1}` }}
        </button>
      </template>
    </AppModal>

    <!-- 409 冲突 / 外部更新：查看最新版只读对比弹窗 -->
    <AppModal
      :open="latestCompareOpen"
      title="查看最新版并核对草稿"
      width="940px"
      @close="closeLatestCompareModal"
    >
      <div v-if="loadingLatestCompare" class="mt-2">
        <div class="skeleton" style="width: 45%; height: 18px" />
        <div class="skeleton" style="width: 90%" />
        <div class="skeleton" style="width: 82%" />
      </div>

      <div v-else-if="latestCompareError" class="empty" style="padding: var(--sp-6)">
        <p class="t-error">{{ latestCompareError }}</p>
        <button type="button" class="btn btn-sm" @click="fetchLatestForCompare">重试加载</button>
      </div>

      <template v-else-if="latestSnapshot">
        <div class="compare-summary">
          <div>
            当前最新版为 <b class="t-num t-primary">v{{ latestSnapshot.revision }}</b>
            <template v-if="latestCompareMeta">
              （{{ revisionEditorName(latestCompareMeta.editor) }} ·
              <span class="t-num">{{ formatDateTime(latestCompareMeta.at) }}</span>）
            </template>
            ；您正在基于 <b class="t-num">v{{ baseRevision }}</b> 编辑。
          </div>
          <div class="t-xs t-3 mt-2">
            核对无误后，可按 v{{ latestSnapshot.revision }} 保留草稿继续编辑或发布。
          </div>
        </div>

        <div class="compare-grid">
          <div class="compare-col">
            <div class="compare-col-hd">
              <span>最新版 v{{ latestSnapshot.revision }}（只读）</span>
              <span class="t-xs t-3 t-num">{{ latestCompareSections.length }} 段</span>
            </div>
            <div class="compare-col-bd">
              <div
                v-for="(sec, idx) in latestCompareSections.slice(compareOffset, compareOffset + comparePageSize)"
                :key="`latest-${idx}-${sec.heading}`"
                class="compare-sec"
              >
                <div class="compare-sec-title">
                  <span class="t-num t-3">{{ compareOffset + idx + 1 }}.</span> {{ sec.heading }}
                </div>
                <p v-if="!sec.lines || sec.lines.length === 0" class="t-xs t-3">本期无</p>
                <ul v-else class="compare-sec-lines">
                  <li v-for="(line, lIdx) in sec.lines" :key="lIdx">{{ line }}</li>
                </ul>
              </div>
            </div>
          </div>

          <div class="compare-col">
            <div class="compare-col-hd">
              <span>我的本地草稿（基于 v{{ baseRevision }}）</span>
              <span class="t-xs t-3 t-num">{{ draftCompareSections.length }} 段</span>
            </div>
            <div class="compare-col-bd">
              <div
                v-for="(sec, idx) in draftCompareSections.slice(compareOffset, compareOffset + comparePageSize)"
                :key="`draft-${idx}-${sec.heading}`"
                class="compare-sec"
              >
                <div class="compare-sec-title">
                  <span class="t-num t-3">{{ compareOffset + idx + 1 }}.</span>
                  {{ sec.heading || '（未填标题）' }}
                </div>
                <p v-if="!sec.lines || sec.lines.length === 0" class="t-xs t-3">本期无</p>
                <ul v-else class="compare-sec-lines">
                  <li v-for="(line, lIdx) in sec.lines" :key="lIdx">{{ line }}</li>
                </ul>
              </div>
            </div>
          </div>
        </div>
        <CompactPagination v-model:page="comparePage" :page-size="comparePageSize" :total="compareCount" unit="段" compact />
      </template>

      <template #footer>
        <button type="button" class="btn" @click="closeLatestCompareModal">关闭</button>
        <button
          v-if="latestSnapshot && latestSnapshot.revision > 0"
          type="button"
          class="btn btn-primary"
          @click="adoptLatestBaseline"
        >
          按 v{{ latestSnapshot.revision }} 继续编辑
        </button>
      </template>
    </AppModal>

    <!-- 手动复制纪要内容兜底弹窗 -->
    <AppModal
      :open="manualCopyModalOpen"
      :title="isEnded ? '手动复制 Markdown 纪要' : '手动复制纪要预览'"
      width="680px"
      @close="closeManualCopyModal"
    >
      <p class="t-sm t-2 mb-3">
        未能自动复制到剪贴板，请按 Ctrl/Cmd+C 复制下方内容
      </p>
      <textarea
        ref="manualCopyTextareaRef"
        :value="manualCopyText"
        readonly
        rows="12"
        class="textarea manual-copy-textarea"
        aria-label="纪要 Markdown 内容"
      />
      <template #footer>
        <button type="button" class="btn" @click="selectManualCopyText">全选</button>
        <button type="button" class="btn btn-primary" @click="closeManualCopyModal">关闭</button>
      </template>
    </AppModal>

    <!-- 未保存修订草稿离开/切换确认弹窗 -->
    <AppModal
      :open="discardModalOpen"
      title="未发布修订草稿提醒"
      width="460px"
      @close="resolveDiscardModal(false)"
    >
      <p class="t-body t-1">{{ discardModalMessage }}</p>
      <template #footer>
        <button type="button" class="btn" @click="resolveDiscardModal(false)">
          留在当前编辑
        </button>
        <button type="button" class="btn btn-danger" @click="resolveDiscardModal(true)">
          放弃草稿并继续
        </button>
      </template>
    </AppModal>
  </div>
</template>

<style scoped>
.minutes-warn-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  border-radius: var(--radius);
  padding: var(--sp-3) var(--sp-4);
  font-size: var(--fs-sm);
  margin-bottom: var(--sp-4);
}

.minutes-history-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  border-radius: var(--radius);
  padding: var(--sp-3) var(--sp-4);
  font-size: var(--fs-sm);
  margin-bottom: var(--sp-4);
}

.minutes-frozen-banner {
  background: var(--success-bg);
  border: 1px solid var(--success-border);
  color: var(--success-text);
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-4);
  font-size: var(--fs-sm);
  margin-bottom: var(--sp-4);
}

.minutes-conflict-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-3);
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
  border-radius: var(--radius);
  padding: var(--sp-3) var(--sp-4);
  font-size: var(--fs-sm);
  margin-bottom: var(--sp-4);
}

.conflict-copy {
  flex: 1;
  min-width: 240px;
}

.minutes-layout {
  display: flex;
  gap: var(--sp-5);
  align-items: flex-start;
}

.minutes-side {
  width: clamp(260px, 20vw, 360px);
  flex-shrink: 0;
  padding: var(--sp-4);
}

@media (max-width: 960px) {
  .minutes-layout {
    flex-direction: column;
  }
  .minutes-side {
    width: 100%;
  }
}

.side-title {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-2);
  margin-bottom: var(--sp-2);
}

.edition-list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.edition-opt {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-2);
  width: 100%;
  text-align: left;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  cursor: pointer;
  transition: 0.15s;
}

.edition-opt:hover {
  border-color: var(--primary-border);
}

.edition-opt.active {
  border-color: var(--primary);
  background: var(--primary-bg);
}

.radio-dot {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  border: 1.5px solid var(--border);
  background: var(--bg-card);
  margin-top: 3px;
  flex-shrink: 0;
  position: relative;
}

.radio-dot.checked {
  border-color: var(--primary);
}

.radio-dot.checked::after {
  content: '';
  position: absolute;
  inset: 3px;
  border-radius: 50%;
  background: var(--primary);
}

.opt-body {
  min-width: 0;
  flex: 1;
}

.opt-name {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
}

.edition-opt.active .opt-name {
  color: var(--primary);
}

.opt-desc {
  font-size: var(--fs-xs);
  color: var(--text-3);
  line-height: 1.45;
  margin-top: 2px;
}

.rev-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.rev-item {
  width: 100%;
  text-align: left;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-card);
  cursor: pointer;
  transition: 0.15s;
}

.rev-item:hover {
  border-color: var(--primary-border);
  background: var(--bg-hover);
}

.rev-item.active {
  border-color: var(--primary);
  background: var(--primary-bg);
}

.rev-item-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
}

.rev-ver {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
}

.rev-item.active .rev-ver {
  color: var(--primary);
}

.rev-tag {
  min-height: var(--ctl-xs);
  height: auto;
  padding: 0.1em 6px;
  font-size: calc(var(--fs-xs) * 0.92);
}

.rev-meta {
  font-size: var(--fs-xs);
  color: var(--text-2);
  margin-top: 3px;
}

.rev-time {
  font-size: calc(var(--fs-xs) * 0.92);
  color: var(--text-3);
  margin-top: 2px;
}

.section-checks {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.section-checks.is-disabled {
  opacity: 0.55;
}

.sec-chk {
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: var(--ctl-sm);
  padding: 0.2em 6px;
  border-radius: var(--radius-sm);
  font-size: var(--fs-sm);
  color: var(--text-1);
  cursor: pointer;
}

.section-checks.is-disabled .sec-chk {
  cursor: not-allowed;
}

.sec-chk:hover {
  background: var(--bg-hover);
}

.sec-idx {
  font-size: var(--fs-xs);
  color: var(--text-3);
  flex-shrink: 0;
}

.minutes-paper {
  flex: 1;
  min-width: 0;
  max-width: clamp(860px, 60vw, 1280px);
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-1);
  padding: var(--sp-8) var(--sp-10);
  line-height: 1.85;
}

@media (max-width: 768px) {
  .minutes-paper {
    padding: var(--sp-5);
  }
}

.paper-hd {
  text-align: center;
  padding-bottom: var(--sp-5);
  margin-bottom: var(--sp-5);
  border-bottom: 1px solid var(--border-2);
}

.paper-title-row {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-bottom: var(--sp-2);
}

.paper-title {
  font-size: var(--fs-h2);
  font-weight: 600;
  color: var(--text-1);
  margin: 0;
  word-break: break-word;
}

.paper-meta {
  display: flex;
  justify-content: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-3);
}

.paper-rev-meta {
  display: flex;
  justify-content: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-top: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-2);
}

.paper-sec {
  margin-bottom: var(--sp-5);
}

.sec-heading {
  font-size: var(--fs-h3);
  font-weight: 600;
  color: var(--text-1);
  padding-left: var(--sp-2);
  border-left: 3px solid var(--primary);
  margin-bottom: var(--sp-2);
}

.sec-para {
  font-size: var(--fs-body);
  color: var(--text-1);
  margin-bottom: var(--sp-2);
}

.sec-list {
  list-style: disc;
  padding-left: var(--sp-5);
  font-size: var(--fs-body);
  color: var(--text-1);
}

.sec-list li {
  margin-bottom: 6px;
  word-break: break-word;
}

/* 在线修订编辑器 */
.editor-hd {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-3);
  padding-bottom: var(--sp-4);
  margin-bottom: var(--sp-4);
  border-bottom: 1px solid var(--border-2);
}

.editor-error-bar {
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-3);
  font-size: var(--fs-sm);
  margin-bottom: var(--sp-3);
}

.editor-list {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.editor-card {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: var(--sp-4);
  background: var(--bg-page);
  transition: border-color 0.15s;
}

.editor-card.is-invalid {
  border-color: var(--error);
  background: var(--error-bg);
}

.editor-card-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
}

.editor-seq {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 2.2em;
  min-height: var(--ctl-xs);
  height: auto;
  padding: 0.1em 6px;
  border-radius: var(--radius-sm);
  background: var(--primary-bg);
  color: var(--primary);
  font-size: var(--fs-xs);
  font-weight: 600;
}

.editor-del-btn:not([disabled]) {
  color: var(--error);
  border-color: var(--error-border);
}

.editor-del-btn:not([disabled]):hover {
  background: var(--error-bg);
  border-color: var(--error);
  color: var(--error-text);
}

.editor-field {
  margin-bottom: var(--sp-3);
}

.editor-textarea {
  min-height: 96px;
  line-height: 1.6;
}

.editor-ft {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-3);
  margin-top: var(--sp-4);
  padding-top: var(--sp-4);
  border-top: 1px solid var(--border-2);
}

/* 发布确认弹窗 */
.confirm-body {
  font-size: var(--fs-body);
  color: var(--text-1);
}

.confirm-notice {
  background: var(--bg-hover);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: var(--sp-3);
  font-size: var(--fs-sm);
  color: var(--text-2);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

/* 409 冲突对比弹窗 */
.compare-summary {
  background: var(--info-bg);
  border: 1px solid var(--primary-border);
  border-radius: var(--radius);
  padding: var(--sp-3);
  font-size: var(--fs-sm);
  color: var(--text-1);
  margin-bottom: var(--sp-4);
}

.compare-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--sp-3);
}

@media (max-width: 768px) {
  .compare-grid {
    grid-template-columns: 1fr;
  }
}

.compare-col {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.compare-col-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--sp-2) var(--sp-3);
  background: var(--bg-hover);
  border-bottom: 1px solid var(--border);
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
}

.compare-col-bd {
  padding: var(--sp-3);
  max-height: 46vh;
  overflow-y: auto;
  background: var(--bg-card);
}

.compare-sec {
  margin-bottom: var(--sp-3);
  padding-bottom: var(--sp-3);
  border-bottom: 1px solid var(--border-2);
}

.compare-sec:last-child {
  margin-bottom: 0;
  padding-bottom: 0;
  border-bottom: none;
}

.compare-sec-title {
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-1);
  margin-bottom: 4px;
  word-break: break-word;
}

.compare-sec-lines {
  list-style: disc;
  padding-left: var(--sp-4);
  font-size: var(--fs-xs);
  color: var(--text-2);
  line-height: 1.6;
}

.compare-sec-lines li {
  margin-bottom: 2px;
  word-break: break-word;
}

.manual-copy-textarea {
  width: 100%;
  min-height: 240px;
  max-height: 56vh;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: var(--fs-xs);
  line-height: 1.6;
}
</style>
