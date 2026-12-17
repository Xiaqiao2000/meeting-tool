<script setup lang="ts">
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import DeleteMeetingModal from './DeleteMeetingModal.vue'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import { api, ApiError } from '@/api/client'
import type {
  Meeting,
  MeetingKind,
  MeetingKindCounts,
  MeetingListRange,
  MeetingStatus
} from '@/api/types'
import { useClientPagination } from '@/composables/useClientPagination'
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

const store = useAppStore()
const router = useRouter()

const loading = ref(true)
const loadFailed = ref(false)
const meetings = ref<Meeting[]>([])
const total = ref(0)
const kindCounts = ref<MeetingKindCounts>({ all: 0, week: 0, month: 0 })

const deleteTarget = ref<Meeting | null>(null)
const showVoided = ref(false)
const kindFilter = ref<'' | MeetingKind>('')
const statusFilter = ref<'' | MeetingStatus>('')
const rangeFilter = ref<MeetingListRange>('all')
const keywordInput = ref('')
const appliedKeyword = ref('')

const page = ref(1)
const pageSize = ref(15)
const pageSizes = [15, 30, 50, 100]

let reqSeq = 0
let activeController: AbortController | null = null
let searchTimer: ReturnType<typeof setTimeout> | null = null

function isAbortError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false
  return (err as { name?: string }).name === 'AbortError'
}

function clearSearchTimer() {
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
}

async function loadMeetings() {
  if (activeController) {
    activeController.abort()
    activeController = null
  }
  const controller = new AbortController()
  activeController = controller
  const seq = ++reqSeq
  loading.value = true
  loadFailed.value = false

  const queryVoided = showVoided.value && store.canCreateMeeting.value ? 1 : 0
  try {
    const res = await api.listMeetingsPage({
      page: page.value,
      page_size: pageSize.value,
      voided: queryVoided,
      kind: kindFilter.value,
      status: statusFilter.value,
      range: rangeFilter.value,
      q: appliedKeyword.value,
      signal: controller.signal
    })
    if (seq !== reqSeq) return
    meetings.value = Array.isArray(res?.items) ? res.items : []
    total.value = Math.max(0, Number(res?.total) || 0)
    page.value = Math.max(1, Number(res?.page) || 1)
    pageSize.value = Math.max(1, Number(res?.page_size) || pageSize.value)
    kindCounts.value = res?.kind_counts || { all: total.value, week: 0, month: 0 }
  } catch (err) {
    if (seq !== reqSeq || isAbortError(err)) return
    loadFailed.value = true
    meetings.value = []
    total.value = 0
    kindCounts.value = { all: 0, week: 0, month: 0 }
    store.notifyError(err, '加载会议列表失败')
  } finally {
    if (seq === reqSeq) {
      loading.value = false
      if (activeController === controller) {
        activeController = null
      }
    }
  }
}

watch(keywordInput, (val) => {
  clearSearchTimer()
  const trimmed = val.trim()
  if (trimmed === appliedKeyword.value) return
  searchTimer = setTimeout(() => {
    searchTimer = null
    appliedKeyword.value = trimmed
  }, 220)
})

function triggerImmediateSearch() {
  clearSearchTimer()
  const trimmed = keywordInput.value.trim()
  if (trimmed !== appliedKeyword.value) {
    appliedKeyword.value = trimmed
  } else {
    page.value = 1
    loadMeetings()
  }
}

watch([showVoided, kindFilter, statusFilter, rangeFilter, appliedKeyword], () => {
  page.value = 1
  loadMeetings()
})

watch(
  () => store.canCreateMeeting.value,
  (allowed) => {
    if (!allowed && showVoided.value) {
      showVoided.value = false
    }
  }
)

function onPageChange(nextPage: number) {
  if (nextPage === page.value) return
  page.value = nextPage
  loadMeetings()
}

function onPageSizeChange(nextSize: number) {
  if (nextSize === pageSize.value) return
  pageSize.value = nextSize
  page.value = 1
  loadMeetings()
}

function switchVoidedTab(nextVoided: boolean) {
  if (!store.canCreateMeeting.value) return
  if (showVoided.value === nextVoided) return
  showVoided.value = nextVoided
}

const hasActiveFilter = computed(() =>
  Boolean(
    kindFilter.value ||
      statusFilter.value ||
      rangeFilter.value !== 'all' ||
      keywordInput.value.trim() ||
      appliedKeyword.value
  )
)

function resetFilters() {
  clearSearchTimer()
  const needsManualReload =
    !kindFilter.value &&
    !statusFilter.value &&
    rangeFilter.value === 'all' &&
    !appliedKeyword.value
  kindFilter.value = ''
  statusFilter.value = ''
  rangeFilter.value = 'all'
  keywordInput.value = ''
  appliedKeyword.value = ''
  if (needsManualReload) {
    page.value = 1
    loadMeetings()
  }
}

let offSync: (() => void) | null = null
onMounted(() => {
  loadMeetings()
  offSync = store.onLiveSync((ev) => {
    if (ev.kind === 'meeting' || ev.kind === 'present') {
      loadMeetings()
    }
  })
})

onBeforeUnmount(() => {
  clearSearchTimer()
  if (activeController) {
    activeController.abort()
    activeController = null
  }
  if (offSync) offSync()
})

function formatScheduled(iso: string | null | undefined): string {
  if (!iso) return '—'
  return formatDateTime(iso).slice(0, 16)
}

function goDetail(id: number) {
  router.push(`/meetings/${id}`)
}

function goMinutes(id: number) {
  router.push(`/meetings/${id}/minutes`)
}

// ============================================================
// 筹备中会议基本资料编辑弹窗
// ============================================================
const editModalOpen = ref(false)
const editingMeeting = ref<Meeting | null>(null)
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

function openEditModal(m: Meeting) {
  if (m.status !== 'draft' || !store.canControlMeeting(m)) return
  editingMeeting.value = m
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
  editingMeeting.value = null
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
  const target = editingMeeting.value
  if (!target || savingEdit.value) return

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
    await api.updateMeeting(target.id, {
      version: target.version,
      title,
      kind: editForm.kind,
      start_date: editForm.start_date,
      end_date: editForm.end_date,
      scheduled_at: toIsoWithLocalOffset(editForm.scheduled_at),
      place: editForm.place.trim(),
      attendees: dedupAttendees
    })
    editModalOpen.value = false
    editingMeeting.value = null
    store.toast('会议资料已更新', 'success')
    store.emitLiveSync('meeting', { meetingId: target.id })
    await loadMeetings()
  } catch (err) {
    const isConflict = err instanceof ApiError && err.status === 409
    store.notifyError(err, '更新会议资料失败')
    await loadMeetings()
    if (isConflict && editingMeeting.value?.id === target.id) {
      let latest = meetings.value.find((m) => m.id === target.id)
      if (!latest) {
        try {
          latest = await api.getMeeting(target.id)
        } catch {
          latest = undefined
        }
      }
      if (latest && !latest.voided_at && latest.status === 'draft' && store.canControlMeeting(latest)) {
        editingMeeting.value = latest
        editForm.error = '会议版本已更新，已同步最新版本号，请核对后再次点击「保存修改」'
      } else {
        editModalOpen.value = false
        editingMeeting.value = null
        store.toast('该会议状态已变更或已移除，已关闭编辑弹窗', 'info')
      }
    }
  } finally {
    savingEdit.value = false
  }
}

// ============================================================
// 作废 / 恢复会议记录
// ============================================================
const voidTarget = ref<Meeting | null>(null)
const voidingBusy = ref(false)
const restoringId = ref<number | null>(null)

function openVoidModal(m: Meeting) {
  if (!store.canVoidMeeting(m)) return
  voidTarget.value = m
}

async function confirmVoidMeeting() {
  const target = voidTarget.value
  if (!target || voidingBusy.value) return
  voidingBusy.value = true
  try {
    await api.voidMeeting(target.id, target.version)
    voidTarget.value = null
    store.toast('会议已作废，可随时在「已作废」列表中恢复', 'success')
    store.emitLiveSync('meeting', { meetingId: target.id })
    await loadMeetings()
  } catch (err) {
    const isConflict = err instanceof ApiError && err.status === 409
    store.notifyError(err, '作废会议失败')
    await loadMeetings()
    if (isConflict && voidTarget.value?.id === target.id) {
      let latest = meetings.value.find((m) => m.id === target.id)
      if (!latest) {
        try {
          latest = await api.getMeeting(target.id)
        } catch {
          latest = undefined
        }
      }
      if (latest && !latest.voided_at && store.canVoidMeeting(latest)) {
        voidTarget.value = latest
        store.toast('会议版本已刷新，请确认后再次点击「确认作废」', 'info')
      } else {
        voidTarget.value = null
        store.toast('该会议状态已变更或已作废，已关闭确认弹窗', 'info')
      }
    }
  } finally {
    voidingBusy.value = false
  }
}

async function handleRestoreMeeting(m: Meeting) {
  if (!store.canRestoreMeeting(m) || restoringId.value === m.id) return
  restoringId.value = m.id
  try {
    await api.restoreMeeting(m.id, m.version)
    store.toast(`已恢复「${m.title}」至原阶段（${meetingStatusLabel(m.status)}）`, 'success')
    store.emitLiveSync('meeting', { meetingId: m.id })
    await loadMeetings()
  } catch (err) {
    store.notifyError(err, '恢复会议失败')
    await loadMeetings()
  } finally {
    restoringId.value = null
  }
}
</script>

<template>
  <div>
    <div class="page-hd">
      <h1 class="t-h1">会议中心</h1>
      <div class="flex items-center gap-3" style="flex-wrap: wrap">
        <div
          v-if="store.canCreateMeeting.value"
          class="chip-group"
          role="tablist"
          aria-label="会议记录状态视图"
        >
          <button
            type="button"
            role="tab"
            class="chip"
            :class="{ active: !showVoided }"
            :aria-selected="!showVoided"
            @click="switchVoidedTab(false)"
          >
            有效会议
          </button>
          <button
            type="button"
            role="tab"
            class="chip"
            :class="{ active: showVoided }"
            :aria-selected="showVoided"
            @click="switchVoidedTab(true)"
          >
            已作废
          </button>
        </div>

        <button
          v-if="store.canCreateMeeting.value"
          type="button"
          class="btn btn-primary"
          @click="router.push('/meetings/new')"
        >
          + 创建会议
        </button>
      </div>
    </div>

    <div v-if="showVoided" class="voided-banner mb-4">
      <span>
        <b>已作废会议：</b>恢复后将回到原会议阶段。
      </span>
    </div>

    <div class="panel mb-4" style="padding: var(--sp-4)">
      <div class="flex items-center justify-between gap-3" style="flex-wrap: wrap">
        <div class="chip-group" role="tablist" aria-label="会议类型筛选">
          <button
            type="button"
            class="chip"
            :class="{ active: kindFilter === '' }"
            @click="kindFilter = ''"
          >
            <span>全部</span>
            <span class="cnt">{{ kindCounts.all }}</span>
          </button>
          <button
            type="button"
            class="chip"
            :class="{ active: kindFilter === 'week' }"
            @click="kindFilter = 'week'"
          >
            <span>周例会</span>
            <span class="cnt">{{ kindCounts.week }}</span>
          </button>
          <button
            type="button"
            class="chip"
            :class="{ active: kindFilter === 'month' }"
            @click="kindFilter = 'month'"
          >
            <span>月度会议</span>
            <span class="cnt">{{ kindCounts.month }}</span>
          </button>
        </div>

        <div class="filter-bar" style="margin-bottom: 0">
          <select v-model="statusFilter" class="select list-filter-select" aria-label="会议状态筛选">
            <option value="">{{ showVoided ? '全部原阶段' : '全部状态' }}</option>
            <option value="draft">筹备中</option>
            <option value="locked">议程已锁定</option>
            <option value="live">进行中</option>
            <option value="ended">已结束</option>
          </select>

          <select v-model="rangeFilter" class="select list-filter-select" aria-label="时间范围筛选">
            <option value="all">全部时间</option>
            <option value="recent3m">最近 3 个月</option>
            <option value="thisMonth">本月及以后</option>
          </select>

          <input
            v-model="keywordInput"
            type="search"
            class="input list-filter-search"
            placeholder="搜索会议标题 / 地点 / 主持人"
            @keydown.enter.prevent="triggerImmediateSearch"
          />

          <button v-if="hasActiveFilter" type="button" class="btn" @click="resetFilters">
            重置
          </button>
        </div>
      </div>
    </div>

    <div class="panel" style="padding: 0; overflow: hidden">
      <div v-if="loading" style="padding: var(--sp-6)">
        <div class="skeleton" style="width: 45%" />
        <div class="skeleton" style="width: 85%" />
        <div class="skeleton" style="width: 70%" />
      </div>

      <div v-else-if="loadFailed" class="empty">
        <p>未能读取会议列表</p>
        <button type="button" class="btn" @click="loadMeetings">重新读取</button>
      </div>

      <div v-else-if="meetings.length === 0 && hasActiveFilter" class="empty">
        <div class="ico">◈</div>
        <p>没有符合当前筛选条件的{{ showVoided ? '已作废' : '' }}会议</p>
        <button type="button" class="btn" @click="resetFilters">清空筛选条件</button>
      </div>

      <div v-else-if="meetings.length === 0 && showVoided" class="empty">
        <div class="ico">◈</div>
        <p>暂无已作废会议</p>
      </div>

      <div v-else-if="meetings.length === 0" class="empty">
        <div class="ico">◈</div>
        <p>暂无会议，创建一场开始筹备</p>
        <button
          v-if="store.canCreateMeeting.value"
          type="button"
          class="btn btn-primary"
          @click="router.push('/meetings/new')"
        >
          + 创建会议
        </button>
      </div>

      <template v-else>
        <div class="table-wrap">
          <table class="table meeting-list-table">
            <thead>
              <tr>
                <th class="col-title">会议标题</th>
                <th style="width: 6.5em">类型</th>
                <th style="width: 14em">时间范围</th>
                <th style="width: 7.5em">{{ showVoided ? '原阶段' : '状态' }}</th>
                <th style="width: 11.5em">{{ showVoided ? '作废时间' : '会议时间' }}</th>
                <th style="width: 9.5em">地点</th>
                <th style="width: 7em">主持人</th>
                <th class="col-op" :style="{ width: showVoided ? '9em' : '15em' }">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="m in meetings"
                :key="m.id"
                :class="{ 'meeting-row': !showVoided, 'voided-row': showVoided }"
                @click="!showVoided && goDetail(m.id)"
              >
                <td class="meeting-name">
                  <div class="mt-title">{{ m.title }}</div>
                  <div class="t-xs t-3 mt-1">
                    参会 <span class="t-num">{{ (m.attendees || []).length }}</span> 人
                  </div>
                </td>
                <td class="meeting-kind">
                  <span class="tag tag-default">{{ meetingKindLabel(m.kind) }}</span>
                </td>
                <td class="t-num t-sm meeting-period" data-label="时间范围">
                  {{ m.start_date }} ~ {{ m.end_date }}
                </td>
                <td class="meeting-stage">
                  <span class="tag" :class="meetingStatusTagClass(m.status)">
                    {{ meetingStatusLabel(m.status) }}
                  </span>
                </td>
                <td class="t-num t-sm t-2 meeting-time" :data-label="showVoided ? '作废时间' : '会议时间'">
                  {{ showVoided ? formatDateTime(m.voided_at) : formatScheduled(m.scheduled_at) }}
                </td>
                <td class="t-2 meeting-place" data-label="地点">
                  <span class="ellipsis place-ellipsis" :title="m.place || ''">
                    {{ m.place || '—' }}
                  </span>
                </td>
                <td class="t-2 meeting-host" data-label="主持人">{{ store.personName(m.host) }}</td>
                <td class="col-op" @click.stop>
                  <div class="op-links">
                  <template v-if="showVoided">
                    <button
                      v-if="store.canRestoreMeeting(m)"
                      type="button"
                      class="btn btn-sm"
                      :disabled="restoringId === m.id"
                      @click="handleRestoreMeeting(m)"
                    >
                      {{ restoringId === m.id ? '恢复中…' : '恢复' }}
                    </button>
                  </template>
                  <template v-else>
                    <a class="link" @click.prevent="goDetail(m.id)">进入</a>
                    <a class="link" @click.prevent="goMinutes(m.id)">纪要</a>
                    <a
                      v-if="m.status === 'draft' && store.canControlMeeting(m)"
                      class="link"
                      @click.prevent="openEditModal(m)"
                    >
                      编辑
                    </a>
                    <a
                      v-if="store.canVoidMeeting(m)"
                      class="link link-danger"
                      @click.prevent="openVoidModal(m)"
                    >
                      作废
                    </a>
                  </template>
                  <button v-if="store.canDeleteMeeting(m)" type="button" class="link-btn link-danger" @click="deleteTarget = m">删除</button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="table-footer">
          <CompactPagination
            :page="page"
            :page-size="pageSize"
            :total="total"
            :page-sizes="pageSizes"
            unit="场"
            :hide-single-page="false"
            @update:page="onPageChange"
            @update:page-size="onPageSizeChange"
          />
        </div>
      </template>
    </div>

    <!-- 筹备中会议资料编辑弹窗 -->
    <DeleteMeetingModal v-if="deleteTarget" :meeting="deleteTarget" @close="deleteTarget = null"
      @refresh="loadMeetings" @deleted="deleteTarget = null; loadMeetings()" />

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
        <button type="button" class="btn" :disabled="savingEdit" @click="closeEditModal">取消</button>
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

    <!-- 作废会议二次确认弹窗 -->
    <AppModal
      :open="Boolean(voidTarget)"
      title="确认作废会议记录"
      width="480px"
      :dismissible="!voidingBusy"
      @close="voidTarget = null"
    >
      <p class="t-body t-1">
        确认作废会议「<b>{{ voidTarget?.title }}</b>」（当前阶段：<b>{{ meetingStatusLabel(voidTarget?.status) }}</b>）吗？
      </p>
      <ul class="void-notes mt-2">
        <li>作废后将从有效会议列表中隐藏，不再对外展示或进入详情；</li>
        <li>保留全部议程、汇报、冻结快照与纪要数据；</li>
        <li>可随时在「已作废」列表中恢复回原阶段（{{ meetingStatusLabel(voidTarget?.status) }}）。</li>
      </ul>
      <template #footer>
        <button type="button" class="btn" :disabled="voidingBusy" @click="voidTarget = null">
          取消
        </button>
        <button
          type="button"
          class="btn btn-danger"
          :disabled="voidingBusy"
          @click="confirmVoidMeeting"
        >
          {{ voidingBusy ? '作废中…' : '确认作废' }}
        </button>
      </template>
    </AppModal>
  </div>
</template>

<style scoped>
.list-filter-select {
  width: clamp(136px, 9.5em, 190px);
}
.list-filter-search {
  width: clamp(200px, 16vw, 300px);
}
.meeting-list-table th,
.meeting-list-table td {
  padding: var(--sp-3) var(--sp-3);
}
.meeting-list-table th:first-child,
.meeting-list-table td:first-child {
  padding-left: var(--sp-4);
}
.meeting-list-table th:last-child,
.meeting-list-table td:last-child {
  padding-right: var(--sp-4);
}
.meeting-list-table .col-title {
  min-width: 13em;
}
.place-ellipsis {
  display: inline-block;
  max-width: 10em;
  vertical-align: bottom;
}
.meeting-row {
  cursor: pointer;
}
.voided-row {
  cursor: default;
}
.mt-title {
  font-weight: 500;
  color: var(--text-1);
  transition: color 0.15s;
  word-break: break-word;
}
.meeting-row:hover .mt-title {
  color: var(--primary);
}
.mt-1 {
  margin-top: 2px;
}
.op-links {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--sp-3);
}
.op-links .link {
  margin-right: 0;
}
.op-links .link-btn {
  padding: 0;
  background: none;
  border: 0;
  font: inherit;
  cursor: pointer;
}
.op-links .link-btn:hover { text-decoration: underline; }
.meeting-period, .meeting-time { white-space: nowrap; }
@container (max-width: 1050px) {
  .meeting-list-table, .meeting-list-table tbody { display: block; }
  .meeting-list-table thead {
    position: absolute;
    width: 1px;
    height: 1px;
    clip-path: inset(50%);
    overflow: hidden;
  }
  .meeting-list-table tbody tr {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto auto;
    grid-template-areas:
      "title kind stage"
      "period time time"
      "host place place"
      "actions actions actions";
    align-items: center;
    gap: var(--sp-2) var(--sp-3);
    padding: var(--sp-3) var(--sp-4);
    border-bottom: 1px solid var(--border);
  }
  .meeting-list-table tbody tr td,
  .meeting-list-table tbody tr td:first-child,
  .meeting-list-table tbody tr td:last-child {
    padding: 0;
    border: 0;
    min-width: 0;
    font-size: var(--fs-sm);
    overflow-wrap: anywhere;
  }
  .meeting-list-table [data-label]::before {
    content: attr(data-label);
    color: var(--text-3);
    margin-right: var(--sp-2);
  }
  .meeting-name { grid-area: title; }
  .mt-title { font-size: var(--fs-body); font-weight: 600; }
  .meeting-kind { grid-area: kind; }
  .meeting-stage { grid-area: stage; }
  .meeting-period { grid-area: period; }
  .meeting-time { grid-area: time; }
  .meeting-place { grid-area: place; }
  .meeting-host { grid-area: host; }
  .meeting-list-table .col-op { grid-area: actions; white-space: normal; }
  .op-links { flex-wrap: wrap; gap: var(--sp-2) var(--sp-4); }
}
@container (max-width: 570px) {
  .meeting-list-table tbody tr {
    grid-template-areas:
      "title kind stage"
      "period period period"
      "time time time"
      "host place place"
      "actions actions actions";
  }
}
.table-footer {
  padding: var(--sp-2) var(--sp-4);
  border-top: 1px solid var(--border-2);
}
.voided-banner {
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-4);
  font-size: var(--fs-sm);
}
.void-notes {
  list-style: disc;
  padding-left: var(--sp-5);
  font-size: var(--fs-sm);
  color: var(--text-2);
  line-height: 1.7;
}
</style>
