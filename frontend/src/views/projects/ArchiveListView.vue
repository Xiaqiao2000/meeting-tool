<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, useId, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import ProgressBar from '@/components/ProgressBar.vue'
import ProjectNavigator from './ProjectNavigator.vue'
import { api, ApiError } from '@/api/client'
import type { Project, ProjectListItem } from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { buildProjectDetailLocation } from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import { calcRate, formatDateTime, projectStatusLabel, projectStatusTagClass } from '@/utils/format'
import { manualPopover } from '@/utils/nativePopover'

type ArchiveViewTab = 'archived' | 'deleted'
type ArchiveScope = 'related' | 'all' | 'reported' | 'followed'
type ArchiveStatusFilter = '' | 'completed' | 'paused'

const store = useAppStore()
const route = useRoute()
const router = useRouter()

const loading = ref(true)
const deletedLoading = ref(false)
const allProjects = ref<ProjectListItem[]>([])
const deletedProjects = ref<ProjectListItem[]>([])
const busyProjectIds = ref<Set<number>>(new Set())

const viewTab = ref<ArchiveViewTab>('archived')
const activeGroupId = ref<number | null>(null)
const activeScope = ref<ArchiveScope>('related')
const activeStatus = ref<ArchiveStatusFilter>('')
const deletedKeyword = ref('')

const draftFilter = reactive({
  keyword: '',
  reporter: '',
  follower: ''
})

const appliedFilter = reactive({
  keyword: '',
  reporter: '',
  follower: ''
})

const deleteModal = reactive({
  open: false,
  project: null as ProjectListItem | null,
  confirmName: '',
  error: '',
  submitting: false
})

const canConfirmDelete = computed(() =>
  Boolean(
    deleteModal.project &&
      deleteModal.confirmName.trim() === deleteModal.project.name.trim() &&
      !deleteModal.submitting
  )
)

const canAccessRecycleBin = computed(() => store.canDeleteProject())
const currentUserId = computed(() => store.state.user?.id || '')

const archivedProjects = computed<ProjectListItem[]>(() =>
  allProjects.value.filter((p) => store.isArchivedProject(p))
)

const peopleOptions = computed(() => store.selectableBusinessPeople.value)

function isEventsProject(proj: Project): boolean {
  if (proj.group_kind !== undefined) {
    return proj.group_kind === 'events'
  }
  if (proj.group_id !== null && proj.group_id !== undefined) {
    return store.state.groups.find((g) => g.id === proj.group_id)?.kind === 'events'
  }
  return false
}

function isMyFollowed(proj: Project): boolean {
  return Boolean(currentUserId.value && (proj.followers || []).includes(currentUserId.value))
}

function matchesScope(proj: Project, scope: ArchiveScope): boolean {
  if (scope === 'all') return true
  if (scope === 'related') return store.involvesProject(proj)
  if (scope === 'reported') return store.isProjectReporter(proj)
  return isMyFollowed(proj)
}

function markProjectBusy(id: number, busy: boolean) {
  const next = new Set(busyProjectIds.value)
  if (busy) next.add(id)
  else next.delete(id)
  busyProjectIds.value = next
}

const totalArchivedCount = computed(() => archivedProjects.value.length)

const groupCapsules = computed(() => {
  const counts = new Map<number, number>()
  for (const project of archivedProjects.value) {
    if (project.group_id !== null) {
      counts.set(project.group_id, (counts.get(project.group_id) ?? 0) + 1)
    }
  }
  return store.activeGroups.value.map((g) => ({
    id: g.id,
    name: g.name,
    kind: g.kind || 'standard',
    count: counts.get(g.id) ?? 0
  }))
})

// Base list filtered by active group (used for real-time capsule counters)
const groupFilteredArchived = computed(() => {
  if (activeGroupId.value === null) return archivedProjects.value
  return archivedProjects.value.filter((p) => p.group_id === activeGroupId.value)
})

const scopeCounts = computed(() => {
  const base = groupFilteredArchived.value
  return {
    related: base.filter((p) => store.involvesProject(p)).length,
    all: base.length,
    reported: base.filter((p) => store.isProjectReporter(p)).length,
    followed: base.filter((p) => isMyFollowed(p)).length
  }
})

const scopeFilteredArchived = computed(() =>
  groupFilteredArchived.value.filter((p) => matchesScope(p, activeScope.value))
)

const statusCounts = computed(() => {
  const base = scopeFilteredArchived.value
  return {
    completed: base.filter((p) => p.status === 'completed').length,
    paused: base.filter((p) => p.status === 'paused').length
  }
})

const filteredArchived = computed(() => {
  const kw = appliedFilter.keyword.trim().toLowerCase()
  const list = scopeFilteredArchived.value.filter((p) => {
    if (activeStatus.value && p.status !== activeStatus.value) return false
    if (appliedFilter.reporter && p.reporter !== appliedFilter.reporter) return false
    if (appliedFilter.follower && !(p.followers || []).includes(appliedFilter.follower)) return false
    if (kw) {
      const matchName = p.name.toLowerCase().includes(kw)
      const matchMs = (p.milestone_titles || []).some((title) => title.toLowerCase().includes(kw))
      if (!matchName && !matchMs) return false
    }
    return true
  })

  return list.slice().sort((a, b) => {
    const ta = a.archived_at || ''
    const tb = b.archived_at || ''
    if (ta !== tb) return ta < tb ? 1 : -1
    return b.id - a.id
  })
})

const archivePagination = useClientPagination(filteredArchived, 20)
const pagedArchived = archivePagination.items

const summaryHeading = computed(() =>
  filteredArchived.value.length > 0 && filteredArchived.value.every(isEventsProject)
    ? '事件概况'
    : '项目概况'
)

const hasExtraFilters = computed(() =>
  Boolean(
    appliedFilter.keyword ||
      appliedFilter.reporter ||
      appliedFilter.follower ||
      activeStatus.value ||
      activeGroupId.value !== null
  )
)

// Deleted projects (Recycle Bin, dedicated admin only)
const filteredDeleted = computed(() => {
  const kw = deletedKeyword.value.trim().toLowerCase()
  const list = kw
    ? deletedProjects.value.filter((p) => p.name.toLowerCase().includes(kw))
    : deletedProjects.value
  return list.slice().sort((a, b) => {
    const ta = a.deleted_at || ''
    const tb = b.deleted_at || ''
    if (ta !== tb) return ta < tb ? 1 : -1
    return b.id - a.id
  })
})

const deletedPagination = useClientPagination(filteredDeleted, 20)
const pagedDeleted = deletedPagination.items

watch(deletedKeyword, () => {
  deletedPagination.resetPage()
})

function syncQueryToFilters() {
  const q = route.query
  viewTab.value = q.tab === 'deleted' && canAccessRecycleBin.value ? 'deleted' : 'archived'

  const scopeParam = typeof q.scope === 'string' ? q.scope : ''
  if (
    scopeParam === 'related' ||
    scopeParam === 'all' ||
    scopeParam === 'reported' ||
    scopeParam === 'followed'
  ) {
    activeScope.value = scopeParam
  } else {
    activeScope.value = 'related'
  }

  activeStatus.value =
    q.status === 'completed' || q.status === 'paused' ? q.status : ''

  const gid = typeof q.group_id === 'string' && q.group_id !== '' ? Number(q.group_id) : null
  activeGroupId.value = gid && !Number.isNaN(gid) ? gid : null

  const kw = typeof q.q === 'string' ? q.q : typeof q.keyword === 'string' ? q.keyword : ''
  const rep = typeof q.reporter === 'string' ? q.reporter : ''
  const fol = typeof q.follower === 'string' ? q.follower : ''

  draftFilter.keyword = kw
  draftFilter.reporter = rep
  draftFilter.follower = fol

  appliedFilter.keyword = kw
  appliedFilter.reporter = rep
  appliedFilter.follower = fol

  archivePagination.resetPage()
  deletedPagination.resetPage()
}

function currentListLocation() {
  if (viewTab.value === 'deleted' && canAccessRecycleBin.value) {
    return {
      path: '/archives',
      query: { tab: 'deleted' }
    }
  }
  return {
    path: '/archives',
    query: {
      scope: activeScope.value !== 'related' ? activeScope.value : undefined,
      status: activeStatus.value || undefined,
      group_id: activeGroupId.value ?? undefined,
      q: appliedFilter.keyword || undefined,
      reporter: appliedFilter.reporter || undefined,
      follower: appliedFilter.follower || undefined
    }
  }
}

function syncLocationToUrl() {
  const target = router.resolve(currentListLocation()).fullPath
  if (route.fullPath !== target) {
    router.replace(currentListLocation())
  }
}

function switchViewTab(tab: ArchiveViewTab) {
  if (tab === 'deleted' && !canAccessRecycleBin.value) return
  if (viewTab.value === tab) return
  viewTab.value = tab
  closeFollowersPopover(false)
  if (tab === 'deleted') {
    deletedPagination.resetPage()
  } else {
    archivePagination.resetPage()
  }
  syncLocationToUrl()
  if (tab === 'deleted') {
    loadDeletedData(false)
  }
}

function selectScope(scope: ArchiveScope) {
  if (activeScope.value === scope) return
  activeScope.value = scope
  archivePagination.resetPage()
  syncLocationToUrl()
}

function toggleStatusFilter(status: 'completed' | 'paused') {
  activeStatus.value = activeStatus.value === status ? '' : status
  archivePagination.resetPage()
  syncLocationToUrl()
}

function selectGroup(gid: number | null) {
  activeGroupId.value = gid
  archivePagination.resetPage()
  syncLocationToUrl()
}

function applySearch() {
  appliedFilter.keyword = draftFilter.keyword.trim()
  appliedFilter.reporter = draftFilter.reporter
  appliedFilter.follower = draftFilter.follower
  archivePagination.resetPage()
}

function resetFilters() {
  draftFilter.keyword = ''
  draftFilter.reporter = ''
  draftFilter.follower = ''
  appliedFilter.keyword = ''
  appliedFilter.reporter = ''
  appliedFilter.follower = ''
  activeGroupId.value = null
  activeScope.value = 'related'
  activeStatus.value = ''
  archivePagination.resetPage()
  if (Object.keys(route.query).length > 0) {
    router.replace({ path: '/archives' })
  }
}

let loadSeq = 0
async function loadArchivedData(silent = false) {
  const seq = ++loadSeq
  if (!silent) loading.value = true
  try {
    const rows = await api.listProjects(silent ? 'fresh' : 'navigation')
    if (seq === loadSeq) allProjects.value = rows
  } catch (err) {
    if (seq === loadSeq) store.notifyError(err, '加载归档项目失败')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

let deletedSeq = 0
async function loadDeletedData(silent = false) {
  if (!canAccessRecycleBin.value) {
    deletedProjects.value = []
    return
  }
  const seq = ++deletedSeq
  if (!silent) deletedLoading.value = true
  try {
    const rows = await api.listProjects('fresh', { deleted: true })
    if (seq === deletedSeq) deletedProjects.value = rows
  } catch (err) {
    if (seq === deletedSeq) store.notifyError(err, '加载已删除项目失败')
  } finally {
    if (seq === deletedSeq) deletedLoading.value = false
  }
}

async function reloadAll(silent = true) {
  const tasks: Promise<unknown>[] = [loadArchivedData(silent)]
  if (canAccessRecycleBin.value) {
    tasks.push(loadDeletedData(silent))
  }
  await Promise.all(tasks)
}

// Followers popover (identical interaction to ProjectListView)
interface FollowersPopoverState {
  projectId: number
  projectName: string
  names: string[]
  variant: 'table' | 'compact'
  triggerEl: HTMLElement
}

const followersPopoverId = useId()
const followersPopoverTitleId = useId()
const followersPopoverRef = ref<HTMLElement | null>(null)
const activeFollowersPopover = ref<FollowersPopoverState | null>(null)
const popoverFollowersList = computed(() => activeFollowersPopover.value?.names ?? [])
const popoverPagination = useClientPagination(popoverFollowersList, 12)
const followersPopoverStyle = reactive<{ top: string; left: string }>({
  top: '0px',
  left: '0px'
})

function reporterName(proj: Project): string {
  const fromApi = proj.reporter_name?.trim()
  if (fromApi) return fromApi
  const uid = (proj.reporter || '').trim()
  return uid ? store.personName(uid) : '—'
}

function getFollowerInfo(proj: Project) {
  const seen = new Set<string>()
  const names: string[] = []
  for (const raw of proj.followers || []) {
    const uid = (raw || '').trim()
    if (!uid || seen.has(uid)) continue
    seen.add(uid)
    names.push(store.personName(uid))
  }
  const count = names.length
  const preview = names.slice(0, 2).join('、')
  const extra = count > 2 ? count - 2 : 0
  return { names, count, preview, extra, full: names.join('、') }
}

function isFollowersPopoverOpen(projectId: number, variant: 'table' | 'compact'): boolean {
  const cur = activeFollowersPopover.value
  return Boolean(cur && cur.projectId === projectId && cur.variant === variant)
}

function positionFollowersPopover() {
  const cur = activeFollowersPopover.value
  const pop = followersPopoverRef.value
  if (!cur || !pop) return
  const rect = cur.triggerEl.getBoundingClientRect()
  const popRect = pop.getBoundingClientRect()
  const popW = popRect.width || 248
  const popH = popRect.height || 140
  const margin = 12
  const gap = 6

  const spaceBelow = window.innerHeight - rect.bottom - margin
  const spaceAbove = rect.top - margin
  let top = rect.bottom + gap
  if (spaceBelow < popH + gap && spaceAbove > spaceBelow) {
    top = Math.max(margin, rect.top - popH - gap)
  } else {
    top = Math.min(top, Math.max(margin, window.innerHeight - popH - margin))
  }

  let left = rect.left
  const maxLeft = Math.max(margin, window.innerWidth - popW - margin)
  left = Math.min(Math.max(margin, left), maxLeft)

  followersPopoverStyle.top = `${Math.round(top)}px`
  followersPopoverStyle.left = `${Math.round(left)}px`
}

function closeFollowersPopover(restoreFocus = false) {
  const cur = activeFollowersPopover.value
  if (!cur) return
  const pop = followersPopoverRef.value
  try {
    if (pop && typeof pop.hidePopover === 'function' && pop.matches(':popover-open')) {
      pop.hidePopover()
    }
  } catch {
    // ignore
  }
  const triggerEl = cur.triggerEl
  activeFollowersPopover.value = null
  if (restoreFocus && triggerEl.isConnected) {
    triggerEl.focus({ preventScroll: true })
  }
}

async function toggleFollowersPopover(
  proj: Project,
  variant: 'table' | 'compact',
  event: MouseEvent
) {
  const triggerEl = event.currentTarget as HTMLElement | null
  if (!triggerEl) return
  const info = getFollowerInfo(proj)
  if (info.count <= 1) return

  if (isFollowersPopoverOpen(proj.id, variant)) {
    closeFollowersPopover(false)
    return
  }

  activeFollowersPopover.value = {
    projectId: proj.id,
    projectName: proj.name,
    names: info.names,
    variant,
    triggerEl
  }
  popoverPagination.resetPage()

  await nextTick()
  const pop = followersPopoverRef.value
  if (!pop || !activeFollowersPopover.value) return
  try {
    if (typeof pop.showPopover === 'function' && !pop.matches(':popover-open')) {
      pop.showPopover()
    }
  } catch {
    // fallback
  }
  positionFollowersPopover()
  pop.focus({ preventScroll: true })
}

function onGlobalPointerDown(event: PointerEvent) {
  const cur = activeFollowersPopover.value
  if (!cur) return
  const target = event.target as Node | null
  if (!target) return
  if (followersPopoverRef.value?.contains(target) || cur.triggerEl.contains(target)) return
  closeFollowersPopover(false)
}

function onGlobalKeyDown(event: KeyboardEvent) {
  if (event.key === 'Escape' && activeFollowersPopover.value) {
    event.preventDefault()
    event.stopPropagation()
    closeFollowersPopover(true)
  }
}

function onGlobalScroll(event: Event) {
  if (!activeFollowersPopover.value) return
  const target = event.target
  if (target instanceof Node && followersPopoverRef.value?.contains(target)) return
  closeFollowersPopover(false)
}

function onWindowResize() {
  if (activeFollowersPopover.value) closeFollowersPopover(false)
}

// Row actions
async function goDetail(projectId: number) {
  closeFollowersPopover(false)
  const currentArchiveFullPath = router.resolve(currentListLocation()).fullPath
  if (route.fullPath !== currentArchiveFullPath) {
    await router.replace(currentArchiveFullPath)
  }
  const detailLoc = buildProjectDetailLocation(projectId, { from: currentArchiveFullPath })
  router.push({ ...detailLoc, state: { projectListReturn: currentArchiveFullPath } })
}

async function handleUnarchive(proj: ProjectListItem) {
  if (!store.canManageProject(proj) || busyProjectIds.value.has(proj.id)) return
  markProjectBusy(proj.id, true)
  try {
    await api.updateProject(proj.id, {
      status: 'active',
      version: proj.version
    })
    allProjects.value = allProjects.value.map((item) =>
      item.id === proj.id ? { ...item, status: 'active' } : item
    )
    store.toast('已恢复启用，移回项目管理', 'success')
    store.emitLiveSync('project', { projectId: proj.id })
    await loadArchivedData(true)
  } catch (err) {
    store.notifyError(err, '恢复启用项目失败')
  } finally {
    markProjectBusy(proj.id, false)
  }
}

function openDeleteModal(proj: ProjectListItem) {
  if (!store.canDeleteProject(proj)) return
  closeFollowersPopover(false)
  deleteModal.project = proj
  deleteModal.confirmName = ''
  deleteModal.error = ''
  deleteModal.open = true
}

async function confirmDeleteProject() {
  const target = deleteModal.project
  if (!target || !canConfirmDelete.value) return
  deleteModal.submitting = true
  deleteModal.error = ''
  try {
    await api.deleteProject(target.id, target.version)
    deleteModal.open = false
    allProjects.value = allProjects.value.filter((item) => item.id !== target.id)
    store.toast('项目已删除，已移入回收站', 'success')
    store.emitLiveSync('project', { projectId: target.id })
    await reloadAll(true)
  } catch (err) {
    const msg =
      err instanceof ApiError
        ? err.message
        : err instanceof Error && err.message
          ? err.message
          : '删除项目失败'
    deleteModal.error = msg
    store.notifyError(err, '删除项目失败')
  } finally {
    deleteModal.submitting = false
  }
}

async function handleRestoreDeleted(proj: ProjectListItem) {
  if (!canAccessRecycleBin.value || busyProjectIds.value.has(proj.id)) return
  markProjectBusy(proj.id, true)
  try {
    await api.restoreProject(proj.id, proj.version)
    deletedProjects.value = deletedProjects.value.filter((item) => item.id !== proj.id)
    store.toast('项目已恢复', 'success')
    store.emitLiveSync('project', { projectId: proj.id })
    await reloadAll(true)
  } catch (err) {
    store.notifyError(err, '恢复项目失败')
  } finally {
    markProjectBusy(proj.id, false)
  }
}

watch(
  () => route.query,
  () => {
    closeFollowersPopover(false)
    syncQueryToFilters()
  }
)

watch(
  [
    viewTab,
    activeGroupId,
    activeScope,
    activeStatus,
    () => appliedFilter.keyword,
    () => appliedFilter.reporter,
    () => appliedFilter.follower,
    allProjects,
    archivePagination.page,
    archivePagination.pageSize
  ],
  () => {
    closeFollowersPopover(false)
  }
)

watch(popoverPagination.page, () => {
  if (activeFollowersPopover.value) {
    nextTick(() => positionFollowersPopover())
  }
})

let offLiveSync: (() => void) | null = null

onMounted(() => {
  syncQueryToFilters()
  loadArchivedData(false)
  if (canAccessRecycleBin.value) {
    loadDeletedData(viewTab.value !== 'deleted')
  }
  document.addEventListener('pointerdown', onGlobalPointerDown)
  window.addEventListener('keydown', onGlobalKeyDown, true)
  window.addEventListener('scroll', onGlobalScroll, true)
  window.addEventListener('resize', onWindowResize)
  offLiveSync = store.onLiveSync((ev) => {
    if (ev.kind === 'project' || ev.kind === 'todo' || ev.kind === 'catalog' || ev.kind === 'event') {
      reloadAll(true)
    }
  })
})

onBeforeUnmount(() => {
  closeFollowersPopover(false)
  document.removeEventListener('pointerdown', onGlobalPointerDown)
  window.removeEventListener('keydown', onGlobalKeyDown, true)
  window.removeEventListener('scroll', onGlobalScroll, true)
  window.removeEventListener('resize', onWindowResize)
  if (offLiveSync) offLiveSync()
})
</script>

<template>
  <div>
    <div class="page-hd">
      <div>
        <h1 class="t-h1">归档管理</h1>
      </div>
    </div>

    <!-- 专用 admin 回收站切换 -->
    <div
      v-if="canAccessRecycleBin"
      class="tabs archive-top-tabs"
      role="tablist"
      aria-label="归档与回收站视图切换"
    >
      <button
        type="button"
        role="tab"
        class="tab"
        :class="{ active: viewTab === 'archived' }"
        :aria-selected="viewTab === 'archived'"
        @click="switchViewTab('archived')"
      >
        已归档项目 ({{ archivedProjects.length }})
      </button>
      <button
        type="button"
        role="tab"
        class="tab"
        :class="{ active: viewTab === 'deleted' }"
        :aria-selected="viewTab === 'deleted'"
        @click="switchViewTab('deleted')"
      >
        已删除项目（回收站） ({{ deletedProjects.length }})
      </button>
    </div>

    <!-- ==================== 视图 A：已归档项目 ==================== -->
    <template v-if="viewTab === 'archived'">
      <ProjectNavigator
        :group-id="activeGroupId"
        :groups="groupCapsules"
        :projects="archivedProjects"
        :total-active="totalArchivedCount"
        count-label="已归档"
        @select-group="selectGroup"
        @open-project="goDetail"
      />

      <!-- 快捷胶囊：归属范围 + 归档状态 -->
      <div class="archive-capsules mb-3">
        <div class="capsule-group" role="group" aria-label="归档项目归属筛选">
          <button
            type="button"
            class="chip archive-chip"
            :class="{ active: activeScope === 'related' }"
            @click="selectScope('related')"
          >
            <span>与我相关</span>
            <span class="chip-badge t-num">{{ scopeCounts.related }}</span>
          </button>
          <button
            type="button"
            class="chip archive-chip"
            :class="{ active: activeScope === 'all' }"
            @click="selectScope('all')"
          >
            <span>全部归档</span>
            <span class="chip-badge t-num">{{ scopeCounts.all }}</span>
          </button>
          <button
            type="button"
            class="chip archive-chip"
            :class="{ active: activeScope === 'reported' }"
            @click="selectScope('reported')"
          >
            <span>我汇报的</span>
            <span class="chip-badge t-num">{{ scopeCounts.reported }}</span>
          </button>
          <button
            type="button"
            class="chip archive-chip"
            :class="{ active: activeScope === 'followed' }"
            @click="selectScope('followed')"
          >
            <span>我跟进的</span>
            <span class="chip-badge t-num">{{ scopeCounts.followed }}</span>
          </button>
        </div>

        <span class="capsule-divider" aria-hidden="true" />

        <div class="capsule-group" role="group" aria-label="归档状态筛选">
          <button
            type="button"
            class="chip archive-chip"
            :class="{ active: activeStatus === 'completed' }"
            @click="toggleStatusFilter('completed')"
          >
            <span>已完成</span>
            <span class="chip-badge t-num">{{ statusCounts.completed }}</span>
          </button>
          <button
            type="button"
            class="chip archive-chip"
            :class="{ active: activeStatus === 'paused' }"
            @click="toggleStatusFilter('paused')"
          >
            <span>暂缓</span>
            <span class="chip-badge t-num">{{ statusCounts.paused }}</span>
          </button>
        </div>
      </div>

      <!-- 筛选栏 -->
      <form class="filter-bar" @submit.prevent="applySearch">
        <input
          v-model="draftFilter.keyword"
          type="text"
          class="input"
          placeholder="搜索项目名或里程碑"
          @input="applySearch"
        />
        <select v-model="draftFilter.reporter" class="select filter-select-person" @change="applySearch">
          <option value="">全部汇报人</option>
          <option v-for="p in peopleOptions" :key="p.id" :value="p.id">
            {{ p.name }}
          </option>
        </select>
        <select v-model="draftFilter.follower" class="select filter-select-person" @change="applySearch">
          <option value="">全部跟进人</option>
          <option v-for="p in peopleOptions" :key="p.id" :value="p.id">
            {{ p.name }}
          </option>
        </select>
        <button type="submit" class="btn btn-primary">查询</button>
        <button type="button" class="btn" @click="resetFilters">重置</button>
      </form>

      <!-- 已归档项目表格 -->
      <div class="panel" style="padding: 0; overflow: hidden">
        <div v-if="loading" style="padding: var(--sp-6)">
          <div class="skeleton" style="width: 45%" />
          <div class="skeleton" style="width: 90%" />
          <div class="skeleton" style="width: 75%" />
          <div class="skeleton" style="width: 60%" />
        </div>

        <div v-else-if="filteredArchived.length === 0" class="empty">
          <div class="ico">▢</div>
          <template v-if="archivedProjects.length === 0">
            <p>暂无已归档项目</p>
          </template>
          <template v-else-if="activeScope !== 'all' && !hasExtraFilters">
            <p>
              {{
                activeScope === 'related'
                  ? '暂无与您相关的已归档项目'
                  : activeScope === 'reported'
                    ? '暂无您汇报的已归档项目'
                    : '暂无您跟进的已归档项目'
              }}
            </p>
            <button type="button" class="btn btn-sm" @click="selectScope('all')">
              查看全部归档 ({{ scopeCounts.all }})
            </button>
          </template>
          <template v-else>
            <p>没有符合条件的已归档项目</p>
            <button type="button" class="btn btn-sm" @click="resetFilters">清除筛选</button>
          </template>
        </div>

        <div v-else class="table-wrap">
          <table class="table project-table">
            <thead>
              <tr>
                <th class="col-name">项目名称</th>
                <th class="col-reporter col-compact-hide">汇报人</th>
                <th class="col-followers col-compact-hide">跟进人</th>
                <th class="col-summary">{{ summaryHeading }}</th>
                <th class="col-status">归档状态</th>
                <th class="col-op">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="p in pagedArchived"
                :key="p.id"
                class="project-row"
                @click="goDetail(p.id)"
              >
                <td class="col-name">
                  <div class="pname-row">
                    <span class="pname">{{ p.name }}</span>
                    <span v-if="isEventsProject(p)" class="tag tag-processing">事件维护</span>
                    <span v-if="store.isProjectReporter(p)" class="tag tag-processing">我汇报</span>
                    <span v-if="isMyFollowed(p)" class="tag tag-success">我跟进</span>
                    <span
                      v-if="p.risk"
                      class="tag tag-warning"
                      :title="`风险说明：${p.risk}`"
                    >
                      有风险
                    </span>
                  </div>
                  <div class="psub">
                    {{ store.groupName(p.group_id) }}
                    <template v-if="!isEventsProject(p) && (p.start_date || p.end_date)">
                      · <span class="t-num">{{ p.start_date || '—' }} ~ {{ p.end_date || '—' }}</span>
                    </template>
                    <template v-if="p.archived_at">
                      · 归档于 <span class="t-num">{{ formatDateTime(p.archived_at) }}</span>
                    </template>
                  </div>
                  <div class="project-compact-meta">
                    <span class="compact-person-item">
                      <span class="compact-person-label">汇报人</span>
                      <span class="compact-person-name" :title="reporterName(p)">
                        {{ reporterName(p) }}
                      </span>
                    </span>
                    <span class="compact-person-item compact-followers-item">
                      <span class="compact-person-label">跟进人</span>
                      <span v-if="getFollowerInfo(p).count === 0" class="t-3">—</span>
                      <span
                        v-else-if="getFollowerInfo(p).count === 1"
                        class="compact-person-name"
                        :title="getFollowerInfo(p).names[0]"
                      >
                        {{ getFollowerInfo(p).names[0] }}
                      </span>
                      <button
                        v-else
                        type="button"
                        class="followers-trigger followers-trigger-compact"
                        :class="{ active: isFollowersPopoverOpen(p.id, 'compact') }"
                        aria-haspopup="dialog"
                        :aria-expanded="isFollowersPopoverOpen(p.id, 'compact')"
                        :aria-controls="isFollowersPopoverOpen(p.id, 'compact') ? followersPopoverId : undefined"
                        :aria-label="`查看${p.name}的全部 ${getFollowerInfo(p).count} 位跟进人`"
                        :title="getFollowerInfo(p).full"
                        @click.stop="toggleFollowersPopover(p, 'compact', $event)"
                        @keydown.stop
                      >
                        <span class="followers-preview">{{ getFollowerInfo(p).preview }}</span>
                        <span v-if="getFollowerInfo(p).extra > 0" class="followers-more t-num">
                          +{{ getFollowerInfo(p).extra }}
                        </span>
                      </button>
                    </span>
                  </div>
                </td>

                <td class="col-reporter col-compact-hide">
                  <span class="reporter-name" :title="reporterName(p)">
                    {{ reporterName(p) }}
                  </span>
                </td>

                <td class="col-followers col-compact-hide">
                  <span v-if="getFollowerInfo(p).count === 0" class="t-3">—</span>
                  <span
                    v-else-if="getFollowerInfo(p).count === 1"
                    class="follower-single"
                    :title="getFollowerInfo(p).names[0]"
                  >
                    {{ getFollowerInfo(p).names[0] }}
                  </span>
                  <button
                    v-else
                    type="button"
                    class="followers-trigger"
                    :class="{ active: isFollowersPopoverOpen(p.id, 'table') }"
                    aria-haspopup="dialog"
                    :aria-expanded="isFollowersPopoverOpen(p.id, 'table')"
                    :aria-controls="isFollowersPopoverOpen(p.id, 'table') ? followersPopoverId : undefined"
                    :aria-label="`查看${p.name}的全部 ${getFollowerInfo(p).count} 位跟进人`"
                    :title="getFollowerInfo(p).full"
                    @click.stop="toggleFollowersPopover(p, 'table', $event)"
                    @keydown.stop
                  >
                    <span class="followers-preview">{{ getFollowerInfo(p).preview }}</span>
                    <span v-if="getFollowerInfo(p).extra > 0" class="followers-more t-num">
                      +{{ getFollowerInfo(p).extra }}
                    </span>
                  </button>
                </td>

                <td class="col-summary">
                  <dl class="project-summary" :class="{ 'event-summary': isEventsProject(p) }">
                    <template v-if="isEventsProject(p)">
                      <div>
                        <dt>事件数</dt>
                        <dd>
                          <strong class="event-count">{{ p.event_count ?? 0 }}</strong>
                          <span class="metric-unit">条</span>
                        </dd>
                      </div>
                      <div>
                        <dt>最近更新</dt>
                        <dd class="metric-time">
                          <time v-if="p.last_event_at" :datetime="p.last_event_at">
                            {{ formatDateTime(p.last_event_at) }}
                          </time>
                          <span v-else class="metric-unit">暂无更新</span>
                        </dd>
                      </div>
                    </template>
                    <template v-else>
                      <div>
                        <dt>待办（未完/总）</dt>
                        <dd>
                          <strong>{{ p.stats.open }}</strong>
                          <span class="metric-total"> / {{ p.stats.total }}</span>
                        </dd>
                      </div>
                      <div>
                        <dt>逾期</dt>
                        <dd :class="p.stats.overdue > 0 ? 't-error' : 'metric-clear'">
                          <strong>{{ p.stats.overdue }}</strong>
                          <span class="metric-unit">条</span>
                        </dd>
                      </div>
                      <div>
                        <dt>完成率</dt>
                        <dd>
                          <ProgressBar :rate="calcRate(p.stats.done, p.stats.total)" width="36px" />
                        </dd>
                      </div>
                    </template>
                  </dl>
                </td>

                <td class="col-status">
                  <div>
                    <span class="tag" :class="projectStatusTagClass(p.status)">
                      {{ projectStatusLabel(p.status) }}
                    </span>
                  </div>
                  <div v-if="p.archived_at" class="archived-at-cell t-xs t-3 t-num">
                    {{ formatDateTime(p.archived_at) }}
                  </div>
                </td>

                <td class="col-op" @click.stop>
                  <div class="op-actions">
                    <span
                      class="link"
                      :title="isEventsProject(p) ? '查看事件列表' : '查看项目详情'"
                      @click="goDetail(p.id)"
                    >
                      {{ isEventsProject(p) ? '事件列表' : '详情' }}
                    </span>
                    <span
                      v-if="store.canManageProject(p)"
                      class="link"
                      :class="{ 'link-disabled': busyProjectIds.has(p.id) }"
                      @click="handleUnarchive(p)"
                    >
                      {{ busyProjectIds.has(p.id) ? '恢复中…' : '恢复启用' }}
                    </span>
                    <span
                      v-if="store.canDeleteProject(p)"
                      class="link link-danger"
                      @click="openDeleteModal(p)"
                    >
                      删除
                    </span>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <CompactPagination
        v-if="filteredArchived.length > 0"
        v-model:page="archivePagination.page.value"
        v-model:page-size="archivePagination.pageSize.value"
        :total="archivePagination.total.value"
        :page-sizes="[20, 50, 100]"
        unit="个项目"
        :hide-single-page="false"
        class="mt-3"
      />
    </template>

    <!-- ==================== 视图 B：已删除项目（回收站，仅专用 admin） ==================== -->
    <template v-else-if="canAccessRecycleBin">
      <div class="recycle-tip mb-3">
        已删除项目仅系统管理员可见，不会出现在项目管理、归档列表、待办及统计大屏中；点击「恢复项目」可将其恢复至删除前状态。
      </div>

      <form class="filter-bar" @submit.prevent>
        <input
          v-model="deletedKeyword"
          type="text"
          class="input"
          placeholder="搜索已删除项目名称"
        />
        <button
          v-if="deletedKeyword"
          type="button"
          class="btn"
          @click="deletedKeyword = ''"
        >
          清空
        </button>
      </form>

      <div class="panel" style="padding: 0; overflow: hidden">
        <div v-if="deletedLoading" style="padding: var(--sp-6)">
          <div class="skeleton" style="width: 40%" />
          <div class="skeleton" style="width: 85%" />
          <div class="skeleton" style="width: 70%" />
        </div>

        <div v-else-if="filteredDeleted.length === 0" class="empty">
          <div class="ico">▢</div>
          <p>{{ deletedKeyword ? '没有匹配的已删除项目' : '回收站为空，暂无已删除项目' }}</p>
        </div>

        <div v-else class="table-wrap">
          <table class="table deleted-table">
            <thead>
              <tr>
                <th class="col-name">项目名称</th>
                <th class="col-reporter col-compact-hide">汇报人</th>
                <th class="col-followers col-compact-hide">跟进人</th>
                <th class="col-prev-status">删除前状态</th>
                <th class="col-deleted-at">删除时间</th>
                <th class="col-deleted-op">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="p in pagedDeleted" :key="p.id">
                <td class="col-name">
                  <div class="pname-row">
                    <span class="pname">{{ p.name }}</span>
                    <span v-if="isEventsProject(p)" class="tag tag-processing">事件维护</span>
                  </div>
                  <div class="psub">
                    {{ store.groupName(p.group_id) }}
                    <template v-if="p.start_date || p.end_date">
                      · <span class="t-num">{{ p.start_date || '—' }} ~ {{ p.end_date || '—' }}</span>
                    </template>
                  </div>
                </td>
                <td class="col-reporter col-compact-hide">
                  <span class="reporter-name" :title="reporterName(p)">
                    {{ reporterName(p) }}
                  </span>
                </td>
                <td class="col-followers col-compact-hide">
                  <span class="follower-single" :title="getFollowerInfo(p).full">
                    {{ getFollowerInfo(p).count ? getFollowerInfo(p).full : '—' }}
                  </span>
                </td>
                <td class="col-prev-status">
                  <span class="tag" :class="projectStatusTagClass(p.status)">
                    {{ projectStatusLabel(p.status) }}
                  </span>
                </td>
                <td class="col-deleted-at t-num t-sm t-2">
                  {{ p.deleted_at ? formatDateTime(p.deleted_at) : '—' }}
                </td>
                <td class="col-deleted-op">
                  <button
                    type="button"
                    class="btn btn-sm btn-primary"
                    :disabled="busyProjectIds.has(p.id)"
                    @click="handleRestoreDeleted(p)"
                  >
                    {{ busyProjectIds.has(p.id) ? '恢复中…' : '恢复项目' }}
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <CompactPagination
        v-if="filteredDeleted.length > 0"
        v-model:page="deletedPagination.page.value"
        v-model:page-size="deletedPagination.pageSize.value"
        :total="deletedPagination.total.value"
        :page-sizes="[20, 50, 100]"
        unit="个项目"
        :hide-single-page="false"
        class="mt-3"
      />
    </template>

    <!-- 跟进人完整名单弹层 -->
    <Teleport to="body">
      <div
        v-if="activeFollowersPopover"
        :id="followersPopoverId"
        ref="followersPopoverRef"
        :popover="manualPopover"
        class="archive-followers-popover"
        role="dialog"
        :aria-labelledby="followersPopoverTitleId"
        tabindex="-1"
        :style="followersPopoverStyle"
        @click.stop
        @keydown.esc.stop.prevent="closeFollowersPopover(true)"
      >
        <div class="archive-followers-popover-hd">
          <div :id="followersPopoverTitleId" class="archive-followers-popover-title">
            全部跟进人（<span class="t-num">{{ activeFollowersPopover.names.length }}</span>）
          </div>
          <button
            type="button"
            class="btn btn-text archive-followers-popover-close"
            aria-label="关闭跟进人名单"
            @click="closeFollowersPopover(true)"
          >
            ✕
          </button>
        </div>
        <ul class="archive-followers-popover-list">
          <li
            v-for="{ item: name, index: idx } in popoverPagination.indexedItems.value"
            :key="`${activeFollowersPopover.projectId}-${idx}`"
            class="archive-followers-popover-item"
          >
            {{ name }}
          </li>
        </ul>
        <CompactPagination
          v-model:page="popoverPagination.page.value"
          :page-size="popoverPagination.pageSize.value"
          :total="popoverPagination.total.value"
          unit="人"
          compact
          :show-total="false"
          class="archive-followers-popover-pagination"
        />
      </div>
    </Teleport>

    <!-- 专用 admin 删除项目二次确认弹窗 -->
    <AppModal
      :open="deleteModal.open"
      title="删除项目确认"
      width="520px"
      :dismissible="!deleteModal.submitting"
      @close="!deleteModal.submitting && (deleteModal.open = false)"
    >
      <p class="t-sm t-2 mb-3">
        确认删除项目「<b>{{ deleteModal.project?.name }}</b>」？删除后项目将移入「已删除项目（回收站）」，仅管理员可恢复。若该项目存在未结束的会议议程或在途 Jira 任务，系统将阻断删除。
      </p>
      <div v-if="deleteModal.error" class="delete-error-banner mb-3" role="alert">
        {{ deleteModal.error }}
      </div>
      <div class="form-item" style="margin-bottom: 0">
        <label class="form-label">
          请输入项目名称「<b>{{ deleteModal.project?.name }}</b>」以确认删除<span class="req">*</span>
        </label>
        <input
          v-model="deleteModal.confirmName"
          type="text"
          class="input"
          :placeholder="deleteModal.project?.name || ''"
          @input="deleteModal.error = ''"
          @keydown.enter.prevent="confirmDeleteProject"
        />
      </div>
      <template #footer>
        <button
          type="button"
          class="btn"
          :disabled="deleteModal.submitting"
          @click="deleteModal.open = false"
        >
          取消
        </button>
        <button
          type="button"
          class="btn btn-danger"
          :disabled="!canConfirmDelete"
          @click="confirmDeleteProject"
        >
          {{ deleteModal.submitting ? '删除中…' : '确认删除' }}
        </button>
      </template>
    </AppModal>
  </div>
</template>

<style scoped>
.page-hd {
  flex-wrap: wrap;
  gap: var(--sp-2);
}
.archive-top-tabs .tab {
  white-space: nowrap;
}
.archive-capsules {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2) var(--sp-3);
}
.capsule-group {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}
.capsule-divider {
  width: 1px;
  height: 1.2em;
  background: var(--border);
}
.archive-chip {
  min-height: var(--ctl-md);
  height: auto;
}
.chip-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 1.5em;
  padding: 0 0.4em;
  border-radius: var(--radius-full);
  background: var(--bg-page);
  color: var(--text-2);
  font-size: var(--fs-xs);
  line-height: 1.35;
}
.archive-chip.active .chip-badge {
  background: var(--bg-card);
  color: var(--primary);
}
.recycle-tip {
  background: var(--info-bg);
  border: 1px solid var(--primary-border);
  color: var(--info-text);
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-4);
  font-size: var(--fs-sm);
  line-height: 1.6;
}
.delete-error-banner {
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-3);
  font-size: var(--fs-sm);
  line-height: 1.5;
}
.filter-select-person {
  width: clamp(156px, 10.5em, 240px);
}
.project-row {
  cursor: pointer;
}
.project-table,
.deleted-table {
  table-layout: fixed;
}
.project-table th,
.project-table td,
.deleted-table th,
.deleted-table td {
  padding-inline: var(--sp-3);
}
.project-table td,
.deleted-table td {
  height: auto;
}
.project-table .col-name,
.deleted-table .col-name {
  min-width: 0;
  word-break: break-word;
  overflow-wrap: anywhere;
}
.project-table .col-reporter,
.deleted-table .col-reporter {
  width: clamp(88px, 6.2em, 136px);
}
.project-table .col-followers,
.deleted-table .col-followers {
  width: clamp(176px, 12.5em, 260px);
}
.reporter-name,
.follower-single {
  display: block;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.reporter-name {
  color: var(--text-1);
}
.follower-single {
  color: var(--text-2);
}
.followers-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  min-width: 0;
  padding: 3px 6px;
  margin: -3px -6px;
  border: 1px solid transparent;
  border-radius: var(--radius);
  background: transparent;
  color: var(--text-2);
  font-size: var(--fs-body);
  line-height: 1.4;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.15s, border-color 0.15s, color 0.15s;
}
.followers-trigger:hover,
.followers-trigger.active {
  background: var(--primary-bg);
  border-color: var(--primary-border);
  color: var(--primary);
}
.followers-trigger:focus-visible {
  outline: none;
  border-color: var(--primary);
  box-shadow: 0 0 0 2px var(--primary-bg);
}
.followers-preview {
  flex: 0 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.followers-more {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: var(--ctl-xs);
  height: auto;
  padding: 0.15em 0.5em;
  border-radius: var(--radius-full);
  background: var(--primary-bg);
  color: var(--primary);
  font-size: var(--fs-xs);
  font-weight: 500;
  line-height: 1.2;
  white-space: nowrap;
}
.followers-trigger:hover .followers-more,
.followers-trigger.active .followers-more {
  background: var(--bg-card);
}
.project-table .col-summary {
  width: clamp(290px, 31%, 540px);
  white-space: normal;
}
.project-summary {
  display: grid;
  grid-template-columns: minmax(6.5em, 1.15fr) minmax(4em, 0.75fr) minmax(6em, 1fr);
  align-items: stretch;
  margin: 0;
}
.event-summary {
  grid-template-columns: minmax(5.5em, 1fr) minmax(10em, 1.75fr);
}
.project-summary > div {
  min-width: 0;
}
.project-summary > div + div {
  border-inline-start: 1px solid var(--border);
  padding-inline-start: clamp(8px, 1vw, 16px);
}
.project-summary dt {
  color: var(--text-2);
  font-size: var(--fs-sm);
  line-height: 1.4;
}
.project-summary dd {
  margin: 4px 0 0;
  font-variant-numeric: tabular-nums;
  line-height: 1.4;
}
.project-summary strong {
  font-size: var(--fs-h3);
  font-weight: 600;
}
.metric-clear,
.metric-total,
.metric-unit {
  color: var(--text-2);
}
.metric-total,
.metric-unit {
  font-size: var(--fs-sm);
}
.metric-time {
  font-size: var(--fs-body);
}
.event-count {
  color: var(--info-text);
}
.project-table .col-status {
  width: clamp(128px, 9em, 176px);
}
.archived-at-cell {
  margin-top: 4px;
  white-space: nowrap;
}
.project-table .col-op {
  width: clamp(190px, 13.5em, 270px);
}
.deleted-table .col-prev-status {
  width: clamp(104px, 7.5em, 144px);
}
.deleted-table .col-deleted-at {
  width: clamp(160px, 11.5em, 224px);
}
.deleted-table .col-deleted-op {
  width: clamp(118px, 8.5em, 156px);
  text-align: right;
}
.pname-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}
.pname {
  font-weight: 500;
  color: var(--text-1);
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.project-row:hover .pname {
  color: var(--primary);
}
.psub {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: 2px;
  overflow-wrap: anywhere;
}
.project-compact-meta {
  display: none;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 12px;
  margin-top: 6px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}
.compact-person-item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 100%;
  min-width: 0;
}
.compact-person-label {
  color: var(--text-3);
  flex-shrink: 0;
}
.compact-person-name {
  color: var(--text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: clamp(140px, 10em, 220px);
}
.followers-trigger-compact {
  font-size: var(--fs-xs);
  padding: 1px 5px;
  margin: -1px -5px;
  gap: 4px;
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
.link-disabled {
  opacity: 0.5;
  pointer-events: none;
}

@container (max-width: 920px) {
  .project-table th,
  .project-table td,
  .deleted-table th,
  .deleted-table td {
    padding: 10px 8px;
  }
  .project-table .col-compact-hide,
  .deleted-table .col-compact-hide {
    display: none;
  }
  .project-table .project-compact-meta {
    display: flex;
  }
  .project-table .col-summary {
    width: 35%;
  }
  .project-table .col-status {
    width: clamp(96px, 7em, 136px);
  }
  .project-table .col-op {
    width: clamp(128px, 9em, 188px);
    white-space: normal;
  }
  .project-table .op-actions {
    flex-wrap: wrap;
    gap: 4px 10px;
  }
}
</style>

<style>
.archive-followers-popover {
  position: fixed;
  inset: auto;
  margin: 0;
  z-index: 85;
  width: max-content;
  min-width: clamp(196px, 14em, 280px);
  max-width: min(clamp(320px, 24em, 440px), calc(100vw - 24px));
  padding: var(--sp-3);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-card);
  box-shadow: var(--shadow-2);
  color: var(--text-1);
  user-select: text;
}
.archive-followers-popover:focus {
  outline: none;
}
.archive-followers-popover:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}
.archive-followers-popover-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding-bottom: var(--sp-2);
  margin-bottom: var(--sp-2);
  border-bottom: 1px solid var(--border-2);
}
.archive-followers-popover-title {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-2);
}
.archive-followers-popover-close {
  min-height: var(--ctl-xs);
  height: auto;
  min-width: var(--ctl-xs);
  padding: 0.15em 0.35em;
  font-size: var(--fs-xs);
  color: var(--text-3);
}
.archive-followers-popover-close:hover {
  color: var(--text-1);
}
.archive-followers-popover-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-height: min(260px, calc(100vh - 96px));
  overflow-y: auto;
  overscroll-behavior: contain;
}
.archive-followers-popover-item {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  padding: 3px 8px;
  border-radius: var(--radius-sm);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
  font-size: var(--fs-sm);
  line-height: 1.4;
  color: var(--text-1);
  overflow-wrap: anywhere;
  word-break: break-word;
}
.archive-followers-popover-pagination {
  margin-top: var(--sp-2);
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}
</style>
