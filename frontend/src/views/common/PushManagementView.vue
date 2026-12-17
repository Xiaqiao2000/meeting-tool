<script setup lang="ts">
import ResponsiveTable from '@/components/ResponsiveTable.vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ApiError } from '@/api/client'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import PushRuleEditor from './PushRuleEditor.vue'
import {
  push,
  scheduleText,
  type PushContact,
  type PushOverdueItem,
  type PushPreview,
  type PushRule,
  type PushRuleKind,
  type PushRun
} from '@/api/push'
import { useAppStore } from '@/stores/app'
import { roleLabel } from '@/utils/format'

const store = useAppStore()
type Tab = 'rules' | 'runs' | 'contacts'
type ContactScope = 'all' | 'sre'
type RunFilter = 'all' | 'abnormal' | 'failed' | 'unknown' | 'skipped'

const tabs: { key: Tab; label: string }[] = [
  { key: 'rules', label: '推送任务' },
  { key: 'runs', label: '推送记录' },
  { key: 'contacts', label: '提醒联系人' }
]
const tab = ref<Tab>('rules')
const page = ref(1)
const total = ref(0)
const query = ref('')
const search = ref('')
const contactScope = ref<ContactScope>('all')
const contactMissingOnly = ref(false)
const runFilter = ref<RunFilter>('all')
const rules = ref<PushRule[]>([])
const runs = ref<PushRun[]>([])
const contacts = ref<PushContact[]>([])
const configured = ref<boolean | null>(null)
const loading = ref(true)
const loadError = ref('')
const modalError = ref('')
const modalNotice = ref('')
const contactConflict = ref(false)
const sendConflict = ref(false)
const deleteConflict = ref(false)
const refreshingConflict = ref(false)
const busy = ref(false)
const editing = ref<PushRule | null>(null)
const editorOpen = ref(false)
const savedWarningRule = ref<PushRule | null>(null)
const deleting = ref<PushRule | null>(null)
const contact = ref<PushContact | null>(null)
const mobile = ref('')
const selected = ref<PushRule | null>(null)
const preview = ref<PushPreview | null>(null)
const previewLoading = ref(false)
const requestId = ref('')
let listToken = 0

const statuses: Record<PushRun['status'], [string, string]> = {
  sending: ['发送中', 'processing'],
  sent: ['已发送', 'success'],
  failed: ['失败', 'error'],
  unknown: ['结果待核实', 'warning'],
  skipped: ['已跳过', 'default']
}
const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false
})
function stamp(value: string | null) {
  return value ? dateFormat.format(new Date(value)) : '—'
}
function errorText(e: unknown) {
  return e instanceof Error ? e.message : '请求失败，请重试'
}

function isOverdueRule(rule: Pick<PushRule, 'kind'> | null | undefined): boolean {
  return rule?.kind === 'overdue_todo'
}

function isDueSoonRule(rule: Pick<PushRule, 'kind'> | null | undefined): boolean {
  return rule?.kind === 'due_soon_todo'
}

function isTaskRule(rule: Pick<PushRule, 'kind'> | null | undefined): boolean {
  return isOverdueRule(rule) || isDueSoonRule(rule)
}

function ruleKindLabel(rule: Pick<PushRule, 'kind'>): string {
  if (isDueSoonRule(rule)) return '临期提醒'
  if (isOverdueRule(rule)) return '逾期提醒'
  return '总结提醒'
}

function ruleKindTagClass(rule: Pick<PushRule, 'kind'>): string {
  if (isDueSoonRule(rule)) return 'tag-warning'
  if (isOverdueRule(rule)) return 'tag-error'
  return 'tag-processing'
}

function ruleWarningsOf(rule: PushRule | null | undefined): string[] {
  return Array.isArray(rule?.warnings) ? rule!.warnings.filter((w) => Boolean(w && w.trim())) : []
}

function ruleScopeSummary(rule: PushRule): { primary: string; secondary: string } {
  const gids = Array.isArray(rule.project_group_ids) ? rule.project_group_ids : []
  if (!isTaskRule(rule)) {
    const groupDesc = gids.length
      ? `${gids.map((id) => store.groupName(id)).join('、')} · 未归档项目`
      : '全部未归档项目'
    return { primary: `最近 ${rule.lookback_days} 天`, secondary: groupDesc }
  }
  const primary = gids.length
    ? gids.map((id) => store.groupName(id)).join('、')
    : '全部活跃项目'
  if (isDueSoonRule(rule)) {
    const secondary = rule.include_remediation
      ? '今天至未来 3 天 · 含普通与整改待办'
      : '今天至未来 3 天 · 仅普通待办'
    return { primary, secondary }
  }
  const secondary = rule.include_remediation ? '含普通待办与事件整改待办' : '仅普通待办'
  return { primary, secondary }
}

const previewKind = computed<PushRuleKind>(() => {
  const k = preview.value?.kind || selected.value?.kind
  if (k === 'overdue_todo' || k === 'due_soon_todo') return k
  return 'summary'
})

const previewRuleId = computed<number | null>(() => {
  const id = selected.value?.id
  return typeof id === 'number' && id > 0 ? id : null
})

const isDueSoonPreview = computed(() => previewKind.value === 'due_soon_todo')
const isOverduePreview = computed(() => previewKind.value === 'overdue_todo')
const isTaskPreview = computed(() => isOverduePreview.value || isDueSoonPreview.value)

const previewModalTitle = computed(() => {
  if (isDueSoonPreview.value) return '待办临期提醒预览'
  if (isOverduePreview.value) return '待办逾期提醒预览'
  return '推送预览'
})

const previewLoadingText = computed(() => {
  if (isDueSoonPreview.value) return '正在扫描今天至未来 3 天内到期的待办和责任人…'
  if (isOverduePreview.value) return '正在扫描逾期待办和责任人…'
  return '正在读取当前项目和收件人…'
})

const previewWarnings = computed(() => {
  const list = preview.value?.warnings
  return Array.isArray(list) ? list.filter((w) => Boolean(w && w.trim())) : []
})

const previewTaskItems = computed<PushOverdueItem[]>(() => {
  const p = preview.value
  if (!p) return []
  if (Array.isArray(p.task_items) && p.task_items.length > 0) {
    return p.task_items
  }
  const overdue = Array.isArray(p.overdue_items) ? p.overdue_items : []
  const dueSoon = Array.isArray(p.due_soon_items) ? p.due_soon_items : []
  if (overdue.length || dueSoon.length) {
    return [...overdue, ...dueSoon]
  }
  return []
})

const previewDueSoonCount = computed(() => {
  if (Array.isArray(preview.value?.due_soon_items)) return preview.value!.due_soon_items.length
  return previewTaskItems.value.filter((item) => (item.days_left ?? -1) >= 0 && item.overdue_days <= 0).length
})

const previewOverdueCount = computed(() => {
  if (Array.isArray(preview.value?.overdue_items)) return preview.value!.overdue_items.length
  return previewTaskItems.value.filter((item) => item.overdue_days > 0 || (item.days_left ?? 0) < 0).length
})

function taskItemKindMeta(item: PushOverdueItem): { label: string; tagClass: string } {
  if (item.kind === 'short') return { label: '短期整改', tagClass: 'tag-warning' }
  if (item.kind === 'long') return { label: '长期整改', tagClass: 'tag-processing' }
  if (item.kind === 'todo') return { label: '普通', tagClass: 'tag-default' }
  if (item.task_type === 'remediation') return { label: '短期整改', tagClass: 'tag-warning' }
  return { label: '普通', tagClass: 'tag-default' }
}

function taskItemTimingMeta(item: PushOverdueItem): { text: string; cls: string } {
  if (item.overdue_days > 0 || (typeof item.days_left === 'number' && item.days_left < 0)) {
    const days = item.overdue_days > 0 ? item.overdue_days : Math.abs(item.days_left || 0)
    return { text: `逾期 ${days} 天`, cls: 't-error' }
  }
  if (item.days_left === 0) {
    return { text: '今天到期（0 天）', cls: 't-due-today' }
  }
  if (typeof item.days_left === 'number' && item.days_left > 0) {
    return { text: `剩余 ${item.days_left} 天`, cls: 't-primary' }
  }
  return { text: `${item.overdue_days} 天`, cls: item.overdue_days > 0 ? 't-error' : 't-2' }
}

function formatCountSummary(counts: {
  due_soon_count?: number
  overdue_count?: number
  task_count?: number
}): string {
  const parts: string[] = []
  if (counts.overdue_count && counts.overdue_count > 0) {
    parts.push(`逾期 ${counts.overdue_count}`)
  }
  if (counts.due_soon_count && counts.due_soon_count > 0) {
    parts.push(`临期 ${counts.due_soon_count}`)
  }
  if (!parts.length && counts.task_count && counts.task_count > 0) {
    parts.push(`${counts.task_count} 项`)
  }
  return parts.join(' / ')
}

const previewMissingRecipients = computed(() => {
  return (preview.value?.recipients || []).filter((p) => !p.has_mobile)
})

const previewHasAnyMobile = computed(() => {
  return (preview.value?.recipients || []).some((p) => p.has_mobile)
})

const previewAllMissingMobile = computed(() => {
  const list = preview.value?.recipients || []
  return list.length > 0 && !previewHasAnyMobile.value
})

const previewPartialMissingMobile = computed(() => {
  return isTaskPreview.value && previewMissingRecipients.value.length > 0 && previewHasAnyMobile.value
})

const canSendPreview = computed(() => {
  if (busy.value || refreshingConflict.value || sendConflict.value) return false
  if (!preview.value || !preview.value.gateway_configured) return false
  return previewHasAnyMobile.value
})

// Runs abnormal summary & client filter
const runStats = computed(() => {
  let failed = 0
  let unknown = 0
  let skipped = 0
  let sent = 0
  for (const r of runs.value) {
    if (r.status === 'failed') failed += 1
    else if (r.status === 'unknown') unknown += 1
    else if (r.status === 'skipped') skipped += 1
    else if (r.status === 'sent') sent += 1
  }
  return {
    failed,
    unknown,
    skipped,
    sent,
    abnormal: failed + unknown + skipped
  }
})

const displayedRuns = computed(() => {
  if (runFilter.value === 'all') return runs.value
  if (runFilter.value === 'abnormal') {
    return runs.value.filter(
      (r) => r.status === 'failed' || r.status === 'unknown' || r.status === 'skipped'
    )
  }
  return runs.value.filter((r) => r.status === runFilter.value)
})

function setRunFilter(next: RunFilter) {
  runFilter.value = runFilter.value === next && next !== 'all' ? 'all' : next
}

async function load() {
  const token = ++listToken
  loading.value = true
  loadError.value = ''
  try {
    const active = tab.value
    let count: number
    if (active === 'rules') {
      const data = await push.rules(page.value)
      if (token !== listToken) return
      rules.value = data.items
      configured.value = data.gateway_configured
      count = data.total
    } else if (active === 'runs') {
      const data = await push.runs(page.value)
      if (token !== listToken) return
      runs.value = data.items
      count = data.total
    } else {
      const data = await push.contacts(
        page.value,
        search.value,
        contactScope.value,
        contactMissingOnly.value
      )
      if (token !== listToken) return
      contacts.value = data.items
      count = data.total
    }
    total.value = count
    const lastPage = Math.max(1, Math.ceil(count / 10))
    if (page.value > lastPage) page.value = lastPage
  } catch (e) {
    if (token === listToken) loadError.value = errorText(e)
  } finally {
    if (token === listToken) loading.value = false
  }
}
watch([tab, page, search, contactScope, contactMissingOnly], load, { immediate: true })
function changeTab(next: Tab) {
  page.value = 1
  if (next !== 'runs') runFilter.value = 'all'
  tab.value = next
}
function changeContactScope(next: ContactScope) {
  if (contactScope.value === next) return
  page.value = 1
  contactScope.value = next
}
function toggleContactMissingOnly() {
  const next = !contactMissingOnly.value
  contactMissingOnly.value = next
  if (next && contactScope.value !== 'all') {
    contactScope.value = 'all'
  }
  page.value = 1
}
function searchContacts() {
  page.value = 1
  search.value = query.value.trim()
}
function edit(rule: PushRule | null) {
  editing.value = rule
  editorOpen.value = true
}
function afterSave(savedRule?: PushRule) {
  editorOpen.value = false
  if (savedRule && ruleWarningsOf(savedRule).length > 0) {
    savedWarningRule.value = savedRule
    store.toast('任务已保存（存在跨规则重叠提示，请留意核对）', 'info', 3800)
  } else {
    savedWarningRule.value = null
    store.toast('任务已保存', 'success')
  }
  void load()
}
function reopenSavedWarningRule() {
  if (!savedWarningRule.value) return
  const latest = rules.value.find((r) => r.id === savedWarningRule.value?.id) || savedWarningRule.value
  edit(latest)
}
function closePreviewModal() {
  if (busy.value || refreshingConflict.value) return
  selected.value = null
  preview.value = null
  previewLoading.value = false
  requestId.value = ''
  sendConflict.value = false
  modalError.value = ''
  modalNotice.value = ''
}
function closeContactModal() {
  if (busy.value || refreshingConflict.value) return
  contact.value = null
  contactConflict.value = false
  modalError.value = ''
  modalNotice.value = ''
}
function closeDeleteModal() {
  if (busy.value || refreshingConflict.value) return
  deleting.value = null
  deleteConflict.value = false
  modalError.value = ''
  modalNotice.value = ''
}
function openDelete(rule: PushRule) {
  requestId.value = ''
  previewLoading.value = false
  deleting.value = rule
  modalError.value = ''
  modalNotice.value = ''
  deleteConflict.value = false
}
function editMobile(person: PushContact) {
  requestId.value = ''
  previewLoading.value = false
  contact.value = person
  mobile.value = person.mobile
  modalError.value = ''
  modalNotice.value = ''
  contactConflict.value = false
}

async function findLatestRule(id: number): Promise<PushRule | null> {
  let currentPage = 1
  while (true) {
    const data = await push.rules(currentPage)
    const found = data.items.find((item) => item.id === id)
    if (found) return found
    if (currentPage * 10 >= data.total || !data.items.length) return null
    currentPage += 1
  }
}

async function findLatestContact(username: string): Promise<PushContact | null> {
  let currentPage = 1
  while (true) {
    const data = await push.contacts(currentPage, username, 'all')
    const found = data.items.find((item) => item.username === username)
    if (found) return found
    if (currentPage * 10 >= data.total || !data.items.length) return null
    currentPage += 1
  }
}

async function refreshContactConflict() {
  if (!contact.value || busy.value || refreshingConflict.value) return
  refreshingConflict.value = true
  modalError.value = ''
  modalNotice.value = ''
  try {
    const targetUsername = contact.value.username
    const latest = await findLatestContact(targetUsername)
    await Promise.all([load(), store.refreshCatalog()])
    store.emitLiveSync('catalog')
    if (!latest) {
      contact.value = null
      contactConflict.value = false
      store.toast('该联系人当前不在提醒联系人列表中，请确认账号状态', 'info')
      return
    }
    contact.value = latest
    contactConflict.value = false
    modalNotice.value = `已同步最新数据（当前服务器手机号：${latest.mobile || '未填写'}，当前输入草稿已保留），核对后可再次点击保存。`
  } catch (e) {
    modalError.value = errorText(e)
  } finally {
    refreshingConflict.value = false
  }
}

async function saveMobile() {
  if (!contact.value || busy.value || refreshingConflict.value) return
  busy.value = true
  modalError.value = ''
  modalNotice.value = ''
  contactConflict.value = false
  try {
    await push.saveContact(contact.value, mobile.value.trim())
    contact.value = null
    await Promise.all([load(), store.refreshCatalog()])
    store.emitLiveSync('catalog')
    store.toast('联系人已保存', 'success')
  } catch (e) {
    modalError.value = errorText(e)
    if (e instanceof ApiError && e.status === 409) {
      contactConflict.value = true
      await store.refreshCatalog()
      store.emitLiveSync('catalog')
    }
  } finally {
    busy.value = false
  }
}

async function refreshDeleteConflict() {
  if (!deleting.value || busy.value || refreshingConflict.value) return
  refreshingConflict.value = true
  modalError.value = ''
  modalNotice.value = ''
  try {
    const targetId = deleting.value.id
    const latest = await findLatestRule(targetId)
    void load()
    if (!latest) {
      deleting.value = null
      deleteConflict.value = false
      store.toast('该推送任务已被删除', 'info')
      return
    }
    deleting.value = latest
    deleteConflict.value = false
    modalNotice.value = '已同步最新任务版本，请再次核对后确认删除。'
  } catch (e) {
    modalError.value = errorText(e)
  } finally {
    refreshingConflict.value = false
  }
}

async function remove() {
  if (!deleting.value || busy.value || refreshingConflict.value) return
  busy.value = true
  modalError.value = ''
  modalNotice.value = ''
  deleteConflict.value = false
  try {
    const removedId = deleting.value.id
    await push.remove(deleting.value)
    if (savedWarningRule.value?.id === removedId) {
      savedWarningRule.value = null
    }
    deleting.value = null
    await load()
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) {
      deleting.value = null
      deleteConflict.value = false
      store.toast('该推送任务已被删除', 'info')
      void load()
      return
    }
    modalError.value = errorText(e)
    if (e instanceof ApiError && e.status === 409) {
      deleteConflict.value = true
    }
  } finally {
    busy.value = false
  }
}

// getRandomValues also works on the ordinary HTTP intranet entry.
function makeRequestId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

async function showPreview(rule: PushRule): Promise<boolean> {
  selected.value = rule
  preview.value = null
  modalError.value = ''
  modalNotice.value = ''
  sendConflict.value = false
  previewLoading.value = true
  const id = makeRequestId()
  requestId.value = id
  try {
    const data = await push.preview(rule.id)
    if (requestId.value === id && selected.value?.id === rule.id) {
      preview.value = data
      return true
    }
    return false
  } catch (e) {
    if (requestId.value === id && selected.value?.id === rule.id) {
      if (e instanceof ApiError && e.status === 404) {
        selected.value = null
        preview.value = null
        requestId.value = ''
        sendConflict.value = false
        store.toast('该推送任务已被删除', 'info')
        void load()
        return false
      }
      modalError.value = errorText(e)
    }
    return false
  } finally {
    if (requestId.value === id) previewLoading.value = false
  }
}

async function refreshPreviewConflict() {
  if (!selected.value || busy.value || refreshingConflict.value) return
  refreshingConflict.value = true
  modalError.value = ''
  modalNotice.value = ''
  try {
    const targetId = selected.value.id
    const latest = await findLatestRule(targetId)
    void load()
    if (!latest) {
      selected.value = null
      preview.value = null
      requestId.value = ''
      sendConflict.value = false
      store.toast('该推送任务已被删除', 'info')
      return
    }
    const ok = await showPreview(latest)
    if (ok) {
      modalNotice.value = '已同步最新任务配置与推送预览，核对无误后可点击确认发送。'
    } else if (selected.value) {
      sendConflict.value = true
    }
  } catch (e) {
    modalError.value = errorText(e)
  } finally {
    refreshingConflict.value = false
  }
}

async function send() {
  if (!selected.value || !preview.value || busy.value || refreshingConflict.value) return
  busy.value = true
  modalError.value = ''
  modalNotice.value = ''
  sendConflict.value = false
  try {
    const run = await push.send(selected.value, requestId.value, preview.value.preview_key)
    selected.value = null
    preview.value = null
    requestId.value = ''
    store.toast(statuses[run.status][0], run.status === 'sent' ? 'success' : 'info')
    changeTab('runs')
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) {
      selected.value = null
      preview.value = null
      requestId.value = ''
      sendConflict.value = false
      store.toast('该推送任务已被删除', 'info')
      void load()
      return
    }
    modalError.value = errorText(e)
    if (e instanceof ApiError && e.status === 409) {
      sendConflict.value = true
    }
  } finally {
    busy.value = false
  }
}

let offLiveSync: (() => void) | null = null
onMounted(() => {
  offLiveSync = store.onLiveSync((ev) => {
    if (ev.kind === 'catalog' && tab.value === 'contacts') {
      void load()
    }
  })
})
onBeforeUnmount(() => {
  requestId.value = ''
  if (offLiveSync) offLiveSync()
})
</script>

<template>
  <section class="push-page">
    <header class="page-hd">
      <div>
        <h1 class="t-h1">消息推送</h1>
        <p class="t-sm t-2">通过企业微信机器人提醒项目总结、临期和逾期待办。</p>
      </div>
      <button v-if="tab === 'rules'" class="btn btn-primary" @click="edit(null)">新建推送任务</button>
    </header>

    <div class="card push-card">
      <div class="push-toolbar">
        <nav aria-label="消息推送视图" class="tabs">
          <button
            v-for="item in tabs"
            :key="item.key"
            class="tab"
            :class="{ active: tab === item.key }"
            @click="changeTab(item.key)"
          >
            {{ item.label }}
          </button>
        </nav>
        <button class="btn btn-sm" @click="load" :disabled="loading">刷新</button>
      </div>

      <div v-if="tab === 'rules' && configured === false" class="push-note">
        企业微信网关待配置。请在安装目录的 config/app.env 填写 OPS_ROBOT_URL，重启服务后生效。
      </div>

      <!-- 保存规则后返回的跨规则重叠黄色提示条 -->
      <div
        v-if="tab === 'rules' && savedWarningRule && ruleWarningsOf(savedWarningRule).length > 0"
        class="push-warning-banner"
        role="status"
      >
        <div class="push-warning-banner-main">
          <strong><span class="dot dot-warning" aria-hidden="true" />规则冲突提示（{{ savedWarningRule.name }}）：</strong>
          <span>{{ ruleWarningsOf(savedWarningRule).join(' ') }}</span>
        </div>
        <div class="flex items-center gap-2">
          <button type="button" class="btn btn-sm" @click="reopenSavedWarningRule">
            调整该规则
          </button>
          <button type="button" class="btn btn-text btn-sm" @click="savedWarningRule = null">
            收起
          </button>
        </div>
      </div>

      <!-- 推送记录：推送异常汇总统计条 -->
      <div v-if="tab === 'runs' && !loading && !loadError && runs.length > 0" class="runs-summary-bar">
        <div class="runs-summary-left">
          <span class="runs-summary-title">推送异常汇总</span>
          <span class="t-xs t-3">（当前页 {{ runs.length }} 条记录）</span>
        </div>
        <div class="runs-summary-pills" role="group" aria-label="推送异常筛选">
          <button
            type="button"
            class="run-stat-pill"
            :class="{ active: runFilter === 'all' }"
            :aria-pressed="runFilter === 'all'"
            @click="setRunFilter('all')"
          >
            全部 <b class="t-num">{{ runs.length }}</b>
          </button>
          <button
            type="button"
            class="run-stat-pill is-abnormal"
            :class="{ active: runFilter === 'abnormal', 'has-count': runStats.abnormal > 0 }"
            :aria-pressed="runFilter === 'abnormal'"
            @click="setRunFilter('abnormal')"
          >
            仅看异常 <b class="t-num">{{ runStats.abnormal }}</b>
          </button>
          <button
            type="button"
            class="run-stat-pill is-failed"
            :class="{ active: runFilter === 'failed', 'has-count': runStats.failed > 0 }"
            :aria-pressed="runFilter === 'failed'"
            @click="setRunFilter('failed')"
          >
            失败 <b class="t-num">{{ runStats.failed }}</b>
          </button>
          <button
            type="button"
            class="run-stat-pill is-unknown"
            :class="{ active: runFilter === 'unknown', 'has-count': runStats.unknown > 0 }"
            :aria-pressed="runFilter === 'unknown'"
            @click="setRunFilter('unknown')"
          >
            回执未知 <b class="t-num">{{ runStats.unknown }}</b>
          </button>
          <button
            type="button"
            class="run-stat-pill is-skipped"
            :class="{ active: runFilter === 'skipped', 'has-count': runStats.skipped > 0 }"
            :aria-pressed="runFilter === 'skipped'"
            @click="setRunFilter('skipped')"
          >
            已跳过 <b class="t-num">{{ runStats.skipped }}</b>
          </button>
          <button
            v-if="runFilter !== 'all'"
            type="button"
            class="btn btn-text btn-sm"
            @click="runFilter = 'all'"
          >
            重置筛选
          </button>
        </div>
      </div>

      <!-- 提醒联系人筛选栏 -->
      <div v-if="tab === 'contacts'" class="contact-bar">
        <form class="contact-search" @submit.prevent="searchContacts">
          <input
            class="input"
            type="search"
            v-model="query"
            aria-label="搜索提醒联系人"
            placeholder="按姓名或账号搜索"
          />
          <button class="btn btn-sm">查询</button>
        </form>
        <div class="scope-switcher" role="group" aria-label="联系人筛选">
          <button
            type="button"
            class="scope-pill"
            :class="{ active: contactScope === 'all' }"
            :aria-pressed="contactScope === 'all'"
            @click="changeContactScope('all')"
          >
            全部在用人员
          </button>
          <button
            type="button"
            class="scope-pill"
            :class="{ active: contactScope === 'sre' }"
            :aria-pressed="contactScope === 'sre'"
            @click="changeContactScope('sre')"
          >
            仅 SRE
          </button>
          <button
            type="button"
            class="scope-pill missing-pill"
            :class="{ active: contactMissingOnly }"
            :aria-pressed="contactMissingOnly"
            @click="toggleContactMissingOnly"
          >
            {{ contactMissingOnly ? '✓ 仅看缺手机号' : '仅看缺手机号' }}
          </button>
        </div>
      </div>

      <div v-if="loadError" class="form-error show" role="alert">{{ loadError }}</div>
      <div v-else-if="loading" class="empty">加载中…</div>
      <template v-else>
        <div v-if="tab === 'rules' && rules.length" class="table-wrap">
          <ResponsiveTable :stack-below="790">
            <thead>
              <tr>
                <th data-full>任务 / 机器人 ID</th>
                <th>类型</th>
                <th>提醒范围</th>
                <th>定时计划 · 北京时间</th>
                <th>下次推送</th>
                <th data-full>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="rule in rules"
                :key="rule.id"
                :class="{ 'has-rule-warning': ruleWarningsOf(rule).length > 0 }"
              >
                <td>
                  <div class="rule-name-line">
                    <strong>{{ rule.name }}</strong>
                    <span
                      v-if="ruleWarningsOf(rule).length > 0"
                      class="tag tag-warning rule-conflict-badge"
                    >
                      <span class="dot dot-warning" aria-hidden="true" />规则冲突
                    </span>
                  </div>
                  <small>{{ rule.group_id }}</small>
                  <div v-if="ruleWarningsOf(rule).length > 0" class="rule-inline-warnings">
                    <div v-for="(warn, wIdx) in ruleWarningsOf(rule)" :key="wIdx">
                      {{ warn }}
                    </div>
                  </div>
                </td>
                <td>
                  <span class="tag" :class="ruleKindTagClass(rule)">
                    {{ ruleKindLabel(rule) }}
                  </span>
                </td>
                <td>
                  <span>{{ ruleScopeSummary(rule).primary }}</span>
                  <small>{{ ruleScopeSummary(rule).secondary }}</small>
                </td>
                <td>{{ rule.enabled ? scheduleText(rule.weekdays, rule.time) : '仅手动推送' }}</td>
                <td>{{ stamp(rule.next_run_at) }}</td>
                <td>
                  <div class="row-actions">
                    <button class="btn btn-sm" @click="showPreview(rule)">立即推送</button>
                    <button class="btn btn-text btn-sm" @click="edit(rule)">编辑</button>
                    <button class="btn btn-text btn-sm danger" @click="openDelete(rule)">删除</button>
                  </div>
                </td>
              </tr>
            </tbody>
          </ResponsiveTable>
        </div>

        <div v-else-if="tab === 'runs' && runs.length">
          <div v-if="displayedRuns.length" class="table-wrap">
            <ResponsiveTable :stack-below="650">
              <thead>
                <tr>
                  <th>发送时间 · 北京时间</th>
                  <th>任务</th>
                  <th>触发方式</th>
                  <th>提醒范围</th>
                  <th>结果</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="run in displayedRuns" :key="run.id">
                  <td>{{ stamp(run.created_at) }}</td>
                  <td>{{ run.rule_name }}</td>
                  <td>{{ run.source === 'manual' ? '手动' : '定时' }}</td>
                  <td>{{ run.project_count }} 个项目 · {{ run.recipient_count }} 人</td>
                  <td>
                    <span class="tag" :class="'tag-' + statuses[run.status][1]">
                      {{ statuses[run.status][0] }}
                    </span>
                    <small v-if="run.detail">{{ run.detail }}</small>
                  </td>
                </tr>
              </tbody>
            </ResponsiveTable>
          </div>
          <div v-else class="empty">
            <p>当前页没有匹配的异常推送记录</p>
            <button type="button" class="btn btn-sm mt-2" @click="runFilter = 'all'">
              查看当前页全部记录
            </button>
          </div>
        </div>

        <div v-else-if="tab === 'contacts' && contacts.length" class="table-wrap">
          <ResponsiveTable :stack-below="530">
            <thead>
              <tr>
                <th>姓名</th>
                <th>账号</th>
                <th>角色</th>
                <th>群内 @ 手机号</th>
                <th data-full>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="person in contacts" :key="person.username">
                <td>{{ person.name }}</td>
                <td>{{ person.username }}</td>
                <td>
                  <span
                    class="tag"
                    :class="person.role === 'sre' ? 'tag-processing' : 'tag-default'"
                  >
                    {{ roleLabel(person.role || 'sre') }}
                  </span>
                </td>
                <td>
                  <span v-if="person.mobile" class="t-num">{{ person.mobile }}</span>
                  <span v-else class="tag tag-warning">待填写</span>
                </td>
                <td>
                  <button class="btn btn-sm" @click="editMobile(person)">编辑手机号</button>
                </td>
              </tr>
            </tbody>
          </ResponsiveTable>
        </div>

        <div v-else class="empty">
          {{
            tab === 'rules'
              ? '暂无推送任务'
              : tab === 'runs'
                ? '暂无推送记录'
                : contactMissingOnly
                  ? '当前没有缺少手机号的联系人'
                  : '没有匹配的联系人'
          }}
        </div>
        <CompactPagination v-model:page="page" :page-size="10" :total="total" />
      </template>
    </div>

    <PushRuleEditor
      v-if="editorOpen"
      :rule="editing"
      @saved="afterSave"
      @conflict="void load()"
      @close="editorOpen = false"
    />

    <AppModal
      :open="!!selected"
      :title="previewModalTitle"
      :width="isTaskPreview ? '800px' : '650px'"
      :dismissible="!busy && !refreshingConflict"
      @close="closePreviewModal"
    >
      <div v-if="previewLoading" class="empty">
        {{ previewLoadingText }}
      </div>

      <template v-if="preview">
        <!-- 预览跨规则冲突或去重合并提示 -->
        <div v-if="previewWarnings.length > 0" class="push-preview-warnings" role="status">
          <div class="preview-warning-title">
            <span class="dot dot-warning" aria-hidden="true" />规则重叠与去重提示
          </div>
          <ul class="preview-warning-list">
            <li v-for="(warn, wIdx) in previewWarnings" :key="wIdx">{{ warn }}</li>
          </ul>
        </div>

        <template v-if="isTaskPreview">
          <p class="preview-period">
            <template v-if="isDueSoonPreview">
              {{ preview.start_date }} 至 {{ preview.end_date }} · {{ previewTaskItems.length }} 条待办
            </template>
            <template v-else>
              截至 {{ preview.end_date }} · {{ previewTaskItems.length }} 条待办
            </template>
            <template v-if="previewDueSoonCount > 0 && previewOverdueCount > 0">
              （临期 {{ previewDueSoonCount }} 条 / 逾期 {{ previewOverdueCount }} 条）
            </template>
            · {{ preview.projects.length }} 个项目 · {{ preview.recipients.length }} 位提醒成员
          </p>
          <p class="t-sm t-2">机器人 ID {{ preview.group_id }}</p>

          <p v-if="!preview.recipients.length && !previewTaskItems.length" class="push-note">
            {{
              isDueSoonPreview
                ? '今天至未来 3 天内没有需要提醒的待办。'
                : '今天没有需要提醒的逾期待办。'
            }}
          </p>

          <template v-else>
            <!-- 项目统计胶囊 -->
            <div v-if="preview.projects.length > 0" class="preview-projects-bar">
              <span class="t-xs t-3">涉及项目：</span>
              <span
                v-for="proj in preview.projects"
                :key="proj.id"
                class="tag tag-outline"
              >
                {{ proj.name }}
                <template v-if="formatCountSummary(proj)">
                  （{{ formatCountSummary(proj) }}）
                </template>
              </span>
            </div>

            <div v-if="previewTaskItems.length" class="overdue-table-wrap">
              <ResponsiveTable :stack-below="680" class="overdue-table">
                <thead>
                  <tr>
                    <th data-full>待办标题</th>
                    <th>所属项目</th>
                    <th>跟进人</th>
                    <th>{{ isDueSoonPreview && previewOverdueCount === 0 ? '剩余天数' : '剩余 / 逾期' }}</th>
                    <th>类型</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="item in previewTaskItems" :key="`${item.task_type}-${item.kind || ''}-${item.id}`">
                    <td class="col-overdue-title">{{ item.title }}</td>
                    <td>{{ item.project_name }}</td>
                    <td>{{ item.assignee_name || item.assignee }}</td>
                    <td class="t-num" :class="taskItemTimingMeta(item).cls" style="white-space: nowrap">
                      {{ taskItemTimingMeta(item).text }}
                      <small v-if="item.due_date" class="due-date-sub">{{ item.due_date }}</small>
                    </td>
                    <td style="white-space: nowrap">
                      <span class="tag" :class="taskItemKindMeta(item).tagClass">
                        {{ taskItemKindMeta(item).label }}
                      </span>
                    </td>
                  </tr>
                </tbody>
              </ResponsiveTable>
            </div>

            <div class="recipient-section">
              <div class="t-xs t-2 mb-1">提醒成员清单（{{ preview.recipients.length }} 人）：</div>
              <div class="recipient-chips">
                <span
                  v-for="p in preview.recipients"
                  :key="p.username"
                  class="tag"
                  :class="p.has_mobile ? 'tag-success' : 'tag-warning'"
                >
                  {{ p.name }}（{{ p.username }}）<template v-if="formatCountSummary(p)"> · {{ formatCountSummary(p) }}</template>{{ p.has_mobile ? ' · 可 @' : ' · 缺手机号' }}
                </span>
              </div>
            </div>

            <pre class="push-content">{{ preview.content }}</pre>

            <div v-if="previewAllMissingMobile" class="push-missing-error" role="alert">
              <p class="missing-title">所有跟进人都缺少企业微信手机号，无法发送。</p>
              <div class="missing-mobiles">
                <span v-for="p in previewMissingRecipients" :key="p.username">
                  {{ p.name }}（{{ p.username }}）
                </span>
              </div>
            </div>

            <div v-else-if="previewPartialMissingMobile" class="push-partial-warning" role="status">
              <p class="missing-title">
                以下 {{ previewMissingRecipients.length }} 人缺手机号，无法 @，其余成员照常提醒。可在「提醒联系人」补齐。
              </p>
              <div class="missing-mobiles">
                <span v-for="p in previewMissingRecipients" :key="p.username">
                  {{ p.name }}（{{ p.username }}）
                </span>
              </div>
            </div>
          </template>
        </template>

        <template v-else>
          <p class="preview-period">
            {{ preview.start_date }} 至 {{ preview.end_date }} · {{ preview.projects.length }} 个项目 ·
            {{ preview.recipients.length }} 位提醒成员
          </p>
          <p class="t-sm t-2">机器人 ID {{ preview.group_id }}</p>
          <p v-if="!preview.recipients.length" class="push-note">本期没有符合条件的提醒成员。</p>
          <pre v-else class="push-content">{{ preview.content }}</pre>
          <p v-if="previewAllMissingMobile" class="push-missing-error" role="alert">
            所有人都缺少企业微信手机号，无法发送。请在「提醒联系人」补齐。
          </p>
          <p v-else-if="previewMissingRecipients.length" class="push-partial-warning" role="status">
            以下 {{ previewMissingRecipients.length }} 人缺手机号，无法 @，其余成员照常提醒。可在「提醒联系人」补齐。
          </p>
          <div v-if="previewMissingRecipients.length" class="missing-mobiles">
            <span v-for="p in previewMissingRecipients" :key="p.username">
              {{ p.name }}（{{ p.username }}）
            </span>
          </div>
        </template>

        <p v-if="!preview.gateway_configured" class="push-note">网关地址待配置。</p>
      </template>

      <div v-if="selected" class="push-ai-preview-tip t-xs t-2">
        <span>编辑规则时可用 AI 润色正文。</span>
        <button
          type="button"
          class="btn btn-sm btn-text"
          :disabled="busy || refreshingConflict"
          @click="const rule = selected; closePreviewModal(); if (rule) edit(rule)"
        >
          去编辑规则文案 →
        </button>
      </div>

      <p v-if="modalNotice" class="push-conflict-notice" role="status">{{ modalNotice }}</p>
      <div v-if="modalError" class="form-error show push-modal-error" role="alert">
        <span>{{ modalError }}</span>
        <button
          v-if="sendConflict"
          type="button"
          class="btn btn-sm"
          :disabled="busy || refreshingConflict"
          @click="refreshPreviewConflict"
        >
          {{ refreshingConflict ? '刷新中…' : '刷新最新预览' }}
        </button>
      </div>

      <template #footer>
        <button type="button" class="btn" :disabled="busy || refreshingConflict" @click="closePreviewModal">
          关闭
        </button>
        <button type="button" class="btn btn-primary" :disabled="!canSendPreview" @click="send">
          {{ busy ? '发送中…' : '确认发送' }}
        </button>
      </template>
    </AppModal>

    <AppModal
      :open="!!contact"
      title="编辑提醒手机号"
      :dismissible="!busy && !refreshingConflict"
      @close="closeContactModal"
    >
      <label class="form-label" for="push-mobile">
        {{ contact?.name }}（{{ contact?.username }}）
      </label>
      <input
        id="push-mobile"
        class="input"
        type="tel"
        v-model="mobile"
        :disabled="busy || refreshingConflict"
        placeholder="填写企业微信绑定手机号"
      />
      <p v-if="modalNotice" class="push-conflict-notice" role="status">{{ modalNotice }}</p>
      <div v-if="modalError" role="alert" class="form-error show push-modal-error">
        <span>{{ modalError }}</span>
        <button
          v-if="contactConflict"
          type="button"
          class="btn btn-sm"
          :disabled="busy || refreshingConflict"
          @click="refreshContactConflict"
        >
          {{ refreshingConflict ? '刷新中…' : '刷新最新数据' }}
        </button>
      </div>
      <template #footer>
        <button type="button" class="btn" :disabled="busy || refreshingConflict" @click="closeContactModal">
          取消
        </button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="busy || refreshingConflict || contactConflict"
          @click="saveMobile"
        >
          {{ busy ? '保存中…' : '保存' }}
        </button>
      </template>
    </AppModal>

    <AppModal
      :open="!!deleting"
      title="删除推送任务"
      :dismissible="!busy && !refreshingConflict"
      @close="closeDeleteModal"
    >
      确认删除「{{ deleting?.name }}」？此任务将停止定时推送。
      <p v-if="modalNotice" class="push-conflict-notice" role="status">{{ modalNotice }}</p>
      <div v-if="modalError" role="alert" class="form-error show push-modal-error">
        <span>{{ modalError }}</span>
        <button
          v-if="deleteConflict"
          type="button"
          class="btn btn-sm"
          :disabled="busy || refreshingConflict"
          @click="refreshDeleteConflict"
        >
          {{ refreshingConflict ? '刷新中…' : '刷新最新版本' }}
        </button>
      </div>
      <template #footer>
        <button type="button" class="btn" :disabled="busy || refreshingConflict" @click="closeDeleteModal">
          取消
        </button>
        <button
          type="button"
          class="btn btn-danger"
          :disabled="busy || refreshingConflict || deleteConflict"
          @click="remove"
        >
          {{ busy ? '删除中…' : '确认删除' }}
        </button>
      </template>
    </AppModal>
  </section>
</template>

<style scoped>
.push-page { display:grid; gap:14px }
.page-hd { display:flex; align-items:center; justify-content:space-between; gap:16px }
.page-hd h1,.page-hd p { margin:0 }
.page-hd p { margin-top:4px }
.push-toolbar,.contact-search,.row-actions { display:flex; align-items:center; gap:8px }
.push-toolbar { justify-content:space-between; margin-bottom:14px }
.push-toolbar .tabs { margin:0 }
.push-toolbar .tabs .tab { margin-bottom:0 }
td small { display:block; color:var(--text-2); margin-top:4px; overflow-wrap:anywhere }

/* 规则冲突黄色提示条 */
.push-warning-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  padding: 10px 12px;
  margin-bottom: 12px;
  border: 1px solid var(--warning-border);
  border-radius: var(--radius);
  background: var(--warning-bg);
  color: var(--warning-text);
  font-size: var(--fs-xs);
}
.push-warning-banner-main {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 6px;
}
.has-rule-warning {
  background: linear-gradient(90deg, var(--warning-bg) 0%, var(--bg-card) 14%);
}
.rule-name-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.rule-conflict-badge {
  font-weight: 600;
}
.rule-inline-warnings {
  margin-top: 6px;
  padding: 5px 8px;
  border: 1px solid var(--warning-border);
  border-radius: var(--radius-sm);
  background: var(--warning-bg);
  color: var(--warning-text);
  font-size: var(--fs-xs);
  line-height: 1.45;
}

/* 推送记录异常汇总统计条 */
.runs-summary-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--sp-2);
  padding: 8px 12px;
  margin-bottom: 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-hover);
}
.runs-summary-left {
  display: flex;
  align-items: center;
  gap: 4px;
}
.runs-summary-title {
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-1);
}
.runs-summary-pills {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.run-stat-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius-full);
  background: var(--bg-card);
  color: var(--text-2);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}
.run-stat-pill:hover {
  border-color: var(--primary-border);
  color: var(--primary);
}
.run-stat-pill.active {
  border-color: var(--primary);
  background: var(--primary-bg);
  color: var(--primary);
  font-weight: 600;
}
.run-stat-pill.is-failed.has-count {
  border-color: var(--error-border);
  color: var(--error-text);
}
.run-stat-pill.is-failed.active {
  border-color: var(--error);
  background: var(--error-bg);
  color: var(--error-text);
}
.run-stat-pill.is-unknown.has-count,
.run-stat-pill.is-abnormal.has-count {
  border-color: var(--warning-border);
  color: var(--warning-text);
}
.run-stat-pill.is-unknown.active,
.run-stat-pill.is-abnormal.active {
  border-color: var(--warning);
  background: var(--warning-bg);
  color: var(--warning-text);
}

/* 提醒联系人 */
.contact-bar { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:10px; margin-bottom:12px }
.contact-search .input { max-width:275px }
.scope-switcher { display:flex; align-items:center; flex-wrap:wrap; gap:6px }
.scope-pill {
  padding:4px 12px;
  border:1px solid var(--border);
  border-radius:var(--radius-full);
  background:var(--bg-card);
  color:var(--text-2);
  font-size:var(--fs-xs);
  cursor:pointer;
  transition:border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}
.scope-pill:hover { border-color:var(--primary-border); color:var(--primary) }
.scope-pill.active {
  border-color:var(--primary);
  background:var(--primary-bg);
  color:var(--primary);
  font-weight:600;
}
.scope-pill.missing-pill.active {
  border-color:var(--warning-border);
  background:var(--warning-bg);
  color:var(--warning-text);
}

/* 预览弹窗 */
.push-preview-warnings {
  padding: 9px 12px;
  margin-bottom: 10px;
  border: 1px solid var(--warning-border);
  border-radius: var(--radius);
  background: var(--warning-bg);
  color: var(--warning-text);
  font-size: var(--fs-xs);
  line-height: 1.45;
}
.preview-warning-title {
  font-weight: 600;
  margin-bottom: 3px;
}
.preview-warning-list {
  display: grid;
  gap: 2px;
  padding-left: 16px;
  list-style: disc;
}
.preview-projects-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin: 8px 0 6px;
}
.push-note,.push-content { background:var(--bg-hover); padding:10px 12px; border-radius:var(--radius); margin:8px 0 14px }
.preview-period { margin:0; font-weight:600 }
.push-content { max-height:28vh; overflow:auto; font:inherit; white-space:pre-wrap; overflow-wrap:anywhere }
.overdue-table-wrap {
  max-height:220px;
  overflow:auto;
  border:1px solid var(--border);
  border-radius:var(--radius);
  margin:10px 0 12px;
}
.overdue-table th, .overdue-table td { padding:8px 10px; font-size:var(--fs-xs) }
.col-overdue-title { max-width:240px; overflow-wrap:anywhere }
.due-date-sub { margin-top:2px; font-size:var(--fs-xs); color:var(--text-3) }
.t-due-today { color:var(--warning-text); font-weight:600 }
.recipient-section { margin:8px 0 10px }
.recipient-chips { display:flex; flex-wrap:wrap; gap:6px; max-height:90px; overflow:auto }
.push-partial-warning {
  padding:10px 12px;
  border-radius:var(--radius);
  background:var(--warning-bg);
  border:1px solid var(--warning-border);
  color:var(--warning-text);
  margin:8px 0;
}
.push-missing-error {
  padding:10px 12px;
  border-radius:var(--radius);
  background:var(--error-bg);
  border:1px solid var(--error-border);
  color:var(--error-text);
  margin:8px 0;
}
.missing-title { margin:0 0 6px; font-size:var(--fs-xs); font-weight:600 }
.missing-mobiles { display:flex; flex-wrap:wrap; gap:8px; max-height:110px; overflow:auto; font-size:var(--fs-sm) }
.danger { color:var(--error) }
.push-modal-error { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px; margin-top:8px }
.push-ai-preview-tip { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px; margin-top:10px; padding:6px 10px; border-radius:var(--radius); background:var(--bg-page); border:1px solid var(--border-2) }
.push-conflict-notice { background:var(--info-bg); border:1px solid var(--primary-border); color:var(--text-1); padding:8px 10px; border-radius:var(--radius); font-size:var(--fs-xs); margin:8px 0 0 }
</style>
