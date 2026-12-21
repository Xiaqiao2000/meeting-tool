<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { ApiError, apiRequest, sessionUnauthorizedEvent } from '@/api/client'
import { encryptMessage, type LoginChallenge } from '@/api/loginEncryption'
import AppModal from '@/components/AppModal.vue'
import WritingNotice from '@/components/WritingNotice.vue'
import { useAppStore } from '@/stores/app'
import { formatDateTime } from '@/utils/format'
import { useModelPreferences, type AvailableModel } from '@/utils/modelPreferences'

const modeLabels = {
  auto: '自动', native: '原生', compat: '文本指令兼容', text: '纯文本'
}
type ToolMode = keyof typeof modeLabels
const checks = {
  chat: '基础对话', markdown: 'Markdown 排版', native: '原生工具',
  compat: '文本指令', tool_result: '工具结果回传', follow_up: '连续追问'
}
interface Capabilities {
  recommended: Exclude<ToolMode, 'auto'>
  checks: Record<keyof typeof checks, boolean | null>
  checked_at: string
}
interface Detection {
  ok: boolean
  elapsed_ms: number
  calls: number
  capabilities: Capabilities
  detection_token: string
  notice?: string
}

interface Connection extends AvailableModel {
  base_url: string
  model: string
  timeout: number
  enabled: boolean
  reasoning?: boolean
  has_saved_key: boolean
  tool_mode?: ToolMode
  capabilities?: Capabilities | null
}

interface Settings {
  mode: 'deployment' | 'custom' | 'offline'
  version: string
  enabled: boolean
  deployment_enabled: boolean
  warning: string
  default_id: string
  models: Connection[]
  preference_counts?: Record<string, number>
}

const titles = {
  save: '保存模型', disable: '暂停模型调用', resume: '恢复模型调用', reset: '恢复部署配置',
  set_default: '设为全站默认', enable_model: '启用模型', disable_model: '停用模型', remove: '删除模型'
}
type Change = keyof typeof titles
type Operation = Change | 'test' | 'probe_models' | 'detect'
const store = useAppStore()
const { refreshAfterManagement } = useModelPreferences()
const endpoint = '/api/assistant/settings'
const lifetime = new AbortController()
const signal = lifetime.signal
const saved = ref<Settings | null>(null)
const busy = ref<Operation | 'load' | null>(null)
const stale = ref(false)
const error = ref('')
const result = ref('')
const discoveredModels = ref<string[]>([])
const editing = ref(false)
const current = ref<Connection | null>(null)
const confirm = ref<Change | null>(null)
const maxTimeout = 120
const form = reactive({
  label: '', description: '', url: '', key: '', model: '', timeout: maxTimeout,
  enabled: true, reasoning: false, tool_mode: 'auto' as ToolMode
})
const detection = ref<Detection | null>(null)
let connectionRevision = 0
let expiryTimer: number | undefined
const paused = computed(() => saved.value?.mode === 'offline')
const activeCount = computed(() => saved.value?.models.filter(row => row.enabled).length || 0)
const blocked = computed(() => !!busy.value || stale.value || !!saved.value?.warning)
const address = computed(() => form.url.trim().replace(/\/+$/, ''))
const keepKey = computed(() => current.value?.has_saved_key && current.value.base_url === address.value)
const changingTarget = computed(() => current.value && (
  current.value.base_url !== address.value || current.value.model !== form.model.trim()
))
const savedCapabilities = computed(() =>
  !changingTarget.value && !form.key && form.reasoning === Boolean(current.value?.reasoning)
    ? current.value?.capabilities ?? null : null
)
const capabilities = computed(() => detection.value?.capabilities ?? savedCapabilities.value)
const recommendation = computed(() =>
  detection.value && !detection.value.ok ? undefined : capabilities.value?.recommended
)
const modeHint = computed(() => {
  const mode = form.tool_mode === 'auto' ? recommendation.value ?? savedCapabilities.value?.recommended : form.tool_mode
  if (mode === 'text') return '仅支持对话和材料改写。查记录请用站内速查或支持工具的模型。'
  if (mode === 'native') return '通过原生工具查询站内记录。'
  if (mode === 'compat') return '网关不支持原生调用时，可用文本指令调用工具。'
  return '优先用已保存的检测建议。未检测时先用原生调用，明确不支持再用文本指令。'
})
const dirty = computed(() => !current.value || changingTarget.value || form.key !== '' ||
  form.label.trim() !== current.value.label || form.description.trim() !== current.value.description ||
  form.timeout !== current.value.timeout || form.enabled !== current.value.enabled ||
  form.reasoning !== Boolean(current.value.reasoning) || form.tool_mode !== (current.value.tool_mode ?? 'auto') ||
  Boolean(detection.value?.detection_token)
)
const canSubmit = computed(() => !blocked.value && !!address.value && (!!form.key || keepKey.value) &&
  form.timeout >= 0.5 && form.timeout <= maxTimeout)
const canSave = computed(() => canSubmit.value && dirty.value)

function protectedDefault(row: Connection) {
  return activeCount.value > 1 && row.id === saved.value?.default_id
}

function clearFeedback() {
  result.value = ''
  error.value = ''
}

function safeFeedback(message: string, token = detection.value?.detection_token) {
  for (const secret of [form.key, token]) {
    if (secret) message = message.split(secret).join('[已隐藏]')
  }
  return message
}

function clearDetection() {
  connectionRevision++
  if (expiryTimer !== undefined) window.clearTimeout(expiryTimer)
  expiryTimer = undefined
  detection.value = null
}

function discardDetection() {
  clearDetection()
  clearFeedback()
}

function connectionMode(row: Connection) {
  const mode = row.tool_mode ?? 'auto'
  const target = mode === 'auto' ? row.capabilities?.recommended : mode
  const label = mode === 'auto' && target ? `自动（${modeLabels[target]}）` : modeLabels[mode]
  return target === 'text' ? label + ' · 不查询站内记录' : label
}

function prefCount(id: string) {
  return saved.value?.preference_counts?.[id] ?? 0
}

function closeEditor() {
  clearDetection()
  form.key = ''
  editing.value = false
  current.value = null
  confirm.value = null
  discoveredModels.value = []
  if (!stale.value) clearFeedback()
}

function edit(row: Connection | null) {
  if (blocked.value || !saved.value) return
  clearDetection()
  clearFeedback()
  discoveredModels.value = []
  current.value = row
  Object.assign(form, {
    label: row?.label ?? '', description: row?.description ?? '', url: row?.base_url ?? '',
    key: '', model: row?.model ?? '', timeout: row?.timeout ?? maxTimeout, enabled: row?.enabled ?? true,
    reasoning: Boolean(row?.reasoning), tool_mode: row?.tool_mode ?? 'auto'
  })
  editing.value = true
}

function detectExisting(row: Connection) {
  if (blocked.value || editing.value || confirm.value || !saved.value) return
  edit(row)
  void run('detect')
}

function ask(action: Change, row: Connection | null = null) {
  if (!saved.value || stale.value || busy.value || (action === 'save' && !canSave.value)) return
  if (action !== 'save') {
    clearFeedback()
    current.value = row
  }
  confirm.value = action
}

function clearSession() {
  lifetime.abort()
  closeEditor()
  saved.value = null
  error.value = '登录会话已失效，请重新登录。'
}

function report(reason: unknown) {
  if (signal.aborted) return
  if (!(reason instanceof ApiError)) {
    error.value = '请求未完成，请检查网络连接并重新加载配置。'
    return
  }
  const message = safeFeedback(reason.message)
  if (reason.status === 409) stale.value = true
  if (reason.status === 401 || reason.status === 403) {
    closeEditor()
    saved.value = null
  }
  error.value = message
  if (reason.reference && !message.includes(reason.reference)) {
    error.value = message.replace(/。?$/, '。') + '排查编号 ' + reason.reference
  }
}

async function load() {
  if (!store.isManager.value || signal.aborted || busy.value) return
  busy.value = 'load'
  closeEditor()
  clearFeedback()
  try {
    const data = await apiRequest<Settings>(endpoint, { signal })
    if (!signal.aborted) {
      saved.value = data
      stale.value = false
    }
  } catch (reason) {
    report(reason)
  } finally {
    busy.value = null
  }
}

async function run(action: Operation, row?: Connection) {
  if (!store.isManager.value || !saved.value || busy.value || stale.value || signal.aborted) return
  if (action === 'save' && !canSave.value) return
  if ((action === 'test' || action === 'probe_models') && !row && !canSubmit.value) return
  if (action === 'detect') {
    if (!editing.value || !canSubmit.value) return
    clearDetection()
  }
  if (row) current.value = row
  const revision = connectionRevision
  busy.value = action
  clearFeedback()
  try {
    const issued = await apiRequest<LoginChallenge>(endpoint + '/challenge', { method: 'POST', signal })
    if (signal.aborted || !store.isManager.value || !saved.value) return
    const payload = { action, version: saved.value.version }
    if (action === 'probe_models') {
      Object.assign(payload, {
        model_id: current.value?.id || '',
        base_url: address.value,
        api_key: form.key,
        timeout: form.timeout
      })
    } else if (action === 'test' || action === 'save' || action === 'detect') {
      if (action !== 'test' && revision !== connectionRevision) return
      Object.assign(payload, {
        model_id: current.value?.id || '',
        label: row?.label ?? form.label.trim(),
        description: row?.description ?? form.description.trim(),
        base_url: row?.base_url ?? address.value,
        model: row?.model ?? form.model.trim(),
        api_key: row ? '' : form.key,
        timeout: row?.timeout ?? form.timeout,
        enabled: row?.enabled ?? form.enabled,
        reasoning: row ? Boolean(row.reasoning) : form.reasoning,
        ...(action !== 'test' ? { tool_mode: form.tool_mode } : {}),
        ...(action === 'save' && detection.value?.detection_token
          ? { detection_token: detection.value.detection_token } : {})
      })
    } else if (['enable_model', 'disable_model', 'set_default', 'remove'].includes(action)) {
      Object.assign(payload, { model_id: current.value?.id })
    }
    const body = encryptMessage(JSON.stringify(payload), issued)
    if (action === 'probe_models') {
      const response = await apiRequest<{ models: string[]; elapsed_ms: number }>(endpoint, { method: 'POST', body, signal })
      if (!signal.aborted) {
        discoveredModels.value = response.models || []
        result.value = discoveredModels.value.length
          ? `已拉取 ${discoveredModels.value.length} 个可用模型（${response.elapsed_ms} 毫秒），可在下方点选填入。`
          : '网关未返回模型列表，请手动填写模型 ID 或留空使用网关默认。'
      }
    } else if (action === 'detect') {
      const response = await apiRequest<Detection>(endpoint, { method: 'POST', body, signal })
      if (signal.aborted || !store.isManager.value || !editing.value || revision !== connectionRevision) return
      const notice = safeFeedback(response.notice || '', response.detection_token)
      if (!response.ok || !response.detection_token) {
        detection.value = { ...response, ok: false, detection_token: '' }
        error.value = notice || '能力检测未完成，请检查连接后重试。本次结果不会保存。'
      } else {
        detection.value = { ...response, notice }
        expiryTimer = window.setTimeout(() => {
          clearDetection()
          if (confirm.value === 'save') confirm.value = null
          error.value = '本次检测结果已过期。如需保存检测结果，请重新检测。'
        }, 30 * 60 * 1000)
      }
    } else if (action === 'test') {
      const response = await apiRequest<{ elapsed_ms: number }>(endpoint, { method: 'POST', body, signal })
      if (!signal.aborted) result.value = `${row ? row.label + ' · ' : ''}连接成功，耗时 ${response.elapsed_ms} 毫秒。本次测试未修改配置。`
    } else {
      const updated = await apiRequest<Settings>(endpoint, { method: 'POST', body, signal })
      if (signal.aborted) return
      saved.value = updated
      closeEditor()
      void refreshAfterManagement()
      store.toast(action === 'save' ? '模型已保存' : '已' + titles[action], 'success')
    }
  } catch (reason) {
    report(reason)
  } finally {
    busy.value = null
    confirm.value = null
  }
}

watch([address, () => form.model.trim(), () => form.key, () => form.reasoning], clearDetection, { flush: 'sync' })
watch([address, () => form.key], () => {
  discoveredModels.value = []
}, { flush: 'sync' })
watch(address, (_, previous) => {
  if (previous) form.key = ''
}, { flush: 'sync' })
watch(form, () => {
  if (!stale.value) clearFeedback()
}, { flush: 'sync' })

onMounted(() => {
  window.addEventListener(sessionUnauthorizedEvent, clearSession)
  void load()
})
onBeforeUnmount(() => {
  window.removeEventListener(sessionUnauthorizedEvent, clearSession)
  lifetime.abort()
  closeEditor()
  saved.value = null
})
</script>

<template>
  <section class="panel connections" aria-label="管理模型接入">
    <header class="connection-head">
      <h2 class="t-h3">管理模型接入</h2>
      <span v-if="saved" class="tag" :class="paused ? 'tag-warning' : saved.enabled ? 'tag-success' : 'tag-default'">
        {{ paused ? '全站已暂停' : saved.enabled ? '模型已开放' : '仅本地' }}
      </span>
      <div class="controls">
        <RouterLink class="btn btn-text btn-sm" to="/models">我的默认模型</RouterLink>
        <button type="button" class="btn btn-sm" :disabled="!!busy" @click="load">
          {{ busy === 'load' ? '读取中…' : '重新加载' }}
        </button>
        <button type="button" class="btn btn-primary btn-sm" :disabled="!saved || blocked || saved.models.length >= 32"
          @click="edit(null)">新增模型</button>
      </div>
    </header>
    <div v-if="!editing && !current && (error || result)" class="feedback" :class="{ failed: error }" role="status">
      <WritingNotice v-if="error" :text="error" />
      <span v-else>{{ result }}</span>
    </div>
    <template v-if="saved">
      <p v-if="saved.warning" class="feedback failed" role="alert">{{ saved.warning }}</p>
      <p v-else-if="paused" class="feedback paused">全站暂用本地检索和模板。修改配置后仍需手动恢复模型调用。</p>
      <p v-else-if="saved.mode === 'deployment' && saved.deployment_enabled" class="feedback">
        当前使用部署配置，启用自定义模型后切换至下方列表。
      </p>
      <div class="help t-xs t-2">
        已接入 {{ saved.models.length }} / 32 个模型，启用后全员可选。
        <span v-if="activeCount > 1">停用或删除默认模型前，请先更换全站默认。</span>
        <p>测试连接只发固定短句。检测能力只发固定虚构数据，最多请求模型 6 次，可能计费。</p>
      </div>
      <ul v-if="saved.models.length">
        <li v-for="row in saved.models" :key="row.id">
          <div class="connection-info">
            <div class="identity">
              <h3 class="t-body">{{ row.label }}</h3>
              <span v-if="row.id === saved.default_id" class="tag tag-processing">全站默认</span>
              <span v-if="row.reasoning" class="tag tag-default">推理模型</span>
              <span class="tag" :class="row.enabled ? 'tag-success' : 'tag-default'">
                {{ row.enabled ? '已启用' : '已停用' }}
              </span>
              <span v-if="prefCount(row.id) > 0" class="t-xs t-3">{{ prefCount(row.id) }} 人设为默认</span>
            </div>
            <p v-if="row.description" class="t-sm t-2">{{ row.description }}</p>
            <p class="t-xs t-2">{{ row.model || '网关默认' }} · {{ row.timeout }} 秒 · {{ row.base_url }}</p>
            <p class="t-xs t-2">
              工具模式 · {{ connectionMode(row) }}
              <span class="checked-at">{{ row.capabilities ? '检测于 ' + formatDateTime(row.capabilities.checked_at) : '未检测' }}</span>
            </p>
          </div>
          <div class="controls">
            <button v-if="row.enabled && row.id !== saved.default_id" type="button" class="btn btn-sm"
              :disabled="blocked" @click="ask('set_default', row)">设为全站默认</button>
            <button type="button" class="btn btn-sm" :disabled="blocked" @click="run('test', row)">
              {{ busy === 'test' && !editing && current?.id === row.id ? '测试中…' : '测试连接' }}
            </button>
            <button type="button" class="btn btn-sm" :disabled="blocked" @click="detectExisting(row)">检测能力</button>
            <button type="button" class="btn btn-sm" :disabled="blocked" @click="edit(row)">编辑</button>
            <button type="button" class="btn btn-sm" :disabled="blocked || protectedDefault(row)"
              @click="ask(row.enabled ? 'disable_model' : 'enable_model', row)">{{ row.enabled ? '停用' : '启用' }}</button>
            <button type="button" class="btn btn-sm btn-text remove" :disabled="blocked || protectedDefault(row)"
              @click="ask('remove', row)">删除</button>
          </div>
          <div v-if="!editing && current?.id === row.id && (error || result)" class="feedback" :class="{ failed: error }" role="status">
            <WritingNotice v-if="error" :text="error" />
            <span v-else>{{ result }}</span>
            <button v-if="stale" type="button" class="btn btn-sm" :disabled="!!busy" @click="load">重新加载</button>
          </div>
        </li>
      </ul>
      <p v-else-if="!saved.warning" class="empty t-sm t-2">暂无自定义模型，可接入兼容 OpenAI 对话接口的服务。</p>
      <footer>
        <p class="t-xs t-2">模型会收到脱敏后的提问及相关资料，请仅接入获准处理业务数据的服务。</p>
        <div class="controls">
          <button v-if="saved.enabled || paused" type="button" class="btn btn-sm" :disabled="blocked"
            @click="ask(paused ? 'resume' : 'disable')">{{ paused ? titles.resume : titles.disable }}</button>
          <button v-if="saved.mode !== 'deployment' || saved.models.length" type="button" class="btn btn-sm btn-text"
            :disabled="!!busy || stale" @click="ask('reset')">{{ titles.reset }}</button>
        </div>
      </footer>

      <AppModal v-if="editing" open :title="current ? '编辑模型' : '新增模型'" width="720px"
        :dismissible="!busy && !confirm" @close="closeEditor">
        <form id="model-edit" autocomplete="off" @submit.prevent="ask('save')">
          <fieldset :disabled="blocked">
            <section class="tool-setup" aria-label="工具模式与能力检测">
              <div class="tool-head">
                <label for="model-tool-mode">工具模式</label>
                <select id="model-tool-mode" v-model="form.tool_mode" class="select">
                  <option v-for="(label, mode) in modeLabels" :key="mode" :value="mode">{{ label }}</option>
                </select>
                <button type="button" class="btn btn-sm" :disabled="!canSubmit" @click="run('detect')">
                  {{ busy === 'detect' ? '检测中…' : '检测能力' }}
                </button>
              </div>
              <p class="mode-hint">{{ modeHint }}</p>
              <p class="check-tip">点击检测仅发送固定虚构数据，最多请求模型 6 次，可能计费。结果需手动保存。</p>
              <div v-if="busy === 'detect'" class="check-result" role="status">
                正在检测对话、排版与工具调用能力…
              </div>
              <div v-else-if="capabilities" class="check-result" role="status">
                <div class="check-head">
                  <strong v-if="recommendation">建议使用{{ modeLabels[recommendation] }}</strong>
                  <strong v-else>本次检测未完成</strong>
                  <span v-if="detection">{{ detection.calls }} 次请求 · {{ detection.elapsed_ms }} 毫秒</span>
                  <span v-else>上次检测 · {{ formatDateTime(capabilities.checked_at) }}</span>
                  <span v-if="detection?.ok" class="pending-check">待保存</span>
                  <button v-if="detection" type="button" class="btn btn-sm btn-text" @click="discardDetection">
                    移除本次结果
                  </button>
                </div>
                <dl class="check-grid">
                  <div v-for="(label, key) in checks" :key="key">
                    <dt>{{ label }}</dt>
                    <dd :class="{ passed: capabilities.checks[key] === true, failed: capabilities.checks[key] === false }">
                      {{ capabilities.checks[key] == null ? '未测' : capabilities.checks[key] ? '通过' : '未通过' }}
                    </dd>
                  </div>
                </dl>
                <p v-if="detection?.ok && detection.notice" class="check-tip">{{ detection.notice }}</p>
                <p v-if="detection?.ok" class="check-tip">请在 30 分钟内保存模型。手动设置优先于检测建议。</p>
                <p v-else-if="detection && savedCapabilities" class="check-tip">已保存的检测建议仍为{{ modeLabels[savedCapabilities.recommended] }}。</p>
              </div>
              <p v-else-if="current?.capabilities" class="check-tip">连接已变更，原检测结果不再适用。</p>
            </section>
            <div class="pair identity-fields">
              <div class="form-item">
                <label class="form-label" for="model-label">显示名称</label>
                <input id="model-label" v-model="form.label" class="input" maxlength="64" placeholder="留空使用模型 ID 或网关默认" />
              </div>
              <div class="form-item">
                <label class="form-label" for="model-description">用途说明</label>
                <input id="model-description" v-model="form.description" class="input" maxlength="240" placeholder="如 适合长文总结和纪要整理" />
              </div>
            </div>
            <p class="form-tip public-tip">显示名称和用途说明对全员可见，请勿填写服务地址或密钥。</p>
            <div class="form-item">
              <label class="form-label" for="model-url">服务地址 <span class="req">*</span></label>
              <input id="model-url" v-model="form.url" class="input" type="url" required maxlength="512"
                placeholder="请输入模型服务地址" autocomplete="off" spellcheck="false" />
              <div class="form-tip">可填基础地址或完整的 /chat/completions 地址。HTTP 会明文传输密钥和内容。</div>
            </div>
            <div class="pair">
              <div class="form-item">
                <div class="model-id-label-row">
                  <label class="form-label" for="model-name">模型 ID</label>
                  <button
                    type="button"
                    class="btn btn-sm btn-text"
                    :disabled="!canSubmit"
                    @click="run('probe_models')"
                  >
                    {{ busy === 'probe_models' ? '拉取中…' : '拉取 /models 列表' }}
                  </button>
                </div>
                <input id="model-name" v-model="form.model" class="input" maxlength="160"
                  list="discovered-model-list"
                  placeholder="留空使用网关默认模型" autocomplete="off" spellcheck="false" />
                <datalist id="discovered-model-list">
                  <option v-for="mid in discoveredModels" :key="mid" :value="mid" />
                </datalist>
                <div v-if="discoveredModels.length" class="discovered-chips">
                  <button
                    v-for="mid in discoveredModels.slice(0, 12)"
                    :key="mid"
                    type="button"
                    class="btn btn-sm"
                    :class="{ 'btn-primary': form.model === mid }"
                    @click="form.model = mid"
                  >
                    {{ mid }}
                  </button>
                </div>
                <div class="form-tip">留空不发送 model 字段。网关要求时填写。</div>
              </div>
              <div class="form-item">
                <label class="form-label" for="model-timeout">超时（秒）</label>
                <input id="model-timeout" v-model.number="form.timeout" class="input" type="number"
                  min="0.5" :max="maxTimeout" step="any" required />
                <div class="form-tip">0.5 至 {{ maxTimeout }} 秒</div>
              </div>
            </div>
            <div class="form-item">
              <label class="form-label" for="model-key">
                API 密钥 <span v-if="!keepKey" class="req">*</span>
                <span v-else class="tag tag-success">已保存</span>
              </label>
              <input id="model-key" v-model="form.key" class="input" type="password" :required="!keepKey"
                maxlength="2048" autocomplete="new-password" spellcheck="false"
                :placeholder="keepKey ? '留空沿用已保存的密钥，输入新值即可替换' : '请输入此服务的密钥'" />
              <div class="form-tip" :class="{ 't-error': current && !keepKey }">
                {{ current && !keepKey ? '地址已更改，请重新填写对应的密钥。' : '密钥加密保存，保存后不再显示。' }}
              </div>
            </div>
            <div class="checkbox-stack">
              <label class="checkbox t-sm">
                <input v-model="form.reasoning" type="checkbox" />
                推理模型（自动跳过 temperature，兼容深度思考标签）
              </label>
              <label class="checkbox t-sm">
                <input v-model="form.enabled" type="checkbox" :disabled="!!current && protectedDefault(current)" />
                启用
                <span v-if="current && protectedDefault(current)" class="t-xs t-2">请先切换全站默认模型，才能停用此项。</span>
                <span v-else-if="paused" class="t-xs t-2">全站恢复模型调用后生效</span>
              </label>
            </div>
          </fieldset>
        </form>
        <template #footer>
          <div class="editor-footer">
            <div v-if="error || result" class="feedback" :class="{ failed: error }" role="status">
              <WritingNotice v-if="error" :text="error" />
              <span v-else>{{ result }}</span>
            </div>
            <div class="controls">
              <span class="t-xs t-2">测试只发送固定短句，不含业务内容。</span>
              <button type="button" class="btn" :disabled="!!busy" @click="closeEditor">取消</button>
              <button v-if="stale" type="button" class="btn btn-primary" :disabled="!!busy" @click="load">重新加载</button>
              <template v-else>
                <button type="button" class="btn" :disabled="!canSubmit" @click="run('test')">
                  {{ busy === 'test' ? '测试中…' : '测试连接' }}
                </button>
                <button type="submit" form="model-edit" class="btn btn-primary" :disabled="!canSave">保存模型</button>
              </template>
            </div>
          </div>
        </template>
      </AppModal>

      <AppModal :open="!!confirm" :title="confirm ? titles[confirm] : ''" width="460px"
        :dismissible="!busy" @close="confirm = null">
        <div v-if="confirm" class="confirm">
          <template v-if="confirm === 'save'">
            <p>确认保存此模型并{{ form.enabled ? '启用' : '停用' }}？启用后，用户选择该模型时将向此服务发送请求和相关资料。</p>
            <p>工具模式为{{ modeLabels[form.tool_mode] }}。{{ modeHint }}</p>
            <p v-if="detection?.ok">将同时保存本次检测结果。</p>
            <p v-else-if="current?.capabilities && !savedCapabilities">本次连接变更将清除已保存的检测结果。</p>
            <p v-if="changingTarget" class="t-xs t-2">地址或模型 ID 有变，成员的默认选择仍然有效。</p>
            <p v-if="form.enabled && !saved.default_id">首个启用的模型将成为全站默认。</p>
          </template>
          <p v-else-if="confirm === 'disable'">全站将暂用本地检索与模板。已保存的接入项和个人选择会保留。</p>
          <p v-else-if="confirm === 'resume'">恢复后，已启用的模型重新开放，个人默认选择保留。</p>
          <p v-else-if="confirm === 'reset'">将移除全部自定义接入项及密钥，恢复{{ saved.deployment_enabled ? '部署时配置的模型服务' : '仅本地模式' }}。此操作无法撤销。</p>
          <template v-else-if="current">
            <p>确认将「{{ current.label }}」{{ confirm === 'set_default' ? '设为全站默认' : confirm === 'remove' ? '删除' : confirm === 'enable_model' ? '启用' : '停用' }}？</p>
            <p v-if="confirm === 'set_default'">跟随全站默认的成员将使用此模型。已单独选择的个人默认不会改变。</p>
            <p v-else-if="confirm === 'enable_model'">全员可选择此模型。{{ !saved.default_id ? '它将成为全站默认。' : '' }}</p>
            <p v-else>
              <template v-if="prefCount(current.id) > 0">将此模型设为个人默认的 {{ prefCount(current.id) }} 名成员会自动改用全站默认。</template>
              <template v-else>无人将此模型设为个人默认。</template>
              {{ confirm === 'remove' ? '接入项及密钥将一并删除，无法撤销。' : '保留接入项及密钥，可随时重新启用。' }}
            </p>
          </template>
          <p v-if="current && current.id === saved.default_id && (confirm === 'remove' || confirm === 'disable_model' ||
            (confirm === 'save' && !form.enabled))">这是最后一个已启用的模型。系统将仅使用本地检索与模板。</p>
          <p v-if="paused && confirm !== 'resume' && confirm !== 'reset'">全站仍将保持暂停。</p>
        </div>
        <template #footer>
          <button type="button" class="btn" :disabled="!!busy" @click="confirm = null">取消</button>
          <button type="button" class="btn" :class="confirm === 'remove' || confirm === 'reset' ? 'btn-danger' : 'btn-primary'"
            :disabled="!!busy" @click="confirm && run(confirm)">
            {{ busy ? '处理中…' : confirm === 'remove' ? '确认删除' : confirm === 'save' ? '确认保存' : '确认' }}
          </button>
        </template>
      </AppModal>
    </template>
  </section>
</template>

<style scoped>
.connections {
  container-type: inline-size;
  min-width: 0;
  padding: 0;
  overflow-wrap: anywhere;
}
.connection-head, .controls, .identity, footer, .checkbox {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
}
.connection-head, li, footer, .empty { padding: var(--sp-4) var(--sp-5); }
.connection-head > .controls { margin-left: auto; }
h2, h3, p, ul { margin: 0; }
h3 { font-weight: 600; }
.help { padding: 0 var(--sp-5) var(--sp-3); }
.help p { margin-top: var(--sp-1); }
.checked-at { margin-left: var(--sp-3); }
ul { padding: 0; list-style: none; }
li, footer, .empty { border-top: 1px solid var(--border-2); }
li {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: var(--sp-3);
  align-items: center;
}
.connection-info p, .confirm p + p { margin-top: var(--sp-2); }
.remove:not(:disabled) { color: var(--error-text); }
footer { justify-content: space-between; }
footer > p { flex: 1 1 330px; }
.feedback {
  border-radius: var(--radius);
  padding: var(--sp-2) var(--sp-3);
  margin: 0 var(--sp-5) var(--sp-3);
  background: var(--success-bg);
  color: var(--success-strong);
  font-size: var(--fs-sm);
  line-height: 1.6;
}
.feedback.failed { background: var(--error-bg); color: var(--error-text); }
li > .feedback { grid-column: 1 / -1; margin: 0; }
.feedback.paused { background: var(--warning-bg); color: var(--text-1); }
.confirm { line-height: 1.7; }
fieldset { border: none; padding: 0; margin: 0; min-width: 0; }
.checkbox-stack { display: flex; flex-direction: column; gap: var(--sp-2); }
.model-id-label-row { display: flex; align-items: center; justify-content: space-between; gap: var(--sp-2); }
.discovered-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; max-height: 110px; overflow-y: auto; }
.pair { display: grid; grid-template-columns: minmax(0, 2fr) minmax(0, 1fr); gap: var(--sp-3); }
.identity-fields { grid-template-columns: minmax(0, 2fr) minmax(0, 3fr); }
.identity-fields .form-item { margin-bottom: 0; }
.public-tip { margin-bottom: var(--sp-4); }
.tool-setup {
  margin-bottom: var(--sp-4);
  padding: var(--sp-3) var(--sp-4);
  border-radius: var(--radius-lg);
  background: var(--bg-page);
  font-size: var(--fs-sm);
  color: var(--text-2);
  line-height: 1.6;
}
.tool-head, .check-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1) var(--sp-3);
}
.tool-head label, .check-head strong { font-weight: 600; color: var(--text-1); }
.tool-head .select { width: auto; min-width: 11em; font-size: var(--fs-sm); }
.tool-head button, .check-head button { margin-left: auto; }
.mode-hint { margin-top: var(--sp-2); color: var(--text-1); }
.check-tip { margin-top: var(--sp-1); font-size: var(--fs-xs); }
.check-result { margin-top: var(--sp-3); padding-top: var(--sp-2); border-top: 1px solid var(--border); }
.check-head span { font-size: var(--fs-xs); }
.pending-check { color: var(--primary-active); font-weight: 500; }
.check-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--sp-1) var(--sp-5);
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-xs);
}
.check-grid > div { display: flex; align-items: baseline; justify-content: space-between; gap: var(--sp-1); }
.check-grid dd { margin: 0; font-weight: 500; }
.check-grid .passed { color: var(--success-strong); }
.check-grid .failed { color: var(--error-text); }
.editor-footer { width: 100%; min-width: 0; }
.editor-footer .feedback { margin: 0 0 var(--sp-2); max-height: 30dvh; overflow-y: auto; }
.editor-footer .controls { justify-content: flex-end; }
.editor-footer .controls > span { margin-right: auto; }
@container (max-width: 780px) {
  li { grid-template-columns: minmax(0, 1fr); }
  .connection-head > .controls { margin-left: 0; }
  .connection-head, li, footer, .empty { padding: var(--sp-3); }
  .help { padding: 0 var(--sp-3) var(--sp-3); }
}
@media (max-width: 500px) {
  .pair { display: block; }
  .editor-footer .controls > span { flex-basis: 100%; }
}
</style>
