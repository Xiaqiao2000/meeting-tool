<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, useId, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import ProgressBar from '@/components/ProgressBar.vue'
import ProjectFormDrawer from './ProjectFormDrawer.vue'
import ProjectNavigator from './ProjectNavigator.vue'
import ProjectSummariesHub from './ProjectSummariesHub.vue'
import { api, ApiError } from '@/api/client'
import type { Project, ProjectListItem, ProjectStatus } from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { buildProjectDetailLocation } from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import { calcRate, formatDateTime, projectStatusLabel, projectStatusTagClass } from '@/utils/format'

const store = useAppStore()
const route = useRoute()
const router = useRouter()

type TopTab = 'list' | 'summaries'

const loading = ref(true)
const allProjects = ref<ProjectListItem[]>([])
const projects = computed(() =>
  allProjects.value.filter((p) => !store.isArchivedProject(p))
)

const activeTopTab = ref<TopTab>('list')
const activeGroupId = ref<number | null>(null)
const quickMine = ref(false)

// Draft filter inputs & applied filter state (supports both live input and explicit 查询 button)
const draftFilter = reactive({
  keyword: '',
  reporter: '',
  follower: '',
  status: '' as '' | 'active' | 'not_started'
})

const appliedFilter = reactive({
  keyword: '',
  reporter: '',
  follower: '',
  status: '' as '' | 'active' | 'not_started'
})

const drawerOpen = ref(false)
const editingProject = ref<Project | null>(null)
const busyProjectIds = ref<Set<number>>(new Set())

function markProjectBusy(id: number, busy: boolean) {
  const next = new Set(busyProjectIds.value)
  if (busy) next.add(id)
  else next.delete(id)
  busyProjectIds.value = next
}

const archiveModal = reactive({
  open: false,
  project: null as Project | null,
  targetStatus: 'completed' as ProjectStatus,
  submitting: false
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

function syncQueryToFilters() {
  const q = route.query
  activeTopTab.value = q.tab === 'summaries' ? 'summaries' : 'list'
  const kw = typeof q.q === 'string' ? q.q : typeof q.keyword === 'string' ? q.keyword : ''
  const rep = typeof q.reporter === 'string' ? q.reporter : ''
  const fol = typeof q.follower === 'string' ? q.follower : ''
  const st =
    q.status === 'not_started' || q.status === 'active'
      ? (q.status as 'active' | 'not_started')
      : ''
  const gid = typeof q.group_id === 'string' && q.group_id !== '' ? Number(q.group_id) : null
  const isMine = q.filter === 'mine' || q.mine === '1' || q.mine === 'true'

  draftFilter.keyword = kw
  draftFilter.reporter = rep
  draftFilter.follower = fol
  draftFilter.status = st || (isMine && q.status !== 'all' ? 'active' : '')

  appliedFilter.keyword = draftFilter.keyword
  appliedFilter.reporter = draftFilter.reporter
  appliedFilter.follower = draftFilter.follower
  appliedFilter.status = draftFilter.status

  activeGroupId.value = gid && !Number.isNaN(gid) ? gid : null
  quickMine.value = isMine
  projectPagination.resetPage()
}

let loadSequence = 0
async function loadData(silent = false) {
  const seq = ++loadSequence
  if (!silent) loading.value = true
  try {
    const rows = await api.listProjects(silent ? 'fresh' : 'navigation')
    if (seq === loadSequence) allProjects.value = rows
  } catch (err) {
    if (seq === loadSequence) store.notifyError(err, '加载项目列表失败')
  } finally {
    if (seq === loadSequence) loading.value = false
  }
}

// Group capsules count active ('active') projects per requirement 3.6
const totalActiveCount = computed(() => projects.value.filter((p) => p.status === 'active').length)

const groupCapsules = computed(() => {
  const counts = new Map<number, number>()
  for (const project of projects.value) {
    if (project.status === 'active' && project.group_id !== null) {
      counts.set(project.group_id, (counts.get(project.group_id) ?? 0) + 1)
    }
  }
  return store.activeGroups.value.map((g) => {
    return {
      id: g.id,
      name: g.name,
      kind: g.kind || 'standard',
      count: counts.get(g.id) ?? 0
    }
  })
})

function isEventsProject(proj: Project): boolean {
  if (proj.group_kind !== undefined) {
    return proj.group_kind === 'events'
  }
  if (proj.group_id !== null && proj.group_id !== undefined) {
    return store.state.groups.find((g) => g.id === proj.group_id)?.kind === 'events'
  }
  return false
}

const peopleOptions = computed(() => store.selectableBusinessPeople.value)

function applySearch() {
  appliedFilter.keyword = draftFilter.keyword.trim()
  appliedFilter.reporter = draftFilter.reporter
  appliedFilter.follower = draftFilter.follower
  appliedFilter.status = draftFilter.status
  projectPagination.resetPage()
}

function resetFilters() {
  draftFilter.keyword = ''
  draftFilter.reporter = ''
  draftFilter.follower = ''
  draftFilter.status = ''
  appliedFilter.keyword = ''
  appliedFilter.reporter = ''
  appliedFilter.follower = ''
  appliedFilter.status = ''
  activeGroupId.value = null
  quickMine.value = false
  projectPagination.resetPage()
  if (Object.keys(route.query).length > 0) {
    router.replace({ path: '/projects' })
  }
}

function currentListLocation() {
  const query = { ...route.query }
  delete query.keyword
  delete query.tab
  if (query.filter === 'mine') delete query.filter
  return {
    path: '/projects',
    query: {
      ...query,
      group_id: activeGroupId.value ?? undefined,
      q: appliedFilter.keyword || undefined,
      reporter: appliedFilter.reporter || undefined,
      follower: appliedFilter.follower || undefined,
      status: appliedFilter.status || (quickMine.value ? 'all' : undefined),
      mine: quickMine.value ? '1' : undefined
    }
  }
}

function switchTopTab(tab: TopTab) {
  if (activeTopTab.value === tab) return
  activeTopTab.value = tab
  closeFollowersPopover(false)
  if (tab === 'summaries') {
    router.replace({ path: '/projects', query: { tab: 'summaries' } })
  } else {
    projectPagination.resetPage()
    router.replace(currentListLocation())
  }
}

function selectGroup(gid: number | null) {
  activeGroupId.value = gid
  projectPagination.resetPage()
  router.replace(currentListLocation())
}

function toggleQuickMine() {
  quickMine.value = !quickMine.value
  projectPagination.resetPage()
}

const hasActiveSearchFilters = computed(() => {
  return Boolean(
    appliedFilter.keyword ||
      appliedFilter.reporter ||
      appliedFilter.follower ||
      appliedFilter.status ||
      quickMine.value
  )
})

const filteredProjects = computed(() => {
  const kw = appliedFilter.keyword.trim().toLowerCase()
  const uid = store.state.user?.id || ''

  const list = projects.value.filter((p) => {
    if (activeGroupId.value !== null && p.group_id !== activeGroupId.value) {
      return false
    }
    if (quickMine.value && uid) {
      const isMine = p.reporter === uid || (p.followers || []).includes(uid)
      if (!isMine) return false
    }
    if (appliedFilter.reporter && p.reporter !== appliedFilter.reporter) {
      return false
    }
    if (appliedFilter.follower && !(p.followers || []).includes(appliedFilter.follower)) {
      return false
    }
    if (appliedFilter.status && p.status !== appliedFilter.status) {
      return false
    }
    if (kw) {
      const matchName = p.name.toLowerCase().includes(kw)
      const matchMs = p.milestone_titles.some(title => title.toLowerCase().includes(kw))
      if (!matchName && !matchMs) return false
    }
    return true
  })

  // Sort: overdue desc -> open desc -> id asc
  return list.slice().sort((a, b) => {
    const sa = a.stats
    const sb = b.stats
    if (sb.overdue !== sa.overdue) return sb.overdue - sa.overdue
    if (sb.open !== sa.open) return sb.open - sa.open
    return a.id - b.id
  })
})

const projectPagination = useClientPagination(filteredProjects, 20)
const summaryHeading = computed(() =>
  filteredProjects.value.every(isEventsProject) ? '事件概况' : '项目概况'
)

const pagedProjects = projectPagination.items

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
  return {
    names,
    count,
    preview,
    extra,
    full: names.join('、')
  }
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
    // ignore if browser lacks popover support or already hidden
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
    // fallback to fixed teleported overlay
  }
  positionFollowersPopover()
  pop.focus({ preventScroll: true })
}

function onGlobalPointerDown(event: PointerEvent) {
  const cur = activeFollowersPopover.value
  if (!cur) return
  const target = event.target as Node | null
  if (!target) return
  if (followersPopoverRef.value?.contains(target) || cur.triggerEl.contains(target)) {
    return
  }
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
  if (target instanceof Node && followersPopoverRef.value?.contains(target)) {
    return
  }
  closeFollowersPopover(false)
}

function onWindowResize() {
  if (activeFollowersPopover.value) {
    closeFollowersPopover(false)
  }
}

async function goDetail(projectId: number) {
  closeFollowersPopover(false)
  const returnPath = router.resolve(currentListLocation()).fullPath
  if (route.fullPath !== returnPath) await router.replace(returnPath)
  const detailLoc = buildProjectDetailLocation(projectId, { from: returnPath })
  router.push({ ...detailLoc, state: { projectListReturn: returnPath } })
}

function openCreateDrawer() {
  if (!store.canCreateProject.value) return
  closeFollowersPopover(false)
  editingProject.value = null
  drawerOpen.value = true
}

function openEditDrawer(proj: Project) {
  if (!store.canManageProject(proj)) return
  closeFollowersPopover(false)
  editingProject.value = proj
  drawerOpen.value = true
}

function openArchiveModal(proj: Project) {
  if (!store.canManageProject(proj)) return
  closeFollowersPopover(false)
  archiveModal.project = proj
  archiveModal.targetStatus = 'completed'
  archiveModal.open = true
}

async function confirmArchive() {
  if (!archiveModal.project || archiveModal.submitting) return
  archiveModal.submitting = true
  try {
    const target = archiveModal.project
    await api.updateProject(target.id, {
      status: archiveModal.targetStatus,
      version: target.version
    })
    allProjects.value = allProjects.value.map((item) =>
      item.id === target.id ? { ...item, status: archiveModal.targetStatus } : item
    )
    store.toast('已归档，移入归档管理', 'success')
    store.emitLiveSync('project', { projectId: target.id })
    archiveModal.open = false
    await loadData(true)
  } catch (err) {
    store.notifyError(err, '归档项目失败')
  } finally {
    archiveModal.submitting = false
  }
}

async function restoreActive(proj: Project) {
  if (!store.canManageProject(proj) || busyProjectIds.value.has(proj.id)) return
  const starting = proj.status === 'not_started'
  markProjectBusy(proj.id, true)
  try {
    await api.updateProject(proj.id, {
      status: 'active',
      version: proj.version
    })
    store.toast(starting ? '项目已开始' : '已恢复为进行中', 'success')
    store.emitLiveSync('project', { projectId: proj.id })
    await loadData(true)
  } catch (err) {
    store.notifyError(err, starting ? '开始项目失败' : '恢复项目状态失败')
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
    store.toast('项目已删除，可在归档管理回收站恢复', 'success')
    store.emitLiveSync('project', { projectId: target.id })
    await loadData(true)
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

function onDrawerSaved(saved: Project) {
  if (store.isArchivedProject(saved)) {
    allProjects.value = allProjects.value.map((item) =>
      item.id === saved.id ? { ...item, status: saved.status } : item
    )
    store.toast('已归档，移入归档管理', 'info')
  }
  loadData(true)
}


watch(
  () => route.query,
  () => {
    closeFollowersPopover(false)
    syncQueryToFilters()
  }
)

watch(
  [activeGroupId, quickMine, () => appliedFilter.keyword, () => appliedFilter.reporter, () => appliedFilter.follower, () => appliedFilter.status, projects, projectPagination.page, projectPagination.pageSize],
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
  loadData()
  document.addEventListener('pointerdown', onGlobalPointerDown)
  window.addEventListener('keydown', onGlobalKeyDown, true)
  window.addEventListener('scroll', onGlobalScroll, true)
  window.addEventListener('resize', onWindowResize)
  offLiveSync = store.onLiveSync((ev) => {
    if (ev.kind === 'project' || ev.kind === 'todo' || ev.kind === 'catalog' || ev.kind === 'event') {
      loadData(true)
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
        <h1 class="t-h1">项目管理</h1>
      </div>
      <div class="flex gap-2">
        <button
          v-if="activeTopTab === 'list' && store.canCreateProject.value"
          type="button"
          class="btn btn-primary"
          @click="openCreateDrawer"
        >
          + 新建项目
        </button>
      </div>
    </div>

    <div class="tabs project-top-tabs" role="tablist" aria-label="项目管理视图切换">
      <button
        type="button"
        role="tab"
        class="tab"
        :class="{ active: activeTopTab === 'list' }"
        :aria-selected="activeTopTab === 'list'"
        @click="switchTopTab('list')"
      >
        项目列表 ({{ projects.length }})
      </button>
      <button
        type="button"
        role="tab"
        class="tab"
        :class="{ active: activeTopTab === 'summaries' }"
        :aria-selected="activeTopTab === 'summaries'"
        @click="switchTopTab('summaries')"
      >
        项目总结
      </button>
    </div>

    <template v-if="activeTopTab === 'summaries'">
      <ProjectSummariesHub :projects="allProjects" />
    </template>

    <template v-else>
    <ProjectNavigator
      :group-id="activeGroupId"
      :groups="groupCapsules"
      :projects="projects"
      :total-active="totalActiveCount"
      @select-group="selectGroup"
      @open-project="goDetail"
    />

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
      <select v-model="draftFilter.status" class="select filter-select-status" @change="applySearch">
        <option value="">全部状态</option>
        <option value="active">进行中</option>
        <option value="not_started">未开始</option>
      </select>
      <button
        type="button"
        class="chip filter-mine-chip"
        :class="{ active: quickMine }"
        @click="toggleQuickMine"
      >
        我负责的
      </button>
      <button type="submit" class="btn btn-primary">查询</button>
      <button type="button" class="btn" @click="resetFilters">重置</button>
    </form>

    <!-- 列表表格 -->
    <div class="panel" style="padding: 0; overflow: hidden">
      <div v-if="loading" style="padding: var(--sp-6)">
        <div class="skeleton" style="width: 45%" />
        <div class="skeleton" style="width: 90%" />
        <div class="skeleton" style="width: 75%" />
        <div class="skeleton" style="width: 60%" />
      </div>

      <div
        v-else-if="filteredProjects.length === 0"
        class="empty"
      >
        <div class="ico">▢</div>
        <template v-if="!hasActiveSearchFilters && activeGroupId !== null">
          <p>这个分组还没有项目</p>
          <button
            v-if="store.canCreateProject.value"
            type="button"
            class="btn btn-primary btn-sm"
            @click="openCreateDrawer"
          >
            + 新建项目
          </button>
        </template>
        <template v-else-if="!hasActiveSearchFilters && projects.length === 0">
          <p>当前还没有任何项目</p>
          <button
            v-if="store.canCreateProject.value"
            type="button"
            class="btn btn-primary btn-sm"
            @click="openCreateDrawer"
          >
            + 新建第一个项目
          </button>
        </template>
        <template v-else>
          <p>没有符合条件的项目</p>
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
              <th class="col-status">状态</th>
              <th class="col-op">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="p in pagedProjects"
              :key="p.id"
              class="project-row"
              @click="goDetail(p.id)"
            >
              <td class="col-name">
                <div class="pname-row">
                  <span class="pname">{{ p.name }}</span>
                  <span v-if="isEventsProject(p)" class="tag tag-processing">事件维护</span>
                  <span
                    v-if="p.risk"
                    class="tag tag-warning"
                    :title="`风险说明：${p.risk}`"
                  >
                    有风险
                  </span>
                </div>
                <div v-if="!isEventsProject(p)" class="psub">
                  {{ store.groupName(p.group_id) }}
                  <template v-if="p.start_date || p.end_date">
                    · <span class="t-num">{{ p.start_date || '—' }} ~ {{ p.end_date || '—' }}</span>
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
                      <dd><strong class="event-count">{{ p.event_count ?? 0 }}</strong> <span class="metric-unit">条</span></dd>
                    </div>
                    <div>
                      <dt>最近更新</dt>
                      <dd class="metric-time">
                        <time v-if="p.last_event_at" :datetime="p.last_event_at">{{ formatDateTime(p.last_event_at) }}</time>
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
                        <strong>{{ p.stats.overdue }}</strong> <span class="metric-unit">条</span>
                      </dd>
                    </div>
                    <div>
                      <dt>完成率</dt>
                      <dd><ProgressBar :rate="calcRate(p.stats.done, p.stats.total)" width="36px" /></dd>
                    </div>
                  </template>
                </dl>
              </td>

              <td class="col-status">
                <span class="tag" :class="projectStatusTagClass(p.status)">
                  {{ projectStatusLabel(p.status) }}
                </span>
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
                    @click="openEditDrawer(p)"
                  >
                    编辑
                  </span>
                  <span
                    v-if="store.canManageProject(p) && p.status === 'active'"
                    class="link"
                    @click="openArchiveModal(p)"
                  >
                    归档
                  </span>
                  <span
                    v-else-if="store.canManageProject(p) && p.status === 'not_started'"
                    class="link"
                    :class="{ 'link-disabled': busyProjectIds.has(p.id) }"
                    @click="restoreActive(p)"
                  >
                    {{ busyProjectIds.has(p.id) ? '处理中…' : '开始' }}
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

    <!-- 分页 -->
    <CompactPagination
      v-if="filteredProjects.length > 0"
      v-model:page="projectPagination.page.value"
      v-model:page-size="projectPagination.pageSize.value"
      :total="projectPagination.total.value"
      :page-sizes="[20, 50, 100]"
      unit="个项目"
      :hide-single-page="false"
      class="mt-3"
    />
    </template>

    <!-- 跟进人完整名单弹层（Teleport + 原生 Top-Layer Popover，避免被表格容器裁切） -->
    <Teleport to="body">
      <div
        v-if="activeFollowersPopover"
        :id="followersPopoverId"
        ref="followersPopoverRef"
        popover="manual"
        class="followers-popover"
        role="dialog"
        :aria-labelledby="followersPopoverTitleId"
        tabindex="-1"
        :style="followersPopoverStyle"
        @click.stop
        @keydown.esc.stop.prevent="closeFollowersPopover(true)"
      >
        <div class="followers-popover-hd">
          <div :id="followersPopoverTitleId" class="followers-popover-title">
            全部跟进人（<span class="t-num">{{ activeFollowersPopover.names.length }}</span>）
          </div>
          <button
            type="button"
            class="btn btn-text followers-popover-close"
            aria-label="关闭跟进人名单"
            @click="closeFollowersPopover(true)"
          >
            ✕
          </button>
        </div>
        <ul class="followers-popover-list">
          <li
            v-for="{ item: name, index: idx } in popoverPagination.indexedItems.value"
            :key="`${activeFollowersPopover.projectId}-${idx}`"
            class="followers-popover-item"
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
          class="followers-popover-pagination"
        />
      </div>
    </Teleport>

    <!-- 新建/编辑项目抽屉 -->
    <ProjectFormDrawer
      :open="drawerOpen"
      :project="editingProject"
      :default-group-id="activeGroupId"
      @close="drawerOpen = false"
      @saved="onDrawerSaved"
    />

    <!-- 快捷归档二次确认弹窗 -->
    <AppModal
      :open="archiveModal.open"
      title="归档项目"
      width="520px"
      :dismissible="!archiveModal.submitting"
      @close="!archiveModal.submitting && (archiveModal.open = false)"
    >
      <p class="t-sm t-2 mb-3">
        确认归档项目「<b>{{ archiveModal.project?.name }}</b>」？归档后该项目将移入「归档管理」，不再自动加入新会议议程，历史记录会保留，可随时恢复启用。
      </p>
      <div class="form-item" style="margin-bottom: 0">
        <label class="form-label">选择归档状态</label>
        <select v-model="archiveModal.targetStatus" class="select">
          <option value="completed">已完成</option>
          <option value="paused">暂缓</option>
        </select>
      </div>
      <template #footer>
        <button
          type="button"
          class="btn"
          :disabled="archiveModal.submitting"
          @click="archiveModal.open = false"
        >
          取消
        </button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="archiveModal.submitting"
          @click="confirmArchive"
        >
          {{ archiveModal.submitting ? '归档中…' : '确认归档' }}
        </button>
      </template>
    </AppModal>

    <!-- 专用 admin 删除项目二次确认弹窗 -->
    <AppModal
      :open="deleteModal.open"
      title="删除项目确认"
      width="520px"
      :dismissible="!deleteModal.submitting"
      @close="!deleteModal.submitting && (deleteModal.open = false)"
    >
      <p class="t-sm t-2 mb-3">
        确认删除项目「<b>{{ deleteModal.project?.name }}</b>」？删除后项目将移入「归档管理 · 已删除项目（回收站）」，仅管理员可恢复。若该项目存在未结束的会议议程或在途 Jira 任务，系统将阻断删除。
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
.project-top-tabs .tab {
  white-space: nowrap;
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
.filter-select-status {
  width: clamp(144px, 9.5em, 210px);
}
.filter-mine-chip {
  min-height: var(--ctl-md);
  height: auto;
}
.project-row {
  cursor: pointer;
}
.project-table {
  table-layout: fixed;
}
.project-table th,
.project-table td {
  padding-inline: var(--sp-3);
}
.project-table td {
  height: auto;
}
.project-table .col-name {
  min-width: 0;
  word-break: break-word;
  overflow-wrap: anywhere;
}
.project-table .col-reporter {
  width: clamp(88px, 6.2em, 136px);
}
.project-table .col-followers {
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
  grid-template-columns: minmax(6.5em, 1.15fr) minmax(4em, .75fr) minmax(6em, 1fr);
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
.metric-clear, .metric-total, .metric-unit {
  color: var(--text-2);
}
.metric-total, .metric-unit {
  font-size: var(--fs-sm);
}
.metric-time {
  font-size: var(--fs-body);
}
.event-count {
  color: var(--info-text);
}
.project-table .col-status {
  width: clamp(88px, 6em, 132px);
}
.project-table .col-op {
  width: clamp(190px, 13.5em, 270px);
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
.compact-followers-item {
  max-width: 100%;
}
.followers-trigger-compact {
  font-size: var(--fs-xs);
  padding: 1px 5px;
  margin: -1px -5px;
  gap: 4px;
}
.followers-trigger-compact .followers-more {
  min-height: calc(var(--ctl-xs) * 0.9);
  height: auto;
  padding: 0.1em 0.45em;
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
.pagination button.pg[disabled] {
  opacity: 0.45;
  cursor: not-allowed;
}

@container (max-width: 920px) {
  .project-table th,
  .project-table td {
    padding: 10px 8px;
  }
  .project-table .col-compact-hide {
    display: none;
  }
  .project-table .project-compact-meta {
    display: flex;
  }
  .project-table .col-summary {
    width: 36%;
  }
  .project-table .col-status {
    width: clamp(78px, 5.5em, 112px);
  }
  .project-table .col-op {
    width: clamp(120px, 8.5em, 180px);
    white-space: normal;
  }
  .project-table .op-actions {
    flex-wrap: wrap;
    gap: 4px 10px;
  }
}
</style>

<style>
.followers-popover {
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
.followers-popover:focus {
  outline: none;
}
.followers-popover:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}
.followers-popover-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding-bottom: var(--sp-2);
  margin-bottom: var(--sp-2);
  border-bottom: 1px solid var(--border-2);
}
.followers-popover-title {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-2);
}
.followers-popover-close {
  min-height: var(--ctl-xs);
  height: auto;
  min-width: var(--ctl-xs);
  padding: 0.15em 0.35em;
  font-size: var(--fs-xs);
  color: var(--text-3);
}
.followers-popover-close:hover {
  color: var(--text-1);
}
.followers-popover-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-height: min(260px, calc(100vh - 96px));
  overflow-y: auto;
  overscroll-behavior: contain;
}
.followers-popover-item {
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
.followers-popover-pagination {
  margin-top: var(--sp-2);
  padding-top: var(--sp-2);
  border-top: 1px solid var(--border-2);
}
</style>
