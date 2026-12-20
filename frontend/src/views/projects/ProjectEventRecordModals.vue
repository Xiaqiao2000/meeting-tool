<script setup lang="ts">
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import { computed, reactive } from 'vue'
import AppModal from '@/components/AppModal.vue'
import { ApiError, api } from '@/api/client'
import type { Project, ProjectEvent } from '@/api/types'
import { useAppStore } from '@/stores/app'
import {
  isReservedAdminAccount,
  toDatetimeLocalInput,
  toIsoWithLocalOffset
} from '@/utils/format'
import { normalizeEventSystemText } from '@/utils/jiraActions'

const DEFAULT_DETAIL_URL = 'https://www.baidu.com/'
const TITLE_MAX_LEN = 100
const DESC_MAX_LEN = 4000
const URL_MAX_LEN = 2048

const props = defineProps<{
  project: Project
  filterStart?: string
  filterEnd?: string
}>()

const emit = defineEmits<{
  (e: 'saved'): void
  (e: 'deleted', eventId: number): void
}>()

const store = useAppStore()

// ---- Create / Edit manual event modal ----
const formModal = reactive({
  open: false,
  editing: null as ProjectEvent | null,
  title: '',
  occurred_at: '',
  description: '',
  detail_url: DEFAULT_DETAIL_URL,
  saving: false,
  conflictMsg: '',
  conflictNeedsRefresh: false,
  conflictDeleted: false,
  refreshingConflict: false,
  errors: {
    title: '',
    occurred_at: '',
    description: '',
    detail_url: ''
  }
})

// ---- Collected event occurred_at backfill modal ----
const occurredAtModal = reactive({
  open: false,
  target: null as ProjectEvent | null,
  occurred_at: '',
  saving: false,
  error: ''
})

// ---- Export (.xlsx) modal ----
const exportModal = reactive({
  open: false,
  start_date: '',
  end_date: '',
  error: ''
})

// ---- Delete manual event confirmation modal ----
const deleteModal = reactive({
  open: false,
  target: null as ProjectEvent | null,
  submitting: false
})

function isCollectedEvent(ev: Pick<ProjectEvent, 'source'> | null | undefined): boolean {
  return ev?.source === 'collected'
}

const canCreateEvent = computed(() => store.canCreateEvent(props.project))
const canEditCollectedOccurredAt = computed(() =>
  store.canEditCollectedEventOccurredAt(props.project)
)

function canEditEvent(ev: ProjectEvent): boolean {
  return store.canEditEvent(ev, props.project)
}

function levelTagClass(level: string | undefined): string {
  const upper = (level || '').trim().toUpperCase()
  if (!upper) return 'tag-default'
  if (
    ['P0', 'P1', 'S0', 'S1', 'CRITICAL', 'HIGH', 'SEV1', 'SEV0'].includes(upper) ||
    upper.includes('严重') ||
    upper.includes('紧急') ||
    upper.includes('重大')
  ) {
    return 'tag-error'
  }
  if (
    ['P2', 'S2', 'MEDIUM', 'WARN', 'WARNING', 'SEV2'].includes(upper) ||
    upper.includes('一般') ||
    upper.includes('中')
  ) {
    return 'tag-warning'
  }
  return 'tag-default'
}

function recorderNameOf(ev: ProjectEvent): string {
  if (isCollectedEvent(ev)) {
    const rawId = (ev.recorder || '').trim()
    if (!rawId || isReservedAdminAccount(rawId) || rawId.toLowerCase() === 'system') {
      return '系统自动采集'
    }
    const resolved = (ev.recorder_name || store.personName(rawId) || '').trim()
    if (
      !resolved ||
      resolved === '—' ||
      resolved === '系统管理员' ||
      isReservedAdminAccount(resolved)
    ) {
      return '系统自动采集'
    }
    return resolved
  }
  return ev.recorder_name || store.personName(ev.recorder)
}

function normalizeSafeHttpUrl(raw: string | null | undefined): string | null {
  if (!raw) return null
  const val = raw.trim()
  if (!val || val.length > URL_MAX_LEN) return null
  if (val.includes('\\') || /[\s\u0000-\u001f\u007f]/.test(val)) return null
  if (!/^https?:\/\//i.test(val)) return null

  const afterScheme = val.replace(/^https?:\/\//i, '')
  const authority = afterScheme.split(/[/?#]/)[0] || ''
  if (!authority || authority.includes('@')) return null

  try {
    const parsed = new URL(val)
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null
    if (parsed.username || parsed.password) return null
    const host = parsed.hostname
    if (!host) return null
    const isValidHost =
      host === 'localhost' ||
      host.includes('.') ||
      (host.startsWith('[') && host.endsWith(']'))
    if (!isValidHost) return null
    return val
  } catch {
    return null
  }
}

function formatLocalDate(d: Date): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

function getRecentDaysRange(days: number): { start: string; end: string } {
  const end = new Date()
  const start = new Date(end.getFullYear(), end.getMonth(), end.getDate() - (days - 1))
  return { start: formatLocalDate(start), end: formatLocalDate(end) }
}

function getThisMonthRange(): { start: string; end: string } {
  const now = new Date()
  const start = new Date(now.getFullYear(), now.getMonth(), 1)
  return { start: formatLocalDate(start), end: formatLocalDate(now) }
}

function parseUtcDateMs(ymd: string): number {
  const parts = ymd.split('-').map(Number)
  if (parts.length !== 3 || parts.some((n) => !Number.isInteger(n))) return Number.NaN
  const [y, m, d] = parts as [number, number, number]
  const ms = Date.UTC(y, m - 1, d)
  const check = new Date(ms)
  if (check.getUTCFullYear() !== y || check.getUTCMonth() !== m - 1 || check.getUTCDate() !== d) {
    return Number.NaN
  }
  return ms
}

function exceedsFullYearInclusive(startYmd: string, endYmd: string): boolean {
  const startMs = parseUtcDateMs(startYmd)
  const endMs = parseUtcDateMs(endYmd)
  if (Number.isNaN(startMs) || Number.isNaN(endMs)) return true
  const [y, m, d] = startYmd.split('-').map(Number) as [number, number, number]
  const maxEndMs = Date.UTC(y + 1, m - 1, d) - 86400000
  return endMs > maxEndMs
}

const formModalTitle = computed(() => (formModal.editing ? '编辑事件' : '新增事件'))
const formOccurredAtRequired = computed(
  () => !formModal.editing || Boolean(formModal.editing.occurred_at)
)

const formRecorderDisplay = computed(() => {
  if (formModal.editing) {
    const name = recorderNameOf(formModal.editing)
    if (
      !isCollectedEvent(formModal.editing) &&
      formModal.editing.recorder &&
      formModal.editing.recorder !== name
    ) {
      return `${name}（${formModal.editing.recorder}）`
    }
    return name || '—'
  }
  const user = store.state.user
  if (!user) return '当前登录账号'
  if (user.name && user.name !== user.id) {
    return `${user.name}（${user.id}）`
  }
  return user.name || user.id
})

function resetFormErrors() {
  formModal.errors.title = ''
  formModal.errors.occurred_at = ''
  formModal.errors.description = ''
  formModal.errors.detail_url = ''
}

function openCreate() {
  if (!canCreateEvent.value) {
    store.toast('仅本项目参与成员或系统管理员可新增事件', 'error')
    return
  }
  formModal.editing = null
  formModal.title = ''
  formModal.occurred_at = toDatetimeLocalInput(new Date().toISOString())
  formModal.description = ''
  formModal.detail_url = DEFAULT_DETAIL_URL
  formModal.saving = false
  formModal.conflictMsg = ''
  formModal.conflictNeedsRefresh = false
  formModal.conflictDeleted = false
  formModal.refreshingConflict = false
  resetFormErrors()
  formModal.open = true
}

function openEdit(ev: ProjectEvent) {
  if (isCollectedEvent(ev) || !canEditEvent(ev)) return
  formModal.editing = ev
  formModal.title = ev.title || ''
  formModal.occurred_at = toDatetimeLocalInput(ev.occurred_at)
  formModal.description = ev.description || ''
  formModal.detail_url = ev.detail_url || ''
  formModal.saving = false
  formModal.conflictMsg = ''
  formModal.conflictNeedsRefresh = false
  formModal.conflictDeleted = false
  formModal.refreshingConflict = false
  resetFormErrors()
  formModal.open = true
}

function closeFormModal() {
  if (formModal.saving) return
  formModal.open = false
  formModal.conflictMsg = ''
  formModal.conflictNeedsRefresh = false
  formModal.conflictDeleted = false
  formModal.refreshingConflict = false
}

async function refreshFormConflict() {
  const editing = formModal.editing
  if (!editing || formModal.refreshingConflict) return
  formModal.refreshingConflict = true
  const projectId = props.project.id
  try {
    const list = await api.listProjectEvents(projectId)
    if (!formModal.open || formModal.editing?.id !== editing.id || props.project.id !== projectId) return
    const latest = list.find((item) => item.id === editing.id) || null
    if (latest) {
      formModal.editing = latest
      formModal.conflictNeedsRefresh = false
      formModal.conflictDeleted = false
      formModal.conflictMsg = '已同步服务器最新版本号，当前编辑草稿已保留，确认无误后可重新保存。'
      store.toast('已刷新事件最新版本号，当前草稿已保留', 'info')
      emit('saved')
    } else {
      formModal.conflictNeedsRefresh = false
      formModal.conflictDeleted = true
      formModal.conflictMsg = '该事件已被其他人删除，无法继续保存，请复制所需内容后关闭弹窗。'
    }
  } catch (err) {
    store.notifyError(err, '刷新事件最新版本失败')
  } finally {
    formModal.refreshingConflict = false
  }
}

function clearDetailUrl() {
  formModal.detail_url = ''
  formModal.errors.detail_url = ''
}

function validateForm(): {
  title: string
  occurred_at?: string
  description: string
  detail_url: string
} | null {
  resetFormErrors()
  const title = formModal.title.trim()
  const description = formModal.description.trim()
  const detailUrl = formModal.detail_url.trim()
  const rawOccurred = formModal.occurred_at.trim()

  let ok = true
  if (!title) {
    formModal.errors.title = '请输入事件名称'
    ok = false
  } else if (title.length > TITLE_MAX_LEN) {
    formModal.errors.title = `事件名称最长 ${TITLE_MAX_LEN} 字`
    ok = false
  }

  let occurredAtIso: string | undefined
  if (rawOccurred) {
    const parsed = toIsoWithLocalOffset(rawOccurred)
    if (!parsed) {
      formModal.errors.occurred_at = '请填写有效的故障发生时间'
      ok = false
    } else {
      occurredAtIso = parsed
    }
  } else if (formOccurredAtRequired.value) {
    formModal.errors.occurred_at = '请选择故障发生时间'
    ok = false
  }

  if (!description) {
    formModal.errors.description = '请输入场景描述'
    ok = false
  } else if (description.length > DESC_MAX_LEN) {
    formModal.errors.description = `场景描述最长 ${DESC_MAX_LEN} 字`
    ok = false
  }

  if (detailUrl) {
    if (detailUrl.length > URL_MAX_LEN) {
      formModal.errors.detail_url = `详情网址最长 ${URL_MAX_LEN} 字`
      ok = false
    } else if (!normalizeSafeHttpUrl(detailUrl)) {
      formModal.errors.detail_url =
        '请填写有效的 http:// 或 https:// 网址（不能包含反斜杠或账号凭据）'
      ok = false
    }
  }

  if (!ok) return null
  const result: {
    title: string
    occurred_at?: string
    description: string
    detail_url: string
  } = { title, description, detail_url: detailUrl }
  if (occurredAtIso !== undefined) {
    result.occurred_at = occurredAtIso
  }
  return result
}

async function submitForm() {
  if (
    formModal.saving ||
    formModal.refreshingConflict ||
    formModal.conflictDeleted ||
    formModal.conflictNeedsRefresh
  ) {
    return
  }
  if (formModal.editing ? !canEditEvent(formModal.editing) : !canCreateEvent.value) {
    store.toast('当前账号无权执行该事件操作', 'error')
    return
  }
  const payload = validateForm()
  if (!payload) return

  formModal.saving = true
  const projectId = props.project.id
  try {
    if (formModal.editing) {
      const patch: {
        version: number
        title: string
        description: string
        detail_url: string
        occurred_at?: string
      } = {
        version: formModal.editing.version,
        title: payload.title,
        description: payload.description,
        detail_url: payload.detail_url
      }
      if (payload.occurred_at !== undefined) {
        patch.occurred_at = payload.occurred_at
      }
      await api.updateProjectEvent(projectId, formModal.editing.id, patch)
      formModal.open = false
      formModal.conflictMsg = ''
      formModal.conflictNeedsRefresh = false
      formModal.conflictDeleted = false
      store.toast('事件已更新', 'success')
    } else {
      await api.createProjectEvent(projectId, {
        title: payload.title,
        occurred_at: payload.occurred_at!,
        description: payload.description,
        detail_url: payload.detail_url
      })
      formModal.open = false
      store.toast('事件已新增', 'success')
    }
    store.emitLiveSync('event', { projectId })
    emit('saved')
  } catch (err) {
    if (err instanceof ApiError && err.status === 409 && formModal.editing) {
      formModal.conflictMsg =
        err.message || '该事件已被其他人修改，当前编辑草稿已保留。请先点击「刷新最新版本号」核对后再重新保存。'
      formModal.conflictNeedsRefresh = true
      formModal.conflictDeleted = false
      store.toast('事件已被其他人修改，当前草稿已保留', 'error', 3600)
      emit('saved')
    } else {
      store.notifyError(err, formModal.editing ? '更新事件失败' : '新增事件失败')
    }
  } finally {
    formModal.saving = false
  }
}

function openOccurredAt(ev: ProjectEvent) {
  if (!isCollectedEvent(ev) || Boolean(ev.occurred_at) || !canEditCollectedOccurredAt.value) return
  occurredAtModal.target = ev
  occurredAtModal.occurred_at = ''
  occurredAtModal.error = ''
  occurredAtModal.saving = false
  occurredAtModal.open = true
}

function closeOccurredAtModal() {
  if (occurredAtModal.saving) return
  occurredAtModal.open = false
  occurredAtModal.target = null
}

async function submitOccurredAt() {
  const target = occurredAtModal.target
  if (!target || occurredAtModal.saving) return
  if (!canEditCollectedOccurredAt.value || Boolean(target.occurred_at)) {
    store.toast('当前账号无权补录故障发生时间', 'error')
    return
  }

  const raw = occurredAtModal.occurred_at.trim()
  if (!raw) {
    occurredAtModal.error = '请选择故障发生时间'
    return
  }
  const occurredAtIso = toIsoWithLocalOffset(raw)
  if (!occurredAtIso) {
    occurredAtModal.error = '请填写有效的故障发生时间'
    return
  }
  occurredAtModal.error = ''
  occurredAtModal.saving = true
  const projectId = props.project.id
  try {
    await api.updateProjectEvent(projectId, target.id, {
      version: target.version,
      occurred_at: occurredAtIso
    })
    occurredAtModal.open = false
    occurredAtModal.target = null
    store.toast('故障发生时间已补录', 'success')
    store.emitLiveSync('event', { projectId })
    emit('saved')
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      store.toast(err.message || '事件已被修改，已刷新最新数据', 'error', 3600)
      occurredAtModal.open = false
      occurredAtModal.target = null
      emit('saved')
    } else {
      store.notifyError(err, '补录故障发生时间失败')
    }
  } finally {
    occurredAtModal.saving = false
  }
}

function openExport() {
  const s = (props.filterStart || '').trim()
  const e = (props.filterEnd || '').trim()
  if (s && e && s <= e && !exceedsFullYearInclusive(s, e)) {
    exportModal.start_date = s
    exportModal.end_date = e
  } else {
    const def = getRecentDaysRange(30)
    exportModal.start_date = def.start
    exportModal.end_date = def.end
  }
  exportModal.error = ''
  exportModal.open = true
}

function applyExportPreset(preset: '7d' | '30d' | '90d' | 'month') {
  const r =
    preset === '7d'
      ? getRecentDaysRange(7)
      : preset === '30d'
        ? getRecentDaysRange(30)
        : preset === '90d'
          ? getRecentDaysRange(90)
          : getThisMonthRange()
  exportModal.start_date = r.start
  exportModal.end_date = r.end
  exportModal.error = ''
}

function confirmExportEvents() {
  const start = exportModal.start_date.trim()
  const end = exportModal.end_date.trim()
  if (!start || !end) {
    exportModal.error = '请选择完整的起止日期'
    return
  }
  if (start > end) {
    exportModal.error = '开始日期不能晚于结束日期'
    return
  }
  if (exceedsFullYearInclusive(start, end)) {
    exportModal.error = '单次导出跨度不可超过完整一年'
    return
  }

  exportModal.error = ''
  const url = api.projectEventsExportUrl(props.project.id, {
    start_date: start,
    end_date: end
  })
  const link = document.createElement('a')
  link.href = url
  link.rel = 'noopener'
  link.download = ''
  document.body.appendChild(link)
  link.click()
  link.remove()
  exportModal.open = false
  store.toast('已发起事件导出 (.xlsx)', 'info')
}

function openDelete(ev: ProjectEvent) {
  if (isCollectedEvent(ev) || !canEditEvent(ev)) return
  deleteModal.target = ev
  deleteModal.submitting = false
  deleteModal.open = true
}

function closeDeleteModal() {
  if (deleteModal.submitting) return
  deleteModal.open = false
}

async function confirmDeleteEvent() {
  const target = deleteModal.target
  if (!target || deleteModal.submitting) return
  deleteModal.submitting = true
  const projectId = props.project.id
  const deletedId = target.id
  try {
    await api.deleteProjectEvent(projectId, deletedId, target.version)
    deleteModal.open = false
    deleteModal.target = null
    store.toast('事件已删除', 'success')
    store.emitLiveSync('event', { projectId })
    emit('deleted', deletedId)
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      store.toast(err.message || '事件已被修改或删除，已刷新最新数据', 'error', 3600)
      deleteModal.open = false
      deleteModal.target = null
      emit('saved')
    } else {
      store.notifyError(err, '删除事件失败')
    }
  } finally {
    deleteModal.submitting = false
  }
}

function closeAll() {
  formModal.open = false
  occurredAtModal.open = false
  exportModal.open = false
  deleteModal.open = false
}

defineExpose({
  openCreate,
  openEdit,
  openOccurredAt,
  openExport,
  openDelete,
  closeAll
})
</script>

<template>
  <!-- 新建 / 编辑手工事件弹窗 -->
  <AppModal
    :open="formModal.open"
    :title="formModalTitle"
    width="600px"
    :dismissible="!formModal.saving"
    @close="closeFormModal"
  >
    <form class="event-form" @submit.prevent="submitForm">
      <div v-if="formModal.conflictMsg" class="event-conflict-box mb-3" role="alert">
        <span>⚠ {{ formModal.conflictMsg }}</span>
        <button
          v-if="formModal.editing && !formModal.conflictDeleted"
          type="button"
          class="btn btn-sm"
          :disabled="formModal.refreshingConflict || formModal.saving"
          @click="refreshFormConflict"
        >
          {{ formModal.refreshingConflict ? '刷新中…' : '刷新最新版本号' }}
        </button>
      </div>
      <div class="form-item">
        <div class="form-label-row">
          <label class="form-label" for="merged-event-title-input">
            事件名称<span class="req">*</span>
          </label>
          <span class="t-xs t-3 t-num">{{ formModal.title.length }} / {{ TITLE_MAX_LEN }}</span>
        </div>
        <input
          id="merged-event-title-input"
          v-model="formModal.title"
          type="text"
          class="input"
          :class="{ 'input-error': Boolean(formModal.errors.title) }"
          :maxlength="TITLE_MAX_LEN"
          placeholder="请输入事件名称"
          @input="formModal.errors.title = ''"
        />
        <div class="form-error" :class="{ show: Boolean(formModal.errors.title) }">
          {{ formModal.errors.title }}
        </div>
      </div>

      <div class="form-item">
        <div class="form-label-row">
          <label class="form-label" for="merged-event-occurred-input">
            故障发生时间<span v-if="formOccurredAtRequired" class="req">*</span>
          </label>
          <button
            v-if="!formModal.occurred_at"
            type="button"
            class="link-btn t-xs"
            @click="
              formModal.occurred_at = toDatetimeLocalInput(new Date().toISOString());
              formModal.errors.occurred_at = ''
            "
          >
            设为当前时间
          </button>
        </div>
        <ConfirmedDateTime
          id="merged-event-occurred-input"
          v-model="formModal.occurred_at"
          type="datetime-local"
          class="input"
          :class="{ 'input-error': Boolean(formModal.errors.occurred_at) }"
          :required="formOccurredAtRequired"
          @update:model-value="formModal.errors.occurred_at = ''"
        />
        <div class="form-tip">
          {{
            formOccurredAtRequired
              ? '请填写实际故障发生时间'
              : '历史记录未登记时间，可本次补录或保持不变'
          }}
        </div>
        <div class="form-error" :class="{ show: Boolean(formModal.errors.occurred_at) }">
          {{ formModal.errors.occurred_at }}
        </div>
      </div>

      <div class="form-item">
        <div class="form-label-row">
          <label class="form-label" for="merged-event-desc-input">
            场景描述<span class="req">*</span>
          </label>
          <span class="t-xs t-3 t-num">{{ formModal.description.length }} / {{ DESC_MAX_LEN }}</span>
        </div>
        <textarea
          id="merged-event-desc-input"
          v-model="formModal.description"
          class="textarea"
          :class="{ 'input-error': Boolean(formModal.errors.description) }"
          rows="5"
          :maxlength="DESC_MAX_LEN"
          placeholder="请输入场景描述或处理进展"
          @input="formModal.errors.description = ''"
        />
        <div class="form-error" :class="{ show: Boolean(formModal.errors.description) }">
          {{ formModal.errors.description }}
        </div>
      </div>

      <div class="form-item">
        <label class="form-label" for="merged-event-recorder-input">记录人</label>
        <input
          id="merged-event-recorder-input"
          type="text"
          class="input input-readonly"
          :value="formRecorderDisplay"
          readonly
          disabled
          aria-readonly="true"
        />
      </div>

      <div class="form-item" style="margin-bottom: 0">
        <div class="form-label-row">
          <label class="form-label" for="merged-event-url-input">详情网址</label>
          <span class="t-xs t-3 t-num">{{ formModal.detail_url.length }} / {{ URL_MAX_LEN }}</span>
        </div>
        <div class="url-input-row">
          <input
            id="merged-event-url-input"
            v-model="formModal.detail_url"
            type="text"
            class="input"
            :class="{ 'input-error': Boolean(formModal.errors.detail_url) }"
            :maxlength="URL_MAX_LEN"
            placeholder="选填，仅支持 http:// 或 https://"
            @input="formModal.errors.detail_url = ''"
          />
          <button
            v-if="formModal.detail_url"
            type="button"
            class="btn btn-sm"
            @click="clearDetailUrl"
          >
            清空
          </button>
        </div>
        <div class="form-error" :class="{ show: Boolean(formModal.errors.detail_url) }">
          {{ formModal.errors.detail_url }}
        </div>
      </div>
    </form>

    <template #footer>
      <button type="button" class="btn" :disabled="formModal.saving" @click="closeFormModal">
        取消
      </button>
      <button
        type="button"
        class="btn btn-primary"
        :disabled="
          formModal.saving ||
          formModal.refreshingConflict ||
          formModal.conflictDeleted ||
          formModal.conflictNeedsRefresh
        "
        @click="submitForm"
      >
        {{
          formModal.saving
            ? '提交中…'
            : formModal.editing
              ? formModal.conflictNeedsRefresh
                ? '请先刷新版本号'
                : formModal.conflictMsg
                  ? '基于最新版重新保存'
                  : '保存修改'
              : '确认新增'
        }}
      </button>
    </template>
  </AppModal>

  <!-- 采集事件补录故障发生时间弹窗 -->
  <AppModal
    :open="occurredAtModal.open"
    title="补录故障发生时间"
    width="520px"
    :dismissible="!occurredAtModal.saving"
    @close="closeOccurredAtModal"
  >
    <div v-if="occurredAtModal.target" class="collected-readonly-card mb-3">
      <div class="flex items-center gap-2 mb-2" style="flex-wrap: wrap">
        <span class="tag tag-processing">自动采集</span>
        <span
          v-if="occurredAtModal.target.level"
          class="tag"
          :class="levelTagClass(occurredAtModal.target.level)"
        >
          {{ occurredAtModal.target.level }}
        </span>
        <span v-if="occurredAtModal.target.jira_key" class="tag tag-default t-num">
          {{ occurredAtModal.target.jira_key }}
        </span>
        <span
          v-if="normalizeEventSystemText(occurredAtModal.target.system)"
          class="tag tag-default"
        >
          {{ normalizeEventSystemText(occurredAtModal.target.system) }}
        </span>
      </div>
      <div class="t-body t-1" style="font-weight: 500; word-break: break-word">
        {{ occurredAtModal.target.title }}
      </div>
    </div>

    <div class="form-item" style="margin-bottom: 0">
      <div class="form-label-row">
        <label class="form-label" for="merged-collected-occurred-input">
          故障发生时间<span class="req">*</span>
        </label>
        <button
          v-if="!occurredAtModal.occurred_at"
          type="button"
          class="link-btn t-xs"
          @click="
            occurredAtModal.occurred_at = toDatetimeLocalInput(new Date().toISOString());
            occurredAtModal.error = ''
          "
        >
          设为当前时间
        </button>
      </div>
      <ConfirmedDateTime
        id="merged-collected-occurred-input"
        v-model="occurredAtModal.occurred_at"
        type="datetime-local"
        class="input"
        :class="{ 'input-error': Boolean(occurredAtModal.error) }"
        required
        @update:model-value="occurredAtModal.error = ''"
      />
      <div class="form-error" :class="{ show: Boolean(occurredAtModal.error) }">
        {{ occurredAtModal.error }}
      </div>
    </div>

    <template #footer>
      <button
        type="button"
        class="btn"
        :disabled="occurredAtModal.saving"
        @click="closeOccurredAtModal"
      >
        取消
      </button>
      <button
        type="button"
        class="btn btn-primary"
        :disabled="occurredAtModal.saving"
        @click="submitOccurredAt"
      >
        {{ occurredAtModal.saving ? '保存中…' : '确认补录' }}
      </button>
    </template>
  </AppModal>

  <!-- 导出事件 (.xlsx) 弹窗 -->
  <AppModal
    :open="exportModal.open"
    title="导出事件 (.xlsx)"
    width="480px"
    @close="exportModal.open = false"
  >
    <div class="form-item" style="margin-bottom: 0">
      <label class="form-label">故障发生时间区间<span class="req">*</span></label>
      <div class="flex items-center gap-2">
        <ConfirmedDateTime
          v-model="exportModal.start_date"
          type="date"
          class="input"
          aria-label="导出开始日期"
          @update:model-value="exportModal.error = ''"
        />
        <span class="t-3">~</span>
        <ConfirmedDateTime
          v-model="exportModal.end_date"
          type="date"
          class="input"
          aria-label="导出结束日期"
          @update:model-value="exportModal.error = ''"
        />
      </div>
      <div class="export-presets mt-2">
        <span class="t-xs t-3">快捷区间：</span>
        <button type="button" class="btn btn-sm" @click="applyExportPreset('7d')">近 7 天</button>
        <button type="button" class="btn btn-sm" @click="applyExportPreset('30d')">近 30 天</button>
        <button type="button" class="btn btn-sm" @click="applyExportPreset('90d')">近 90 天</button>
        <button type="button" class="btn btn-sm" @click="applyExportPreset('month')">本月</button>
      </div>
      <div class="form-tip">按故障发生时间筛选，单次跨度不可超过完整一年。</div>
      <div class="form-error" :class="{ show: Boolean(exportModal.error) }">
        {{ exportModal.error }}
      </div>
    </div>

    <template #footer>
      <button type="button" class="btn" @click="exportModal.open = false">取消</button>
      <button type="button" class="btn btn-primary" @click="confirmExportEvents">
        确认导出 (.xlsx)
      </button>
    </template>
  </AppModal>

  <!-- 删除手工事件二次确认弹窗 -->
  <AppModal
    :open="deleteModal.open"
    title="删除事件"
    width="440px"
    :dismissible="!deleteModal.submitting"
    @close="closeDeleteModal"
  >
    <p class="t-1">
      确认删除事件「<b>{{ deleteModal.target?.title }}</b>」吗？该事件的方案和待办也会一并删除，无法恢复。
    </p>
    <template #footer>
      <button type="button" class="btn" :disabled="deleteModal.submitting" @click="closeDeleteModal">
        取消
      </button>
      <button
        type="button"
        class="btn btn-danger"
        :disabled="deleteModal.submitting"
        @click="confirmDeleteEvent"
      >
        {{ deleteModal.submitting ? '删除中…' : '确认删除' }}
      </button>
    </template>
  </AppModal>
</template>

<style scoped>
.form-label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: 6px;
}
.event-conflict-box {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border-radius: var(--radius);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  font-size: var(--fs-xs);
}
.form-label-row .form-label {
  margin-bottom: 0;
}
.url-input-row {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}
.url-input-row .input {
  flex: 1;
  min-width: 0;
}
.collected-readonly-card {
  padding: var(--sp-3);
  border-radius: var(--radius);
  background: var(--bg-page);
  border: 1px solid var(--border-2);
}
.export-presets {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
}
.link-btn {
  border: none;
  background: transparent;
  color: var(--primary);
  cursor: pointer;
  padding: 2px 4px;
}
.link-btn:hover {
  text-decoration: underline;
}
</style>
