<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ApiError } from '@/api/client'
import AppModal from '@/components/AppModal.vue'
import CompactPagination from '@/components/CompactPagination.vue'
import PushRuleEditor from './PushRuleEditor.vue'
import { push, scheduleText, type PushContact, type PushPreview, type PushRule, type PushRun } from '@/api/push'
import { useAppStore } from '@/stores/app'
import { roleLabel } from '@/utils/format'

const store = useAppStore()
type Tab = 'rules' | 'runs' | 'contacts'
type ContactScope = 'all' | 'sre'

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

function ruleKindLabel(rule: Pick<PushRule, 'kind'>): string {
  return isOverdueRule(rule) ? '逾期提醒' : '总结提醒'
}

function ruleScopeSummary(rule: PushRule): { primary: string; secondary: string } {
  if (!isOverdueRule(rule)) {
    return { primary: `最近 ${rule.lookback_days} 天`, secondary: '未归档项目 SRE' }
  }
  const gids = Array.isArray(rule.project_group_ids) ? rule.project_group_ids : []
  const primary = gids.length
    ? gids.map((id) => store.groupName(id)).join('、')
    : '全部活跃项目'
  const secondary = rule.include_remediation ? '含普通待办与事件整改待办' : '仅普通待办'
  return { primary, secondary }
}

const isOverduePreview = computed(() => {
  return preview.value?.kind === 'overdue_todo' || isOverdueRule(selected.value)
})

const previewOverdueItems = computed(() => preview.value?.overdue_items || [])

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
  return isOverduePreview.value && previewMissingRecipients.value.length > 0 && previewHasAnyMobile.value
})

const canSendPreview = computed(() => {
  if (busy.value || refreshingConflict.value || sendConflict.value) return false
  if (!preview.value || !preview.value.gateway_configured) return false
  if (!preview.value.recipients.length) return false
  if (isOverduePreview.value) {
    return previewHasAnyMobile.value
  }
  return previewMissingRecipients.value.length === 0
})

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
      const data = await push.contacts(page.value, search.value, contactScope.value)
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
watch([tab, page, search, contactScope], load, { immediate: true })
function changeTab(next: Tab) {
  page.value = 1
  tab.value = next
}
function changeContactScope(next: ContactScope) {
  if (contactScope.value === next) return
  page.value = 1
  contactScope.value = next
}
function searchContacts() {
  page.value = 1
  search.value = query.value.trim()
}
function edit(rule: PushRule | null) {
  editing.value = rule
  editorOpen.value = true
}
function afterSave() {
  editorOpen.value = false
  store.toast('任务已保存', 'success')
  void load()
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
    await push.remove(deleting.value)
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
        <p class="t-sm t-2">通过企业微信机器人定时提醒项目总结填写或待办任务逾期跟进。</p>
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
        <div class="scope-switcher" role="group" aria-label="联系人角色筛选">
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
        </div>
      </div>

      <div v-if="loadError" class="form-error show" role="alert">{{ loadError }}</div>
      <div v-else-if="loading" class="empty">加载中…</div>
      <template v-else>
        <div v-if="tab === 'rules' && rules.length" class="table-wrap">
          <table class="table">
            <thead>
              <tr>
                <th>任务 / 机器人 ID</th>
                <th>类型</th>
                <th>提醒范围</th>
                <th>定时计划 · 北京时间</th>
                <th>下次推送</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="rule in rules" :key="rule.id">
                <td>
                  <strong>{{ rule.name }}</strong>
                  <small>{{ rule.group_id }}</small>
                </td>
                <td>
                  <span
                    class="tag"
                    :class="isOverdueRule(rule) ? 'tag-warning' : 'tag-processing'"
                  >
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
          </table>
        </div>

        <div v-else-if="tab === 'runs' && runs.length" class="table-wrap">
          <table class="table">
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
              <tr v-for="run in runs" :key="run.id">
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
          </table>
        </div>

        <div v-else-if="tab === 'contacts' && contacts.length" class="table-wrap">
          <table class="table">
            <thead>
              <tr>
                <th>姓名</th>
                <th>账号</th>
                <th>角色</th>
                <th>群内 @ 手机号</th>
                <th>操作</th>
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
                <td>{{ person.mobile || '待填写' }}</td>
                <td>
                  <button class="btn btn-sm" @click="editMobile(person)">编辑手机号</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-else class="empty">
          {{ tab === 'rules' ? '暂无推送任务' : tab === 'runs' ? '暂无推送记录' : '没有匹配的联系人' }}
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
      :title="isOverduePreview ? '待办逾期提醒预览' : '推送预览'"
      :width="isOverduePreview ? '780px' : '650px'"
      :dismissible="!busy && !refreshingConflict"
      @close="closePreviewModal"
    >
      <div v-if="previewLoading" class="empty">
        {{ isOverduePreview ? '正在扫描逾期待办和责任人…' : '正在读取当前项目和收件人…' }}
      </div>

      <template v-if="preview">
        <template v-if="isOverduePreview">
          <p class="preview-period">
            截至 {{ preview.end_date }} · {{ previewOverdueItems.length }} 条逾期待办 ·
            {{ preview.projects.length }} 个项目 · {{ preview.recipients.length }} 位提醒成员
          </p>
          <p class="t-sm t-2">机器人 ID {{ preview.group_id }}</p>

          <p v-if="!preview.recipients.length && !previewOverdueItems.length" class="push-note">
            今天没有待提醒的逾期待办，已提醒的成员不会重复推送。
          </p>

          <template v-else>
            <div v-if="previewOverdueItems.length" class="overdue-table-wrap">
              <table class="table overdue-table">
                <thead>
                  <tr>
                    <th>待办标题</th>
                    <th>所属项目</th>
                    <th>跟进人</th>
                    <th>逾期</th>
                    <th>类型</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="item in previewOverdueItems" :key="`${item.task_type}-${item.id}`">
                    <td class="col-overdue-title">{{ item.title }}</td>
                    <td>{{ item.project_name }}</td>
                    <td>{{ item.assignee_name || item.assignee }}</td>
                    <td class="t-num t-error" style="white-space: nowrap">{{ item.overdue_days }} 天</td>
                    <td style="white-space: nowrap">
                      <span
                        class="tag"
                        :class="item.task_type === 'remediation' ? 'tag-warning' : 'tag-default'"
                      >
                        {{ item.task_type === 'remediation' ? '整改待办' : '普通待办' }}
                      </span>
                    </td>
                  </tr>
                </tbody>
              </table>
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
                  {{ p.name }}（{{ p.username }}）{{ p.has_mobile ? ' · 可 @' : ' · 缺手机号' }}
                </span>
              </div>
            </div>

            <pre class="push-content">{{ preview.content }}</pre>

            <div v-if="previewAllMissingMobile" class="push-missing-error" role="alert">
              <p class="missing-title">所有命中的逾期责任人均未填写企业微信手机号，暂时无法发送。</p>
              <div class="missing-mobiles">
                <span v-for="p in previewMissingRecipients" :key="p.username">
                  {{ p.name }}（{{ p.username }}）
                </span>
              </div>
            </div>

            <div v-else-if="previewPartialMissingMobile" class="push-partial-warning" role="status">
              <p class="missing-title">
                部分成员缺少手机号：本次将正常发送并 @ 已填写手机号的成员，以下 {{ previewMissingRecipients.length }} 人仅在消息正文展示姓名、暂无法 @（可稍后在「提醒联系人」补齐）：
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
            {{ preview.recipients.length }} 位 SRE
          </p>
          <p class="t-sm t-2">机器人 ID {{ preview.group_id }}</p>
          <p v-if="!preview.recipients.length" class="push-note">本期没有符合条件的 SRE。</p>
          <pre v-else class="push-content">{{ preview.content }}</pre>
          <p v-if="previewMissingRecipients.length" class="form-tip">
            请先在「提醒联系人」中补齐以下人员的手机号，再发送本次提醒。
          </p>
          <div v-if="previewMissingRecipients.length" class="missing-mobiles">
            <span v-for="p in previewMissingRecipients" :key="p.username">
              {{ p.name }}（{{ p.username }}）
            </span>
          </div>
        </template>

        <p v-if="!preview.gateway_configured" class="push-note">网关地址待配置。</p>
      </template>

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
.contact-bar { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:10px; margin-bottom:12px }
.contact-search .input { max-width:275px }
.scope-switcher { display:flex; align-items:center; gap:6px }
.scope-pill {
  padding:4px 12px;
  border:1px solid var(--border);
  border-radius:var(--radius-full);
  background:var(--bg-card);
  color:var(--text-2);
  font-size:var(--fs-xs);
  cursor:pointer;
}
.scope-pill:hover { border-color:var(--primary-border); color:var(--primary) }
.scope-pill.active {
  border-color:var(--primary);
  background:var(--primary-bg);
  color:var(--primary);
  font-weight:600;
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
.push-conflict-notice { background:var(--info-bg); border:1px solid var(--primary-border); color:var(--text-1); padding:8px 10px; border-radius:var(--radius); font-size:var(--fs-xs); margin:8px 0 0 }
</style>
