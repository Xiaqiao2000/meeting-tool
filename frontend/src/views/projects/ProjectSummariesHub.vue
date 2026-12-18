<script setup lang="ts">
import ResponsiveTable from '@/components/ResponsiveTable.vue'
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import DeleteProjectSummary from './DeleteProjectSummary.vue'
import AiWritingPanel from '@/components/AiWritingPanel.vue'
import PersonalDrafts from '@/components/PersonalDrafts.vue'
import StructuredTextView from '@/components/StructuredTextView.vue'
import AppDrawer from '@/components/AppDrawer.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import { ApiError, api } from '@/api/client'
import type {
  ProjectListItem,
  ProjectSummary,
  ProjectSummaryOverview
} from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
import { buildProjectDetailLocation } from '@/router/navigation'
import { useAppStore } from '@/stores/app'
import { formatDateTime } from '@/utils/format'
import { TEXT_MAX_LEN, projectOverviewCells, useSummaryDraftActions } from './projectSummaryDraft'

const props = defineProps<{
  projects: ProjectListItem[]
}>()

const store = useAppStore()
const deleteTarget = ref<ProjectSummary | null>(null)

function formatLocalDate(d: Date): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

type RangePreset = '7d' | 'lastweek' | 'thisweek' | 'lastmonth' | 'thismonth' | '30d'

function getRangePreset(preset: RangePreset): { start: string; end: string } {
  const now = new Date()
  if (preset === '7d') {
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 6)
    return { start: formatLocalDate(start), end: formatLocalDate(now) }
  }
  if (preset === '30d') {
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 29)
    return { start: formatLocalDate(start), end: formatLocalDate(now) }
  }
  if (preset === 'lastweek' || preset === 'thisweek') {
    const dayOfWeek = now.getDay() || 7
    const thisMonday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - (dayOfWeek - 1))
    if (preset === 'thisweek') {
      const thisSunday = new Date(thisMonday)
      thisSunday.setDate(thisMonday.getDate() + 6)
      return { start: formatLocalDate(thisMonday), end: formatLocalDate(thisSunday) }
    }
    const lastMonday = new Date(thisMonday)
    lastMonday.setDate(thisMonday.getDate() - 7)
    const lastSunday = new Date(thisMonday)
    lastSunday.setDate(thisMonday.getDate() - 1)
    return { start: formatLocalDate(lastMonday), end: formatLocalDate(lastSunday) }
  }
  if (preset === 'lastmonth') {
    const first = new Date(now.getFullYear(), now.getMonth() - 1, 1)
    const last = new Date(now.getFullYear(), now.getMonth(), 0)
    return { start: formatLocalDate(first), end: formatLocalDate(last) }
  }
  const first = new Date(now.getFullYear(), now.getMonth(), 1)
  return { start: formatLocalDate(first), end: formatLocalDate(now) }
}

const init30d = getRangePreset('30d')
const filterStartDate = ref(init30d.start)
const filterEndDate = ref(init30d.end)
const keyword = ref('')

const loading = ref(true)
const loadError = ref('')
const summaries = ref<ProjectSummary[]>([])
const expandedIds = ref<Set<number>>(new Set())

let listReqSeq = 0
let overviewReqSeq = 0

const projectsById = computed(() => new Map(props.projects.map((p) => [p.id, p])))

// Projects user can create/backfill a summary for: non-deleted with summary permission (active first, archived clearly labeled)
function archivedProjectLabel(p: ProjectListItem | undefined): string {
  if (!p || !store.isArchivedProject(p)) return ''
  if (p.status === 'completed') return '已归档·已完成'
  if (p.status === 'paused') return '已归档·已暂停'
  return '已归档'
}

const manageableProjects = computed(() =>
  store.sortProjectsByGroup(
    props.projects.filter((p) => !p.deleted && store.canManageProjectSummary(p))
  ).sort((a, b) => Number(store.isArchivedProject(a)) - Number(store.isArchivedProject(b)))
)

function canEditSummaryRow(row: ProjectSummary): boolean {
  const proj = projectsById.value.get(row.project_id)
  if (proj) return store.canManageProjectSummary(proj)
  return store.isDedicatedAdmin.value
}

const filteredSummaries = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  if (!q) return summaries.value
  return summaries.value.filter((s) => {
    const hay = `${s.project_name || ''} ${s.progress || ''} ${s.risk || ''} ${s.plans || ''} ${s.start_date} ${s.end_date}`.toLowerCase()
    return hay.includes(q)
  })
})

const pager = useClientPagination(filteredSummaries, 12)

watch(keyword, () => {
  pager.resetPage()
})

function isExpanded(id: number): boolean {
  return expandedIds.value.has(id)
}

function toggleExpand(id: number) {
  const next = new Set(expandedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expandedIds.value = next
}

function needsExpandToggle(row: ProjectSummary): boolean {
  if (expandedIds.value.has(row.id)) return true
  const p = row.progress || ''
  const r = row.risk || ''
  const pl = row.plans || ''
  return (
    p.length > 90 ||
    r.length > 90 ||
    pl.length > 90 ||
    /[\r\n]/.test(p) ||
    /[\r\n]/.test(r) ||
    /[\r\n]/.test(pl)
  )
}

function resolveRowProjectName(row: Pick<ProjectSummary, 'project_id' | 'project_name'>): string {
  return (
    row.project_name ||
    projectsById.value.get(row.project_id)?.name ||
    (row.project_id ? `项目 #${row.project_id}` : '')
  )
}

function buildSummaryClipboardText(params: {
  projectName: string
  startDate: string
  endDate: string
  progress: string
  risk: string
  plans: string
}): string {
  const head = params.projectName
    ? `【${params.projectName}】周期总结（${params.startDate} ~ ${params.endDate}）`
    : `周期总结（${params.startDate} ~ ${params.endDate}）`
  return [
    head,
    `【工作进展】\n${params.progress.trim() || '—'}`,
    `【风险与需协调】\n${params.risk.trim() || '—'}`,
    `【后续计划】\n${params.plans.trim() || '—'}`
  ].join('\n\n')
}

async function writeClipboard(text: string, successMsg: string) {
  try {
    await navigator.clipboard.writeText(text)
    store.toast(successMsg, 'success')
  } catch {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.style.position = 'fixed'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    ta.select()
    document.execCommand('copy')
    document.body.removeChild(ta)
    store.toast(successMsg, 'success')
  }
}

function copySummaryRow(row: ProjectSummary) {
  const text = buildSummaryClipboardText({
    projectName: resolveRowProjectName(row),
    startDate: row.start_date,
    endDate: row.end_date,
    progress: row.progress || '',
    risk: row.risk || '',
    plans: row.plans || ''
  })
  void writeClipboard(text, '已复制总结（含进展、风险与后续计划）')
}

async function loadSummaries(silent = false) {
  const hasStart = Boolean(filterStartDate.value)
  const hasEnd = Boolean(filterEndDate.value)
  if (hasStart !== hasEnd) {
    if (!silent) {
      store.toast('请同时选择开始日期和结束日期，或点击「全部」清空周期', 'error')
    }
    return
  }
  if (hasStart && hasEnd && filterStartDate.value > filterEndDate.value) {
    if (!silent) {
      store.toast('开始日期不能晚于结束日期', 'error')
    }
    return
  }
  const seq = ++listReqSeq
  if (!silent) {
    loading.value = true
    loadError.value = ''
  }
  try {
    const query =
      filterStartDate.value || filterEndDate.value
        ? {
            start_date: filterStartDate.value || undefined,
            end_date: filterEndDate.value || undefined
          }
        : undefined
    const list = await api.listSummaries(query)
    if (seq !== listReqSeq) return
    summaries.value = Array.isArray(list) ? list : []
    loadError.value = ''
  } catch (err) {
    if (seq !== listReqSeq) return
    if (!silent) {
      loadError.value = err instanceof Error ? err.message : '加载项目总结总览失败'
      store.notifyError(err, '加载项目总结总览失败')
    }
  } finally {
    if (seq === listReqSeq) {
      loading.value = false
    }
  }
}

function applyFilterPreset(preset: '30d' | '7d' | 'thismonth' | 'all') {
  if (preset === 'all') {
    filterStartDate.value = ''
    filterEndDate.value = ''
  } else {
    const r = getRangePreset(preset)
    filterStartDate.value = r.start
    filterEndDate.value = r.end
  }
  pager.resetPage()
  loadSummaries()
}

function triggerFilterQuery() {
  pager.resetPage()
  loadSummaries()
}

function projectDetailLoc(projectId: number) {
  return buildProjectDetailLocation(projectId, { from: '/projects?tab=summaries' })
}

// ---- Create / Edit Drawer ----
const drawerOpen = ref(false)
const editing = ref<ProjectSummary | null>(null)
const saving = ref(false)
const conflictActive = ref(false)
const conflictLatest = ref<ProjectSummary | null>(null)
const conflictDeleted = ref(false)
const refreshingConflict = ref(false)
const form = reactive({
  project_id: 0,
  start_date: '',
  end_date: '',
  progress: '',
  risk: '',
  plans: '',
  error: ''
})

const initialFormSnapshot = reactive({
  project_id: 0,
  start_date: '',
  end_date: '',
  progress: '',
  risk: '',
  plans: ''
})

function captureFormSnapshot() {
  initialFormSnapshot.project_id = form.project_id
  initialFormSnapshot.start_date = form.start_date
  initialFormSnapshot.end_date = form.end_date
  initialFormSnapshot.progress = form.progress
  initialFormSnapshot.risk = form.risk
  initialFormSnapshot.plans = form.plans
}

const isFormDirty = computed(() =>
  Boolean(
    form.project_id !== initialFormSnapshot.project_id ||
      form.start_date !== initialFormSnapshot.start_date ||
      form.end_date !== initialFormSnapshot.end_date ||
      form.progress !== initialFormSnapshot.progress ||
      form.risk !== initialFormSnapshot.risk ||
      form.plans !== initialFormSnapshot.plans
  )
)

const formProjectId = computed(() => (editing.value ? editing.value.project_id : form.project_id))

const overviewLoading = ref(false)
const overviewError = ref('')
const overview = ref<ProjectSummaryOverview | null>(null)

const overviewCells = computed(() => projectOverviewCells(overview.value, form.end_date))

const isDrawerRangeValid = computed(() =>
  Boolean(formProjectId.value > 0 && form.start_date && form.end_date && form.start_date <= form.end_date)
)

function applyDrawerPreset(preset: '7d' | 'lastweek' | 'thisweek' | 'lastmonth' | 'thismonth') {
  const r = getRangePreset(preset)
  form.start_date = r.start
  form.end_date = r.end
  form.error = ''
}

async function loadOverview() {
  if (!drawerOpen.value || !isDrawerRangeValid.value) {
    overview.value = null
    overviewError.value = ''
    overviewLoading.value = false
    return
  }
  const seq = ++overviewReqSeq
  overviewLoading.value = true
  overviewError.value = ''
  try {
    const data = await api.getProjectSummaryOverview(
      formProjectId.value,
      form.start_date,
      form.end_date
    )
    if (seq !== overviewReqSeq) return
    overview.value = data
  } catch (err) {
    if (seq !== overviewReqSeq) return
    overview.value = null
    overviewError.value = err instanceof Error ? err.message : '区间概览加载失败'
  } finally {
    if (seq === overviewReqSeq) {
      overviewLoading.value = false
    }
  }
}

watch([drawerOpen, formProjectId, () => form.start_date, () => form.end_date], () => {
  if (drawerOpen.value) {
    loadOverview()
  }
})

function resetConflictState() {
  conflictActive.value = false
  conflictLatest.value = null
  conflictDeleted.value = false
}

async function refreshLatestConflictSummary(showToast = false) {
  const target = editing.value
  if (!target || refreshingConflict.value) return
  refreshingConflict.value = true
  try {
    const list = await api.listProjectSummaries(target.project_id)
    if (editing.value?.id !== target.id) return
    const latest = (Array.isArray(list) ? list : []).find((s) => s.id === target.id) || null
    conflictLatest.value = latest
    conflictDeleted.value = !latest
    if (showToast) {
      if (latest) {
        store.toast(`已刷新最新版本（v${latest.version}），当前草稿已保留`, 'info')
      } else {
        store.toast('该总结已被其他人删除，您的草稿已保留供复制', 'error', 4000)
      }
    }
  } catch (err) {
    if (showToast) {
      store.notifyError(err, '刷新最新总结版本失败')
    }
  } finally {
    refreshingConflict.value = false
  }
}

function rebaseDraftOnLatest() {
  if (!conflictLatest.value) return
  editing.value = conflictLatest.value
  resetConflictState()
  form.error = ''
  store.toast(`已切换至最新版本基准（v${editing.value.version}），当前草稿已保留`, 'success')
}

function loadLatestOverwriteDraft() {
  if (!conflictLatest.value) return
  const latest = conflictLatest.value
  personal.value?.clearFormLink()
  editing.value = latest
  form.start_date = latest.start_date || ''
  form.end_date = latest.end_date || ''
  form.progress = latest.progress || ''
  form.risk = latest.risk || ''
  form.plans = latest.plans || ''
  form.error = ''
  captureFormSnapshot()
  resetConflictState()
  store.toast('已加载服务端最新总结内容', 'info')
}

function copyCurrentDraft() {
  const projName = editing.value
    ? resolveRowProjectName(editing.value)
    : projectsById.value.get(form.project_id)?.name || ''
  const text = buildSummaryClipboardText({
    projectName: projName,
    startDate: form.start_date || '—',
    endDate: form.end_date || '—',
    progress: form.progress,
    risk: form.risk,
    plans: form.plans
  })
  void writeClipboard(text, '已复制当前总结草稿')
}

const { personal, savePrivateForm, bringSummary, applyAiProgressDraft } = useSummaryDraftActions(
  form, formProjectId, drawerOpen, openCreateDrawer, captureFormSnapshot, 'hub-summary-progress', store.toast
)

function openCreateDrawer() {
  if (manageableProjects.value.length === 0) {
    store.toast('暂无可撰写总结的参与项目', 'info')
    return
  }
  personal.value?.clearFormLink()
  editing.value = null
  resetConflictState()
  form.project_id = manageableProjects.value[0]?.id ?? 0
  const def = getRangePreset('thisweek')
  form.start_date = def.start
  form.end_date = def.end
  form.progress = ''
  form.risk = ''
  form.plans = ''
  form.error = ''
  captureFormSnapshot()
  overview.value = null
  overviewError.value = ''
  drawerOpen.value = true
}

function openEditDrawer(row: ProjectSummary) {
  if (!canEditSummaryRow(row)) return
  personal.value?.clearFormLink()
  editing.value = row
  resetConflictState()
  form.project_id = row.project_id
  form.start_date = row.start_date || ''
  form.end_date = row.end_date || ''
  form.progress = row.progress || ''
  form.risk = row.risk || ''
  form.plans = row.plans || ''
  form.error = ''
  captureFormSnapshot()
  overview.value = null
  overviewError.value = ''
  drawerOpen.value = true
}

function closeDrawer() {
  if (saving.value || personal.value?.busy) return
  if (isFormDirty.value) {
    const ok = window.confirm('当前总结表单有未保存的内容，确定放弃修改并关闭吗？')
    if (!ok) return
  }
  drawerOpen.value = false
  editing.value = null
  resetConflictState()
}

async function submitSummary() {
  if (saving.value || personal.value?.busy) return
  if (!form.project_id) {
    form.error = '请选择所属项目'
    return
  }
  if (!form.start_date || !form.end_date) {
    form.error = '请选择总结周期起止日期'
    return
  }
  if (form.start_date > form.end_date) {
    form.error = '开始日期不能晚于结束日期'
    return
  }
  const progress = form.progress.trim()
  const risk = form.risk.trim()
  const plans = form.plans.trim()
  if (!progress && !risk && !plans) {
    form.error = '请至少填写进展、风险与需协调或后续计划中的一项'
    return
  }
  if (progress.length > TEXT_MAX_LEN) {
    form.error = `进展内容最长 ${TEXT_MAX_LEN} 字`
    return
  }
  if (risk.length > TEXT_MAX_LEN) {
    form.error = `风险与需协调内容最长 ${TEXT_MAX_LEN} 字`
    return
  }
  if (plans.length > TEXT_MAX_LEN) {
    form.error = `后续计划内容最长 ${TEXT_MAX_LEN} 字`
    return
  }

  form.error = ''
  saving.value = true
  try {
    if (editing.value) {
      await api.updateProjectSummary(editing.value.project_id, editing.value.id, {
        version: editing.value.version,
        start_date: form.start_date,
        end_date: form.end_date,
        progress,
        risk,
        plans
      })
      store.toast('项目总结已更新', 'success')
    } else {
      await api.createProjectSummary(form.project_id, {
        start_date: form.start_date,
        end_date: form.end_date,
        progress,
        risk,
        plans
      })
      store.toast('项目总结已保存', 'success')
    }
    const targetPid = editing.value ? editing.value.project_id : form.project_id
    captureFormSnapshot()
    drawerOpen.value = false
    editing.value = null
    resetConflictState()
    store.emitLiveSync('summary', { projectId: targetPid })
    await loadSummaries(true)
  } catch (err) {
    if (err instanceof ApiError && err.status === 404 && editing.value) {
      conflictActive.value = true
      conflictLatest.value = null
      conflictDeleted.value = true
      form.error = '该总结已被其他人删除，当前草稿已完整保留供复制'
      store.toast('该总结已被其他人删除，您的草稿已保留供复制', 'error', 4200)
      await loadSummaries(true)
    } else if (err instanceof ApiError && err.status === 409) {
      // Strictly preserve user draft on 409 (duplicate period or concurrent edit)
      if (editing.value) {
        conflictActive.value = true
        form.error =
          err.message || '该总结已被其他人修改或与同项目其他周期重复，当前草稿已完整保留'
        store.toast('保存存在版本或周期冲突，当前草稿已保留，请核对后重试', 'error', 4200)
        await Promise.all([loadSummaries(true), refreshLatestConflictSummary(false)])
      } else {
        form.error =
          '该项目在所选周期内已存在总结（或记录重复），当前草稿已完整保留，请调整起止日期或改为编辑已有总结'
        store.toast('所选周期已存在总结，当前草稿已保留', 'error', 4000)
        await loadSummaries(true)
      }
    } else {
      store.notifyError(err, editing.value ? '更新项目总结失败' : '新增项目总结失败')
    }
  } finally {
    saving.value = false
  }
}

let offSync: (() => void) | null = null

onMounted(() => {
  loadSummaries()
  offSync = store.onLiveSync((ev) => {
    if (ev.kind === 'summary' || ev.kind === 'project') {
      loadSummaries(true)
    }
  })
})

onBeforeUnmount(() => {
  ++listReqSeq
  ++overviewReqSeq
  if (offSync) offSync()
})
</script>

<template>
  <div class="summaries-hub">
    <!-- 顶部筛选与新建工具栏 -->
    <div class="hub-toolbar">
      <div class="hub-filters">
        <div class="hub-date-range">
          <ConfirmedDateTime
            v-model="filterStartDate"
            type="date"
            class="input hub-date-input"
            aria-label="筛选开始日期"
          />
          <span class="t-3 t-xs">~</span>
          <ConfirmedDateTime
            v-model="filterEndDate"
            type="date"
            class="input hub-date-input"
            aria-label="筛选结束日期"
          />
        </div>

        <button type="button" class="btn" @click="triggerFilterQuery">查询</button>

        <div class="chip-group">
          <button type="button" class="chip" @click="applyFilterPreset('7d')">近 7 天</button>
          <button type="button" class="chip" @click="applyFilterPreset('30d')">近 30 天</button>
          <button type="button" class="chip" @click="applyFilterPreset('thismonth')">本月</button>
          <button
            type="button"
            class="chip"
            :class="{ active: !filterStartDate && !filterEndDate }"
            @click="applyFilterPreset('all')"
          >
            全部
          </button>
        </div>

        <input
          v-model="keyword"
          type="search"
          class="input hub-search-input"
          placeholder="搜索项目名、进展、风险或后续计划…"
          aria-label="搜索项目总结"
        />
      </div>

      <div class="hub-actions">
        <PersonalDrafts ref="personal" scene="progress" :projects="projects" :bring="bringSummary" :disabled="saving" />
        <span v-if="!loading && !loadError" class="t-xs t-3">
          共 <span class="t-num">{{ filteredSummaries.length }}</span> 份
        </span>
        <RouterLink class="btn" :to="{ path: '/work-summaries/quarter', query: { scope: 'project' } }">
          项目季度总结
        </RouterLink>
        <button
          v-if="manageableProjects.length > 0"
          type="button"
          class="btn btn-primary"
          @click="openCreateDrawer"
        >
          + 新增项目总结
        </button>
      </div>
    </div>

    <div v-if="loading" class="panel hub-state-panel">
      <div class="skeleton" style="width: 34%" />
      <div class="skeleton" style="width: 90%" />
      <div class="skeleton" style="width: 76%" />
    </div>

    <div v-else-if="loadError" class="panel empty hub-state-panel">
      <div class="ico">!</div>
      <p>{{ loadError }}</p>
      <button type="button" class="btn" @click="loadSummaries()">重新加载</button>
    </div>

    <div v-else-if="filteredSummaries.length === 0" class="panel empty hub-state-panel">
      <div class="ico">▤</div>
      <p>
        {{
          summaries.length === 0
            ? '当前时间范围内暂无项目总结'
            : '没有符合关键字条件的项目总结'
        }}
      </p>
      <div class="flex items-center justify-center gap-2" style="flex-wrap: wrap">
        <button
          v-if="filterStartDate || filterEndDate || keyword.trim()"
          type="button"
          class="btn"
          @click="
            keyword = '';
            applyFilterPreset('all')
          "
        >
          查看全部总结
        </button>
        <button
          v-if="manageableProjects.length > 0"
          type="button"
          class="btn btn-primary"
          @click="openCreateDrawer"
        >
          + 新增项目总结
        </button>
      </div>
    </div>

    <template v-else>
      <div class="table-wrap hub-table-wrap">
        <ResponsiveTable :stack-below="990" class="hub-table">
          <thead>
            <tr>
              <th data-full class="col-proj">所属项目</th>
              <th data-full class="col-period">总结周期</th>
              <th class="col-progress">进展摘要</th>
              <th class="col-risk">风险与需协调</th>
              <th class="col-plans">后续计划</th>
              <th class="col-updated">更新时间</th>
              <th class="col-op">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in pager.items.value" :key="row.id">
              <td class="col-proj">
                <RouterLink
                  :to="projectDetailLoc(row.project_id)"
                  class="proj-name-link"
                >
                  {{ row.project_name || projectsById.get(row.project_id)?.name || `项目 #${row.project_id}` }}
                </RouterLink>
                <span
                  v-if="archivedProjectLabel(projectsById.get(row.project_id))"
                  class="tag tag-neutral ml-1"
                >
                  {{ archivedProjectLabel(projectsById.get(row.project_id)) }}
                </span>
                <div
                  v-if="row.created_by_name || row.created_by"
                  class="t-xs t-3 mt-1"
                >
                  {{ row.created_by_name || store.personName(row.created_by) }}
                </div>
              </td>
              <td class="col-period t-num t-sm" style="white-space: nowrap">
                {{ row.start_date }} ~ {{ row.end_date }}
              </td>
              <td class="col-progress">
                <div
                  class="summary-text"
                  :class="{ clamped: !isExpanded(row.id) }"
                >
                  <StructuredTextView :text="row.progress" empty-text="—" />
                </div>
                <button
                  v-if="needsExpandToggle(row)"
                  type="button"
                  class="expand-toggle-btn"
                  @click="toggleExpand(row.id)"
                >
                  {{ isExpanded(row.id) ? '收起' : '展开全文' }}
                </button>
              </td>
              <td class="col-risk">
                <div
                  class="summary-text"
                  :class="{ clamped: !isExpanded(row.id), 'is-risk': Boolean(row.risk) }"
                >
                  <StructuredTextView :text="row.risk" empty-text="—" />
                </div>
              </td>
              <td class="col-plans">
                <div
                  class="summary-text"
                  :class="{ clamped: !isExpanded(row.id) }"
                >
                  <StructuredTextView :text="row.plans" empty-text="—" />
                </div>
              </td>
              <td class="col-updated t-num t-sm t-2">
                {{ row.updated_at ? formatDateTime(row.updated_at).slice(0, 16) : '—' }}
              </td>
              <td class="col-op">
                <div class="op-actions">
                  <button
                    type="button"
                    class="link-btn"
                    title="复制总结（含进展、风险与后续计划）"
                    @click="copySummaryRow(row)"
                  >
                    复制总结
                  </button>
                  <button
                    v-if="canEditSummaryRow(row)"
                    type="button"
                    class="link-btn"
                    @click="openEditDrawer(row)"
                  >
                    编辑
                  </button>
                  <button v-if="canEditSummaryRow(row)" type="button" class="link-btn t-error" @click="deleteTarget = row">删除</button>
                  <RouterLink
                    :to="projectDetailLoc(row.project_id)"
                    class="link"
                    style="margin-right: 0"
                  >
                    详情
                  </RouterLink>
                </div>
              </td>
            </tr>
          </tbody>
        </ResponsiveTable>
      </div>

      <CompactPagination
        v-model:page="pager.page.value"
        v-model:page-size="pager.pageSize.value"
        :total="pager.total.value"
        :page-sizes="[12, 24, 50]"
        unit="份"
      />
    </template>

    <DeleteProjectSummary
      v-if="deleteTarget"
      :summary="deleteTarget"
      @close="deleteTarget = null"
      @refresh="loadSummaries(true)"
    />
    <!-- 新增 / 编辑项目总结抽屉 -->
    <AppDrawer
      :open="drawerOpen"
      :title="editing ? '编辑项目总结' : '新增项目总结'"
      width="640px"
      @close="closeDrawer"
    >
      <div v-if="editing && conflictActive" class="summary-conflict-box mb-4" role="alert">
        <div class="flex items-center justify-between gap-2 mb-2" style="flex-wrap: wrap">
          <b class="t-sm">
            {{
              conflictDeleted
                ? '该总结已被其他人删除（当前草稿已保留供复制）'
                : conflictLatest && conflictLatest.version !== editing.version
                  ? `检测到更新版本 v${conflictLatest.version}（当前编辑基准 v${editing.version}），草稿已保留`
                  : '保存冲突：当前草稿已保留，可调整周期或刷新最新版本核对'
            }}
          </b>
          <div class="flex items-center gap-2" style="flex-wrap: wrap">
            <button
              type="button"
              class="btn btn-sm"
              @click="copyCurrentDraft"
            >
              复制当前草稿
            </button>
            <button
              type="button"
              class="btn btn-sm"
              :disabled="refreshingConflict || saving"
              @click="refreshLatestConflictSummary(true)"
            >
              {{ refreshingConflict ? '刷新中…' : '刷新最新版本' }}
            </button>
            <button
              v-if="conflictLatest"
              type="button"
              class="btn btn-sm"
              :disabled="refreshingConflict || saving"
              @click="loadLatestOverwriteDraft"
            >
              加载最新版覆盖草稿
            </button>
            <button
              v-if="conflictLatest && conflictLatest.version !== editing.version"
              type="button"
              class="btn btn-sm btn-primary"
              :disabled="refreshingConflict || saving"
              @click="rebaseDraftOnLatest"
            >
              按 v{{ conflictLatest.version }} 保留草稿继续
            </button>
          </div>
        </div>
        <div v-if="conflictLatest" class="summary-conflict-preview t-xs">
          <div><span class="t-3">最新版周期：</span><span class="t-num">{{ conflictLatest.start_date }} ~ {{ conflictLatest.end_date }}</span></div>
          <div><span class="t-3">最新版进展：</span>{{ conflictLatest.progress || '（空）' }}</div>
          <div><span class="t-3">最新版风险：</span>{{ conflictLatest.risk || '（空）' }}</div>
          <div><span class="t-3">最新版后续计划：</span>{{ conflictLatest.plans || '（空）' }}</div>
        </div>
      </div>

      <div class="form-item">
        <label class="form-label">所属项目<span class="req">*</span></label>
        <input
          v-if="editing"
          type="text"
          class="input input-readonly"
          :value="editing.project_name || projectsById.get(editing.project_id)?.name || `项目 #${editing.project_id}`"
          readonly
          disabled
        />
        <select
          v-else
          v-model.number="form.project_id"
          class="select"
          @change="form.error = ''"
        >
          <option v-for="p in manageableProjects" :key="p.id" :value="p.id">
            {{ p.name }}（{{ store.isArchivedProject(p) ? `${archivedProjectLabel(p)} · ` : '' }}汇报人：{{ store.personName(p.reporter) }}）
          </option>
        </select>
      </div>

      <div class="form-item">
        <label class="form-label">总结周期<span class="req">*</span></label>
        <div class="flex items-center gap-2">
          <ConfirmedDateTime
            v-model="form.start_date"
            type="date"
            class="input"
            aria-label="开始日期"
            @update:model-value="form.error = ''"
          />
          <span class="t-3">~</span>
          <ConfirmedDateTime
            v-model="form.end_date"
            type="date"
            class="input"
            aria-label="结束日期"
            @update:model-value="form.error = ''"
          />
        </div>
        <div class="preset-row mt-2">
          <span class="t-xs t-3">快捷周期：</span>
          <button type="button" class="btn btn-sm" @click="applyDrawerPreset('7d')">近 7 天</button>
          <button type="button" class="btn btn-sm" @click="applyDrawerPreset('lastweek')">上一周</button>
          <button type="button" class="btn btn-sm" @click="applyDrawerPreset('thisweek')">本周</button>
          <button type="button" class="btn btn-sm" @click="applyDrawerPreset('lastmonth')">上一月</button>
          <button type="button" class="btn btn-sm" @click="applyDrawerPreset('thismonth')">本月</button>
        </div>
      </div>

      <!-- 区间概览卡片（周期末口径） -->
      <div class="overview-card mb-4">
        <div class="flex items-center justify-between mb-2">
          <span class="t-sm t-1" style="font-weight: 600">区间数据概览（辅助撰写）</span>
          <span v-if="overviewLoading" class="t-xs t-3">计算中…</span>
          <span v-else-if="!isDrawerRangeValid" class="t-xs t-error">请选择项目与有效周期</span>
          <span v-else class="t-xs t-3 t-num">{{ form.start_date }} ~ {{ form.end_date }}</span>
        </div>

        <div v-if="overviewError" class="t-xs t-error">{{ overviewError }}</div>

        <div v-else class="overview-grid">
          <div
            v-for="cell in overviewCells"
            :key="cell.key"
            class="ov-cell"
            :title="cell.tip || ''"
          >
            <div
              class="ov-num"
              :class="{
                'ov-success': cell.tone === 'success',
                'ov-warn': cell.tone === 'warn',
                'ov-error': cell.tone === 'error'
              }"
            >
              {{ cell.value }}
            </div>
            <div class="ov-lbl">{{ cell.label }}</div>
          </div>
        </div>
        <div class="t-xs t-3 mt-2">
          统计截至 {{ overview?.as_of || form.end_date }}。未完、阻塞和逾期按该日状态计算，未来排期单列。
        </div>
        <div v-for="warning in overview?.warnings" :key="warning" class="t-xs t-3 mt-2">{{ warning }}</div>
      </div>

      <!-- 周期总结 AI 辅助撰写 -->
      <AiWritingPanel
        v-if="drawerOpen"
        :draft-busy="saving || personal?.busy"
        class="mb-4"
        scene="progress"
        scope="project"
        :project-id="formProjectId"
        :start-date="form.start_date"
        :end-date="form.end_date"
        compact
        :default-open="false"
        title="AI 辅助撰写项目总结"
        generate-label="AI 生成总结"
        regenerate-label="重新生成"
        apply-label="填入当前总结表单"
        :context-ready="Boolean(formProjectId && form.start_date && form.end_date && isDrawerRangeValid)"
        disabled-reason="请先选择项目及总结起止日期"
        @apply="applyAiProgressDraft"
      >
        <template #draft-actions="{ doc, busy, verify }">
          <button type="button" class="btn btn-sm" :disabled="busy"
            title="私存当前预览，保留下方表单的内容"
            @click="personal?.savePreview(doc, formProjectId, verify)">保存为我的草稿</button>
        </template>
      </AiWritingPanel>

      <div class="form-item">
        <div class="form-label-row">
          <label class="form-label" for="hub-summary-progress">进展</label>
          <span class="t-xs t-3 t-num">{{ form.progress.length }} / {{ TEXT_MAX_LEN }}</span>
        </div>
        <textarea
          id="hub-summary-progress"
          v-model="form.progress"
          class="textarea"
          rows="5"
          :maxlength="TEXT_MAX_LEN"
          placeholder="本期完成了什么？"
          @input="form.error = ''"
        />
      </div>

      <div class="form-item">
        <div class="form-label-row">
          <label class="form-label" for="hub-summary-risk">风险与需协调</label>
          <span class="t-xs t-3 t-num">{{ form.risk.length }} / {{ TEXT_MAX_LEN }}</span>
        </div>
        <textarea
          id="hub-summary-risk"
          v-model="form.risk"
          class="textarea"
          rows="4"
          :maxlength="TEXT_MAX_LEN"
          placeholder="哪些问题需要协调？可能影响什么？"
          @input="form.error = ''"
        />
      </div>

      <div class="form-item" style="margin-bottom: 0">
        <div class="form-label-row">
          <label class="form-label" for="hub-summary-plans">后续计划</label>
          <span class="t-xs t-3 t-num">{{ form.plans.length }} / {{ TEXT_MAX_LEN }}</span>
        </div>
        <textarea
          id="hub-summary-plans"
          v-model="form.plans"
          class="textarea"
          rows="4"
          :maxlength="TEXT_MAX_LEN"
          placeholder="下一步做什么，预计何时完成？"
          @input="form.error = ''"
        />
        <div class="form-error" :class="{ show: Boolean(form.error) }">
          {{ form.error }}
        </div>
      </div>

      <div class="flex items-center justify-between gap-2 mt-2" style="flex-wrap: wrap">
        <p class="t-xs t-2" style="margin: 0">
          私稿仅本人可见；{{ editing ? '点「保存修改」才会更新原项目总结。' : '点「保存项目总结」后可在会议中引用。' }}
        </p>
        <button type="button" class="link-btn t-xs" :disabled="saving || personal?.busy" @click="personal?.open()">
          打开草稿箱 ›
        </button>
      </div>
      <template #footer>
        <button type="button" class="btn" :disabled="saving || personal?.busy" @click="savePrivateForm">
          {{ personal?.formLink ? '更新私稿' : '存为私稿' }}
        </button>
        <button type="button" class="btn" :disabled="saving || personal?.busy" @click="closeDrawer">取消</button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="saving || personal?.busy || conflictDeleted"
          @click="submitSummary"
        >
          {{ saving ? '保存中…' : editing ? '保存修改' : '保存项目总结' }}
        </button>
      </template>
    </AppDrawer>
  </div>
</template>

<style scoped>
.summaries-hub {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: var(--sp-4);
}

.hub-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
}

.hub-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  flex: 1 1 28rem;
  max-width: 100%;
  min-width: 0;
}

.hub-date-range {
  display: inline-flex;
  align-items: center;
  min-width: 0;
  max-width: 100%;
  gap: 6px;
}

:deep(.hub-date-input) {
  min-width: 0;
  width: clamp(128px, 9.4em, 156px);
}

.hub-search-input {
  width: clamp(180px, 15em, 260px);
  max-width: 100%;
}

.hub-actions {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  flex-wrap: wrap;
  min-width: 0;
  max-width: 100%;
}

@media (max-width: 640px) {
  .hub-filters, .hub-actions, .hub-date-range, .hub-search-input {
    flex-basis: 100%;
  }
  .hub-date-range :deep(.hub-date-input) {
    flex: 1 1 0;
  }
  .hub-actions {
    gap: var(--sp-2);
  }
}

.hub-state-panel {
  border: 1px solid var(--border);
  box-shadow: var(--shadow-1);
}

.hub-table-wrap {
  background: var(--bg-card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
}

.hub-table th {
  padding: var(--sp-3);
  font-size: var(--fs-sm);
}

.hub-table td {
  padding: var(--sp-3);
  font-size: var(--fs-sm);
  vertical-align: top;
}

.hub-table .col-proj {
  width: clamp(160px, 13em, 240px);
  word-break: break-word;
}

.hub-table .col-period {
  width: clamp(174px, 13.2em, 224px);
}

.hub-table .col-progress,
.hub-table .col-risk,
.hub-table .col-plans {
  min-width: 10.5em;
}

.hub-table .col-updated {
  width: clamp(130px, 9.8em, 168px);
  white-space: nowrap;
}

.hub-table .col-op {
  width: 13.5em;
  white-space: nowrap;
}

.proj-name-link {
  font-weight: 500;
  color: var(--text-1);
}

.proj-name-link:hover {
  color: var(--primary);
  text-decoration: underline;
}

.summary-text {
  color: var(--text-1);
  line-height: 1.6;
  word-break: break-word;
  overflow-wrap: anywhere;
}

.summary-text.is-risk :deep(.stv-root),
.summary-text.is-risk :deep(.stv-item) {
  color: var(--error-text, var(--error));
}

.summary-text.clamped {
  max-height: 5.1em;
  overflow: hidden;
  -webkit-mask-image: linear-gradient(180deg, #000 72%, transparent);
  mask-image: linear-gradient(180deg, #000 72%, transparent);
}

.expand-toggle-btn {
  margin-top: 4px;
  padding: 0;
  border: none;
  background: transparent;
  color: var(--primary);
  font-size: var(--fs-xs);
  cursor: pointer;
}

.expand-toggle-btn:hover {
  text-decoration: underline;
}

.op-actions {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--sp-3);
}

.link-btn {
  padding: 0;
  border: none;
  background: transparent;
  color: var(--primary);
  font-size: var(--fs-sm);
  cursor: pointer;
}

.link-btn:hover {
  text-decoration: underline;
}

.input-readonly {
  background: var(--bg-page);
  color: var(--text-2);
  cursor: not-allowed;
}

.preset-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.overview-card {
  background: var(--bg-page);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: var(--sp-3) var(--sp-4);
}

.overview-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: var(--sp-2);
}

@media (max-width: 620px) {
  .overview-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@media (max-width: 420px) {
  .overview-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.ov-cell {
  background: var(--bg-card);
  border: 1px solid var(--border-2);
  border-radius: var(--radius-sm);
  padding: var(--sp-2) var(--sp-3);
  text-align: center;
}

.ov-num {
  font-size: var(--fs-h2);
  font-weight: 700;
  font-family: var(--font-num);
  color: var(--text-1);
  line-height: 1.25;
}

.ov-num.ov-success {
  color: var(--success-text);
}

.ov-num.ov-warn {
  color: var(--warning-text);
}

.ov-num.ov-error {
  color: var(--error);
}

.ov-lbl {
  font-size: var(--fs-xs);
  color: var(--text-3);
  margin-top: 2px;
}

.form-label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--sp-2);
}

.form-label-row .form-label {
  margin-bottom: 0;
}

.mt-1 {
  margin-top: 2px;
}

.summary-conflict-box {
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
  border-radius: var(--radius);
  padding: var(--sp-3);
}

.summary-conflict-preview {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: var(--sp-2);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  border: 1px solid var(--border-2);
  color: var(--text-1);
  word-break: break-word;
}
</style>
