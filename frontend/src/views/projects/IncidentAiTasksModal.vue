<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import AppModal from '@/components/AppModal.vue'
import ConfirmedDateTime from '@/components/ConfirmedDateTime.vue'
import JiraSystemPicker from '@/components/JiraSystemPicker.vue'
import { api, ApiError } from '@/api/client'
import type {
  EventRemediationDetail,
  EventRemediationPlanType,
  IncidentAiTaskDraft,
  IncidentBatchTaskItem,
  IncidentPlanItem,
  JiraCreateOptions,
  TodoPriority
} from '@/api/types'
import { useJiraGatewayOptions } from '@/composables/useJiraGatewayOptions'
import { useAppStore } from '@/stores/app'
import { todayStr } from '@/utils/format'
import {
  EVENT_DEFAULT_CATEGORY,
  EVENT_DEFAULT_PROJECT_KEY,
  normalizeEventSystemText,
  validateJiraGatewayRow,
  type JiraGatewayField,
  type JiraGatewayFieldErrors
} from '@/utils/jiraActions'

interface EditableTaskRow extends IncidentAiTaskDraft {
  _key: number
  selected: boolean
  jira_project_key: string
  jira_category: string
  jira_assignee: string
  jira_estimate_hours: string
  user_edited_project_key: boolean
  user_edited_category: boolean
}

const props = defineProps<{
  open: boolean
  projectId: number
  eventId: number
  shortPlan: string
  longPlan: string
  shortPlanItems?: IncidentPlanItem[]
  longPlanItems?: IncidentPlanItem[]
  defaultAssignee: string
  eventSystem?: string
  detailVersion?: number
  jiraGateway?: boolean
  jiraCreateConfigured?: boolean
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'created', detail: EventRemediationDetail): void
  (e: 'refresh'): void
}>()

const store = useAppStore()
const jiraOpts = useJiraGatewayOptions()
const loading = ref(false)
const submitting = ref(false)
// A live refresh must not authorize an old selection against the next report version.
const batchSource = ref<{ projectId: number; eventId: number; version?: number; gateway: boolean }>()
const batchConflict = ref(false)
const batchStale = computed(() => {
  const source = batchSource.value
  return batchConflict.value || !source || source.version !== props.detailVersion ||
    source.projectId !== props.projectId || source.eventId !== props.eventId || source.gateway !== isGateway.value
})
const errorMsg = ref('')
const noticeMsg = ref('')
const modelLabel = ref('')
const rows = ref<EditableTaskRow[]>([])
const rowErrors = ref<Record<number, JiraGatewayFieldErrors>>({})
const batchProjectKey = ref(EVENT_DEFAULT_PROJECT_KEY)
const batchProjectKeyEdited = ref(false)
const batchCategory = ref(EVENT_DEFAULT_CATEGORY)
let keySeq = 1
let session = 0
let extractSeq = 0

const isGateway = computed(() => Boolean(props.jiraGateway))
const eventSystemText = computed(() => normalizeEventSystemText(props.eventSystem))
const eventSystemResolution = computed(() => jiraOpts.resolveEventSystem(props.eventSystem))
const projectMembers = computed(() => jiraOpts.membersForProject(props.projectId))

const hasValidDetailVersion = computed(() => Number.isSafeInteger(batchSource.value?.version))

const jiraCreateAllowed = computed(() => {
  if (isGateway.value) {
    return jiraOpts.isCreateConfigured(props.jiraCreateConfigured)
  }
  return props.jiraCreateConfigured !== false
})

const jiraUnconfiguredBanner = computed(() => {
  if (jiraCreateAllowed.value) return ''
  return isGateway.value
    ? 'Jira 建单尚未配置，当前不可发起 Jira 建单，仅可创建本地整改待办。'
    : 'Jira 建单尚未配置，当前不可建单（仅创建整改待办）'
})

const peopleOptions = computed(() =>
  store.selectableActivePeople.value.map((p) => ({ id: p.id, name: p.name }))
)

const selectedRows = computed(() => rows.value.filter((r) => r.selected && r.title.trim()))
const allSelected = computed(
  () => rows.value.length > 0 && rows.value.every((r) => r.selected)
)

const jiraEnabledRows = computed(() => rows.value.filter((r) => r.create_jira))
const batchApplicableProjectRows = computed(() => {
  const sysVal = batchProjectKey.value.trim()
  if (!sysVal) return []
  return jiraEnabledRows.value.filter(
    (r) => !r.jira_project_key.trim() || (!r.user_edited_project_key && r.jira_project_key.trim() !== sysVal)
  )
})
const batchApplicableCategoryRows = computed(() => {
  const catVal = batchCategory.value
  if (!catVal || !jiraOpts.categories.value.includes(catVal)) return []
  return jiraEnabledRows.value.filter(
    (r) => !r.jira_category || (!r.user_edited_category && r.jira_category !== catVal)
  )
})

const canApplyBatchDefaults = computed(() => {
  if (!isGateway.value || !jiraCreateAllowed.value || loading.value || submitting.value) return false
  if (jiraOpts.loadingOptions.value || Boolean(jiraOpts.optionsError.value)) return false
  return batchApplicableProjectRows.value.length > 0 || batchApplicableCategoryRows.value.length > 0
})

function clearRowError(rowKey: number, field?: JiraGatewayField) {
  const cur = rowErrors.value[rowKey]
  if (!cur) return
  if (!field) {
    const next = { ...rowErrors.value }
    delete next[rowKey]
    rowErrors.value = next
    return
  }
  if (!cur[field]) return
  const nextRow = { ...cur }
  delete nextRow[field]
  const next = { ...rowErrors.value }
  if (Object.keys(nextRow).length === 0) {
    delete next[rowKey]
  } else {
    next[rowKey] = nextRow
  }
  rowErrors.value = next
}

function rowNeedsJiraAssigneePicker(row: EditableTaskRow): boolean {
  if (!isGateway.value || !row.create_jira || !jiraOpts.optionsLoaded.value) return false
  const orig = row.assignee.trim()
  return !orig || !projectMembers.value.includes(orig)
}

function effectiveJiraAssignee(row: EditableTaskRow): string {
  const orig = row.assignee.trim()
  if (orig && projectMembers.value.includes(orig)) return orig
  return row.jira_assignee.trim()
}

function onRowAssigneeChange(row: EditableTaskRow) {
  if (row.assignee.trim() && projectMembers.value.includes(row.assignee.trim())) {
    clearRowError(row._key, 'assignee')
  }
}

function onRowProjectKeyChange(row: EditableTaskRow, val: string) {
  row.jira_project_key = val
  row.user_edited_project_key = true
  clearRowError(row._key, 'project_key')
}

function onRowCategoryChange(row: EditableTaskRow) {
  row.user_edited_category = true
  clearRowError(row._key, 'category')
}

function onBatchProjectKeyChange(val: string) {
  batchProjectKey.value = val
  batchProjectKeyEdited.value = true
}

function defaultEventProjectKey(): string {
  return (jiraOpts.defaultProjectKey.value || EVENT_DEFAULT_PROJECT_KEY).trim().toUpperCase()
}

function defaultEventCategory(): string {
  if (!jiraOpts.optionsLoaded.value) return EVENT_DEFAULT_CATEGORY
  return jiraOpts.categories.value.includes(EVENT_DEFAULT_CATEGORY) ? EVENT_DEFAULT_CATEGORY : ''
}

function applyMatchedEventSystemToRows() {
  if (!isGateway.value) return
  const defKey = defaultEventProjectKey()
  const defCat = defaultEventCategory()
  if (!batchProjectKeyEdited.value) batchProjectKey.value = defKey
  if (!batchCategory.value && defCat) batchCategory.value = defCat
  for (const row of rows.value) {
    if (!row.user_edited_project_key) {
      row.jira_project_key = defKey
      if (defKey) clearRowError(row._key, 'project_key')
    }
    if (!row.jira_category && defCat) {
      row.jira_category = defCat
      clearRowError(row._key, 'category')
    }
  }
}

watch(eventSystemText, applyMatchedEventSystemToRows)

function applyBatchDefaults() {
  if (!canApplyBatchDefaults.value) return
  const sysVal = batchProjectKey.value.trim()
  const catVal = batchCategory.value
  for (const row of jiraEnabledRows.value) {
    if (sysVal && (!row.jira_project_key.trim() || !row.user_edited_project_key)) {
      row.jira_project_key = sysVal
      row.user_edited_project_key = true
      clearRowError(row._key, 'project_key')
    }
    if (catVal && jiraOpts.categories.value.includes(catVal) && (!row.jira_category || !row.user_edited_category)) {
      row.jira_category = catVal
      clearRowError(row._key, 'category')
    }
  }
}

function toggleAll(checked: boolean) {
  rows.value.forEach((r) => {
    r.selected = checked
  })
}

function initialProjectKeyForNewRow(): string {
  if (!isGateway.value) return ''
  return batchProjectKeyEdited.value ? batchProjectKey.value.trim() : defaultEventProjectKey()
}

function addBlankRow(plan: EventRemediationPlanType = 'short') {
  const fallbackPerson =
    peopleOptions.value.find((p) => p.id === props.defaultAssignee)?.id ||
    peopleOptions.value[0]?.id ||
    ''
  rows.value.push({
    _key: keySeq++,
    selected: true,
    plan,
    title: '',
    assignee: fallbackPerson,
    priority: plan === 'short' ? 'high' : 'medium',
    start_date: todayStr(),
    due_date: null,
    create_jira: jiraCreateAllowed.value,
    rationale: '手工补充',
    jira_project_key: initialProjectKeyForNewRow(),
    jira_category: isGateway.value ? batchCategory.value : '',
    jira_assignee: '',
    jira_estimate_hours: '',
    user_edited_project_key: batchProjectKeyEdited.value,
    user_edited_category: false
  })
}

function removeRow(key: number) {
  rows.value = rows.value.filter((r) => r._key !== key)
  clearRowError(key)
}

async function loadGatewayOptions(opened = session) {
  const isCurrent = () => opened === session
  const [, optOk] = await jiraOpts.loadAll(isCurrent)
  if (!isCurrent()) return
  if (!jiraCreateAllowed.value) {
    rows.value.forEach((r) => {
      r.create_jira = false
    })
  }
  if (optOk) {
    if (batchCategory.value && !jiraOpts.categories.value.includes(batchCategory.value)) {
      batchCategory.value = ''
    }
    if (!batchCategory.value && jiraOpts.categories.value.includes(EVENT_DEFAULT_CATEGORY)) {
      batchCategory.value = EVENT_DEFAULT_CATEGORY
    }
  }
  applyMatchedEventSystemToRows()
}

async function retryLoadSystems() {
  const opened = session
  await jiraOpts.loadSystems(() => opened === session)
  if (opened === session) {
    applyMatchedEventSystemToRows()
  }
}

async function retryLoadOptions() {
  const opened = session
  await jiraOpts.loadOptions(() => opened === session)
  if (opened !== session) return
  if (!jiraCreateAllowed.value) {
    rows.value.forEach((r) => {
      r.create_jira = false
    })
  }
}

async function extractTasks(opened = session) {
  const currentExtract = ++extractSeq
  const isCurrent = () => opened === session && currentExtract === extractSeq
  loading.value = true
  errorMsg.value = ''
  noticeMsg.value = ''
  rowErrors.value = {}
  try {
    const res = await api.aiExtractIncidentTasks(props.projectId, props.eventId, {
      short_plan: props.shortPlan,
      long_plan: props.longPlan,
      ...(props.shortPlanItems ? { short_plan_items: props.shortPlanItems } : {}),
      ...(props.longPlanItems ? { long_plan_items: props.longPlanItems } : {})
    })
    if (!isCurrent()) return
    const validIds = new Set(peopleOptions.value.map((p) => p.id))
    const fallbackPerson =
      (props.defaultAssignee && validIds.has(props.defaultAssignee) ? props.defaultAssignee : '') ||
      peopleOptions.value[0]?.id ||
      ''
    const initSys = initialProjectKeyForNewRow()
    rows.value = (res.tasks || []).map((t) => ({
      ...t,
      start_date: t.start_date || todayStr(),
      assignee: t.assignee && validIds.has(t.assignee) ? t.assignee : fallbackPerson,
      create_jira: jiraCreateAllowed.value ? Boolean(t.create_jira) : false,
      _key: keySeq++,
      selected: true,
      jira_project_key: initSys,
      jira_category: isGateway.value ? batchCategory.value : '',
      jira_assignee: '',
      jira_estimate_hours: '',
      user_edited_project_key: batchProjectKeyEdited.value,
      user_edited_category: false
    }))
    modelLabel.value = res.model_label || ''
    noticeMsg.value = res.notice || ''
    if (isGateway.value) {
      applyMatchedEventSystemToRows()
    }
  } catch (err) {
    if (!isCurrent()) return
    errorMsg.value = err instanceof ApiError && err.message ? err.message : 'AI 拆解整改待办失败，请重试'
    rows.value = []
  } finally {
    if (isCurrent()) loading.value = false
  }
}

watch(jiraCreateAllowed, (allowed) => {
  if (!allowed) {
    rows.value.forEach((r) => {
      r.create_jira = false
    })
    rowErrors.value = {}
  }
})

async function submitBatch() {
  if (submitting.value || batchStale.value) return
  const targets = selectedRows.value
  if (targets.length === 0) {
    errorMsg.value = '请至少勾选并填写 1 条待办'
    return
  }
  for (const r of targets) {
    if (!r.assignee.trim()) {
      errorMsg.value = `请为「${r.title.slice(0, 24)}」选择跟进人`
      return
    }
    if (r.start_date && r.due_date && r.start_date > r.due_date) {
      errorMsg.value = `「${r.title.slice(0, 24)}」的结束时间不能早于开始时间`
      return
    }
  }

  const wantsJiraRows = targets.filter((r) => r.create_jira)
  if (wantsJiraRows.length > 0 && !jiraCreateAllowed.value) {
    errorMsg.value = 'Jira 建单尚未配置，当前不可发起 Jira 建单，请取消勾选「同时转 Jira」后仅创建整改待办'
    return
  }

  const nextRowErrors: Record<number, JiraGatewayFieldErrors> = {}
  const gatewayOptionsByRow = new Map<number, JiraCreateOptions>()

  if (isGateway.value && wantsJiraRows.length > 0) {
    if (!hasValidDetailVersion.value) {
      errorMsg.value = '当前事件版本号缺失，无法提交网关建单，请刷新核对最新事件详情后重试'
      return
    }
    if (jiraOpts.loadingOptions.value || jiraOpts.catalogState.value === 'loading') {
      errorMsg.value = '正在读取 Jira 建单选项，请稍候再试'
      return
    }
    if (jiraOpts.optionsError.value || !jiraOpts.optionsLoaded.value) {
      errorMsg.value = jiraOpts.optionsError.value
        ? `${jiraOpts.optionsError.value}，请重试加载或取消勾选「同时转 Jira」`
        : 'Jira 建单选项尚未加载完成，请稍候重试'
      return
    }

    let firstToast = ''
    for (const r of wantsJiraRows) {
      const check = validateJiraGatewayRow({
        title: r.title.trim(),
        isEvent: true,
        defaultProjectKey: jiraOpts.defaultProjectKey.value,
        categories: jiraOpts.categories.value,
        allowedMembers: projectMembers.value,
        existingStartDate: '',
        existingEndDate: '',
        draft: {
          project_key: r.jira_project_key,
          category: r.jira_category,
          assignee: effectiveJiraAssignee(r),
          estimate_hours: r.jira_estimate_hours,
          start_date: r.start_date,
          end_date: r.due_date
        },
        includeDatesInOptions: true
      })
      if (!check.ok || !check.option) {
        nextRowErrors[r._key] = check.errors
        if (!firstToast) firstToast = check.firstToast
      } else {
        gatewayOptionsByRow.set(r._key, check.option)
      }
    }

    rowErrors.value = nextRowErrors
    if (Object.keys(nextRowErrors).length > 0) {
      errorMsg.value = firstToast || '请先完善勾选「同时转 Jira」任务的网关建单必填项'
      return
    }
  } else {
    rowErrors.value = {}
  }

  const opened = session
  submitting.value = true
  errorMsg.value = ''
  try {
    const payload: IncidentBatchTaskItem[] = targets.map((r) => {
      const createJira = jiraCreateAllowed.value ? Boolean(r.create_jira) : false
      const item: IncidentBatchTaskItem = {
        plan: r.plan,
        ...(r.plan_index !== undefined ? { plan_index: r.plan_index } : {}),
        title: r.title.trim(),
        assignee: r.assignee.trim(),
        priority: r.priority as TodoPriority,
        start_date: r.start_date || null,
        due_date: r.due_date || null,
        create_jira: createJira
      }
      if (isGateway.value && createJira) {
        const opt = gatewayOptionsByRow.get(r._key)
        if (opt) item.jira_options = opt
      }
      return item
    })
    const versionArg = hasValidDetailVersion.value ? batchSource.value?.version : undefined
    const res = await api.batchCreateIncidentTasks(props.projectId, props.eventId, payload, versionArg)
    if (opened !== session) return

    const requestedJiraCount = payload.filter((p) => p.create_jira).length
    const skipped = Array.isArray(res.jira_skipped) ? res.jira_skipped : []
    const queued = Number(res.jira_queued || 0)
    const parts = [`已批量创建 ${res.created} 条整改待办`]
    let toastType: 'success' | 'info' = 'success'

    if (queued > 0) {
      parts.push(`已提交 ${queued} 条 Jira 建单`)
      if (skipped.length > 0) {
        const reason = skipped[0]?.reason?.trim()
        parts.push(
          reason
            ? `另有 ${skipped.length} 条未自动建单（${reason}）`
            : `另有 ${skipped.length} 条需在待办行点击「转 Jira」补填选项`
        )
        toastType = 'info'
      }
    } else if (res.jira_create_configured === false) {
      parts.push('Jira 建单尚未配置，未发起 Jira 建单')
      toastType = 'info'
    } else if (skipped.length > 0) {
      const reason = skipped[0]?.reason?.trim()
      parts.push(
        reason
          ? `未发起 Jira 建单（${skipped.length} 条跳过：${reason}）`
          : `${skipped.length} 条未自动建单，请在待办行点击「转 Jira」补填选项`
      )
      toastType = 'info'
    } else if (requestedJiraCount > 0) {
      parts.push('未发起 Jira 建单，请在待办行核对')
      toastType = 'info'
    }

    store.toast(parts.join('，'), toastType, 4800)
    emit('created', res.detail)
    emit('close')
  } catch (err) {
    if (opened !== session) return
    if (err instanceof ApiError && err.status === 409) {
      const prefix = err.message ? `${err.message}；` : ''
      errorMsg.value = `${prefix}事件版本已更新或本批待办已提交，请刷新核对最新整改任务，避免重复建单`
      batchConflict.value = true
      emit('refresh')
    } else {
      errorMsg.value = err instanceof ApiError && err.message ? err.message : '批量创建待办失败'
    }
  } finally {
    if (opened === session) submitting.value = false
  }
}

watch(
  () => props.open,
  (isOpen) => {
    session++
    extractSeq++
    if (isOpen) {
      const opened = session
      batchSource.value = {
        projectId: props.projectId,
        eventId: props.eventId,
        version: props.detailVersion,
        gateway: isGateway.value
      }
      batchConflict.value = false
      rowErrors.value = {}
      errorMsg.value = ''
      noticeMsg.value = ''
      batchProjectKey.value = isGateway.value ? EVENT_DEFAULT_PROJECT_KEY : ''
      batchProjectKeyEdited.value = false
      batchCategory.value = isGateway.value ? EVENT_DEFAULT_CATEGORY : ''
      if (isGateway.value) {
        jiraOpts.reset()
        void Promise.all([loadGatewayOptions(opened), extractTasks(opened)])
      } else {
        void extractTasks(opened)
      }
    }
  },
  { immediate: true }
)

onBeforeUnmount(() => {
  session++
  extractSeq++
})
</script>

<template>
  <AppModal
    :open="open"
    title="改进计划一键生成待办与 Jira"
    :width="isGateway ? '980px' : '920px'"
    :dismissible="!submitting"
    @close="emit('close')"
  >
    <div class="ai-tasks-wrap">
      <div class="ai-tasks-bar">
        <div class="ai-tasks-bar-left">
          <span v-if="modelLabel" class="tag tag-processing">{{ modelLabel }}</span>
          <span v-if="rows.length" class="t-xs t-2">
            共映射 <b>{{ rows.length }}</b> 条，已勾选 <b>{{ selectedRows.length }}</b> 条
          </span>
        </div>
        <div class="ai-tasks-bar-right">
          <button type="button" class="btn btn-sm" :disabled="loading || submitting" @click="addBlankRow('short')">
            + 短期事项
          </button>
          <button type="button" class="btn btn-sm" :disabled="loading || submitting" @click="addBlankRow('long')">
            + 长期事项
          </button>
          <button type="button" class="btn btn-sm" :disabled="batchStale || loading || submitting" @click="extractTasks()">
            {{ loading ? '拆解中…' : '重新同步/拆解' }}
          </button>
        </div>
      </div>

      <div v-if="jiraUnconfiguredBanner" class="ai-tasks-warn" role="status">
        {{ jiraUnconfiguredBanner }}
      </div>

      <div v-if="isGateway && jiraCreateAllowed" class="ai-gw-batch-bar" role="region" aria-label="网关建单默认与批量设置">
        <div class="ai-gw-batch-meta t-xs t-2">
          <span>默认系统：<b class="t-num t-1">{{ jiraOpts.defaultProjectKey.value || 'YWFW' }}</b> · 默认分类：<b class="t-1">脚本开发</b><template v-if="eventSystemText"> · 事件系统：<b class="t-1">{{ eventSystemText }}</b></template></span>
          <span v-if="jiraOpts.loadingOptions.value" class="t-3">· 正在读取网关建单选项…</span>
          <span v-else-if="jiraOpts.optionsError.value" class="t-error">
            · {{ jiraOpts.optionsError.value }}
            <button type="button" class="link-btn" @click="retryLoadOptions">重试</button>
          </span>
        </div>
        <div class="ai-gw-batch-controls">
          <label class="ai-field-inline">
            <span class="t-xs t-3">系统ID</span>
            <JiraSystemPicker
              :model-value="batchProjectKey"
              :systems="jiraOpts.systems.value"
              :searchable="jiraOpts.catalogState.value === 'ready'"
              class="input input-sm t-num ai-gw-sys-input"
              maxlength="98"
              :disabled="jiraOpts.catalogState.value === 'loading' || jiraOpts.loadingOptions.value || submitting"
              @update:model-value="onBatchProjectKeyChange"
            />
          </label>
          <label class="ai-field-inline">
            <span class="t-xs t-3">运维支持分类</span>
            <select
              v-model="batchCategory"
              class="select select-compact ai-gw-cat-sel"
              aria-label="批量运维支持分类"
              :disabled="jiraOpts.loadingOptions.value || Boolean(jiraOpts.optionsError.value) || submitting"
            >
              <option value="">请选择分类</option>
              <option v-for="cat in jiraOpts.categories.value" :key="cat" :value="cat">{{ cat }}</option>
            </select>
          </label>
          <button
            type="button"
            class="btn btn-sm"
            :disabled="!canApplyBatchDefaults"
            @click="applyBatchDefaults"
          >
            应用到未选行
          </button>
        </div>
        <div v-if="jiraOpts.catalogNoticeText.value" class="t-xs t-3">
          {{ jiraOpts.catalogNoticeText.value }}
          <button
            v-if="jiraOpts.catalogState.value === 'error'"
            type="button"
            class="link-btn"
            @click="retryLoadSystems"
          >
            重试
          </button>
        </div>
      </div>

      <div v-if="noticeMsg" class="ai-tasks-notice">{{ noticeMsg }}</div>
      <div v-if="batchStale" class="ai-tasks-error" role="alert">
        事件已更新或本批已提交。请关闭弹窗，核对最新整改待办后再操作。
      </div>
      <div v-else-if="errorMsg" class="ai-tasks-error" role="alert">{{ errorMsg }}</div>

      <div v-if="loading" class="ai-tasks-skeleton">
        <div class="skeleton" style="width: 72%; height: 22px; margin-bottom: 10px" />
        <div class="skeleton" style="width: 92%; height: 22px; margin-bottom: 10px" />
        <div class="skeleton" style="width: 84%; height: 22px" />
      </div>

      <div v-else-if="rows.length === 0" class="empty" style="padding: 28px">
        <p class="t-2">未能从「四、改进计划」中提取到待办，可点击上方按钮手工新增或先在报告中完善方案条目。</p>
      </div>

      <div v-else class="ai-tasks-list">
        <div class="ai-tasks-head">
          <label class="ai-check-all">
            <input
              type="checkbox"
              :checked="allSelected"
              @change="toggleAll(($event.target as HTMLInputElement).checked)"
            />
            <span>全选</span>
          </label>
          <span>方案类型与整改事项（事）</span>
          <span>跟进人 · 开始时间 · 结束时间 · 优先级 · 转 Jira</span>
        </div>

        <div
          v-for="row in rows"
          :key="row._key"
          class="ai-task-card"
          :class="{ unchecked: !row.selected, invalid: Boolean(rowErrors[row._key]) }"
        >
          <div class="ai-task-row-top">
            <input v-model="row.selected" type="checkbox" class="ai-row-check" />
            <select v-model="row.plan" :disabled="row.plan_index !== undefined"
              :title="row.plan_index !== undefined ? '关联报告中的原方案类型' : undefined" class="select select-compact ai-plan-sel" aria-label="方案类型">
              <option value="short">短期解决方案</option>
              <option value="long">长期解决方案</option>
            </select>
            <input
              v-model="row.title"
              type="text"
              maxlength="200"
              class="input input-sm ai-title-input"
              placeholder="输入整改事项"
            />
            <button
              type="button"
              class="btn btn-sm btn-ghost ai-del-btn"
              title="移除该项"
              @click="removeRow(row._key)"
            >
              ×
            </button>
          </div>
          <div class="ai-task-row-meta">
            <label class="ai-field-inline">
              <span class="t-xs t-3">跟进人</span>
              <select
                v-model="row.assignee"
                class="select select-compact"
                aria-label="跟进人"
                @change="onRowAssigneeChange(row)"
              >
                <option value="" disabled>选择跟进人</option>
                <option v-for="p in peopleOptions" :key="p.id" :value="p.id">{{ p.name }}</option>
              </select>
            </label>
            <label class="ai-field-inline">
              <span class="t-xs t-3">开始</span>
              <ConfirmedDateTime
                :model-value="row.start_date || ''"
                type="date"
                class="input input-sm t-num ai-date-input"
                :class="{ 'input-error': Boolean(rowErrors[row._key]?.start_date) }"
                @update:model-value="row.start_date = $event || null; clearRowError(row._key, 'start_date'); clearRowError(row._key, 'end_date')"
              />
            </label>
            <label class="ai-field-inline">
              <span class="t-xs t-3">结束</span>
              <ConfirmedDateTime
                :model-value="row.due_date || ''"
                type="date"
                class="input input-sm t-num ai-date-input"
                :class="{ 'input-error': Boolean(rowErrors[row._key]?.end_date) }"
                @update:model-value="row.due_date = $event || null; clearRowError(row._key, 'end_date'); clearRowError(row._key, 'start_date')"
              />
            </label>
            <select v-model="row.priority" class="select select-compact ai-prio-sel" aria-label="优先级">
              <option value="urgent">紧急</option>
              <option value="high">高</option>
              <option value="medium">中</option>
              <option value="low">低</option>
            </select>
            <label
              class="ai-jira-toggle"
              :class="{ disabled: !jiraCreateAllowed }"
              :title="jiraCreateAllowed ? '创建待办后自动发起 Jira 建单' : jiraUnconfiguredBanner"
            >
              <input
                v-model="row.create_jira"
                type="checkbox"
                :disabled="!jiraCreateAllowed || submitting"
                @change="!row.create_jira && clearRowError(row._key)"
              />
              <span>同时转 Jira</span>
            </label>
          </div>

          <div
            v-if="isGateway && jiraCreateAllowed && row.create_jira"
            class="ai-task-gw-row"
          >
            <div class="ai-gw-field">
              <label class="ai-field-inline">
                <span class="t-xs t-3">系统ID <em class="ai-req">*</em></span>
                <JiraSystemPicker
                  :model-value="row.jira_project_key"
                  :systems="jiraOpts.systems.value"
                  :searchable="jiraOpts.catalogState.value === 'ready'"
                  class="input input-sm t-num ai-gw-sys-input"
                  :class="{ 'input-error': Boolean(rowErrors[row._key]?.project_key) }"
                  :aria-label="`${row.title || '待办'}的系统ID`"
                  maxlength="98"
                  :disabled="jiraOpts.catalogState.value === 'loading' || jiraOpts.loadingOptions.value || submitting"
                  @update:model-value="onRowProjectKeyChange(row, $event)"
                />
              </label>
              <div v-if="rowErrors[row._key]?.project_key" class="ai-gw-err" role="alert">
                {{ rowErrors[row._key]?.project_key }}
              </div>
              <div
                v-else-if="!row.jira_project_key.trim() && eventSystemResolution.hint"
                class="ai-gw-hint"
              >
                {{ eventSystemResolution.hint }}
              </div>
            </div>

            <div class="ai-gw-field">
              <label class="ai-field-inline">
                <span class="t-xs t-3">分类 <em class="ai-req">*</em></span>
                <select
                  v-model="row.jira_category"
                  class="select select-compact ai-gw-cat-sel"
                  :class="{ 'input-error': Boolean(rowErrors[row._key]?.category) }"
                  :aria-label="`${row.title || '待办'}的运维支持分类`"
                  :disabled="jiraOpts.loadingOptions.value || submitting"
                  @change="onRowCategoryChange(row)"
                >
                  <option value="">请选择分类</option>
                  <option v-for="cat in jiraOpts.categories.value" :key="cat" :value="cat">{{ cat }}</option>
                </select>
              </label>
              <div v-if="rowErrors[row._key]?.category" class="ai-gw-err" role="alert">
                {{ rowErrors[row._key]?.category }}
              </div>
            </div>

            <div v-if="rowNeedsJiraAssigneePicker(row)" class="ai-gw-field">
              <label class="ai-field-inline">
                <span class="t-xs t-3">Jira 经办人 <em class="ai-req">*</em></span>
                <select
                  v-model="row.jira_assignee"
                  class="select select-compact ai-gw-assignee-sel"
                  :class="{ 'input-error': Boolean(rowErrors[row._key]?.assignee) }"
                  :aria-label="`${row.title || '待办'}的 Jira 经办人`"
                  :disabled="jiraOpts.loadingOptions.value || submitting"
                  @change="clearRowError(row._key, 'assignee')"
                >
                  <option value="">
                    {{ projectMembers.length ? '请补选项目在用成员' : '该项目暂无在用成员' }}
                  </option>
                  <option v-for="id in projectMembers" :key="id" :value="id">
                    {{ store.personName(id) }}（{{ id }}）
                  </option>
                </select>
              </label>
              <div v-if="rowErrors[row._key]?.assignee" class="ai-gw-err" role="alert">
                {{ rowErrors[row._key]?.assignee }}
              </div>
              <div v-else class="ai-gw-hint">
                跟进人 {{ store.personName(row.assignee) }} 不在项目在用成员中，请补选 Jira 经办人
              </div>
            </div>

            <div class="ai-gw-field">
              <label class="ai-field-inline">
                <span class="t-xs t-3">预估工时</span>
                <input
                  v-model="row.jira_estimate_hours"
                  type="text"
                  inputmode="decimal"
                  maxlength="16"
                  placeholder="默认 2"
                  class="input input-sm t-num ai-gw-hours-input"
                  :class="{ 'input-error': Boolean(rowErrors[row._key]?.estimate_hours) }"
                  :aria-label="`${row.title || '待办'}的预估工时`"
                  :disabled="submitting"
                  @input="clearRowError(row._key, 'estimate_hours')"
                />
              </label>
              <div v-if="rowErrors[row._key]?.estimate_hours" class="ai-gw-err" role="alert">
                {{ rowErrors[row._key]?.estimate_hours }}
              </div>
            </div>

            <div
              v-if="rowErrors[row._key]?.start_date || rowErrors[row._key]?.end_date"
              class="ai-gw-err ai-gw-date-err"
              role="alert"
            >
              {{ rowErrors[row._key]?.start_date || rowErrors[row._key]?.end_date }}
            </div>
          </div>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="flex items-center justify-between w-full gap-2">
        <span class="t-xs t-3">创建的待办将携带跟进人、开始时间与结束时间，并归入本事件整改待办跟进。</span>
        <div class="flex gap-2">
          <button type="button" class="btn" :disabled="submitting" @click="emit('close')">取消</button>
          <button
            type="button"
            class="btn btn-primary"
            :disabled="batchStale || loading || submitting || selectedRows.length === 0"
            @click="submitBatch"
          >
            {{ submitting ? '正在创建…' : `一键创建所选待办 (${selectedRows.length})` }}
          </button>
        </div>
      </div>
    </template>
  </AppModal>
</template>

<style scoped>
.ai-tasks-wrap {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.ai-tasks-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.ai-tasks-bar-left,
.ai-tasks-bar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ai-tasks-warn {
  padding: 8px 12px;
  border-radius: var(--radius);
  background: var(--warning-bg);
  border: 1px solid var(--warning-border);
  color: var(--warning-text);
  font-size: var(--fs-xs);
}
.ai-gw-batch-bar {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 9px 12px;
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background: var(--bg-page);
}
.ai-gw-batch-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.ai-gw-batch-controls {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.ai-tasks-notice {
  padding: 8px 12px;
  border-radius: var(--radius);
  background: var(--primary-bg);
  border: 1px solid var(--primary-border);
  color: var(--primary-active);
  font-size: var(--fs-xs);
}
.ai-tasks-error {
  padding: 8px 12px;
  border-radius: var(--radius);
  background: var(--error-bg);
  border: 1px solid var(--error-border);
  color: var(--error-text);
  font-size: var(--fs-xs);
}
.ai-tasks-skeleton {
  padding: 16px 4px;
}
.ai-tasks-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 10px;
  font-size: var(--fs-xs);
  color: var(--text-3);
  border-bottom: 1px solid var(--border-2);
}
.ai-check-all {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  color: var(--text-1);
  font-weight: 500;
}
.ai-tasks-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 54vh;
  overflow-y: auto;
  padding-right: 2px;
}
.ai-task-card {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 10px 12px;
  background: var(--bg-card);
  display: flex;
  flex-direction: column;
  gap: 8px;
  transition: opacity 0.15s ease, border-color 0.15s ease;
}
.ai-task-card.unchecked {
  opacity: 0.55;
  background: var(--bg-page);
}
.ai-task-card.invalid {
  border-color: var(--error-border);
}
.ai-task-row-top {
  display: flex;
  align-items: center;
  gap: 8px;
}
.ai-row-check {
  width: 15px;
  height: 15px;
  flex-shrink: 0;
}
.ai-plan-sel {
  width: 122px;
  flex-shrink: 0;
}
.ai-title-input {
  flex: 1;
  min-width: 180px;
}
.ai-del-btn {
  padding: 0 8px;
  color: var(--text-3);
}
.ai-del-btn:hover {
  color: var(--error-text);
}
.ai-task-row-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding-left: 23px;
}
.ai-field-inline {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex-shrink: 0;
}
.ai-field-inline > span {
  white-space: nowrap;
  flex-shrink: 0;
}
.ai-task-row-meta .select,
.ai-task-row-meta .input,
.ai-task-row-meta :deep(.date-trigger) {
  width: auto;
  min-width: 106px;
  flex-shrink: 0;
}
.ai-task-row-meta :deep(.ai-date-input) {
  width: 132px;
  min-width: 132px;
}
.ai-task-row-meta .ai-prio-sel {
  width: 78px;
  min-width: 78px;
}
.ai-jira-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: var(--fs-xs);
  color: var(--text-2);
  cursor: pointer;
  white-space: nowrap;
  flex-shrink: 0;
  margin-left: auto;
}
.ai-jira-toggle.disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.ai-task-gw-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  flex-wrap: wrap;
  margin-left: 23px;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  border: 1px dashed var(--border);
  background: var(--bg-page);
}
.ai-gw-field {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.ai-req {
  color: var(--error);
  font-style: normal;
  font-weight: 600;
}
.ai-gw-batch-controls :deep(.system-field),
.ai-task-gw-row :deep(.system-field) {
  width: 132px;
  flex-shrink: 0;
}
.ai-gw-batch-controls :deep(.ai-gw-sys-input),
.ai-task-gw-row :deep(.ai-gw-sys-input) {
  width: 132px;
  min-width: 132px;
}
.ai-gw-cat-sel {
  width: 168px;
  flex-shrink: 0;
}
.ai-gw-assignee-sel {
  width: 176px;
  flex-shrink: 0;
}
.ai-gw-hours-input {
  width: 82px;
  flex-shrink: 0;
}
.ai-gw-hint {
  font-size: 11px;
  color: var(--warning-text);
  line-height: 1.35;
}
.ai-gw-err {
  font-size: 11px;
  color: var(--error-text);
  line-height: 1.35;
}
.ai-gw-date-err {
  width: 100%;
}
</style>
