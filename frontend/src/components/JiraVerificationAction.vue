<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
import { api, ApiError } from '@/api/client'
import type {
  JiraVerificationDecision, JiraVerificationRequest, JiraVerificationResult, JiraVerifiedIssue, Project, Todo
} from '@/api/types'
import AppModal from '@/components/AppModal.vue'
import JiraStatus from '@/components/JiraStatus.vue'
import { useAppStore } from '@/stores/app'
import { needsVerification } from '@/utils/jiraActions'

const props = defineProps<{
  todo: Todo
  project?: Project | null
  inline?: boolean
  busy?: boolean
}>()
const emit = defineEmits<{
  (e: 'resolved', result: JiraVerificationResult): void
  (e: 'refresh'): void
}>()
const store = useAppStore()
const inputId = useId()
const allowed = computed(() => {
  const p = props.project
  return Boolean(p && p.id === props.todo.project_id && p.group_kind !== 'events' &&
    !p.deleted && !p.deleted_at && !store.isArchivedProject(p) && needsVerification(props.todo) &&
    store.isManager.value && store.canManageTodoJira(props.todo, p))
})
const selected = ref<JiraVerificationRequest | null>(null)
const mode = ref<'retry' | 'link' | ''>('')
const checked = ref(false)
const confirming = ref(false)
const entered = ref('')
const normalized = computed(() => entered.value.trim().toUpperCase())
const issue = ref<JiraVerifiedIssue | null>(null)
const error = ref('')
const feedback = ref<HTMLElement | null>(null)
const reading = ref(false)
const saving = ref(false)
const busy = computed(() => reading.value || saving.value || Boolean(props.busy))
const ready = computed(() => {
  if (!allowed.value || busy.value || !selected.value || selected.value.version !== props.todo.version) return false
  if (mode.value === 'retry') return !selected.value.reported_key && checked.value
  return mode.value === 'link' && issue.value?.jira_key === normalized.value &&
    (issue.value.request_matched || checked.value)
})
let read: AbortController | undefined
let unmounted = false

function resetCheck() {
  confirming.value = false
  checked.value = false
  issue.value = null
  error.value = ''
}

function close() {
  read?.abort()
  reading.value = false
  selected.value = null
  resetCheck()
}

function choose(next: typeof mode.value) {
  if (busy.value || (next === 'retry' && selected.value?.reported_key)) return
  resetCheck()
  mode.value = next
  entered.value = selected.value?.reported_key || ''
}

watch(entered, resetCheck, { flush: 'sync' })
watch([allowed, () => props.todo.id, () => props.todo.version, () => props.todo.project_id,
  () => store.state.user?.id], () => {
  if (selected.value || reading.value) {
    close()
    if (!saving.value) store.toast('待办状态或权限已变化，请重新核实', 'info')
  }
})
onBeforeUnmount(() => {
  unmounted = true
  close()
})

async function open() {
  if (!allowed.value || busy.value || selected.value) return
  const controller = read = new AbortController()
  reading.value = true
  try {
    const request = await api.getJiraVerification(props.todo.id, controller.signal)
    if (controller.signal.aborted || !allowed.value) return
    if (request.version !== props.todo.version) {
      store.toast('待办已更新，请刷新后重新核实', 'error')
      emit('refresh')
      return
    }
    selected.value = request
    reading.value = false
    choose(request.reported_key ? 'link' : '')
  } catch (err) {
    if (!controller.signal.aborted) {
      store.notifyError(err, '未能读取原建单请求')
      if (err instanceof ApiError && [403, 404, 409].includes(err.status)) emit('refresh')
    }
  } finally {
    if (read === controller) reading.value = false
  }
}

async function checkKey() {
  const request = selected.value
  const key = normalized.value
  if (!allowed.value || busy.value || !request || issue.value || !key || mode.value !== 'link' || confirming.value) return
  resetCheck()
  if (!key.startsWith(request.system_id + '-') || !/^[A-Z][A-Z0-9_]*-[0-9]+$/.test(key)) {
    error.value = '请输入原建单系统的工单编号，例如 ' + request.system_id + '-123。'
    return
  }
  const controller = read = new AbortController()
  reading.value = true
  try {
    const found = await api.lookupJiraVerification(props.todo.id, request.token, key, controller.signal)
    if (controller.signal.aborted || request !== selected.value || normalized.value !== key) return
    if (found.jira_key !== key) {
      error.value = '工单编号不一致，请重新核实。'
      return
    }
    issue.value = found
    if (found.request_matched) request.reported_key = key
    await nextTick()
    feedback.value?.scrollIntoView({ block: 'nearest' })
  } catch (err) {
    if (controller.signal.aborted) return
    error.value = err instanceof ApiError ? err.message : '查单未完成，请稍后重试。'
    if (err instanceof ApiError && err.data && typeof err.data === 'object' &&
        'reported_key' in err.data && err.data.reported_key === key) {
      request.reported_key = key
    }
    if (err instanceof ApiError && [403, 404].includes(err.status)) {
      close()
      store.notifyError(err, '无法继续核实')
      emit('refresh')
    }
  } finally {
    if (read === controller) reading.value = false
  }
}

async function finish() {
  const request = selected.value
  if (!request || !confirming.value || !ready.value) return
  const decision: JiraVerificationDecision = mode.value === 'retry'
    ? { action: 'resubmit', token: request.token, confirmed: true }
    : { action: 'link', token: issue.value!.token, jira_key: normalized.value, confirmed: true }
  saving.value = true
  const actor = store.state.user?.id
  const projectId = props.todo.project_id
  try {
    const result = await api.resolveJiraVerification(props.todo.id, decision)
    if (actor !== store.state.user?.id) return
    if (unmounted) {
      store.emitLiveSync('todo', { projectId })
      return
    }
    close()
    store.toast(result.state === 'queued'
      ? '已重新提交，等待 Jira 返回工单号'
      : '已关联 Jira 工单 ' + result.jira_key, 'success')
    emit('resolved', result)
  } catch (err) {
    if (unmounted || actor !== store.state.user?.id) return
    // A lost response may follow a committed decision. Never repeat a write.
    close()
    if (err instanceof ApiError && err.status < 500) store.notifyError(err, '核实未完成')
    else store.toast('未收到核实结果，请刷新查看最新状态，勿重复提交。', 'error')
    emit('refresh')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div v-if="allowed" :class="{ 'verify-inline': inline }">
    <span v-if="inline" class="tag tag-warning" :title="todo.sync_error">同步待确认</span>
    <button type="button" class="btn btn-sm" :class="inline ? 'verify-action' : 'btn-primary'"
            :disabled="busy" aria-haspopup="dialog" @click.stop="open">
      {{ reading && !selected ? '读取中…' : '人工核实' }}
    </button>
  </div>
  <JiraStatus v-else-if="inline" :item="todo" />
  <span v-else class="t-xs t-3">暂无操作权限</span>
  <Teleport v-if="selected" to="body">
    <AppModal :open="true" width="590px" dialog-class="jira-verification-dialog" :dismissible="!saving"
              :title="!confirming ? '人工核实 Jira 建单结果' : mode === 'retry' ? '确认重新提交？' : '确认关联已有工单？'"
              @close="close">
      <template #default>
        <div class="summary">
          <b>{{ selected.original_title }}</b>
          <div v-if="selected.original_title !== todo.title" class="sub">当前待办名为「{{ todo.title }}」</div>
          <div class="sub">{{ project?.name }} · {{ selected.system_id }} · 原经办人 {{ store.personName(selected.original_assignee) }}</div>
          <div class="sub">原建单请求编号 <span class="t-num">{{ selected.request_id }}</span></div>
        </div>
        <template v-if="!confirming">
          <p v-if="selected.reported_key" class="prompt">原请求已返回工单 {{ selected.reported_key }}，请核对后关联。已禁止重新建单。</p>
          <p v-else-if="!issue" class="prompt">{{ todo.sync_error }} 请先核对原请求，避免重复建单。</p>
          <div class="choices" role="group" aria-label="核实结果">
            <button type="button" :aria-pressed="mode === 'retry'" :disabled="busy || !!selected.reported_key" @click="choose('retry')">
              <b>未建单，重新提交</b><span>沿用原建单内容和请求编号</span>
            </button>
            <button type="button" :aria-pressed="mode === 'link'" :disabled="busy || mode === 'link'" @click="choose('link')">
              <b>已建单，关联工单</b><span>核对工单编号，跳过建单</span>
            </button>
          </div>
          <label v-if="mode === 'retry'" class="confirm-line">
            <input v-model="checked" type="checkbox">
            我已核实 Jira 未建单，且原请求已停止处理。
          </label>
          <div v-if="mode === 'link'" class="key-form">
            <label :for="inputId">Jira 工单编号</label>
            <div class="input-row">
              <input :id="inputId" v-model="entered" class="input" :placeholder="selected.system_id + '-123'"
                     maxlength="100" autocomplete="off" :readonly="busy || !!selected.reported_key" @keydown.enter.prevent="checkKey">
              <button type="button" class="btn" :disabled="busy || !normalized || !!issue" @click="checkKey">
                {{ reading ? '核对中…' : '核对工单' }}
              </button>
            </div>
            <div ref="feedback">
              <div role="status" aria-live="polite">
                <div v-if="issue" class="match">
                  <b>{{ issue.jira_key }}</b> · {{ issue.jira_status }} · {{ issue.jira_assignee_name || '未提供经办人' }}
                  <div>{{ issue.title || '网关未提供工单标题' }}</div>
                  <div v-if="issue.request_matched">原建单请求编号一致，可以关联。</div>
                </div>
                <p v-if="error" class="error">{{ error }}</p>
              </div>
              <label v-if="issue && !issue.request_matched" class="confirm-line">
                <input v-model="checked" type="checkbox">
                网关未提供原建单请求编号。我已人工核对原请求记录，确认工单属于这条待办。
              </label>
            </div>
          </div>
        </template>
        <p v-else-if="mode === 'retry'" class="prompt">将按原请求重新发起一次建单。如果 Jira 已建单，继续操作可能产生重复工单。</p>
        <p v-else class="prompt">将本条待办关联到 <b>{{ normalized }}</b>，不会再次发起建单。</p>
        <div class="footnote">核实结果会记录到操作日志。无法确认时，请先取消。</div>
      </template>
      <template #footer>
        <button type="button" class="btn" :disabled="saving" @click="confirming ? confirming = false : close()">
          {{ confirming ? '返回核对' : '取消' }}
        </button>
        <button v-if="!confirming" type="button" class="btn btn-primary" :disabled="!ready" @click="confirming = true">下一步</button>
        <button v-else type="button" class="btn btn-primary" :disabled="!ready" @click="finish">
          {{ saving ? '处理中…' : mode === 'retry' ? '确认重新提交' : '确认关联工单' }}
        </button>
      </template>
    </AppModal>
  </Teleport>
</template>

<style scoped>
:global(dialog.native-dialog.jira-verification-dialog) {max-height:calc(100vh - 32px);}
:global(.native-dialog.jira-verification-dialog > .modal-bd) {max-height:none;padding-block:14px;}

.verify-inline {display:inline-flex;align-items:center;gap:4px 6px;flex-wrap:wrap;max-width:100%;}
.verify-inline .tag {white-space:nowrap;}
.verify-action {color:var(--primary-active);background:var(--bg-card);border-color:var(--primary-border);font-size:var(--fs-xs);line-height:1.5;min-height:24px;height:auto;padding:2px 6px;white-space:nowrap;}
.verify-action:hover:not(:disabled) {background:var(--primary-bg);border-color:var(--primary);}
.input-row,.confirm-line {display:flex;align-items:center;gap:12px;}
.summary,.match,.prompt {overflow-wrap:anywhere;}
p {margin:0;}
.sub,.footnote,.choices span {color:var(--text-2);font-size:var(--fs-xs);}
.sub {margin-top:5px;}
.summary,.match,.confirm-line {border-radius:7px;padding:10px 13px;background:#f5f8fc;}
.prompt {margin:12px 0;line-height:1.6;}
.choices {margin-top:12px;display:grid;grid-template-columns:1fr 1fr;gap:12px;}
.choices button {border:1px solid var(--border-2);border-radius:8px;text-align:left;padding:11px 12px;background:white;color:var(--text-1);cursor:pointer;font:inherit;}
.choices button[aria-pressed=true] {border-color:var(--primary);background:#edf6ff;color:var(--primary-active);box-shadow:inset 0 0 0 1px var(--primary);}
.choices button:disabled:not([aria-pressed=true]) {opacity:.55;cursor:not-allowed;}
.choices button:hover:not(:disabled) {border-color:var(--primary);}
.choices span {display:block;margin-top:4px;font-size:var(--fs-xs);}
.confirm-line {background:#fff8e9;color:#774606;cursor:pointer;font-size:var(--fs-sm);margin-top:10px;}
.confirm-line input {flex:none;width:16px;height:16px;accent-color:var(--primary);}
.key-form,.footnote {margin-top:12px;}
.input-row {margin-top:8px;}
.input-row .input {flex:1;}
.match,.error {margin-top:10px;font-size:var(--fs-sm);}
.match {color:#126940;background:#edfaf3;}
.error {color:var(--error);}
</style>
